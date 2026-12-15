"""Rebuild Notebook 05 in the project kernel and export a blind review workbook."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from datetime import datetime, timezone
from html.parser import HTMLParser
from importlib.metadata import version
from io import BytesIO
from pathlib import Path
from typing import Any
from zipfile import ZIP_DEFLATED, ZipFile

import nbformat
from nbclient import NotebookClient
import pandas as pd
from openpyxl import Workbook, load_workbook
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.table import Table, TableStyleInfo
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.workbook.defined_name import DefinedName


ROOT = Path(__file__).resolve().parents[1]
NOTEBOOK = ROOT / "notebooks" / "05_Player_Identification.ipynb"
OUTPUT_DIR = ROOT / "data" / "manual_validation"
KERNEL_NAME = "fantasy-football"
RANDOM_STATE = 2021
TEXT_CHUNK_UNITS = 30_000
BASELINE = {
    "development_reddit_posts": 47_366,
    "retrieved_yahoo_records": 600,
    "eligible_player_seasons": 354,
    "accepted_occurrences": 29_990,
    "distinct_player_post_pairs": 26_278,
    "matched_posts": 11_070,
    "random_review_posts": 200,
    "targeted_review_posts": 50,
}
SHEET_NAMES = [
    "Instructions",
    "Progress",
    "Random Review",
    "Targeted Review",
    "Player Reference",
    "Player Annotations",
    "Sampling Metadata",
]
REVIEW_STATUSES = ["Not started", "In progress", "Complete"]
REVIEW_CONCLUSIONS = [
    "Confirmed eligible mention(s)",
    "No eligible player mentioned",
    "Confirmed + uncertain reference(s)",
    "Uncertain (no confirmed eligible player)",
]
REFERENCE_TYPES = [
    "Full name",
    "Initials / punctuation",
    "Surname-only",
    "Nickname / abbreviation",
    "Contextual reference",
    "Other identifiable reference",
    "Not recorded (bulk entry)",
]
FORBIDDEN_WORKBOOK_HEADERS = {
    "predicted_player_ids",
    "predicted_names",
    "matching_methods",
    "match_tiers",
    "accepted_matching_evidence",
    "ambiguity_evidence",
    "review_stratum",
    "review_category",
    "matched_unmatched",
}
FORBIDDEN_BLIND_LABELS = {
    "random_matched",
    "random_unmatched",
    "ambiguous_name",
    "suffix_removed_match",
    "punctuation_or_initials",
    "multi_player_post",
    "candidate_noise",
    "potential_missed_match",
    "targeted_replenishment_candidate",
    "accepted_matching_evidence",
    "ambiguity_evidence",
    "predicted_player_ids",
    "matching_methods",
    "match_tiers",
}


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _development_input_files(root: Path) -> list[Path]:
    reddit_names = [
        "DynastyFF_posts_2023-05-01_2023-09-07.csv",
        "fantasyfootball_posts_2023-05-01_2023-09-07.csv",
        "DynastyFF_posts_2024-05-01_2024-09-05.csv",
        "fantasyfootball_posts_2024-05-01_2024-09-05.csv",
    ]
    paths = [root / "reddit_output" / name for name in reddit_names]
    for season in (2023, 2024):
        matches = sorted((root / "yahoo_adp_output").glob(f"adp_{season}_*.csv"))
        if not matches:
            raise FileNotFoundError(f"No Yahoo ADP input found for development season {season}.")
        paths.extend(matches)
    missing = [path for path in paths if not path.is_file()]
    if missing:
        raise FileNotFoundError("Missing development input file(s): " + ", ".join(map(str, missing)))
    if any("2025" in path.name for path in paths):
        raise RuntimeError("A 2025 input was unexpectedly selected.")
    return sorted(paths)


def _git_head(root: Path) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def _scalar(value: Any) -> Any:
    if value is None or value is pd.NA:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if hasattr(value, "item"):
        value = value.item()
    if isinstance(value, (pd.Timestamp, datetime)):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    return value


def _display_text(value: Any) -> str:
    value = _scalar(value)
    return "" if value is None else str(value)


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(item) for item in value]
    return _scalar(value)


def _post_key(row: Any) -> tuple[int, str, str]:
    post_id = row.get("_post_id_key", row.get("id", row.get("reddit_post_id")))
    return int(row["season"]), str(row["subreddit"]), str(post_id)


def _review_id(sample_type: str, key: tuple[int, str, str]) -> str:
    prefix = "R" if sample_type == "random" else "T"
    season, subreddit, post_id = key
    return f"{prefix}-{season}-{subreddit}-{post_id}"


def _utf16_units(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _split_excel_text(text: str) -> list[str]:
    chunks: list[str] = []
    current: list[str] = []
    units = 0
    for char in text:
        char_units = 2 if ord(char) > 0xFFFF else 1
        if units + char_units > TEXT_CHUNK_UNITS:
            chunks.append("".join(current))
            current = []
            units = 0
        current.append(char)
        units += char_units
    if current or not chunks:
        chunks.append("".join(current))
    return chunks


class _TableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tables: list[list[list[str]]] = []
        self.table_depth = 0
        self.row: list[str] | None = None
        self.cell: list[str] | None = None

    def handle_starttag(self, tag: str, _attrs: list[tuple[str, str | None]]) -> None:
        del _attrs
        if tag == "table":
            if self.table_depth == 0:
                self.tables.append([])
            self.table_depth += 1
        elif tag == "tr" and self.table_depth and self.row is None:
            self.row = []
        elif tag in {"th", "td"} and self.row is not None and self.cell is None:
            self.cell = []

    def handle_data(self, data: str) -> None:
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in {"th", "td"} and self.cell is not None and self.row is not None:
            self.row.append(" ".join("".join(self.cell).split()))
            self.cell = None
        elif tag == "tr" and self.row is not None:
            self.tables[-1].append(self.row)
            self.row = None
        elif tag == "table" and self.table_depth:
            self.table_depth -= 1


def _html_records(html: str) -> list[dict[str, str]]:
    parser = _TableParser()
    parser.feed(html)
    records: list[dict[str, str]] = []
    for rows in parser.tables:
        if len(rows) < 2:
            continue
        headers = rows[0]
        if headers and headers[0] == "":
            headers = headers[1:]
            body_rows = [row[1:] if row else row for row in rows[1:]]
        else:
            body_rows = rows[1:]
        for row in body_rows:
            if len(row) < len(headers):
                row = row + [""] * (len(headers) - len(row))
            records.append(dict(zip(headers, row, strict=False)))
    return records


def _saved_notebook_checks(notebook_path: Path) -> dict[str, Any]:
    notebook = nbformat.read(notebook_path, as_version=4)
    random_preview: list[tuple[int, str, str]] | None = None
    targeted_preview: list[tuple[int, str, str]] | None = None
    random_summary: list[dict[str, str]] | None = None
    targeted_summary: list[dict[str, str]] | None = None
    for cell in notebook.cells:
        if cell.cell_type != "code":
            continue
        for output in cell.get("outputs", []):
            html = output.get("data", {}).get("text/html")
            if not html:
                continue
            html_text = "".join(html) if isinstance(html, list) else str(html)
            parsed = _html_records(html_text)
            if not parsed:
                continue
            columns = set(parsed[0])
            if {"season", "stratum", "population_size", "sample_size"} <= columns:
                random_summary = parsed
            elif {"season", "category", "sample_size"} <= columns:
                targeted_summary = parsed
            elif {"review_stratum", "season", "subreddit", "id"} <= columns:
                tuples = [
                    (int(row["season"]), row["subreddit"], row["id"])
                    for row in parsed
                ]
                if parsed and parsed[0].get("review_stratum") == "targeted":
                    targeted_preview = tuples
                elif parsed and parsed[0].get("review_stratum", "").startswith("random_"):
                    random_preview = tuples
    missing = [
        label
        for label, item in (
            ("random preview", random_preview),
            ("targeted preview", targeted_preview),
            ("random stratum summary", random_summary),
            ("targeted category summary", targeted_summary),
        )
        if item is None
    ]
    if missing:
        raise RuntimeError(
            "Could not read all available saved sample checks from Notebook 05: "
            + ", ".join(missing)
        )
    return {
        "random_preview": random_preview,
        "targeted_preview": targeted_preview,
        "random_summary": random_summary,
        "targeted_summary": targeted_summary,
    }


def _normalize_random_summary(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        [
            {
                "season": int(row["season"]),
                "stratum": str(row["stratum"]),
                "population_size": int(float(row["population_size"])),
                "sample_size": int(float(row["sample_size"])),
            }
            for row in rows
        ],
        key=lambda row: (row["season"], row["stratum"]),
    )


def _normalize_targeted_summary(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        [
            {
                "season": str(row["season"]),
                "category": str(row["category"]),
                "sample_size": int(float(row["sample_size"])),
            }
            for row in rows
        ],
        key=lambda row: (row["season"], row["category"]),
    )


def _check_baseline(namespace: dict[str, Any], saved: dict[str, Any]) -> dict[str, Any]:
    required = [
        "reddit",
        "yahoo_raw",
        "yahoo_eligible",
        "occurrences",
        "pairs",
        "reconciliation_summary",
        "player_coverage",
        "random_review",
        "random_review_summary",
        "targeted_review",
        "targeted_review_summary",
    ]
    missing = [name for name in required if name not in namespace]
    if missing:
        raise RuntimeError("Notebook did not restore required DataFrames: " + ", ".join(missing))

    reddit = namespace["reddit"]
    yahoo_raw = namespace["yahoo_raw"]
    yahoo_eligible = namespace["yahoo_eligible"]
    occurrences = namespace["occurrences"]
    pairs = namespace["pairs"]
    reconciliation = namespace["reconciliation_summary"].iloc[0]
    player_coverage = namespace["player_coverage"]
    random_review = namespace["random_review"]
    random_summary = namespace["random_review_summary"]
    targeted_review = namespace["targeted_review"]
    targeted_summary = namespace["targeted_review_summary"]

    actual = {
        "development_reddit_posts": len(reddit),
        "retrieved_yahoo_records": len(yahoo_raw),
        "eligible_player_seasons": len(yahoo_eligible),
        "accepted_occurrences": len(occurrences),
        "distinct_player_post_pairs": len(pairs),
        "matched_posts": int(reconciliation["matched_posts"]),
        "random_review_posts": len(random_review),
        "targeted_review_posts": len(targeted_review),
    }
    if actual != BASELINE:
        raise RuntimeError(f"Notebook baseline discrepancy; expected {BASELINE}, found {actual}.")
    if int(player_coverage["has_accepted_mentions"].sum()) != BASELINE["eligible_player_seasons"]:
        raise RuntimeError("Detected eligible-player coverage is not 100%.")
    if len(player_coverage) != BASELINE["eligible_player_seasons"]:
        raise RuntimeError("Player coverage rows do not match eligible player-season identities.")
    if RANDOM_STATE != int(namespace["RANDOM_STATE"]):
        raise RuntimeError("Notebook sampling seed differs from the authorized seed.")

    expected_random = _normalize_random_summary(saved["random_summary"])
    actual_random = _normalize_random_summary(random_summary.to_dict("records"))
    if actual_random != expected_random:
        raise RuntimeError(
            f"Random stratum summary differs from saved output: {actual_random!r} != {expected_random!r}"
        )
    if len(actual_random) != 4 or any(row["sample_size"] != 50 for row in actual_random):
        raise RuntimeError("Random review sample does not contain four 50-post strata.")
    observed_random = (
        random_review.groupby(["season", "review_stratum"], dropna=False)
        .size()
        .rename("sample_size")
        .reset_index()
    )
    observed_random_summary = _normalize_random_summary(
        [
            {
                "season": row.season,
                "stratum": row.review_stratum,
                "population_size": next(
                    item["population_size"]
                    for item in actual_random
                    if item["season"] == int(row.season) and item["stratum"] == row.review_stratum
                ),
                "sample_size": row.sample_size,
            }
            for row in observed_random.itertuples(index=False)
        ]
    )
    if observed_random_summary != [
        {key: value for key, value in row.items() if key != "sampling_probability"}
        for row in actual_random
    ]:
        raise RuntimeError("Random sample records do not agree with the four stratum sample counts.")

    expected_targeted = _normalize_targeted_summary(saved["targeted_summary"])
    actual_targeted = _normalize_targeted_summary(targeted_summary.to_dict("records"))
    if actual_targeted != expected_targeted or sum(row["sample_size"] for row in actual_targeted) != 50:
        raise RuntimeError(
            "Targeted category counts differ from the saved sample summary: "
            f"{actual_targeted!r} != {expected_targeted!r}"
        )
    expected_category_totals: dict[str, int] = {}
    for row in actual_targeted:
        expected_category_totals[row["category"]] = (
            expected_category_totals.get(row["category"], 0) + row["sample_size"]
        )
    observed_category_totals = (
        targeted_review["review_category"].fillna("").astype(str).value_counts().to_dict()
    )
    if {key: int(value) for key, value in observed_category_totals.items()} != expected_category_totals:
        raise RuntimeError("Targeted sample records do not agree with their category counts.")

    random_keys = {_post_key(row) for row in random_review.to_dict("records")}
    targeted_keys = {_post_key(row) for row in targeted_review.to_dict("records")}
    if len(random_keys) != 200 or len(targeted_keys) != 50:
        raise RuntimeError("A sample contains duplicate source post keys.")
    if random_keys & targeted_keys:
        raise RuntimeError("Random and targeted samples overlap.")
    saved_random = {(season, subreddit, post_id) for season, subreddit, post_id in saved["random_preview"]}
    saved_targeted = {
        (season, subreddit, post_id) for season, subreddit, post_id in saved["targeted_preview"]
    }
    if not saved_random <= random_keys or not saved_targeted <= targeted_keys:
        raise RuntimeError("A previously displayed sample ID is absent from the regenerated sample.")

    return {
        "baseline_counts": actual,
        "coverage_percentage": 100.0,
        "random_strata": actual_random,
        "targeted_category_counts": actual_targeted,
        "previously_displayed_random_ids_checked": sorted(saved_random),
        "previously_displayed_targeted_ids_checked": sorted(saved_targeted),
        "sample_keys": {"random": random_keys, "targeted": targeted_keys},
    }


def _make_review_rows(
    frame: pd.DataFrame,
    sample_type: str,
) -> tuple[list[dict[str, Any]], dict[tuple[int, str, str], str]]:
    rows: list[dict[str, Any]] = []
    key_to_review_id: dict[tuple[int, str, str], str] = {}
    for record in frame.to_dict("records"):
        key = _post_key(record)
        review_id = _review_id(sample_type, key)
        key_to_review_id[key] = review_id
        rows.append({**record, "review_id": review_id, "post_key": key})
    rows.sort(key=lambda row: hashlib.sha256(row["review_id"].encode("utf-8")).hexdigest())
    return rows, key_to_review_id


def _make_player_reference(yahoo_eligible: pd.DataFrame) -> pd.DataFrame:
    columns = {"season", "player_id", "name", "position"}
    if not columns <= set(yahoo_eligible.columns):
        raise RuntimeError(f"Yahoo eligible records are missing columns: {columns - set(yahoo_eligible.columns)}")
    players = yahoo_eligible[["season", "player_id", "name", "position"]].copy()
    players["season"] = players["season"].astype(int)
    players["player_id"] = players["player_id"].astype(str)
    players["name"] = players["name"].fillna("").astype(str).str.strip()
    players["position"] = players["position"].fillna("").astype(str).str.strip()
    if players.duplicated(["season", "player_id"]).any():
        raise RuntimeError("Player Reference contains duplicate season/Yahoo ID pairs.")
    duplicate_names = players.duplicated(["season", "name"], keep=False)
    players["player_selection"] = players["name"]
    players.loc[duplicate_names, "player_selection"] = (
        players.loc[duplicate_names, "name"]
        + " ("
        + players.loc[duplicate_names, "position"]
        + ")"
    )
    duplicate_labels = players.duplicated(["season", "player_selection"], keep=False)
    players.loc[duplicate_labels, "player_selection"] = (
        players.loc[duplicate_labels, "player_selection"]
        + " — Yahoo ID "
        + players.loc[duplicate_labels, "player_id"]
    )
    if players.duplicated(["season", "player_selection"]).any():
        raise RuntimeError("Player selection labels are still ambiguous within a season.")
    return players.sort_values(["season", "player_selection", "player_id"]).reset_index(drop=True)


def validate_completed_annotations(
    review_frame: pd.DataFrame,
    overflow_frame: pd.DataFrame,
    player_reference: pd.DataFrame,
) -> dict[str, dict[str, Any]]:
    """Map a completed workbook's name selections to IDs and reject contradictions."""
    required_review_columns = {
        "Review ID",
        "Season",
        "Review status",
        "Reviewer conclusion",
        "Additional-player indicator",
        "Uncertain reference(s)",
    }
    required_overflow_columns = {
        "Review ID",
        "Mention group",
        "Season",
        "Certainty",
        "Player selection",
        "Reference type",
        "Available-text quote (optional)",
        "Candidate / context notes (optional)",
    }
    required_reference_columns = {"season", "player_id", "player_selection"}
    for label, frame, required in (
        ("review", review_frame, required_review_columns),
        ("overflow", overflow_frame, required_overflow_columns),
        ("player reference", player_reference, required_reference_columns),
    ):
        missing = required - set(frame.columns)
        if missing:
            raise ValueError(f"{label} data is missing columns: {sorted(missing)}")

    lookup: dict[tuple[int, str], str] = {}
    for record in player_reference.to_dict("records"):
        key = (int(record["season"]), _display_text(record["player_selection"]))
        if key in lookup:
            raise ValueError(f"Player selection is ambiguous for season/name {key!r}.")
        lookup[key] = _display_text(record["player_id"])

    review_records = review_frame.to_dict("records")
    review_by_id: dict[str, dict[str, Any]] = {}
    for record in review_records:
        review_id = _display_text(record["Review ID"])
        if not review_id:
            raise ValueError("A review row has a blank Review ID.")
        if review_id in review_by_id:
            raise ValueError(f"Duplicate Review ID: {review_id}")
        review_by_id[review_id] = record

    overflow_by_review: dict[str, list[dict[str, Any]]] = {}
    for record in overflow_frame.to_dict("records"):
        review_id = _display_text(record["Review ID"])
        values_present = any(
            _display_text(record.get(column))
            for column in required_overflow_columns
            if column != "Review ID"
        )
        if not review_id:
            if values_present:
                raise ValueError("A Player Annotations row has content but no Review ID.")
            continue
        if review_id not in review_by_id:
            raise ValueError(f"Player Annotations refers to unknown Review ID {review_id}.")
        overflow_by_review.setdefault(review_id, []).append(record)

    normalized: dict[str, dict[str, Any]] = {}
    for review_id, record in review_by_id.items():
        season = int(record["Season"])
        if _display_text(record["Review status"]) != "Complete":
            raise ValueError(f"{review_id} is not marked Complete.")
        conclusion = _display_text(record["Reviewer conclusion"])
        if conclusion not in REVIEW_CONCLUSIONS:
            raise ValueError(f"{review_id} has a missing or invalid reviewer conclusion.")

        confirmed_ids: list[str] = []
        seen_confirmed: set[str] = set()
        for index in range(1, 7):
            selection = _display_text(record.get(f"Player selection {index}"))
            if not selection:
                continue
            player_id = lookup.get((season, selection))
            if player_id is None:
                raise ValueError(f"{review_id} has an invalid season-specific player selection.")
            if player_id in seen_confirmed:
                raise ValueError(f"{review_id} contains a duplicate confirmed player selection.")
            seen_confirmed.add(player_id)
            confirmed_ids.append(player_id)

        uncertain_mentions: list[dict[str, Any]] = []
        mention_group_states: dict[str, set[str]] = {}
        mention_group_candidates: dict[str, set[str]] = {}
        for index, annotation in enumerate(overflow_by_review.get(review_id, []), 1):
            if int(annotation["Season"]) != season:
                raise ValueError(f"{review_id} has an overflow annotation for the wrong season.")
            certainty = _display_text(annotation["Certainty"])
            if certainty not in {"Confirmed", "Uncertain"}:
                raise ValueError(f"{review_id} has an invalid overflow certainty value.")
            reference_type = _display_text(annotation["Reference type"])
            if reference_type not in REFERENCE_TYPES:
                raise ValueError(f"{review_id} has an invalid overflow reference type.")
            selection = _display_text(annotation["Player selection"])
            player_id: str | None = None
            if selection:
                player_id = lookup.get((season, selection))
                if player_id is None:
                    raise ValueError(f"{review_id} has an invalid overflow player selection.")
            if certainty == "Confirmed":
                if player_id is None:
                    raise ValueError(f"{review_id} has a confirmed overflow row without a player.")
                if player_id in seen_confirmed:
                    raise ValueError(f"{review_id} duplicates a confirmed player across inline/overflow rows.")
                seen_confirmed.add(player_id)
                confirmed_ids.append(player_id)
                mention_group = _display_text(annotation["Mention group"])
                if mention_group:
                    mention_group_states.setdefault(mention_group, set()).add("Confirmed")
            else:
                mention_group = _display_text(annotation["Mention group"]) or f"unresolved-{index}"
                mention_group_states.setdefault(mention_group, set()).add("Uncertain")
                if player_id is not None:
                    candidates = mention_group_candidates.setdefault(mention_group, set())
                    if player_id in candidates:
                        raise ValueError(f"{review_id} repeats an uncertain candidate within one mention group.")
                    candidates.add(player_id)
                uncertain_mentions.append(
                    {
                        "mention_group": mention_group,
                        "candidate_player_id": player_id,
                        "reference_type": reference_type,
                        "available_text_quote": _display_text(
                            annotation["Available-text quote (optional)"]
                        ),
                        "notes": _display_text(annotation["Candidate / context notes (optional)"]),
                    }
                )
        if any(len(states) > 1 for states in mention_group_states.values()):
            raise ValueError(f"{review_id} has conflicting certainty values within a mention group.")

        overflow_present = bool(overflow_by_review.get(review_id))
        indicator = _display_text(record["Additional-player indicator"])
        if indicator not in {"", "Yes", "No"}:
            raise ValueError(f"{review_id} has an invalid additional-player indicator.")
        if overflow_present and indicator != "Yes":
            raise ValueError(f"{review_id} has overflow annotations but the indicator is not Yes.")
        if not overflow_present and indicator == "Yes":
            raise ValueError(f"{review_id} is marked for overflow but has no overflow annotations.")
        uncertain_note = _display_text(record["Uncertain reference(s)"])
        has_uncertainty = bool(uncertain_note or uncertain_mentions)
        confirmed_present = bool(confirmed_ids)
        if conclusion == "No eligible player mentioned" and (confirmed_present or has_uncertainty):
            raise ValueError(f"{review_id} says no eligible player was mentioned but has annotations.")
        if conclusion == "Confirmed eligible mention(s)" and (
            not confirmed_present or has_uncertainty
        ):
            raise ValueError(f"{review_id} has a conclusion inconsistent with its annotations.")
        if conclusion == "Confirmed + uncertain reference(s)" and (
            not confirmed_present or not has_uncertainty
        ):
            raise ValueError(f"{review_id} lacks either a confirmed or uncertain identity.")
        if conclusion == "Uncertain (no confirmed eligible player)" and (
            confirmed_present or not has_uncertainty
        ):
            raise ValueError(f"{review_id} has a conclusion inconsistent with uncertain identities.")
        normalized[review_id] = {
            "season": season,
            "confirmed_player_ids": sorted(set(confirmed_ids)),
            "uncertain_mentions": uncertain_mentions,
            "uncertain_note": uncertain_note,
        }
    return normalized


