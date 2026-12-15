"""Apply the approved alias registry as a separate matcher candidate."""

from __future__ import annotations

import csv
import hashlib
import json
import re
import subprocess
import tempfile
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

if __package__:
    from . import evaluate_player_matching as evaluation
    from . import refine_player_matching_phase1 as phase1
    from .correct_and_evaluate_player_matching_phase2 import (
        _candidate_context as phase1_candidate_context,
        _stage_corrected_inputs,
    )
else:
    import evaluate_player_matching as evaluation
    import refine_player_matching_phase1 as phase1
    from correct_and_evaluate_player_matching_phase2 import (
        _candidate_context as phase1_candidate_context,
        _stage_corrected_inputs,
    )


ROOT = Path(__file__).resolve().parents[1]
PHASE1_DIR = ROOT / "data/manual_validation/player_matching_refinement_phase1_v1_v2"
PHASE2_DIR = ROOT / "data/manual_validation/player_matching_refinement_phase2_v1_v4"
PHASE3_BASE = ROOT / "data/manual_validation/player_matching_refinement_phase3_v1"
PENDING_REGISTRY = PHASE2_DIR / "Phase2_Proposed_Alias_Registry.json"
PHASE2_METRICS = PHASE2_DIR / "Phase2_Corrected_Annotation_Evaluation_Metrics.json"
PHASE1_EVIDENCE = PHASE1_DIR / "Phase1_Candidate_Prediction_Evidence.json"
PHASE1_STATE = PHASE1_DIR / "Phase1_Baseline_State.json"
ADJUDICATED_REVIEW_ID = "R-2023-fantasyfootball-161ge81"
EXPECTED_ALIASES = {
    "CMC": "Christian McCaffrey",
    "AJB": "A.J. Brown",
    "Jettas": "Justin Jefferson",
    "Zeke": "Ezekiel Elliott",
    "Marquise Brown": "Hollywood Brown",
    "Gabriel Davis": "Gabe Davis",
    "Chigozeim Okonkwo": "Chig Okonkwo",
}
ALIAS_POLICY = {
    "CMC": {
        "mode": "original_text_token",
        "case_sensitive": True,
        "requires_football_context": True,
        "policy": "Uppercase CMC only; complete token; football-context guard.",
    },
    "AJB": {
        "mode": "original_text_token",
        "case_sensitive": True,
        "requires_football_context": True,
        "policy": "Uppercase AJB only; complete token; football-context guard.",
    },
    "Jettas": {
        "mode": "original_text_token",
        "case_sensitive": False,
        "requires_football_context": True,
        "policy": "Case-insensitive complete token; football-context guard.",
    },
    "Zeke": {
        "mode": "original_text_token",
        "case_sensitive": False,
        "requires_football_context": True,
        "policy": "Case-insensitive complete token; football-context guard.",
    },
    "Marquise Brown": {
        "mode": "normalized_exact_phrase",
        "case_sensitive": False,
        "requires_football_context": False,
        "policy": "Exact full phrase after Phase 1 normalization; token boundaries.",
    },
    "Gabriel Davis": {
        "mode": "normalized_exact_phrase",
        "case_sensitive": False,
        "requires_football_context": False,
        "policy": "Exact full phrase after Phase 1 normalization; token boundaries.",
    },
    "Chigozeim Okonkwo": {
        "mode": "normalized_exact_phrase",
        "case_sensitive": False,
        "requires_football_context": False,
        "policy": "Exact observed spelling after Phase 1 normalization; token boundaries; no fuzzy edits.",
    },
}
CONTEXT_WINDOW = 120
FOOTBALL_CONTEXT = re.compile(
    r"\b(?:"
    r"nfl|football|fantasy(?:\s+football)?|dynasty|redraft|ppr|adp|"
    r"quarterback|running\s+back|wide\s+receiver|tight\s+end|"
    r"\bqbs?\b|\brbs?\b|\bwrs?\b|\btes?\b|"
    r"touchdowns?|rushing|receiving|yards?|targets?|handcuff|"
    r"backfield|depth\s+chart|draft|roster|rankings?|"
    r"waivers?|lineup|bench|start(?:er|ing)?|points?|touches|"
    r"snaps?|routes?|receptions?|passing|"
    r"cowboys|dallas|49ers|san\s+francisco"
    r")\b",
    flags=re.IGNORECASE | re.UNICODE,
)


