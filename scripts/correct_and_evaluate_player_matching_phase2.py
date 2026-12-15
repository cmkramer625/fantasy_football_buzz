"""Apply approved annotation corrections and evaluate frozen matchers."""

from __future__ import annotations

import csv
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill

if __package__:
    from . import evaluate_player_matching as evaluation
    from . import refine_player_matching_phase1 as phase1
    from .player_matching_bulk_entry import _serialize_preserving_carriage_returns
else:
    import evaluate_player_matching as evaluation
    import refine_player_matching_phase1 as phase1
    from player_matching_bulk_entry import _serialize_preserving_carriage_returns


ROOT = Path(__file__).resolve().parents[1]
OUTPUT_BASE = ROOT / "data" / "manual_validation" / "player_matching_refinement_phase2_v1"
PHASE1_DIR = ROOT / "data" / "manual_validation" / "player_matching_refinement_phase1_v1_v2"
V3_DIR = ROOT / "data" / "manual_validation" / "player_matching_evaluation_v3"
ORIGINAL_WORKBOOK = ROOT / "data" / "manual_validation" / "Player_Matching_Blind_Review_Consolidated.xlsx"
INPUT_FILENAMES = evaluation.INPUT_FILENAMES
CORRECTION_A_ID = "T-2024-DynastyFF-1ex5f7p"
CORRECTION_B_ID = "R-2023-fantasyfootball-161ge81"
JUSTIN_FIELDS_ID = "33399"
ANTHONY_RICHARDSON_ID = "40040"
DAVID_NJOKU_ID = "30142"
AJ_BROWN_ID = "31883"
BIJAN_ROBINSON_ID = "40055"

PROPOSED_ALIASES = [
    {
        "alias_text": "CMC",
        "canonical_name": "Christian McCaffrey",
        "seasons": [2023, 2024],
        "category": "Established nickname / initials",
        "capitalization": "Observed as both CMC and cmc; uppercase-only matching would miss evidence.",
        "context": "Require football/fantasy context or nearby player/position evidence.",
        "restrictions": "Unicode-aware token boundaries; do not match inside longer tokens; require a football-context guard.",
        "risk": "Medium: common acronym with non-football meanings; lowercase use increases ambiguity.",
        "confidence_tier": "Context-dependent nickname or abbreviation",
        "conflicts": "Common acronym (including measurement and organization uses); unrelated initialisms.",
    },
    {
        "alias_text": "AJB",
        "canonical_name": "A.J. Brown",
        "seasons": [2023, 2024],
        "category": "Initial-based abbreviation",
        "capitalization": "Observed uppercase AJB; require uppercase spelling.",
        "context": "Require an NFL/fantasy context or a comparison with another player.",
        "restrictions": "Token boundaries; uppercase-only; contextual guard; preserve distinct AJ Brown full-name handling.",
        "risk": "Medium: initials may refer to other people or organizations.",
        "confidence_tier": "Context-dependent nickname or abbreviation",
        "conflicts": "AJB can be initials for unrelated people, organizations, or terms.",
    },
    {
        "alias_text": "Jettas",
        "canonical_name": "Justin Jefferson",
        "seasons": [2023, 2024],
        "category": "Established player nickname",
        "capitalization": "Observed title-case Jettas; case-insensitive only with a football-context guard.",
        "context": "Require NFL/fantasy context or nearby player names.",
        "restrictions": "Token boundaries; football-context guard; do not infer from a partial spelling.",
        "risk": "Low to medium in fantasy-football text; higher without domain context.",
        "confidence_tier": "Context-dependent nickname or abbreviation",
        "conflicts": "May refer to other nicknames or a non-player term outside football discussion.",
    },
    {
        "alias_text": "Zeke",
        "canonical_name": "Ezekiel Elliott",
        "seasons": [2023, 2024],
        "category": "Established player nickname",
        "capitalization": "Observed capitalized Zeke; capitalization plus Dallas/NFL/fantasy context is recommended.",
        "context": "The supporting sentence explicitly says he is back in Dallas.",
        "restrictions": "Token boundaries; require football context and preferably team/player context.",
        "risk": "Medium: common personal nickname outside football.",
        "confidence_tier": "Context-dependent nickname or abbreviation",
        "conflicts": "Other people can use Zeke as a personal nickname.",
    },
    {
        "alias_text": "Marquise Brown",
        "canonical_name": "Hollywood Brown",
        "seasons": [2023],
        "category": "Alternate full name / Yahoo display-name variant",
        "capitalization": "Case-insensitive exact full phrase with token boundaries.",
        "context": "Exact two-token proper name; confirm season-specific Yahoo identity.",
        "restrictions": "Exact normalized full phrase only; no surname-only or fuzzy expansion.",
        "risk": "Low in NFL text; validate season ID and avoid resolving other people with the same name.",
        "confidence_tier": "Deterministic full-name or exact spelling variant",
        "conflicts": "Possible non-NFL namesakes; no normalized name collision found in the broad Yahoo season population.",
    },
    {
        "alias_text": "Gabriel Davis",
        "canonical_name": "Gabe Davis",
        "seasons": [2023, 2024],
        "category": "Alternate full name",
        "capitalization": "Case-insensitive exact full phrase with token boundaries.",
        "context": "Exact two-token proper name in an NFL player table.",
        "restrictions": "Exact normalized full phrase only; no fuzzy expansion.",
        "risk": "Low in NFL context; possible namesake risk outside football.",
        "confidence_tier": "Deterministic full-name or exact spelling variant",
        "conflicts": "Possible non-NFL namesakes; no normalized name collision found in the broad Yahoo season population.",
    },
    {
        "alias_text": "Chigozeim Okonkwo",
        "canonical_name": "Chig Okonkwo",
        "seasons": [2023, 2024],
        "category": "Explicit spelling variant",
        "capitalization": "Case-insensitive exact phrase with token boundaries.",
        "context": "The post also names other Titans players and draft information.",
        "restrictions": "Register only this observed spelling; do not add edit-distance or fuzzy matching.",
        "risk": "Low to medium: typo mapping is supported by context but should remain a reviewed explicit rule.",
        "confidence_tier": "Deterministic full-name or exact spelling variant",
        "conflicts": "A user could independently have a similar misspelling; mapping is restricted to this exact two-token spelling.",
    },
]


