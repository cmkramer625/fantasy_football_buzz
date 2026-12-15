"""Player-season aggregation for source-aware preseason Reddit features."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from typing import Any

import numpy as np
import pandas as pd

from scripts.source_classification import PLAYER_POST_KEYS, SOURCE_CATEGORIES


SOURCE_FEATURE_CATEGORIES = ("coach", "reporter", "fan", "other", "mixed", "unknown")

DEFAULT_SEASON_WINDOWS = {
    2023: ("2023-05-01", "2023-09-07"),
    2024: ("2024-05-01", "2024-09-05"),
}
LATE_WINDOW_DAYS = 14


def _identifier(value: Any) -> str:
    if pd.isna(value):
        return ""
    text = str(value).strip()
    return text[:-2] if text.endswith(".0") and text[:-2].isdigit() else text


def _eligible_population(
    eligible: pd.DataFrame,
) -> pd.DataFrame:
    required = {"season", "player_id", "name", "position"}
    missing = required.difference(eligible.columns)
    if missing:
        raise KeyError(f"Missing eligible-population columns: {sorted(missing)}")
    population = eligible.rename(
        columns={"player_id": "yahoo_player_id", "name": "canonical_name"}
    )[["season", "yahoo_player_id", "canonical_name", "position"]].copy()
    population["season"] = pd.to_numeric(population["season"], errors="raise").astype(int)
    population["yahoo_player_id"] = population["yahoo_player_id"].map(_identifier)
    population_keys = population[["season", "yahoo_player_id"]]
    if population_keys.isna().any().any() or population_keys[
        "yahoo_player_id"
    ].str.strip().eq("").any():
        raise ValueError("Eligible player-season keys must be nonmissing and nonempty.")
    if population.duplicated(["season", "yahoo_player_id"]).any():
        raise ValueError("Eligible player-season keys must be unique.")
    return population


def build_player_season_features(
    classified_posts: pd.DataFrame,
    eligible: pd.DataFrame,
    season_windows: Mapping[int, tuple[str, str]] = DEFAULT_SEASON_WINDOWS,
    development_seasons: Iterable[int] = (2023, 2024),
) -> pd.DataFrame:
    """Aggregate targeted posts onto the authoritative eligible population.

    Windows use UTC timestamps and half-open season intervals [start, end).
    The late-preseason window is [cutoff - 14 days, cutoff), where cutoff is
    the season's established exclusive end date.
    """
    seasons = {int(season) for season in development_seasons}
    population = _eligible_population(eligible)
    posts = classified_posts.copy()
    required = set(PLAYER_POST_KEYS) | {
        "vader_compound", "sentiment_available", "vader_class",
        "original_post_timestamp", "source_category", "player_mention_count",
    }
    missing = required.difference(posts.columns)
    if missing:
        raise KeyError(f"Missing classified-post columns: {sorted(missing)}")
    posts["season"] = pd.to_numeric(posts["season"], errors="raise").astype(int)
    population_seasons = set(population["season"])
    post_seasons = set(posts["season"])
    if not population_seasons.issubset(seasons) or not post_seasons.issubset(seasons):
        raise ValueError("Feature aggregation received an unintended season.")
    if not post_seasons.issubset(population_seasons):
        raise ValueError("Posts contain seasons absent from the eligible population.")
    posts["yahoo_player_id"] = posts["yahoo_player_id"].map(_identifier)
    post_keys = posts[list(PLAYER_POST_KEYS)]
    if post_keys.isna().any().any() or any(
        post_keys[column].astype(str).str.strip().eq("").any()
        for column in PLAYER_POST_KEYS
    ):
        raise ValueError("Player-post keys must be nonmissing and nonempty.")
    if posts.duplicated(list(PLAYER_POST_KEYS)).any():
        raise ValueError("Player-post keys must be unique.")
    if not posts["source_category"].isin(SOURCE_CATEGORIES).all():
        raise ValueError("Invalid source category in classified posts.")
    if not posts["sentiment_available"].isin([True, False]).all():
        raise ValueError("Sentiment availability must be boolean.")
    available = posts["sentiment_available"].astype(bool)
    if posts.loc[available, "vader_compound"].isna().any() or posts.loc[
        ~available, "vader_compound"
    ].notna().any():
        raise ValueError("VADER scores do not reconcile with sentiment availability.")
    if not posts.loc[available, "vader_compound"].between(-1, 1).all():
        raise ValueError("Available VADER scores must be within [-1, 1].")
    valid_classes = {"positive", "negative", "neutral", "unavailable"}
    if not posts["vader_class"].isin(valid_classes).all():
        raise ValueError("Unexpected VADER sentiment class.")
    if not posts.loc[available, "vader_class"].isin(
        {"positive", "negative", "neutral"}
    ).all() or not posts.loc[~available, "vader_class"].eq("unavailable").all():
        raise ValueError("VADER classes do not reconcile with availability.")
    if not posts["player_mention_count"].ge(0).all():
        raise ValueError("Mention occurrences must be nonnegative.")

    posts["original_post_timestamp"] = pd.to_datetime(
        posts["original_post_timestamp"], utc=True, errors="coerce"
    )
    if posts["original_post_timestamp"].isna().any():
        raise ValueError("Post timestamps must be valid.")
    if not set(season_windows).issuperset(seasons):
        raise ValueError("A season window is required for every development season.")
    posts["late_preseason"] = False
    for season in seasons:
        start, cutoff = season_windows[season]
        start_at = pd.Timestamp(start, tz="UTC")
        cutoff_at = pd.Timestamp(cutoff, tz="UTC")
        mask = posts["season"].eq(season)
        times = posts.loc[mask, "original_post_timestamp"]
        if (times.lt(start_at) | times.ge(cutoff_at)).any():
            raise ValueError(f"Season {season} timestamps fall outside [{start}, {cutoff}).")
        posts.loc[mask, "late_preseason"] = times.ge(
            cutoff_at - pd.Timedelta(days=LATE_WINDOW_DAYS)
        ) & times.lt(cutoff_at)

    matched = posts[["season", "yahoo_player_id"]].drop_duplicates().merge(
        population[["season", "yahoo_player_id"]],
        on=["season", "yahoo_player_id"],
        how="left",
        indicator=True,
        validate="one_to_one",
    )
    if matched["_merge"].eq("right_only").any():
        raise ValueError("Unexpected player-season aggregate keys.")
    if matched["_merge"].eq("left_only").any():
        raise ValueError("Posts contain player-season keys outside the eligible population.")

    rows: list[dict[str, Any]] = []
    grouped = {
        key: frame
        for key, frame in posts.groupby(
            ["season", "yahoo_player_id"], observed=True, sort=False
        )
    }
    for row in population.to_dict("records"):
        key = (row["season"], row["yahoo_player_id"])
        group = grouped.get(key, posts.iloc[0:0])
        post_count = len(group)
        sentiment_rows = group.loc[group["sentiment_available"].astype(bool)]
        available_count = len(sentiment_rows)
        features: dict[str, Any] = {
            **row,
            "post_count": post_count,
            "log_post_count": math.log1p(post_count),
            "has_discussion": int(post_count > 0),
            "player_mention_count": int(group["player_mention_count"].sum()),
            "vader_mean": sentiment_rows["vader_compound"].mean(),
            "sentiment_available_count": available_count,
            "sentiment_coverage": available_count / post_count if post_count else np.nan,
            "positive_sentiment_share": (
                sentiment_rows["vader_class"].eq("positive").mean()
                if available_count else np.nan
            ),
            "negative_sentiment_share": (
                sentiment_rows["vader_class"].eq("negative").mean()
                if available_count else np.nan
            ),
            "neutral_sentiment_share": (
                sentiment_rows["vader_class"].eq("neutral").mean()
                if available_count else np.nan
            ),
            "late_preseason_post_count": int(group["late_preseason"].sum()),
            "late_preseason_post_share": (
                float(group["late_preseason"].mean()) if post_count else np.nan
            ),
        }
        for source in SOURCE_FEATURE_CATEGORIES:
            count = int(group["source_category"].eq(source).sum())
            features[f"{source}_post_count"] = count
            features[f"{source}_post_share"] = count / post_count if post_count else np.nan
        for source in ("coach", "reporter", "fan"):
            source_sentiment = group.loc[
                group["source_category"].eq(source)
                & group["sentiment_available"].astype(bool)
            ]
            features[f"{source}_vader_mean"] = source_sentiment["vader_compound"].mean()
            features[f"{source}_sentiment_available_count"] = len(source_sentiment)
        rows.append(features)

    output = pd.DataFrame(rows)
    if len(output) != len(population) or output.duplicated(
        ["season", "yahoo_player_id"]
    ).any():
        raise AssertionError("Output must contain one row per eligible player-season.")
    count_columns = ["post_count", "player_mention_count", "sentiment_available_count",
                     "late_preseason_post_count"] + [
        f"{source}_post_count" for source in SOURCE_FEATURE_CATEGORIES
    ] + [f"{source}_sentiment_available_count" for source in ("coach", "reporter", "fan")]
    if not output[count_columns].apply(lambda col: col.ge(0).all()).all():
        raise AssertionError("Count features must be nonnegative.")
    if not output["has_discussion"].isin([0, 1]).all() or not output[
        "has_discussion"
    ].eq(output["post_count"].gt(0).astype(int)).all():
        raise AssertionError("has_discussion must be a binary indicator of post_count.")
    category_counts = [f"{source}_post_count" for source in SOURCE_FEATURE_CATEGORIES]
    if not output[category_counts].sum(axis=1).eq(output["post_count"]).all():
        raise AssertionError("Source counts do not sum to post_count.")
    ratio_columns = [
        "sentiment_coverage", "positive_sentiment_share", "negative_sentiment_share",
        "neutral_sentiment_share", "late_preseason_post_share",
        *(f"{source}_post_share" for source in SOURCE_FEATURE_CATEGORIES),
    ]
    for column in ratio_columns:
        if not output[column].dropna().between(0, 1).all():
            raise AssertionError(f"{column} must remain within [0, 1].")
    score_columns = ["vader_mean"] + [f"{source}_vader_mean" for source in ("coach", "reporter", "fan")]
    for column in score_columns:
        if not output[column].dropna().between(-1, 1).all():
            raise AssertionError(f"{column} must remain within [-1, 1].")
    has_posts = output["post_count"].gt(0)
    if not np.allclose(
        output.loc[has_posts, [f"{source}_post_share" for source in SOURCE_FEATURE_CATEGORIES]]
        .sum(axis=1),
        1.0,
    ):
        raise AssertionError("Source shares do not sum to one for observed discussion.")
    has_sentiment = output["sentiment_available_count"].gt(0)
    if not output.loc[has_sentiment, "vader_mean"].notna().all():
        raise AssertionError("Player-seasons with available sentiment must have a mean.")
    if not output.loc[~has_sentiment, "vader_mean"].isna().all():
        raise AssertionError("Player-seasons without available sentiment must retain a missing mean.")
    sentiment_share_columns = [
        "positive_sentiment_share", "negative_sentiment_share", "neutral_sentiment_share"
    ]
    if not np.allclose(
        output.loc[has_sentiment, sentiment_share_columns].sum(axis=1),
        1.0,
    ):
        raise AssertionError("Available sentiment class shares must sum to one.")
    if not output.loc[~has_posts, ratio_columns].isna().all().all():
        raise AssertionError("Ratios with zero denominators must remain missing.")
    if (output["late_preseason_post_count"] > output["post_count"]).any():
        raise AssertionError("Late-preseason count exceeds total post count.")
    for source in ("coach", "reporter", "fan"):
        if (output[f"{source}_sentiment_available_count"] > output[f"{source}_post_count"]).any():
            raise AssertionError(f"{source} sentiment count exceeds source post count.")
        source_mean = output[f"{source}_vader_mean"]
        source_count = output[f"{source}_sentiment_available_count"]
        if not source_mean.loc[source_count.eq(0)].isna().all():
            raise AssertionError(f"{source} mean must be missing without available scores.")
        if not source_mean.loc[source_count.gt(0)].notna().all():
            raise AssertionError(f"{source} mean is required when scores are available.")
    if (output["sentiment_available_count"] > output["post_count"]).any():
        raise AssertionError("Available sentiment count exceeds post count.")
    return output