def _text_chunks(value: Any, review_id: str, field: str) -> list[str]:
    if value is None or value is pd.NA or (isinstance(value, float) and pd.isna(value)):
        text = ""
    else:
        text = str(value)
    if any(ord(char) in {*range(0x00, 0x09), 0x0B, 0x0C, *range(0x0E, 0x20)} for char in text):
        raise ValueError(f"Excel cannot safely preserve a control character in {review_id} {field}.")
    return _split_excel_text(text)


def _carriage_return_marker(
    rows: list[dict[str, Any]], players: pd.DataFrame
) -> str:
    used_characters = {
        character
        for row in rows
        for field in ("title", "selftext", "subreddit", "id")
        for character in _display_text(row.get(field))
    }
    used_characters.update(
        character
        for value in players["player_selection"]
        for character in _display_text(value)
    )
    for codepoint in range(0xE000, 0xF900):
        candidate = chr(codepoint)
        if candidate not in used_characters:
            return candidate
    raise ValueError("Could not find a safe workbook marker for preserving carriage returns.")


def _restore_carriage_returns(workbook_bytes: bytes, marker: str) -> bytes:
    marker_bytes = marker.encode("utf-8")
    restored = BytesIO()
    with ZipFile(BytesIO(workbook_bytes)) as source, ZipFile(
        restored, "w", ZIP_DEFLATED
    ) as destination:
        for item in source.infolist():
            contents = source.read(item.filename)
            if item.filename.endswith(".xml"):
                contents = contents.replace(marker_bytes, b"&#13;")
            destination.writestr(item, contents)
    return restored.getvalue()


