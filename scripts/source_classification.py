"""Conservative, auditable source attribution for targeted player-post text."""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

import pandas as pd


SOURCE_CATEGORIES = ("coach", "reporter", "fan", "other", "mixed", "unknown")
PLAYER_POST_KEYS = ("season", "subreddit", "reddit_post_id", "yahoo_player_id")
RULE_VERSION = "source-rules-v1"

_COACH = re.compile(
    r"\b(?:(?:head|offensive|defensive|quarterbacks?|running backs?|wide receivers?|"
    r"tight ends?)\s+coach|coaching staff|coach)\b.{0,100}\b"
    r"(?:said|says|told|expects|believes|thinks|noted|called|mentioned|announced)\b"
    r"|\b(?:said|says|told|according to)\b.{0,100}\b"
    r"(?:(?:head|offensive|defensive)\s+)?coach\b"
    r"|\b(?:head coach|hc)\b.{0,80}\b(?:said|says|told|according to)\b"
    r"|\bhc\s+on\b"
    r"|\b(?:hc|oc|dc)\s+[A-Z][\w.'’-]*(?:\s+[A-Z][\w.'’-]*){0,2}\s+"
    r"(?:said|says|told|expects|believes|thinks|noted|announced|on)\b",
    re.IGNORECASE,
)
_REPORTER = re.compile(
    r"\b(?:reporter|journalist|beat writer)\b.{0,100}\b"
    r"(?:observed|wrote|expects|believes|thinks|noted|opined|reported)\b"
    r"|\baccording to\b.{0,80}\b(?:reporter|journalist|beat writer)\b",
    re.IGNORECASE,
)
_REPORTER_RELAY = re.compile(
    r"\b(?:reporter|journalist|beat writer)\b.{0,100}\b"
    r"(?:said|says|told|reported)\b",
    re.IGNORECASE,
)
_REPORTER_OWN_OBSERVATION = re.compile(
    r"\b(?:reporter|journalist|beat writer)\b.{0,100}\b"
    r"(?:observed|wrote|opined|argued|believes|thinks|analysis)\b",
    re.IGNORECASE,
)
_FAN = re.compile(
    r"\b(?:my take|my opinion|as a fan|i think|i believe|i expect|"
    r"i would (?:draft|start|sit|roster)|i['’]m drafting|"
    r"i have him (?:ranked|as)|my (?:draft|roster) take)\b",
    re.IGNORECASE,
)
_OTHER = re.compile(
    r"\b(?:the team|team officials|the organization|organization officials|"
    r"the league|league officials|the NFL|his agent|her agent|their agent|"
    r"the agent)\s+(?:said|says|told|announced|confirmed|stated)\b"
    r"|\b(?:team|league|agent)\s+(?:statement|announcement)\b",
    re.IGNORECASE,
)
_AMBIGUOUS = re.compile(
    r"\b(?:reportedly|apparently|sources say|people say|someone said|"
    r"i heard|rumou?rs?|unconfirmed)\b",
    re.IGNORECASE,
)
_HYPOTHETICAL_COACH = re.compile(
    r"^\s*if\b.{0,80}\b(?:coach|hc)\b.{0,60}\b(?:says|said|told)\b",
    re.IGNORECASE,
)


def _text(value: Any) -> str:
    if value is None or pd.isna(value):
        return ""
    return str(value).strip()


def _without_quoted_spans(value: str) -> str:
    return re.sub(r"“[^”]*(?:”|$)|\"[^\"]*(?:\"|$)", " ", value)


