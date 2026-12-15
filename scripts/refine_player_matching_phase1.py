"""Evaluate a boundary-corrected candidate without changing Notebook 05."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import re
import subprocess
import sys
import unicodedata
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

if __package__:
    from . import evaluate_player_matching as evaluation
else:
    import evaluate_player_matching as evaluation


ROOT = Path(__file__).resolve().parents[1]
DEVELOPMENT_SEASONS = (2023, 2024)
OUTPUT_BASE = ROOT / "data" / "manual_validation" / "player_matching_refinement_phase1_v1"
BASELINE_STATE_NAME = "Phase1_Baseline_State.json"
V3_METRICS = (
    ROOT
    / "data"
    / "manual_validation"
    / "player_matching_evaluation_v3"
    / "Player_Matching_Evaluation_Metrics.json"
)
V3_ERRORS = (
    ROOT
    / "data"
    / "manual_validation"
    / "player_matching_evaluation_v3"
    / "Player_Matching_Evaluation_Error_Records.csv"
)
SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "v"}
APOSTROPHES = {"'", "’", "‘", "‛"}
INITIALS_PATTERN = re.compile(r"(?<!\w)(?:[^\W\d_]\s*\.){2,3}", re.UNICODE)
VERIFIED_EXTRA_BOUNDARY_PAIRS = {
    ("R-2024-DynastyFF-1doczzu", "32704"),
    ("R-2023-DynastyFF-16ac52z", "30197"),
    ("R-2023-DynastyFF-16ac52z", "31868"),
    ("R-2023-DynastyFF-16ac52z", "32704"),
}
ANNOTATION_RECOMMENDATIONS = [
    {
        "worksheet": "Targeted Review",
        "original_row": 39,
        "review_id": "T-2024-DynastyFF-1ex5f7p",
        "recommendation": "Add Justin Fields as a confirmed selection after reviewer approval.",
        "evidence": "What makes him different than Justin Fields?",
        "status": "Recommendation only; annotation unchanged.",
    },
    {
        "worksheet": "Random Review",
        "original_row": 164,
        "review_id": "R-2023-fantasyfootball-161ge81",
        "recommendation": (
            "Ask the reviewer to adjudicate the unsupported A.J. Brown selection. "
            "Preserve the uncertainty note 'Bijam' and review David Njoku against the "
            "visible misspelling 'Nojoku'; do not resolve either automatically."
        ),
        "evidence": "I get bijam an Nojoku do I accept ? (body unavailable)",
        "status": "Recommendation only; annotation and uncertainty unchanged.",
    },
]


class RefinementError(RuntimeError):
    """Raised when a required baseline or candidate validation fails."""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _load_baseline_state(path: Path) -> dict[str, Any]:
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise RefinementError(f"Could not load baseline state {path}: {error}") from error
    if state.get("captured_before_phase1_changes") is not True:
        raise RefinementError("Baseline state was not captured before Phase 1 changes.")
    return state


def _verify_preserved_hashes(state: dict[str, Any]) -> dict[str, str]:
    observed = {}
    for relative_path, expected in state["preserved_input_sha256"].items():
        path = ROOT / relative_path
        if not path.is_file():
            raise RefinementError(f"Preserved baseline file is missing: {relative_path}.")
        observed[relative_path] = _sha256(path)
        if observed[relative_path] != expected:
            raise RefinementError(
                f"Preserved baseline hash changed for {relative_path}: "
                f"{observed[relative_path]} != {expected}."
            )
    return observed


def _is_word_character(character: str) -> bool:
    return bool(character) and character.isalnum()


def _initials_punctuation_positions(text: str) -> set[int]:
    positions: set[int] = set()
    for match in INITIALS_PATTERN.finditer(text):
        for index in range(match.start(), match.end()):
            if text[index] == "." or text[index].isspace():
                positions.add(index)
    return positions


def _is_internal_apostrophe(text: str, index: int) -> bool:
    previous = text[index - 1] if index else ""
    following = text[index + 1] if index + 1 < len(text) else ""
    return _is_word_character(previous) and _is_word_character(following)


def _is_possessive_apostrophe(text: str, index: int) -> bool:
    previous = text[index - 1] if index else ""
    following = text[index + 1] if index + 1 < len(text) else ""
    after_following = text[index + 2] if index + 2 < len(text) else ""
    if not _is_word_character(previous):
        return False
    if not following:
        return True
    if following.casefold() == "s" and not _is_word_character(after_following):
        return True
    return not _is_word_character(following)


def normalize_with_mapping(
    text: Any,
    possessive_apostrophes_as_boundaries: bool = False,
) -> tuple[str, list[int], list[int]]:
    """Normalize text while mapping each emitted character back to its source span."""
    original = "" if text is None else str(text)
    omitted_initial_positions = _initials_punctuation_positions(original)
    normalized: list[str] = []
    starts: list[int] = []
    ends: list[int] = []

    def add_separator(index: int) -> None:
        if normalized and normalized[-1] != " ":
            normalized.append(" ")
            starts.append(index)
            ends.append(index + 1)

    def add_character(value: str, index: int) -> None:
        for normalized_character in value.casefold():
            if normalized_character.isalnum():
                normalized.append(normalized_character)
                starts.append(index)
                ends.append(index + 1)
            else:
                add_separator(index)

    for index, character in enumerate(original):
        if index in omitted_initial_positions:
            continue
        if character in APOSTROPHES:
            if (
                possessive_apostrophes_as_boundaries
                and _is_possessive_apostrophe(original, index)
            ):
                add_separator(index)
            elif not _is_internal_apostrophe(original, index):
                add_separator(index)
            continue
        if character.isspace():
            add_separator(index)
            continue

        decomposed = unicodedata.normalize("NFKD", character)
        emitted = False
        for decomposed_character in decomposed:
            if unicodedata.category(decomposed_character).startswith("M"):
                continue
            folded = decomposed_character.casefold()
            for folded_character in folded:
                if folded_character.isalnum():
                    add_character(folded_character, index)
                    emitted = True
                elif folded_character.isspace():
                    add_separator(index)
        if not emitted and not unicodedata.category(character).startswith("M"):
            add_separator(index)

    while normalized and normalized[-1] == " ":
        normalized.pop()
        starts.pop()
        ends.pop()
    return "".join(normalized), starts, ends


def normalize_identity(value: Any) -> str:
    """Use the same token rules for reference identities and source text."""
    return normalize_with_mapping(value)[0]


def remove_suffix(normalized_name: str) -> str:
    tokens = normalized_name.split()
    if tokens and tokens[-1] in SUFFIXES:
        return " ".join(tokens[:-1])
    return normalized_name


def normalize_variants(player_name: str) -> list[str]:
    """Return only the full-name and suffix/initial variants used by Notebook 05."""
    base = normalize_identity(player_name)
    no_suffix = remove_suffix(base)
    variants = {base, no_suffix}
    tokens = no_suffix.split()
    if len(tokens) >= 2 and "." in player_name:
        dotted_initials = re.findall(r"(?<![A-Za-z])([A-Za-z])\.", player_name)
        if dotted_initials:
            compact_initials = "".join(dotted_initials).casefold()
            variants.add(normalize_identity(compact_initials + " " + tokens[-1]))
        else:
            compact_initials = "".join(
                token[0] for token in player_name.split()[:2] if token
            )
            if len(compact_initials) == 2:
                variants.add(
                    normalize_identity(compact_initials + " " + tokens[-1])
                )
    return sorted(variant for variant in variants if variant)


def resolve_overlaps(matches: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Retain the baseline tier priority and suppress conflicting overlaps."""
    tier_priority = {
        "exact_full_name": 3,
        "normalized_full_name": 2,
        "normalized_full_name_no_suffix": 1,
    }
    ordered = sorted(
        matches,
        key=lambda item: (
            item["start"],
            item["end"] - item["start"],
            -tier_priority.get(item["tier"], 0),
        ),
    )
    accepted: list[dict[str, Any]] = []
    ambiguous: list[dict[str, Any]] = []
    for candidate in ordered:
        overlapping = [
            kept
            for kept in accepted
            if candidate["start"] < kept["end"]
            and kept["start"] < candidate["end"]
        ]
        if not overlapping:
            accepted.append(candidate)
            continue

        identities = {
            (item["identity"]["season"], item["identity"]["player_id"])
            for item in overlapping
        }
        identities.add(
            (candidate["identity"]["season"], candidate["identity"]["player_id"])
        )
        if len(identities) > 1:
            evidence = overlapping + [candidate]
            ambiguous.append(
                {
                    "start": min(item["start"] for item in evidence),
                    "end": max(item["end"] for item in evidence),
                    "candidate_ids": sorted(identities),
                    "evidence": evidence,
                }
            )
            for item in overlapping:
                if item in accepted:
                    accepted.remove(item)
            continue

        strongest = max(
            overlapping + [candidate],
            key=lambda item: tier_priority.get(item["tier"], 0),
        )
        for item in overlapping:
            if item in accepted:
                accepted.remove(item)
        accepted.append(strongest)

    return sorted(accepted, key=lambda item: (item["start"], item["end"])), ambiguous


