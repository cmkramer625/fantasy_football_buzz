"""Reusable player-targeted sentiment processing for Notebook 06."""

from __future__ import annotations

import math
import re
from collections import defaultdict
from typing import Iterable, Mapping, Any

import pandas as pd
from afinn import Afinn
from textblob import TextBlob
from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer


VADER = SentimentIntensityAnalyzer()
AFINN = Afinn(emoticons=True)

URL_PATTERN = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
MARKDOWN_LINK_PATTERN = re.compile(r"\[([^\]]+)\]\([^)]*\)")
HTML_PATTERN = re.compile(r"<[^>]+>")
MARKDOWN_ARTIFACT_PATTERN = re.compile(r"[*_~`>#]+")
PLACEHOLDER_PATTERN = re.compile(
    r"\[(?:removed|deleted)\]|\b(?:removed|deleted)\b",
    re.IGNORECASE,
)


def minimize_sentiment_text(text: Any) -> str:
    """Clean Reddit text lightly while preserving punctuation and negation."""
    if text is None:
        return ""
    value = "" if hasattr(text, "__float__") and not isinstance(text, str) else str(text)
    if not value or value.lower().strip() in {"nan", "none", "null"}:
        return ""
    value = MARKDOWN_LINK_PATTERN.sub(r"\1", value)
    value = URL_PATTERN.sub(" ", value)
    value = HTML_PATTERN.sub(" ", value)
    value = PLACEHOLDER_PATTERN.sub(" ", value)
    value = MARKDOWN_ARTIFACT_PATTERN.sub(" ", value)
    value = re.sub(r"[ \t]+", " ", value)
    value = re.sub(r"\n[ \t]*\n+", "\n\n", value)
    return value.strip()


def vader_class(score: float | None) -> str:
    if score is None:
        return "unavailable"
    if score >= 0.05:
        return "positive"
    if score <= -0.05:
        return "negative"
    return "neutral"


def sign_class(score: float | None) -> str:
    if score is None:
        return "unavailable"
    if score > 0:
        return "positive"
    if score < 0:
        return "negative"
    return "neutral"


def classification_agreement(
    left: Iterable[Any],
    right: Iterable[Any],
) -> dict[str, int | float | None]:
    """Compare labels on one shared set of rows with both labels available."""
    left_values = list(left)
    right_values = list(right)
    if len(left_values) != len(right_values):
        raise ValueError("Classification sequences must have equal lengths.")

    comparable = [
        (left_value, right_value)
        for left_value, right_value in zip(left_values, right_values, strict=True)
        if pd.notna(left_value)
        and pd.notna(right_value)
        and str(left_value).strip().lower() not in {"", "unavailable"}
        and str(right_value).strip().lower() not in {"", "unavailable"}
    ]
    comparable_count = len(comparable)
    agreement_count = sum(left_value == right_value for left_value, right_value in comparable)
    return {
        "agree": agreement_count,
        "comparable_records": comparable_count,
        "agreement_rate": agreement_count / comparable_count if comparable_count else None,
    }


def validate_season_windows(
    records: pd.DataFrame,
    windows: Mapping[int, tuple[str, str]],
    season_column: str,
    timestamp_column: str,
) -> None:
    """Require timestamps to follow the established season windows [start, end)."""
    if season_column not in records or timestamp_column not in records:
        raise KeyError(f"Expected columns {season_column!r} and {timestamp_column!r}.")

    timestamps = pd.to_datetime(records[timestamp_column], utc=True, errors="coerce")
    seasons = pd.to_numeric(records[season_column], errors="coerce")
    invalid = timestamps.isna() | seasons.isna()
    for season, (start_date, end_date) in windows.items():
        season_mask = seasons.eq(season)
        invalid |= season_mask & (
            timestamps.lt(pd.Timestamp(start_date, tz="UTC"))
            | timestamps.ge(pd.Timestamp(end_date, tz="UTC"))
        )
    invalid |= ~seasons.isin(windows.keys())
    if invalid.any():
        bad_rows = records.loc[invalid, [season_column, timestamp_column]].head(3).to_dict("records")
        raise ValueError(
            f"{int(invalid.sum())} records fall outside the established season windows "
            f"or have invalid timestamps; examples: {bad_rows}"
        )


