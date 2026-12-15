"""Create and process manual bulk-entry workbooks for player annotations."""

from __future__ import annotations

import argparse
import hashlib
import re
import unicodedata
from collections import defaultdict
from copy import copy
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any
from zipfile import ZIP_DEFLATED, ZipFile

from openpyxl import Workbook, load_workbook
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Font, PatternFill, Protection
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.table import Table, TableStyleInfo
from openpyxl.utils import get_column_letter


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ANNOTATED = ROOT / "data" / "manual_validation" / "Player_Matching_Blind_Review_Annotated.xlsx"
DEFAULT_BULK_ENTRY = ROOT / "data" / "manual_validation" / "Player_Matching_Bulk_Entry.xlsx"
DEFAULT_CONSOLIDATED = ROOT / "data" / "manual_validation" / "Player_Matching_Blind_Review_Consolidated.xlsx"
DEFAULT_METADATA = ROOT / "data" / "manual_validation" / "Player_Matching_Evaluation_Metadata.json"

REVIEW_SHEETS = ("Random Review", "Targeted Review")
REVIEW_ID = "Review ID"
ADDITIONAL_INDICATOR = "Additional-player indicator"
ADDITIONAL_PLAYERS = "Additional confirmed players"
ADDITIONAL_NOTES = "Additional bulk-entry notes"
COMPLETION_STATUS = "Completion status"
UNSPECIFIED_REFERENCE_TYPE = "Not recorded (bulk entry)"
REFERENCE_TYPES = (
    "Full name",
    "Initials / punctuation",
    "Surname-only",
    "Nickname / abbreviation",
    "Contextual reference",
    "Other identifiable reference",
    UNSPECIFIED_REFERENCE_TYPE,
)
REVIEW_STATUSES = ("Not started", "In progress", "Complete")
TEXT_CHUNK_UNITS = 30_000
PLAYER_ANNOTATION_HEADERS = (
    "Review ID",
    "Mention group",
    "Season",
    "Certainty",
    "Player selection",
    "Reference type",
    "Available-text quote (optional)",
    "Candidate / context notes (optional)",
)


@dataclass(frozen=True)
class Issue:
    category: str
    review_id: str = ""
    worksheet: str = ""
    excel_row: int | str = ""
    name: str = ""
    detail: str = ""
    blocking: bool = False


@dataclass
class ProcessResult:
    consolidated_path: Path | None
    validation_report_path: Path
    issues: list[Issue]


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _normalize_excel_text(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).replace("_x000D_", "\r")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _blank_row(record: dict[str, Any]) -> bool:
    return not any(value not in (None, "") for value in record.values())


def _write_literal(cell: Any, value: Any) -> None:
    if isinstance(value, str):
        cell.value = value
        cell.data_type = "s"
    else:
        cell.value = value


def _serialize_preserving_carriage_returns(workbook: Any) -> bytes:
    used = {
        character
        for worksheet in workbook.worksheets
        for row in worksheet.iter_rows()
        for cell in row
        if isinstance(cell.value, str)
        for character in cell.value
    }
    marker = next((chr(codepoint) for codepoint in range(0xE000, 0xF900) if chr(codepoint) not in used), None)
    if marker is None:
        raise ValueError("Could not find a safe marker for preserving carriage returns.")
    for worksheet in workbook.worksheets:
        for row in worksheet.iter_rows():
            for cell in row:
                if isinstance(cell.value, str) and "\r" in cell.value:
                    cell.value = cell.value.replace("\r", marker)

    saved = BytesIO()
    workbook.save(saved)
    marker_bytes = marker.encode("utf-8")
    restored = BytesIO()
    with ZipFile(BytesIO(saved.getvalue())) as source, ZipFile(
        restored, "w", ZIP_DEFLATED
    ) as destination:
        for item in source.infolist():
            contents = source.read(item.filename)
            if item.filename.endswith(".xml"):
                contents = contents.replace(marker_bytes, b"&#13;")
            destination.writestr(item, contents)
    return restored.getvalue()


def _split_excel_text(value: Any) -> list[str]:
    if value is None:
        return [""]
    text = str(value)
    chunks: list[str] = []
    current: list[str] = []
    units = 0
    for character in text:
        character_units = 2 if ord(character) > 0xFFFF else 1
        if units + character_units > TEXT_CHUNK_UNITS:
            chunks.append("".join(current))
            current = []
            units = 0
        current.append(character)
        units += character_units
    if current or not chunks:
        chunks.append("".join(current))
    return chunks


def _read_records(ws: Any) -> tuple[list[str], list[tuple[int, dict[str, Any]]]]:
    iterator = ws.iter_rows(values_only=True)
    header_row = next(iterator, ())
    headers = [str(value) if value is not None else "" for value in header_row]
    records = [
        (row_number, dict(zip(headers, row)))
        for row_number, row in enumerate(iterator, 2)
    ]
    return headers, records


def _records_by_id(workbook: Any, sheet_name: str) -> dict[str, tuple[int, dict[str, Any]]]:
    _, records = _read_records(workbook[sheet_name])
    return {
        _text(record.get(REVIEW_ID)): (row_number, record)
        for row_number, record in records
        if _text(record.get(REVIEW_ID))
    }


def _metadata_membership_check(metadata_path: Path, workbook: Any) -> set[str]:
    import json

    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    manifest = metadata.get("sample_manifest", [])
    manifest_ids = [_text(record.get("review_id")) for record in manifest]
    if len(manifest_ids) != 250 or len(set(manifest_ids)) != 250:
        raise ValueError("Evaluation metadata must contain 250 unique sample-manifest IDs.")
    if {int(record["season"]) for record in manifest} != {2023, 2024}:
        raise ValueError("Only the 2023–2024 sample manifest is permitted.")

    actual: dict[str, set[str]] = {}
    for sheet_name in REVIEW_SHEETS:
        actual[sheet_name] = set(_records_by_id(workbook, sheet_name))
    workbook_ids = actual["Random Review"] | actual["Targeted Review"]
    if len(actual["Random Review"]) != 200 or len(actual["Targeted Review"]) != 50:
        raise ValueError("The annotated workbook does not contain the expected 200/50 review records.")
    if workbook_ids != set(manifest_ids):
        raise ValueError("Annotated workbook review IDs differ from the evaluation manifest.")

    for sample_type in ("random", "targeted"):
        ids = sorted(
            _text(record.get("review_id"))
            for record in manifest
            if record.get("sample_type") == sample_type
        )
        digest = hashlib.sha256("\n".join(ids).encode("utf-8")).hexdigest()
        if digest != metadata.get("sample_membership_sha256", {}).get(sample_type):
            raise ValueError(f"{sample_type.title()} sample membership hash is inconsistent.")
    return workbook_ids


def _bulk_records(workbook: Any) -> tuple[list[str], list[tuple[int, dict[str, Any]]]]:
    if "Bulk Entry" not in workbook.sheetnames:
        raise ValueError("Bulk-entry workbook is missing the Bulk Entry worksheet.")
    headers, records = _read_records(workbook["Bulk Entry"])
    return headers, [(row, record) for row, record in records if not _blank_row(record)]