def build_season_patterns(
    reference_records: list[dict[str, Any]],
    broad_records: list[dict[str, Any]],
) -> tuple[dict[int, list[dict[str, Any]]], dict[tuple[int, str], set[str]]]:
    """Build eligible match patterns and ambiguity sets from all retrieved Yahoo rows."""
    broad_registry: dict[tuple[int, str], set[str]] = {}
    for row in broad_records:
        season = int(row["season"])
        player_id = str(row["player_id"])
        for variant in normalize_variants(str(row["name"])):
            broad_registry.setdefault((season, variant), set()).add(player_id)

    patterns: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in reference_records:
        season = int(row["season"])
        name = str(row["player_selection"])
        base = normalize_identity(name)
        no_suffix = remove_suffix(base)
        identity = {
            "season": season,
            "player_id": str(row["player_id"]),
            "canonical_name": name,
            "position": str(row["position"]),
        }
        for variant in normalize_variants(name):
            if variant == base:
                tier, method = "exact_full_name", "exact_normalized_full_name"
            elif variant == no_suffix:
                tier, method = (
                    "normalized_full_name_no_suffix",
                    "suffix_removed_full_name",
                )
            else:
                tier, method = "normalized_full_name", "controlled_full_name_variant"
            patterns[season].append(
                {
                    "variant": variant,
                    "regex": re.compile(
                        r"(?<!\w)" + re.escape(variant).replace(r"\ ", r"\s+") + r"(?!\w)",
                        flags=re.UNICODE,
                    ),
                    "method": method,
                    "tier": tier,
                    "identity": identity,
                }
            )
    return dict(patterns), broad_registry