def _write_literal(cell: Any, value: Any) -> None:
    if isinstance(value, str):
        cell.value = value
        cell.data_type = "s"
    else:
        cell.value = _scalar(value)


def _style_header(ws: Any, headers: list[str], editable_headers: set[str] | None = None) -> None:
    editable_headers = editable_headers or set()
    for col_num, header in enumerate(headers, 1):
        cell = ws.cell(1, col_num, header)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="244062")
        cell.alignment = Alignment(wrap_text=True, vertical="center")
        if header in editable_headers:
            cell.fill = PatternFill("solid", fgColor="8A6D00")
    ws.row_dimensions[1].height = 32


def _add_list_validation(ws: Any, formula: str, cell_range: str, prompt: str) -> None:
    validation = DataValidation(type="list", formula1=formula, allow_blank=True)
    validation.errorTitle = "Choose a listed value"
    validation.error = "Select a value from the dropdown list."
    validation.promptTitle = "Review entry"
    validation.prompt = prompt
    validation.showErrorMessage = True
    validation.showInputMessage = True
    ws.add_data_validation(validation)
    validation.add(cell_range)


def _set_widths(ws: Any, widths: dict[str, float]) -> None:
    for column, width in widths.items():
        ws.column_dimensions[column].width = width


def _display_chunks(
    rows: list[dict[str, Any]], field: str, heading: str
) -> tuple[list[str], dict[str, list[str]]]:
    chunks_by_id: dict[str, list[str]] = {}
    maximum = 1
    for row in rows:
        chunks = _text_chunks(row.get(field), row["review_id"], field)
        chunks_by_id[row["review_id"]] = chunks
        maximum = max(maximum, len(chunks))
    headers = [heading] + [f"{heading} (continued {index})" for index in range(2, maximum + 1)]
    return headers, chunks_by_id