def _find_parts(record: dict[str, Any], headers: list[str], prefix: str) -> str:
    names = [name for name in headers if name == prefix or name.startswith(prefix + " (part ")]
    names.sort(key=lambda name: 1 if name == prefix else int(re.search(r"part (\d+)", name).group(1)))
    return "".join("" if record.get(name) is None else str(record.get(name)) for name in names)


def _read_source_text(record: dict[str, Any], headers: list[str], heading: str) -> str | None:
    parts = [name for name in headers if name == heading or name.startswith(heading + " (continued ")]
    if not parts:
        raise ValueError(f"Source worksheet is missing {heading!r}.")
    parts.sort(key=lambda name: 1 if name == heading else int(re.search(r"continued (\d+)", name).group(1)))
    values = [record.get(name) for name in parts]
    if all(value is None for value in values):
        return None
    return "".join("" if value is None else str(value) for value in values)


def _set_sheet_header(ws: Any, headers: list[str]) -> None:
    for column, header in enumerate(headers, 1):
        cell = ws.cell(1, column, header)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="244062")
        cell.alignment = Alignment(wrap_text=True, vertical="center")
    ws.row_dimensions[1].height = 36


def _make_instructions(wb: Workbook) -> None:
    ws = wb["Instructions"]
    rows = [
        ("Player Matching Bulk Entry", "Manual entry workbook for the 20 review records flagged for additional players."),
        ("Enter player names", "Enter only additional confirmed, season-eligible player names in the yellow Additional confirmed players cell. Separate names with a line break or semicolon; do not use commas as separators."),
        ("Unique players", "Enter each additional player once. Do not repeat a player already selected in the six existing player columns or recorded in Player Annotations."),
        ("No additions needed", "You may mark a record Complete with the player cell blank when all eligible players have already been recorded. The processor will reconcile the Additional-player indicator against existing overflow annotations."),
        ("Completion status", "Set each row to In progress while working and Complete when reviewed. A completed blank player cell is valid."),
        ("Existing reviewer notes", "The original reviewer notes are copied as read-only context. Use the separate Additional bulk-entry notes column for any new notes; existing notes are never parsed into player annotations."),
        ("Player Reference", "Use the searchable Player Reference worksheet or Ctrl+F to look up eligible player-selection labels. Always use the correct season. This sheet contains only the 2023 and 2024 populations."),
        ("Name resolution", "The processor normalizes capitalization, punctuation, and repeated whitespace only. It does not use fuzzy matching, nicknames, predictions, evidence, text extraction, or LLM-generated names. Ambiguous, unknown, and wrong-season names require manual correction."),
        ("Long source text", "Original titles and bodies are split into consecutive parts only when a value exceeds Excel's cell-size limit. Read every part in order. The processor verifies that concatenated parts exactly match the source workbook text."),
        ("Reference type", f"Bulk-added rows use '{UNSPECIFIED_REFERENCE_TYPE}'. This means the reference type was not recorded; no reference type is inferred."),
        ("Protection", "Only the player-entry, additional-notes, and completion-status cells are editable. Sheet protection prevents accidental edits; it is not encryption."),
        ("Processing", "Save and close this workbook, then provide the completed copy for processing. Processing reads the original annotated workbook and this bulk-entry copy but never overwrites either."),
        ("Privacy", "This workbook contains sampled 2023–2024 source text. Keep it in the approved project environment and do not commit it."),
    ]
    _set_sheet_header(ws, ["Topic", "Instructions"])
    for row_number, (topic, instruction) in enumerate(rows, 2):
        _write_literal(ws.cell(row_number, 1), topic)
        _write_literal(ws.cell(row_number, 2), instruction)
        ws.cell(row_number, 1).font = Font(bold=True)
        ws.cell(row_number, 1).alignment = Alignment(wrap_text=True, vertical="top")
        ws.cell(row_number, 2).alignment = Alignment(wrap_text=True, vertical="top")
        ws.row_dimensions[row_number].height = 42
    ws.column_dimensions["A"].width = 28
    ws.column_dimensions["B"].width = 115
    ws.freeze_panes = "A2"


def _make_progress(wb: Any, last_row: int, status_column: str) -> None:
    ws = wb["Progress"]
    _set_sheet_header(
        ws,
        ["Total records", "Not started", "In progress", "Complete", "Percent complete"],
    )
    _write_literal(ws["A2"], last_row - 1)
    for column, status in (("B", "Not started"), ("C", "In progress"), ("D", "Complete")):
        ws[f"{column}2"] = f'=COUNTIF(\'Bulk Entry\'!${status_column}$2:${status_column}${last_row},"{status}")'
        ws[f"{column}2"].data_type = "f"
    ws["E2"] = "=IF(A2=0,0,D2/A2)"
    ws["E2"].data_type = "f"
    ws["E2"].number_format = "0%"
    ws["A4"] = "Progress counts update when the workbook recalculates in Excel."
    ws.merge_cells("A4:E4")
    ws["A4"].alignment = Alignment(wrap_text=True)
    for column, width in {"A": 18, "B": 18, "C": 18, "D": 18, "E": 22}.items():
        ws.column_dimensions[column].width = width
    ws.freeze_panes = "A2"


