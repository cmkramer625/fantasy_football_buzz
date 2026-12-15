"""Generate and validate the blinded Phase 3 fresh-sample review workbook."""

from __future__ import annotations

import argparse
import ast
import csv
import hashlib
import json
import re
import subprocess
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from openpyxl import Workbook, load_workbook
from openpyxl.formatting.rule import DataBarRule, FormulaRule
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

if __package__:
    from . import evaluate_player_matching as evaluation
    from . import refine_player_matching_phase1 as phase1
    from . import refine_player_matching_phase3 as phase3
    from .player_matching_bulk_entry import (
        _read_records,
        _serialize_preserving_carriage_returns,
        _split_excel_text,
        _write_literal,
    )
else:
    import evaluate_player_matching as evaluation
    import refine_player_matching_phase1 as phase1
    import refine_player_matching_phase3 as phase3
    from player_matching_bulk_entry import (
        _read_records,
        _serialize_preserving_carriage_returns,
        _split_excel_text,
        _write_literal,
    )


ROOT = Path(__file__).resolve().parents[1]
DEVELOPMENT_SEASONS = (2023, 2024)
SUBREDDITS = ("DynastyFF", "fantasyfootball")
RANDOM_STATE = 2021
SAMPLE_SIZE_PER_STRATUM = 25
BOOTSTRAP_REPLICATES = 2_000
BOOTSTRAP_RANDOM_STATE = 2021
OUTPUT_BASE = ROOT / "data/manual_validation/player_matching_fresh_validation_v1"
EVALUATION_METADATA = ROOT / "data/manual_validation/Player_Matching_Evaluation_Metadata.json"
PHASE3_DIR = ROOT / "data/manual_validation/player_matching_refinement_phase3_v1_v4"
PHASE3_REPRODUCIBILITY = PHASE3_DIR / "Phase3_Reproducibility.json"
PHASE3_REGISTRY = PHASE3_DIR / "Phase3_Approved_Alias_Registry.json"
PHASE3_EVIDENCE = PHASE3_DIR / "Phase3_Candidate_Prediction_Evidence.json"
NOTEBOOK_PATH = ROOT / "notebooks/05_Player_Identification.ipynb"
GENERATOR_PATH = Path(__file__).resolve()
PHASE1_PATH = ROOT / "scripts/refine_player_matching_phase1.py"
PHASE3_SCRIPT_PATH = ROOT / "scripts/refine_player_matching_phase3.py"
VALIDATOR_PATH = ROOT / "scripts/player_matching_fresh_validation.py"

APPROVED_REMAINING_POPULATIONS = {
    (2023, "matched"): 5_986,
    (2023, "unmatched"): 17_983,
    (2024, "matched"): 4_961,
    (2024, "unmatched"): 18_186,
}
CONCLUSIONS = (
    "Eligible player(s) identified",
    "No eligible players mentioned",
    "Uncertain player reference(s) only",
    "Unable to complete",
)
REVIEW_STATUSES = ("Not started", "In progress", "Complete")
SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "v"}
ANNOTATION_HEADERS = (
    "Confirmed player names",
    "Uncertain player references",
    "Reviewer conclusion",
    "Review status",
    "Reviewer notes",
)