def _create_review_sheet(
    wb: Workbook,
    sheet_name: str,
    rows: list[dict[str, Any]],
    player_selection_columns: list[str],
    carriage_return_marker: str,
) -> tuple[Any, dict[str, int]]:
    ws = wb[sheet_name]
    title_headers, titles = _display_chunks(rows, "title", "Original Title")
    body_headers, bodies = _display_chunks(rows, "selftext", "Available Original Body")
    headers = [
        "Review ID",
        "Season",
        "Subreddit",
        "Reddit Post ID",
        "Timestamp (UTC)",
        *title_headers,
        *body_headers,
        "Body-availability status",
        *player_selection_columns,
        "Additional-player indicator",
        "Uncertain reference(s)",
        "Reviewer conclusion",
        "Review status",
        "Reviewer notes",
    ]
    editable = {
        *player_selection_columns,
        "Additional-player indicator",
        "Uncertain reference(s)",
        "Reviewer conclusion",
        "Review status",
        "Reviewer notes",
    }
    _style_header(ws, headers, editable)
    header_index = {header: index + 1 for index, header in enumerate(headers)}
    title_start = header_index["Original Title"]
    body_start = header_index["Available Original Body"]
    title_indices = [title_start + i for i in range(len(title_headers))]
    body_indices = [body_start + i for i in range(len(body_headers))]
    first_player_col = header_index[player_selection_columns[0]]
    for row_number, record in enumerate(rows, 2):
        key = record["post_key"]
        body_status = _display_text(record.get("body_status"))
        if not body_status:
            body_available = _scalar(record.get("body_available"))
            body_status = "available" if body_available else "unavailable"
        values: dict[str, Any] = {
            "Review ID": record["review_id"],
            "Season": int(record["season"]),
            "Subreddit": str(record["subreddit"]),
            "Reddit Post ID": _display_text(record.get("id")) or key[2],
            "Timestamp (UTC)": _display_text(record.get("created"))
            or _display_text(record.get("created_utc")),
            "Body-availability status": body_status,
        }
        for header, value in values.items():
            _write_literal(ws.cell(row_number, header_index[header]), value)
        for index, chunk in enumerate(titles[record["review_id"]]):
            _write_literal(
                ws.cell(row_number, title_indices[index]),
                chunk.replace("\r", carriage_return_marker),
            )
        for index, chunk in enumerate(bodies[record["review_id"]]):
            _write_literal(
                ws.cell(row_number, body_indices[index]),
                chunk.replace("\r", carriage_return_marker),
            )
        for offset in range(6):
            _write_literal(ws.cell(row_number, first_player_col + offset), "")
        _write_literal(ws.cell(row_number, header_index["Additional-player indicator"]), "")
        for header in (
            "Uncertain reference(s)",
            "Reviewer conclusion",
            "Reviewer notes",
        ):
            _write_literal(ws.cell(row_number, header_index[header]), "")
        _write_literal(ws.cell(row_number, header_index["Review status"]), "Not started")
        ws.row_dimensions[row_number].height = 96
        for col in title_indices + body_indices:
            ws.cell(row_number, col).alignment = Alignment(wrap_text=True, vertical="top")
        for col in range(first_player_col, first_player_col + 6):
            ws.cell(row_number, col).fill = PatternFill("solid", fgColor="FFF2CC")
        for col in (
            header_index["Uncertain reference(s)"],
            header_index["Reviewer conclusion"],
            header_index["Review status"],
            header_index["Reviewer notes"],
        ):
            ws.cell(row_number, col).fill = PatternFill("solid", fgColor="FFF2CC")
    last_row = len(rows) + 1
    ws.freeze_panes = "F2"
    ws.auto_filter.ref = f"A1:{ws.cell(1, len(headers)).column_letter}{last_row}"
    status_col = get_column_letter(header_index["Review status"])
    status_range = f"{status_col}2:{status_col}{last_row}"
    ws.conditional_formatting.add(
        status_range,
        FormulaRule(formula=[f'{status_col}2="Complete"'], fill=PatternFill("solid", fgColor="C6E0B4")),
    )
    ws.conditional_formatting.add(
        status_range,
        FormulaRule(formula=[f'{status_col}2="In progress"'], fill=PatternFill("solid", fgColor="FFE699")),
    )
    ws.conditional_formatting.add(
        status_range,
        FormulaRule(formula=[f'{status_col}2="Not started"'], fill=PatternFill("solid", fgColor="F4CCCC")),
    )
    _add_list_validation(
        ws,
        f'"{",".join(REVIEW_STATUSES)}"',
        f"{status_col}2:{status_col}{last_row}",
        "Mark your review progress independently of the conclusion.",
    )
    conclusion_col = ws.cell(1, header_index["Reviewer conclusion"]).column_letter
    conclusion_values = ",".join(REVIEW_CONCLUSIONS)
    _add_list_validation(
        ws,
        f'"{conclusion_values}"',
        f"{conclusion_col}2:{conclusion_col}{last_row}",
        "A blank conclusion is not a negative annotation.",
    )
    overflow_col = get_column_letter(header_index["Additional-player indicator"])
    uncertain_col = get_column_letter(header_index["Uncertain reference(s)"])
    player_first = get_column_letter(first_player_col)
    player_last = get_column_letter(first_player_col + 5)
    conflict_fill = PatternFill("solid", fgColor="F4CCCC")
    conclusion_range = f"{conclusion_col}2:{conclusion_col}{last_row}"
    ws.conditional_formatting.add(
        conclusion_range,
        FormulaRule(
            formula=[f'AND(${status_col}2="Complete",${conclusion_col}2="")'],
            fill=conflict_fill,
        ),
    )
    ws.conditional_formatting.add(
        conclusion_range,
        FormulaRule(
            formula=[
                f'AND(${status_col}2="Complete",${conclusion_col}2="No eligible player mentioned",'
                f'OR(COUNTA(${player_first}2:${player_last}2)>0,${overflow_col}2="Yes",${uncertain_col}2<>""))'
            ],
            fill=conflict_fill,
        ),
    )
    ws.conditional_formatting.add(
        conclusion_range,
        FormulaRule(
            formula=[
                f'AND(${status_col}2="Complete",${conclusion_col}2="Confirmed eligible mention(s)",'
                f'COUNTA(${player_first}2:${player_last}2)=0,${overflow_col}2<>"Yes")'
            ],
            fill=conflict_fill,
        ),
    )
    _add_list_validation(
        ws,
        '"Yes,No"',
        f"{overflow_col}2:{overflow_col}{last_row}",
        "Select Yes when additional or complex identities are recorded on Player Annotations.",
    )
    for index in range(6):
        col = get_column_letter(first_player_col + index)
        _add_list_validation(
            ws,
            f'=INDIRECT("EligiblePlayers_"&$B2)',
            f"{col}2:{col}{last_row}",
            "Choose a season-eligible player by name; add more identities on Player Annotations.",
        )
    widths = {
        "A": 34,
        "B": 10,
        "C": 20,
        "D": 18,
        "E": 25,
    }
    _set_widths(ws, widths)
    for col in title_indices:
        ws.column_dimensions[get_column_letter(col)].width = 50
    for col in body_indices:
        ws.column_dimensions[get_column_letter(col)].width = 72
    for header in player_selection_columns:
        ws.column_dimensions[get_column_letter(header_index[header])].width = 27
    _set_widths(
        ws,
        {
            get_column_letter(header_index["Body-availability status"]): 24,
            get_column_letter(header_index["Additional-player indicator"]): 22,
            get_column_letter(header_index["Uncertain reference(s)"]): 38,
            get_column_letter(header_index["Reviewer conclusion"]): 40,
            get_column_letter(header_index["Review status"]): 18,
            get_column_letter(header_index["Reviewer notes"]): 42,
        },
    )
    return ws, header_index