def _make_bulk_entry_sheet(wb: Any, records: list[dict[str, Any]]) -> tuple[list[str], list[str]]:
    title_chunks = {
        record[REVIEW_ID]: _split_excel_text(record.get("Original Title"))
        for record in records
    }
    body_chunks = {
        record[REVIEW_ID]: _split_excel_text(record.get("Available Original Body"))
        for record in records
    }
    title_part_count = max(map(len, title_chunks.values()), default=1)
    body_part_count = max(map(len, body_chunks.values()), default=1)
    title_headers = (
        ["Original title"]
        if title_part_count == 1
        else [f"Original title (part {index})" for index in range(1, title_part_count + 1)]
    )
    body_headers = (
        ["Available original body"]
        if body_part_count == 1
        else [f"Available original body (part {index})" for index in range(1, body_part_count + 1)]
    )
    headers = [
        "Review ID",
        "Review worksheet",
        "Original Excel row number",
        "Season",
        *title_headers,
        *body_headers,
        "Body-availability status",
        *(f"Existing player selection {index}" for index in range(1, 7)),
        ADDITIONAL_PLAYERS,
        "Original reviewer notes",
        ADDITIONAL_NOTES,
        COMPLETION_STATUS,
    ]
    ws = wb["Bulk Entry"]
    _set_sheet_header(ws, headers)
    index = {header: position + 1 for position, header in enumerate(headers)}
    editable_headers = {ADDITIONAL_PLAYERS, ADDITIONAL_NOTES, COMPLETION_STATUS}
    for row_number, record in enumerate(records, 2):
        values = {
            "Review ID": record[REVIEW_ID],
            "Review worksheet": record["Review worksheet"],
            "Original Excel row number": record["Original Excel row number"],
            "Season": record["Season"],
            "Body-availability status": record["Body-availability status"],
            "Original reviewer notes": record.get("Original reviewer notes"),
            ADDITIONAL_PLAYERS: "",
            ADDITIONAL_NOTES: "",
            COMPLETION_STATUS: "Not started",
        }
        for column, value in values.items():
            _write_literal(ws.cell(row_number, index[column]), value)
        for part, header in enumerate(title_headers):
            _write_literal(
                ws.cell(row_number, index[header]),
                title_chunks[record[REVIEW_ID]][part]
                if part < len(title_chunks[record[REVIEW_ID]])
                else "",
            )
        for part, header in enumerate(body_headers):
            _write_literal(
                ws.cell(row_number, index[header]),
                body_chunks[record[REVIEW_ID]][part]
                if part < len(body_chunks[record[REVIEW_ID]])
                else "",
            )
        for selection_number in range(1, 7):
            header = f"Existing player selection {selection_number}"
            _write_literal(ws.cell(row_number, index[header]), record.get(header))
        for column, header in enumerate(headers, 1):
            cell = ws.cell(row_number, column)
            cell.alignment = Alignment(wrap_text=True, vertical="top")
            if header in editable_headers:
                cell.protection = Protection(locked=False)
                cell.fill = PatternFill("solid", fgColor="FFF2CC")
        ws.row_dimensions[row_number].height = 96

    last_row = len(records) + 1
    ws.freeze_panes = "E2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{last_row}"
    if records:
        table = Table(displayName="BulkEntryRecords", ref=ws.auto_filter.ref)
        table.tableStyleInfo = TableStyleInfo(
            name="TableStyleMedium2",
            showFirstColumn=False,
            showLastColumn=False,
            showRowStripes=True,
            showColumnStripes=False,
        )
        ws.add_table(table)
    status_column = get_column_letter(index[COMPLETION_STATUS])
    validation = DataValidation(type="list", formula1=f'"{",".join(REVIEW_STATUSES)}"', allow_blank=False)
    validation.error = "Choose Not started, In progress, or Complete."
    validation.errorTitle = "Invalid completion status"
    validation.prompt = "A completed record may have no additional names."
    validation.promptTitle = "Review progress"
    ws.add_data_validation(validation)
    validation.add(f"{status_column}2:{status_column}{last_row}")
    ws.conditional_formatting.add(
        f"{status_column}2:{status_column}{last_row}",
        FormulaRule(formula=[f'{status_column}2="Complete"'], fill=PatternFill("solid", fgColor="C6E0B4")),
    )
    widths = {
        "A": 36,
        "B": 20,
        "C": 22,
        "D": 10,
        "Additional-player indicator": 22,
    }
    for header, width in (
        ("Review ID", 37),
        ("Review worksheet", 20),
        ("Original Excel row number", 22),
        ("Season", 10),
        ("Body-availability status", 23),
        ("Original reviewer notes", 45),
        (ADDITIONAL_PLAYERS, 42),
        (ADDITIONAL_NOTES, 40),
        (COMPLETION_STATUS, 19),
    ):
        ws.column_dimensions[get_column_letter(index[header])].width = width
    for header in title_headers:
        ws.column_dimensions[get_column_letter(index[header])].width = 50
    for header in body_headers:
        ws.column_dimensions[get_column_letter(index[header])].width = 72
    for number in range(1, 7):
        ws.column_dimensions[get_column_letter(index[f"Existing player selection {number}"])].width = 28
    ws.protection.sheet = True
    ws.protection.autoFilter = False
    ws.protection.selectLockedCells = False
    ws.protection.selectUnlockedCells = False
    return headers, body_headers


def _make_reference_sheet(wb: Any, reference_rows: list[dict[str, Any]]) -> None:
    ws = wb["Player Reference"]
    headers = ["Season", "Player selection", "Canonical name", "Position", "Yahoo player ID"]
    _set_sheet_header(ws, headers)
    for row_number, record in enumerate(reference_rows, 2):
        values = [
            record["Season"],
            record["Player selection"],
            record["Canonical name"],
            record["Position"],
            record["Yahoo player ID"],
        ]
        for column, value in enumerate(values, 1):
            _write_literal(ws.cell(row_number, column), value)
    ws.auto_filter.ref = f"A1:E{len(reference_rows) + 1}"
    ws.freeze_panes = "A2"
    for column, width in {"A": 12, "B": 40, "C": 36, "D": 16, "E": 20}.items():
        ws.column_dimensions[column].width = width


def _load_template_source(annotated_path: Path, metadata_path: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, set[str]]]:
    source = load_workbook(annotated_path, read_only=True, data_only=True)
    all_ids = _metadata_membership_check(metadata_path, source)
    reference_headers, reference_records = _read_records(source["Player Reference"])
    expected_reference_headers = {"Season", "Player selection", "Canonical name", "Position", "Yahoo player ID"}
    if not expected_reference_headers.issubset(reference_headers):
        raise ValueError("Player Reference is missing one or more expected columns.")
    reference_rows = [
        {
            "Season": int(record["Season"]),
            "Player selection": _text(record["Player selection"]),
            "Canonical name": _text(record["Canonical name"]),
            "Position": _text(record["Position"]),
            "Yahoo player ID": _text(record["Yahoo player ID"]),
        }
        for _, record in reference_records
        if not _blank_row(record)
    ]
    if len(reference_rows) != 354 or len({(row["Season"], row["Yahoo player ID"]) for row in reference_rows}) != 354:
        raise ValueError("Player Reference must contain 354 unique season-specific eligible identities.")
    if {row["Season"] for row in reference_rows} != {2023, 2024}:
        raise ValueError("Player Reference must contain only the 2023 and 2024 populations.")

    bulk_records: list[dict[str, Any]] = []
    membership: dict[str, set[str]] = {"random": set(), "targeted": set()}
    for sheet_name in REVIEW_SHEETS:
        headers, records = _read_records(source[sheet_name])
        required = {
            REVIEW_ID,
            "Season",
            "Original Title",
            "Available Original Body",
            "Body-availability status",
            ADDITIONAL_INDICATOR,
            "Reviewer notes",
            *(f"Player selection {index}" for index in range(1, 7)),
        }
        missing = required - set(headers)
        if missing:
            raise ValueError(f"{sheet_name} is missing required columns: {sorted(missing)}")
        sample_type = "random" if sheet_name == "Random Review" else "targeted"
        for excel_row, record in records:
            review_id = _text(record.get(REVIEW_ID))
            if review_id:
                membership[sample_type].add(review_id)
            if _text(record.get(ADDITIONAL_INDICATOR)) != "Yes":
                continue
            bulk_records.append(
                {
                    REVIEW_ID: review_id,
                    "Review worksheet": sheet_name,
                    "Original Excel row number": excel_row,
                    "Season": int(record["Season"]),
                    "Original Title": _read_source_text(record, headers, "Original Title"),
                    "Available Original Body": _read_source_text(record, headers, "Available Original Body"),
                    "Body-availability status": record.get("Body-availability status"),
                    "Original reviewer notes": record.get("Reviewer notes"),
                    **{
                        f"Existing player selection {index}": record.get(f"Player selection {index}")
                        for index in range(1, 7)
                    },
                }
            )
    if membership["random"] | membership["targeted"] != all_ids:
        raise ValueError("Review-sheet membership differs from the evaluation metadata.")
    if len(bulk_records) != 20 or len({record[REVIEW_ID] for record in bulk_records}) != 20:
        raise ValueError(f"Expected 20 unique flagged review records; found {len(bulk_records)}.")
    return bulk_records, reference_rows, membership