class Phase2Error(RuntimeError):
    """Raised when an authorized correction or validation gate fails."""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _git_status() -> str:
    result = subprocess.run(
        ["git", "-C", str(ROOT), "status", "--short", "--branch"],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout


def _hash_paths() -> dict[str, str]:
    names = [
        "notebooks/05_Player_Identification.ipynb",
        ".github/copilot-instructions.md",
        "scripts/evaluate_player_matching.py",
        "scripts/export_player_matching_blind_review.py",
        "scripts/player_matching_bulk_entry.py",
        "scripts/refine_player_matching_phase1.py",
        "tests/test_player_matching_evaluation.py",
        "tests/test_player_matching_bulk_entry.py",
        "tests/test_player_matching_refinement_phase1.py",
        "data/manual_validation/Player_Matching_Blind_Review_Consolidated.xlsx",
        "data/manual_validation/Player_Matching_Evaluation_Metadata.json",
        "data/manual_validation/Player_Matching_Evidence.json",
        "data/manual_validation/Player_Matching_Consolidation_Audit.json",
        "data/manual_validation/Player_Matching_Bulk_Entry_Validation.xlsx",
        "data/manual_validation/player_matching_evaluation_v3/Player_Matching_Evaluation_Metrics.json",
        "data/manual_validation/player_matching_evaluation_v3/Player_Matching_Evaluation_Error_Records.csv",
        "data/manual_validation/player_matching_evaluation_v3/Player_Matching_Evaluation_Report.xlsx",
        "data/manual_validation/player_matching_evaluation_v3/Player_Matching_Evaluation_Reproducibility.json",
        "data/manual_validation/player_matching_refinement_phase1_v1_v2/Phase1_Baseline_State.json",
        "data/manual_validation/player_matching_refinement_phase1_v1_v2/Phase1_Refinement_Report.xlsx",
        "data/manual_validation/player_matching_refinement_phase1_v1_v2/Phase1_Candidate_Evaluation_Metrics.json",
        "data/manual_validation/player_matching_refinement_phase1_v1_v2/Phase1_Pair_Changes.csv",
        "data/manual_validation/player_matching_refinement_phase1_v1_v2/Phase1_Candidate_Prediction_Evidence.json",
        "data/manual_validation/player_matching_refinement_phase1_v1_v2/Phase1_Reproducibility.json",
    ]
    metadata = json.loads(
        (ROOT / "data/manual_validation/Player_Matching_Evaluation_Metadata.json").read_text(
            encoding="utf-8"
        )
    )
    for relative in metadata["current_development_input_sha256"]:
        if "2025" in relative:
            raise Phase2Error("Development metadata unexpectedly references a 2025 input.")
        if relative.startswith(("reddit_output/", "yahoo_adp_output/")):
            names.append(relative)
    paths = {name: ROOT / name for name in names}
    missing = [name for name, path in paths.items() if not path.is_file()]
    if missing:
        raise Phase2Error(f"Required preserved input is missing: {missing}.")
    return {name: _sha256(path) for name, path in paths.items()}


def _allocate_output_dir(base: Path) -> Path:
    for version in range(1, 10_000):
        candidate = base if version == 1 else base.with_name(f"{base.name}_v{version}")
        try:
            candidate.mkdir(parents=True, exist_ok=False)
            ignored = subprocess.run(
                ["git", "-C", str(ROOT), "check-ignore", "-q", str(candidate)],
                check=False,
            )
            if ignored.returncode != 0:
                raise Phase2Error(f"Output directory is not Git-ignored: {candidate}.")
            return candidate
        except FileExistsError:
            continue
    raise FileExistsError(f"Could not allocate a new output directory under {base}.")


def _review_row(context: dict[str, Any], review_id: str, sheet: str, row_number: int) -> dict[str, Any]:
    row = context["review_by_id"].get(review_id)
    if row is None:
        raise Phase2Error(f"Authorized review ID is missing: {review_id}.")
    if row["worksheet"] != sheet or row["original_row"] != row_number:
        raise Phase2Error(
            f"Review location mismatch for {review_id}: "
            f"{row['worksheet']} row {row['original_row']}."
        )
    return row


def _unique_player_id(
    context: dict[str, Any], season: int, selection: str, expected_id: str
) -> str:
    matches = context["reference_by_selection"].get((season, selection), [])
    if len(matches) != 1 or matches[0]["player_id"] != expected_id:
        raise Phase2Error(
            f"Season-specific reference identity mismatch for {selection} ({season})."
        )
    return expected_id


def _append_note(existing: Any, note: str) -> str:
    original = "" if existing is None else str(existing)
    return f"{original.rstrip()}\n\n{note}".strip() if original.strip() else note


def _apply_annotation_corrections(
    workbook: Any,
    context: dict[str, Any],
    correction_date: str,
) -> list[dict[str, Any]]:
    a = _review_row(context, CORRECTION_A_ID, "Targeted Review", 39)
    b = _review_row(context, CORRECTION_B_ID, "Random Review", 164)
    fields_id = _unique_player_id(context, 2024, "Justin Fields", JUSTIN_FIELDS_ID)
    _unique_player_id(context, 2024, "Anthony Richardson Sr.", ANTHONY_RICHARDSON_ID)
    brown_id = _unique_player_id(context, 2023, "A.J. Brown", AJ_BROWN_ID)
    njoku_id = _unique_player_id(context, 2023, "David Njoku", DAVID_NJOKU_ID)
    bijan_id = _unique_player_id(context, 2023, "Bijan Robinson", BIJAN_ROBINSON_ID)

    if "Justin Fields" not in a["source_text"]:
        raise Phase2Error("Justin Fields is not explicitly present in the authorized source text.")
    if a["Player selection 1"] != "Anthony Richardson Sr." or a["Player selection 2"] not in (
        None,
        "",
    ):
        raise Phase2Error("Targeted Review row 39 selections differ from approved preconditions.")
    if a["Reviewer conclusion"] != "Confirmed eligible mention(s)":
        raise Phase2Error("Targeted Review row 39 conclusion differs from approved preconditions.")

    if (
        a["title"] != "*whispers* Are we sure Anthony Richardson is actually good?"
        or a["body_availability"] != "available"
    ):
        raise Phase2Error("Targeted Review row 39 source text or availability changed.")
    if (
        b["title"] != "I get bijam an Nojoku do I accept ?"
        or b["body_availability"] != "null"
        or b["body"]
    ):
        raise Phase2Error("Random Review row 164 source text or body availability changed.")
    if (
        b["Player selection 1"] != "David Njoku"
        or b["Player selection 2"] != "A.J. Brown"
        or b["Uncertain reference(s)"] != "Bijam"
        or b["Reviewer conclusion"] != "Confirmed + uncertain reference(s)"
    ):
        raise Phase2Error("Random Review row 164 annotations differ from approved preconditions.")
    if brown_id not in b["confirmed_ids"] or njoku_id not in b["confirmed_ids"]:
        raise Phase2Error("Random Review row 164 season-specific annotation IDs are unexpected.")
    if bijan_id not in b["uncertain_candidate_ids"]:
        raise Phase2Error("Bijan Robinson is not recorded as the expected uncertainty candidate.")

    source_quote = "What makes him different than Justin Fields?"
    if source_quote not in a["body"]:
        raise Phase2Error("The exact Justin Fields supporting sentence is missing.")
    a_ws = workbook["Targeted Review"]
    b_ws = workbook["Random Review"]
    a_headers = {cell.value: cell.column for cell in a_ws[1]}
    b_headers = {cell.value: cell.column for cell in b_ws[1]}
    a_ws.cell(39, a_headers["Player selection 2"]).value = "Justin Fields"

    note = (
        f"Phase 2 correction ({correction_date}): cleared unsupported A.J. Brown from "
        "Player selection 2. Retained the existing David Njoku selection, preserved the "
        "uncertainty note 'Bijam', and did not add or promote any uncertain candidate. "
        "The existing 'Confirmed + uncertain reference(s)' conclusion remains consistent "
        "with the retained confirmed selection and uncertainty."
    )
    b_ws.cell(164, b_headers["Player selection 2"]).value = None
    note_column = b_headers["Reviewer notes"]
    b_ws.cell(164, note_column).value = _append_note(b_ws.cell(164, note_column).value, note)

    return [
        {
            "correction": "A",
            "worksheet": "Targeted Review",
            "original_row": 39,
            "review_id": CORRECTION_A_ID,
            "season": 2024,
            "original_annotations": {
                "inline_selections": {
                    f"Player selection {index}": a.get(f"Player selection {index}")
                    for index in range(1, 7)
                },
                "Reviewer conclusion": a["Reviewer conclusion"],
                "Reviewer notes": a["Reviewer notes"],
                "Uncertain reference(s)": a.get("Uncertain reference(s)"),
            },
            "revised_annotations": {
                "inline_selections": {
                    f"Player selection {index}": (
                        "Justin Fields"
                        if index == 2
                        else a.get(f"Player selection {index}")
                    )
                    for index in range(1, 7)
                },
                "Reviewer conclusion": a["Reviewer conclusion"],
                "Reviewer notes": a["Reviewer notes"],
                "Uncertain reference(s)": a.get("Uncertain reference(s)"),
            },
            "yahoo_player_ids": {
                "Justin Fields_added": fields_id,
                "Anthony Richardson Sr_retained": ANTHONY_RICHARDSON_ID,
            },
            "supporting_text": source_quote,
            "complete_available_source_text": a["source_text"],
            "body_availability": a["body_availability"],
            "reason": "Add the explicitly named, season-eligible Justin Fields as a confirmed player.",
            "reviewer_note_changed": False,
        },
        {
            "correction": "B",
            "worksheet": "Random Review",
            "original_row": 164,
            "review_id": CORRECTION_B_ID,
            "season": 2023,
            "original_annotations": {
                "inline_selections": {
                    f"Player selection {index}": b.get(f"Player selection {index}")
                    for index in range(1, 7)
                },
                "Uncertain reference(s)": "Bijam",
                "Reviewer conclusion": b["Reviewer conclusion"],
                "Reviewer notes": b["Reviewer notes"],
            },
            "revised_annotations": {
                "inline_selections": {
                    f"Player selection {index}": (
                        None if index == 2 else b.get(f"Player selection {index}")
                    )
                    for index in range(1, 7)
                },
                "Uncertain reference(s)": "Bijam",
                "Reviewer conclusion": b["Reviewer conclusion"],
                "Reviewer notes": note,
            },
            "yahoo_player_ids": {
                "A.J. Brown_removed": brown_id,
                "David Njoku_existing_selection_retained": njoku_id,
                "Bijan Robinson_uncertain_not_confirmed": bijan_id,
            },
            "supporting_text": b["source_text"],
            "complete_available_source_text": b["source_text"],
            "body_availability": b["body_availability"],
            "reason": (
                "Remove only the unsupported A.J. Brown selection. Preserve the existing "
                "David Njoku selection and 'Bijam' uncertainty without adding a player; "
                "the existing conclusion remains consistent."
            ),
            "reviewer_note_changed": True,
            "appended_note": note,
        },
    ]


def _cell_snapshot(path: Path) -> dict[tuple[str, str], Any]:
    workbook = load_workbook(path, read_only=False, data_only=False)
    try:
        values = {}
        for worksheet in workbook.worksheets:
            for row in worksheet.iter_rows():
                for cell in row:
                    if cell.value is not None:
                        values[(worksheet.title, cell.coordinate)] = cell.value
        return values
    finally:
        workbook.close()


def _validate_workbook_diff(original: Path, corrected: Path) -> None:
    original_workbook = load_workbook(original, read_only=False, data_only=False)
    try:
        expected_cells = {
            (
                "Targeted Review",
                f"{original_workbook['Targeted Review'].cell(1, column).column_letter}39",
            )
            for column in range(1, original_workbook["Targeted Review"].max_column + 1)
            if original_workbook["Targeted Review"].cell(1, column).value == "Player selection 2"
        }
        expected_cells.update(
            {
                ("Random Review", f"{original_workbook['Random Review'].cell(1, column).column_letter}164")
                for column in range(1, original_workbook["Random Review"].max_column + 1)
                if original_workbook["Random Review"].cell(1, column).value in {"Player selection 2", "Reviewer notes"}
            }
        )
    finally:
        original_workbook.close()
    before = _cell_snapshot(original)
    after = _cell_snapshot(corrected)
    changed = {
        key
        for key in set(before) | set(after)
        if before.get(key) != after.get(key)
    }
    if changed != expected_cells:
        raise Phase2Error(f"Unexpected workbook cell changes: {sorted(changed)}.")


def _stage_corrected_inputs(corrected: Path, stage: Path) -> None:
    stage.mkdir(parents=True, exist_ok=False)
    for filename in INPUT_FILENAMES:
        if filename == INPUT_FILENAMES[0]:
            shutil.copy2(corrected, stage / filename)
        else:
            shutil.copy2(ROOT / "data" / "manual_validation" / filename, stage / filename)
    audit_path = stage / "Player_Matching_Consolidation_Audit.json"
    audit = json.loads(audit_path.read_text(encoding="utf-8"))
    audit["final_paths"]["consolidated_workbook"] = str((stage / INPUT_FILENAMES[0]).resolve())
    audit_path.write_text(json.dumps(audit, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _candidate_context(
    context: dict[str, Any],
    candidate_evidence_path: Path,
) -> dict[str, Any]:
    payload = json.loads(candidate_evidence_path.read_text(encoding="utf-8"))
    by_id = {row["review_id"]: row for row in payload["records"]}
    if set(by_id) != set(context["review_by_id"]) or len(by_id) != 250:
        raise Phase2Error("Phase 1 candidate evidence does not cover the same 250 reviews.")
    candidate = dict(context)
    candidate["review_rows"] = []
    for original in context["review_rows"]:
        row = dict(original)
        evidence = by_id[row["review_id"]]
        predicted_ids = {evaluation._identifier(value) for value in evidence["predicted_ids"]}
        accepted = evidence["accepted_matching_evidence"]
        accepted_ids = {evaluation._identifier(item["yahoo_player_id"]) for item in accepted}
        if predicted_ids != accepted_ids:
            raise Phase2Error(f"Candidate evidence IDs do not reconcile for {row['review_id']}.")
        for item in accepted:
            text = row["title"] if item["location"] == "title" else row["body"]
            if text[item["offset_start"] : item["offset_end"]] != item["matched_text"]:
                raise Phase2Error(f"Candidate evidence offset is invalid for {row['review_id']}.")
            if (row["season"], evaluation._identifier(item["yahoo_player_id"])) not in context[
                "reference_by_identity"
            ]:
                raise Phase2Error(f"Candidate contains an ineligible identity for {row['review_id']}.")
        row["predicted_ids"] = predicted_ids
        row["evidence"] = accepted
        row["ambiguity_evidence"] = evidence["ambiguity_evidence"]
        candidate["review_rows"].append(row)
    return candidate


def _clean(value: Any) -> Any:
    return evaluation._clean_for_json(value)


def _uncertainty_sensitivity(
    baseline_context: dict[str, Any],
    candidate_context: dict[str, Any],
) -> dict[str, Any]:
    return {
        "baseline": evaluation._uncertainty_sensitivity(baseline_context),
        "candidate": evaluation._uncertainty_sensitivity(candidate_context),
    }


def _error_records(context: dict[str, Any], candidate_context: dict[str, Any]) -> list[dict[str, Any]]:
    errors = []
    for version, source in (("original_frozen_baseline", context), ("phase1_boundary_candidate", candidate_context)):
        posts = evaluation._make_posts(source, "primary")
        for record in evaluation._error_records(source, posts):
            errors.append({"matching_version": version, **record})
    return errors


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    headers = list(rows[0]) if rows else ["matching_version", "error_type"]
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=headers, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {
                    key: json.dumps(value, ensure_ascii=False)
                    if isinstance(value, (dict, list, tuple, set))
                    else value
                    for key, value in row.items()
                }
            )


def _write_sheet(workbook: Workbook, name: str, rows: list[dict[str, Any]]) -> None:
    sheet = workbook.create_sheet(name)
    if not rows:
        sheet.append(["No rows"])
        return
    headers = list(rows[0])
    sheet.append(headers)
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F4E78")
    for row in rows:
        sheet.append(
            [
                json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list, tuple, set)) else value
                for value in (row.get(header) for header in headers)
            ]
        )
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for cells in sheet.columns:
        lengths = [len(str(cell.value or "")) for cell in list(cells)[:100]]
        sheet.column_dimensions[cells[0].column_letter].width = min(max(max(lengths, default=10) + 2, 12), 55)