def _write_instructions(wb: Workbook) -> None:
    ws = wb["Instructions"]
    rows = [
        ["Player Identification Manual Review", "Phase-one blinded review; no algorithm evidence is included."],
        ["Goal", "Identify eligible players explicitly or contextually mentioned in the original text available to the algorithm."],
        ["Review order", "Read the title and available body first. Record human selections and conclusion before consulting any external algorithm results."],
        ["Not sentiment", "Count an identifiable player mention regardless of whether the text is positive, negative, neutral, or the player is the main subject."],
        ["Multiple players", "Use the six inline name selections first. For more, set Additional-player indicator to Yes and add identities on Player Annotations. Do not duplicate the same player in inline and overflow entries."],
        ["Name selection", "Use the season-specific dropdown. Yahoo IDs are supplied by the reference lookup; do not type IDs manually."],
        ["Full names", "A clear full player name is a confirmed mention."],
        ["Initials and punctuation", "Treat recognizable spelling and punctuation variants as mentions when identity is clear (for example, D.K. Metcalf)."],
        ["Surname-only", "Count a surname when the available post context identifies one eligible player. If multiple eligible players are plausible, record an uncertain reference."],
        ["Nicknames and abbreviations", "Count recognizable references when the identity is clear in context. Record the reference type and optional text quote."],
        ["Multiple players", "Record each distinct eligible player once per post, even if the player is named multiple times."],
        ["Ambiguous references", "Use uncertainty only when an actual available reference cannot confidently be resolved. Record plausible candidates in Player Annotations when possible."],
        ["Unrelated names", "Do not count a common word or unrelated person merely because it matches a player name."],
        ["Unavailable body", "Review the title and any remaining text. If no eligible player reference appears in available text, explicitly choose 'No eligible player mentioned'. Missing body alone does not require uncertainty."],
        ["Ineligible players", "Do not add a player outside the eligible Yahoo population for that season."],
        ["Conclusion", "Choose an explicit conclusion. Blank annotations or a blank conclusion are not confirmation that no player was mentioned."],
        ["Review status", "Set Not started, In progress, or Complete independently of the conclusion. A complete review can include both confirmed and uncertain identities."],
        ["Progress and saving", "Use the Progress sheet and filter Review status to resume. Save this workbook in the same local data folder; never replace it with a newly generated template."],
        ["Privacy", "This workbook includes only the 250 sampled 2023–2024 posts. Do not copy it into GitHub or the repository's tracked files."],
        ["When finished", "Save and close this workbook, then provide the saved copy for a separate evaluation export. No matching-quality metric is calculated in this phase."],
    ]
    for row_number, row in enumerate(rows, 1):
        for col_number, value in enumerate(row, 1):
            _write_literal(ws.cell(row_number, col_number), value)
            ws.cell(row_number, col_number).alignment = Alignment(wrap_text=True, vertical="top")
    ws["A1"].font = Font(bold=True, size=16, color="FFFFFF")
    ws["A1"].fill = PatternFill("solid", fgColor="244062")
    ws["B1"].fill = PatternFill("solid", fgColor="244062")
    ws.column_dimensions["A"].width = 26
    ws.column_dimensions["B"].width = 110
    for row_number in range(2, len(rows) + 1):
        ws.row_dimensions[row_number].height = 42
    ws.freeze_panes = "A2"


def _write_progress(wb: Workbook, row_counts: dict[str, int], status_columns: dict[str, str]) -> None:
    ws = wb["Progress"]
    headers = ["Sample", "Total posts", "Not started", "In progress", "Complete", "Percent complete"]
    _style_header(ws, headers)
    for row_number, sample_type in enumerate(("Random Review", "Targeted Review"), 2):
        total = row_counts[sample_type]
        status_col = status_columns[sample_type]
        last_row = total + 1
        _write_literal(ws.cell(row_number, 1), sample_type)
        _write_literal(ws.cell(row_number, 2), total)
        for column, status in ((3, "Not started"), (4, "In progress"), (5, "Complete")):
            _write_literal(
                ws.cell(row_number, column),
                f'=COUNTIF(\'{sample_type}\'!${status_col}$2:${status_col}${last_row},"{status}")',
            )
            ws.cell(row_number, column).data_type = "f"
        _write_literal(ws.cell(row_number, 6), f"=IF(B{row_number}=0,0,E{row_number}/B{row_number})")
        ws.cell(row_number, 6).data_type = "f"
        ws.cell(row_number, 6).number_format = "0%"
    ws["A5"] = "Review all 200 random posts and all 50 targeted posts. Targeted results are diagnostic only."
    ws["A5"].alignment = Alignment(wrap_text=True)
    ws.merge_cells("A5:F5")
    _set_widths(ws, {"A": 30, "B": 16, "C": 16, "D": 16, "E": 16, "F": 20})
    ws.freeze_panes = "A2"