def _verify_template_bytes(
    contents: bytes,
    records: list[dict[str, Any]],
    reference_rows: list[dict[str, Any]],
) -> None:
    wb = load_workbook(BytesIO(contents), read_only=False, data_only=False)
    if wb.sheetnames != ["Instructions", "Progress", "Bulk Entry", "Player Reference"]:
        raise AssertionError("Bulk-entry workbook sheets are missing or out of order.")
    headers, rows = _bulk_records(wb)
    if len(rows) != len(records):
        raise AssertionError("Bulk-entry row count differs from the flagged source records.")
    for (_, actual), expected in zip(rows, records):
        if _text(actual.get(REVIEW_ID)) != expected[REVIEW_ID]:
            raise AssertionError("Bulk-entry Review IDs differ from the source records.")
        if _find_parts(actual, headers, "Original title") != (expected.get("Original Title") or ""):
            raise AssertionError(f"Original title failed serialization verification for {expected[REVIEW_ID]}.")
        body = _find_parts(actual, headers, "Available original body")
        if body != (expected.get("Available Original Body") or ""):
            raise AssertionError(f"Original body failed serialization verification for {expected[REVIEW_ID]}.")
        for index in range(1, 7):
            if actual.get(f"Existing player selection {index}") != expected.get(f"Existing player selection {index}"):
                raise AssertionError(f"Existing selections changed for {expected[REVIEW_ID]}.")
        for field in ("Review worksheet", "Original Excel row number", "Season", "Body-availability status", "Original reviewer notes"):
            if actual.get(field) != expected.get(field):
                raise AssertionError(f"{field} changed for {expected[REVIEW_ID]}.")
        if actual.get(ADDITIONAL_PLAYERS) not in (None, ""):
            raise AssertionError("The template unexpectedly contains player-entry annotations.")
        if actual.get(COMPLETION_STATUS) != "Not started":
            raise AssertionError("A bulk-entry record did not start as Not started.")
    _, actual_reference = _read_records(wb["Player Reference"])
    actual_reference = [record for _, record in actual_reference if not _blank_row(record)]
    expected_reference = [
        {
            "Season": row["Season"],
            "Player selection": row["Player selection"],
            "Canonical name": row["Canonical name"],
            "Position": row["Position"],
            "Yahoo player ID": row["Yahoo player ID"],
        }
        for row in reference_rows
    ]
    if actual_reference != expected_reference:
        raise AssertionError("Player Reference did not round-trip exactly.")
    if not wb["Bulk Entry"].protection.sheet:
        raise AssertionError("Bulk Entry sheet is not protected against accidental source edits.")
    if not wb["Bulk Entry"].data_validations.dataValidation:
        raise AssertionError("Completion-status validation is missing.")
    if wb["Bulk Entry"].auto_filter.ref is None or wb["Player Reference"].auto_filter.ref is None:
        raise AssertionError("Bulk Entry or Player Reference is not filterable/searchable.")


def create_bulk_entry_template(
    annotated_path: Path = DEFAULT_ANNOTATED,
    output_path: Path = DEFAULT_BULK_ENTRY,
    metadata_path: Path = DEFAULT_METADATA,
    expected_flagged_count: int = 20,
) -> Path:
    annotated_path = Path(annotated_path)
    output_path = Path(output_path)
    metadata_path = Path(metadata_path)
    if output_path.exists():
        raise FileExistsError(f"Refusing to overwrite existing bulk-entry workbook: {output_path}")
    records, reference_rows, _ = _load_template_source(annotated_path, metadata_path)
    if len(records) != expected_flagged_count:
        raise ValueError(f"Expected {expected_flagged_count} flagged records, found {len(records)}.")

    wb = Workbook()
    wb.remove(wb.active)
    for sheet in ("Instructions", "Progress", "Bulk Entry", "Player Reference"):
        wb.create_sheet(sheet)
    _make_instructions(wb)
    bulk_headers, _ = _make_bulk_entry_sheet(wb, records)
    _make_progress(
        wb,
        last_row=len(records) + 1,
        status_column=get_column_letter(bulk_headers.index(COMPLETION_STATUS) + 1),
    )
    _make_reference_sheet(wb, reference_rows)
    workbook_bytes = _serialize_preserving_carriage_returns(wb)
    _verify_template_bytes(workbook_bytes, records, reference_rows)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    created = False
    try:
        with output_path.open("xb") as stream:
            created = True
            stream.write(workbook_bytes)
        _verify_template_bytes(output_path.read_bytes(), records, reference_rows)
    except Exception:
        if created:
            output_path.unlink()
        raise
    return output_path


def normalize_player_name(name: str) -> str:
    """Normalize capitalization, punctuation, and whitespace without fuzzy matching."""
    normalized = unicodedata.normalize("NFKC", name).casefold()
    without_punctuation = "".join(
        character
        for character in normalized
        if not unicodedata.category(character).startswith("P")
    )
    return " ".join(without_punctuation.split())


def split_player_entries(value: Any) -> list[str]:
    if value is None:
        return []
    return [part.strip() for part in re.split(r"[;\r\n]+", str(value)) if part.strip()]


def _player_reference_maps(records: list[dict[str, Any]]) -> tuple[dict[tuple[int, str], list[dict[str, Any]]], dict[str, list[dict[str, Any]]]]:
    by_season: dict[tuple[int, str], list[dict[str, Any]]] = defaultdict(list)
    across_seasons: dict[str, list[dict[str, Any]]] = defaultdict(list)
    seen: set[tuple[int, str, str]] = set()
    for record in records:
        season = int(record["Season"])
        player_id = _text(record["Yahoo player ID"])
        selection = _text(record["Player selection"])
        normalized = normalize_player_name(selection)
        identity = (season, player_id, selection)
        if identity in seen:
            continue
        seen.add(identity)
        item = {**record, "Season": season, "Yahoo player ID": player_id, "Player selection": selection}
        by_season[(season, normalized)].append(item)
        across_seasons[normalized].append(item)
    return by_season, across_seasons


def _row_numbers(workbook: Any) -> dict[str, tuple[str, int, dict[str, Any]]]:
    result: dict[str, tuple[str, int, dict[str, Any]]] = {}
    for sheet_name in REVIEW_SHEETS:
        headers, records = _read_records(workbook[sheet_name])
        for row_number, record in records:
            review_id = _text(record.get(REVIEW_ID))
            if review_id:
                if review_id in result:
                    raise ValueError(f"Duplicate Review ID in annotated workbook: {review_id}")
                record = dict(record)
                record["Original Title"] = _read_source_text(record, headers, "Original Title")
                record["Available Original Body"] = _read_source_text(
                    record, headers, "Available Original Body"
                )
                result[review_id] = (sheet_name, row_number, record)
    return result


def _issue(
    issues: list[Issue],
    category: str,
    *,
    review_id: str = "",
    worksheet: str = "",
    excel_row: int | str = "",
    name: str = "",
    detail: str = "",
    blocking: bool = False,
) -> None:
    issues.append(Issue(category, review_id, worksheet, excel_row, name, detail, blocking))