def find_matches(
    original_text: str,
    patterns: list[dict[str, Any]],
    broad_variant_registry: dict[tuple[int, str], set[str]],
    season: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    candidates: list[dict[str, Any]] = []
    ambiguous: list[dict[str, Any]] = []
    for possessive_view in (False, True):
        normalized, starts, ends = normalize_with_mapping(
            original_text,
            possessive_apostrophes_as_boundaries=possessive_view,
        )
        for entry in patterns:
            variant = entry["variant"]
            broad_ids = broad_variant_registry.get((season, variant), set())
            for match in entry["regex"].finditer(normalized):
                start_index = match.start()
                end_index = match.end() - 1
                if start_index >= len(starts) or end_index >= len(ends):
                    continue
                evidence = {
                    "start": starts[start_index],
                    "end": ends[end_index],
                    "matched_text": original_text[
                        starts[start_index] : ends[end_index]
                    ],
                    "method": entry["method"],
                    "tier": entry["tier"],
                    "identity": entry["identity"],
                }
                if len(broad_ids) > 1:
                    ambiguous.append(
                        {
                            "start": evidence["start"],
                            "end": evidence["end"],
                            "candidate_ids": sorted(
                                (season, player_id) for player_id in broad_ids
                            ),
                            "evidence": [evidence],
                        }
                    )
                else:
                    candidates.append(evidence)

    accepted, overlap_ambiguity = resolve_overlaps(candidates)
    deduplicated: dict[tuple[int, int], dict[str, Any]] = {}
    for item in overlap_ambiguity + ambiguous:
        key = (item["start"], item["end"])
        if key not in deduplicated:
            deduplicated[key] = item
        else:
            ids = set(deduplicated[key]["candidate_ids"])
            ids.update(item["candidate_ids"])
            deduplicated[key]["candidate_ids"] = sorted(ids)
    ambiguity = sorted(deduplicated.values(), key=lambda item: (item["start"], item["end"]))
    accepted = [
        item
        for item in accepted
        if not any(
            item["start"] < evidence["end"]
            and evidence["start"] < item["end"]
            for evidence in ambiguity
        )
    ]
    return accepted, ambiguity


def _load_yahoo_records(
    context: dict[str, Any],
    baseline_state: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, str]]:
    expected_source_hashes = context["metadata"].get(
        "current_development_input_sha256", {}
    )
    broad_records: list[dict[str, Any]] = []
    eligible_records: list[dict[str, Any]] = []
    source_hashes: dict[str, str] = {}
    eligible_from_source: dict[tuple[int, str], dict[str, str]] = {}
    raw_counts: dict[int, int] = {}
    eligible_counts: dict[int, int] = {}

    for season in DEVELOPMENT_SEASONS:
        matches = sorted(
            (ROOT / "yahoo_adp_output").glob(f"adp_{season}_*.csv")
        )
        if not matches:
            raise RefinementError(f"Missing Yahoo development input for {season}.")
        path = matches[-1]
        if "2025" in path.name or str(season) not in path.name:
            raise RefinementError(f"Unexpected Yahoo source selected: {path.name}.")
        relative = path.relative_to(ROOT).as_posix()
        source_hash = _sha256(path)
        source_hashes[relative] = source_hash
        expected_hash = expected_source_hashes.get(relative)
        if expected_hash != source_hash:
            raise RefinementError(
                f"Yahoo source hash does not match evaluation metadata: {relative}."
            )
        baseline_hash = baseline_state["preserved_input_sha256"].get(relative)
        if baseline_hash != source_hash:
            raise RefinementError(f"Yahoo source changed since baseline capture: {relative}.")

        frame = pd.read_csv(
            path,
            usecols=[
                "player_id",
                "name",
                "position",
                "da_preseason_average_pick",
            ],
        )
        frame["season"] = season
        raw_counts[season] = len(frame)
        adp = pd.to_numeric(frame["da_preseason_average_pick"], errors="coerce")
        positions = frame["position"].fillna("").astype(str).str.strip().str.upper()
        names = frame["name"].fillna("").astype(str).str.strip()
        eligible_mask = (
            positions.isin({"QB", "RB", "WR", "TE"})
            & adp.notna()
            & adp.map(lambda value: math.isfinite(float(value)) if pd.notna(value) else False)
            & adp.gt(0)
            & names.ne("")
            & frame["player_id"].notna()
        )
        for _, row in frame.iterrows():
            name = "" if pd.isna(row["name"]) else str(row["name"]).strip()
            player_id = evaluation._identifier(row["player_id"])
            if not name or not player_id:
                continue
            position = (
                ""
                if pd.isna(row["position"])
                else str(row["position"]).strip().upper()
            )
            broad_records.append(
                {
                    "season": season,
                    "player_id": player_id,
                    "name": name,
                    "position": position,
                }
            )
        for _, row in frame.loc[eligible_mask].iterrows():
            name = str(row["name"]).strip()
            player_id = evaluation._identifier(row["player_id"])
            position = str(row["position"]).strip().upper()
            key = (season, player_id)
            if key in eligible_from_source:
                raise RefinementError(f"Duplicate eligible Yahoo identity: {key}.")
            eligible_from_source[key] = {"name": name, "position": position}
        eligible_counts[season] = int(eligible_mask.sum())

    workbook_eligible = {
        (int(row["season"]), str(row["player_id"])): {
            "name": str(row["player_selection"]).strip(),
            "position": str(row["position"]).strip().upper(),
        }
        for row in context["reference_by_identity"].values()
    }
    if eligible_from_source != workbook_eligible:
        missing = sorted(set(workbook_eligible) - set(eligible_from_source))
        extra = sorted(set(eligible_from_source) - set(workbook_eligible))
        differences = [
            key
            for key in set(eligible_from_source) & set(workbook_eligible)
            if eligible_from_source[key] != workbook_eligible[key]
        ]
        raise RefinementError(
            "Season-specific Yahoo eligible identities differ from Player Reference: "
            f"missing={missing[:10]}, extra={extra[:10]}, changed={differences[:10]}."
        )
    if raw_counts != {2023: 300, 2024: 300}:
        raise RefinementError(
            f"Unexpected season-specific Yahoo population dimensions: {raw_counts}."
        )
    if len(broad_records) != sum(raw_counts.values()):
        raise RefinementError(
            "The broad Yahoo ambiguity population contains rows without usable names or IDs."
        )
    expected_eligible_counts = {
        season: sum(1 for row in workbook_eligible if row[0] == season)
        for season in DEVELOPMENT_SEASONS
    }
    if eligible_counts != expected_eligible_counts:
        raise RefinementError(
            "Yahoo eligible player counts differ from the season-specific Player Reference: "
            f"{eligible_counts} != {expected_eligible_counts}."
        )

    for row in context["reference_by_identity"].values():
        eligible_records.append(
            {
                "season": int(row["season"]),
                "player_id": str(row["player_id"]),
                "player_selection": str(row["player_selection"]),
                "position": str(row["position"]),
            }
        )
    if len(eligible_records) != 354:
        raise RefinementError(
            f"Expected 354 eligible player-seasons, found {len(eligible_records)}."
        )
    return eligible_records, broad_records, source_hashes