def _write_player_reference(wb: Workbook, players: pd.DataFrame) -> dict[int, str]:
    ws = wb["Player Reference"]
    headers = ["Season", "Player selection", "Canonical name", "Position", "Yahoo player ID"]
    _style_header(ws, headers)
    season_rows: dict[int, list[int]] = {}
    for row_number, record in enumerate(players.to_dict("records"), 2):
        season = int(record["season"])
        season_rows.setdefault(season, []).append(row_number)
        values = [
            season,
            str(record["player_selection"]),
            str(record["name"]),
            str(record["position"]),
            str(record["player_id"]),
        ]
        for col_number, value in enumerate(values, 1):
            _write_literal(ws.cell(row_number, col_number), value)
    for season, rows in season_rows.items():
        name = f"EligiblePlayers_{season}"
        ws_parent = f"'Player Reference'!$B${rows[0]}:$B${rows[-1]}"
        wb.defined_names.add(DefinedName(name, attr_text=ws_parent))
    ws.auto_filter.ref = f"A1:E{len(players) + 1}"
    ws.freeze_panes = "A2"
    _set_widths(ws, {"A": 12, "B": 38, "C": 34, "D": 16, "E": 20})
    return {season: rows[0] for season, rows in season_rows.items()}


def _write_annotations(wb: Workbook) -> None:
    ws = wb["Player Annotations"]
    headers = [
        "Review ID",
        "Mention group",
        "Season",
        "Certainty",
        "Player selection",
        "Reference type",
        "Available-text quote (optional)",
        "Candidate / context notes (optional)",
    ]
    _style_header(ws, headers, set(headers))
    ws.freeze_panes = "A2"
    table = Table(displayName="PlayerAnnotations", ref="A1:H2")
    table.tableStyleInfo = TableStyleInfo(
        name="TableStyleMedium2",
        showFirstColumn=False,
        showLastColumn=False,
        showRowStripes=True,
        showColumnStripes=False,
    )
    ws.add_table(table)
    _set_widths(
        ws,
        {"A": 34, "B": 18, "C": 10, "D": 18, "E": 38, "F": 26, "G": 58, "H": 54},
    )
    max_row = 1_048_576
    _add_list_validation(
        ws,
        '"Confirmed,Uncertain"',
        f"D2:D{max_row}",
        "Use Uncertain only for an available reference that cannot be confidently resolved.",
    )
    _add_list_validation(
        ws,
        f'"{",".join(REFERENCE_TYPES)}"',
        f"F2:F{max_row}",
        "Select the form of the reference.",
    )
    _add_list_validation(
        ws,
        '=INDIRECT("EligiblePlayers_"&$C2)',
        f"E2:E{max_row}",
        "Choose a player by season-specific name; leave blank when identity is unresolved.",
    )
    ws.sheet_properties.pageSetUpPr.fitToPage = True


def _write_sampling_metadata(wb: Workbook, metadata: dict[str, Any]) -> None:
    ws = wb["Sampling Metadata"]
    rows = [
        ("Field", "Value"),
        ("Development seasons", "2023, 2024"),
        ("Random review size", "200 posts"),
        ("Targeted review size", "50 posts"),
        ("Sampling seed", str(RANDOM_STATE)),
        ("Workbook created (UTC)", metadata["created_at_utc"]),
        ("Notebook SHA-256", metadata["notebook_sha256"]),
        ("Git HEAD", metadata["git_head"]),
        ("Sample membership SHA-256 (random)", metadata["sample_membership_sha256"]["random"]),
        ("Sample membership SHA-256 (targeted)", metadata["sample_membership_sha256"]["targeted"]),
        ("Historical input hashes", "Not recorded before this export; current hashes are in the local evaluation metadata artifact."),
        ("Use", "Reviewer-facing metadata only. Row-level design strata and selection categories are not shown here."),
    ]
    for row_number, row in enumerate(rows, 1):
        for col_number, value in enumerate(row, 1):
            _write_literal(ws.cell(row_number, col_number), value)
            ws.cell(row_number, col_number).alignment = Alignment(wrap_text=True, vertical="top")
    _style_header(ws, ["Field", "Value"])
    ws.column_dimensions["A"].width = 40
    ws.column_dimensions["B"].width = 105
    for row_number in range(2, len(rows) + 1):
        ws.row_dimensions[row_number].height = 35
    ws.freeze_panes = "A2"


def _make_evaluation_artifacts(
    namespace: dict[str, Any],
    random_rows: list[dict[str, Any]],
    targeted_rows: list[dict[str, Any]],
    key_to_review_id: dict[tuple[int, str, str], str],
    checks: dict[str, Any],
    input_hashes: dict[str, str],
    notebook_hash: str,
    git_head: str,
    created_at: datetime,
) -> tuple[dict[str, Any], dict[str, Any]]:
    random_summary = namespace["random_review_summary"]
    targeted_summary = namespace["targeted_review_summary"]
    random_by_key = {
        (int(row.season), str(row.stratum)): row._asdict()
        for row in random_summary.itertuples(index=False)
    }
    targeted_category_by_key = {
        (str(row.season), str(row.category)): int(row.sample_size)
        for row in targeted_summary.itertuples(index=False)
    }
    predictions: dict[tuple[int, str, str], set[str]] = {}
    occurrence_records: dict[tuple[int, str, str], list[dict[str, Any]]] = {}
    occurrence_columns = [
        "yahoo_player_id",
        "canonical_name",
        "position",
        "location",
        "matched_text",
        "matching_method",
        "match_tier",
        "ambiguity_flag",
        "offset_start",
        "offset_end",
        "surrounding_context",
    ]
    occurrences = namespace["occurrences"]
    for record in occurrences.to_dict("records"):
        key = _post_key(
            {
                "season": record["season"],
                "subreddit": record["subreddit"],
                "reddit_post_id": record["reddit_post_id"],
            }
        )
        if key not in key_to_review_id:
            continue
        predictions.setdefault(key, set()).add(str(record["yahoo_player_id"]))
        occurrence_records.setdefault(key, []).append(
            {column: _scalar(record.get(column)) for column in occurrence_columns if column in record}
        )

    ambiguity_records: dict[tuple[int, str, str], list[dict[str, Any]]] = {}
    ambiguity = namespace.get("ambiguity_occurrences")
    if isinstance(ambiguity, pd.DataFrame) and not ambiguity.empty:
        for record in ambiguity.to_dict("records"):
            key = _post_key(
                {
                    "season": record["season"],
                    "subreddit": record["subreddit"],
                    "reddit_post_id": record["reddit_post_id"],
                }
            )
            if key not in key_to_review_id:
                continue
            ambiguity_records.setdefault(key, []).append(_jsonable(record))

    manifest: list[dict[str, Any]] = []
    for sample_type, rows in (("random", random_rows), ("targeted", targeted_rows)):
        for row in rows:
            key = row["post_key"]
            sample_entry: dict[str, Any] = {
                "review_id": row["review_id"],
                "sample_type": sample_type,
                "season": key[0],
                "subreddit": key[1],
                "reddit_post_id": key[2],
                "algorithm_predicted_player_ids": sorted(predictions.get(key, set())),
                "algorithm_matched": bool(predictions.get(key)),
            }
            if sample_type == "random":
                stratum = str(row["review_stratum"])
                summary = random_by_key[(key[0], stratum)]
                population_size = int(summary["population_size"])
                sample_size = int(summary["sample_size"])
                sample_entry.update(
                    {
                        "sampling_stratum": stratum,
                        "population_size": population_size,
                        "sample_size": sample_size,
                        "sampling_probability": sample_size / population_size,
                        "design_weight": population_size / sample_size,
                    }
                )
            else:
                category = str(row.get("review_category", ""))
                sample_entry["targeted_category"] = category
                sample_entry["targeted_category_sample_size"] = targeted_category_by_key.get(
                    (str(key[0]), category),
                    targeted_category_by_key.get(("multiple", category), 0),
                )
            manifest.append(sample_entry)

    metadata = {
        "artifact_version": 1,
        "created_at_utc": created_at.isoformat(),
        "historical_input_hashes_recorded": False,
        "historical_input_hash_limitation": (
            "No input hashes were recorded with the successful Notebook 05 execution. "
            "These hashes describe the current development inputs only."
        ),
        "current_development_input_sha256": input_hashes,
        "notebook_path": str(NOTEBOOK.relative_to(ROOT)),
        "notebook_sha256": notebook_hash,
        "git_head": git_head,
        "kernel": KERNEL_NAME,
        "python_version": sys.version.split()[0],
        "package_versions": {
            package: version(package)
            for package in (
                "numpy",
                "pandas",
                "openpyxl",
                "et-xmlfile",
                "nbclient",
                "nbformat",
                "ipykernel",
                "matplotlib",
                "seaborn",
            )
        },
        "sampling_seed": RANDOM_STATE,
        "baseline_counts": checks["baseline_counts"],
        "detected_eligible_player_coverage_percentage": checks["coverage_percentage"],
        "random_strata": checks["random_strata"],
        "targeted_category_counts": checks["targeted_category_counts"],
        "sample_manifest": manifest,
        "saved_preview_ids_checked": {
            "random": checks["previously_displayed_random_ids_checked"],
            "targeted": checks["previously_displayed_targeted_ids_checked"],
        },
        "sample_membership_sha256": checks["sample_membership_sha256"],
        "methodology_for_later_evaluation": [
            "Compare season-specific player-post identity sets for player-post-level TP, FP, and FN.",
            "Weight each random-sample stratum by N_h/n_h and compute weighted precision, recall, and F1 from weighted totals.",
            "Report targeted diagnostics separately; do not use targeted posts for representative population estimates.",
            "Validate stable review IDs, duplicate identities across inline and overflow annotations, Yahoo name-to-ID mappings, and conclusion/annotation conflicts before evaluation.",
            "Do not automatically classify unresolved human identities as false positives or false negatives.",
            "Run explicitly defined sensitivity scenarios for unresolved identities.",
            "Document that validation is by a single human reviewer.",
        ],
    }
    evidence = {
        "artifact_version": 1,
        "created_at_utc": created_at.isoformat(),
        "records": [
            {
                "review_id": row["review_id"],
                "accepted_matching_evidence": occurrence_records.get(row["post_key"], []),
                "ambiguity_evidence": ambiguity_records.get(row["post_key"], []),
            }
            for row in random_rows + targeted_rows
        ],
    }
    return _jsonable(metadata), _jsonable(evidence)