def _load_current_annotations(workbook: Any, reviews: dict[str, tuple[str, int, dict[str, Any]]]) -> tuple[dict[str, list[tuple[int, dict[str, Any]]]], list[tuple[Any, ...]]]:
    ws = workbook["Player Annotations"]
    headers, records = _read_records(ws)
    missing = set(PLAYER_ANNOTATION_HEADERS) - set(headers)
    if missing:
        raise ValueError(f"Player Annotations is missing columns: {sorted(missing)}")
    annotations: dict[str, list[tuple[int, dict[str, Any]]]] = defaultdict(list)
    existing_rows: list[tuple[Any, ...]] = []
    for row_number, record in records:
        if _blank_row(record):
            continue
        review_id = _text(record.get(REVIEW_ID))
        existing_rows.append(tuple(record.get(header) for header in PLAYER_ANNOTATION_HEADERS))
        if review_id not in reviews:
            continue
        annotations[review_id].append((row_number, record))
    return annotations, existing_rows


def _audit_existing_annotations(
    workbook: Any,
    reviews: dict[str, tuple[str, int, dict[str, Any]]],
    reference_by_season: dict[tuple[int, str], list[dict[str, Any]]],
    annotations: dict[str, list[tuple[int, dict[str, Any]]]],
) -> list[Issue]:
    issues: list[Issue] = []
    for review_id, (sheet_name, row_number, record) in reviews.items():
        season = int(record["Season"])
        known: dict[str, tuple[str, int]] = {}
        uncertain = bool(_text(record.get("Uncertain reference(s)")))
        confirmed = False
        for index in range(1, 7):
            selection = _text(record.get(f"Player selection {index}"))
            if not selection:
                continue
            matches = reference_by_season.get((season, normalize_player_name(selection)), [])
            ids = {item["Yahoo player ID"] for item in matches}
            if len(ids) != 1:
                _issue(
                    issues,
                    "PREEXISTING_INVALID_INLINE_SELECTION",
                    review_id=review_id,
                    worksheet=sheet_name,
                    excel_row=row_number,
                    name=selection,
                    detail="Existing inline selection cannot be uniquely resolved in the season-specific Player Reference.",
                )
                continue
            player_id = next(iter(ids))
            confirmed = True
            if player_id in known:
                _issue(
                    issues,
                    "PREEXISTING_DUPLICATE_SELECTION",
                    review_id=review_id,
                    worksheet=sheet_name,
                    excel_row=row_number,
                    name=selection,
                    detail=f"Duplicate confirmed player also appears in {known[player_id][0]} at Excel row {known[player_id][1]}.",
                )
            else:
                known[player_id] = (f"inline selection {index}", row_number)

        for annotation_row, annotation in annotations.get(review_id, []):
            selection = _text(annotation.get("Player selection"))
            certainty = _text(annotation.get("Certainty"))
            if certainty == "Uncertain":
                uncertain = True
            if certainty == "Confirmed":
                confirmed = True
            if selection:
                matches = reference_by_season.get((season, normalize_player_name(selection)), [])
                ids = {item["Yahoo player ID"] for item in matches}
                if len(ids) != 1:
                    _issue(
                        issues,
                        "PREEXISTING_INVALID_OVERFLOW_SELECTION",
                        review_id=review_id,
                        worksheet="Player Annotations",
                        excel_row=annotation_row,
                        name=selection,
                        detail="Existing overflow selection cannot be uniquely resolved in the review season.",
                    )
                    continue
                player_id = next(iter(ids))
                if player_id in known:
                    _issue(
                        issues,
                        "PREEXISTING_DUPLICATE_SELECTION",
                        review_id=review_id,
                        worksheet="Player Annotations",
                        excel_row=annotation_row,
                        name=selection,
                        detail=f"Player identity already appears in {known[player_id][0]} at Excel row {known[player_id][1]}.",
                    )
                else:
                    known[player_id] = ("overflow annotation", annotation_row)
            reference_type = _text(annotation.get("Reference type"))
            if reference_type not in REFERENCE_TYPES:
                _issue(
                    issues,
                    "PREEXISTING_INVALID_REFERENCE_TYPE",
                    review_id=review_id,
                    worksheet="Player Annotations",
                    excel_row=annotation_row,
                    name=selection,
                    detail=f"Unsupported reference type: {reference_type!r}.",
                )

        conclusion = _text(record.get("Reviewer conclusion"))
        conflict = (
            (conclusion == "No eligible player mentioned" and (confirmed or uncertain))
            or (conclusion == "Confirmed eligible mention(s)" and (not confirmed or uncertain))
            or (conclusion == "Confirmed + uncertain reference(s)" and (not confirmed or not uncertain))
            or (conclusion == "Uncertain (no confirmed eligible player)" and (confirmed or not uncertain))
        )
        if conflict:
            _issue(
                issues,
                "PREEXISTING_CONCLUSION_CONFLICT",
                review_id=review_id,
                worksheet=sheet_name,
                excel_row=row_number,
                detail=f"Reviewer conclusion {conclusion!r} conflicts with the existing confirmed/uncertain annotations.",
            )
    return issues


def _bulk_reference_records(workbook: Any) -> list[dict[str, Any]]:
    _, records = _read_records(workbook["Player Reference"])
    return [
        {
            "Season": int(record["Season"]),
            "Player selection": _text(record["Player selection"]),
            "Canonical name": _text(record["Canonical name"]),
            "Position": _text(record["Position"]),
            "Yahoo player ID": _text(record["Yahoo player ID"]),
        }
        for _, record in records
        if not _blank_row(record)
    ]


