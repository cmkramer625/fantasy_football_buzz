"""Controlled 2025 holdout processing after the development methodology is frozen."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd

from scripts.player_matching import match_posts
from scripts.player_matching import load_eligibility
from scripts.sentiment_analysis import build_sentiment_dataset, validate_season_windows
from scripts.source_classification import classify_player_posts
from scripts.player_season_features import build_player_season_features
from scripts.outcome_integration import integrate_player_seasons
from scripts.predictive_modeling import (
    ADP_FEATURE_COLUMNS,
    evaluate_holdout,
    freeze_feature_columns,
)


ROOT = Path(__file__).resolve().parents[1]
HOLDOUT_SEASON = 2025
HOLDOUT_WINDOW = ("2025-05-01", "2025-09-04")
FREEZE_PATH = ROOT / "docs" / "Methodology_Freeze_2023_2024.json"


def assert_methodology_frozen(root: Path = ROOT) -> dict[str, Any]:
    path = root / "docs" / "Methodology_Freeze_2023_2024.json"
    if not path.is_file():
        raise FileExistsError("2023–2024 methodology freeze is missing.")
    freeze = json.loads(path.read_text())
    gates = freeze["holdout_gates"]
    if not all((
        gates["development_validation_complete"],
        gates["2025_not_used_for_feature_selection"],
        gates["2025_not_used_for_C_selection"],
    )):
        raise PermissionError("The 2025 holdout gate is not satisfied.")
    if freeze["holdout_season"] != HOLDOUT_SEASON:
        raise ValueError("Freeze does not authorize 2025 holdout processing.")
    return freeze


def load_holdout_posts(root: Path = ROOT) -> pd.DataFrame:
    start, end = HOLDOUT_WINDOW
    frames = []
    for subreddit in ("DynastyFF", "fantasyfootball"):
        path = root / "reddit_output" / f"{subreddit}_posts_{start}_{end}.csv"
        if not path.is_file():
            raise FileNotFoundError(f"Missing 2025 holdout Reddit file: {path}.")
        frame = pd.read_csv(path)
        frame["season"] = HOLDOUT_SEASON
        frame["subreddit"] = subreddit
        frame["source_file"] = path.name
        frames.append(frame)
    posts = pd.concat(frames, ignore_index=True)
    posts["id"] = posts["id"].astype(str)
    posts["title"] = posts["title"].fillna("").astype(str)
    posts["selftext"] = posts["selftext"].fillna("").astype(str)
    posts["created_utc_parsed"] = pd.to_datetime(
        posts["created_utc"], unit="s", utc=True, errors="raise"
    )
    validate_season_windows(
        posts,
        {HOLDOUT_SEASON: HOLDOUT_WINDOW},
        "season",
        "created_utc_parsed",
    )
    return posts


def build_holdout_player_posts(root: Path = ROOT) -> pd.DataFrame:
    posts = load_holdout_posts(root)
    post_records = [
        {
            "season": HOLDOUT_SEASON,
            "reddit_post_id": str(row["id"]),
            "subreddit": str(row["subreddit"]),
            "title": str(row["title"]),
            "body": str(row["selftext"]),
            "created_utc": int(row["created_utc"]),
            "url": "" if pd.isna(row["url"]) else str(row["url"]),
        }
        for row in posts.to_dict("records")
    ]
    matched = match_posts(post_records, seasons=(HOLDOUT_SEASON,))
    pairs = pd.DataFrame(matched["player_post_matches"])
    occurrences = pd.DataFrame(matched["occurrences"])
    sentiment = pd.DataFrame(build_sentiment_dataset(
        pairs.to_dict("records"),
        occurrences.to_dict("records"),
        posts.to_dict("records"),
        allowed_seasons=(HOLDOUT_SEASON,),
    ))
    if sentiment.empty:
        return sentiment
    sentiment["original_post_timestamp"] = pd.to_datetime(
        sentiment["original_post_timestamp"], utc=True, errors="raise"
    )
    validate_season_windows(
        sentiment,
        {HOLDOUT_SEASON: HOLDOUT_WINDOW},
        "season",
        "original_post_timestamp",
    )
    return sentiment


def build_holdout_features(
    player_posts: pd.DataFrame,
    root: Path = ROOT,
) -> pd.DataFrame:
    if player_posts.empty:
        raise ValueError("2025 holdout has no matched player-post records.")
    raw_posts = load_holdout_posts(root)
    raw = raw_posts[["season", "subreddit", "id", "title", "selftext"]].copy()
    raw = raw.rename(columns={"id": "reddit_post_id"})
    raw["reddit_post_id"] = raw["reddit_post_id"].astype(str)
    source_input = player_posts.merge(
        raw,
        on=["season", "subreddit", "reddit_post_id"],
        how="left",
        validate="many_to_one",
        indicator=True,
    )
    if not source_input["_merge"].eq("both").all():
        raise ValueError("A 2025 player-post key lacks source text.")
    target_missing = source_input["evaluated_player_targeted_context"].fillna("").str.strip().eq("")
    single_player = source_input["matched_players_in_post"].fillna(0).astype(int).eq(1)
    not_uncertain = ~source_input["attribution_status"].eq("uncertain")
    has_text = source_input["title"].fillna("").str.strip().ne("") | source_input["selftext"].fillna("").str.strip().ne("")
    fallback = target_missing & single_player & not_uncertain & has_text
    source_input["source_context_player_safe"] = fallback
    source_input["source_text_context"] = ""
    source_input.loc[fallback, "source_text_context"] = (
        source_input.loc[fallback, "title"].fillna("").str.cat(
            source_input.loc[fallback, "selftext"].fillna(""),
            sep="\n\n",
        )
    )
    source_input = source_input.drop(columns=["_merge", "title", "selftext"])
    classified = classify_player_posts(
        source_input,
        development_seasons=(HOLDOUT_SEASON,),
    )
    eligible_rows, _ = load_eligibility((HOLDOUT_SEASON,))
    eligible = pd.DataFrame(eligible_rows).rename(columns={"player_selection": "name"})
    features = build_player_season_features(
        classified,
        eligible,
        season_windows={HOLDOUT_SEASON: HOLDOUT_WINDOW},
        development_seasons=(HOLDOUT_SEASON,),
    )
    return features


def run_holdout(root: Path = ROOT) -> dict[str, Any]:
    freeze = assert_methodology_frozen(root)
    player_posts = build_holdout_player_posts(root)
    features = build_holdout_features(player_posts, root)
    integrated = integrate_player_seasons(
        features,
        (HOLDOUT_SEASON,),
        root / "yahoo_adp_output",
        root / "nfl_output",
    )

    development = pd.read_parquet(
        root / "data/integration_output/player_season_integrated_2023_2024.parquet"
    )
    text_columns = freeze_feature_columns()
    baseline = evaluate_holdout(
        development,
        integrated,
        ADP_FEATURE_COLUMNS,
        selected_c=freeze["holdout_process"]["baseline_fixed_C"],
    )
    text_adp = evaluate_holdout(
        development,
        integrated,
        tuple(ADP_FEATURE_COLUMNS) + tuple(text_columns),
        selected_c=freeze["holdout_process"]["text_plus_adp_fixed_C"],
    )
    output_dir = root / "data" / "holdout_output"
    output_dir.mkdir(parents=True, exist_ok=True)
    player_posts.to_parquet(output_dir / "player_post_sentiment_2025.parquet", index=False)
    features.to_parquet(output_dir / "player_season_features_2025.parquet", index=False)
    integrated.to_parquet(output_dir / "player_season_integrated_2025.parquet", index=False)
    return {
        "freeze": freeze["freeze_version"],
        "player_post_count": len(player_posts),
        "feature_rows": len(features),
        "integrated_rows": len(integrated),
        "baseline": baseline,
        "text_plus_adp": text_adp,
    }