class FreshValidationError(RuntimeError):
    """Raised when a freeze, sample, workbook, or annotation gate fails."""


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _json_sha256(payload: Any) -> str:
    serialized = json.dumps(
        payload,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return _sha256_bytes(serialized)


def _write_json(path: Path, payload: Any) -> None:
    path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def _git_status() -> str:
    result = subprocess.run(
        ["git", "-C", str(ROOT), "status", "--short", "--branch"],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout


def _key(season: Any, subreddit: Any, post_id: Any) -> tuple[int, str, str]:
    return int(season), str(subreddit), str(post_id)


def _is_explicit_completed_negative(
    status: str,
    conclusion: str,
    confirmed_submissions: list[str],
    uncertain_submissions: list[str],
) -> bool:
    return (
        status == "Complete"
        and conclusion == "No eligible players mentioned"
        and not confirmed_submissions
        and not uncertain_submissions
    )


def _body_status(value: Any) -> str:
    if value is None or pd.isna(value):
        return "null"
    text = str(value)
    if not text.strip():
        return "blank"
    if text.casefold() == "[deleted]":
        return "deleted"
    if text.casefold() == "[removed]":
        return "removed"
    return "available"


def _load_metadata() -> dict[str, Any]:
    payload = json.loads(EVALUATION_METADATA.read_text(encoding="utf-8"))
    if payload.get("notebook_sha256") != _sha256(NOTEBOOK_PATH):
        raise FreshValidationError("Notebook 05 does not match the recorded frozen hash.")
    if set(payload.get("random_strata", [{}])[0].keys()) < {
        "season",
        "stratum",
        "population_size",
    }:
        raise FreshValidationError("Evaluation metadata lacks the original strata.")
    if len(payload.get("sample_manifest", [])) != 250:
        raise FreshValidationError("The previous review manifest is not 250 records.")
    return payload


def _verify_phase3_freeze() -> tuple[dict[str, Any], dict[str, str]]:
    reproducibility = json.loads(
        PHASE3_REPRODUCIBILITY.read_text(encoding="utf-8")
    )
    metrics = json.loads(
        (PHASE3_DIR / "Phase3_Candidate_Evaluation_Metrics.json").read_text(
            encoding="utf-8"
        )
    )
    expected_hashes = reproducibility.get("generated_output_hashes", {})
    for filename, expected_hash in expected_hashes.items():
        path = PHASE3_DIR / filename
        if not path.is_file() or _sha256(path) != expected_hash:
            raise FreshValidationError(
                f"An authoritative Phase 3 output has changed: {filename}."
            )
    if _sha256(PHASE3_SCRIPT_PATH) != reproducibility.get("phase3_script_sha256"):
        raise FreshValidationError("The frozen Phase 3 matcher code hash changed.")
    if _sha256(PHASE3_REGISTRY) != reproducibility.get("approved_registry_sha256"):
        raise FreshValidationError("The approved Phase 3 alias registry hash changed.")
    if not metrics.get("matching_scope", {}).get("phase1_predictions_reproduced"):
        raise FreshValidationError("Phase 3 does not certify its Phase 1 baseline.")
    if metrics.get("matching_scope", {}).get("approved_alias_entries") != 13:
        raise FreshValidationError("The approved alias registry is not the 13-entry freeze.")
    if metrics.get("matching_scope", {}).get("Nojoku_or_Bijam_aliases") is not False:
        raise FreshValidationError("An unapproved spelling was introduced.")
    if not reproducibility.get("all_preserved_hashes_unchanged"):
        raise FreshValidationError("The Phase 3 freeze has an invalid preservation record.")
    return reproducibility, expected_hashes


def _verify_frozen_inputs(metadata: dict[str, Any], output_dir: Path) -> None:
    frozen = metadata["frozen_input_sha256"]
    checks = {
        "evaluation_metadata": EVALUATION_METADATA,
        "notebook": NOTEBOOK_PATH,
        "phase3_reproducibility": PHASE3_REPRODUCIBILITY,
        "phase3_registry": PHASE3_REGISTRY,
        "phase3_prediction_evidence_for_previous_reviews": PHASE3_EVIDENCE,
        "phase3_script": PHASE3_SCRIPT_PATH,
        "phase1_script": PHASE1_PATH,
    }
    for label, path in checks.items():
        if not path.is_file() or _sha256(path) != frozen[label]:
            raise FreshValidationError(f"Frozen validation input changed: {label}.")
    configuration = json.loads(
        (output_dir / "Fresh_Validation_Configuration.json").read_text(
            encoding="utf-8"
        )
    )
    if _json_sha256(configuration) != metadata["configuration_sha256"]:
        raise FreshValidationError("Frozen sampling configuration hash changed.")
    for relative, expected in frozen["phase3_authoritative_outputs"].items():
        path = PHASE3_DIR / relative
        if not path.is_file() or _sha256(path) != expected:
            raise FreshValidationError(f"Frozen Phase 3 output changed: {relative}.")
    for relative, expected in frozen["phase3_protected_inputs"].items():
        path = ROOT / relative
        if not path.is_file() or _sha256(path) != expected:
            raise FreshValidationError(f"A protected historical input changed: {relative}.")
    project_metadata = _load_metadata()
    reddit_paths, yahoo_paths = _development_files(project_metadata)
    observed_source_hashes = _verify_development_input_hashes(
        project_metadata,
        reddit_paths,
        yahoo_paths,
    )
    if observed_source_hashes != frozen["source_data"]:
        raise FreshValidationError("Development source data changed after the sampling freeze.")
    reproducibility = json.loads(
        (output_dir / "Fresh_Validation_Reproducibility.json").read_text(
            encoding="utf-8"
        )
    )
    if _sha256(VALIDATOR_PATH) != reproducibility.get("generator_script_sha256"):
        raise FreshValidationError(
            "Fresh validation workflow code changed after the sampling freeze."
        )
    generated_hashes = reproducibility["generated_output_sha256"]
    for filename in (
        "Fresh_Validation_Private_Sampling_Metadata.json",
        "Fresh_Validation_Private_Phase3_Prediction_Evidence.json",
        "Fresh_Validation_Configuration.json",
    ):
        path = output_dir / filename
        if not path.is_file() or _sha256(path) != generated_hashes.get(filename):
            raise FreshValidationError(f"Frozen private artifact changed: {filename}.")


def _validate_private_sampling(metadata: dict[str, Any]) -> None:
    sampling = metadata["private_sampling_design"]
    manifest = sampling["sample_manifest"]
    prior_keys = {
        _key(row["season"], row["subreddit"], row["reddit_post_id"])
        for row in sampling["prior_review_keys"]
    }
    sample_keys = {
        _key(row["season"], row["subreddit"], row["reddit_post_id"])
        for row in manifest
    }
    if len(prior_keys) != 250 or len(sample_keys) != 100:
        raise FreshValidationError("Private manifests have unexpected sample sizes.")
    if _json_sha256(sorted(prior_keys)) != sampling["prior_review_key_sha256"]:
        raise FreshValidationError("Previous-review exclusion manifest hash is invalid.")
    if prior_keys & sample_keys:
        raise FreshValidationError("The fresh sample overlaps a previous review.")
    counts = Counter(row["sampling_stratum"] for row in manifest)
    if counts != Counter(
        {
            "2023_random_matched": 25,
            "2023_random_unmatched": 25,
            "2024_random_matched": 25,
            "2024_random_unmatched": 25,
        }
    ):
        raise FreshValidationError("Private sample quotas do not reconcile.")
    for row in manifest:
        population_size = int(row["stratum_population_size"])
        sample_size = int(row["stratum_sample_size"])
        if population_size != APPROVED_REMAINING_POPULATIONS[
            (int(row["season"]), "matched" if row["baseline_matched"] else "unmatched")
        ]:
            raise FreshValidationError("A frozen stratum population differs from approval.")
        if not np.isclose(
            float(row["inclusion_probability"]),
            sample_size / population_size,
        ):
            raise FreshValidationError("A sample inclusion probability is invalid.")
        if not np.isclose(float(row["design_weight"]), population_size / sample_size):
            raise FreshValidationError("A sample design weight is invalid.")


def _development_files(metadata: dict[str, Any]) -> tuple[list[Path], dict[str, Path]]:
    input_hashes = metadata.get("current_development_input_sha256", {})
    reddit_paths = []
    yahoo_paths: dict[str, Path] = {}
    for season in DEVELOPMENT_SEASONS:
        for subreddit in SUBREDDITS:
            filename = (
                f"{subreddit}_posts_"
                f"{'2023-05-01_2023-09-07' if season == 2023 else '2024-05-01_2024-09-05'}.csv"
            )
            relative = f"reddit_output/{filename}"
            if relative not in input_hashes:
                raise FreshValidationError(f"Frozen metadata omits {relative}.")
            reddit_paths.append(ROOT / relative)
        matches = [
            relative
            for relative in input_hashes
            if relative.startswith(f"yahoo_adp_output/adp_{season}_")
            and relative.endswith(".csv")
        ]
        if len(matches) != 1:
            raise FreshValidationError(
                f"Expected exactly one frozen Yahoo source for {season}, found {matches}."
            )
        yahoo_paths[str(season)] = ROOT / matches[0]
    return reddit_paths, yahoo_paths


def _verify_development_input_hashes(
    metadata: dict[str, Any],
    reddit_paths: list[Path],
    yahoo_paths: dict[str, Path],
) -> dict[str, str]:
    paths = [*reddit_paths, *yahoo_paths.values()]
    observed = {}
    expected = metadata["current_development_input_sha256"]
    for path in paths:
        relative = path.relative_to(ROOT).as_posix()
        if "2025" in relative or not path.is_file():
            raise FreshValidationError(f"Missing or prohibited development input: {relative}.")
        actual = _sha256(path)
        if actual != expected[relative]:
            raise FreshValidationError(f"Development input hash changed: {relative}.")
        observed[relative] = actual
    return observed


def _load_frozen_baseline_functions(metadata: dict[str, Any]) -> dict[str, Any]:
    notebook = json.loads(NOTEBOOK_PATH.read_text(encoding="utf-8"))
    if _sha256(NOTEBOOK_PATH) != metadata["notebook_sha256"]:
        raise FreshValidationError("Notebook changed while loading baseline functions.")
    required = {
        "normalize_identity",
        "remove_suffix",
        "normalize_with_mapping",
        "normalize_variants",
        "resolve_overlaps",
        "find_matches",
        "build_season_patterns",
    }
    definitions: dict[str, ast.AST] = {}
    suffix_assignment: ast.AST | None = None
    for cell in notebook.get("cells", []):
        if cell.get("cell_type") != "code":
            continue
        source = "".join(cell.get("source", []))
        try:
            tree = ast.parse(source)
        except SyntaxError:
            continue
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.name in required:
                    if node.name in definitions:
                        raise FreshValidationError(
                            f"Notebook has duplicate baseline definition {node.name}."
                        )
                    definitions[node.name] = node
            elif isinstance(node, ast.Assign):
                if any(
                    isinstance(target, ast.Name) and target.id == "SUFFIXES"
                    for target in node.targets
                ):
                    suffix_assignment = node
    if set(definitions) != required or suffix_assignment is None:
        raise FreshValidationError(
            f"Could not identify all frozen baseline functions: {sorted(definitions)}."
        )
    nodes = [suffix_assignment, *definitions.values()]
    module = ast.Module(body=nodes, type_ignores=[])
    namespace: dict[str, Any] = {
        "pd": pd,
        "re": re,
        "unicodedata": unicodedata,
    }
    exec(
        compile(module, str(NOTEBOOK_PATH), "exec"),
        namespace,
    )
    return namespace


def _load_yahoo(
    yahoo_paths: dict[str, Path],
) -> tuple[pd.DataFrame, pd.DataFrame]:
    frames = []
    for season in DEVELOPMENT_SEASONS:
        path = yahoo_paths[str(season)]
        frame = pd.read_csv(path)
        frame["season"] = season
        frames.append(frame)
    yahoo_raw = pd.concat(frames, ignore_index=True)
    yahoo_raw["position"] = (
        yahoo_raw["position"].astype("string").str.strip().str.upper()
    )
    pre_adp = pd.to_numeric(
        yahoo_raw["da_preseason_average_pick"], errors="coerce"
    )
    eligible_mask = (
        yahoo_raw["season"].isin(DEVELOPMENT_SEASONS)
        & yahoo_raw["position"].isin(["QB", "RB", "WR", "TE"])
        & pre_adp.notna()
        & np.isfinite(pre_adp)
        & pre_adp.gt(0)
        & yahoo_raw["name"].fillna("").astype(str).str.strip().ne("")
        & yahoo_raw["player_id"].notna()
    )
    yahoo_eligible = yahoo_raw.loc[eligible_mask].copy()
    if yahoo_eligible.duplicated(["season", "player_id"]).any():
        raise FreshValidationError("Eligible Yahoo season/player identities are duplicated.")
    return yahoo_eligible, yahoo_raw


def _load_posts(
    reddit_paths: list[Path],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    original_rows: list[dict[str, Any]] = []
    baseline_rows: list[dict[str, Any]] = []
    path_lookup = {path.name: path for path in reddit_paths}
    for path in reddit_paths:
        season = 2023 if "_2023-" in path.name else 2024
        subreddit = "DynastyFF" if path.name.startswith("DynastyFF_") else "fantasyfootball"
        with path.open("r", encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            if reader.fieldnames is None:
                raise FreshValidationError(f"Missing CSV header in {path.name}.")
            required = {"id", "title", "selftext", "created_utc"}
            if not required.issubset(reader.fieldnames):
                raise FreshValidationError(
                    f"{path.name} lacks required source columns: {sorted(required - set(reader.fieldnames))}."
                )
            raw_file_rows = [
                (line_number, dict(row))
                for line_number, row in enumerate(reader, 2)
            ]
        frame = pd.read_csv(path)
        if len(raw_file_rows) != len(frame):
            raise FreshValidationError(
                f"CSV read paths disagree on record count for {path.name}."
            )
        for (line_number, raw), (_, baseline) in zip(
            raw_file_rows, frame.iterrows()
        ):
            post_id = str(raw.get("id", ""))
            if not post_id:
                raise FreshValidationError(f"Missing Reddit post ID in {path.name}:{line_number}.")
            key = _key(season, subreddit, post_id)
            original_rows.append(
                {
                    "key": key,
                    "season": season,
                    "subreddit": subreddit,
                    "reddit_post_id": post_id,
                    "source_file": path.relative_to(ROOT).as_posix(),
                    "source_record_number": line_number,
                    "created_utc": raw.get("created_utc", ""),
                    "created": raw.get("created", ""),
                    "title": raw.get("title", ""),
                    "body": raw.get("selftext", ""),
                    "body_status": _body_status(baseline["selftext"]),
                }
            )
            baseline_rows.append(
                {
                    "key": key,
                    "season": season,
                    "subreddit": subreddit,
                    "reddit_post_id": post_id,
                    "title": baseline["title"],
                    "body": baseline["selftext"],
                }
            )
    if not original_rows or len(original_rows) != len(baseline_rows):
        raise FreshValidationError("Development Reddit corpus is empty or inconsistent.")
    keys = [row["key"] for row in original_rows]
    if len(keys) != len(set(keys)):
        raise FreshValidationError("Development Reddit source contains duplicate post keys.")
    return original_rows, baseline_rows


def _reproduce_frozen_baseline(
    metadata: dict[str, Any],
    yahoo_eligible: pd.DataFrame,
    yahoo_raw: pd.DataFrame,
    baseline_rows: list[dict[str, Any]],
) -> dict[tuple[int, str, str], bool]:
    functions = _load_frozen_baseline_functions(metadata)
    patterns, broad_registry = functions["build_season_patterns"](
        yahoo_eligible, yahoo_raw
    )
    matched_by_key: dict[tuple[int, str, str], bool] = {}
    for row in baseline_rows:
        title = "" if pd.isna(row["title"]) else str(row["title"])
        body_status = _body_status(row["body"])
        title_matches, _ = functions["find_matches"](
            title,
            patterns[row["season"]],
            broad_registry,
            row["season"],
        )
        body = (
            "" if pd.isna(row["body"]) else str(row["body"])
        ) if body_status == "available" else ""
        body_matches, _ = functions["find_matches"](
            body,
            patterns[row["season"]],
            broad_registry,
            row["season"],
        )
        matched_by_key[row["key"]] = bool(title_matches or body_matches)

    expected_total = int(metadata["baseline_counts"]["development_reddit_posts"])
    expected_matched = int(metadata["baseline_counts"]["matched_posts"])
    if len(matched_by_key) != expected_total:
        raise FreshValidationError(
            f"Development corpus size differs from Notebook 05: "
            f"{len(matched_by_key)} != {expected_total}."
        )
    if sum(matched_by_key.values()) != expected_matched:
        raise FreshValidationError(
            f"Frozen baseline matched-post count differs: "
            f"{sum(matched_by_key.values())} != {expected_matched}."
        )
    original_strata = {
        (
            int(item["season"]),
            "matched" if item["stratum"].endswith("_matched") else "unmatched",
        ): int(item["population_size"])
        for item in metadata["random_strata"]
    }
    observed_strata = Counter(
        (key[0], "matched" if matched else "unmatched")
        for key, matched in matched_by_key.items()
    )
    if dict(observed_strata) != original_strata:
        raise FreshValidationError(
            f"Full-corpus frozen-baseline strata differ from Notebook 05: "
            f"observed={dict(observed_strata)}, approved={original_strata}."
        )
    return matched_by_key


def _source_fingerprint(row: dict[str, Any]) -> dict[str, str]:
    return {
        "source_text_sha256": _json_sha256(
            {"title": row["title"], "body": row["body"]}
        ),
        "source_metadata_sha256": _json_sha256(
            {
                "season": row["season"],
                "subreddit": row["subreddit"],
                "reddit_post_id": row["reddit_post_id"],
                "created_utc": row["created_utc"],
                "created": row["created"],
                "body_status": row["body_status"],
            }
        ),
    }


def _sample_records(
    posts: list[dict[str, Any]],
    baseline_matched: dict[tuple[int, str, str], bool],
    prior_manifest: list[dict[str, Any]],
    metadata: dict[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    prior_ids = [str(row["review_id"]) for row in prior_manifest]
    if len(prior_ids) != 250 or len(set(prior_ids)) != 250:
        raise FreshValidationError("Previous review IDs are not 250 unique records.")
    excluded = {
        _key(row["season"], row["subreddit"], row["reddit_post_id"])
        for row in prior_manifest
    }
    if len(excluded) != 250:
        raise FreshValidationError("Previous review keys are not 250 unique records.")
    available_keys = {row["key"] for row in posts}
    if not excluded.issubset(available_keys):
        missing = sorted(excluded - available_keys)[:10]
        raise FreshValidationError(
            f"Previous review posts are absent from the development corpus: {missing}."
        )
    for row in prior_manifest:
        key = _key(row["season"], row["subreddit"], row["reddit_post_id"])
        if bool(row["algorithm_matched"]) != baseline_matched[key]:
            raise FreshValidationError(
                f"Reproduced baseline membership differs for previous review {row['review_id']}."
            )

    excluded_counts = Counter(
        (
            key[0],
            "matched" if baseline_matched[key] else "unmatched",
        )
        for key in excluded
    )
    populations = {}
    for season in DEVELOPMENT_SEASONS:
        for status in ("matched", "unmatched"):
            key = (season, status)
            members = [
                row for row in posts
                if row["season"] == season
                and baseline_matched[row["key"]] == (status == "matched")
                and row["key"] not in excluded
            ]
            expected = APPROVED_REMAINING_POPULATIONS[key]
            if len(members) != expected:
                raise FreshValidationError(
                    f"Approved remaining population mismatch for {season} {status}: "
                    f"{len(members)} != {expected}. Sampling was not performed."
                )
            approved_original = next(
                int(item["population_size"])
                for item in metadata["random_strata"]
                if int(item["season"]) == season
                and item["stratum"] == f"random_{status}"
            )
            if len(members) + excluded_counts[key] != approved_original:
                raise FreshValidationError(
                    f"Original plus excluded population does not reconcile for {season} {status}."
                )
            populations[key] = members

    sample = _draw_without_replacement(
        populations,
        (
            (2023, "matched"),
            (2023, "unmatched"),
            (2024, "matched"),
            (2024, "unmatched"),
        ),
        SAMPLE_SIZE_PER_STRATUM,
        RANDOM_STATE,
    )
    stratum_records = []
    for key in (
        (2023, "matched"),
        (2023, "unmatched"),
        (2024, "matched"),
        (2024, "unmatched"),
    ):
        population_size = len(populations[key])
        inclusion_probability = SAMPLE_SIZE_PER_STRATUM / population_size
        design_weight = population_size / SAMPLE_SIZE_PER_STRATUM
        stratum_records.append(
            {
                "season": key[0],
                "stratum": f"random_{key[1]}",
                "original_population_size": next(
                    int(item["population_size"])
                    for item in metadata["random_strata"]
                    if int(item["season"]) == key[0]
                    and item["stratum"] == f"random_{key[1]}"
                ),
                "previously_reviewed_excluded": excluded_counts[key],
                "remaining_population_size": population_size,
                "sample_size": SAMPLE_SIZE_PER_STRATUM,
                "inclusion_probability": inclusion_probability,
                "design_weight": design_weight,
                "sampling": "Simple random sampling without replacement.",
            }
        )
    for row in sample:
        key = (row["season"], row["sampling_status"])
        row.update(
            {
                "baseline_matched": key[1] == "matched",
                "sampling_stratum": f"{key[0]}_random_{key[1]}",
                "stratum_population_size": len(populations[key]),
                "stratum_sample_size": SAMPLE_SIZE_PER_STRATUM,
                "inclusion_probability": SAMPLE_SIZE_PER_STRATUM / len(populations[key]),
                "design_weight": len(populations[key]) / SAMPLE_SIZE_PER_STRATUM,
            }
        )
        row.pop("sampling_status")
        row["review_id"] = (
            f"FV-{row['season']}-{row['subreddit']}-{row['reddit_post_id']}"
        )
        row.update(_source_fingerprint(row))

    if len(sample) != 100 or len({row["review_id"] for row in sample}) != 100:
        raise FreshValidationError("The drawn sample is not exactly 100 unique records.")
    if any(row["key"] in excluded for row in sample):
        raise FreshValidationError("A previously reviewed post entered the new sample.")
    observed = Counter(row["sampling_stratum"] for row in sample)
    expected_counts = {
        f"{season}_random_{status}": SAMPLE_SIZE_PER_STRATUM
        for season in DEVELOPMENT_SEASONS
        for status in ("matched", "unmatched")
    }
    if dict(observed) != expected_counts:
        raise FreshValidationError(
            f"Sample stratum counts are wrong: {dict(observed)}."
        )
    private_sampling = {
        "random_state": RANDOM_STATE,
        "random_generator": "numpy.random.RandomState (MT19937)",
        "sampling_sequence": [
            "2023 matched",
            "2023 unmatched",
            "2024 matched",
            "2024 unmatched",
            "final row permutation",
        ],
        "prior_review_count_excluded": len(excluded),
        "prior_review_key_sha256": _json_sha256(sorted(excluded)),
        "prior_review_keys": [
            {"season": key[0], "subreddit": key[1], "reddit_post_id": key[2]}
            for key in sorted(excluded)
        ],
        "full_corpus_population_sizes": [
            {
                "season": int(item["season"]),
                "stratum": item["stratum"],
                "population_size": int(item["population_size"]),
            }
            for item in metadata["random_strata"]
        ],
        "strata": stratum_records,
        "sample_manifest": [
            {
                "review_id": row["review_id"],
                "season": row["season"],
                "subreddit": row["subreddit"],
                "reddit_post_id": row["reddit_post_id"],
                "source_file": row["source_file"],
                "source_record_number": row["source_record_number"],
                "baseline_matched": row["baseline_matched"],
                "sampling_stratum": row["sampling_stratum"],
                "stratum_population_size": row["stratum_population_size"],
                "stratum_sample_size": row["stratum_sample_size"],
                "inclusion_probability": row["inclusion_probability"],
                "design_weight": row["design_weight"],
                "body_status": row["body_status"],
                "source_text_sha256": row["source_text_sha256"],
                "source_metadata_sha256": row["source_metadata_sha256"],
            }
            for row in sample
        ],
    }
    return sample, private_sampling


def _draw_without_replacement(
    populations: dict[tuple[int, str], list[dict[str, Any]]],
    sequence: tuple[tuple[int, str], ...],
    sample_size: int,
    seed: int,
) -> list[dict[str, Any]]:
    rng = np.random.RandomState(seed)
    sample: list[dict[str, Any]] = []
    for key in sequence:
        members = populations[key]
        if len(members) < sample_size:
            raise FreshValidationError(f"Insufficient sample frame for {key}.")
        selected_indices = rng.choice(
            len(members),
            size=sample_size,
            replace=False,
        )
        for index in selected_indices:
            row = dict(members[int(index)])
            row["sampling_status"] = key[1]
            sample.append(row)
    order = rng.permutation(len(sample))
    return [sample[int(index)] for index in order]


def _phase3_prediction_evidence(
    sample: list[dict[str, Any]],
    yahoo_eligible: pd.DataFrame,
    yahoo_raw: pd.DataFrame,
) -> dict[str, dict[str, Any]]:
    eligible_records = [
        {
            "season": int(row["season"]),
            "player_id": evaluation._identifier(row["player_id"]),
            "player_selection": str(row["name"]).strip(),
            "position": str(row["position"]).strip().upper(),
        }
        for _, row in yahoo_eligible.iterrows()
    ]
    broad_records = [
        {
            "season": int(row["season"]),
            "player_id": evaluation._identifier(row["player_id"]),
            "name": "" if pd.isna(row["name"]) else str(row["name"]),
        }
        for _, row in yahoo_raw.iterrows()
    ]
    full_patterns, broad_registry = phase1.build_season_patterns(
        eligible_records, broad_records
    )
    reference_by_identity = {
        (record["season"], record["player_id"]): record
        for record in eligible_records
    }
    alias_registry = json.loads(PHASE3_REGISTRY.read_text(encoding="utf-8"))
    if len(alias_registry.get("records", [])) != 13:
        raise FreshValidationError("The frozen Phase 3 registry does not have 13 entries.")
    alias_patterns = phase3._make_alias_patterns(
        alias_registry,
        {"reference_by_identity": reference_by_identity},
        broad_registry,
    )
    prediction_rows = [
        {
            "review_id": row["review_id"],
            "season": row["season"],
            "title": row["title"],
            "body": row["body"] if row["body_status"] == "available" else "",
        }
        for row in sample
    ]
    predictions = phase3._candidate_predictions(
        prediction_rows,
        full_patterns,
        broad_registry,
        alias_patterns,
    )
    if set(predictions) != {row["review_id"] for row in sample}:
        raise FreshValidationError("Frozen Phase 3 predictions do not cover the fresh sample.")
    for row in sample:
        result = predictions[row["review_id"]]
        evidence_ids = {
            str(item["yahoo_player_id"])
            for item in result["accepted_matching_evidence"]
        }
        if evidence_ids != set(result["predicted_ids"]):
            raise FreshValidationError(
                f"Prediction evidence does not reconcile for {row['review_id']}."
            )
        for evidence in result["accepted_matching_evidence"]:
            text = row["title"] if evidence["location"] == "title" else (
                row["body"] if row["body_status"] == "available" else ""
            )
            if text[evidence["offset_start"]:evidence["offset_end"]] != evidence["matched_text"]:
                raise FreshValidationError(
                    f"Frozen Phase 3 offset is invalid for {row['review_id']}."
                )
            identity = (
                int(row["season"]),
                str(evidence["yahoo_player_id"]),
            )
            if identity not in reference_by_identity:
                raise FreshValidationError(
                    f"Phase 3 emitted a season-ineligible identity for {row['review_id']}."
                )
    return predictions


def _headers_for_sample(
    sample: list[dict[str, Any]],
) -> tuple[list[str], dict[str, list[str]]]:
    title_chunks = [
        _split_excel_text(row["title"])
        for row in sample
    ]
    body_chunks = [
        _split_excel_text(row["body"])
        for row in sample
    ]
    title_count = max(map(len, title_chunks), default=1)
    body_count = max(map(len, body_chunks), default=1)
    title_headers = [
        "Original title" if index == 1 else f"Original title (continued {index})"
        for index in range(1, title_count + 1)
    ]
    body_headers = [
        "Available original body"
        if index == 1
        else f"Available original body (continued {index})"
        for index in range(1, body_count + 1)
    ]
    headers = [
        "Review ID",
        "Season",
        "Subreddit",
        "Reddit post ID",
        "Original timestamp (UTC)",
        *title_headers,
        *body_headers,
        "Body-availability status",
        *ANNOTATION_HEADERS,
    ]
    return headers, {"title": title_headers, "body": body_headers}


def _set_header(ws: Any, headers: list[str]) -> None:
    for column, header in enumerate(headers, 1):
        cell = ws.cell(1, column, header)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="244062")
        cell.alignment = Alignment(wrap_text=True, vertical="center")
    ws.row_dimensions[1].height = 36


def _create_workbook(
    output_path: Path,
    sample: list[dict[str, Any]],
    header_map: dict[str, list[str]],
    headers: list[str],
    yahoo_eligible: pd.DataFrame,
) -> None:
    wb = Workbook()
    instructions = wb.active
    instructions.title = "Instructions"
    progress = wb.create_sheet("Progress")
    review = wb.create_sheet("Fresh Review")
    reference = wb.create_sheet("Player Reference")
    instructions_rows = [
        ("Purpose", "Review these 100 posts using only the source text shown in Fresh Review."),
        ("Reviewer", "This exercise uses one human reviewer with AI assistance. AI may help extract or expand player names from text supplied for review, but must not have access to the private matching outputs or metadata during annotation."),
        ("Confirmed player names", "Enter every clearly identifiable, eligible player mentioned in the post. Use Yahoo Player Reference for the correct season. Separate names with semicolons or line breaks; commas are not separators."),
        ("Uncertain references", "Record text that may refer to a player but cannot be confidently identified. Keep this separate from confirmed names; do not guess or silently resolve an ambiguous name."),
        ("Reviewer conclusion", "Choose Eligible player(s) identified when confirmed names are entered; No eligible players mentioned only when none are eligible; Uncertain player reference(s) only when no confirmed player is identified but a reference remains uncertain; or Unable to complete while the review is unfinished."),
        ("Review status", "Use Not started initially, In progress while reviewing, and Complete only after checking the available title and body."),
        ("Completed with no players", "A blank confirmed-name field is a completed negative review only when Review status is Complete and Reviewer conclusion is No eligible players mentioned."),
        ("Missing or removed bodies", "The body-availability status distinguishes available text from blank, null, deleted, or removed bodies. Review the title and the displayed body exactly as supplied."),
        ("Source fidelity", "Long source fields may continue in adjacent columns. Read the title/body columns left-to-right; the underlying text is preserved including punctuation, Unicode, and line breaks."),
        ("Player Reference", "The reference lists eligible Yahoo players by season. Use the matching season; it does not contain suggested annotations."),
        ("Blinding", "Do not consult separate private files or outputs during annotation. They are reserved for later validation and evaluation."),
        ("Return", "Save the completed workbook as a new file and return it without editing source columns, the Player Reference, or sheet names."),
    ]
    _set_header(instructions, ["Topic", "Instructions"])
    for row_number, (topic, instruction) in enumerate(instructions_rows, 2):
        _write_literal(instructions.cell(row_number, 1), topic)
        _write_literal(instructions.cell(row_number, 2), instruction)
        instructions.cell(row_number, 1).font = Font(bold=True)
        instructions.cell(row_number, 2).alignment = Alignment(wrap_text=True, vertical="top")
        instructions.row_dimensions[row_number].height = 45
    instructions.column_dimensions["A"].width = 28
    instructions.column_dimensions["B"].width = 115
    instructions.freeze_panes = "A2"

    _set_header(progress, ["Fresh sample progress", "Value"])
    progress_rows = [
        ("Total reviews", "=COUNTA('Fresh Review'!A2:A101)"),
        ("Complete", '=COUNTIF(\'Fresh Review\'!N2:N101,"Complete")'),
        ("In progress", '=COUNTIF(\'Fresh Review\'!N2:N101,"In progress")'),
        ("Not started", '=COUNTIF(\'Fresh Review\'!N2:N101,"Not started")'),
        ("Percent complete", '=IF(B2=0,0,B3/B2)'),
        ("Annotation method", "One human reviewer with AI assistance; AI must not see private matching outputs during review."),
    ]
    # The status column is not fixed when long text needs continuation columns.
    status_column = headers.index("Review status") + 1
    status_letter = review.cell(1, status_column).column_letter
    progress_rows[1] = (
        "Complete",
        f'=COUNTIF(\'Fresh Review\'!{status_letter}2:{status_letter}101,"Complete")',
    )
    progress_rows[2] = (
        "In progress",
        f'=COUNTIF(\'Fresh Review\'!{status_letter}2:{status_letter}101,"In progress")',
    )
    progress_rows[3] = (
        "Not started",
        f'=COUNTIF(\'Fresh Review\'!{status_letter}2:{status_letter}101,"Not started")',
    )
    progress_rows[4] = ("Percent complete", "=IF(B2=0,0,B3/B2)")
    for row_number, (label, value) in enumerate(progress_rows, 2):
        _write_literal(progress.cell(row_number, 1), label)
        _write_literal(progress.cell(row_number, 2), value)
        progress.cell(row_number, 1).font = Font(bold=True)
        progress.cell(row_number, 2).alignment = Alignment(wrap_text=True, vertical="top")
    progress["B6"].number_format = "0%"
    progress.conditional_formatting.add(
        "B6",
        DataBarRule(start_type="num", start_value=0, end_type="num", end_value=1, color="63C384"),
    )
    progress.column_dimensions["A"].width = 30
    progress.column_dimensions["B"].width = 100
    progress.freeze_panes = "A2"

    _set_header(review, headers)
    review.freeze_panes = "A2"
    review.auto_filter.ref = f"A1:{review.cell(101, len(headers)).coordinate}"
    title_headers = header_map["title"]
    body_headers = header_map["body"]
    for row_number, row in enumerate(sample, 2):
        title_parts = _split_excel_text(row["title"])
        body_parts = _split_excel_text(row["body"])
        values: dict[str, Any] = {
            "Review ID": row["review_id"],
            "Season": row["season"],
            "Subreddit": row["subreddit"],
            "Reddit post ID": row["reddit_post_id"],
            "Original timestamp (UTC)": row["created_utc"],
            "Body-availability status": row["body_status"],
            "Confirmed player names": "",
            "Uncertain player references": "",
            "Reviewer conclusion": "",
            "Review status": "Not started",
            "Reviewer notes": "",
        }
        values.update(dict(zip(title_headers, title_parts)))
        values.update(dict(zip(body_headers, body_parts)))
        for column, header in enumerate(headers, 1):
            _write_literal(review.cell(row_number, column), values.get(header, ""))
            review.cell(row_number, column).alignment = Alignment(
                wrap_text=True,
                vertical="top",
            )
        review.row_dimensions[row_number].height = 90

    review_column_widths = {
        "Review ID": 38,
        "Season": 10,
        "Subreddit": 18,
        "Reddit post ID": 24,
        "Original timestamp (UTC)": 24,
        "Body-availability status": 20,
        "Confirmed player names": 36,
        "Uncertain player references": 36,
        "Reviewer conclusion": 34,
        "Review status": 17,
        "Reviewer notes": 42,
    }
    for column, header in enumerate(headers, 1):
        width = review_column_widths.get(header, 64 if header in title_headers else 80)
        review.column_dimensions[review.cell(1, column).column_letter].width = width
    status_validation = DataValidation(
        type="list",
        formula1=f'"{",".join(REVIEW_STATUSES)}"',
        allow_blank=False,
    )
    conclusion_validation = DataValidation(
        type="list",
        formula1=f'"{",".join(CONCLUSIONS)}"',
        allow_blank=True,
    )
    review.add_data_validation(status_validation)
    review.add_data_validation(conclusion_validation)
    status_col = headers.index("Review status") + 1
    conclusion_col = headers.index("Reviewer conclusion") + 1
    status_validation.add(f"{review.cell(2, status_col).coordinate}:{review.cell(101, status_col).coordinate}")
    conclusion_validation.add(
        f"{review.cell(2, conclusion_col).coordinate}:{review.cell(101, conclusion_col).coordinate}"
    )
    status_letter = review.cell(1, status_col).column_letter
    review.conditional_formatting.add(
        f"{status_letter}2:{status_letter}101",
        FormulaRule(
            formula=[f'{status_letter}2="Complete"'],
            fill=PatternFill("solid", fgColor="C6EFCE"),
        ),
    )
    review.conditional_formatting.add(
        f"{status_letter}2:{status_letter}101",
        FormulaRule(
            formula=[f'{status_letter}2="In progress"'],
            fill=PatternFill("solid", fgColor="FFEB9C"),
        ),
    )

    _set_header(reference, ["Season", "Player name", "Position", "Yahoo player ID"])
    reference.freeze_panes = "A2"
    reference.auto_filter.ref = f"A1:D{len(yahoo_eligible) + 1}"
    eligible_rows = sorted(
        (
            int(row["season"]),
            str(row["name"]).strip(),
            str(row["position"]).strip().upper(),
            evaluation._identifier(row["player_id"]),
        )
        for _, row in yahoo_eligible.iterrows()
    )
    for row_number, values in enumerate(eligible_rows, 2):
        for column, value in enumerate(values, 1):
            _write_literal(reference.cell(row_number, column), value)
    for column, width in enumerate((12, 36, 16, 20), 1):
        reference.column_dimensions[reference.cell(1, column).column_letter].width = width

    wb.calculation.fullCalcOnLoad = True
    wb.calculation.forceFullCalc = True
    output_path.write_bytes(_serialize_preserving_carriage_returns(wb))
    wb.close()


def _allocate_output_dir() -> Path:
    for version in range(1, 10_000):
        candidate = (
            OUTPUT_BASE
            if version == 1
            else OUTPUT_BASE.with_name(f"{OUTPUT_BASE.name}_v{version}")
        )
        if candidate.exists():
            continue
        ignored = subprocess.run(
            ["git", "-C", str(ROOT), "check-ignore", "-q", str(candidate)],
            check=False,
        )
        if ignored.returncode != 0:
            raise FreshValidationError(
                f"Fresh validation output directory is not Git-ignored: {candidate}."
            )
        candidate.mkdir(parents=False, exist_ok=False)
        return candidate
    raise FileExistsError(f"Could not allocate a fresh output directory under {OUTPUT_BASE}.")


def generate_fresh_sample() -> dict[str, Any]:
    metadata = _load_metadata()
    phase3_repro, phase3_output_hashes = _verify_phase3_freeze()
    reddit_paths, yahoo_paths = _development_files(metadata)
    source_hashes = _verify_development_input_hashes(
        metadata,
        reddit_paths,
        yahoo_paths,
    )
    protected_hashes = phase3_repro["preserved_input_hashes_before"]
    for relative, expected in protected_hashes.items():
        path = ROOT / relative
        if not path.is_file() or _sha256(path) != expected:
            raise FreshValidationError(f"A protected Phase 3 input changed: {relative}.")

    yahoo_eligible, yahoo_raw = _load_yahoo(yahoo_paths)
    original_rows, baseline_rows = _load_posts(reddit_paths)
    baseline_matched = _reproduce_frozen_baseline(
        metadata,
        yahoo_eligible,
        yahoo_raw,
        baseline_rows,
    )
    sample, sampling = _sample_records(
        original_rows,
        baseline_matched,
        metadata["sample_manifest"],
        metadata,
    )
    predictions = _phase3_prediction_evidence(
        sample,
        yahoo_eligible,
        yahoo_raw,
    )
    headers, header_map = _headers_for_sample(sample)
    output_dir = _allocate_output_dir()
    workbook_path = output_dir / "Player_Matching_Fresh_Validation_Blind_Review.xlsx"
    _create_workbook(
        workbook_path,
        sample,
        header_map,
        headers,
        yahoo_eligible,
    )

    config = {
        "seasons": list(DEVELOPMENT_SEASONS),
        "subreddits": list(SUBREDDITS),
        "seed": RANDOM_STATE,
        "rng": "numpy.random.RandomState (MT19937)",
        "sample_size_per_stratum": SAMPLE_SIZE_PER_STRATUM,
        "approved_remaining_populations": {
            f"{season}_{status}": size
            for (season, status), size in APPROVED_REMAINING_POPULATIONS.items()
        },
        "exclusion_key": ["season", "subreddit", "reddit_post_id"],
        "strata_source": "Original frozen Notebook 05 baseline predictions.",
        "workbook_headers": headers,
        "source_text_chunk_units": 30_000,
        "body_availability_rules": {
            "empty/null": "not available",
            "whitespace_only": "blank",
            "[deleted]": "deleted",
            "[removed]": "removed",
            "other_nonempty": "available",
        },
    }
    config_sha = _json_sha256(config)
    private_metadata = {
        "artifact_version": 1,
        "status": "Frozen sample metadata; keep separate from the blind workbook until annotations are frozen.",
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "total_sample_size": len(sample),
        "prior_reviews_excluded": len(sampling["prior_review_keys"]),
        "eligible_yahoo_player_seasons": len(yahoo_eligible),
        "development_corpus_posts": len(original_rows),
        "full_corpus_baseline_matched_posts": sum(baseline_matched.values()),
        "private_sampling_design": sampling,
        "workbook_source_columns": header_map,
        "workbook_headers": headers,
        "annotation_fields": list(ANNOTATION_HEADERS),
        "annotation_method": (
            "One human reviewer with AI assistance. AI assistance may support name extraction "
            "from supplied post text but must not access private matching outputs during review."
        ),
        "phase3_freeze": {
            "authoritative_output_directory": PHASE3_DIR.relative_to(ROOT).as_posix(),
            "approved_registry_sha256": _sha256(PHASE3_REGISTRY),
            "phase3_matcher_sha256": _sha256(PHASE3_SCRIPT_PATH),
            "phase1_boundary_matcher_sha256": _sha256(PHASE1_PATH),
            "approved_alias_entry_count": 13,
        },
        "configuration_sha256": config_sha,
        "configuration": config,
        "frozen_input_sha256": {
            "evaluation_metadata": _sha256(EVALUATION_METADATA),
            "notebook": _sha256(NOTEBOOK_PATH),
            "phase3_reproducibility": _sha256(PHASE3_REPRODUCIBILITY),
            "phase3_registry": _sha256(PHASE3_REGISTRY),
            "phase3_prediction_evidence_for_previous_reviews": _sha256(PHASE3_EVIDENCE),
            "phase3_script": _sha256(PHASE3_SCRIPT_PATH),
            "phase1_script": _sha256(PHASE1_PATH),
            "source_data": source_hashes,
            "phase3_authoritative_outputs": phase3_output_hashes,
            "phase3_protected_inputs": protected_hashes,
        },
        "sample_manifest": sampling["sample_manifest"],
    }
    prediction_payload = {
        "artifact_version": 1,
        "status": "PRIVATE. Do not share with or expose to the annotator before annotation freeze.",
        "candidate": "Frozen Phase 3 boundary-corrected matcher plus the seven approved aliases.",
        "review_record_count": len(sample),
        "records": [
            {
                "review_id": row["review_id"],
                "season": row["season"],
                "predicted_yahoo_player_ids": sorted(
                    predictions[row["review_id"]]["predicted_ids"]
                ),
                "accepted_matching_evidence": predictions[row["review_id"]][
                    "accepted_matching_evidence"
                ],
                "ambiguity_evidence": predictions[row["review_id"]][
                    "ambiguity_evidence"
                ],
                "context_rejected_alias_evidence": predictions[row["review_id"]][
                    "context_rejected_alias_evidence"
                ],
            }
            for row in sample
        ],
    }
    private_path = output_dir / "Fresh_Validation_Private_Sampling_Metadata.json"
    prediction_path = output_dir / "Fresh_Validation_Private_Phase3_Prediction_Evidence.json"
    config_path = output_dir / "Fresh_Validation_Configuration.json"
    _write_json(private_path, private_metadata)
    _write_json(prediction_path, prediction_payload)
    _write_json(config_path, config)

    output_hashes = {
        path.name: _sha256(path)
        for path in (workbook_path, private_path, prediction_path, config_path)
    }
    pre_generation_status = _git_status()
    reproducibility = {
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "git_head": subprocess.run(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip(),
        "git_status_after_generation": pre_generation_status,
        "generator_script_sha256": _sha256(GENERATOR_PATH),
        "phase1_matcher_sha256": _sha256(PHASE1_PATH),
        "phase3_matcher_sha256": _sha256(PHASE3_SCRIPT_PATH),
        "phase3_registry_sha256": _sha256(PHASE3_REGISTRY),
        "evaluation_metadata_sha256": _sha256(EVALUATION_METADATA),
        "notebook_sha256": _sha256(NOTEBOOK_PATH),
        "configuration_sha256": config_sha,
        "input_data_sha256": source_hashes,
        "phase3_authoritative_output_sha256": phase3_output_hashes,
        "phase3_protected_input_sha256": protected_hashes,
        "sample_population_reconciliation_passed": True,
        "sample_record_count": len(sample),
        "stratum_counts": dict(Counter(row["sampling_stratum"] for row in sample)),
        "previous_review_overlap_count": 0,
        "prediction_offsets_validated": True,
        "blind_workbook_contains_predictions": False,
        "no_2025_data_accessed": True,
        "no_nfl_outcomes_accessed": True,
        "notebook_or_frozen_matchers_modified": False,
        "output_directory_git_ignored": True,
        "generated_output_sha256": output_hashes,
    }
    reproducibility_path = output_dir / "Fresh_Validation_Reproducibility.json"
    _write_json(reproducibility_path, reproducibility)
    _verify_generated_workbook(workbook_path, sample, header_map, headers)
    if _sha256(PHASE3_SCRIPT_PATH) != reproducibility["phase3_matcher_sha256"]:
        raise FreshValidationError("Frozen Phase 3 matcher changed during generation.")
    for relative, expected in protected_hashes.items():
        if _sha256(ROOT / relative) != expected:
            raise FreshValidationError(f"A protected Phase 3 input changed: {relative}.")
    return {
        "output_dir": output_dir,
        "workbook": workbook_path,
        "private_metadata": private_path,
        "predictions": prediction_path,
        "configuration": config_path,
        "reproducibility": reproducibility_path,
        "sample_manifest": sampling["sample_manifest"],
        "strata": sampling["strata"],
        "sample_count": len(sample),
    }


def _join_chunks(record: dict[str, Any], columns: list[str]) -> str:
    return "".join(
        "" if record.get(column) is None else str(record.get(column))
        for column in columns
    )


def _normal_name(value: Any) -> str:
    text = unicodedata.normalize("NFKC", "" if value is None else str(value)).casefold()
    output = []
    for index, character in enumerate(text):
        if character.isalnum():
            output.append(character)
        elif character in {"'", "’", "‘", "ʼ"}:
            previous = text[index - 1] if index else ""
            following = text[index + 1] if index + 1 < len(text) else ""
            if previous.isalnum() and following.isalnum():
                continue
            output.append(" ")
        else:
            output.append(" ")
    return " ".join("".join(output).split())


def _name_forms(value: Any) -> set[str]:
    normalized = _normal_name(value)
    if not normalized:
        return set()
    forms = {normalized}
    tokens = normalized.split()
    suffixless = tokens[:-1] if tokens and tokens[-1] in SUFFIXES else tokens
    if suffixless:
        forms.add(" ".join(suffixless))
    initial_count = 0
    while initial_count < len(tokens) and len(tokens[initial_count]) == 1:
        initial_count += 1
    if initial_count >= 2 and initial_count < len(tokens):
        forms.add(
            "".join(tokens[:initial_count]) + " " + " ".join(tokens[initial_count:])
        )
    return {form for form in forms if form}


def _split_player_names(value: Any) -> list[str]:
    if value is None:
        return []
    return [
        part.strip()
        for part in re.split(r"[;\r\n]+", str(value))
        if part.strip()
    ]


def _eligible_identity_indexes(
    eligible: pd.DataFrame,
    broad: pd.DataFrame,
) -> tuple[dict[tuple[int, str], list[dict[str, Any]]], dict[str, list[dict[str, Any]]]]:
    eligible_index: dict[tuple[int, str], list[dict[str, Any]]] = defaultdict(list)
    broad_index: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for _, row in eligible.iterrows():
        identity = {
            "season": int(row["season"]),
            "player_id": evaluation._identifier(row["player_id"]),
            "player_name": str(row["name"]).strip(),
            "position": str(row["position"]).strip().upper(),
        }
        for form in _name_forms(identity["player_name"]):
            eligible_index[(identity["season"], form)].append(identity)
    for _, row in broad.iterrows():
        if pd.isna(row.get("player_id")) or pd.isna(row.get("name")):
            continue
        identity = {
            "season": int(row["season"]),
            "player_id": evaluation._identifier(row["player_id"]),
            "player_name": str(row["name"]).strip(),
        }
        for form in _name_forms(identity["player_name"]):
            broad_index[form].append(identity)
    for index in (eligible_index, broad_index):
        for key in index:
            unique = {
                (item["season"], item["player_id"]): item
                for item in index[key]
            }
            index[key] = list(unique.values())
    return eligible_index, broad_index


def _resolve_name(
    name: str,
    season: int,
    eligible_index: dict[tuple[int, str], list[dict[str, Any]]],
    broad_index: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    forms = _name_forms(name)
    eligible_matches: dict[str, dict[str, Any]] = {}
    broad_matches: dict[tuple[int, str], dict[str, Any]] = {}
    for form in forms:
        for identity in eligible_index.get((season, form), []):
            eligible_matches[identity["player_id"]] = identity
        for identity in broad_index.get(form, []):
            broad_matches[(identity["season"], identity["player_id"])] = identity
    current_broad = {
        player_id: identity
        for (identity_season, player_id), identity in broad_matches.items()
        if identity_season == season
    }
    if len(current_broad) > 1 or len(eligible_matches) > 1:
        return {
            "status": "ambiguous",
            "candidate_identities": sorted(
                {
                    (identity["season"], identity["player_id"], identity["player_name"])
                    for identity in [*eligible_matches.values(), *current_broad.values()]
                }
            ),
        }
    if len(eligible_matches) == 1:
        identity = next(iter(eligible_matches.values()))
        conflicting_broad = set(current_broad) - {identity["player_id"]}
        if conflicting_broad:
            return {
                "status": "ambiguous",
                "candidate_identities": sorted(
                    {
                        (candidate["season"], candidate["player_id"], candidate["player_name"])
                        for candidate in [identity, *current_broad.values()]
                    }
                ),
            }
        return {"status": "resolved", "identity": identity}
    if current_broad:
        return {
            "status": "season_ineligible",
            "candidate_identities": sorted(
                (candidate["season"], candidate["player_id"], candidate["player_name"])
                for candidate in current_broad.values()
            ),
        }
    other_seasons = {
        (identity["season"], identity["player_id"], identity["player_name"])
        for identity in broad_matches.values()
    }
    if other_seasons:
        return {
            "status": "season_ineligible",
            "candidate_identities": sorted(other_seasons),
        }
    return {"status": "unresolved", "candidate_identities": []}


def _resolve_confirmed_submissions(
    names: list[str],
    season: int,
    review_id: str,
    eligible_index: dict[tuple[int, str], list[dict[str, Any]]],
    broad_index: dict[str, list[dict[str, Any]]],
) -> tuple[set[str], list[dict[str, Any]], list[dict[str, Any]]]:
    confirmed_ids: set[str] = set()
    exceptions = []
    duplicate_audit = []
    first_submission_by_id: dict[str, str] = {}
    for name in names:
        result = _resolve_name(name, season, eligible_index, broad_index)
        if result["status"] == "resolved":
            identity = result["identity"]
            player_id = identity["player_id"]
            if player_id in first_submission_by_id:
                duplicate_audit.append(
                    {
                        "review_id": review_id,
                        "season": season,
                        "submitted_name": name,
                        "canonical_player_name": identity["player_name"],
                        "yahoo_player_id": player_id,
                        "first_submitted_name": first_submission_by_id[player_id],
                        "action": "Deduplicated; retained the first resolved identity.",
                    }
                )
            else:
                first_submission_by_id[player_id] = name
                confirmed_ids.add(player_id)
        else:
            category = {
                "ambiguous": "ambiguous_player_identity",
                "season_ineligible": "season_ineligible_player",
                "unresolved": "unresolved_player_name",
            }[result["status"]]
            exceptions.append(
                {
                    "review_id": review_id,
                    "season": season,
                    "category": category,
                    "submitted_name": name,
                    "detail": result["status"],
                    "candidate_identities": result["candidate_identities"],
                    "blocking": True,
                }
            )
    return confirmed_ids, exceptions, duplicate_audit


def _resolve_uncertain_submissions(
    names: list[str],
    season: int,
    review_id: str,
    eligible_index: dict[tuple[int, str], list[dict[str, Any]]],
    broad_index: dict[str, list[dict[str, Any]]],
) -> tuple[set[str], list[dict[str, Any]]]:
    uncertain_ids: set[str] = set()
    entries = []
    for name in names:
        result = _resolve_name(name, season, eligible_index, broad_index)
        if result["status"] == "resolved":
            uncertain_ids.add(result["identity"]["player_id"])
        entries.append(
            {
                "review_id": review_id,
                "season": season,
                "uncertain_reference": name,
                "resolution_status": result["status"],
                "candidate_identities": (
                    [result["identity"]]
                    if result["status"] == "resolved"
                    else result["candidate_identities"]
                ),
            }
        )
    return uncertain_ids, entries


def _load_source_index(
    metadata: dict[str, Any],
) -> tuple[dict[tuple[int, str, str], dict[str, Any]], pd.DataFrame, pd.DataFrame, dict[str, str]]:
    reddit_paths, yahoo_paths = _development_files(_load_metadata())
    hashes = _verify_development_input_hashes(metadata, reddit_paths, yahoo_paths)
    original_rows, _ = _load_posts(reddit_paths)
    source_index = {row["key"]: row for row in original_rows}
    eligible, broad = _load_yahoo(yahoo_paths)
    return source_index, eligible, broad, hashes


def _read_review_sheet(wb: Any) -> tuple[list[str], list[tuple[int, dict[str, Any]]]]:
    if wb.sheetnames != [
        "Instructions",
        "Progress",
        "Fresh Review",
        "Player Reference",
    ]:
        raise FreshValidationError("Fresh validation workbook has unexpected worksheets.")
    return _read_records(wb["Fresh Review"])


def validate_completed_workbook(
    workbook_path: Path,
    output_dir: Path | None = None,
) -> dict[str, Any]:
    workbook_path = Path(workbook_path).resolve()
    output_dir = Path(output_dir or workbook_path.parent).resolve()
    metadata_path = output_dir / "Fresh_Validation_Private_Sampling_Metadata.json"
    if not workbook_path.is_file() or not metadata_path.is_file():
        raise FreshValidationError("Completed workbook or private sampling metadata is missing.")
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    _verify_frozen_inputs(metadata, output_dir)
    _validate_private_sampling(metadata)
    frozen_manifest = metadata["sample_manifest"]
    if len(frozen_manifest) != 100:
        raise FreshValidationError("Private sampling metadata does not contain 100 records.")
    source_index, yahoo_eligible, yahoo_broad, current_hashes = _load_source_index(
        _load_metadata()
    )
    for relative, expected in metadata["frozen_input_sha256"]["source_data"].items():
        if current_hashes.get(relative) != expected:
            raise FreshValidationError(f"Source input changed since sample freeze: {relative}.")
    eligible_index, broad_index = _eligible_identity_indexes(
        yahoo_eligible,
        yahoo_broad,
    )

    wb = load_workbook(workbook_path, read_only=False, data_only=False)
    try:
        headers, records = _read_review_sheet(wb)
        if headers != metadata["workbook_headers"]:
            raise FreshValidationError("Fresh Review columns changed after sample freeze.")
        expected_ids = [str(row["review_id"]) for row in frozen_manifest]
        actual_ids = [
            str(record.get("Review ID") or "").strip()
            for _, record in records
            if any(value not in (None, "") for value in record.values())
        ]
        if len(records) != 100 or len(set(actual_ids)) != 100:
            raise FreshValidationError("Completed workbook must contain 100 unique review rows.")
        if set(actual_ids) != set(expected_ids):
            raise FreshValidationError("Workbook review IDs differ from the frozen sample.")
        reference_headers, reference_records = _read_records(wb["Player Reference"])
        if reference_headers != [
            "Season",
            "Player name",
            "Position",
            "Yahoo player ID",
        ]:
            raise FreshValidationError("Player Reference columns changed.")
        expected_reference = {
            (
                int(row["season"]),
                str(row["name"]).strip(),
                str(row["position"]).strip().upper(),
                evaluation._identifier(row["player_id"]),
            )
            for _, row in yahoo_eligible.iterrows()
        }
        actual_reference = {
            (
                int(record["Season"]),
                str(record["Player name"]),
                str(record["Position"]),
                evaluation._identifier(record["Yahoo player ID"]),
            )
            for _, record in reference_records
        }
        if (
            len(reference_records) != len(expected_reference)
            or actual_reference != expected_reference
        ):
            raise FreshValidationError(
                "Season-specific Player Reference differs from eligible Yahoo identities."
            )

        source_columns = metadata["workbook_source_columns"]
        record_by_id = {
            str(record.get("Review ID") or "").strip(): (row_number, record)
            for row_number, record in records
        }
        manifest_by_id = {
            str(row["review_id"]): row for row in frozen_manifest
        }
        exceptions: list[dict[str, Any]] = []
        duplicate_audit: list[dict[str, Any]] = []
        uncertain_entries: list[dict[str, Any]] = []
        resolved_by_review: dict[str, dict[str, Any]] = {}
        status_counts: Counter[str] = Counter()
        complete_no_players = 0
        blocking_count = 0

        for review_id in expected_ids:
            excel_row, record = record_by_id[review_id]
            frozen = manifest_by_id[review_id]
            key = _key(frozen["season"], frozen["subreddit"], frozen["reddit_post_id"])
            source = source_index.get(key)
            if source is None:
                raise FreshValidationError(f"Frozen sample source no longer exists: {review_id}.")
            title = _join_chunks(record, source_columns["title"])
            body = _join_chunks(record, source_columns["body"])
            expected_fingerprint = {
                "source_text_sha256": frozen["source_text_sha256"],
                "source_metadata_sha256": frozen["source_metadata_sha256"],
            }
            source_fingerprint = _source_fingerprint(source)
            if title != source["title"] or body != source["body"]:
                raise FreshValidationError(f"Source title/body changed for {review_id}.")
            if source_fingerprint != expected_fingerprint:
                raise FreshValidationError(f"Frozen source hash mismatch for {review_id}.")
            static_expected = {
                "Season": int(frozen["season"]),
                "Subreddit": frozen["subreddit"],
                "Reddit post ID": frozen["reddit_post_id"],
                "Original timestamp (UTC)": source["created_utc"],
                "Body-availability status": frozen["body_status"],
            }
            for field, expected_value in static_expected.items():
                actual = record.get(field)
                if field == "Season":
                    valid = actual == expected_value
                else:
                    valid = ("" if actual is None else str(actual)) == str(expected_value)
                if not valid:
                    raise FreshValidationError(
                        f"Protected workbook field {field!r} changed for {review_id}."
                    )

            status = "" if record.get("Review status") is None else str(record["Review status"]).strip()
            conclusion = "" if record.get("Reviewer conclusion") is None else str(record["Reviewer conclusion"]).strip()
            confirmed_submissions = _split_player_names(record.get("Confirmed player names"))
            uncertain_submissions = _split_player_names(record.get("Uncertain player references"))
            status_counts[status or "(blank)"] += 1
            confirmed_ids, name_exceptions, duplicate_records = (
                _resolve_confirmed_submissions(
                    confirmed_submissions,
                    int(frozen["season"]),
                    review_id,
                    eligible_index,
                    broad_index,
                )
            )
            exceptions.extend(name_exceptions)
            duplicate_audit.extend(duplicate_records)
            blocking_count += len(name_exceptions)

            if status != "Complete":
                blocking_count += 1
                exceptions.append(
                    {
                        "review_id": review_id,
                        "season": frozen["season"],
                        "category": "review_not_complete",
                        "submitted_name": "",
                        "detail": f"Review status is {status or '(blank)'!r}.",
                        "blocking": True,
                    }
                )
            if status == "Complete" and conclusion not in CONCLUSIONS:
                blocking_count += 1
                exceptions.append(
                    {
                        "review_id": review_id,
                        "season": frozen["season"],
                        "category": "missing_or_invalid_conclusion",
                        "submitted_name": "",
                        "detail": f"Completed review has invalid conclusion {conclusion!r}.",
                        "blocking": True,
                    }
                )

            uncertain_ids, review_uncertainties = _resolve_uncertain_submissions(
                uncertain_submissions,
                int(frozen["season"]),
                review_id,
                eligible_index,
                broad_index,
            )
            uncertain_entries.extend(review_uncertainties)
            uncertain_ids -= confirmed_ids

            if conclusion == "No eligible players mentioned":
                if confirmed_submissions or uncertain_submissions:
                    blocking_count += 1
                    exceptions.append(
                        {
                            "review_id": review_id,
                            "season": frozen["season"],
                            "category": "contradictory_reviewer_conclusion",
                            "submitted_name": "",
                            "detail": "No-player conclusion conflicts with confirmed or uncertain entries.",
                            "blocking": True,
                        }
                    )
                elif _is_explicit_completed_negative(
                    status,
                    conclusion,
                    confirmed_submissions,
                    uncertain_submissions,
                ):
                    complete_no_players += 1
            elif conclusion == "Uncertain player reference(s) only":
                if confirmed_submissions or not uncertain_submissions:
                    blocking_count += 1
                    exceptions.append(
                        {
                            "review_id": review_id,
                            "season": frozen["season"],
                            "category": "contradictory_reviewer_conclusion",
                            "submitted_name": "",
                            "detail": "Uncertain-only conclusion requires uncertain entries and no confirmed entries.",
                            "blocking": True,
                        }
                    )
            elif conclusion == "Eligible player(s) identified":
                if not confirmed_submissions:
                    blocking_count += 1
                    exceptions.append(
                        {
                            "review_id": review_id,
                            "season": frozen["season"],
                            "category": "contradictory_reviewer_conclusion",
                            "submitted_name": "",
                            "detail": "Player-identified conclusion requires at least one confirmed name.",
                            "blocking": True,
                        }
                    )
                if status == "Complete" and not confirmed_ids:
                    blocking_count += 1
                    exceptions.append(
                        {
                            "review_id": review_id,
                            "season": frozen["season"],
                            "category": "no_resolved_confirmed_identity",
                            "submitted_name": "",
                            "detail": "No confirmed entry resolved to an eligible player-season.",
                            "blocking": True,
                        }
                    )
            elif conclusion == "Unable to complete" and status == "Complete":
                blocking_count += 1
                exceptions.append(
                    {
                        "review_id": review_id,
                        "season": frozen["season"],
                        "category": "contradictory_reviewer_conclusion",
                        "submitted_name": "",
                        "detail": "A review marked Complete cannot conclude Unable to complete.",
                        "blocking": True,
                    }
                )

            resolved_by_review[review_id] = {
                "season": int(frozen["season"]),
                "review_status": status,
                "reviewer_conclusion": conclusion,
                "confirmed_player_ids": sorted(confirmed_ids),
                "uncertain_player_ids": sorted(uncertain_ids),
                "confirmed_submissions": confirmed_submissions,
            }

    finally:
        wb.close()

    frozen_prediction_path = output_dir / "Fresh_Validation_Private_Phase3_Prediction_Evidence.json"
    prediction_payload = json.loads(frozen_prediction_path.read_text(encoding="utf-8"))
    if set(record["review_id"] for record in prediction_payload["records"]) != set(expected_ids):
        raise FreshValidationError("Private prediction evidence does not match the sample.")
    validation_payload = {
        "artifact_version": 1,
        "workbook_sha256": _sha256(workbook_path),
        "validated_at_utc": datetime.now(timezone.utc).isoformat(),
        "input_source_hashes": current_hashes,
        "review_count": len(expected_ids),
        "status_counts": dict(status_counts),
        "complete_with_no_eligible_players": complete_no_players,
        "blocking_exception_count": blocking_count,
        "ready_to_freeze": blocking_count == 0,
        "resolved_reviews": resolved_by_review,
        "uncertain_reference_entries": uncertain_entries,
        "exceptions": exceptions,
        "duplicate_confirmed_identity_audit": duplicate_audit,
        "annotation_method": metadata["annotation_method"],
    }
    if output_dir == workbook_path.parent:
        validation_json = output_dir / "Fresh_Validation_Annotation_Validation.json"
        exception_workbook = output_dir / "Fresh_Validation_Annotation_Exceptions.xlsx"
        _write_json(validation_json, validation_payload)
        _write_validation_workbook(
            exception_workbook,
            validation_payload,
        )
        validation_payload["validation_json_path"] = str(validation_json)
        validation_payload["exception_workbook_path"] = str(exception_workbook)
    return validation_payload


def _write_validation_workbook(path: Path, validation: dict[str, Any]) -> None:
    wb = Workbook()
    summary = wb.active
    summary.title = "Validation Summary"
    _set_header(summary, ["Check", "Result"])
    rows = [
        ("Review count", validation["review_count"]),
        ("Status counts", json.dumps(validation["status_counts"], ensure_ascii=False)),
        ("Completed with no eligible players", validation["complete_with_no_eligible_players"]),
        ("Blocking exceptions", validation["blocking_exception_count"]),
        ("Ready to freeze", validation["ready_to_freeze"]),
    ]
    for row_number, (key, value) in enumerate(rows, 2):
        summary.cell(row_number, 1, key)
        summary.cell(row_number, 2, value)
    _write_report_sheet(
        wb,
        "Exceptions",
        validation["exceptions"],
    )
    _write_report_sheet(
        wb,
        "Uncertain References",
        validation["uncertain_reference_entries"],
    )
    _write_report_sheet(
        wb,
        "Deduplicated Entries",
        validation["duplicate_confirmed_identity_audit"],
    )
    wb.save(path)
    wb.close()


def _write_report_sheet(wb: Any, name: str, records: list[dict[str, Any]]) -> None:
    ws = wb.create_sheet(name)
    if not records:
        _set_header(ws, ["Status"])
        ws.cell(2, 1, "No records.")
        return
    headers = list(records[0])
    _set_header(ws, headers)
    for row_number, record in enumerate(records, 2):
        for column, header in enumerate(headers, 1):
            value = record.get(header)
            if isinstance(value, (dict, list, tuple, set)):
                value = json.dumps(value, ensure_ascii=False)
            _write_literal(ws.cell(row_number, column), value)
            ws.cell(row_number, column).alignment = Alignment(
                wrap_text=True,
                vertical="top",
            )
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    for cells in ws.columns:
        ws.column_dimensions[cells[0].column_letter].width = 34


def freeze_annotations(workbook_path: Path, output_dir: Path | None = None) -> Path:
    workbook_path = Path(workbook_path).resolve()
    output_dir = Path(output_dir or workbook_path.parent).resolve()
    validation = validate_completed_workbook(workbook_path, output_dir)
    if validation["blocking_exception_count"] != 0:
        raise FreshValidationError(
            "Annotations cannot be frozen until all reviews are complete and blocking exceptions are resolved."
        )
    freeze_path = output_dir / "Fresh_Validation_Annotation_Freeze.json"
    if freeze_path.exists():
        raise FreshValidationError(
            "An annotation freeze already exists; preserve it and create a new output version."
        )
    _write_json(
        freeze_path,
        {
            "status": "Human annotation workbook frozen for evaluation.",
            "workbook_path": str(workbook_path),
            "workbook_sha256": _sha256(workbook_path),
            "validation_sha256": _sha256(
                output_dir / "Fresh_Validation_Annotation_Validation.json"
            ),
            "frozen_at_utc": datetime.now(timezone.utc).isoformat(),
            "annotation_method": validation["annotation_method"],
            "human_review_count": validation["review_count"],
            "complete_with_no_eligible_players": validation[
                "complete_with_no_eligible_players"
            ],
        },
    )
    return freeze_path


def evaluate_frozen_annotations(
    workbook_path: Path,
    output_dir: Path | None = None,
) -> dict[str, Any]:
    workbook_path = Path(workbook_path).resolve()
    output_dir = Path(output_dir or workbook_path.parent).resolve()
    freeze_path = output_dir / "Fresh_Validation_Annotation_Freeze.json"
    validation_path = output_dir / "Fresh_Validation_Annotation_Validation.json"
    if not freeze_path.is_file() or not validation_path.is_file():
        raise FreshValidationError(
            "Freeze and validation records are required before evaluation."
        )
    freeze = json.loads(freeze_path.read_text(encoding="utf-8"))
    if _sha256(workbook_path) != freeze.get("workbook_sha256"):
        raise FreshValidationError("Frozen annotation workbook hash changed.")
    if _sha256(validation_path) != freeze.get("validation_sha256"):
        raise FreshValidationError("Validation record changed after the annotation freeze.")
    validation = json.loads(validation_path.read_text(encoding="utf-8"))
    if not validation.get("ready_to_freeze") or validation.get("blocking_exception_count") != 0:
        raise FreshValidationError("Frozen annotations have unresolved validation issues.")
    metadata = json.loads(
        (output_dir / "Fresh_Validation_Private_Sampling_Metadata.json").read_text(
            encoding="utf-8"
        )
    )
    _verify_frozen_inputs(metadata, output_dir)
    _validate_private_sampling(metadata)
    if validation.get("workbook_sha256") != freeze.get("workbook_sha256"):
        raise FreshValidationError("Validation and annotation freeze refer to different workbooks.")
    predictions = json.loads(
        (
            output_dir
            / "Fresh_Validation_Private_Phase3_Prediction_Evidence.json"
        ).read_text(encoding="utf-8")
    )
    prediction_by_id = {
        row["review_id"]: row for row in predictions["records"]
    }
    if set(prediction_by_id) != {
        row["review_id"] for row in metadata["sample_manifest"]
    }:
        raise FreshValidationError("Frozen predictions do not match the sample manifest.")
    resolved = validation["resolved_reviews"]
    posts = []
    pair_errors = []
    for manifest in metadata["sample_manifest"]:
        review_id = manifest["review_id"]
        prediction = prediction_by_id[review_id]
        labels = resolved[review_id]
        predicted_ids = set(map(str, prediction["predicted_yahoo_player_ids"]))
        confirmed_ids = set(map(str, labels["confirmed_player_ids"]))
        uncertain_ids = set(map(str, labels["uncertain_player_ids"])) - confirmed_ids
        counts = evaluation.calculate_pair_counts(
            predicted_ids,
            confirmed_ids,
            uncertain_ids,
        )
        post = {
            "review_id": review_id,
            "season": int(manifest["season"]),
            "sample_stratum": manifest["sampling_stratum"],
            "design_weight": float(manifest["design_weight"]),
            "predicted_ids": predicted_ids,
            "confirmed_ids": confirmed_ids,
            "uncertain_ids": uncertain_ids,
            **counts,
        }
        posts.append(post)
        evidence_by_id: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for evidence in prediction["accepted_matching_evidence"]:
            evidence_by_id[str(evidence["yahoo_player_id"])].append(evidence)
        for error_type, player_ids in (
            ("false_positive", counts["fp_ids"]),
            ("false_negative", counts["fn_ids"]),
            ("unresolved_prediction", counts["unresolved_predicted_ids"]),
        ):
            for player_id in sorted(player_ids):
                pair_errors.append(
                    {
                        "review_id": review_id,
                        "season": manifest["season"],
                        "sampling_stratum": manifest["sampling_stratum"],
                        "design_weight": manifest["design_weight"],
                        "error_type": error_type,
                        "yahoo_player_id": player_id,
                        "matching_evidence": evidence_by_id.get(player_id, []),
                        "uncertain_reference_ids": sorted(uncertain_ids),
                    }
                )

    def summarize(group_posts: list[dict[str, Any]]) -> dict[str, Any]:
        result = evaluation.summarize_posts(group_posts)
        return {
            key: result[key]
            for key in (
                "posts",
                "tp",
                "fp",
                "fn",
                "unresolved_predicted_pairs",
                "precision",
                "recall",
                "f1",
                "weighted_tp",
                "weighted_fp",
                "weighted_fn",
                "weighted_unresolved_predicted_pairs",
                "weighted_precision_recall_f1",
            )
        }

    group_results = []
    for field in ("season", "sample_stratum"):
        grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for post in posts:
            grouped[str(post[field])].append(post)
        for label, group_posts in sorted(grouped.items()):
            group_results.append(
                {"grouping": field, "group": label, **summarize(group_posts)}
            )
    uncertainty_posts = []
    for post in posts:
        alternate_confirmed = post["confirmed_ids"] | post["uncertain_ids"]
        counts = evaluation.calculate_pair_counts(
            post["predicted_ids"],
            alternate_confirmed,
            set(),
        )
        uncertainty_posts.append({**post, **counts})
    metrics = {
        "artifact_version": 1,
        "status": "Fresh independent development-sample validation; distinct from the 250-post development diagnostics.",
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "annotation_workbook_sha256": freeze["workbook_sha256"],
        "annotation_method": freeze["annotation_method"],
        "sample_size": len(posts),
        "primary_truth": "Confirmed annotations only; uniquely resolved uncertain references are withheld from primary truth.",
        "overall": summarize(posts),
        "by_season_and_original_baseline_stratum": group_results,
        "stratified_post_level_bootstrap": {
            "method": "Percentile bootstrap, resampling posts with replacement within each original season × frozen-baseline stratum and applying N_h/n_h post weights.",
            "replicates": BOOTSTRAP_REPLICATES,
            "random_state": BOOTSTRAP_RANDOM_STATE,
            "overall": evaluation.stratified_post_bootstrap(
                posts,
                n_bootstrap=BOOTSTRAP_REPLICATES,
                random_state=BOOTSTRAP_RANDOM_STATE,
            ),
        },
        "uncertainty_sensitivity": {
            "scenario": "Promote uniquely resolved uncertain references to confirmed only for sensitivity; ambiguous and unresolved uncertain text remains excluded.",
            "promoted_unique_uncertain_ids": sum(
                len(post["uncertain_ids"]) for post in posts
            ),
            "overall": summarize(uncertainty_posts),
            "stratified_post_level_bootstrap": evaluation.stratified_post_bootstrap(
                uncertainty_posts,
                n_bootstrap=BOOTSTRAP_REPLICATES,
                random_state=BOOTSTRAP_RANDOM_STATE,
            ),
        },
        "limitations": [
            "The sample contains 100 posts, with equal allocation across four strata; estimates require design weights.",
            "Confidence intervals are approximate post-level percentile bootstrap intervals.",
            "Only the 2023–2024 development corpus is represented.",
            "Annotations are from one human reviewer with AI assistance, not independent human-only ground truth.",
        ],
    }
    metrics_path = output_dir / "Fresh_Validation_Evaluation_Metrics.json"
    errors_path = output_dir / "Fresh_Validation_Pair_Error_Records.json"
    _write_json(metrics_path, metrics)
    _write_json(
        errors_path,
        {
            "artifact_version": 1,
            "annotation_workbook_sha256": freeze["workbook_sha256"],
            "records": pair_errors,
        },
    )
    return {"metrics": metrics_path, "pair_errors": errors_path, "metrics_payload": metrics}


def _verify_generated_workbook(
    workbook_path: Path,
    sample: list[dict[str, Any]],
    header_map: dict[str, list[str]],
    headers: list[str],
) -> None:
    wb = load_workbook(workbook_path, read_only=False, data_only=False)
    try:
        if wb.sheetnames != [
            "Instructions",
            "Progress",
            "Fresh Review",
            "Player Reference",
        ]:
            raise FreshValidationError("Generated workbook has unexpected worksheet names.")
        if any(ws.sheet_state != "visible" for ws in wb.worksheets):
            raise FreshValidationError("Generated workbook contains a hidden worksheet.")
        review = wb["Fresh Review"]
        if [cell.value for cell in review[1]] != headers:
            raise FreshValidationError("Generated Fresh Review headers do not match configuration.")
        records = list(review.iter_rows(min_row=2, max_col=len(headers), values_only=True))
        if len(records) != 100:
            raise FreshValidationError("Generated workbook does not contain 100 review rows.")
        status_index = headers.index("Review status")
        conclusion_index = headers.index("Reviewer conclusion")
        confirmed_index = headers.index("Confirmed player names")
        uncertain_index = headers.index("Uncertain player references")
        notes_index = headers.index("Reviewer notes")
        if any(
            row[status_index] != "Not started"
            or any(row[index] not in (None, "") for index in (
                conclusion_index,
                confirmed_index,
                uncertain_index,
                notes_index,
            ))
            for row in records
        ):
            raise FreshValidationError("Generated annotation fields are not initially blank.")
        by_id = {row["review_id"]: row for row in sample}
        header_index = {header: index for index, header in enumerate(headers)}
        for values in records:
            review_id = values[header_index["Review ID"]]
            source = by_id[review_id]
            if _join_chunks(
                dict(zip(headers, values)),
                header_map["title"],
            ) != source["title"]:
                raise FreshValidationError(f"Title did not round-trip for {review_id}.")
            if _join_chunks(
                dict(zip(headers, values)),
                header_map["body"],
            ) != source["body"]:
                raise FreshValidationError(f"Body did not round-trip for {review_id}.")
        forbidden_headers = (
            "prediction",
            "predicted",
            "algorithm match",
            "sampling stratum",
            "matching confidence",
        )
        lower_headers = [header.casefold() for header in headers]
        if any(term in header for term in forbidden_headers for header in lower_headers):
            raise FreshValidationError("Generated review sheet exposes a prohibited field.")
        if review.freeze_panes != "A2" or review.auto_filter.ref is None:
            raise FreshValidationError("Review sheet is missing frozen headers or filters.")
        if len(review.data_validations.dataValidation) < 2:
            raise FreshValidationError("Review sheet is missing status/conclusion dropdowns.")
    finally:
        wb.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("generate", help="Reproduce strata and generate the blind workbook.")
    validate_parser = subparsers.add_parser(
        "validate",
        help="Validate a completed workbook and create an exception report; no metrics are computed.",
    )
    validate_parser.add_argument("--workbook", type=Path, required=True)
    validate_parser.add_argument("--output-dir", type=Path)
    freeze_parser = subparsers.add_parser(
        "freeze",
        help="Validate and freeze completed human annotations for later evaluation.",
    )
    freeze_parser.add_argument("--workbook", type=Path, required=True)
    freeze_parser.add_argument("--output-dir", type=Path)
    evaluate_parser = subparsers.add_parser(
        "evaluate",
        help="Evaluate only an unchanged, validated annotation freeze.",
    )
    evaluate_parser.add_argument("--workbook", type=Path, required=True)
    evaluate_parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    if args.command == "generate":
        result = generate_fresh_sample()
        print(f"Output directory: {result['output_dir']}")
        for key in ("workbook", "private_metadata", "predictions", "configuration", "reproducibility"):
            print(f"{key}: {result[key]}")
        print(f"Sample records: {result['sample_count']}")
        for row in result["strata"]:
            print(
                f"{row['season']} {row['stratum']}: N={row['remaining_population_size']}, "
                f"n={row['sample_size']}, pi={row['inclusion_probability']:.8f}, "
                f"weight={row['design_weight']:.2f}"
            )
    elif args.command == "validate":
        result = validate_completed_workbook(args.workbook, args.output_dir)
        print(json.dumps(result, indent=2, ensure_ascii=False))
    elif args.command == "freeze":
        print(f"Frozen annotation record: {freeze_annotations(args.workbook, args.output_dir)}")
    else:
        result = evaluate_frozen_annotations(args.workbook, args.output_dir)
        print(f"Metrics: {result['metrics']}")
        print(f"Pair errors: {result['pair_errors']}")


if __name__ == "__main__":
    main()