def _validate_bulk_input(
    annotated: Any,
    bulk: Any,
    reviews: dict[str, tuple[str, int, dict[str, Any]]],
    reference_rows: list[dict[str, Any]],
    existing_annotations: dict[str, list[tuple[int, dict[str, Any]]]],
    issues: list[Issue],
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, str], dict[str, str]]:
    headers, bulk_rows = _bulk_records(bulk)
    expected = {
        review_id
        for review_id, (_, _, record) in reviews.items()
        if _text(record.get(ADDITIONAL_INDICATOR)) == "Yes"
    }
    submitted = [_text(record.get(REVIEW_ID)) for _, record in bulk_rows]
    if len(submitted) != len(set(submitted)):
        _issue(issues, "DUPLICATE_BULK_REVIEW_ID", detail="Bulk Entry contains duplicate Review IDs.", blocking=True)
    if set(submitted) != expected:
        _issue(
            issues,
            "BULK_MEMBERSHIP_MISMATCH",
            detail=f"Bulk Entry IDs do not match the currently flagged set; missing={sorted(expected-set(submitted))}, extra={sorted(set(submitted)-expected)}.",
            blocking=True,
        )
    if len(expected) != 20:
        _issue(
            issues,
            "FLAGGED_RECORD_COUNT_CHANGED",
            detail=f"Annotated workbook currently has {len(expected)} flagged rows; expected 20.",
            blocking=True,
        )

    bulk_reference = _bulk_reference_records(bulk)
    if bulk_reference != reference_rows:
        _issue(
            issues,
            "PLAYER_REFERENCE_CHANGED",
            worksheet="Player Reference",
            detail="Bulk-entry Player Reference differs from the original annotated workbook.",
            blocking=True,
        )

    reference_by_season, reference_all = _player_reference_maps(reference_rows)
    resolved_by_review: dict[str, list[dict[str, Any]]] = defaultdict(list)
    bulk_notes: dict[str, str] = {}
    target_status: dict[str, str] = {}
    seen_bulk_ids: dict[str, dict[str, str]] = defaultdict(dict)
    body_headers = [header for header in headers if header == "Available original body" or header.startswith("Available original body (part ")]
    title_headers = [header for header in headers if header == "Original title" or header.startswith("Original title (part ")]

    for bulk_row_number, record in bulk_rows:
        review_id = _text(record.get(REVIEW_ID))
        if review_id not in reviews:
            _issue(
                issues,
                "UNKNOWN_BULK_REVIEW_ID",
                review_id=review_id,
                worksheet="Bulk Entry",
                excel_row=bulk_row_number,
                detail="Review ID is not in the original annotated workbook.",
                blocking=True,
            )
            continue
        source_sheet, source_row, source = reviews[review_id]
        for field, expected_value in (
            ("Review worksheet", source_sheet),
            ("Original Excel row number", source_row),
            ("Season", int(source["Season"])),
            ("Body-availability status", source.get("Body-availability status")),
            ("Original reviewer notes", source.get("Reviewer notes")),
        ):
            if record.get(field) != expected_value:
                _issue(
                    issues,
                    "BULK_SOURCE_FIELD_CHANGED",
                    review_id=review_id,
                    worksheet="Bulk Entry",
                    excel_row=bulk_row_number,
                    name=field,
                    detail=f"Bulk-entry value does not match the annotated workbook (original Excel row {source_row}).",
                    blocking=True,
                )
        if _normalize_excel_text(_find_parts(record, headers, "Original title")) != _normalize_excel_text(source.get("Original Title")):
            _issue(
                issues,
                "BULK_TITLE_CHANGED",
                review_id=review_id,
                worksheet="Bulk Entry",
                excel_row=bulk_row_number,
                detail="Original title differs from the annotated workbook.",
                blocking=True,
            )
        if _normalize_excel_text(_find_parts(record, headers, "Available original body")) != _normalize_excel_text(source.get("Available Original Body")):
            _issue(
                issues,
                "BULK_BODY_CHANGED",
                review_id=review_id,
                worksheet="Bulk Entry",
                excel_row=bulk_row_number,
                detail="Concatenated body parts differ from the annotated workbook.",
                blocking=True,
            )
        for index in range(1, 7):
            field = f"Existing player selection {index}"
            if record.get(field) != source.get(f"Player selection {index}"):
                _issue(
                    issues,
                    "BULK_EXISTING_SELECTION_CHANGED",
                    review_id=review_id,
                    worksheet="Bulk Entry",
                    excel_row=bulk_row_number,
                    name=field,
                    detail="Existing player selections are read-only and must match the source workbook.",
                    blocking=True,
                )

        status = _text(record.get(COMPLETION_STATUS))
        target_status[review_id] = status
        bulk_notes[review_id] = _text(record.get(ADDITIONAL_NOTES))
        if status != "Complete":
            _issue(
                issues,
                "BULK_RECORD_INCOMPLETE",
                review_id=review_id,
                worksheet="Bulk Entry",
                excel_row=bulk_row_number,
                detail=f"Completion status is {status or '<blank>'}, not Complete.",
                blocking=True,
            )
        season = int(source["Season"])
        for name in split_player_entries(record.get(ADDITIONAL_PLAYERS)):
            normalized = normalize_player_name(name)
            prior_name = seen_bulk_ids[review_id].get("name:" + normalized)
            if prior_name is not None:
                _issue(
                    issues,
                    "DUPLICATE_BULK_NAME",
                    review_id=review_id,
                    worksheet="Bulk Entry",
                    excel_row=bulk_row_number,
                    name=name,
                    detail=f"Duplicate normalized name in this record (previous entry {prior_name!r}).",
                    blocking=True,
                )
                continue
            seen_bulk_ids[review_id]["name:" + normalized] = name

            current_matches = reference_by_season.get((season, normalized), [])
            unique_current = {item["Yahoo player ID"]: item for item in current_matches}
            if len(unique_current) > 1:
                options = sorted(item["Player selection"] for item in unique_current.values())
                _issue(
                    issues,
                    "AMBIGUOUS_NAME",
                    review_id=review_id,
                    worksheet="Bulk Entry",
                    excel_row=bulk_row_number,
                    name=name,
                    detail=f"Matches multiple eligible identities for season {season}: {options}.",
                    blocking=True,
                )
                continue
            if not unique_current:
                other_season_matches = reference_all.get(normalized, [])
                if other_season_matches:
                    seasons = sorted({item["Season"] for item in other_season_matches})
                    category = "WRONG_SEASON_PLAYER"
                    detail = f"Name is present in Player Reference for season(s) {seasons}, not season {season}."
                else:
                    category = "UNRECOGNIZED_NAME"
                    detail = f"Name does not resolve to an eligible player in season {season}."
                _issue(
                    issues,
                    category,
                    review_id=review_id,
                    worksheet="Bulk Entry",
                    excel_row=bulk_row_number,
                    name=name,
                    detail=detail,
                    blocking=True,
                )
                continue

            player = next(iter(unique_current.values()))
            player_id = player["Yahoo player ID"]
            if "id:" + player_id in seen_bulk_ids[review_id]:
                _issue(
                    issues,
                    "DUPLICATE_BULK_PLAYER",
                    review_id=review_id,
                    worksheet="Bulk Entry",
                    excel_row=bulk_row_number,
                    name=name,
                    detail=f"Resolves to the same player as {seen_bulk_ids[review_id]['id:' + player_id]!r} in this bulk entry.",
                    blocking=True,
                )
                continue
            seen_bulk_ids[review_id]["id:" + player_id] = name

            existing_selections: list[str] = [
                _text(source.get(f"Player selection {index}"))
                for index in range(1, 7)
                if _text(source.get(f"Player selection {index}"))
            ]
            existing_selections.extend(
                _text(annotation.get("Player selection"))
                for _, annotation in existing_annotations.get(review_id, [])
                if _text(annotation.get("Player selection"))
            )
            existing_ids: set[str] = set()
            for existing_selection in existing_selections:
                matches = reference_by_season.get((season, normalize_player_name(existing_selection)), [])
                ids = {item["Yahoo player ID"] for item in matches}
                if len(ids) == 1:
                    existing_ids.update(ids)
            if player_id in existing_ids:
                _issue(
                    issues,
                    "DUPLICATE_WITH_EXISTING_ANNOTATION",
                    review_id=review_id,
                    worksheet="Bulk Entry",
                    excel_row=bulk_row_number,
                    name=name,
                    detail="Player is already selected inline or present in an existing overflow annotation.",
                    blocking=True,
                )
                continue
            resolved_by_review[review_id].append(
                {"player_id": player_id, "player_selection": player["Player selection"]}
            )

    return resolved_by_review, bulk_notes, target_status