def _write_report(path: Path, metrics: dict[str, Any], errors: list[dict[str, Any]], aliases: list[dict[str, Any]]) -> None:
    workbook = Workbook()
    workbook.remove(workbook.active)
    overall = []
    for sample, result in metrics["overall"].items():
        for matcher in ("baseline", "candidate"):
            overall.append(
                {"sample": sample, "matching_version": matcher, **result[matcher]}
            )
    _write_sheet(workbook, "Overall", overall)
    _write_sheet(
        workbook,
        "Random Season and Strata",
        [
            {
                "sample_type": row["sample_type"],
                "group_level": row["group_level"],
                "group": row["group"],
                **{f"{matcher}_{key}": value for matcher, measures in row.items() if matcher in {"baseline", "candidate"} for key, value in measures.items()},
            }
            for row in metrics["by_season_and_original_stratum_or_category"]
        ],
    )
    _write_sheet(workbook, "Pair Error Records", errors)
    _write_sheet(
        workbook,
        "Uncertainty Sensitivity",
        [
            {
                "matching_version": version,
                "scenario": scenario,
                "sample": sample,
                **values,
            }
            for version in ("baseline", "candidate")
            for scenario, scenario_data in metrics["uncertainty_sensitivity"][version]["scenarios"].items()
            for sample, values in scenario_data.items()
        ],
    )
    _write_sheet(
        workbook,
        "Deterministic Alias Proposals",
        [
            row
            for row in aliases
            if row["alias_confidence_tier"] == "Deterministic full-name or exact spelling variant"
        ],
    )
    _write_sheet(
        workbook,
        "Context-Dependent Aliases",
        [
            row
            for row in aliases
            if row["alias_confidence_tier"] == "Context-dependent nickname or abbreviation"
        ],
    )
    _write_sheet(
        workbook,
        "Deferred Name Tokens",
        metrics["alias_registry_summary"]["contextual_candidates"],
    )
    _write_sheet(
        workbook,
        "Methodology",
        [
            {"item": "Evaluation status", "details": "Development-sample diagnostic on 2023-2024; not independent validation."},
            {"item": "Evaluation unit", "details": "Unique review-ID and season-specific Yahoo player-ID pair."},
            {"item": "Population metrics", "details": "Random-sample post-level design weights; targeted sample reported separately without population inference."},
            {"item": "Annotations", "details": "Single human reviewer with AI assistance; not independent human-only ground truth."},
            {"item": "Predictions", "details": "Frozen original predictions and stored final Phase 1 candidate predictions; neither matcher was rerun or changed."},
            {"item": "Uncertainty", "details": metrics["uncertainty_sensitivity"]["baseline"]["treatment"]},
            {"item": "Aliases", "details": "Proposed registry only. No alias matching rules were added or executed."},
            {"item": "Alias implementation plan", "details": "Use the accompanying Phase2_Alias_Implementation_Plan.json; all registry entries require review."},
        ],
    )
    workbook.save(path)