def _candidate_predictions(
    review_rows: list[dict[str, Any]],
    patterns: dict[int, list[dict[str, Any]]],
    broad_registry: dict[tuple[int, str], set[str]],
) -> dict[str, dict[str, Any]]:
    predictions: dict[str, dict[str, Any]] = {}
    for row in review_rows:
        review_id = row["review_id"]
        season = int(row["season"])
        accepted_evidence: list[dict[str, Any]] = []
        ambiguities: list[dict[str, Any]] = []
        for location, text in (("title", row["title"]), ("body", row["body"])):
            if not text:
                continue
            accepted, ambiguous = find_matches(
                text,
                patterns.get(season, []),
                broad_registry,
                season,
            )
            for item in accepted:
                identity = item["identity"]
                accepted_evidence.append(
                    {
                        "yahoo_player_id": identity["player_id"],
                        "canonical_name": identity["canonical_name"],
                        "position": identity["position"],
                        "location": location,
                        "matched_text": item["matched_text"],
                        "matching_method": item["method"],
                        "match_tier": item["tier"],
                        "ambiguity_flag": False,
                        "offset_start": item["start"],
                        "offset_end": item["end"],
                        "surrounding_context": text[
                            max(0, item["start"] - 120) : min(
                                len(text), item["end"] + 120
                            )
                        ],
                    }
                )
            for item in ambiguous:
                ambiguities.append(
                    {
                        "location": location,
                        "offset_start": item["start"],
                        "offset_end": item["end"],
                        "matched_text": text[item["start"] : item["end"]],
                        "candidate_ids": item["candidate_ids"],
                        "surrounding_context": text[
                            max(0, item["start"] - 120) : min(
                                len(text), item["end"] + 120
                            )
                        ],
                    }
                )
        predictions[review_id] = {
            "predicted_ids": {
                str(item["yahoo_player_id"]) for item in accepted_evidence
            },
            "accepted_matching_evidence": accepted_evidence,
            "ambiguity_evidence": ambiguities,
        }
    return predictions