def _add_bulk_notes_column(workbook: Any, notes: dict[str, str]) -> None:
    for sheet_name in REVIEW_SHEETS:
        ws = workbook[sheet_name]
        headers = [cell.value for cell in ws[1]]
        if ADDITIONAL_NOTES in headers:
            column = headers.index(ADDITIONAL_NOTES) + 1
        else:
            column = ws.max_column + 1
            header = ws.cell(1, column, ADDITIONAL_NOTES)
            if ws.max_column > 1:
                previous = ws.cell(1, column - 1)
                if previous.has_style:
                    header._style = copy(previous._style)
            header.font = Font(bold=True, color="FFFFFF")
            header.fill = PatternFill("solid", fgColor="244062")
            header.alignment = Alignment(wrap_text=True)
            ws.column_dimensions[get_column_letter(column)].width = 42
        id_column = headers.index(REVIEW_ID) + 1
        for row_number in range(2, ws.max_row + 1):
            review_id = _text(ws.cell(row_number, id_column).value)
            if review_id in notes and notes[review_id]:
                cell = ws.cell(row_number, column)
                _write_literal(cell, notes[review_id])
                cell.alignment = Alignment(wrap_text=True, vertical="top")


def _next_group_numbers(existing: list[tuple[int, dict[str, Any]]], count: int) -> list[int]:
    used: set[int] = set()
    for _, record in existing:
        raw = record.get("Mention group")
        if isinstance(raw, (int, float)) and int(raw) == raw:
            used.add(int(raw))
        elif _text(raw).isdigit():
            used.add(int(_text(raw)))
    next_number = 1
    result = []
    while len(result) < count:
        if next_number not in used:
            result.append(next_number)
        next_number += 1
    return result


def _extend_reference_validation(ws: Any) -> None:
    formula = f'"{",".join(REFERENCE_TYPES)}"'
    for validation in ws.data_validations.dataValidation:
        if validation.type == "list" and validation.formula1 and "F2:F" in str(validation.sqref):
            validation.formula1 = formula
            return
    validation = DataValidation(type="list", formula1=formula, allow_blank=True)
    ws.add_data_validation(validation)
    validation.add("F2:F1048576")


def _append_annotations(
    workbook: Any,
    additions: dict[str, list[dict[str, Any]]],
    reviews: dict[str, tuple[str, int, dict[str, Any]]],
    annotations: dict[str, list[tuple[int, dict[str, Any]]]],
) -> None:
    ws = workbook["Player Annotations"]
    headers = [cell.value for cell in ws[1]]
    column = {header: index + 1 for index, header in enumerate(headers)}
    last_nonblank = 1
    for row_number in range(2, ws.max_row + 1):
        if any(ws.cell(row_number, col).value not in (None, "") for col in range(1, len(headers) + 1)):
            last_nonblank = row_number
    output_row = last_nonblank + 1
    for review_id, players in additions.items():
        if not players:
            continue
        groups = _next_group_numbers(annotations.get(review_id, []), len(players))
        season = int(reviews[review_id][2]["Season"])
        for player, group in zip(players, groups):
            values = {
                "Review ID": review_id,
                "Mention group": group,
                "Season": season,
                "Certainty": "Confirmed",
                "Player selection": player["player_selection"],
                "Reference type": UNSPECIFIED_REFERENCE_TYPE,
                "Available-text quote (optional)": None,
                "Candidate / context notes (optional)": None,
            }
            for header, value in values.items():
                _write_literal(ws.cell(output_row, column[header]), value)
            output_row += 1

    _extend_reference_validation(ws)
    for table in ws.tables.values():
        table.ref = f"A1:H{max(2, output_row - 1)}"
        if table.autoFilter:
            table.autoFilter.ref = table.ref


def _reconcile_indicators(
    workbook: Any,
    additions: dict[str, list[dict[str, Any]]],
    reviews: dict[str, tuple[str, int, dict[str, Any]]],
    existing_annotations: dict[str, list[tuple[int, dict[str, Any]]]],
    bulk_ids: set[str],
) -> None:
    for review_id, (sheet_name, row_number, _) in reviews.items():
        if review_id not in bulk_ids:
            continue
        ws = workbook[sheet_name]
        headers = [cell.value for cell in ws[1]]
        indicator_column = headers.index(ADDITIONAL_INDICATOR) + 1
        has_annotations = bool(additions[review_id]) or bool(existing_annotations.get(review_id))
        _write_literal(ws.cell(row_number, indicator_column), "Yes" if has_annotations else "No")


def _annotation_snapshot(workbook: Any) -> list[tuple[Any, ...]]:
    _, records = _read_records(workbook["Player Annotations"])
    return [
        tuple(record.get(header) for header in PLAYER_ANNOTATION_HEADERS)
        for _, record in records
        if not _blank_row(record)
    ]


def _sheet_value_snapshot(ws: Any) -> list[tuple[Any, ...]]:
    return [tuple(row) for row in ws.iter_rows(values_only=True)]