def _write_new_file(path: Path, contents: bytes) -> None:
    with path.open("xb") as stream:
        stream.write(contents)


def _choose_output_paths(output_dir: Path) -> tuple[Path, Path, Path]:
    base = "Player_Matching_Blind_Review"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    for suffix in ("", f"_{stamp}", *(f"_{stamp}_{index}" for index in range(1, 1000))):
        workbook = output_dir / f"{base}{suffix}.xlsx"
        metadata = output_dir / f"Player_Matching_Evaluation_Metadata{suffix}.json"
        evidence = output_dir / f"Player_Matching_Evidence{suffix}.json"
        if not any(path.exists() for path in (workbook, metadata, evidence)):
            return workbook, metadata, evidence
    raise FileExistsError("Could not find non-colliding output names.")


def _create_workbook(
    random_rows: list[dict[str, Any]],
    targeted_rows: list[dict[str, Any]],
    players: pd.DataFrame,
    metadata: dict[str, Any],
) -> bytes:
    wb = Workbook()
    wb.remove(wb.active)
    for sheet_name in SHEET_NAMES:
        wb.create_sheet(sheet_name)
    _write_instructions(wb)
    _write_player_reference(wb, players)
    _write_annotations(wb)

    player_columns = [f"Player selection {index}" for index in range(1, 7)]
    carriage_return_marker = _carriage_return_marker(
        random_rows + targeted_rows, players
    )
    _, random_headers = _create_review_sheet(
        wb, "Random Review", random_rows, player_columns, carriage_return_marker
    )
    _, targeted_headers = _create_review_sheet(
        wb, "Targeted Review", targeted_rows, player_columns, carriage_return_marker
    )
    status_columns: dict[str, str] = {}
    for name, headers in (("Random Review", random_headers), ("Targeted Review", targeted_headers)):
        status_columns[name] = get_column_letter(headers["Review status"])
    _write_progress(
        wb,
        {"Random Review": len(random_rows), "Targeted Review": len(targeted_rows)},
        status_columns,
    )
    _write_sampling_metadata(wb, metadata)

    for season in (2023, 2024):
        if not any(int(item["season"]) == season for item in players.to_dict("records")):
            raise RuntimeError(f"No eligible players found for season {season}.")
    wb.calculation.fullCalcOnLoad = True
    wb.calculation.forceFullCalc = True
    wb.calculation.calcMode = "auto"
    buffer = BytesIO()
    wb.save(buffer)
    return _restore_carriage_returns(buffer.getvalue(), carriage_return_marker)


def _verify_workbook(
    workbook_path: Path,
    random_rows: list[dict[str, Any]],
    targeted_rows: list[dict[str, Any]],
) -> dict[str, Any]:
    wb = load_workbook(workbook_path, data_only=False)
    if wb.sheetnames != SHEET_NAMES:
        raise AssertionError(f"Unexpected workbook worksheets: {wb.sheetnames}")
    random_ws = wb["Random Review"]
    targeted_ws = wb["Targeted Review"]
    reference_ws = wb["Player Reference"]
    annotations_ws = wb["Player Annotations"]
    if random_ws.max_row - 1 != 200 or targeted_ws.max_row - 1 != 50:
        raise AssertionError("Workbook review row counts are incorrect.")
    if reference_ws.max_row - 1 != 354:
        raise AssertionError("Workbook Player Reference must contain 354 rows.")
    if annotations_ws.max_row > 2 or any(
        annotations_ws.cell(2, column).value not in (None, "") for column in range(1, 9)
    ):
        raise AssertionError("Human annotation fields are not blank in the initial workbook.")

    expected_random_ids = [row["review_id"] for row in random_rows]
    expected_targeted_ids = [row["review_id"] for row in targeted_rows]
    random_id_col = 1
    target_id_col = 1
    actual_random_ids = [random_ws.cell(row, random_id_col).value for row in range(2, 202)]
    actual_targeted_ids = [targeted_ws.cell(row, target_id_col).value for row in range(2, 52)]
    if actual_random_ids != expected_random_ids or len(set(actual_random_ids)) != 200:
        raise AssertionError("Random Review IDs are missing, duplicated, or unstable.")
    if actual_targeted_ids != expected_targeted_ids or len(set(actual_targeted_ids)) != 50:
        raise AssertionError("Targeted Review IDs are missing, duplicated, or unstable.")
    if set(actual_random_ids) & set(actual_targeted_ids):
        raise AssertionError("Random and targeted Review IDs overlap.")

    for ws, expected_rows in ((random_ws, random_rows), (targeted_ws, targeted_rows)):
        headers = {cell.value: cell.column for cell in ws[1]}
        human_fields = [
            *(f"Player selection {index}" for index in range(1, 7)),
            "Additional-player indicator",
            "Uncertain reference(s)",
            "Reviewer conclusion",
            "Reviewer notes",
        ]
        for row_number, expected in enumerate(expected_rows, 2):
            if ws.cell(row_number, headers["Review status"]).value != "Not started":
                raise AssertionError("Review status does not start as Not started.")
            if any(ws.cell(row_number, headers[field]).value not in (None, "") for field in human_fields):
                raise AssertionError("A human annotation field is not blank.")
            for source_field, heading in (("title", "Original Title"), ("selftext", "Available Original Body")):
                chunk_headers = [
                    name for name in headers
                    if name == heading or (isinstance(name, str) and name.startswith(heading + " (continued "))
                ]
                chunk_headers.sort(key=lambda name: 1 if name == heading else int(name.rsplit(" ", 1)[1].rstrip(")")))
                rebuilt = "".join(
                    str(ws.cell(row_number, headers[name]).value or "") for name in chunk_headers
                )
                original = expected.get(source_field)
                expected_text = (
                    ""
                    if original is None or bool(pd.isna(original))
                    else str(original)
                )
                if rebuilt != expected_text:
                    raise AssertionError(f"Original {source_field} was altered or truncated for {expected['review_id']}.")
                for name in chunk_headers:
                    cell = ws.cell(row_number, headers[name])
                    if cell.data_type == "f":
                        raise AssertionError("A Reddit text cell is stored as an executable formula.")
                    if isinstance(cell.value, str) and _utf16_units(cell.value) > TEXT_CHUNK_UNITS:
                        raise AssertionError("A Reddit text chunk exceeds the safe Excel cell limit.")

        forbidden_headers = {
            str(cell.value).strip().lower()
            for row in ws.iter_rows(min_row=1, max_row=1)
            for cell in row
            if cell.value is not None
        } & FORBIDDEN_WORKBOOK_HEADERS
        if forbidden_headers:
            raise AssertionError(f"Algorithm-derived headers leaked into {ws.title}: {forbidden_headers}")
        for validation in ws.data_validations.dataValidation:
            if validation.type != "list":
                continue
            if "EligiblePlayers_" in str(validation.formula1):
                continue
            if validation.formula1 != '"Not started,In progress,Complete"' and not str(
                validation.formula1
            ).startswith('"'):
                raise AssertionError(f"Unexpected data validation in {ws.title}: {validation.formula1}")

    player_pairs = [
        (int(reference_ws.cell(row, 1).value), str(reference_ws.cell(row, 5).value))
        for row in range(2, reference_ws.max_row + 1)
    ]
    if len(player_pairs) != 354 or len(set(player_pairs)) != 354:
        raise AssertionError("Player Reference identities are missing or duplicated.")
    if len(wb.defined_names) != 2:
        raise AssertionError("Season-specific player dropdown ranges are not defined.")
    if len(random_ws.data_validations.dataValidation) < 9 or len(
        targeted_ws.data_validations.dataValidation
    ) < 9:
        raise AssertionError("Expected player and review-status dropdown validations are missing.")
    safe_sheets = ("Instructions", "Progress", "Player Reference", "Player Annotations", "Sampling Metadata")
    for sheet_name in safe_sheets:
        for row in wb[sheet_name].iter_rows():
            for cell in row:
                if isinstance(cell.value, str) and cell.value.strip().lower() in FORBIDDEN_BLIND_LABELS:
                    raise AssertionError(f"Algorithm metadata leaked into {sheet_name}.")
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                if cell.data_type == "f":
                    if ws.title != "Progress":
                        raise AssertionError(f"Unexpected formula in worksheet {ws.title}.")
    return {
        "worksheets": wb.sheetnames,
        "random_records": random_ws.max_row - 1,
        "targeted_records": targeted_ws.max_row - 1,
        "eligible_reference_records": reference_ws.max_row - 1,
        "blank_annotation_rows": 1 if all(
            annotations_ws.cell(2, column).value in (None, "") for column in range(1, 9)
        ) else 0,
        "random_data_validations": len(random_ws.data_validations.dataValidation),
        "targeted_data_validations": len(targeted_ws.data_validations.dataValidation),
        "formula_cells": sum(
            1 for ws in wb.worksheets for row in ws.iter_rows() for cell in row if cell.data_type == "f"
        ),
    }