def _candidate_context(
    context: dict[str, Any],
    predictions: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    candidate_context = dict(context)
    candidate_context["review_rows"] = []
    for original in context["review_rows"]:
        row = dict(original)
        prediction = predictions[row["review_id"]]
        row["predicted_ids"] = set(prediction["predicted_ids"])
        row["evidence"] = prediction["accepted_matching_evidence"]
        row["ambiguity_evidence"] = prediction["ambiguity_evidence"]
        candidate_context["review_rows"].append(row)
    return candidate_context


def _verify_v3_baseline(
    baseline_posts: list[dict[str, Any]],
    baseline_metrics: dict[str, Any],
) -> None:
    random_posts = [post for post in baseline_posts if post["sample_type"] == "random"]
    targeted_posts = [
        post for post in baseline_posts if post["sample_type"] == "targeted"
    ]
    random_summary = evaluation.summarize_posts(random_posts)
    targeted_summary = evaluation.summarize_posts(targeted_posts)
    expected_random = baseline_metrics["random_sample"]
    expected_targeted = baseline_metrics["targeted_sample"]["unweighted_overall"]
    checks = [
        (random_summary["tp"], expected_random["unweighted_overall"]["tp"]),
        (random_summary["fp"], expected_random["unweighted_overall"]["fp"]),
        (random_summary["fn"], expected_random["unweighted_overall"]["fn"]),
        (random_summary["weighted_tp"], expected_random["weighted_overall"]["tp"]),
        (random_summary["weighted_fp"], expected_random["weighted_overall"]["fp"]),
        (random_summary["weighted_fn"], expected_random["weighted_overall"]["fn"]),
        (targeted_summary["tp"], expected_targeted["tp"]),
        (targeted_summary["fp"], expected_targeted["fp"]),
        (targeted_summary["fn"], expected_targeted["fn"]),
    ]
    if any(
        not math.isclose(float(actual), float(expected), rel_tol=1e-12, abs_tol=1e-10)
        for actual, expected in checks
    ):
        raise RefinementError("Recomputed frozen baseline metrics do not match v3.")


def _summary(posts: list[dict[str, Any]]) -> dict[str, Any]:
    result = evaluation.summarize_posts(posts)
    return {
        "posts": result["posts"],
        "tp": result["tp"],
        "fp": result["fp"],
        "fn": result["fn"],
        "unresolved_predicted_pairs": result["unresolved_predicted_pairs"],
        "precision": result["precision"],
        "recall": result["recall"],
        "f1": result["f1"],
        "weighted_tp": result["weighted_tp"],
        "weighted_fp": result["weighted_fp"],
        "weighted_fn": result["weighted_fn"],
        "weighted_precision": result["weighted_precision_recall_f1"]["precision"],
        "weighted_recall": result["weighted_precision_recall_f1"]["recall"],
        "weighted_f1": result["weighted_precision_recall_f1"]["f1"],
    }


def _group_comparisons(
    baseline_posts: list[dict[str, Any]],
    candidate_posts: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    rows = []
    groups = [
        ("random", "season", lambda post: str(post["season"])),
        (
            "random",
            "sampling_stratum",
            lambda post: f"{post['season']} {post['sample_stratum']}",
        ),
        ("targeted", "season", lambda post: str(post["season"])),
        (
            "targeted",
            "targeted_category",
            lambda post: f"{post['season']} {post['targeted_category']}",
        ),
    ]
    for sample_type, level, key_func in groups:
        baseline_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        candidate_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for post in baseline_posts:
            if post["sample_type"] == sample_type:
                baseline_groups[key_func(post)].append(post)
        for post in candidate_posts:
            if post["sample_type"] == sample_type:
                candidate_groups[key_func(post)].append(post)
        for label in sorted(baseline_groups):
            rows.append(
                {
                    "sample_type": sample_type,
                    "group_level": level,
                    "group": label,
                    "baseline": _summary(baseline_groups[label]),
                    "candidate": _summary(candidate_groups[label]),
                }
            )
    return rows


def _verified_boundary_pairs() -> set[tuple[str, str]]:
    with V3_ERRORS.open(newline="", encoding="utf-8") as stream:
        records = list(csv.DictReader(stream))
    all_false_negative_pairs = {
        (row["review_id"], evaluation._identifier(row["yahoo_player_id"]))
        for row in records
        if row["error_type"] == "false_negative"
    }
    expected = {
        (row["review_id"], evaluation._identifier(row["yahoo_player_id"]))
        for row in records
        if row["error_type"] == "false_negative"
        and row["potential_error_category"]
        == "full player name appears in available text but was not predicted"
    }
    if len(expected) != 41:
        raise RefinementError(f"Expected 41 diagnosed full-name misses, found {len(expected)}.")
    if not VERIFIED_EXTRA_BOUNDARY_PAIRS.issubset(all_false_negative_pairs):
        raise RefinementError(
            "One or more additional verified boundary cases are absent from v3 false negatives."
        )
    expected.update(VERIFIED_EXTRA_BOUNDARY_PAIRS)
    if len(expected) != 45:
        raise RefinementError(f"Expected 45 verified boundary pairs, found {len(expected)}.")
    return expected


def _evidence_for_pair(
    items: list[dict[str, Any]],
    source_row: dict[str, Any],
) -> tuple[str, str, str]:
    methods = sorted(
        {
            str(item.get("matching_method", ""))
            for item in items
            if item.get("matching_method")
        }
    )
    matched = []
    excerpts = []
    for item in items:
        location = str(item.get("location", ""))
        start = int(item.get("offset_start", 0))
        end = int(item.get("offset_end", 0))
        text = source_row["title"] if location == "title" else source_row["body"]
        if start < 0 or end < start or end > len(text):
            raise RefinementError(
                f"Evidence offset is invalid for {source_row['review_id']}."
            )
        if text[start:end] != item.get("matched_text"):
            raise RefinementError(
                f"Evidence offset does not reproduce original text for {source_row['review_id']}."
            )
        matched.append(
            f"{location}[{start}:{end}]={item.get('matched_text', '')}"
        )
        excerpts.append(
            f"{location}: {text[max(0, start - 100):min(len(text), end + 100)]}"
        )
    return "; ".join(methods), " | ".join(matched), " | ".join(excerpts)


def _boundary_cause(
    source_row: dict[str, Any],
    evidence: dict[str, Any],
) -> str:
    location = str(evidence.get("location", ""))
    text = source_row["title"] if location == "title" else source_row["body"]
    start = int(evidence.get("offset_start", 0))
    end = int(evidence.get("offset_end", 0))
    prefix = text[max(0, start - 4) : start]
    suffix = text[end : min(len(text), end + 8)]
    if re.match(r"[’']s(?:\b|$)", suffix, flags=re.IGNORECASE):
        return "possessive_apostrophe"
    if re.match(r"\|\s*\d", suffix):
        return "markdown_table_pipe_before_numeric_cell"
    if "/" in prefix or "/" in suffix:
        return "slash_delimited_names"
    return "other_punctuation_separator"


def _pair_changes(
    context: dict[str, Any],
    baseline_predictions: dict[str, set[str]],
    candidate_predictions: dict[str, dict[str, Any]],
    verified_boundary_pairs: set[tuple[str, str]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    rows = []
    review_by_id = context["review_by_id"]
    for review_id, row in review_by_id.items():
        baseline_ids = baseline_predictions[review_id]
        candidate_ids = set(candidate_predictions[review_id]["predicted_ids"])
        added = candidate_ids - baseline_ids
        removed = baseline_ids - candidate_ids
        baseline_evidence = row["evidence"]
        candidate_evidence = candidate_predictions[review_id][
            "accepted_matching_evidence"
        ]
        for change, player_ids in (("added", added), ("removed", removed)):
            for player_id in sorted(player_ids):
                key = (review_id, player_id)
                player = context["reference_by_identity"][(row["season"], player_id)]
                base_items = [
                    item
                    for item in baseline_evidence
                    if evaluation._identifier(item.get("yahoo_player_id")) == player_id
                ]
                candidate_items = [
                    item
                    for item in candidate_evidence
                    if evaluation._identifier(item.get("yahoo_player_id")) == player_id
                ]
                chosen_items = candidate_items if change == "added" else base_items
                chosen_method, matched_text, source_excerpt = _evidence_for_pair(
                    chosen_items, row
                )
                chosen_evidence = chosen_items[0] if chosen_items else {}
                cause = _boundary_cause(row, chosen_evidence) if chosen_evidence else ""
                confirmed = player_id in row["confirmed_ids"]
                uncertain = player_id in row["uncertain_candidate_ids"]
                if confirmed:
                    reviewer_status = "confirmed"
                elif uncertain:
                    reviewer_status = "uncertain"
                else:
                    reviewer_status = "not confirmed"
                if change == "added":
                    outcome = {
                        "confirmed": "new_true_positive",
                        "uncertain": "new_unresolved_prediction",
                        "not confirmed": "new_false_positive",
                    }[reviewer_status]
                    reason = (
                        f"Verified boundary restoration: {cause}."
                        if key in verified_boundary_pairs
                        else (
                            "New normalized full-name match outside the 45 audited "
                            f"boundary pairs; observed cause: {cause}."
                        )
                    )
                else:
                    outcome = {
                        "confirmed": "lost_true_positive",
                        "uncertain": "removed_unresolved_prediction",
                        "not confirmed": "removed_false_positive",
                    }[reviewer_status]
                    reason = (
                        "Candidate no longer reproduced the frozen baseline prediction; inspect as a regression."
                    )
                baseline_method, baseline_text, baseline_excerpt = _evidence_for_pair(
                    base_items, row
                )
                candidate_method, candidate_text, candidate_excerpt = _evidence_for_pair(
                    candidate_items, row
                )
                rows.append(
                    {
                        "change": change,
                        "outcome": outcome,
                        "review_id": review_id,
                        "worksheet": row["worksheet"],
                        "original_row": row["original_row"],
                        "season": row["season"],
                        "subreddit": row["subreddit"],
                        "sample_type": row["sample_type"],
                        "sampling_stratum": row["sample_stratum"],
                        "targeted_category": row["targeted_category"],
                        "design_weight": row["design_weight"],
                        "player_name": player["player_selection"],
                        "yahoo_player_id": player_id,
                        "reviewer_status": reviewer_status,
                        "verified_boundary_case": key in verified_boundary_pairs,
                        "baseline_method": baseline_method,
                        "baseline_matched_text": baseline_text,
                        "baseline_source_excerpt": baseline_excerpt,
                        "candidate_method": candidate_method,
                        "candidate_matched_text": candidate_text,
                        "candidate_source_excerpt": candidate_excerpt,
                        "normalization_root_cause": cause,
                        "reason": reason,
                        "original_title": row["title"],
                    }
                )

    added_rows = [row for row in rows if row["change"] == "added"]
    removed_rows = [row for row in rows if row["change"] == "removed"]
    added_boundary = {
        (row["review_id"], row["yahoo_player_id"])
        for row in added_rows
        if row["verified_boundary_case"]
    }
    added_true_positives = [
        row for row in added_rows if row["reviewer_status"] == "confirmed"
    ]
    summary = {
        "added_prediction_pairs": len(added_rows),
        "removed_prediction_pairs": len(removed_rows),
        "verified_boundary_pairs_total": len(verified_boundary_pairs),
        "verified_boundary_pairs_recovered": len(added_boundary),
        "verified_boundary_pairs_not_recovered": sorted(
            [list(key) for key in verified_boundary_pairs - added_boundary]
        ),
        "previously_correct_matches_lost": sum(
            row["reviewer_status"] == "confirmed" for row in removed_rows
        ),
        "newly_introduced_false_positives": sum(
            row["reviewer_status"] == "not confirmed" for row in added_rows
        ),
        "newly_recovered_true_positives_beyond_45": sum(
            (row["review_id"], row["yahoo_player_id"]) not in verified_boundary_pairs
            for row in added_true_positives
        ),
        "removed_false_positives": sum(
            row["reviewer_status"] == "not confirmed" for row in removed_rows
        ),
        "added_pairs_by_normalization_root_cause": {
            cause: sum(
                row["normalization_root_cause"] == cause
                for row in added_rows
            )
            for cause in sorted(
                {row["normalization_root_cause"] for row in added_rows}
            )
        },
    }
    return rows, summary


def _all_metrics(
    baseline_posts: list[dict[str, Any]],
    candidate_posts: list[dict[str, Any]],
) -> dict[str, Any]:
    results = {}
    for sample_type in ("random", "targeted"):
        baseline = [
            post for post in baseline_posts if post["sample_type"] == sample_type
        ]
        candidate = [
            post for post in candidate_posts if post["sample_type"] == sample_type
        ]
        results[sample_type] = {
            "baseline": _summary(baseline),
            "candidate": _summary(candidate),
            "weighting_note": (
                "Population estimates use original design weights by post."
                if sample_type == "random"
                else "Targeted posts are descriptive only; design weights are not used."
            ),
        }
    return results


def _ambiguity_summary(
    context: dict[str, Any],
    candidate_predictions: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    baseline_items = [
        item
        for row in context["review_rows"]
        for item in row["ambiguity_evidence"]
    ]
    candidate_items = [
        item
        for prediction in candidate_predictions.values()
        for item in prediction["ambiguity_evidence"]
    ]
    return {
        "baseline_ambiguity_spans": len(baseline_items),
        "candidate_ambiguity_spans": len(candidate_items),
        "baseline_posts_with_ambiguity": sum(
            bool(row["ambiguity_evidence"]) for row in context["review_rows"]
        ),
        "candidate_posts_with_ambiguity": sum(
            bool(prediction["ambiguity_evidence"])
            for prediction in candidate_predictions.values()
        ),
        "ambiguous_candidates_are_not_accepted_predictions": True,
    }


def _metric_table_rows(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for sample_type, comparison in metrics.items():
        for side in ("baseline", "candidate"):
            rows.append(
                {
                    "sample": sample_type,
                    "version": side,
                    **comparison[side],
                }
            )
    return rows


def _flatten_group_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    flattened = []
    for row in rows:
        result = {
            "sample_type": row["sample_type"],
            "group_level": row["group_level"],
            "group": row["group"],
        }
        for version in ("baseline", "candidate"):
            for key, value in row[version].items():
                result[f"{version}_{key}"] = value
        flattened.append(result)
    return flattened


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
                json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list, tuple)) else value
                for value in (row.get(header) for header in headers)
            ]
        )
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for column_cells in sheet.columns:
        values = [str(cell.value or "") for cell in list(column_cells)[:100]]
        sheet.column_dimensions[column_cells[0].column_letter].width = min(
            max(max((len(value) for value in values), default=10) + 2, 12),
            60,
        )


def _write_report(
    path: Path,
    overall: dict[str, Any],
    group_rows: list[dict[str, Any]],
    changes: list[dict[str, Any]],
    uncertainty: dict[str, Any],
    change_summary: dict[str, Any],
    ambiguity_summary: dict[str, Any],
) -> None:
    workbook = Workbook()
    workbook.remove(workbook.active)
    _write_sheet(workbook, "Overall", _metric_table_rows(overall))
    _write_sheet(workbook, "Group Results", _flatten_group_rows(group_rows))
    _write_sheet(workbook, "Pair Changes", changes)
    _write_sheet(
        workbook,
        "Change Summary",
        [{"measure": key, "value": value} for key, value in change_summary.items()],
    )
    _write_sheet(
        workbook,
        "Ambiguity Diagnostics",
        [{"measure": key, "value": value} for key, value in ambiguity_summary.items()],
    )
    _write_sheet(
        workbook,
        "Uncertainty Sensitivity",
        [
            {
                "version": version,
                "scenario": scenario,
                "sample_type": sample_type,
                **summary,
            }
            for version in ("baseline", "candidate")
            for scenario, scenario_metrics in uncertainty[version].items()
            for sample_type, summary in scenario_metrics.items()
        ],
    )
    _write_sheet(
        workbook,
        "Annotation Review",
        ANNOTATION_RECOMMENDATIONS,
    )
    _write_sheet(
        workbook,
        "Methodology",
        [
            {
                "item": "Evaluation label",
                "details": "Development-sample diagnostic comparison; not independent validation.",
            },
            {
                "item": "Evaluation unit",
                "details": "Unique (Review ID, season-specific Yahoo player ID) pair.",
            },
            {
                "item": "Matching scope",
                "details": (
                    "Eligible 2023–2024 player-season full-name patterns only; broad ambiguity "
                    "registry uses all 600 retrieved 2023–2024 Yahoo rows. No new aliases, "
                    "fuzzy, surname-only, or contextual matching."
                ),
            },
            {
                "item": "Annotations",
                "details": (
                    "Original annotations and uncertainty notes are unchanged. They were completed "
                    "by one human reviewer with AI assistance, not independent human-only ground truth."
                ),
            },
            {
                "item": "Sampling",
                "details": (
                    "Random results use the original post-level design weights. Targeted results "
                    "are descriptive and are not pooled into population estimates."
                ),
            },
        ],
    )
    workbook.save(path)


def _allocate_output_dir(base: Path, baseline_state: dict[str, Any]) -> Path:
    for version in range(1, 10_000):
        candidate = base if version == 1 else base.with_name(f"{base.name}_v{version}")
        state_path = candidate / BASELINE_STATE_NAME
        if candidate.exists():
            contents = {path.name for path in candidate.iterdir()}
            if contents == {BASELINE_STATE_NAME} and version == 1:
                return candidate
            continue
        candidate.mkdir(parents=True, exist_ok=False)
        state_path.write_text(
            json.dumps(baseline_state, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        return candidate
    raise FileExistsError(f"Could not allocate a new output directory under {base}.")


def run_evaluation(
    input_dir: Path = evaluation.DEFAULT_INPUT_DIR,
    output_base: Path = OUTPUT_BASE,
) -> dict[str, Any]:
    baseline_state_path = Path(output_base) / BASELINE_STATE_NAME
    if not baseline_state_path.is_file():
        raise RefinementError(
            f"Missing pre-change state snapshot: {baseline_state_path}."
        )
    baseline_state = _load_baseline_state(baseline_state_path)
    hashes_before = _verify_preserved_hashes(baseline_state)

    context = evaluation.load_and_validate_inputs(input_dir)
    baseline_v3 = json.loads(V3_METRICS.read_text(encoding="utf-8"))
    baseline_posts = evaluation._make_posts(context, "primary")
    _verify_v3_baseline(baseline_posts, baseline_v3)
    reference_records, broad_records, yahoo_hashes = _load_yahoo_records(
        context, baseline_state
    )
    patterns, broad_registry = build_season_patterns(reference_records, broad_records)
    candidate_predictions = _candidate_predictions(
        context["review_rows"], patterns, broad_registry
    )
    candidate_context = _candidate_context(context, candidate_predictions)
    candidate_posts = evaluation._make_posts(candidate_context, "primary")
    overall = _all_metrics(baseline_posts, candidate_posts)
    group_rows = _group_comparisons(baseline_posts, candidate_posts)
    ambiguity_summary = _ambiguity_summary(context, candidate_predictions)

    baseline_predictions = {
        review_id: set(row["predicted_ids"])
        for review_id, row in context["review_by_id"].items()
    }
    verified_boundary_pairs = _verified_boundary_pairs()
    changes, change_summary = _pair_changes(
        context,
        baseline_predictions,
        candidate_predictions,
        verified_boundary_pairs,
    )

    baseline_sensitivity = evaluation._uncertainty_sensitivity(context)
    candidate_sensitivity = evaluation._uncertainty_sensitivity(candidate_context)
    uncertainty = {
        "baseline": baseline_sensitivity["scenarios"],
        "candidate": candidate_sensitivity["scenarios"],
        "treatment": baseline_sensitivity["treatment"],
        "candidate_identity_review": baseline_sensitivity["candidate_identity_review"],
    }

    output_dir = _allocate_output_dir(Path(output_base), baseline_state)
    if not output_dir.resolve().is_relative_to((ROOT / "data" / "manual_validation").resolve()):
        raise RefinementError("Evaluation output escaped the ignored manual-validation directory.")
    ignored_check = subprocess.run(
        ["git", "-C", str(ROOT), "check-ignore", "-q", str(output_dir)],
        check=False,
    )
    if ignored_check.returncode != 0:
        raise RefinementError(f"Evaluation output is not Git-ignored: {output_dir}.")

    v3_errors_hash = _sha256(V3_ERRORS)
    candidate_file = Path(__file__)
    test_file = ROOT / "tests" / "test_player_matching_refinement_phase1.py"
    current_git_status = subprocess.run(
        ["git", "-C", str(ROOT), "status", "--short", "--branch"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    all_preserved_hashes_after = _verify_preserved_hashes(baseline_state)
    if hashes_before != all_preserved_hashes_after:
        raise RefinementError("A preserved baseline file changed during candidate evaluation.")

    metrics_payload = {
        "evaluation_version": 1,
        "status": "development-sample diagnostic; not independent validation",
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "input_validation": context["validator_summary"],
        "matching_scope": {
            "development_seasons": list(DEVELOPMENT_SEASONS),
            "review_count": len(context["review_rows"]),
            "eligible_player_seasons": len(reference_records),
            "broad_yahoo_records_for_ambiguity": len(broad_records),
            "alias_rules_added": False,
            "fuzzy_matching_added": False,
            "surname_matching_added": False,
            "contextual_matching_added": False,
            "regex_word_boundaries_relaxed": False,
            "ambiguity_rule": (
                "A normalized variant shared by multiple IDs in the full season-specific "
                "retrieved Yahoo population is not accepted."
            ),
        },
        "overall": overall,
        "by_season_and_original_stratum_or_category": group_rows,
        "uncertainty_sensitivity": uncertainty,
        "ambiguity_diagnostics": ambiguity_summary,
        "pair_change_summary": change_summary,
        "baseline_v3_metrics_hash": _sha256(V3_METRICS),
        "baseline_v3_error_records_hash": v3_errors_hash,
        "annotation_recommendations": ANNOTATION_RECOMMENDATIONS,
        "limitations": [
            "The 250 reviewed posts are reused for matcher diagnostics and are not independent validation.",
            "The consolidated annotations are unchanged and include reviewer uncertainty and identified annotation concerns.",
            "The annotations were completed by one human reviewer with AI assistance and are not independent human-only ground truth.",
            "Targeted-sample results are descriptive and not population estimates.",
            "No 2025 data, NFL outcomes, or player-performance labels were accessed.",
        ],
    }
    candidate_evidence_payload = {
        "artifact_version": 1,
        "created_at_utc": metrics_payload["created_at_utc"],
        "candidate": "Phase 1 token-boundary correction",
        "records": [
            {
                "review_id": review_id,
                "predicted_ids": sorted(candidate_predictions[review_id]["predicted_ids"]),
                "accepted_matching_evidence": candidate_predictions[review_id][
                    "accepted_matching_evidence"
                ],
                "ambiguity_evidence": candidate_predictions[review_id][
                    "ambiguity_evidence"
                ],
            }
            for review_id in context["review_by_id"]
        ],
    }
    reproducibility = {
        "captured_prechange_baseline": baseline_state,
        "baseline_hashes_verified_before": hashes_before,
        "baseline_hashes_verified_after": all_preserved_hashes_after,
        "evaluation_input_hashes": {
            **context["input_hashes"],
            **yahoo_hashes,
            "player_matching_evaluation_v3/Player_Matching_Evaluation_Metrics.json": _sha256(V3_METRICS),
            "player_matching_evaluation_v3/Player_Matching_Evaluation_Error_Records.csv": v3_errors_hash,
        },
        "candidate_script_sha256": _sha256(candidate_file),
        "candidate_test_sha256": _sha256(test_file),
        "git_head": baseline_state["git_head"],
        "git_status_at_evaluation": current_git_status,
        "output_directory_git_ignored": True,
        "no_2025_data_accessed": True,
        "no_annotation_or_notebook_changes": True,
        "random_state": 2021,
        "python_version": sys.version,
        "numpy_version": evaluation._package_version("numpy"),
        "pandas_version": evaluation._package_version("pandas"),
        "openpyxl_version": evaluation._package_version("openpyxl"),
    }

    metrics_path = output_dir / "Phase1_Candidate_Evaluation_Metrics.json"
    changes_path = output_dir / "Phase1_Pair_Changes.csv"
    candidate_evidence_path = output_dir / "Phase1_Candidate_Prediction_Evidence.json"
    reproducibility_path = output_dir / "Phase1_Reproducibility.json"
    report_path = output_dir / "Phase1_Refinement_Report.xlsx"
    metrics_path.write_text(
        json.dumps(metrics_payload, indent=2, ensure_ascii=False, default=str) + "\n",
        encoding="utf-8",
    )
    with changes_path.open("w", newline="", encoding="utf-8") as stream:
        fields = list(changes[0]) if changes else ["change", "review_id"]
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(changes)
    candidate_evidence_path.write_text(
        json.dumps(candidate_evidence_payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    reproducibility_path.write_text(
        json.dumps(reproducibility, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    _write_report(
        report_path,
        overall,
        group_rows,
        changes,
        uncertainty,
        change_summary,
        ambiguity_summary,
    )

    final_hashes = _verify_preserved_hashes(baseline_state)
    if final_hashes != hashes_before:
        raise RefinementError("A baseline input changed while writing evaluation outputs.")
    return {
        "output_dir": output_dir,
        "metrics": metrics_path,
        "changes": changes_path,
        "candidate_evidence": candidate_evidence_path,
        "reproducibility": reproducibility_path,
        "report": report_path,
        "metrics_payload": metrics_payload,
    }


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=Path, default=evaluation.DEFAULT_INPUT_DIR)
    parser.add_argument("--output-dir", type=Path, default=OUTPUT_BASE)
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    result = run_evaluation(args.input_dir, args.output_dir)
    print(f"Output directory: {result['output_dir']}")
    print(f"Report workbook: {result['report']}")
    print(f"Metrics JSON: {result['metrics']}")
    print(f"Pair changes CSV: {result['changes']}")
    print(f"Candidate evidence: {result['candidate_evidence']}")
    print(f"Reproducibility: {result['reproducibility']}")
    print(json.dumps(result["metrics_payload"]["pair_change_summary"], indent=2))


if __name__ == "__main__":
    main()
