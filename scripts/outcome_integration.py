"""Integrate preseason Yahoo ADP and NFL outcomes into player-season features."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import pandas as pd


DEVELOPMENT_SEASONS = (2023, 2024)
POSITIONS = ("QB", "RB", "WR", "TE")
NAME_ALIASES = {
    "hollywood brown": "marquise brown",
    "joshua palmer": "josh palmer",
}


def normalize_name(value: Any) -> str:
    if value is None or pd.isna(value):
        return ""
    text = unicodedata.normalize("NFKD", str(value)).encode("ascii", "ignore").decode()
    text = text.lower().replace(".", "").replace("'", "").replace("’", "")
    text = re.sub(r"\b(jr|sr|ii|iii|iv|v)\b", "", text)
    normalized = " ".join(re.sub(r"[^a-z ]", " ", text).split())
    return NAME_ALIASES.get(normalized, normalized)


def load_adp(season: int, yahoo_dir: Path) -> pd.DataFrame:
    matches = sorted(yahoo_dir.glob(f"adp_{season}_*.csv"))
    if not matches:
        raise FileNotFoundError(f"Missing Yahoo ADP file for season {season}.")
    frame = pd.read_csv(matches[-1])
    required = {
        "season", "pulled_on", "player_id", "name", "position",
        "da_preseason_average_pick",
    }
    missing = required.difference(frame.columns)
    if missing:
        raise KeyError(f"Missing ADP columns: {sorted(missing)}")
    frame["season"] = pd.to_numeric(frame["season"], errors="raise").astype(int)
    if not frame["season"].eq(season).all():
        raise ValueError(f"ADP file contains seasons other than {season}.")
    frame["yahoo_player_id"] = frame["player_id"].map(
        lambda value: str(int(value)) if isinstance(value, float) and value.is_integer()
        else str(value).strip()
    )
    frame["position"] = frame["position"].astype(str).str.strip().str.upper()
    frame["name_key"] = frame["name"].map(normalize_name)
    frame["adp_preseason_pick"] = pd.to_numeric(
        frame["da_preseason_average_pick"], errors="coerce"
    )
    frame["adp_preseason_rank"] = (
        frame.groupby("position", observed=True)["adp_preseason_pick"]
        .rank(method="min", ascending=True)
    )
    frame["adp_provenance_status"] = (
        "unverified_retrospective_pull"
        if str(frame["pulled_on"].dropna().iloc[0]) > "2025-12-31"
        else "snapshot_date_not_after_season"
    )
    if frame["pulled_on"].isna().all():
        raise ValueError("ADP provenance has no pull date.")
    return frame


def load_nfl_outcomes(season: int, nfl_dir: Path) -> pd.DataFrame:
    path = nfl_dir / f"season_ppr_{season}.csv"
    if not path.is_file():
        raise FileNotFoundError(f"Missing NFL outcome file: {path}.")
    frame = pd.read_csv(path)
    required = {
        "player_id", "player_display_name", "position", "games",
        "ppr", "ppr_per_game", "finish_pos_rank", "season", "name_key",
    }
    missing = required.difference(frame.columns)
    if missing:
        raise KeyError(f"Missing NFL outcome columns: {sorted(missing)}")
    frame["season"] = pd.to_numeric(frame["season"], errors="raise").astype(int)
    if not frame["season"].eq(season).all():
        raise ValueError(f"NFL outcome file contains seasons other than {season}.")
    frame["position"] = frame["position"].astype(str).str.strip().str.upper()
    frame["outcome_name_key"] = frame["player_display_name"].map(normalize_name)
    frame["nfl_player_id"] = frame["player_id"].astype(str)
    frame["games"] = pd.to_numeric(frame["games"], errors="coerce")
    frame["ppr"] = pd.to_numeric(frame["ppr"], errors="coerce")
    frame["ppr_per_game"] = pd.to_numeric(frame["ppr_per_game"], errors="coerce")
    frame["finish_pos_rank"] = pd.to_numeric(
        frame["finish_pos_rank"], errors="coerce"
    )
    if frame.duplicated(["season", "nfl_player_id"]).any():
        raise ValueError("NFL outcome player identities are duplicated.")
    return frame


def integrate_player_seasons(
    features: pd.DataFrame,
    seasons: Iterable[int],
    yahoo_dir: Path,
    nfl_dir: Path,
) -> pd.DataFrame:
    """Left-anchor on the feature population and add preseason ADP plus outcomes.

    The left population comes first. Player matching uses stable Yahoo identity
    for ADP, plus normalized name and position for NHL/NFL outcome reconciliation.
    """
    seasons = tuple(int(season) for season in seasons)
    features = features.copy()
    required_features = {"season", "yahoo_player_id", "canonical_name", "position"}
    missing = required_features.difference(features.columns)
    if missing:
        raise KeyError(f"Missing feature join columns: {sorted(missing)}")
    if features.duplicated(["season", "yahoo_player_id"]).any():
        raise ValueError("Feature output has duplicate player-season keys.")

    frames: list[pd.DataFrame] = []
    for season in seasons:
        adp = load_adp(season, yahoo_dir)
        nfl = load_nfl_outcomes(season, nfl_dir)
        feature_group = features.loc[features["season"].eq(season)].copy()
        adp_eligible = adp.loc[
            adp["position"].isin(POSITIONS)
            & adp["adp_preseason_pick"].notna()
            & adp["adp_preseason_pick"].gt(0)
            & adp["name_key"].ne("")
            & adp["yahoo_player_id"].ne("")
        ].copy()
        adp_eligible["feature_name_key"] = adp_eligible["name_key"]
        adp_eligible["yahoo_player_id"] = adp_eligible["yahoo_player_id"].astype(str)
        adp_eligible["position"] = adp_eligible["position"].astype(str).str.upper()

        integrated = feature_group.merge(
            adp_eligible[[
                "yahoo_player_id", "position", "season", "adp_preseason_pick",
                "adp_preseason_rank", "adp_provenance_status", "pulled_on",
                "name_key",
            ]],
            on=["season", "yahoo_player_id", "position"],
            how="left",
            validate="one_to_one",
        )
        if integrated["adp_preseason_pick"].isna().any():
            raise ValueError(
                f"{season}: eligible feature rows did not match Yahoo ADP by stable identity."
            )

        integrated["outcome_name_key"] = integrated["canonical_name"].map(normalize_name)
        outcome_frame = nfl[[
            "season", "position", "outcome_name_key", "nfl_player_id",
            "games", "ppr", "ppr_per_game", "finish_pos_rank",
        ]]
        integrated = integrated.merge(
            outcome_frame,
            on=["season", "position", "outcome_name_key"],
            how="left",
            validate="many_to_one",
        )
        missing_outcome = integrated["nfl_player_id"].isna()
        if missing_outcome.any():
            for position in POSITIONS:
                position_missing = missing_outcome & integrated["position"].eq(position)
                if not position_missing.any():
                    continue
                position_max = integrated.loc[
                    ~missing_outcome & integrated["position"].eq(position),
                    "finish_pos_rank",
                ].max()
                missing_rank = 1 if pd.isna(position_max) else int(position_max) + 1
                integrated.loc[position_missing, "nfl_player_id"] = "NO_NFL_OUTCOME"
                integrated.loc[position_missing, "games"] = 0
                integrated.loc[position_missing, "ppr"] = 0.0
                integrated.loc[position_missing, "ppr_per_game"] = 0.0
                integrated.loc[position_missing, "finish_pos_rank"] = missing_rank
        integrated["outcome_status"] = "season_outcome_available"
        integrated.loc[
            integrated["nfl_player_id"].eq("NO_NFL_OUTCOME"),
            "outcome_status",
        ] = "no_regular_season_nfl_stats"
        integrated["finish_vs_adp_rank"] = (
            integrated["adp_preseason_rank"] - integrated["finish_pos_rank"]
        )
        integrated["beat_adp"] = (
            integrated["finish_pos_rank"] < integrated["adp_preseason_rank"]
        ).astype(int)
        integrated["season"] = season
        frames.append(integrated)

    output = pd.concat(frames, ignore_index=True)
    if len(output) != len(features):
        raise AssertionError("Outcome integration changed the feature population.")
    if output.duplicated(["season", "yahoo_player_id"]).any():
        raise AssertionError("Outcome integration produced duplicate player-season keys.")
    if not output["beat_adp"].isin([0, 1]).all():
        raise AssertionError("beat_adp must be binary.")
    if not output["games"].fillna(0).ge(0).all():
        raise AssertionError("Games played must be nonnegative.")
    if not output["finish_pos_rank"].dropna().ge(1).all():
        raise AssertionError("Positional finish ranks must be positive.")
    if not output["adp_preseason_rank"].dropna().ge(1).all():
        raise AssertionError("Preseason ADP ranks must be positive.")
    if not output["adp_provenance_status"].eq(
        "unverified_retrospective_pull"
    ).all():
        raise AssertionError("Expected explicit unverified ADP provenance.")
    return output


def build_canonical_regression_outcomes(
    integrated: pd.DataFrame,
) -> pd.DataFrame:
    """Add canonical within-eligible-position ranks and continuous outcome.

    Ranking is recomputed inside each season-position set with complete
    ADP and NFL outcomes. The source ranks remain available for audit.
    """
    frame = integrated.copy()
    required = {
        "season", "position", "yahoo_player_id", "adp_preseason_pick",
        "adp_preseason_rank", "finish_pos_rank", "ppr",
    }
    missing = required.difference(frame.columns)
    if missing:
        raise KeyError(f"Missing canonical-rank columns: {sorted(missing)}")
    frame["position"] = frame["position"].astype(str).str.upper()
    frame["source_adp_preseason_rank"] = frame["adp_preseason_rank"]
    frame["source_finish_pos_rank"] = frame["finish_pos_rank"]
    frame["source_finish_vs_adp_rank"] = frame["finish_vs_adp_rank"]

    complete = (
        frame["season"].notna()
        & frame["position"].isin(POSITIONS)
        & frame["adp_preseason_pick"].notna()
        & frame["adp_preseason_pick"].gt(0)
        & frame["ppr"].notna()
    )
    if "nfl_player_id" in frame:
        complete &= frame["nfl_player_id"].notna()
        if "outcome_status" in frame:
            complete &= frame["outcome_status"].eq("season_outcome_available")

    frame["canonical_adp_pos_rank"] = float("nan")
    frame["canonical_finish_pos_rank"] = float("nan")
    frame["finish_vs_adp"] = float("nan")
    frame["modeling_eligible"] = False
    frame["exact_rank_match"] = False

    for season in sorted(frame["season"].dropna().unique()):
        season_mask = frame["season"].eq(season)
        for position in POSITIONS:
            mask = season_mask & frame["position"].eq(position) & complete
            rows = frame.loc[mask]
            if rows.empty:
                continue
            adp_ranks = rows["adp_preseason_pick"].rank(
                method="average", ascending=True
            )
            finish_ranks = rows["ppr"].rank(
                method="average", ascending=False
            )
            frame.loc[mask, "canonical_adp_pos_rank"] = adp_ranks
            frame.loc[mask, "canonical_finish_pos_rank"] = finish_ranks
            frame.loc[mask, "finish_vs_adp"] = adp_ranks - finish_ranks
            frame.loc[mask, "modeling_eligible"] = True
            frame.loc[mask, "exact_rank_match"] = (
                frame.loc[mask, "canonical_adp_pos_rank"]
                == frame.loc[mask, "canonical_finish_pos_rank"]
            )
    frame["outperform_adp"] = frame["finish_vs_adp"].gt(0)
    frame["underperform_adp"] = frame["finish_vs_adp"].lt(0)
    return frame
