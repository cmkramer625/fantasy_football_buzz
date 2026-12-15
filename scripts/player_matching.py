"""Reusable production interface for the frozen Phase 3 player matcher."""

from __future__ import annotations

import math
from collections import defaultdict
from pathlib import Path
from typing import Iterable, Mapping, Any

import pandas as pd

if __package__:
    from . import refine_player_matching_phase1 as phase1
    from . import refine_player_matching_phase3 as phase3
else:
    import refine_player_matching_phase1 as phase1
    import refine_player_matching_phase3 as phase3


ROOT = Path(__file__).resolve().parents[1]
SUPPORTED_SEASONS = (2023, 2024)

# The 13 approved alias-season entries are fixed at the Phase 3 freeze.
APPROVED_ALIASES = (
    (2023, "CMC", "30121", "Christian McCaffrey", "RB", "original_text_token", True, True),
    (2024, "CMC", "30121", "Christian McCaffrey", "RB", "original_text_token", True, True),
    (2023, "AJB", "31883", "A.J. Brown", "WR", "original_text_token", True, True),
    (2024, "AJB", "31883", "A.J. Brown", "WR", "original_text_token", True, True),
    (2023, "Jettas", "32692", "Justin Jefferson", "WR", "original_text_token", False, True),
    (2024, "Jettas", "32692", "Justin Jefferson", "WR", "original_text_token", False, True),
    (2023, "Zeke", "29238", "Ezekiel Elliott", "RB", "original_text_token", False, True),
    (2024, "Zeke", "29238", "Ezekiel Elliott", "RB", "original_text_token", False, True),
    (2023, "Marquise Brown", "31857", "Hollywood Brown", "WR", "normalized_exact_phrase", False, False),
    (2023, "Gabriel Davis", "32798", "Gabe Davis", "WR", "normalized_exact_phrase", False, False),
    (2024, "Gabriel Davis", "32798", "Gabe Davis", "WR", "normalized_exact_phrase", False, False),
    (2023, "Chigozeim Okonkwo", "34099", "Chig Okonkwo", "TE", "normalized_exact_phrase", False, False),
    (2024, "Chigozeim Okonkwo", "34099", "Chig Okonkwo", "TE", "normalized_exact_phrase", False, False),
)


class ProductionMatchingError(RuntimeError):
    """Raised when production matching inputs or eligibility data are invalid."""


def _identifier(value: Any) -> str:
    if value is None or pd.isna(value):
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    text = str(value).strip()
    if text.endswith(".0"):
        candidate = text[:-2]
        if candidate.isdigit():
            return candidate
    return text