def score_text(text: str) -> dict[str, float | str | None]:
    """Score one usable text with VADER, TextBlob, and raw AFINN."""
    cleaned = minimize_sentiment_text(text)
    if not cleaned:
        return {
            "vader_compound": None,
            "textblob_polarity": None,
            "afinn_score": None,
            "vader_class": "unavailable",
            "textblob_class": "unavailable",
            "afinn_class": "unavailable",
            "sentiment_available": False,
        }
    vader_score = float(VADER.polarity_scores(cleaned)["compound"])
    textblob_score = float(TextBlob(cleaned).sentiment.polarity)
    afinn_score = float(AFINN.score(cleaned))
    scores = (vader_score, textblob_score, afinn_score)
    if not all(math.isfinite(value) for value in scores):
        raise ValueError("Sentiment scores must be finite.")
    if not -1 <= vader_score <= 1:
        raise ValueError("VADER compound score is outside [-1, 1].")
    if not -1 <= textblob_score <= 1:
        raise ValueError("TextBlob polarity is outside [-1, 1].")
    return {
        "vader_compound": vader_score,
        "textblob_polarity": textblob_score,
        "afinn_score": afinn_score,
        "vader_class": vader_class(vader_score),
        "textblob_class": sign_class(textblob_score),
        "afinn_class": sign_class(afinn_score),
        "sentiment_available": True,
    }


def _sentence_spans(text: str) -> list[tuple[int, int, str]]:
    """Split original location text into sentence or paragraph spans."""
    if not text:
        return []
    pattern = re.compile(r".*?(?:[.!?]+(?=\s|$)|\n+|$)", re.DOTALL)
    spans = []
    for match in pattern.finditer(text):
        start, end = match.span()
        if start == end:
            continue
        value = text[start:end].strip()
        if value:
            absolute_start = start + len(text[start:end]) - len(text[start:end].lstrip())
            absolute_end = start + len(value)
            spans.append((absolute_start, absolute_end, value))
    return spans


def _clause_spans(sentence: str, sentence_start: int) -> list[tuple[int, int, str]]:
    """Conservatively split only on paragraph breaks, semicolons, or strong transitions."""
    boundary = re.compile(
        r"(?:[;\n]+|\s+(?:but|however|whereas|versus|vs\.?|while)\s+)",
        re.IGNORECASE,
    )
    boundaries = [0]
    for match in boundary.finditer(sentence):
        boundaries.append(match.start())
        boundaries.append(match.end())
    boundaries.append(len(sentence))
    boundaries = sorted(set(boundary for boundary in boundaries if 0 <= boundary <= len(sentence)))
    clauses = []
    for left, right in zip(boundaries, boundaries[1:]):
        value = sentence[left:right].strip()
        if not value:
            continue
        relative_start = left + len(sentence[left:right]) - len(sentence[left:right].lstrip())
        absolute_start = sentence_start + relative_start
        absolute_end = absolute_start + len(value)
        clauses.append((absolute_start, absolute_end, value))
    return clauses


def _unique_segments(segments: Iterable[str]) -> list[str]:
    unique: list[str] = []
    seen: set[str] = set()
    for segment in segments:
        cleaned = minimize_sentiment_text(segment)
        key = re.sub(r"\s+", " ", cleaned).strip().lower()
        if cleaned and key not in seen:
            seen.add(key)
            unique.append(cleaned)
    return unique