class Phase3Error(RuntimeError):
    """Raised when an approval, matching, or reproducibility gate fails."""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _status() -> str:
    result = subprocess.run(
        ["git", "-C", str(ROOT), "status", "--short", "--branch"],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout


def _preserved_paths() -> list[str]:
    metadata = json.loads(
        (ROOT / "data/manual_validation/Player_Matching_Evaluation_Metadata.json").read_text(
            encoding="utf-8"
        )
    )
    paths = [
        ".github/copilot-instructions.md",
        "notebooks/05_Player_Identification.ipynb",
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
        "data/manual_validation/player_matching_refinement_phase2_v1_v4/Player_Matching_Blind_Review_Consolidated_Phase2_Corrected.xlsx",
        "data/manual_validation/player_matching_refinement_phase2_v1_v4/Phase2_Annotation_Correction_Audit.json",
        "data/manual_validation/player_matching_refinement_phase2_v1_v4/Phase2_Corrected_Annotation_Evaluation_Metrics.json",
        "data/manual_validation/player_matching_refinement_phase2_v1_v4/Phase2_Corrected_Annotation_Pair_Error_Records.csv",
        "data/manual_validation/player_matching_refinement_phase2_v1_v4/Phase2_Proposed_Alias_Registry.json",
        "data/manual_validation/player_matching_refinement_phase2_v1_v4/Phase2_Reproducibility.json",
    ]
    for path in metadata["current_development_input_sha256"]:
        if "2025" in path:
            raise Phase3Error("Metadata unexpectedly includes a 2025 source.")
        if path.startswith(("reddit_output/", "yahoo_adp_output/")):
            paths.append(path)
    unique_paths = sorted(set(paths))
    missing = [path for path in unique_paths if not (ROOT / path).is_file()]
    if missing:
        raise Phase3Error(f"Missing preserved Phase 3 input(s): {missing}.")
    return unique_paths


def _allocate_output_dir() -> Path:
    for version in range(1, 10_000):
        candidate = PHASE3_BASE if version == 1 else PHASE3_BASE.with_name(f"{PHASE3_BASE.name}_v{version}")
        try:
            candidate.mkdir(parents=True, exist_ok=False)
        except FileExistsError:
            continue
        ignored = subprocess.run(
            ["git", "-C", str(ROOT), "check-ignore", "-q", str(candidate)],
            check=False,
        )
        if ignored.returncode != 0:
            raise Phase3Error(f"Output directory is not Git-ignored: {candidate}.")
        return candidate
    raise FileExistsError(f"Could not allocate a Phase 3 output under {PHASE3_BASE}.")


def _approved_registry(
    pending_payload: dict[str, Any],
    context: dict[str, Any],
) -> dict[str, Any]:
    source_records = pending_payload.get("records", [])
    if len(source_records) != 13:
        raise Phase3Error(f"Expected 13 Phase 2 alias-season records, found {len(source_records)}.")
    observed_aliases = {record["alias_text"] for record in source_records}
    if observed_aliases != set(EXPECTED_ALIASES):
        raise Phase3Error(f"Phase 2 registry aliases differ from approved scope: {observed_aliases}.")

    approved_records = []
    seen = set()
    for pending in source_records:
        alias = pending["alias_text"]
        season = int(pending["applicable_season"])
        expected_name = EXPECTED_ALIASES[alias]
        player_id = str(pending["canonical_player_id"])
        if pending["canonical_yahoo_player_name"] != expected_name:
            raise Phase3Error(f"Unexpected canonical name for approved alias {alias}.")
        identity = context["reference_by_identity"].get((season, player_id))
        if identity is None or identity["player_selection"] != expected_name:
            raise Phase3Error(
                f"Alias {alias} is not season-eligible for {season} / {player_id}."
            )
        if pending["reviewer_approval_status"] != "Pending":
            raise Phase3Error(f"Original alias record is not Pending: {alias} / {season}.")
        if (season, alias, player_id) in seen:
            raise Phase3Error(f"Duplicate alias registry entry: {alias} / {season}.")
        seen.add((season, alias, player_id))
        approved = dict(pending)
        approved.update(
            {
                "reviewer_approval_status": "Approved",
                "approval_decision": "Approved by user for Phase 3 implementation.",
                "approved_at_utc": datetime.now(timezone.utc).isoformat(),
                "approval_source": "User approval in the current session.",
                "matching_policy": ALIAS_POLICY[alias],
                "season_specific_identity": {
                    "season": season,
                    "canonical_yahoo_player_name": expected_name,
                    "yahoo_player_id": player_id,
                },
            }
        )
        approved_records.append(approved)
    if len(approved_records) != 13 or len(seen) != 13:
        raise Phase3Error("Approved alias registry did not retain all 13 season-specific entries.")
    return {
        "registry_version": 1,
        "status": "Approved for controlled Phase 3 implementation.",
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "source_pending_registry_sha256": _sha256(PENDING_REGISTRY),
        "approval_rule": "The seven user-approved alias forms are applied only for their listed season-specific Yahoo IDs.",
        "unapproved_spellings": ["Nojoku", "Bijam"],
        "records": approved_records,
    }


def _make_alias_patterns(
    approved_registry: dict[str, Any],
    context: dict[str, Any],
    broad_registry: dict[tuple[int, str], set[str]],
) -> dict[int, list[dict[str, Any]]]:
    patterns: dict[int, list[dict[str, Any]]] = defaultdict(list)
    identities_by_alias: dict[tuple[int, str], set[str]] = defaultdict(set)
    for record in approved_registry["records"]:
        if record["reviewer_approval_status"] != "Approved":
            raise Phase3Error("A non-approved registry entry cannot be activated.")
        alias = record["alias_text"]
        policy = ALIAS_POLICY.get(alias)
        if policy is None:
            raise Phase3Error(f"Unapproved alias entered the registry: {alias}.")
        season = int(record["applicable_season"])
        player_id = str(record["canonical_player_id"])
        identity = context["reference_by_identity"].get((season, player_id))
        if identity is None or identity["player_selection"] != EXPECTED_ALIASES[alias]:
            raise Phase3Error(f"Alias identity does not resolve in season {season}: {alias}.")
        normalized_alias = phase1.normalize_identity(alias)
        alias_variants = set(phase1.normalize_variants(alias))
        alias_variants.add(normalized_alias)
        collisions: set[str] = set()
        for variant in alias_variants:
            collisions.update(broad_registry.get((season, variant), set()))
        identities_by_alias[(season, alias)].add(player_id)
        flags = 0 if policy["case_sensitive"] else re.IGNORECASE
        if policy["mode"] == "normalized_exact_phrase":
            regex = re.compile(
                r"(?<!\w)"
                + re.escape(normalized_alias).replace(r"\ ", r"\s+")
                + r"(?!\w)",
                flags=re.UNICODE,
            )
        else:
            regex = re.compile(
                r"(?<!\w)" + re.escape(alias) + r"(?!\w)",
                flags=flags | re.UNICODE,
            )
        patterns[season].append(
            {
                "alias_text": alias,
                "normalized_alias": normalized_alias,
                "regex": regex,
                "mode": policy["mode"],
                "case_sensitive": policy["case_sensitive"],
                "requires_football_context": policy["requires_football_context"],
                "matching_policy": policy["policy"],
                "identity": {
                    "season": season,
                    "player_id": player_id,
                    "canonical_name": identity["player_selection"],
                    "position": identity["position"],
                },
                "broad_collision_ids": sorted(collisions),
            }
        )
    ambiguous_aliases = {
        key: ids for key, ids in identities_by_alias.items() if len(ids) != 1
    }
    if ambiguous_aliases:
        raise Phase3Error(f"An alias maps to conflicting identities: {ambiguous_aliases}.")
    return dict(patterns)


def _context_support(
    text: str,
    start: int,
    end: int,
    full_name_matches: list[dict[str, Any]],
) -> dict[str, Any]:
    window_start = max(0, start - CONTEXT_WINDOW)
    window_end = min(len(text), end + CONTEXT_WINDOW)
    window = text[window_start:window_end]
    signal = FOOTBALL_CONTEXT.search(window)
    if signal:
        return {
            "supported": True,
            "reason": "football_context_lexicon",
            "context_signal": signal.group(0),
            "context_window": window,
        }
    neighboring_full_names = [
        match
        for match in full_name_matches
        if match["start"] != start
        and match["start"] < window_end
        and match["end"] > window_start
    ]
    if neighboring_full_names:
        return {
            "supported": True,
            "reason": "nearby_unambiguous_full_player_name",
            "context_signal": neighboring_full_names[0]["matched_text"],
            "context_window": window,
        }
    return {
        "supported": False,
        "reason": "no_football_context_within_120_characters",
        "context_signal": None,
        "context_window": window,
    }


def _mapped_alias_matches(
    text: str,
    patterns: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    candidates = []
    for possessive_view in (False, True):
        normalized, starts, ends = phase1.normalize_with_mapping(
            text,
            possessive_apostrophes_as_boundaries=possessive_view,
        )
        for entry in patterns:
            if entry["mode"] != "normalized_exact_phrase":
                continue
            for match in entry["regex"].finditer(normalized):
                first = match.start()
                last = match.end() - 1
                if last >= len(ends):
                    continue
                start = starts[first]
                end = ends[last]
                candidates.append(
                    {
                        "start": start,
                        "end": end,
                        "matched_text": text[start:end],
                        "method": "approved_alias_exact_normalized_phrase",
                        "tier": "approved_alias",
                        "identity": entry["identity"],
                        "alias_text": entry["alias_text"],
                        "matching_policy": entry["matching_policy"],
                        "context_support": None,
                        "broad_collision_ids": entry["broad_collision_ids"],
                    }
                )
    return candidates


def _original_token_alias_matches(
    text: str,
    patterns: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    candidates = []
    for entry in patterns:
        if entry["mode"] != "original_text_token":
            continue
        for match in entry["regex"].finditer(text):
            candidates.append(
                {
                    "start": match.start(),
                    "end": match.end(),
                    "matched_text": text[match.start() : match.end()],
                    "method": "approved_alias_complete_token",
                    "tier": "approved_alias",
                    "identity": entry["identity"],
                    "alias_text": entry["alias_text"],
                    "matching_policy": entry["matching_policy"],
                    "context_support": None,
                    "broad_collision_ids": entry["broad_collision_ids"],
                }
            )
    return candidates


def _deduplicate_matches(matches: list[dict[str, Any]]) -> list[dict[str, Any]]:
    unique = {}
    for match in matches:
        key = (
            match["start"],
            match["end"],
            match["identity"]["season"],
            match["identity"]["player_id"],
            match["method"],
            match.get("alias_text", ""),
        )
        unique.setdefault(key, match)
    return list(unique.values())


def _merge_ambiguities(ambiguities: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: dict[tuple[int, int], dict[str, Any]] = {}
    for item in ambiguities:
        key = (item["start"], item["end"])
        if key not in merged:
            merged[key] = dict(item)
            merged[key]["candidate_ids"] = sorted(set(item["candidate_ids"]))
            merged[key]["evidence"] = list(item.get("evidence", []))
        else:
            existing = merged[key]
            existing["candidate_ids"] = sorted(
                set(existing["candidate_ids"]) | set(item["candidate_ids"])
            )
            existing["evidence"].extend(item.get("evidence", []))
    return sorted(merged.values(), key=lambda item: (item["start"], item["end"]))


def _find_phase3_matches(
    text: str,
    season: int,
    full_patterns: list[dict[str, Any]],
    broad_registry: dict[tuple[int, str], set[str]],
    alias_patterns: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    full_matches, full_ambiguities = phase1.find_matches(
        text, full_patterns, broad_registry, season
    )
    alias_candidates = _mapped_alias_matches(text, alias_patterns)
    alias_candidates.extend(_original_token_alias_matches(text, alias_patterns))
    alias_candidates = _deduplicate_matches(alias_candidates)

    rejected = []
    accepted_aliases = []
    for candidate in alias_candidates:
        entry = next(
            row for row in alias_patterns
            if row["alias_text"] == candidate["alias_text"]
            and row["identity"]["player_id"] == candidate["identity"]["player_id"]
        )
        support = None
        if entry["requires_football_context"]:
            support = _context_support(
                text, candidate["start"], candidate["end"], full_matches
            )
            if not support["supported"]:
                rejected.append(
                    {
                        "offset_start": candidate["start"],
                        "offset_end": candidate["end"],
                        "matched_text": candidate["matched_text"],
                        "alias_text": candidate["alias_text"],
                        "yahoo_player_id": candidate["identity"]["player_id"],
                        "reason": support["reason"],
                        "context_window": support["context_window"],
                    }
                )
                continue
        candidate["context_support"] = support
        accepted_aliases.append(candidate)

    blocked_aliases = []
    for candidate in accepted_aliases:
        target_id = str(candidate["identity"]["player_id"])
        other_broad_ids = set(candidate.get("broad_collision_ids", [])) - {target_id}
        if other_broad_ids:
            candidate_ids = [
                (int(candidate["identity"]["season"]), target_id),
                *[
                    (int(candidate["identity"]["season"]), player_id)
                    for player_id in sorted(other_broad_ids)
                ],
            ]
            blocked_aliases.append(
                {
                    "start": candidate["start"],
                    "end": candidate["end"],
                    "candidate_ids": candidate_ids,
                    "evidence": [candidate],
                    "reason": "approved_alias_conflicts_with_broad_yahoo_population",
                }
            )
            continue
        overlap = [
            item
            for item in full_ambiguities
            if candidate["start"] < item["end"] and item["start"] < candidate["end"]
        ]
        if overlap:
            candidate_ids = {
                (int(candidate["identity"]["season"]), str(candidate["identity"]["player_id"]))
            }
            for item in overlap:
                candidate_ids.update(
                    (int(value[0]), str(value[1])) for value in item["candidate_ids"]
                )
            blocked_aliases.append(
                {
                    "start": candidate["start"],
                    "end": candidate["end"],
                    "candidate_ids": sorted(candidate_ids),
                    "evidence": [candidate],
                    "reason": "alias_overlaps_full_name_ambiguity",
                }
            )
        else:
            blocked_aliases.append(None)
    accepted_aliases = [
        candidate
        for candidate, blocked in zip(accepted_aliases, blocked_aliases)
        if blocked is None
    ]

    combined, overlap_ambiguities = phase1.resolve_overlaps(full_matches + accepted_aliases)
    ambiguities = list(full_ambiguities) + overlap_ambiguities + [
        item for item in blocked_aliases if item is not None
    ]
    accepted = [
        item
        for item in combined
        if not any(
            item["start"] < ambiguity["end"]
            and ambiguity["start"] < item["end"]
            for ambiguity in ambiguities
        )
    ]
    return _deduplicate_matches(accepted), _merge_ambiguities(ambiguities), rejected


def _candidate_predictions(
    rows: list[dict[str, Any]],
    patterns: dict[int, list[dict[str, Any]]],
    broad_registry: dict[tuple[int, str], set[str]],
    alias_patterns: dict[int, list[dict[str, Any]]],
) -> dict[str, dict[str, Any]]:
    result = {}
    for row in rows:
        accepted_evidence = []
        ambiguities = []
        rejected = []
        season = int(row["season"])
        for location, text in (("title", row["title"]), ("body", row["body"])):
            if not text:
                continue
            accepted, ambiguous, context_rejected = _find_phase3_matches(
                text,
                season,
                patterns.get(season, []),
                broad_registry,
                alias_patterns.get(season, []),
            )
            for item in accepted:
                identity = item["identity"]
                accepted_evidence.append(
                    {
                        "yahoo_player_id": str(identity["player_id"]),
                        "canonical_name": identity["canonical_name"],
                        "position": identity["position"],
                        "location": location,
                        "matched_text": item["matched_text"],
                        "matching_method": item["method"],
                        "match_tier": item["tier"],
                        "ambiguity_flag": False,
                        "offset_start": item["start"],
                        "offset_end": item["end"],
                        "alias_text": item.get("alias_text"),
                        "matching_policy": item.get("matching_policy"),
                        "context_support": item.get("context_support"),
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
                        "reason": item.get("reason", "overlapping_identity_candidates"),
                        "evidence": item.get("evidence", []),
                        "surrounding_context": text[
                            max(0, item["start"] - 120) : min(
                                len(text), item["end"] + 120
                            )
                        ],
                    }
                )
            for item in context_rejected:
                rejected.append({"location": location, **item})
        result[row["review_id"]] = {
            "predicted_ids": {str(item["yahoo_player_id"]) for item in accepted_evidence},
            "accepted_matching_evidence": accepted_evidence,
            "ambiguity_evidence": ambiguities,
            "context_rejected_alias_evidence": rejected,
        }
    return result


def _candidate_context(
    context: dict[str, Any],
    predictions: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    if set(predictions) != set(context["review_by_id"]) or len(predictions) != 250:
        raise Phase3Error("Phase 3 candidate prediction IDs do not match all 250 reviews.")
    result = dict(context)
    result["review_rows"] = []
    for original in context["review_rows"]:
        row = dict(original)
        prediction = predictions[row["review_id"]]
        predicted_ids = set(prediction["predicted_ids"])
        evidence_ids = {
            evaluation._identifier(item["yahoo_player_id"])
            for item in prediction["accepted_matching_evidence"]
        }
        if predicted_ids != evidence_ids:
            raise Phase3Error(f"Phase 3 evidence IDs do not reconcile for {row['review_id']}.")
        for item in prediction["accepted_matching_evidence"]:
            source = row["title"] if item["location"] == "title" else row["body"]
            start, end = item["offset_start"], item["offset_end"]
            if source[start:end] != item["matched_text"]:
                raise Phase3Error(f"Phase 3 evidence offset is invalid for {row['review_id']}.")
            player_id = evaluation._identifier(item["yahoo_player_id"])
            if (row["season"], player_id) not in context["reference_by_identity"]:
                raise Phase3Error(f"Phase 3 emitted a season-ineligible identity for {row['review_id']}.")
        row["predicted_ids"] = predicted_ids
        row["evidence"] = prediction["accepted_matching_evidence"]
        row["ambiguity_evidence"] = prediction["ambiguity_evidence"]
        result["review_rows"].append(row)
    return result


def _compare_to_phase1(
    context: dict[str, Any],
    phase1_predictions: dict[str, dict[str, Any]],
    phase3_predictions: dict[str, dict[str, Any]],
    anticipated_pairs: set[tuple[str, int, str]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    changes = []
    tp_added = set()
    anticipated_recovered = set()
    alias_to_pairs: dict[str, set[tuple[str, int, str]]] = defaultdict(set)
    previously_correct_lost = set()
    newly_false_positive = set()
    for row in context["review_rows"]:
        review_id = row["review_id"]
        season = int(row["season"])
        before = set(phase1_predictions[review_id]["predicted_ids"])
        after = set(phase3_predictions[review_id]["predicted_ids"])
        for change, player_ids in (
            ("added", after - before),
            ("removed", before - after),
        ):
            for player_id in sorted(player_ids):
                identity = (review_id, season, str(player_id))
                ref = context["reference_by_identity"][(season, str(player_id))]
                confirmed = str(player_id) in row["confirmed_ids"]
                uncertain = str(player_id) in row.get("uncertain_candidate_ids", set())
                evidence = [
                    item
                    for item in phase3_predictions[review_id]["accepted_matching_evidence"]
                    if evaluation._identifier(item["yahoo_player_id"]) == str(player_id)
                ]
                evidence.sort(
                    key=lambda item: (
                        item["offset_start"],
                        item.get("matching_method", ""),
                        item.get("alias_text") or "",
                    )
                )
                source_parts = []
                for item in evidence:
                    source = row["title"] if item["location"] == "title" else row["body"]
                    source_parts.append(
                        {
                            "location": item["location"],
                            "offset_start": item["offset_start"],
                            "offset_end": item["offset_end"],
                            "matched_text": item["matched_text"],
                            "excerpt": source[
                                max(0, item["offset_start"] - 140) : min(
                                    len(source), item["offset_end"] + 140
                                )
                            ],
                            "matching_method": item["matching_method"],
                            "alias_text": item.get("alias_text"),
                            "context_support": item.get("context_support"),
                        }
                    )
                    if change == "added" and confirmed and item.get("alias_text"):
                        alias_to_pairs[item["alias_text"]].add(identity)
                outcome = (
                    "new_true_positive"
                    if change == "added" and confirmed
                    else "new_false_positive"
                    if change == "added" and not uncertain
                    else "uncertainty_unresolved"
                    if change == "added"
                    else "previously_correct_prediction_lost"
                    if confirmed
                    else "prediction_removed"
                )
                if outcome == "new_true_positive":
                    tp_added.add(identity)
                    if identity in anticipated_pairs:
                        anticipated_recovered.add(identity)
                if outcome == "new_false_positive":
                    newly_false_positive.add(identity)
                if outcome == "previously_correct_prediction_lost":
                    previously_correct_lost.add(identity)
                changes.append(
                    {
                        "change": change,
                        "outcome": outcome,
                        "review_id": review_id,
                        "season": season,
                        "subreddit": row["subreddit"],
                        "sample_type": row["sample_type"],
                        "sampling_stratum_or_category": row["sample_stratum"],
                        "design_weight": row["design_weight"],
                        "player_name": ref["player_selection"],
                        "yahoo_player_id": str(player_id),
                        "reviewer_status": "confirmed" if confirmed else "uncertain" if uncertain else "not_confirmed",
                        "phase1_predicted": player_id in before,
                        "phase3_predicted": player_id in after,
                        "matching_evidence": source_parts,
                        "original_title": row["title"],
                        "reason": (
                            "Approved alias match with required context."
                            if any(item.get("alias_text") for item in evidence)
                            else "Phase 3 normalization/full-name evidence."
                        ),
                    }
                )
    by_alias = []
    for alias in sorted(alias_to_pairs):
        pairs = alias_to_pairs[alias]
        random_weighted = sum(
            float(context["review_by_id"][review_id]["design_weight"])
            for review_id, _, _ in pairs
            if context["review_by_id"][review_id]["sample_type"] == "random"
        )
        by_alias.append(
            {
                "alias_text": alias,
                "recovered_true_positive_pairs": len(pairs),
                "random_design_weight_contribution": random_weighted,
                "targeted_recoveries": sum(
                    context["review_by_id"][review_id]["sample_type"] == "targeted"
                    for review_id, _, _ in pairs
                ),
                "review_ids": sorted({review_id for review_id, _, _ in pairs}),
            }
        )
    summary = {
        "phase3_added_prediction_pairs": sum(item["change"] == "added" for item in changes),
        "phase3_removed_prediction_pairs": sum(item["change"] == "removed" for item in changes),
        "new_true_positive_pairs": len(tp_added),
        "anticipated_missed_pairs": len(anticipated_pairs),
        "anticipated_missed_pairs_recovered": len(anticipated_recovered),
        "additional_true_positives_beyond_anticipated": len(tp_added - anticipated_pairs),
        "newly_introduced_false_positives": len(newly_false_positive),
        "previously_correct_predictions_lost": len(previously_correct_lost),
        "unresolved_added_predictions": sum(
            item["outcome"] == "uncertainty_unresolved" for item in changes
        ),
        "recoveries_by_alias": by_alias,
        "unrecovered_anticipated_pairs": [
            {
                "review_id": review_id,
                "season": season,
                "yahoo_player_id": player_id,
            }
            for review_id, season, player_id in sorted(anticipated_pairs - anticipated_recovered)
        ],
    }
    return changes, summary


def _metrics(posts_by_version: dict[str, list[dict[str, Any]]]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    overall = {}
    groups = []
    for version, posts in posts_by_version.items():
        overall[version] = {
            sample: evaluation.summarize_posts(
                [post for post in posts if post["sample_type"] == sample]
            )
            for sample in ("random", "targeted")
        }
        grouping_specs = [
            ("season", lambda post: str(post["season"])),
            ("random_stratum", lambda post: str(post["sample_stratum"])),
            (
                "season_random_stratum",
                lambda post: f"{post['season']} {post['sample_stratum']}",
            ),
            ("targeted_category", lambda post: f"{post['season']} {post['targeted_category']}"),
        ]
        for sample in ("random", "targeted"):
            sample_posts = [post for post in posts if post["sample_type"] == sample]
            for group_level, get_group in grouping_specs:
                if group_level == "random_stratum" and sample != "random":
                    continue
                if group_level == "season_random_stratum" and sample != "random":
                    continue
                if group_level == "targeted_category" and sample != "targeted":
                    continue
                grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
                for post in sample_posts:
                    grouped[get_group(post)].append(post)
                for group, group_posts in sorted(grouped.items()):
                    groups.append(
                        {
                            "matching_version": version,
                            "sample_type": sample,
                            "group_level": group_level,
                            "group": group,
                            **evaluation.summarize_posts(group_posts),
                        }
                    )
    return overall, groups


def _uncertainty_sensitivity(contexts: dict[str, dict[str, Any]]) -> dict[str, Any]:
    return {
        version: evaluation._uncertainty_sensitivity(context)
        for version, context in contexts.items()
    }


def _error_records(contexts: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for version, context in contexts.items():
        posts = evaluation._make_posts(context, "primary")
        rows.extend(
            {"matching_version": version, **item}
            for item in evaluation._error_records(context, posts)
        )
    return rows


def _expected_pairs(pending_payload: dict[str, Any]) -> set[tuple[str, int, str]]:
    result = set()
    for record in pending_payload["records"]:
        season = int(record["applicable_season"])
        player_id = str(record["canonical_player_id"])
        for review_id in record["evidence_review_ids"]:
            result.add((review_id, season, player_id))
    return result


def _pair_evidence_ids(
    context: dict[str, Any], records: list[dict[str, Any]]
) -> tuple[set[tuple[str, int, str]], set[tuple[str, int, str]]]:
    confirmed = set()
    all_pairs = set()
    for row in context["review_rows"]:
        for player_id in row["confirmed_ids"]:
            key = (row["review_id"], int(row["season"]), str(player_id))
            confirmed.add(key)
            all_pairs.add(key)
    return confirmed, all_pairs


def _approval_adjudication() -> dict[str, Any]:
    return {
        "decision": "Retain the existing David Njoku annotation.",
        "review_id": ADJUDICATED_REVIEW_ID,
        "season": 2023,
        "existing_yahoo_player_id": "30142",
        "visible_reference": "Nojoku",
        "adjudication": (
            "The spelling is reasonably identifiable as David Njoku in the context of the "
            "fantasy-football trade question, per the user's explicit reviewer adjudication."
        ),
        "annotation_action": "None. Existing selection remains; no confirmed selection was added or changed.",
        "uncertainty_preserved": {
            "reference": "Bijam",
            "candidate_identity": "Bijan Robinson",
            "yahoo_player_id": "40055",
            "status": "Uncertain; not promoted to confirmed.",
        },
        "production_aliases_added": [],
        "source_text": "I get bijam an Nojoku do I accept ?",
        "workbook_modified": False,
    }


def _build_sampling_plan(context: dict[str, Any]) -> dict[str, Any]:
    metadata = context["metadata"]
    manifest = metadata["sample_manifest"]
    if len(manifest) != 250 or len({row["review_id"] for row in manifest}) != 250:
        raise Phase3Error("The previous-review manifest is not 250 unique records.")
    excluded = Counter()
    for row in manifest:
        key = (
            int(row["season"]),
            "matched" if row["algorithm_matched"] else "unmatched",
        )
        excluded[key] += 1
    strata = []
    for item in metadata["random_strata"]:
        season = int(item["season"])
        stratum = str(item["stratum"])
        status = "matched" if stratum.endswith("_matched") else "unmatched"
        excluded_count = excluded[(season, status)]
        remaining_population = int(item["population_size"]) - excluded_count
        sample_size = 25
        if remaining_population <= sample_size:
            raise Phase3Error(f"Insufficient fresh frame for {season} {status}.")
        strata.append(
            {
                "season": season,
                "stratum": stratum,
                "original_population_size": int(item["population_size"]),
                "previously_reviewed_excluded": excluded_count,
                "remaining_population_size": remaining_population,
                "planned_sample_size": sample_size,
                "inclusion_probability": sample_size / remaining_population,
                "design_weight": remaining_population / sample_size,
                "allocation": "Stratified SRS without replacement, equal allocation.",
            }
        )
    return {
        "status": "Proposed; do not generate a review workbook until the user approves.",
        "target_sample_size": 100,
        "random_state": 2021,
        "development_seasons": [2023, 2024],
        "previous_review_count_excluded": 250,
        "stratum_definition": (
            "Season x frozen-baseline matched/unmatched status. Do not define strata using "
            "Phase 3 candidate predictions."
        ),
        "sampling_frame_exclusion_key": [
            "season",
            "subreddit",
            "reddit_post_id",
        ],
        "strata": strata,
        "total_remaining_population": sum(row["remaining_population_size"] for row in strata),
        "design": (
            "Draw 25 unique posts independently by simple random sampling without replacement "
            "from each of the four remaining strata. Use each stratum's N_h/25 post weight."
        ),
        "blinding": [
            "Construct and freeze the sample manifest before annotation.",
            "Export only review ID, season, subreddit, timestamp, title, available body, and annotation fields.",
            "Do not include baseline/Phase 1/Phase 3 predictions, match status, predicted player names, or stratum labels in the blind workbook.",
            "Store the sealed manifest/predictions separately; join after the reviewer workbook is frozen and validated.",
        ],
        "duplicate_prevention": (
            "Exclude every one of the 250 manifest posts by season/subreddit/Reddit post ID before "
            "sampling. Assert no overlap in that key, no duplicate sample keys, and exact stratum quotas."
        ),
        "evaluation": (
            "Use unique review-ID and season-specific Yahoo player-ID pairs. Calculate unweighted "
            "descriptive TP/FP/FN and Horvitz-Thompson post-weighted totals by stratum; derive "
            "precision, recall, and F1 from aggregate totals. Report random-sample estimates only; "
            "do not compute TN or pool this sample with targeted posts."
        ),
        "limitations": [
            "At 25 posts per stratum, estimates—especially rare false-positive rates—will have wide uncertainty.",
            "Equal allocation oversamples matched strata relative to their population; design weights are required.",
            "The sample evaluates the selected 2023-2024 corpus and does not establish performance in 2025 or other seasons.",
            "Annotations remain single-human-reviewer with AI assistance, not independent human-only ground truth.",
        ],
        "strata": strata,
    }


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    fields = list(rows[0]) if rows else ["matching_version", "review_id"]
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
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
                json.dumps(value, ensure_ascii=False)
                if isinstance(value, (dict, list, tuple, set))
                else value
                for value in (row.get(header) for header in headers)
            ]
        )
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for cells in sheet.columns:
        lengths = [len(str(cell.value or "")) for cell in list(cells)[:100]]
        sheet.column_dimensions[cells[0].column_letter].width = min(
            max(max(lengths, default=10) + 2, 12), 55
        )


def _report_workbook(
    path: Path,
    metrics: dict[str, Any],
    groups: list[dict[str, Any]],
    changes: list[dict[str, Any]],
    errors: list[dict[str, Any]],
    alias_recoveries: list[dict[str, Any]],
    adjudication: dict[str, Any],
    sampling_plan: dict[str, Any],
    evidence: list[dict[str, Any]],
) -> None:
    workbook = Workbook()
    workbook.remove(workbook.active)
    _write_sheet(
        workbook,
        "Overall",
        [
            {
                "matching_version": version,
                "sample_type": sample,
                **summary,
            }
            for version, samples in metrics["overall"].items()
            for sample, summary in samples.items()
        ],
    )
    _write_sheet(workbook, "Season and Strata", groups)
    _write_sheet(workbook, "Pair Changes", changes)
    _write_sheet(workbook, "Pair Errors", errors)
    _write_sheet(workbook, "Alias Recoveries", alias_recoveries)
    _write_sheet(
        workbook,
        "Ambiguity and Rejections",
        [
            {
                "review_id": record["review_id"],
                "season": record["season"],
                "ambiguity_evidence": record["ambiguity_evidence"],
                "context_rejected_alias_evidence": record["context_rejected_alias_evidence"],
            }
            for record in evidence
            if record["ambiguity_evidence"] or record["context_rejected_alias_evidence"]
        ],
    )
    _write_sheet(workbook, "Reviewer Adjudication", [adjudication])
    _write_sheet(workbook, "Fresh Validation Plan", sampling_plan["strata"])
    _write_sheet(
        workbook,
        "Uncertainty Sensitivity",
        [
            {
                "matching_version": version,
                "scenario": scenario,
                "sample_type": sample,
                **summary,
            }
            for version, sensitivity in metrics["uncertainty_sensitivity"].items()
            for scenario, scenario_metrics in sensitivity["scenarios"].items()
            for sample, summary in scenario_metrics.items()
        ],
    )
    _write_sheet(
        workbook,
        "Methodology",
        [
            {"item": "Evaluation status", "details": "Development-sample diagnostic; not independent validation."},
            {"item": "Evaluation unit", "details": "Unique review-ID and season-specific Yahoo player-ID pair."},
            {"item": "Annotation method", "details": "One human reviewer with AI assistance; not independent human-only ground truth."},
            {"item": "Aliases", "details": "Only the seven user-approved alias forms / 13 season entries; Nojoku and Bijam are not production aliases."},
            {"item": "Football context", "details": f"Within {CONTEXT_WINDOW} characters: configured football lexicon or an unambiguous full-name player match."},
            {"item": "Fresh validation", "details": "100 posts; 25 per season x frozen-baseline matched/unmatched stratum; exclude all prior 250."},
        ],
    )
    workbook.save(path)


def _clean(value: Any) -> Any:
    return evaluation._clean_for_json(value)


def run_phase3() -> dict[str, Any]:
    output_dir = _allocate_output_dir()
    input_paths = _preserved_paths()
    hashes_before = {path: _sha256(ROOT / path) for path in input_paths}
    git_status_before = _status()
    git_head = subprocess.run(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    prechange = {
        "captured_at_utc": datetime.now(timezone.utc).isoformat(),
        "git_head": git_head,
        "git_status_before_phase3": git_status_before,
        "input_sha256": hashes_before,
        "scope": {
            "development_seasons": [2023, 2024],
            "no_2025_data_accessed": True,
            "no_nfl_outcomes_accessed": True,
        },
    }
    (output_dir / "Phase3_PreChange_State.json").write_text(
        json.dumps(prechange, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )

    pending_payload = json.loads(PENDING_REGISTRY.read_text(encoding="utf-8"))
    corrected_path = PHASE2_DIR / "Player_Matching_Blind_Review_Consolidated_Phase2_Corrected.xlsx"
    with tempfile.TemporaryDirectory(prefix="player-matching-phase3-") as temp_dir:
        staged = Path(temp_dir) / "inputs"
        _stage_corrected_inputs(corrected_path, staged)
        context = evaluation.load_and_validate_inputs(staged)
    if context["validator_summary"]["confirmed_player_post_pairs"] != 559:
        raise Phase3Error("The Phase 2 corrected workbook no longer validates at 559 pairs.")
    if context["review_by_id"][ADJUDICATED_REVIEW_ID]["confirmed_ids"] != {"30142"}:
        raise Phase3Error("The approved David Njoku selection is not present as expected.")
    if context["review_by_id"][ADJUDICATED_REVIEW_ID]["uncertain_candidate_ids"] != {"40055"}:
        raise Phase3Error("The Bijan Robinson uncertainty was not preserved.")

    baseline_state = json.loads(PHASE1_STATE.read_text(encoding="utf-8"))
    approved_registry = _approved_registry(pending_payload, context)
    yahoo_records, broad_records, yahoo_hashes = phase1._load_yahoo_records(
        context, baseline_state
    )
    full_patterns, broad_registry = phase1.build_season_patterns(
        yahoo_records, broad_records
    )
    alias_patterns = _make_alias_patterns(
        approved_registry, context, broad_registry
    )
    phase3_predictions = _candidate_predictions(
        context["review_rows"], full_patterns, broad_registry, alias_patterns
    )

    phase1_context = phase1_candidate_context(context, PHASE1_EVIDENCE)
    # Recompute the full-name stage only as an integrity check against frozen Phase 1 outputs.
    recomputed_phase1 = phase1._candidate_predictions(
        context["review_rows"], full_patterns, broad_registry
    )
    phase1_prediction_records = json.loads(
        PHASE1_EVIDENCE.read_text(encoding="utf-8")
    )["records"]
    phase1_predictions = {
        record["review_id"]: record for record in phase1_prediction_records
    }
    for review_id, prediction in recomputed_phase1.items():
        frozen_ids = {
            evaluation._identifier(value)
            for value in phase1_predictions[review_id]["predicted_ids"]
        }
        if prediction["predicted_ids"] != frozen_ids:
            raise Phase3Error(f"Phase 1 full-name predictions no longer reproduce for {review_id}.")
    phase3_context = _candidate_context(context, phase3_predictions)

    version_contexts = {
        "original_frozen_baseline": context,
        "phase1_boundary_candidate": phase1_context,
        "phase3_approved_alias_candidate": phase3_context,
    }
    posts_by_version = {
        version: evaluation._make_posts(source, "primary")
        for version, source in version_contexts.items()
    }
    overall, groups = _metrics(posts_by_version)
    phase2_metrics = json.loads(PHASE2_METRICS.read_text(encoding="utf-8"))
    for sample in ("random", "targeted"):
        for version, expected_key in (
            ("original_frozen_baseline", "baseline"),
            ("phase1_boundary_candidate", "candidate"),
        ):
            actual = overall[version][sample]
            expected = phase2_metrics["overall"][sample][expected_key]
            for measure in ("tp", "fp", "fn", "weighted_tp", "weighted_fp", "weighted_fn"):
                if actual[measure] != expected[measure]:
                    raise Phase3Error(
                        f"Phase 2 result did not reproduce for {version}/{sample}/{measure}."
                    )

    anticipated_pairs = _expected_pairs(pending_payload)
    if len(anticipated_pairs) != 11:
        raise Phase3Error(f"Expected 11 Phase 2 anticipated pairs, found {len(anticipated_pairs)}.")
    changes, change_summary = _compare_to_phase1(
        context,
        phase1_predictions,
        phase3_predictions,
        anticipated_pairs,
    )
    sensitivity = _uncertainty_sensitivity(version_contexts)
    errors = _error_records(version_contexts)
    adjudication = _approval_adjudication()
    sampling_plan = _build_sampling_plan(context)

    pair_changes_path = output_dir / "Phase3_Pair_Changes.csv"
    error_records_path = output_dir / "Phase3_Pair_Error_Records.csv"
    predictions_path = output_dir / "Phase3_Candidate_Prediction_Evidence.json"
    approved_registry_path = output_dir / "Phase3_Approved_Alias_Registry.json"
    adjudication_path = output_dir / "Phase3_Reviewer_Adjudication.json"
    sampling_plan_path = output_dir / "Phase3_Fresh_Validation_Sampling_Plan.json"
    metrics_path = output_dir / "Phase3_Candidate_Evaluation_Metrics.json"
    report_path = output_dir / "Phase3_Refinement_Report.xlsx"

    approved_registry_path.write_text(
        json.dumps(approved_registry, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    adjudication_path.write_text(
        json.dumps(adjudication, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    sampling_plan_path.write_text(
        json.dumps(sampling_plan, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    _write_csv(pair_changes_path, changes)
    _write_csv(error_records_path, errors)
    evidence_records = [
        {
            "review_id": review_id,
            "predicted_ids": sorted(record["predicted_ids"]),
            "accepted_matching_evidence": record["accepted_matching_evidence"],
            "ambiguity_evidence": record["ambiguity_evidence"],
            "context_rejected_alias_evidence": record["context_rejected_alias_evidence"],
        }
        for review_id, record in phase3_predictions.items()
    ]
    predictions_path.write_text(
        json.dumps(
            {
                "artifact_version": 1,
                "candidate": "Phase 1 boundary matcher plus user-approved Phase 3 aliases.",
                "records": evidence_records,
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    alias_pair_summary = change_summary["recoveries_by_alias"]
    sensitivity_payload = {
        version: {
            "scenarios": data["scenarios"],
            "treatment": data["treatment"],
            "candidate_identity_review": data["candidate_identity_review"],
        }
        for version, data in sensitivity.items()
    }
    metrics_payload = {
        "evaluation_version": 1,
        "status": "Development-sample diagnostic; not independent validation.",
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "input_validation": context["validator_summary"],
        "matching_scope": {
            "development_seasons": [2023, 2024],
            "eligible_player_seasons": len(yahoo_records),
            "broad_yahoo_records_for_ambiguity": len(broad_records),
            "approved_alias_entries": len(approved_registry["records"]),
            "approved_alias_forms": sorted(EXPECTED_ALIASES),
            "Nojoku_or_Bijam_aliases": False,
            "human_annotation_labels_used_at_runtime": False,
            "phase1_predictions_reproduced": True,
        },
        "overall": overall,
        "by_season_and_original_stratum_or_category": groups,
        "uncertainty_sensitivity": sensitivity_payload,
        "phase3_change_summary_vs_phase1": change_summary,
        "anticipated_alias_pairs_by_phase2_registry": len(anticipated_pairs),
        "alias_recovery_summary": alias_pair_summary,
        "annotation_adjudication": adjudication,
        "fresh_validation_sampling_plan": sampling_plan,
        "limitations": [
            "The existing 250 posts were used to approve aliases and evaluate the candidate; these are development diagnostics, not independent validation.",
            "The reference annotations were completed by one human reviewer with AI assistance.",
            "Football-context rules are deterministic heuristics; error-free context classification is not guaranteed.",
            "Uppercase-only CMC matching intentionally does not recover lowercase 'cmc'.",
            "No 2025 holdout, NFL outcomes, or sentiment data was accessed.",
        ],
    }
    metrics_path.write_text(
        json.dumps(_clean(metrics_payload), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    _report_workbook(
        report_path,
        metrics_payload,
        groups,
        changes,
        errors,
        alias_pair_summary,
        adjudication,
        sampling_plan,
        evidence_records,
    )

    final_hashes = {path: _sha256(ROOT / path) for path in input_paths}
    if final_hashes != hashes_before:
        changed = [path for path in hashes_before if hashes_before[path] != final_hashes[path]]
        raise Phase3Error(f"Preserved Phase 3 input hashes changed: {changed}.")
    reproducibility_path = output_dir / "Phase3_Reproducibility.json"
    reproducibility = {
        "git_head": git_head,
        "git_status_before_phase3": git_status_before,
        "git_status_after_phase3": _status(),
        "preserved_input_hashes_before": hashes_before,
        "preserved_input_hashes_after": final_hashes,
        "all_preserved_hashes_unchanged": True,
        "yahoo_development_source_hashes": yahoo_hashes,
        "pending_registry_sha256": _sha256(PENDING_REGISTRY),
        "approved_registry_sha256": _sha256(approved_registry_path),
        "phase3_script_sha256": _sha256(Path(__file__)),
        "phase3_test_sha256": _sha256(ROOT / "tests/test_player_matching_refinement_phase3.py"),
        "candidate_prediction_record_count": len(evidence_records),
        "candidate_evidence_offsets_validated": True,
        "output_directory_git_ignored": True,
        "no_2025_data_accessed": True,
        "no_nfl_outcomes_accessed": True,
        "no_notebook_or_previous_matcher_changed": True,
        "no_previous_workbook_or_evaluation_artifact_overwritten": True,
    }
    reproducibility["generated_output_hashes"] = {
        path.name: _sha256(path)
        for path in (
            approved_registry_path,
            adjudication_path,
            sampling_plan_path,
            pair_changes_path,
            error_records_path,
            predictions_path,
            metrics_path,
            report_path,
        )
    }
    reproducibility_path.write_text(
        json.dumps(reproducibility, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    if subprocess.run(["git", "-C", str(ROOT), "diff", "--check"], check=False).returncode:
        raise Phase3Error("git diff --check reported whitespace errors.")
    return {
        "output_dir": output_dir,
        "approved_registry": approved_registry_path,
        "adjudication": adjudication_path,
        "sampling_plan": sampling_plan_path,
        "pair_changes": pair_changes_path,
        "error_records": error_records_path,
        "predictions": predictions_path,
        "metrics": metrics_path,
        "report": report_path,
        "reproducibility": reproducibility_path,
        "metrics_payload": metrics_payload,
        "change_summary": change_summary,
    }


def main() -> None:
    result = run_phase3()
    print(f"Output directory: {result['output_dir']}")
    for key in (
        "approved_registry",
        "adjudication",
        "sampling_plan",
        "pair_changes",
        "error_records",
        "predictions",
        "metrics",
        "report",
        "reproducibility",
    ):
        print(f"{key}: {result[key]}")
    print(json.dumps(result["change_summary"], indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