def load_eligibility(seasons: Iterable[int] = SUPPORTED_SEASONS) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Load season-eligible and broad Yahoo populations from public ADP files."""
    eligible: list[dict[str, Any]] = []
    broad: list[dict[str, Any]] = []
    for season in seasons:
        matches = sorted((ROOT / "yahoo_adp_output").glob(f"adp_{season}_*.csv"))
        if not matches:
            raise ProductionMatchingError(f"Missing Yahoo ADP file for season {season}.")
        frame = pd.read_csv(matches[-1], usecols=["player_id", "name", "position", "da_preseason_average_pick"])
        frame["season"] = season
        adp = pd.to_numeric(frame["da_preseason_average_pick"], errors="coerce")
        for _, row in frame.iterrows():
            name = "" if pd.isna(row["name"]) else str(row["name"]).strip()
            player_id = _identifier(row["player_id"])
            position = "" if pd.isna(row["position"]) else str(row["position"]).strip().upper()
            if name and player_id:
                broad.append({"season": season, "player_id": player_id, "name": name, "position": position})
        mask = (
            frame["position"].fillna("").astype(str).str.strip().str.upper().isin({"QB", "RB", "WR", "TE"})
            & adp.notna()
            & adp.map(lambda value: math.isfinite(float(value)) if pd.notna(value) else False)
            & adp.gt(0)
            & frame["name"].fillna("").astype(str).str.strip().ne("")
            & frame["player_id"].notna()
        )
        for _, row in frame.loc[mask].iterrows():
            eligible.append({
                "season": season,
                "player_selection": str(row["name"]).strip(),
                "player_id": _identifier(row["player_id"]),
                "position": str(row["position"]).strip().upper(),
            })
    return eligible, broad


def build_matcher(seasons: Iterable[int] = SUPPORTED_SEASONS) -> dict[str, Any]:
    """Build frozen full-name and alias patterns without private annotation dependencies."""
    eligible, broad = load_eligibility(seasons)
    full_patterns, broad_registry = phase1.build_season_patterns(eligible, broad)

    reference_by_identity = {
        (int(row["season"]), str(row["player_id"])): row
        for row in eligible
    }
    alias_patterns: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for season, alias, player_id, canonical_name, position, mode, case_sensitive, context_required in APPROVED_ALIASES:
        if season not in tuple(seasons):
            continue
        identity = reference_by_identity.get((season, player_id))
        if identity is None:
            raise ProductionMatchingError(
                f"Approved alias target is not season-eligible: {season} / {alias} / {player_id}."
            )
        normalized_alias = phase1.normalize_identity(alias)
        alias_variants = set(phase1.normalize_variants(alias))
        alias_variants.add(normalized_alias)
        broad_collisions: set[str] = set()
        for variant in alias_variants:
            broad_collisions.update(broad_registry.get((season, variant), set()))
        flags = 0 if case_sensitive else __import__("re").IGNORECASE
        if mode == "normalized_exact_phrase":
            regex = __import__("re").compile(
                r"(?<!\w)" + __import__("re").escape(normalized_alias).replace(r"\ ", r"\s+") + r"(?!\w)",
                flags=flags | __import__("re").UNICODE,
            )
        else:
            regex = __import__("re").compile(
                r"(?<!\w)" + __import__("re").escape(alias) + r"(?!\w)",
                flags=flags | __import__("re").UNICODE,
            )
        alias_patterns[season].append({
            "alias_text": alias,
            "normalized_alias": normalized_alias,
            "regex": regex,
            "mode": mode,
            "case_sensitive": case_sensitive,
            "requires_football_context": context_required,
            "matching_policy": "Approved frozen Phase 3 alias policy",
            "identity": {
                "season": season,
                "player_id": player_id,
                "canonical_name": canonical_name,
                "position": position,
            },
            "broad_collision_ids": sorted(broad_collisions),
        })
    return {"full_patterns": dict(full_patterns), "broad_registry": broad_registry, "alias_patterns": dict(alias_patterns)}


def _deduplicate_player_posts(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    unique: dict[tuple[Any, ...], dict[str, Any]] = {}
    for record in records:
        key = (
            record["season"], record["subreddit"], record["reddit_post_id"],
            record["yahoo_player_id"],
        )
        unique.setdefault(key, record)
    return sorted(unique.values(), key=lambda row: (
        row["season"], row["subreddit"], row["reddit_post_id"], row["yahoo_player_id"],
    ))


def _deduplicate_occurrences(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    unique: dict[tuple[Any, ...], dict[str, Any]] = {}
    for record in records:
        key = (
            record["season"], record["subreddit"], record["reddit_post_id"],
            record["location"], record["offset_start"], record["offset_end"],
            record["yahoo_player_id"], record["matching_method"],
        )
        unique.setdefault(key, record)
    return sorted(unique.values(), key=lambda row: (
        row["season"], row["subreddit"], row["reddit_post_id"],
        row["location"], row["offset_start"], row["offset_end"], row["yahoo_player_id"],
    ))


def match_posts(posts: Iterable[Mapping[str, Any]], seasons: Iterable[int] = SUPPORTED_SEASONS) -> dict[str, list[dict[str, Any]]]:
    """
    Match posts with the frozen Phase 3 behavior.

    Required post fields: season, reddit_post_id, title, body.
    Optional fields: subreddit, url, author, created_utc.
    """
    matcher = build_matcher(seasons)
    player_post_rows: list[dict[str, Any]] = []
    occurrence_rows: list[dict[str, Any]] = []
    ambiguity_rows: list[dict[str, Any]] = []
    for post in posts:
        season = int(post["season"])
        if season not in matcher["full_patterns"]:
            raise ProductionMatchingError(f"Unsupported season: {season}.")
        subreddit = str(post.get("subreddit", ""))
        post_id = str(post["reddit_post_id"])
        title = "" if post.get("title") is None else str(post["title"])
        body = "" if post.get("body") is None else str(post["body"])
        text_by_location = {"title": title, "body": body}
        combined_text = title + ("\n\n" + body if body else "")
        row = {"season": season, "subreddit": subreddit, "reddit_post_id": post_id, "title": title, "body": body}
        accepted_evidence = []
        local_ambiguities = []
        for location, text in text_by_location.items():
            if not text:
                continue
            accepted, ambiguous, rejected = phase3._find_phase3_matches(
                text,
                season,
                matcher["full_patterns"].get(season, []),
                matcher["broad_registry"],
                matcher["alias_patterns"].get(season, []),
            )
            for item in accepted:
                identity = item["identity"]
                evidence = {
                    "yahoo_player_id": str(identity["player_id"]),
                    "canonical_name": identity["canonical_name"],
                    "position": identity["position"],
                    "location": location,
                    "matched_text": item["matched_text"],
                    "matching_method": item["method"],
                    "match_tier": item["tier"],
                    "offset_start": item["start"],
                    "offset_end": item["end"],
                    "alias_text": item.get("alias_text"),
                    "matching_policy": item.get("matching_policy"),
                    "context_support": item.get("context_support"),
                }
                accepted_evidence.append(evidence)
            for item in ambiguous:
                local_ambiguities.append({
                    "season": season,
                    "subreddit": subreddit,
                    "reddit_post_id": post_id,
                    "location": location,
                    "offset_start": item["start"],
                    "offset_end": item["end"],
                    "matched_text": text[item["start"]:item["end"]],
                    "candidate_ids": item["candidate_ids"],
                    "reason": item.get("reason", "overlapping_identity_candidates"),
                })
        unique_pairs: dict[str, dict[str, Any]] = {}
        for evidence in accepted_evidence:
            player_id = evidence["yahoo_player_id"]
            if player_id not in unique_pairs:
                unique_pairs[player_id] = evidence
            occurrence_rows.append({
                "season": season,
                "subreddit": subreddit,
                "reddit_post_id": post_id,
                "original_title": title,
                "original_body": body,
                "original_combined_text": combined_text,
                **evidence,
            })
        ambiguity_rows.extend(local_ambiguities)
        for evidence in unique_pairs.values():
            player_post_rows.append({
                "season": season,
                "subreddit": subreddit,
                "reddit_post_id": post_id,
                "original_title": title,
                "original_body": body,
                "original_combined_text": combined_text,
                "yahoo_player_id": evidence["yahoo_player_id"],
                "canonical_name": evidence["canonical_name"],
                "position": evidence["position"],
                "matching_methods": sorted({item["matching_method"] for item in accepted_evidence if item["yahoo_player_id"] == evidence["yahoo_player_id"]}),
                "occurrence_count": sum(1 for item in accepted_evidence if item["yahoo_player_id"] == evidence["yahoo_player_id"]),
            })
    return {
        "player_post_matches": _deduplicate_player_posts(player_post_rows),
        "occurrences": _deduplicate_occurrences(occurrence_rows),
        "ambiguities": ambiguity_rows,
    }