def extract_player_targeted_context(
    player_post: Mapping[str, Any],
    occurrences: Iterable[Mapping[str, Any]],
) -> dict[str, Any]:
    """Extract conservative player-specific context using original matcher offsets."""
    target_id = str(player_post["yahoo_player_id"])
    player_occurrences = [
        row for row in occurrences
        if str(row["yahoo_player_id"]) == target_id
    ]
    title = "" if player_post.get("original_title") is None else str(player_post["original_title"])
    body = "" if player_post.get("original_body") is None else str(player_post["original_body"])

    if not player_occurrences:
        return {
            "evaluated_player_targeted_context": None,
            "context_extraction_method": "missing_target_occurrence",
            "selected_context_segment_count": 0,
            "attribution_status": "missing_usable_text",
        }

    distinct_players = {
        str(row["yahoo_player_id"]) for row in occurrences
    }
    selected: list[str] = []

    location_text = {"title": title, "body": body}
    for location in ("title", "body"):
        text = location_text[location]
        if not text:
            continue
        location_occurrences = [
            row for row in occurrences
            if row["location"] == location
        ]
        for sentence_start, sentence_end, sentence in _sentence_spans(text):
            sentence_occurrences = [
                row for row in location_occurrences
                if row["offset_start"] < sentence_end
                and row["offset_end"] > sentence_start
            ]
            sentence_player_ids = {
                str(row["yahoo_player_id"]) for row in sentence_occurrences
            }
            if target_id not in sentence_player_ids:
                continue
            if len(sentence_player_ids) == 1:
                selected.append(sentence)
                continue
            if len(sentence_player_ids) > 1:
                found_clause = False
                for clause_start, clause_end, clause in _clause_spans(sentence, sentence_start):
                    clause_occurrences = [
                        row for row in sentence_occurrences
                        if row["offset_start"] < clause_end
                        and row["offset_end"] > clause_start
                    ]
                    clause_ids = {
                        str(row["yahoo_player_id"]) for row in clause_occurrences
                    }
                    if clause_ids == {target_id}:
                        selected.append(clause)
                        found_clause = True
                if not found_clause:
                    # Preserve the row but never assign the shared sentence indiscriminately.
                    return {
                        "evaluated_player_targeted_context": None,
                        "context_extraction_method": "shared_sentence_uncertain",
                        "selected_context_segment_count": 0,
                        "attribution_status": "uncertain",
                    }

    selected = _unique_segments(selected)
    if not selected:
        title_text = minimize_sentiment_text(title)
        body_text = minimize_sentiment_text(body)
        if title_text and not body_text and len(distinct_players) == 1:
            selected = [title_text]
        elif title_text and len(distinct_players) == 1:
            selected = [title_text]
    if not selected:
        return {
            "evaluated_player_targeted_context": None,
            "context_extraction_method": "no_defensible_context",
            "selected_context_segment_count": 0,
            "attribution_status": "missing_usable_text",
        }
    method = "sentence_target_match"
    if len(player_occurrences) == 1 and len(selected) == 1:
        method = "single_occurrence_sentence"
    elif len(selected) > 1:
        method = "deduplicated_sentence_segments"
    return {
        "evaluated_player_targeted_context": "\n\n".join(selected),
        "context_extraction_method": method,
        "selected_context_segment_count": len(selected),
        "attribution_status": "available",
    }


def aggregate_segment_scores(segments: Iterable[str]) -> dict[str, float | str | bool | None]:
    """Average segment-level scores; preserve unavailable as missing values."""
    segment_scores = [score_text(segment) for segment in segments]
    available = [row for row in segment_scores if row["sentiment_available"]]
    if not available:
        unavailable = score_text("")
        unavailable["segment_count"] = 0
        return unavailable
    vader_values = [float(row["vader_compound"]) for row in available]
    textblob_values = [float(row["textblob_polarity"]) for row in available]
    afinn_values = [float(row["afinn_score"]) for row in available]
    vader_score = sum(vader_values) / len(vader_values)
    textblob_score = sum(textblob_values) / len(textblob_values)
    afinn_score = sum(afinn_values) / len(afinn_values)
    return {
        "vader_compound": vader_score,
        "textblob_polarity": textblob_score,
        "afinn_score": afinn_score,
        "vader_class": vader_class(vader_score),
        "textblob_class": sign_class(textblob_score),
        "afinn_class": sign_class(afinn_score),
        "sentiment_available": True,
        "segment_count": len(available),
    }