def classify_player_post(record: dict[str, Any] | pd.Series) -> dict[str, Any]:
    """Return one primary source label using only player-targeted context.

    Targeted player context takes priority. Full-post fallback is accepted only
    when upstream confirms exactly one matched player for that post.
    """
    row = dict(record)
    context = _text(row.get("evaluated_player_targeted_context"))
    context_scope = "targeted_context"
    attribution_status = _text(row.get("attribution_status")).lower()
    fallback_is_safe = (
        row.get("source_context_player_safe") is True
        and pd.to_numeric(row.get("matched_players_in_post"), errors="coerce") == 1
    )
    if not context and fallback_is_safe:
        context = _text(row.get("source_text_context"))
        context_scope = "single_player_post_fallback"
    if not context:
        context_scope = "no_player_specific_context"
    if attribution_status == "uncertain":
        return _result(
            row, "unknown", "unknown_uncertain_player_context", (), context_scope,
            True, "upstream marked the player-specific context uncertain",
        )
    if not context:
        return _result(
            row, "unknown", "unknown_no_source_context", (), "no_player_specific_context",
            True, "no safe player-specific source text is available",
        )

    coach = bool(_COACH.search(context)) and not bool(_HYPOTHETICAL_COACH.search(context))
    reporter = bool(_REPORTER.search(context))
    reporter_relay = bool(_REPORTER_RELAY.search(context))
    reporter_own = bool(_REPORTER_OWN_OBSERVATION.search(context))
    fan_context = _without_quoted_spans(context)
    fan = bool(_FAN.search(fan_context))
    other = _other_source(context, row)

    # A reporter relaying an explicitly attributed coach statement is not a
    # second source unless the text also identifies the reporter's own analysis.
    if coach and reporter_relay and not reporter_own:
        reporter = False
    elif reporter_relay and not coach:
        reporter = True

    evidence = tuple(
        name for name, found in (
            ("coach", coach), ("reporter", reporter), ("fan", fan), ("other", other)
        ) if found
    )
    if len(evidence) > 1:
        return _result(
            row, "mixed", "multiple_supported_sources", evidence, context_scope,
            False, "multiple source categories have explicit targeted evidence",
        )
    if evidence:
        category = evidence[0]
        return _result(
            row, category, f"explicit_{category}_attribution", evidence,
            context_scope, False, "",
        )
    if _AMBIGUOUS.search(context):
        return _result(
            row, "unknown", "ambiguous_attribution", (), context_scope,
            True, "vague or explicitly unconfirmed attribution",
        )
    return _result(
        row, "unknown", "no_explicit_attribution", (), context_scope,
        False, "no supported originating-source attribution",
    )


def _other_source(context: str, row: dict[str, Any]) -> bool:
    if _OTHER.search(context):
        return True
    player_name = _text(row.get("canonical_name"))
    if not player_name:
        return False
    unquoted_context = _without_quoted_spans(context)
    player_statement = re.compile(
        r"(?<!\w)" + re.escape(player_name) + r"(?!\w)"
        r"(?:\s*,?\s*(?:QB|RB|WR|TE|quarterback|running back|wide receiver|tight end))?"
        r"\s*[,:\-]?\s*"
        r"(?:said|says|told|announced|confirmed|stated)\b",
        re.IGNORECASE,
    )
    return bool(player_statement.search(unquoted_context))


def _result(
    row: dict[str, Any],
    category: str,
    rule_id: str,
    evidence: Iterable[str],
    scope: str,
    ambiguous: bool,
    reason: str,
) -> dict[str, Any]:
    return {
        **row,
        "source_category": category,
        "source_rule_id": f"{RULE_VERSION}:{rule_id}",
        "source_attribution_method": "deterministic_targeted_context_rules",
        "source_evidence_categories": "|".join(evidence),
        "source_context_scope": scope,
        "source_attribution_ambiguous": ambiguous,
        "source_uncertainty_reason": reason,
    }


def classify_player_posts(
    records: pd.DataFrame,
    development_seasons: Iterable[int] = (2023, 2024),
) -> pd.DataFrame:
    """Classify a unique player-post table while preserving all input fields."""
    required = set(PLAYER_POST_KEYS) | {
        "evaluated_player_targeted_context", "season",
    }
    missing = required.difference(records.columns)
    if missing:
        raise KeyError(f"Missing source-classification columns: {sorted(missing)}")
    seasons = {int(season) for season in development_seasons}
    observed = set(pd.to_numeric(records["season"], errors="raise").astype(int))
    if not observed.issubset(seasons):
        raise ValueError(f"Unexpected season(s): {sorted(observed.difference(seasons))}")
    keys = records[list(PLAYER_POST_KEYS)]
    if keys.isna().any().any() or any(
        keys[column].astype(str).str.strip().eq("").any() for column in PLAYER_POST_KEYS
    ):
        raise ValueError("Player-post keys must be nonmissing and nonempty.")
    if records.duplicated(list(PLAYER_POST_KEYS)).any():
        raise ValueError("Player-post keys must be unique.")

    output = pd.DataFrame(
        [classify_player_post(row) for row in records.to_dict("records")],
        index=records.index,
    )
    if len(output) != len(records) or not output[list(PLAYER_POST_KEYS)].equals(
        records[list(PLAYER_POST_KEYS)]
    ):
        raise AssertionError("Source classification changed player-post identity.")
    if not output["source_category"].isin(SOURCE_CATEGORIES).all():
        raise AssertionError("Invalid source category produced.")
    return output