def _write_exclusive(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    created = False
    try:
        with path.open("xb") as stream:
            created = True
            stream.write(data)
    except Exception:
        if created:
            path.unlink(missing_ok=True)
        raise
    return path


def _versioned_path(path: Path) -> Path:
    if not path.exists():
        return path
    for version in range(2, 10_000):
        candidate = path.with_name(f"{path.stem}_v{version}{path.suffix}")
        if not candidate.exists():
            return candidate
    raise FileExistsError(f"Could not allocate a versioned output name for {path}.")


def _validation_report_bytes(issues: list[Issue]) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Validation Report"
    headers = ["Category", "Review ID", "Review worksheet", "Excel row", "Entered name", "Details", "Blocks consolidation"]
    _set_sheet_header(ws, headers)
    if issues:
        for row_number, issue in enumerate(issues, 2):
            values = [
                issue.category,
                issue.review_id,
                issue.worksheet,
                issue.excel_row,
                issue.name,
                issue.detail,
                "Yes" if issue.blocking else "No",
            ]
            for column, value in enumerate(values, 1):
                _write_literal(ws.cell(row_number, column), value)
                ws.cell(row_number, column).alignment = Alignment(wrap_text=True, vertical="top")
            ws.row_dimensions[row_number].height = 42
    else:
        ws["A2"] = "No validation issues found."
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:G{max(2, len(issues) + 1)}"
    for column, width in {"A": 36, "B": 38, "C": 24, "D": 14, "E": 32, "F": 100, "G": 22}.items():
        ws.column_dimensions[column].width = width
    contents = BytesIO()
    wb.save(contents)
    return contents.getvalue()


def _build_consolidated_bytes(
    annotated_path: Path,
    reviews: dict[str, tuple[str, int, dict[str, Any]]],
    additions: dict[str, list[dict[str, Any]]],
    notes: dict[str, str],
    existing_annotations: dict[str, list[tuple[int, dict[str, Any]]]],
    source_annotation_snapshot: list[tuple[Any, ...]],
    bulk_ids: set[str],
) -> bytes:
    workbook = load_workbook(annotated_path, data_only=False)
    preserved_sheets = {
        sheet_name: _sheet_value_snapshot(workbook[sheet_name])
        for sheet_name in ("Player Reference", "Sampling Metadata", "Progress")
    }
    _append_annotations(workbook, additions, reviews, existing_annotations)
    _reconcile_indicators(workbook, additions, reviews, existing_annotations, bulk_ids)
    _add_bulk_notes_column(workbook, notes)
    result = _serialize_preserving_carriage_returns(workbook)
    verification = load_workbook(BytesIO(result), read_only=False, data_only=False)
    saved_annotations = _annotation_snapshot(verification)
    if saved_annotations[: len(source_annotation_snapshot)] != source_annotation_snapshot:
        raise AssertionError("Existing Player Annotations changed in the consolidated workbook.")
    final_reviews = _row_numbers(verification)
    if set(final_reviews) != set(reviews):
        raise AssertionError("Review IDs or sample membership changed in the consolidated workbook.")
    for review_id, (_, _, original) in reviews.items():
        original_sheet = reviews[review_id][0]
        sheet_name = final_reviews[review_id][0]
        if sheet_name != original_sheet:
            raise AssertionError(f"Review worksheet changed for {review_id}.")
        output = verification[sheet_name]
        headers = [cell.value for cell in output[1]]
        id_column = headers.index(REVIEW_ID) + 1
        output_row = next(
            row
            for row in range(2, output.max_row + 1)
            if _text(output.cell(row, id_column).value) == review_id
        )
        output_record = {header: output.cell(output_row, index + 1).value for index, header in enumerate(headers)}
        unchanged_fields = (
            "Season",
            "Subreddit",
            "Reddit Post ID",
            "Timestamp (UTC)",
            "Body-availability status",
            "Reviewer conclusion",
            "Uncertain reference(s)",
            "Reviewer notes",
            *(f"Player selection {index}" for index in range(1, 7)),
        )
        for field in ("Original Title", "Available Original Body"):
            if _read_source_text(output_record, headers, field) != original.get(field):
                raise AssertionError(f"{field} changed for {review_id} in consolidated workbook.")
        for field in unchanged_fields:
            if field in headers and output_record.get(field) != original.get(field):
                raise AssertionError(f"{field} changed for {review_id} in consolidated workbook.")
        indicator = output.cell(output_row, headers.index(ADDITIONAL_INDICATOR) + 1).value
        if review_id in bulk_ids:
            expected_indicator = (
                "Yes"
                if additions.get(review_id) or existing_annotations.get(review_id)
                else "No"
            )
        else:
            expected_indicator = original.get(ADDITIONAL_INDICATOR)
        if indicator != expected_indicator:
            raise AssertionError(f"Additional-player indicator did not reconcile for {review_id}.")
    for sheet_name, expected_values in preserved_sheets.items():
        if _sheet_value_snapshot(verification[sheet_name]) != expected_values:
            raise AssertionError(f"{sheet_name} changed in the consolidated workbook.")
    return result


def process_bulk_entry(
    annotated_path: Path,
    bulk_path: Path,
    output_path: Path | None = None,
    report_path: Path | None = None,
    metadata_path: Path = DEFAULT_METADATA,
) -> ProcessResult:
    annotated_path = Path(annotated_path)
    bulk_path = Path(bulk_path)
    metadata_path = Path(metadata_path)
    if not annotated_path.is_file() or not bulk_path.is_file():
        raise FileNotFoundError("Both the annotated workbook and completed bulk-entry workbook must exist.")
    if annotated_path.resolve() == bulk_path.resolve():
        raise ValueError("Annotated and bulk-entry paths must be different files.")
    output_path = Path(output_path) if output_path is not None else _versioned_path(DEFAULT_CONSOLIDATED)
    report_path = Path(report_path) if report_path is not None else _versioned_path(
        DEFAULT_BULK_ENTRY.with_name("Player_Matching_Bulk_Entry_Validation.xlsx")
    )
    if output_path.resolve() in {annotated_path.resolve(), bulk_path.resolve()}:
        raise ValueError("Consolidated output must not overwrite an input workbook.")
    if report_path.resolve() in {annotated_path.resolve(), bulk_path.resolve()}:
        raise ValueError("Validation report must not overwrite an input workbook.")
    if output_path.exists():
        raise FileExistsError(f"Refusing to overwrite existing consolidated workbook: {output_path}")
    if report_path.exists():
        raise FileExistsError(f"Refusing to overwrite existing validation report: {report_path}")
    if output_path.resolve() == report_path.resolve():
        raise ValueError("Consolidated workbook and validation report must use different paths.")

    source = load_workbook(annotated_path, data_only=False)
    _metadata_membership_check(metadata_path, source)
    reviews = _row_numbers(source)
    reference_rows = [
        {
            "Season": int(record["Season"]),
            "Player selection": _text(record["Player selection"]),
            "Canonical name": _text(record["Canonical name"]),
            "Position": _text(record["Position"]),
            "Yahoo player ID": _text(record["Yahoo player ID"]),
        }
        for _, record in _read_records(source["Player Reference"])[1]
        if not _blank_row(record)
    ]
    reference_by_season, _ = _player_reference_maps(reference_rows)
    existing_annotations, source_annotation_snapshot = _load_current_annotations(source, reviews)

    issues = _audit_existing_annotations(source, reviews, reference_by_season, existing_annotations)
    additions, notes, target_status = _validate_bulk_input(
        source,
        load_workbook(bulk_path, read_only=True, data_only=True),
        reviews,
        reference_rows,
        existing_annotations,
        issues,
    )
    blocking = any(issue.blocking for issue in issues)
    report_bytes = _validation_report_bytes(issues)
    output_bytes: bytes | None = None
    if not blocking:
        output_bytes = _build_consolidated_bytes(
            annotated_path,
            reviews,
            additions,
            notes,
            existing_annotations,
            source_annotation_snapshot,
            set(target_status),
        )
    report_created = False
    try:
        _write_exclusive(report_path, report_bytes)
        report_created = True
        if output_bytes is not None:
            _write_exclusive(output_path, output_bytes)
    except Exception:
        if report_created:
            report_path.unlink()
        raise
    return ProcessResult(
        consolidated_path=output_path if output_bytes is not None else None,
        validation_report_path=report_path,
        issues=issues,
    )


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    create_parser = subparsers.add_parser("create-template", help="Create the blank 20-record bulk-entry workbook.")
    create_parser.add_argument("--annotated", type=Path, default=DEFAULT_ANNOTATED)
    create_parser.add_argument("--metadata", type=Path, default=DEFAULT_METADATA)
    create_parser.add_argument("--output", type=Path, default=DEFAULT_BULK_ENTRY)
    process_parser = subparsers.add_parser("process", help="Validate a completed bulk-entry workbook and create outputs.")
    process_parser.add_argument("--annotated", type=Path, default=DEFAULT_ANNOTATED)
    process_parser.add_argument("--bulk", type=Path, required=True)
    process_parser.add_argument("--metadata", type=Path, default=DEFAULT_METADATA)
    process_parser.add_argument("--output", type=Path)
    process_parser.add_argument("--report", type=Path)
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    if args.command == "create-template":
        print(create_bulk_entry_template(args.annotated, args.output, args.metadata))
        return
    result = process_bulk_entry(
        annotated_path=args.annotated,
        bulk_path=args.bulk,
        output_path=args.output,
        report_path=args.report,
        metadata_path=args.metadata,
    )
    print(f"Validation report: {result.validation_report_path}")
    if result.consolidated_path is None:
        print("Blocking issues remain; no consolidated workbook was created.")
        raise SystemExit(2)
    print(f"Consolidated workbook: {result.consolidated_path}")


if __name__ == "__main__":
    main()