def _alias_registry(
    candidate_posts: list[dict[str, Any]],
    context: dict[str, Any],
    broad_registry: dict[tuple[int, str], set[str]],
    broad_records: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    records = []
    for proposal in PROPOSED_ALIASES:
        observed_by_season: dict[int, list[dict[str, Any]]] = {}
        identity_by_season: dict[int, dict[str, Any]] = {}
        for season in proposal["seasons"]:
            matches = context["reference_by_selection"].get(
                (season, proposal["canonical_name"]), []
            )
            if len(matches) != 1:
                continue
            player = matches[0]
            identity_by_season[season] = player
            observed = []
            pattern = re.compile(
                r"(?<!\w)" + re.escape(proposal["alias_text"]) + r"(?!\w)",
                flags=re.IGNORECASE | re.UNICODE,
            )
            for post in candidate_posts:
                if player["player_id"] not in post["fn_ids"] or post["season"] != season:
                    continue
                text = post["source_text"]
                for match in pattern.finditer(text):
                    observed.append(
                        {
                            "review_id": post["review_id"],
                            "season": season,
                            "sample_type": post["sample_type"],
                            "sampling_stratum_or_category": post["sample_stratum"],
                            "text_evidence": text[
                                max(0, match.start() - 150) : min(len(text), match.end() + 150)
                            ],
                        }
                    )
            observed_by_season[season] = observed
        if not any(observed_by_season.values()):
            continue
        for season, observed in observed_by_season.items():
            player = identity_by_season[season]
            alias_variants = phase1.normalize_variants(proposal["alias_text"])
            collisions = set()
            for variant in alias_variants:
                collisions.update(broad_registry.get((season, variant), set()))
            collision_names = [
                {
                    "player_id": row["player_id"],
                    "name": row["name"],
                }
                for row in broad_records
                if row["season"] == season and row["player_id"] in collisions
            ]
            records.append(
                {
                    "alias_text": proposal["alias_text"],
                    "canonical_yahoo_player_name": player["player_selection"],
                    "canonical_player_id": player["player_id"],
                    "applicable_season": season,
                    "alias_category": proposal["category"],
                    "alias_confidence_tier": proposal["confidence_tier"],
                    "evidence_review_ids": sorted({row["review_id"] for row in observed}),
                    "original_text_evidence": observed,
                    "observed_missed_player_post_pairs": len(
                        {(row["review_id"], player["player_id"]) for row in observed}
                    ),
                    "broad_yahoo_population_record_count": sum(
                        row["season"] == season for row in broad_records
                    ),
                    "other_yahoo_identities_with_normalized_collision": collision_names,
                    "potential_identity_or_meaning_conflicts": proposal["conflicts"],
                    "capitalization_guidance": proposal["capitalization"],
                    "context_guidance": proposal["context"],
                    "recommended_matching_restrictions": proposal["restrictions"],
                    "estimated_false_positive_risk": proposal["risk"],
                    "reviewer_approval_status": "Pending",
                    "reviewer_note": "",
                }
            )

    deferred = []
    # These are surfaced for adjudication only; they are not proposed aliases.
    deferred.append(
        {
            "observed_reference": "Nojoku",
            "canonical_candidate": "David Njoku",
            "season": 2023,
            "yahoo_player_id": DAVID_NJOKU_ID,
            "review_ids": [CORRECTION_B_ID],
            "evidence": "I get bijam an Nojoku do I accept ?",
            "reason": (
                "This is a misspelled reference and the existing David Njoku confirmation is "
                "preserved. Do not infer a new confirmed identity or add this alias without "
                "reviewer adjudication."
            ),
            "status": "Deferred; not an approved or proposed matching alias.",
        }
    )
    return records, deferred


def _implementation_plan() -> dict[str, Any]:
    return {
        "status": "Proposed only; wait for alias approval before implementation.",
        "registry_structure": {
            "fields": [
                "alias_text",
                "canonical_yahoo_player_name",
                "season",
                "yahoo_player_id",
                "alias_category",
                "capitalization_rule",
                "context_guard",
                "approval_status",
            ],
            "identity_key": ["season", "yahoo_player_id"],
        },
        "stages": [
            "Keep the Phase 1 full-name matcher as the first, unchanged baseline stage.",
            "Apply only reviewer-approved aliases after resolving each alias to one season-specific Yahoo ID.",
            "Use Unicode-aware token boundaries and the Phase 1 source-offset mapping; do not allow substring matches.",
            "Enforce explicit capitalization/context restrictions for CMC, AJB, Jettas, and Zeke; reject unresolved context.",
            "Resolve overlaps with the existing strongest-span policy; if two different IDs remain plausible, withhold the match and record ambiguity.",
            "Check each normalized alias against the full season-specific Yahoo retrieval population, not only the eligible subset.",
            "Add synthetic tests for each approved alias, case variants, punctuation, adjacency, overlap, ambiguity, and unrelated-word near-matches.",
            "Compare frozen baseline, Phase 1, and alias candidate predictions on the same development sample; report pair changes, weighted/unweighted results, false positives, and uncertainty sensitivity.",
            "Treat the current 250 reviews as a development/diagnostic sample after using them to curate aliases.",
            "After refinement, draw a fresh randomized development-period sample, annotate it without seeing predictions, and evaluate it as the independent post-refinement validation sample.",
        ],
        "safeguards": [
            "No fuzzy or edit-distance matching.",
            "No standalone surname/first-name or contextual identity inference in this phase.",
            "No alias is active until reviewer approval is recorded.",
            "No 2025 holdout or NFL outcome data is used.",
        ],
    }


def _contextual_candidate_rows(candidate_posts: list[dict[str, Any]], context: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for post in candidate_posts:
        text = post["source_text"]
        for player_id in sorted(post["fn_ids"]):
            player = context["reference_by_identity"][(post["season"], player_id)]
            tokens = [token for token in re.findall(r"[^\W_]+", player["canonical_name"], flags=re.UNICODE) if len(token) >= 3]
            full = re.compile(r"(?<!\w)" + r"[\W_]+".join(map(re.escape, tokens)) + r"(?!\w)", re.I | re.UNICODE)
            if full.search(text):
                continue
            for token in sorted(set(tokens), key=str.casefold):
                for match in re.finditer(r"(?<!\w)" + re.escape(token) + r"(?!\w)", text, re.I | re.UNICODE):
                    rows.append(
                        {
                            "review_id": post["review_id"],
                            "season": post["season"],
                            "sample_type": post["sample_type"],
                            "sampling_stratum_or_category": post["sample_stratum"],
                            "canonical_player_name": player["canonical_name"],
                            "yahoo_player_id": player_id,
                            "surface_token": text[match.start() : match.end()],
                            "token_role": "first_or_middle_name" if token.casefold() == tokens[0].casefold() else "surname_or_name_component",
                            "source_evidence": text[max(0, match.start() - 120) : min(len(text), match.end() + 120)],
                            "reviewer_approval_status": "Pending - contextual/manual review only",
                            "risk": "High: a standalone name token can refer to another player, person, or common term.",
                        }
                    )
    return rows


def _summarize_contextual_candidates(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped[row["surface_token"].casefold()].append(row)
    result = []
    for token, occurrences in sorted(grouped.items()):
        identities = sorted(
            {
                f"{item['canonical_player_name']} ({item['yahoo_player_id']}, {item['season']})"
                for item in occurrences
            }
        )
        result.append(
            {
                "surface_token": token,
                "candidate_identity_count": len(identities),
                "candidate_identities": identities,
                "observed_missed_pair_count": len(
                    {(row["review_id"], row["yahoo_player_id"]) for row in occurrences}
                ),
                "review_ids": sorted({row["review_id"] for row in occurrences}),
                "evidence_examples": [row["source_evidence"] for row in occurrences[:3]],
                "status": "Deferred; no standalone surname/first-name matching proposed.",
                "risk": "High; manual/contextual adjudication required.",
            }
        )
    return result


def run_phase2() -> dict[str, Any]:
    output_dir = _allocate_output_dir(OUTPUT_BASE)
    original_status = _git_status()
    original_hashes = _hash_paths()
    head = subprocess.run(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    prechange = {
        "captured_at_utc": datetime.now(timezone.utc).isoformat(),
        "git_head": head,
        "git_status_before_phase2_changes": original_status,
        "preserved_input_sha256": original_hashes,
        "phase1_authoritative_output_directory": str(PHASE1_DIR),
        "scope": {"development_seasons": [2023, 2024], "no_2025_data_accessed": True},
    }
    (output_dir / "Phase2_PreChange_State.json").write_text(
        json.dumps(prechange, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    if not Path(".").resolve() == ROOT:
        raise Phase2Error("Run this script from the repository root.")
    if not PHASE1_DIR.is_dir():
        raise Phase2Error("The approved final Phase 1 output directory is missing.")

    original_context = evaluation.load_and_validate_inputs(ROOT / "data/manual_validation")
    baseline_state = json.loads((PHASE1_DIR / "Phase1_Baseline_State.json").read_text(encoding="utf-8"))
    phase1._verify_preserved_hashes(baseline_state)
    phase1_metrics = json.loads(
        (PHASE1_DIR / "Phase1_Candidate_Evaluation_Metrics.json").read_text(encoding="utf-8")
    )
    if phase1_metrics["pair_change_summary"]["verified_boundary_pairs_recovered"] != 45:
        raise Phase2Error("Authoritative Phase 1 output does not show all 45 verified recoveries.")
    phase1_evidence_path = PHASE1_DIR / "Phase1_Candidate_Prediction_Evidence.json"
    candidate = _candidate_context(original_context, phase1_evidence_path)

    correction_date = datetime.now(timezone.utc).date().isoformat()
    workbook = load_workbook(ORIGINAL_WORKBOOK, data_only=False)
    try:
        correction_records = _apply_annotation_corrections(workbook, original_context, correction_date)
        corrected_path = output_dir / "Player_Matching_Blind_Review_Consolidated_Phase2_Corrected.xlsx"
        corrected_path.write_bytes(_serialize_preserving_carriage_returns(workbook))
    finally:
        workbook.close()
    _validate_workbook_diff(ORIGINAL_WORKBOOK, corrected_path)

    with tempfile.TemporaryDirectory(prefix="player-matching-phase2-") as temp_dir:
        staged_dir = Path(temp_dir) / "inputs"
        _stage_corrected_inputs(corrected_path, staged_dir)
        corrected_context = evaluation.load_and_validate_inputs(staged_dir)

    if corrected_context["validator_summary"]["confirmed_player_post_pairs"] != 559:
        raise Phase2Error("Corrected confirmed-pair total differs from the expected net-zero correction.")
    if corrected_context["validator_summary"]["inline_selections"] != 381:
        raise Phase2Error("Corrected inline-selection total differs from the expected net-zero correction.")
    if set(corrected_context["review_by_id"]) != set(original_context["review_by_id"]):
        raise Phase2Error("Corrected workbook changed review membership.")
    for review_id, old in original_context["review_by_id"].items():
        new = corrected_context["review_by_id"][review_id]
        for field in (
            "Season",
            "Subreddit",
            "Reddit Post ID",
            "Timestamp (UTC)",
            "Original Title",
            "Available Original Body",
            "Body-availability status",
        ):
            if old.get(field) != new.get(field):
                raise Phase2Error(f"Protected review field changed for {review_id}: {field}.")
        if old["manifest"] != new["manifest"]:
            raise Phase2Error(f"Sampling manifest changed for {review_id}.")
    if corrected_context["metadata"]["sample_membership_sha256"] != original_context["metadata"]["sample_membership_sha256"]:
        raise Phase2Error("Sample membership hashes changed.")

    corrected_candidate = _candidate_context(corrected_context, phase1_evidence_path)
    baseline_posts = evaluation._make_posts(corrected_context, "primary")
    candidate_posts = evaluation._make_posts(corrected_candidate, "primary")
    overall = phase1._all_metrics(baseline_posts, candidate_posts)
    groups = phase1._group_comparisons(baseline_posts, candidate_posts)
    sensitivities = _uncertainty_sensitivity(corrected_context, corrected_candidate)
    errors = _error_records(corrected_context, corrected_candidate)

    yahoo_records, broad_records, yahoo_hashes = phase1._load_yahoo_records(
        corrected_context, baseline_state
    )
    patterns, broad_registry = phase1.build_season_patterns(yahoo_records, broad_records)
    del patterns
    aliases, deferred_aliases = _alias_registry(
        candidate_posts, corrected_context, broad_registry, broad_records
    )
    contextual_rows = _contextual_candidate_rows(candidate_posts, corrected_context)
    contextual_summary = _summarize_contextual_candidates(contextual_rows)

    pre_metrics = json.loads(
        (V3_DIR / "Player_Matching_Evaluation_Metrics.json").read_text(encoding="utf-8")
    )
    candidate_old = phase1_metrics["overall"]
    changes_attribution = {
        "annotation_correction_effects_vs_v3_or_phase1": {
            "baseline_random": {
                key: overall["random"]["baseline"].get(key)
                for key in ("tp", "fp", "fn", "weighted_tp", "weighted_fp", "weighted_fn", "precision", "recall", "f1", "weighted_precision", "weighted_recall", "weighted_f1")
            },
            "baseline_original_v3_random": pre_metrics["random_sample"]["unweighted_overall"],
            "baseline_original_v3_random_weighted": pre_metrics["random_sample"]["weighted_overall"],
            "baseline_targeted": overall["targeted"]["baseline"],
            "baseline_original_v3_targeted": pre_metrics["targeted_sample"]["unweighted_overall"],
            "candidate_random": overall["random"]["candidate"],
            "candidate_phase1_random": candidate_old["random"]["candidate"],
            "candidate_targeted": overall["targeted"]["candidate"],
            "candidate_phase1_targeted": candidate_old["targeted"]["candidate"],
            "interpretation": (
                "Each within-matcher difference from v3/Phase 1 is due only to the two "
                "approved annotation corrections; each corrected candidate-vs-baseline "
                "difference is due only to the Phase 1 normalization correction."
            ),
        }
    }
    metrics_payload = {
        "evaluation_version": 1,
        "status": "Corrected-annotation development-sample diagnostic; not independent validation.",
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "input_validation": corrected_context["validator_summary"],
        "sampling_design": {
            "random_strata": corrected_context["metadata"]["random_strata"],
            "targeted_category_counts": corrected_context["metadata"]["targeted_category_counts"],
            "sample_membership_sha256": corrected_context["metadata"]["sample_membership_sha256"],
        },
        "overall": overall,
        "by_season_and_original_stratum_or_category": groups,
        "uncertainty_sensitivity": sensitivities,
        "changes_attribution": changes_attribution,
        "error_record_counts": {
            f"{matching_version}|{error_type}": count
            for (matching_version, error_type), count in Counter(
                (row["matching_version"], row["error_type"]) for row in errors
            ).items()
        },
        "alias_registry_summary": {
            "pending_explicit_alias_records": len(aliases),
            "deterministic_alias_records": sum(
                row["alias_confidence_tier"] == "Deterministic full-name or exact spelling variant"
                for row in aliases
            ),
            "context_dependent_alias_records": sum(
                row["alias_confidence_tier"] == "Context-dependent nickname or abbreviation"
                for row in aliases
            ),
            "observed_missed_pairs_across_proposals": sum(row["observed_missed_player_post_pairs"] for row in aliases),
            "deferred_spelling_or_uncertainty_items": len(deferred_aliases),
            "contextual_token_occurrence_rows": len(contextual_rows),
            "contextual_token_summary_count": len(contextual_summary),
            "contextual_candidates": contextual_summary,
            "no_alias_rules_implemented": True,
        },
        "limitations": [
            "The same 250 reviewed posts are used for diagnostics and alias discovery, not independent validation.",
            "Annotations were completed by one human reviewer with AI assistance, not independent human-only ground truth.",
            "Targeted results are descriptive and not population estimates.",
            "Uncertainty sensitivity is not a substitute for reviewer adjudication.",
            "No 2025 holdout, NFL outcomes, or sentiment data was accessed.",
        ],
    }

    corrected_hash = _sha256(corrected_path)
    correction_audit = {
        "audit_version": 1,
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "input_hashes": original_hashes,
        "original_workbook_sha256": original_hashes["data/manual_validation/Player_Matching_Blind_Review_Consolidated.xlsx"],
        "corrected_workbook_sha256": corrected_hash,
        "corrections": correction_records,
        "validation": {
            "all_250_review_ids_unique": True,
            "sample_membership_unchanged": True,
            "source_text_and_sampling_fields_unchanged": True,
            "season_eligibility_and_duplicate_checks_passed": True,
            "confirmed_player_post_pairs": 559,
            "inline_selections": 381,
            "overflow_annotations": corrected_context["validator_summary"]["overflow_annotations"],
            "only_authorized_cells_changed": True,
        },
        "outputs": {
            "corrected_workbook": str(corrected_path.resolve()),
            "corrected_workbook_sha256": corrected_hash,
        },
    }
    correction_audit_path = output_dir / "Phase2_Annotation_Correction_Audit.json"
    correction_audit_path.write_text(
        json.dumps(correction_audit, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    metrics_path = output_dir / "Phase2_Corrected_Annotation_Evaluation_Metrics.json"
    metrics_path.write_text(
        json.dumps(_clean(metrics_payload), indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    errors_path = output_dir / "Phase2_Corrected_Annotation_Pair_Error_Records.csv"
    _write_csv(errors_path, errors)
    alias_json_path = output_dir / "Phase2_Proposed_Alias_Registry.json"
    alias_json_path.write_text(
        json.dumps(
            {
                "status": "Proposed; all approval statuses are Pending; no rules implemented.",
                "records": aliases,
                "deferred_alias_candidates": deferred_aliases,
                "contextual_candidates_summary": contextual_summary,
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    alias_csv_path = output_dir / "Phase2_Proposed_Alias_Registry.csv"
    _write_csv(alias_csv_path, aliases)
    contextual_path = output_dir / "Phase2_Deferred_Contextual_References.csv"
    _write_csv(contextual_path, contextual_rows)
    implementation_plan_path = output_dir / "Phase2_Alias_Implementation_Plan.json"
    implementation_plan_path.write_text(
        json.dumps(_implementation_plan(), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    report_path = output_dir / "Phase2_Annotation_Correction_and_Alias_Review.xlsx"
    _write_report(report_path, metrics_payload, errors, aliases)
    reproducibility = {
        "captured_prechange_state": prechange,
        "input_hashes_before": original_hashes,
        "input_hashes_after": _hash_paths(),
        "preserved_hashes_unchanged": original_hashes == _hash_paths(),
        "corrected_workbook_sha256": corrected_hash,
        "candidate_evidence_sha256": _sha256(phase1_evidence_path),
        "candidate_evidence_records": len(json.loads(phase1_evidence_path.read_text(encoding="utf-8"))["records"]),
        "phase2_script_sha256": _sha256(Path(__file__)),
        "phase2_test_sha256": _sha256(ROOT / "tests/test_player_matching_refinement_phase2.py"),
        "generated_output_hashes": {
            path.name: _sha256(path)
            for path in (
                corrected_path,
                correction_audit_path,
                metrics_path,
                errors_path,
                alias_json_path,
                alias_csv_path,
                contextual_path,
                implementation_plan_path,
                report_path,
            )
        },
        "yahoo_development_source_hashes": yahoo_hashes,
        "phase1_output_directory": str(PHASE1_DIR),
        "git_status_after_phase2": _git_status(),
        "output_directory_git_ignored": True,
        "no_2025_data_accessed": True,
        "no_nfl_outcomes_accessed": True,
        "no_matcher_changed_or_rerun": True,
        "no_alias_rules_implemented": True,
        "no_notebook_or_original_annotation_workbook_changed": True,
    }
    reproducibility_path = output_dir / "Phase2_Reproducibility.json"
    reproducibility_path.write_text(
        json.dumps(reproducibility, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    if not reproducibility["preserved_hashes_unchanged"]:
        raise Phase2Error("One or more preserved input hashes changed during Phase 2.")
    if subprocess.run(["git", "-C", str(ROOT), "diff", "--check"], check=False).returncode:
        raise Phase2Error("git diff --check reported whitespace errors.")

    return {
        "output_dir": output_dir,
        "corrected_workbook": corrected_path,
        "correction_audit": correction_audit_path,
        "metrics": metrics_path,
        "errors": errors_path,
        "alias_registry_json": alias_json_path,
        "alias_registry_csv": alias_csv_path,
        "contextual_candidates": contextual_path,
        "implementation_plan": implementation_plan_path,
        "report": report_path,
        "reproducibility": reproducibility_path,
        "metrics_payload": metrics_payload,
        "aliases": aliases,
        "deferred_aliases": deferred_aliases,
    }


def main() -> None:
    result = run_phase2()
    print(f"Output directory: {result['output_dir']}")
    for key in (
        "corrected_workbook",
        "correction_audit",
        "metrics",
        "errors",
        "alias_registry_json",
        "alias_registry_csv",
        "contextual_candidates",
        "implementation_plan",
        "report",
        "reproducibility",
    ):
        print(f"{key}: {result[key]}")
    print(json.dumps(result["metrics_payload"]["overall"], indent=2))
    print("Proposed alias registry:")
    print(json.dumps(result["aliases"], indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