def build_sentiment_dataset(
    player_post_matches: Iterable[Mapping[str, Any]],
    occurrences: Iterable[Mapping[str, Any]],
    post_lookup: Iterable[Mapping[str, Any]],
    allowed_seasons: Iterable[int] = (2023, 2024),
) -> list[dict[str, Any]]:
    """Build one deterministic sentiment record per accepted player-post key."""
    allowed_seasons = tuple(int(season) for season in allowed_seasons)
    pairs = list(player_post_matches)
    occurrence_rows = list(occurrences)
    occurrence_by_key: defaultdict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
    for occurrence in occurrence_rows:
        key = (
            occurrence["season"],
            str(occurrence["subreddit"]),
            str(occurrence["reddit_post_id"]),
            str(occurrence["yahoo_player_id"]),
        )
        occurrence_by_key[key].append(dict(occurrence))

    lookup: dict[tuple[Any, ...], dict[str, Any]] = {}
    for post in post_lookup:
        lookup[(int(post["season"]), str(post["subreddit"]), str(post["id"]))] = dict(post)

    post_lookup_by_location: defaultdict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
    for occurrence in occurrence_rows:
        key = (
            occurrence["season"],
            str(occurrence["subreddit"]),
            str(occurrence["reddit_post_id"]),
        )
        post_lookup_by_location[key].append(dict(occurrence))

    output: list[dict[str, Any]] = []
    for pair in pairs:
        season = int(pair["season"])
        if season not in allowed_seasons:
            raise ValueError(
                f"Sentiment processing does not permit holdout or unknown season {season}; "
                f"allowed seasons: {allowed_seasons}."
            )
        subreddit = str(pair["subreddit"])
        post_id = str(pair["reddit_post_id"])
        player_id = str(pair["yahoo_player_id"])
        pair_key = (season, subreddit, post_id, player_id)
        player_occurrences = occurrence_by_key[pair_key]
        all_post_occurrences = post_lookup_by_location[(season, subreddit, post_id)]
        context = extract_player_targeted_context(pair, all_post_occurrences)
        if context["attribution_status"] == "available":
            segments = context["evaluated_player_targeted_context"].split("\n\n")
            targeted = aggregate_segment_scores(segments)
        else:
            targeted = score_text("")

        title = "" if pair.get("original_title") is None else str(pair["original_title"])
        body = "" if pair.get("original_body") is None else str(pair["original_body"])
        whole_text = "\n\n".join(
            value for value in (minimize_sentiment_text(title), minimize_sentiment_text(body)) if value
        )
        whole = score_text(whole_text)
        post = lookup.get((season, subreddit, post_id), {})
        created_utc = post.get("created_utc")
        created = pd_timestamp(created_utc)

        record = {
            "season": season,
            "subreddit": subreddit,
            "reddit_post_id": post_id,
            "yahoo_player_id": player_id,
            "canonical_name": pair["canonical_name"],
            "position": pair["position"],
            "original_post_timestamp": created,
            "created_utc": created_utc,
            "post_url": post.get("reddit_link") or post.get("url"),
            "flair": post.get("link_flair_text"),
            "player_mention_count": int(pair["occurrence_count"]),
            "matched_players_in_post": len({
                str(row["yahoo_player_id"]) for row in all_post_occurrences
            }),
            "body_available": bool(minimize_sentiment_text(body)),
            "title_only": bool(minimize_sentiment_text(title)) and not bool(minimize_sentiment_text(body)),
            "evaluated_player_targeted_context": context["evaluated_player_targeted_context"],
            "context_extraction_method": context["context_extraction_method"],
            "selected_context_segment_count": context["selected_context_segment_count"],
            "attribution_status": context["attribution_status"],
            "sentiment_available": targeted["sentiment_available"],
            "vader_compound": targeted["vader_compound"],
            "textblob_polarity": targeted["textblob_polarity"],
            "afinn_score": targeted["afinn_score"],
            "vader_class": targeted["vader_class"],
            "textblob_class": targeted["textblob_class"],
            "afinn_class": targeted["afinn_class"],
            "whole_post_vader_compound": whole["vader_compound"],
            "whole_post_textblob_polarity": whole["textblob_polarity"],
            "whole_post_afinn_score": whole["afinn_score"],
            "whole_post_vader_class": whole["vader_class"],
            "whole_post_textblob_class": whole["textblob_class"],
            "whole_post_afinn_class": whole["afinn_class"],
            "whole_post_sentiment_available": whole["sentiment_available"],
        }
        output.append(record)

    unique_keys = {
        (row["season"], row["subreddit"], row["reddit_post_id"], row["yahoo_player_id"])
        for row in output
    }
    if len(unique_keys) != len(output):
        raise ValueError("Player-post output contains duplicate keys.")
    return output


def pd_timestamp(created_utc: Any):
    """Convert an epoch timestamp to a UTC pandas Timestamp without look-ahead."""
    if created_utc is None:
        return None
    try:
        return pd.to_datetime(created_utc, unit="s", utc=True)
    except (TypeError, ValueError):
        return None
