"""Evaluate frozen Notebook 05 predictions against consolidated annotations."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from openpyxl import load_workbook

if __package__:
    from .export_player_matching_blind_review import validate_completed_annotations
else:
    from export_player_matching_blind_review import validate_completed_annotations


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_INPUT_DIR = ROOT / "data" / "manual_validation"
DEFAULT_OUTPUT_DIR = DEFAULT_INPUT_DIR / "player_matching_evaluation"
DEVELOPMENT_SEASONS = {2023, 2024}
REVIEW_SHEETS = ("Random Review", "Targeted Review")
RANDOM_STATE = 2021
BOOTSTRAP_REPLICATES = 2_000
INPUT_FILENAMES = (
    "Player_Matching_Blind_Review_Consolidated.xlsx",
    "Player_Matching_Evaluation_Metadata.json",
    "Player_Matching_Evidence.json",
    "Player_Matching_Consolidation_Audit.json",
    "Player_Matching_Bulk_Entry_Validation.xlsx",
)

# These are evaluation-only readings of the preserved uncertainty notes. They
# never alter the frozen algorithm predictions or consolidated annotations.
UNCERTAINTY_CANDIDATES = {
    "R-2024-DynastyFF-1dyu84r": [
        {
            "player_selection": "Ja'Marr Chase",
            "source_marker": "Chase",
            "interpretation": "Likely Ja'Marr Chase from the elite receiver comparison; first name is omitted.",
        },
        {
            "player_selection": "Amon-Ra St. Brown",
            "source_marker": "ASB",
            "interpretation": "ASB is consistent with the named Amon-Ra St. Brown abbreviation.",
        },
    ],
    "R-2023-fantasyfootball-161ge81": [
        {
            "player_selection": "Bijan Robinson",
            "source_marker": "bijam",
            "interpretation": "Likely a misspelling of Bijan in the trade title.",
        },
    ],
    "T-2024-DynastyFF-1dfpt0y": [
        {
            "player_selection": "Brian Thomas Jr.",
            "source_marker": "BTJ",
            "interpretation": "BTJ is used in the Jaguars WR context and Brian Thomas Jr. is already a confirmed overflow annotation.",
        },
    ],
}


class EvaluationError(RuntimeError):
    """Raised when an evaluation input fails a required validation gate."""


def _text(value: Any) -> str:
    if value is None or value is pd.NA:
        return ""
    if isinstance(value, float) and math.isnan(value):
        return ""
    return str(value).strip()


def _source_text(value: Any) -> str:
    if value is None or value is pd.NA:
        return ""
    if isinstance(value, float) and math.isnan(value):
        return ""
    return str(value)


def _identifier(value: Any) -> str:
    text = _text(value)
    if text.endswith(".0") and text[:-2].isdigit():
        return text[:-2]
    return text


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sheet_records(worksheet: Any) -> tuple[list[str], list[tuple[int, dict[str, Any]]]]:
    iterator = worksheet.iter_rows(values_only=True)
    header_row = next(iterator, ())
    headers = [str(value) if value is not None else "" for value in header_row]
    records = [
        (row_number, dict(zip(headers, row)))
        for row_number, row in enumerate(iterator, 2)
    ]
    return headers, records


def _nonblank_records(worksheet: Any) -> list[tuple[int, dict[str, Any]]]:
    _, records = _sheet_records(worksheet)
    return [
        (row_number, record)
        for row_number, record in records
        if any(value not in (None, "") for value in record.values())
    ]


def _load_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise EvaluationError(f"Could not read JSON input {path.name}: {error}") from error
    if not isinstance(payload, dict):
        raise EvaluationError(f"Expected a JSON object in {path.name}.")
    return payload


def _require_close(actual: float, expected: float, label: str) -> None:
    if not math.isclose(actual, expected, rel_tol=1e-12, abs_tol=1e-14):
        raise EvaluationError(f"{label} mismatch: found {actual}, expected {expected}.")


def _verify_validation_report(path: Path) -> None:
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        if workbook.sheetnames != ["Validation Report"]:
            raise EvaluationError("Consolidation validation workbook has an unexpected sheet structure.")
        values = list(workbook["Validation Report"].iter_rows(values_only=True))
    finally:
        workbook.close()
    if len(values) != 2 or values[1][0] != "No validation issues found.":
        raise EvaluationError("The consolidation validation report contains issues.")


def _verify_consolidation_audit(
    audit: dict[str, Any],
    input_dir: Path,
    metadata_hash: str,
    evidence_hash: str,
) -> None:
    checks = (
        ("Player_Matching_Evaluation_Metadata.json", metadata_hash),
        ("Player_Matching_Evidence.json", evidence_hash),
    )
    for filename, expected_hash in checks:
        entry = audit.get("inputs", {}).get(filename, {})
        if entry.get("sha256_before") != expected_hash or entry.get("sha256_after") != expected_hash:
            raise EvaluationError(f"Consolidation audit hash does not match {filename}.")
        if entry.get("unchanged") is not True:
            raise EvaluationError(f"Consolidation audit does not confirm {filename} was unchanged.")
    if audit.get("final_paths", {}).get("consolidated_workbook"):
        expected = (input_dir / INPUT_FILENAMES[0]).resolve()
        recorded = Path(audit["final_paths"]["consolidated_workbook"]).resolve()
        if recorded != expected:
            raise EvaluationError("Consolidation audit points to a different consolidated workbook.")
    decisions = audit.get("bulk_name_decisions", [])
    counts = audit.get("bulk_name_action_counts", {})
    if len(decisions) != 277 or sum(counts.values()) != 277 or audit.get("bulk_name_total") != 277:
        raise EvaluationError("Consolidation audit does not reconcile all 277 bulk names.")
    if len(audit.get("confirmed_final_corrections", [])) != 5:
        raise EvaluationError("Consolidation audit does not record all five approved corrections.")
    methodology = _text(audit.get("methodology")).casefold()
    if "one human reviewer" not in methodology or "ai assistance" not in methodology:
        raise EvaluationError("Consolidation audit is missing the single-reviewer/AI-assistance statement.")


def _evidence_quote(text: str, marker: str, radius: int = 120) -> str:
    position = text.casefold().find(marker.casefold())
    if position < 0:
        return ""
    return text[max(0, position - radius): min(len(text), position + len(marker) + radius)]


def load_and_validate_inputs(input_dir: Path = DEFAULT_INPUT_DIR) -> dict[str, Any]:
    """Load only the approved 2023-2024 evaluation artifacts and validate linkage."""
    input_dir = Path(input_dir)
    paths = {name: input_dir / name for name in INPUT_FILENAMES}
    missing = [path.name for path in paths.values() if not path.is_file()]
    if missing:
        raise EvaluationError(f"Missing evaluation inputs: {missing}.")
    input_hashes = {name: _sha256(path) for name, path in paths.items()}
    metadata = _load_json(paths[INPUT_FILENAMES[1]])
    evidence_payload = _load_json(paths[INPUT_FILENAMES[2]])
    audit = _load_json(paths[INPUT_FILENAMES[3]])
    _verify_validation_report(paths[INPUT_FILENAMES[4]])
    _verify_consolidation_audit(
        audit,
        input_dir,
        input_hashes[INPUT_FILENAMES[1]],
        input_hashes[INPUT_FILENAMES[2]],
    )

    notebook_path = ROOT / _text(metadata.get("notebook_path"))
    if not notebook_path.is_file() or _sha256(notebook_path) != metadata.get("notebook_sha256"):
        raise EvaluationError("Notebook 05 does not match the SHA256 recorded in evaluation metadata.")

    if set(metadata.get("sample_membership_sha256", {})) != {"random", "targeted"}:
        raise EvaluationError("Evaluation metadata is missing sample-membership hashes.")
    if {int(item["season"]) for item in metadata.get("sample_manifest", [])} != DEVELOPMENT_SEASONS:
        raise EvaluationError("Evaluation manifest contains a season outside 2023-2024.")

    workbook = load_workbook(paths[INPUT_FILENAMES[0]], read_only=True, data_only=True)
    try:
        required_sheets = {"Random Review", "Targeted Review", "Player Reference", "Player Annotations", "Sampling Metadata"}
        if not required_sheets.issubset(workbook.sheetnames):
            raise EvaluationError(f"Consolidated workbook is missing sheets: {sorted(required_sheets-set(workbook.sheetnames))}.")

        review_rows: list[dict[str, Any]] = []
        review_by_id: dict[str, dict[str, Any]] = {}
        review_order: dict[str, list[str]] = {}
        for sheet_name, sample_type in (("Random Review", "random"), ("Targeted Review", "targeted")):
            headers, rows = _sheet_records(workbook[sheet_name])
            sample_ids = []
            for row_number, row in rows:
                review_id = _text(row.get("Review ID"))
                if not review_id:
                    continue
                if review_id in review_by_id:
                    raise EvaluationError(f"Duplicate Review ID in consolidated workbook: {review_id}.")
                row["review_id"] = review_id
                row["worksheet"] = sheet_name
                row["original_row"] = row_number
                row["sample_type"] = sample_type
                row["title"] = _source_text(row.get("Original Title"))
                row["body"] = _source_text(row.get("Available Original Body"))
                row["source_text"] = "\n".join(part for part in (row["title"], row["body"]) if part)
                row["season"] = int(row["Season"])
                row["subreddit"] = _text(row.get("Subreddit"))
                row["body_availability"] = _text(row.get("Body-availability status"))
                review_by_id[review_id] = row
                review_rows.append(row)
                sample_ids.append(review_id)
            review_order[sample_type] = sample_ids

        reference_rows = [
            {
                "season": int(row["Season"]),
                "player_id": _identifier(row["Yahoo player ID"]),
                "player_selection": _text(row["Player selection"]),
                "canonical_name": _text(row["Canonical name"]),
                "position": _text(row["Position"]),
            }
            for _, row in _nonblank_records(workbook["Player Reference"])
        ]
        reference_by_identity = {
            (row["season"], row["player_id"]): row
            for row in reference_rows
        }
        reference_by_selection: dict[tuple[int, str], list[dict[str, Any]]] = defaultdict(list)
        for row in reference_rows:
            reference_by_selection[(row["season"], row["player_selection"])].append(row)
        if len(reference_by_identity) != len(reference_rows):
            raise EvaluationError("Player Reference contains duplicate season-specific Yahoo identities.")

        annotation_headers, annotation_records = _sheet_records(workbook["Player Annotations"])
        overflow_records = [
            row for _, row in annotation_records
            if any(value not in (None, "") for value in row.values())
        ]
        review_frame = pd.DataFrame(review_rows)
        overflow_frame = pd.DataFrame(overflow_records, columns=annotation_headers)
        reference_frame = pd.DataFrame([
            {
                "season": row["season"],
                "player_id": row["player_id"],
                "player_selection": row["player_selection"],
            }
            for row in reference_rows
        ])
        try:
            validated_annotations = validate_completed_annotations(
                review_frame,
                overflow_frame,
                reference_frame,
            )
        except (ValueError, KeyError, TypeError) as error:
            raise EvaluationError(f"Consolidated annotations failed complete validation: {error}") from error

        if len(review_rows) != 250:
            raise EvaluationError(f"Expected 250 completed reviews, found {len(review_rows)}.")
        statuses = Counter(_text(row.get("Review status")) for row in review_rows)
        if statuses != Counter({"Complete": 250}):
            raise EvaluationError(f"Not all reviews are Complete: {dict(statuses)}.")
        if len(review_order["random"]) != 200 or len(review_order["targeted"]) != 50:
            raise EvaluationError("Expected 200 random and 50 targeted reviews.")

        inline_count = sum(
            bool(_text(row.get(f"Player selection {index}")))
            for row in review_rows
            for index in range(1, 7)
        )
        confirmed_pair_count = sum(
            len(value["confirmed_player_ids"])
            for value in validated_annotations.values()
        )
        if inline_count != 381 or len(overflow_records) != 178 or confirmed_pair_count != 559:
            raise EvaluationError(
                "Consolidated annotation counts differ from the approved validation: "
                f"inline={inline_count}, overflow={len(overflow_records)}, pairs={confirmed_pair_count}."
            )

        manifest_list = metadata.get("sample_manifest", [])
        manifest = {}
        for entry in manifest_list:
            review_id = _text(entry.get("review_id"))
            if not review_id or review_id in manifest:
                raise EvaluationError("Sample manifest contains a blank or duplicate Review ID.")
            manifest[review_id] = entry
        if set(manifest) != set(review_by_id) or len(manifest) != 250:
            raise EvaluationError("Review IDs do not match the evaluation sample manifest.")

        evidence_records = evidence_payload.get("records", [])
        evidence_by_id = {}
        for entry in evidence_records:
            review_id = _text(entry.get("review_id"))
            if not review_id or review_id in evidence_by_id:
                raise EvaluationError("Evidence artifact contains a blank or duplicate Review ID.")
            evidence_by_id[review_id] = entry
        if set(evidence_by_id) != set(review_by_id):
            raise EvaluationError("Evidence artifact Review IDs do not match the consolidated sample.")

        stratum_definitions = {
            (int(item["season"]), _text(item["stratum"])): (
                int(item["population_size"]),
                int(item["sample_size"]),
            )
            for item in metadata.get("random_strata", [])
        }
        if len(stratum_definitions) != 4:
            raise EvaluationError("Expected four random-sample season/status strata.")

        predictions_by_id = {}
        prediction_evidence_by_id = {}
        manifest_rows = {}
        for review_id, row in review_by_id.items():
            item = manifest[review_id]
            evidence_item = evidence_by_id[review_id]
            sample_type = row["sample_type"]
            if (
                item.get("sample_type") != sample_type
                or int(item.get("season")) != row["season"]
                or _text(item.get("subreddit")) != row["subreddit"]
                or str(item.get("reddit_post_id")) != str(row.get("Reddit Post ID"))
            ):
                raise EvaluationError(f"Manifest identity does not match consolidated row {review_id}.")

            predicted_ids = {_identifier(value) for value in item.get("algorithm_predicted_player_ids", [])}
            occurrences = evidence_item.get("accepted_matching_evidence", [])
            evidence_ids = {_identifier(value.get("yahoo_player_id")) for value in occurrences}
            if predicted_ids != evidence_ids:
                raise EvaluationError(f"Prediction/evidence identity linkage failed for {review_id}.")
            for occurrence in occurrences:
                player_id = _identifier(occurrence.get("yahoo_player_id"))
                if (row["season"], player_id) not in reference_by_identity:
                    raise EvaluationError(f"Algorithm prediction is not season-eligible for {review_id}: {player_id}.")
                location = _text(occurrence.get("location"))
                source_value = row["title"] if location == "title" else row["body"] if location == "body" else None
                if source_value is None:
                    raise EvaluationError(f"Evidence has an invalid location for {review_id}: {location!r}.")
                start = int(occurrence["offset_start"])
                end = int(occurrence["offset_end"])
                if source_value[start:end] != occurrence.get("matched_text"):
                    raise EvaluationError(f"Evidence offset does not match original text for {review_id}.")

            row["manifest"] = item
            row["predicted_ids"] = predicted_ids
            row["confirmed_ids"] = set(validated_annotations[review_id]["confirmed_player_ids"])
            row["uncertainty_note"] = _text(row.get("Uncertain reference(s)"))
            row["evidence"] = occurrences
            row["ambiguity_evidence"] = evidence_item.get("ambiguity_evidence", [])
            row["sample_stratum"] = (
                _text(item.get("sampling_stratum"))
                if sample_type == "random"
                else _text(item.get("targeted_category"))
            )
            row["targeted_category"] = (
                _text(item.get("targeted_category"))
                if sample_type == "targeted"
                else ""
            )
            if sample_type == "random":
                key = (row["season"], row["sample_stratum"])
                if key not in stratum_definitions:
                    raise EvaluationError(f"Unknown random sampling stratum for {review_id}.")
                population_size, sample_size = stratum_definitions[key]
                _require_close(float(item.get("population_size")), population_size, f"{review_id} population size")
                _require_close(float(item.get("sample_size")), sample_size, f"{review_id} sample size")
                _require_close(
                    float(item.get("sampling_probability")),
                    sample_size / population_size,
                    f"{review_id} sampling probability",
                )
                _require_close(
                    float(item.get("design_weight")),
                    population_size / sample_size,
                    f"{review_id} design weight",
                )
                row["design_weight"] = float(item["design_weight"])
            else:
                row["design_weight"] = 1.0
            for player_id in row["predicted_ids"] | row["confirmed_ids"]:
                if (row["season"], player_id) not in reference_by_identity:
                    raise EvaluationError(
                        f"Player identity {player_id} is not eligible for season {row['season']} ({review_id})."
                    )
            predictions_by_id[review_id] = predicted_ids
            prediction_evidence_by_id[review_id] = occurrences
            manifest_rows[review_id] = item

        if len(set(review_order["random"])) != 200 or len(set(review_order["targeted"])) != 50:
            raise EvaluationError("Duplicate Review IDs exist within a sample.")
        if set(review_order["random"]) & set(review_order["targeted"]):
            raise EvaluationError("Random and targeted samples overlap.")
        for sample_type in ("random", "targeted"):
            manifest_ids = sorted(
                review_id for review_id, item in manifest.items()
                if item.get("sample_type") == sample_type
            )
            digest = hashlib.sha256("\n".join(manifest_ids).encode("utf-8")).hexdigest()
            if digest != metadata["sample_membership_sha256"][sample_type]:
                raise EvaluationError(f"{sample_type.title()} sample membership hash is invalid.")
            if set(manifest_ids) != set(review_order[sample_type]):
                raise EvaluationError(f"{sample_type.title()} workbook membership differs from metadata.")

        random_stratum_counts = Counter(
            (row["season"], row["sample_stratum"])
            for row in review_rows if row["sample_type"] == "random"
        )
        if any(count != 50 for count in random_stratum_counts.values()) or len(random_stratum_counts) != 4:
            raise EvaluationError("Each random sampling stratum must contain 50 reviewed posts.")

        targeted_counts = Counter(
            (str(row["season"]), row["targeted_category"])
            for row in review_rows if row["sample_type"] == "targeted"
        )
        expected_targeted = {
            (str(item["season"]), _text(item["category"])): int(item["sample_size"])
            for item in metadata.get("targeted_category_counts", [])
        }
        if dict(targeted_counts) != expected_targeted:
            raise EvaluationError("Targeted category counts differ from the sampling metadata.")

        # Candidate identities are an explicit sensitivity-only interpretation of the three notes.
        uncertainty_records = []
        for review_id, candidates in UNCERTAINTY_CANDIDATES.items():
            if review_id not in review_by_id:
                raise EvaluationError(f"Uncertainty candidate is not in the reviewed sample: {review_id}.")
            row = review_by_id[review_id]
            if not row["uncertainty_note"]:
                raise EvaluationError(f"Expected preserved uncertainty note is missing: {review_id}.")
            candidate_ids = set()
            for candidate in candidates:
                selection = candidate["player_selection"]
                matches = reference_by_selection.get((row["season"], selection), [])
                if len(matches) != 1:
                    raise EvaluationError(
                        f"Uncertainty candidate is not uniquely season-eligible: {review_id} {selection}."
                    )
                quote = _evidence_quote(row["source_text"], candidate["source_marker"])
                if not quote:
                    raise EvaluationError(
                        f"Uncertainty candidate is not supported by original text: {review_id} {selection}."
                    )
                player_id = matches[0]["player_id"]
                candidate_ids.add(player_id)
                uncertainty_records.append({
                    "review_id": review_id,
                    "season": row["season"],
                    "sample_type": row["sample_type"],
                    "sample_stratum_or_category": row["sample_stratum"],
                    "uncertainty_note": row["uncertainty_note"],
                    "candidate_player": selection,
                    "yahoo_player_id": player_id,
                    "source_marker": candidate["source_marker"],
                    "source_text_evidence": quote,
                    "interpretation": candidate["interpretation"],
                    "already_confirmed_in_consolidated_annotations": player_id in row["confirmed_ids"],
                    "primary_treatment": (
                        "Retain explicit confirmed annotation; do not double-count the uncertainty note."
                        if player_id in row["confirmed_ids"]
                        else "Exclude this candidate from primary truth; evaluate only in sensitivity."
                    ),
                })
            row["uncertain_candidate_ids"] = candidate_ids

        for row in review_rows:
            row.setdefault("uncertain_candidate_ids", set())
        validator_summary = {
            "reviews": len(validated_annotations),
            "confirmed_player_post_pairs": confirmed_pair_count,
            "inline_selections": inline_count,
            "overflow_annotations": len(overflow_records),
            "completed_status_counts": dict(statuses),
            "random_review_count": len(review_order["random"]),
            "targeted_review_count": len(review_order["targeted"]),
            "prediction_evidence_occurrences": sum(len(values) for values in prediction_evidence_by_id.values()),
            "prediction_evidence_linkage_passed": True,
            "season_specific_identity_validation_passed": True,
            "targeted_quota_validation_passed": True,
            "random_stratum_counts": [
                {"season": season, "stratum": stratum, "sample_size": count}
                for (season, stratum), count in sorted(random_stratum_counts.items())
            ],
        }
        return {
            "paths": paths,
            "input_hashes": input_hashes,
            "metadata": metadata,
            "audit": audit,
            "review_rows": review_rows,
            "review_by_id": review_by_id,
            "reference_by_identity": reference_by_identity,
            "reference_by_selection": reference_by_selection,
            "validated_annotations": validated_annotations,
            "uncertainty_records": uncertainty_records,
            "validator_summary": validator_summary,
            "notebook_hash": _text(metadata["notebook_sha256"]),
        }
    finally:
        workbook.close()


def calculate_pair_counts(
    predicted_ids: set[str] | list[str],
    confirmed_ids: set[str] | list[str],
    unresolved_candidate_ids: set[str] | list[str] = (),
) -> dict[str, int]:
    """Compute pair-level TP/FP/FN without counting unresolved candidates as errors."""
    predicted = {_identifier(value) for value in predicted_ids}
    confirmed = {_identifier(value) for value in confirmed_ids}
    unresolved = {_identifier(value) for value in unresolved_candidate_ids} - confirmed
    tp_ids = predicted & confirmed
    unresolved_predicted_ids = (predicted & unresolved) - tp_ids
    fp_ids = predicted - confirmed - unresolved_predicted_ids
    fn_ids = confirmed - predicted
    return {
        "tp": len(tp_ids),
        "fp": len(fp_ids),
        "fn": len(fn_ids),
        "unresolved_predicted": len(unresolved_predicted_ids),
        "tp_ids": tp_ids,
        "fp_ids": fp_ids,
        "fn_ids": fn_ids,
        "unresolved_predicted_ids": unresolved_predicted_ids,
    }


def calculate_metrics(tp: float, fp: float, fn: float) -> dict[str, float | None]:
    """Calculate pair-level precision, recall, and F1 from aggregate totals."""
    precision = tp / (tp + fp) if tp + fp else None
    recall = tp / (tp + fn) if tp + fn else None
    f1_denominator = 2 * tp + fp + fn
    f1 = 2 * tp / f1_denominator if f1_denominator else None
    return {"precision": precision, "recall": recall, "f1": f1}


def summarize_posts(posts: list[dict[str, Any]]) -> dict[str, Any]:
    """Sum pair counts first, then compute metrics; never average post metrics."""
    tp = sum(int(post["tp"]) for post in posts)
    fp = sum(int(post["fp"]) for post in posts)
    fn = sum(int(post["fn"]) for post in posts)
    unresolved = sum(int(post["unresolved_predicted"]) for post in posts)
    weighted_tp = sum(float(post["design_weight"]) * int(post["tp"]) for post in posts)
    weighted_fp = sum(float(post["design_weight"]) * int(post["fp"]) for post in posts)
    weighted_fn = sum(float(post["design_weight"]) * int(post["fn"]) for post in posts)
    weighted_unresolved = sum(
        float(post["design_weight"]) * int(post["unresolved_predicted"])
        for post in posts
    )
    return {
        "posts": len(posts),
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "unresolved_predicted_pairs": unresolved,
        **calculate_metrics(tp, fp, fn),
        "weighted_tp": weighted_tp,
        "weighted_fp": weighted_fp,
        "weighted_fn": weighted_fn,
        "weighted_unresolved_predicted_pairs": weighted_unresolved,
        "weighted_precision_recall_f1": calculate_metrics(weighted_tp, weighted_fp, weighted_fn),
    }


def stratified_post_bootstrap(
    posts: list[dict[str, Any]],
    n_bootstrap: int = BOOTSTRAP_REPLICATES,
    random_state: int = RANDOM_STATE,
) -> dict[str, Any]:
    """Percentile CIs from post-level resampling within the original sample strata."""
    if n_bootstrap <= 0:
        raise ValueError("n_bootstrap must be positive.")
    if not posts:
        return {
            "random_state": random_state,
            "replicates": n_bootstrap,
            "valid_replicates": 0,
            "valid_replicates_by_metric": {
                "precision": 0,
                "recall": 0,
                "f1": 0,
            },
            "precision_95_ci": None,
            "recall_95_ci": None,
            "f1_95_ci": None,
        }
    strata: dict[tuple[int, str], list[dict[str, Any]]] = defaultdict(list)
    for post in posts:
        strata[(int(post["season"]), _text(post["sample_stratum"]))].append(post)
    rng = np.random.RandomState(random_state)
    distributions: dict[str, list[float]] = {
        "precision": [],
        "recall": [],
        "f1": [],
    }
    for _ in range(n_bootstrap):
        totals = np.zeros(3, dtype=float)
        for stratum_posts in strata.values():
            sample_size = len(stratum_posts)
            indices = rng.choice(sample_size, size=sample_size, replace=True)
            sampled = [stratum_posts[index] for index in indices]
            totals += np.array(
                [
                    sum(post["tp"] for post in sampled),
                    sum(post["fp"] for post in sampled),
                    sum(post["fn"] for post in sampled),
                ],
                dtype=float,
            ) * float(stratum_posts[0]["design_weight"])
        metrics = calculate_metrics(*totals)
        for name, value in metrics.items():
            if value is not None and math.isfinite(value):
                distributions[name].append(float(value))
    intervals = {}
    for name, values in distributions.items():
        intervals[f"{name}_95_ci"] = (
            [float(np.percentile(values, 2.5)), float(np.percentile(values, 97.5))]
            if values else None
        )
    valid = min((len(values) for values in distributions.values()), default=0)
    return {
        "random_state": random_state,
        "replicates": n_bootstrap,
        "valid_replicates": valid,
        "valid_replicates_by_metric": {
            name: len(values)
            for name, values in distributions.items()
        },
        **intervals,
    }


def _make_posts(
    context: dict[str, Any],
    scenario: str = "primary",
) -> list[dict[str, Any]]:
    posts = []
    for original in context["review_rows"]:
        post = dict(original)
        confirmed = set(post["confirmed_ids"])
        uncertain = set(post.get("uncertain_candidate_ids", set())) - confirmed
        if scenario in {"promote_note_candidates", "combined_sensitivity"}:
            confirmed.update(uncertain)
            uncertain.clear()
        if scenario in {"withhold_btj_confirmation", "combined_sensitivity"}:
            if post["review_id"] == "T-2024-DynastyFF-1dfpt0y":
                matches = context["reference_by_selection"].get(
                    (post["season"], "Brian Thomas Jr."),
                    [],
                )
                if len(matches) != 1:
                    raise EvaluationError("Brian Thomas Jr. sensitivity identity is not unique.")
                player_id = matches[0]["player_id"]
                confirmed.discard(player_id)
                uncertain.add(player_id)
        if scenario not in {
            "primary",
            "promote_note_candidates",
            "withhold_btj_confirmation",
            "combined_sensitivity",
        }:
            raise ValueError(f"Unknown uncertainty scenario: {scenario}.")
        result = calculate_pair_counts(
            post["predicted_ids"],
            confirmed,
            uncertain,
        )
        post.update(result)
        post["evaluation_confirmed_ids"] = confirmed
        post["evaluation_uncertain_ids"] = uncertain
        posts.append(post)
    return posts


def _metric_row(label: str, posts: list[dict[str, Any]], include_weighted: bool = True) -> dict[str, Any]:
    result = summarize_posts(posts)
    row = {"group": label, **result}
    if not include_weighted:
        for field in (
            "weighted_tp",
            "weighted_fp",
            "weighted_fn",
            "weighted_unresolved_predicted_pairs",
            "weighted_precision_recall_f1",
        ):
            row.pop(field, None)
    return row


def _grouped_metrics(
    posts: list[dict[str, Any]],
    group_key: str,
    include_weighted: bool = True,
) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for post in posts:
        groups[_text(post.get(group_key)) or "(blank)"].append(post)
    return [
        _metric_row(group, group_posts, include_weighted)
        for group, group_posts in sorted(groups.items())
    ]


def _position_posts(
    posts: list[dict[str, Any]],
    reference_by_identity: dict[tuple[int, str], dict[str, Any]],
) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for post in posts:
        all_ids = (
            set(post["predicted_ids"])
            | set(post["evaluation_confirmed_ids"])
            | set(post["evaluation_uncertain_ids"])
        )
        positions = {
            player_id: reference_by_identity[(post["season"], player_id)]["position"]
            for player_id in all_ids
        }
        for position in sorted(set(positions.values())):
            predicted = {pid for pid in post["predicted_ids"] if positions.get(pid) == position}
            confirmed = {pid for pid in post["evaluation_confirmed_ids"] if positions.get(pid) == position}
            uncertain = {pid for pid in post["evaluation_uncertain_ids"] if positions.get(pid) == position}
            counts = calculate_pair_counts(predicted, confirmed, uncertain)
            if not any(counts[key] for key in ("tp", "fp", "fn", "unresolved_predicted")):
                continue
            grouped[position].append({
                **post,
                **counts,
            })
    rows = []
    for position, contributions in sorted(grouped.items()):
        row = _metric_row(position, contributions)
        row["posts_with_position_pairs"] = len({post["review_id"] for post in contributions})
        rows.append(row)
    return rows


def _scenario_metrics(posts: list[dict[str, Any]]) -> dict[str, Any]:
    random_posts = [post for post in posts if post["sample_type"] == "random"]
    targeted_posts = [post for post in posts if post["sample_type"] == "targeted"]
    return {
        "random_unweighted": {
            key: summarize_posts(random_posts)[key]
            for key in ("posts", "tp", "fp", "fn", "unresolved_predicted_pairs", "precision", "recall", "f1")
        },
        "random_weighted": {
            "tp": summarize_posts(random_posts)["weighted_tp"],
            "fp": summarize_posts(random_posts)["weighted_fp"],
            "fn": summarize_posts(random_posts)["weighted_fn"],
            **summarize_posts(random_posts)["weighted_precision_recall_f1"],
        },
        "targeted_unweighted": {
            key: summarize_posts(targeted_posts)[key]
            for key in ("posts", "tp", "fp", "fn", "unresolved_predicted_pairs", "precision", "recall", "f1")
        },
    }


def _contains_phrase(text: str, phrase: str) -> bool:
    if not text or not phrase:
        return False
    tokens = [re.escape(token) for token in re.split(r"\s+", phrase.strip()) if token]
    if not tokens:
        return False
    pattern = r"(?<!\w)" + r"[\W_]+".join(tokens) + r"(?!\w)"
    return re.search(pattern, text, flags=re.IGNORECASE) is not None


def _find_excerpt(text: str, marker: str, radius: int = 180) -> str:
    match = re.search(re.escape(marker), text, flags=re.IGNORECASE)
    if not match:
        return ""
    return text[max(0, match.start() - radius): min(len(text), match.end() + radius)]


def _error_records(
    context: dict[str, Any],
    posts: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    alias_evidence = defaultdict(list)
    for entry in context["audit"].get("source_supported_alias_evidence", []):
        alias_evidence[(entry["review_id"], _identifier(entry["yahoo_player_id"]))].append(entry)

    error_records = []
    ref_by_id = context["reference_by_identity"]
    for post in posts:
        predictions = post["predicted_ids"]
        confirmed = post["evaluation_confirmed_ids"]
        uncertain = post["evaluation_uncertain_ids"]
        for error_type, player_ids in (
            ("false_positive", post["fp_ids"]),
            ("false_negative", post["fn_ids"]),
            ("unresolved_prediction", post["unresolved_predicted_ids"]),
        ):
            for player_id in sorted(player_ids):
                player = ref_by_id[(post["season"], player_id)]
                matching_evidence = [
                    item for item in post["evidence"]
                    if _identifier(item.get("yahoo_player_id")) == player_id
                ]
                methods = sorted({_text(item.get("matching_method")) for item in matching_evidence if _text(item.get("matching_method"))})
                tiers = sorted({_text(item.get("match_tier")) for item in matching_evidence if _text(item.get("match_tier"))})
                matched_text = sorted({_text(item.get("matched_text")) for item in matching_evidence if _text(item.get("matched_text"))})
                contexts = sorted({_text(item.get("surrounding_context")) for item in matching_evidence if _text(item.get("surrounding_context"))})
                uncertainty = post["uncertainty_note"]
                alias_entries = alias_evidence.get((post["review_id"], player_id), [])
                if error_type == "false_positive":
                    if any(item.get("ambiguity_flag") for item in matching_evidence):
                        category = "accepted evidence flagged as ambiguous"
                        basis = "Observed ambiguity_flag in stored matching evidence."
                    else:
                        method_label = ", ".join(methods) or "method not recorded"
                        category = f"algorithm accepted {method_label}; reviewer did not confirm"
                        basis = "Observed accepted algorithm evidence and absence from confirmed reviewer identities; cause of disagreement is inferred."
                    text_excerpt = " | ".join(contexts) or " | ".join(matched_text)
                elif error_type == "unresolved_prediction":
                    category = "algorithm prediction overlaps a preserved uncertain reference"
                    basis = "Observed prediction is a candidate under the preserved uncertainty note; not counted as FP in primary results."
                    text_excerpt = _find_excerpt(post["source_text"], uncertainty) if uncertainty else ""
                else:
                    if alias_entries:
                        category = "reviewer name/display variant not accepted by frozen algorithm"
                        basis = "Observed source-supported alias correction in consolidation audit; this evaluation does not apply the alias to algorithm predictions."
                        text_excerpt = " | ".join(entry.get("source_text_quote", "") for entry in alias_entries)
                    elif player_id in post.get("uncertain_candidate_ids", set()) and uncertainty:
                        category = "reviewer-confirmed identity also appears in an uncertainty note"
                        basis = "Observed preserved uncertainty note and explicit confirmed annotation; the confirmed identity remains in primary truth without double-counting."
                        spec = next(
                            (
                                candidate
                                for candidate in UNCERTAINTY_CANDIDATES.get(post["review_id"], [])
                                if context["reference_by_selection"][(post["season"], candidate["player_selection"])][0]["player_id"] == player_id
                            ),
                            None,
                        )
                        text_excerpt = _find_excerpt(
                            post["source_text"],
                            spec["source_marker"] if spec else uncertainty,
                        )
                    elif _contains_phrase(post["source_text"], player["player_selection"]):
                        category = "full player name appears in available text but was not predicted"
                        basis = "Observed full-name phrase in available title/body; cause of missed prediction is inferred."
                        text_excerpt = _find_excerpt(post["source_text"], player["player_selection"])
                    else:
                        surname = player["player_selection"].split()[-1].strip(".,")
                        if surname and re.search(rf"(?<!\w){re.escape(surname)}(?!\w)", post["source_text"], flags=re.IGNORECASE):
                            category = "surname-only/contextual reference candidate"
                            basis = "Observed surname token without the full player name; attribution as a mention is inferred, not asserted."
                            text_excerpt = _find_excerpt(post["source_text"], surname)
                        else:
                            category = "contextual or unlocated reviewer-confirmed mention"
                            basis = "Reviewer confirmed the identity, but the available title/body does not contain its full name or surname."
                            text_excerpt = post["title"] or post["body"][:360]

                error_records.append({
                    "error_type": error_type,
                    "review_id": post["review_id"],
                    "season": post["season"],
                    "subreddit": post["subreddit"],
                    "player_name": player["player_selection"],
                    "yahoo_player_id": player_id,
                    "position": player["position"],
                    "sample_type": post["sample_type"],
                    "sampling_stratum": post["sample_stratum"] if post["sample_type"] == "random" else "",
                    "targeted_category": post["targeted_category"],
                    "design_weight": post["design_weight"] if post["sample_type"] == "random" else None,
                    "weighted_error_contribution": post["design_weight"] if post["sample_type"] == "random" else None,
                    "original_title": post["title"],
                    "relevant_available_text_evidence": text_excerpt[:1800],
                    "algorithm_matching_method": "; ".join(methods) if methods else "not predicted",
                    "algorithm_match_tier": "; ".join(tiers),
                    "algorithm_matched_text": "; ".join(matched_text),
                    "algorithm_context": " | ".join(contexts)[:1800],
                    "potential_error_category": category,
                    "evidence_basis": basis,
                    "reviewer_uncertainty": uncertainty,
                    "pair_was_predicted": player_id in predictions,
                    "pair_was_confirmed": player_id in confirmed,
                    "pair_is_uncertain_candidate": player_id in uncertain,
                    "appears_in_uncertainty_note_candidate_set": (
                        player_id in post.get("uncertain_candidate_ids", set())
                    ),
                })
    return error_records


def _error_summary(
    errors: list[dict[str, Any]],
    random_posts: list[dict[str, Any]],
) -> dict[str, Any]:
    random_errors = [row for row in errors if row["sample_type"] == "random"]
    by_type = {}
    for error_type in ("false_positive", "false_negative", "unresolved_prediction"):
        records = [row for row in random_errors if row["error_type"] == error_type]
        by_type[error_type] = {
            "raw_pairs": len(records),
            "weighted_pair_contribution": sum(
                float(row["weighted_error_contribution"] or 0) for row in records
            ),
        }
    category_counts = Counter(
        (row["error_type"], row["potential_error_category"])
        for row in random_errors
    )
    category_summary = [
        {
            "error_type": error_type,
            "potential_error_category": category,
            "raw_pairs": count,
            "weighted_pair_contribution": sum(
                float(row["weighted_error_contribution"] or 0)
                for row in random_errors
                if row["error_type"] == error_type
                and row["potential_error_category"] == category
            ),
        }
        for (error_type, category), count in sorted(category_counts.items())
    ]
    method_summary = Counter(
        (row["error_type"], row["algorithm_matching_method"])
        for row in random_errors
    )
    return {
        "random_error_counts": by_type,
        "random_error_categories": category_summary,
        "random_errors_by_algorithm_method": [
            {"error_type": error_type, "algorithm_matching_method": method, "raw_pairs": count}
            for (error_type, method), count in sorted(method_summary.items())
        ],
        "targeted_error_counts": {
            error_type: sum(
                row["sample_type"] == "targeted" and row["error_type"] == error_type
                for row in errors
            )
            for error_type in ("false_positive", "false_negative", "unresolved_prediction")
        },
        "random_posts": len(random_posts),
    }


def _uncertainty_sensitivity(context: dict[str, Any]) -> dict[str, Any]:
    scenarios = {
        "primary_confirmed_annotations_only": "primary",
        "promote_supported_note_candidates": "promote_note_candidates",
        "withhold_Brian_Thomas_Jr_confirmation": "withhold_btj_confirmation",
        "promote_note_candidates_and_withhold_Brian_Thomas_Jr": "combined_sensitivity",
    }
    results = {}
    for label, scenario in scenarios.items():
        posts = _make_posts(context, scenario)
        results[label] = _scenario_metrics(posts)
    return {
        "candidate_identity_review": context["uncertainty_records"],
        "scenarios": results,
        "treatment": (
            "Primary metrics count only explicit confirmed annotations. Preserved uncertainty-only "
            "candidates are neither added as truth nor charged as false positives. Sensitivity adds "
            "supported candidates or, separately, withholds the Brian Thomas Jr. overflow confirmation "
            "that overlaps the BTJ note."
        ),
    }


def _clean_for_json(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _clean_for_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_clean_for_json(item) for item in value]
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        value = float(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if value is pd.NA:
        return None
    return value


def _package_version(package: str) -> str | None:
    try:
        return version(package)
    except PackageNotFoundError:
        return None


def _allocate_output_dir(base: Path) -> Path:
    base = Path(base)
    for version_number in range(1, 10_000):
        candidate = base if version_number == 1 else base.with_name(f"{base.name}_v{version_number}")
        try:
            candidate.mkdir(parents=True, exist_ok=False)
            return candidate
        except FileExistsError:
            continue
    raise FileExistsError(f"Unable to allocate a new evaluation directory for {base}.")


def run_evaluation(
    input_dir: Path = DEFAULT_INPUT_DIR,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    bootstrap_replicates: int = BOOTSTRAP_REPLICATES,
    random_state: int = RANDOM_STATE,
) -> dict[str, Any]:
    """Validate, evaluate, and write new ignored evaluation outputs."""
    context = load_and_validate_inputs(input_dir)
    primary_posts = _make_posts(context, "primary")
    random_posts = [post for post in primary_posts if post["sample_type"] == "random"]
    targeted_posts = [post for post in primary_posts if post["sample_type"] == "targeted"]

    random_overall = summarize_posts(random_posts)
    random_overall["bootstrap_95_ci"] = stratified_post_bootstrap(
        random_posts,
        n_bootstrap=bootstrap_replicates,
        random_state=random_state,
    )

    random_by_season = []
    for season in sorted(DEVELOPMENT_SEASONS):
        group_posts = [post for post in random_posts if post["season"] == season]
        row = _metric_row(str(season), group_posts)
        row["bootstrap_95_ci"] = stratified_post_bootstrap(
            group_posts,
            n_bootstrap=bootstrap_replicates,
            random_state=random_state,
        )
        random_by_season.append(row)

    random_by_stratum = []
    original_strata = sorted({
        (post["season"], post["sample_stratum"])
        for post in random_posts
    })
    for season, stratum in original_strata:
        group_posts = [
            post for post in random_posts
            if post["season"] == season and post["sample_stratum"] == stratum
        ]
        label = f"{season} {stratum}"
        row = _metric_row(label, group_posts)
        row["bootstrap_95_ci"] = stratified_post_bootstrap(
            group_posts,
            n_bootstrap=bootstrap_replicates,
            random_state=random_state,
        )
        random_by_stratum.append(row)

    random_descriptive = {
        "by_subreddit": _grouped_metrics(random_posts, "subreddit"),
        "by_body_availability": _grouped_metrics(random_posts, "body_availability"),
        "by_position": _position_posts(random_posts, context["reference_by_identity"]),
    }
    targeted_overall = summarize_posts(targeted_posts)
    targeted_by_category = _grouped_metrics(
        targeted_posts,
        "targeted_category",
        include_weighted=False,
    )

    sensitivity = _uncertainty_sensitivity(context)
    errors = _error_records(context, primary_posts)
    error_summary = _error_summary(errors, random_posts)
    error_summary["random_error_counts_by_stratum"] = []
    for season, stratum in original_strata:
        matching = [
            post for post in random_posts
            if post["season"] == season and post["sample_stratum"] == stratum
        ]
        summary = summarize_posts(matching)
        error_summary["random_error_counts_by_stratum"].append({
            "season": season,
            "stratum": stratum,
            "group": f"{season} {stratum}",
            "tp": summary["tp"],
            "fp": summary["fp"],
            "fn": summary["fn"],
            "weighted_tp": summary["weighted_tp"],
            "weighted_fp": summary["weighted_fp"],
            "weighted_fn": summary["weighted_fn"],
        })

    all_sensitivity_posts = {}
    for label, scenario in (
        ("primary_confirmed_annotations_only", "primary"),
        ("promote_supported_note_candidates", "promote_note_candidates"),
        ("withhold_Brian_Thomas_Jr_confirmation", "withhold_btj_confirmation"),
        ("promote_note_candidates_and_withhold_Brian_Thomas_Jr", "combined_sensitivity"),
    ):
        all_sensitivity_posts[label] = _make_posts(context, scenario)

    methodology = {
        "evaluation_unit": "Unique (Review ID, season-specific Yahoo player ID) pair.",
        "tp": "Predicted identity is in the explicit confirmed reviewer identity set for that post.",
        "fp": "Predicted identity is not explicitly confirmed and is not an unresolved uncertainty candidate.",
        "fn": "Explicitly confirmed eligible identity is absent from the frozen prediction set.",
        "uncertainty": "Notes are preserved; primary excludes note-only identities from both truth and FP classification. Explicit confirmed annotations remain primary truth even if a note refers to the same identity.",
        "population_inference": "Only random-sample reviews use design weights; targeted reviews are descriptive diagnostics and are not pooled with random reviews.",
        "weights": "Each post's TP, FP, and FN counts are multiplied by its stratum design weight N_h/n_h; metrics are computed from weighted totals.",
        "metrics": {
            "precision": "TP / (TP + FP)",
            "recall": "TP / (TP + FN)",
            "f1": "2 * TP / (2 * TP + FP + FN)",
        },
        "prohibited_metrics": "No true negatives or conventional all-pairs classification accuracy are calculated.",
        "identity_scope": "Only player identities in the season-specific Yahoo Player Reference are eligible for evaluation.",
        "annotation_provenance": "One human reviewer completed annotations with AI assistance for extracting and expanding names from supplied Reddit text; annotations are not independent human-only ground truth.",
        "matching_algorithm": "Frozen Notebook 05 predictions and stored evidence are evaluated as supplied; this script does not add matching aliases or recompute predictions.",
    }

    metrics = {
        "evaluation_version": 1,
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "methodology": methodology,
        "validation": context["validator_summary"],
        "inputs_sha256": context["input_hashes"],
        "notebook_05_sha256": context["notebook_hash"],
        "random_sample": {
            "unweighted_overall": {
                key: random_overall[key]
                for key in (
                    "posts", "tp", "fp", "fn", "unresolved_predicted_pairs",
                    "precision", "recall", "f1",
                )
            },
            "weighted_overall": {
                "tp": random_overall["weighted_tp"],
                "fp": random_overall["weighted_fp"],
                "fn": random_overall["weighted_fn"],
                "unresolved_predicted_pairs": random_overall["weighted_unresolved_predicted_pairs"],
                **random_overall["weighted_precision_recall_f1"],
            },
            "weighted_bootstrap_95_ci": random_overall["bootstrap_95_ci"],
            "by_season": random_by_season,
            "by_sampling_stratum": random_by_stratum,
            "descriptive_by_subreddit_body_availability_position": random_descriptive,
        },
        "targeted_sample": {
            "unweighted_overall": {
                key: targeted_overall[key]
                for key in (
                    "posts", "tp", "fp", "fn", "unresolved_predicted_pairs",
                    "precision", "recall", "f1",
                )
            },
            "by_category": targeted_by_category,
        },
        "uncertainty_sensitivity": sensitivity,
        "error_analysis": error_summary,
        "error_record_count": len(errors),
        "bulk_consolidation_reconciliation": context["audit"]["bulk_name_action_counts"],
        "limitations": [
            "The reference annotations were produced by one human reviewer with AI assistance and are not independent human-only ground truth.",
            "Random-sample estimates are limited by the small n=50 per stratum and by reviewer/annotation uncertainty.",
            "Percentile bootstrap intervals resample posts within the original four strata but do not model annotation error or finite-population corrections.",
            "Targeted review categories are purposive diagnostics and are not representative population estimates.",
            "Error categories are descriptive hypotheses; a text span or matching method does not prove why the reviewer and algorithm differ.",
            "This evaluation estimates identity matching on the sampled 2023-2024 posts only; it does not establish causation or player-performance prediction.",
        ],
    }

    output_dir = _allocate_output_dir(Path(output_dir))
    workbook_path = output_dir / "Player_Matching_Evaluation_Report.xlsx"
    metrics_path = output_dir / "Player_Matching_Evaluation_Metrics.json"
    errors_path = output_dir / "Player_Matching_Evaluation_Error_Records.csv"
    reproducibility_path = output_dir / "Player_Matching_Evaluation_Reproducibility.json"

    serializable_metrics = _clean_for_json(metrics)
    Path(metrics_path).write_text(
        json.dumps(serializable_metrics, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    pd.DataFrame(errors).to_csv(errors_path, index=False, encoding="utf-8")

    workbook_tables = {
        "Overview": pd.DataFrame([
            {"measure": "Random unweighted", **metrics["random_sample"]["unweighted_overall"]},
            {"measure": "Random design-weighted", **metrics["random_sample"]["weighted_overall"]},
            {"measure": "Targeted unweighted", **metrics["targeted_sample"]["unweighted_overall"]},
        ]),
        "Random by season": pd.DataFrame(random_by_season),
        "Random by stratum": pd.DataFrame(random_by_stratum),
        "Random descriptive": pd.DataFrame(
            random_descriptive["by_subreddit"]
            + random_descriptive["by_body_availability"]
            + random_descriptive["by_position"]
        ),
        "Targeted by category": pd.DataFrame(targeted_by_category),
        "Uncertainty": pd.DataFrame(context["uncertainty_records"]),
        "Error records": pd.DataFrame(errors),
        "Error summary": pd.DataFrame(error_summary["random_error_categories"]),
        "Sensitivity": pd.DataFrame([
            {"scenario": scenario, **values["random_weighted"]}
            for scenario, values in sensitivity["scenarios"].items()
        ]),
        "Reproducibility": pd.DataFrame([
            {"input": filename, "sha256": digest}
            for filename, digest in context["input_hashes"].items()
        ]),
    }
    with pd.ExcelWriter(workbook_path, engine="openpyxl") as writer:
        for sheet_name, frame in workbook_tables.items():
            frame.to_excel(writer, sheet_name=sheet_name[:31], index=False)
            worksheet = writer.book[sheet_name[:31]]
            worksheet.freeze_panes = "A2"
            worksheet.auto_filter.ref = worksheet.dimensions
            for column_cells in worksheet.columns:
                max_length = min(
                    60,
                    max(
                        (
                            len(str(cell.value))
                            for cell in column_cells
                            if cell.value is not None
                        ),
                        default=12,
                    ),
                )
                worksheet.column_dimensions[column_cells[0].column_letter].width = max(12, max_length + 2)

    reproducibility = {
        "created_at_utc": metrics["created_at_utc"],
        "input_sha256": context["input_hashes"],
        "notebook_05_sha256": context["notebook_hash"],
        "evaluation_script_sha256": _sha256(Path(__file__)),
        "annotation_validator_script_sha256": _sha256(
            ROOT / "scripts" / "export_player_matching_blind_review.py"
        ),
        "python_version": sys.version.split()[0],
        "package_versions": {
            package: _package_version(package)
            for package in ("numpy", "pandas", "openpyxl")
        },
        "bootstrap": {
            "method": "Stratified post-level percentile bootstrap; sample with replacement within each original season/status stratum.",
            "replicates": bootstrap_replicates,
            "random_state": random_state,
        },
        "outputs": {
            "report_workbook": str(workbook_path.resolve()),
            "metrics_json": str(metrics_path.resolve()),
            "error_records_csv": str(errors_path.resolve()),
            "reproducibility_json": str(reproducibility_path.resolve()),
        },
        "annotation_provenance": methodology["annotation_provenance"],
    }
    reproducibility_path.write_text(
        json.dumps(_clean_for_json(reproducibility), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    return {
        "output_dir": output_dir,
        "workbook": workbook_path,
        "metrics": metrics_path,
        "errors": errors_path,
        "reproducibility": reproducibility_path,
        "metrics_data": serializable_metrics,
        "error_records": errors,
    }


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=Path, default=DEFAULT_INPUT_DIR)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--bootstrap-replicates", type=int, default=BOOTSTRAP_REPLICATES)
    parser.add_argument("--random-state", type=int, default=RANDOM_STATE)
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    result = run_evaluation(
        input_dir=args.input_dir,
        output_dir=args.output_dir,
        bootstrap_replicates=args.bootstrap_replicates,
        random_state=args.random_state,
    )
    print(f"Evaluation output directory: {result['output_dir']}")
    print(f"Report workbook: {result['workbook']}")
    print(f"Metrics JSON: {result['metrics']}")
    print(f"Error records CSV: {result['errors']}")
    print(f"Reproducibility JSON: {result['reproducibility']}")


if __name__ == "__main__":
    main()