def export_from_namespace(
    namespace: dict[str, Any],
    *,
    notebook_path: Path,
    expected_input_hashes: dict[str, str],
    expected_notebook_sha256: str,
    output_dir: Path = OUTPUT_DIR,
) -> None:
    current_notebook_hash = _sha256_file(notebook_path)
    if current_notebook_hash != expected_notebook_sha256:
        raise RuntimeError("Notebook 05 changed during execution; refusing to export.")
    current_inputs = {
        str(path.relative_to(ROOT)): _sha256_file(path) for path in _development_input_files(ROOT)
    }
    if current_inputs != expected_input_hashes:
        raise RuntimeError("A development input changed during Notebook 05 execution; refusing to export.")
    saved = _saved_notebook_checks(notebook_path)
    checks = _check_baseline(namespace, saved)
    random_rows, random_ids = _make_review_rows(namespace["random_review"], "random")
    targeted_rows, targeted_ids = _make_review_rows(namespace["targeted_review"], "targeted")
    if random_ids.keys() & targeted_ids.keys():
        raise RuntimeError("Sample membership overlaps after stable Review ID construction.")
    all_review_ids = [row["review_id"] for row in random_rows + targeted_rows]
    if len(all_review_ids) != len(set(all_review_ids)):
        raise RuntimeError("Stable Review IDs are not unique.")
    checks["sample_membership_sha256"] = {
        sample_type: _sha256_bytes(
            "\n".join(sorted(row["review_id"] for row in rows)).encode("utf-8")
        )
        for sample_type, rows in (("random", random_rows), ("targeted", targeted_rows))
    }

    players = _make_player_reference(namespace["yahoo_eligible"])
    if len(players) != BASELINE["eligible_player_seasons"]:
        raise RuntimeError("Player Reference row count differs from the confirmed baseline.")
    created_at = datetime.now(timezone.utc)
    git_head = _git_head(ROOT)
    metadata = {
        "created_at_utc": created_at.isoformat(),
        "notebook_sha256": current_notebook_hash,
        "git_head": git_head,
        "sample_membership_sha256": checks["sample_membership_sha256"],
    }
    workbook_bytes = _create_workbook(random_rows, targeted_rows, players, metadata)
    evaluation_metadata, matching_evidence = _make_evaluation_artifacts(
        namespace,
        random_rows,
        targeted_rows,
        {**random_ids, **targeted_ids},
        checks,
        current_inputs,
        current_notebook_hash,
        git_head,
        created_at,
    )

    output_dir.mkdir(parents=True, exist_ok=True)
    workbook_path, metadata_path, evidence_path = _choose_output_paths(output_dir)
    created_paths: list[Path] = []
    try:
        _write_new_file(workbook_path, workbook_bytes)
        created_paths.append(workbook_path)
        _write_new_file(
            metadata_path,
            json.dumps(evaluation_metadata, indent=2, ensure_ascii=False).encode("utf-8"),
        )
        created_paths.append(metadata_path)
        _write_new_file(
            evidence_path,
            json.dumps(matching_evidence, indent=2, ensure_ascii=False).encode("utf-8"),
        )
        created_paths.append(evidence_path)
        verification = _verify_workbook(workbook_path, random_rows, targeted_rows)
        for artifact in created_paths:
            result = subprocess.run(
                ["git", "-C", str(ROOT), "check-ignore", "-q", str(artifact.relative_to(ROOT))],
                check=False,
            )
            if result.returncode != 0:
                raise RuntimeError(f"Generated data artifact is not ignored by Git: {artifact}")
    except Exception:
        for artifact in created_paths:
            artifact.unlink(missing_ok=True)
        raise
    print("Verified phase-one workbook:", workbook_path)
    print("Evaluation metadata:", metadata_path)
    print("Matching evidence:", evidence_path)
    print("Workbook checks:", json.dumps(verification, sort_keys=True))


def main() -> None:
    if not NOTEBOOK.is_file():
        raise FileNotFoundError(NOTEBOOK)
    input_files = _development_input_files(ROOT)
    input_hashes = {str(path.relative_to(ROOT)): _sha256_file(path) for path in input_files}
    notebook_hash = _sha256_file(NOTEBOOK)
    saved = _saved_notebook_checks(NOTEBOOK)
    if not saved["random_preview"] or not saved["targeted_preview"]:
        raise RuntimeError("Saved Notebook 05 does not contain sample IDs to cross-check.")

    code = "\n".join(
        [
            "from pathlib import Path",
            "from scripts.export_player_matching_blind_review import export_from_namespace",
            (
                "export_from_namespace(globals(), "
                f"notebook_path=Path({str(NOTEBOOK)!r}), "
                f"expected_input_hashes={input_hashes!r}, "
                f"expected_notebook_sha256={notebook_hash!r})"
            ),
        ]
    )
    notebook = nbformat.read(NOTEBOOK, as_version=4)
    notebook.cells.append(nbformat.v4.new_code_cell(code))
    client = NotebookClient(
        notebook,
        timeout=3600,
        kernel_name=KERNEL_NAME,
        resources={"metadata": {"path": str(ROOT)}},
        allow_errors=False,
    )
    executed = client.execute()
    errors = [
        (cell.get("id"), output.get("ename"), output.get("evalue"))
        for cell in executed.cells
        for output in cell.get("outputs", [])
        if output.get("output_type") == "error"
    ]
    if errors:
        raise RuntimeError(f"Notebook execution reported errors: {errors}")


if __name__ == "__main__":
    main()
