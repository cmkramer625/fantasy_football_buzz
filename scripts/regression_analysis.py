"""Continuous primary regression analysis for the Fantasy Football Buzz project."""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.impute import SimpleImputer
from sklearn.linear_model import Ridge
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler


RANDOM_STATE = 2021
ALPHA_GRID = (0.1, 1.0, 10.0, 100.0)

MODEL_SPECS: dict[str, tuple[str, ...]] = {
    "B0": (),
    "M0": ("adp_preseason_pick",),
    "M1": ("adp_preseason_pick", "log_post_count", "has_discussion"),
    "M2": (
        "adp_preseason_pick", "log_post_count", "has_discussion",
        "vader_mean", "vader_available_indicator",
    ),
    "M3": (
        "adp_preseason_pick", "log_post_count", "has_discussion",
        "vader_mean", "vader_available_indicator",
        "late_preseason_post_share",
    ),
    "M4": (
        "adp_preseason_pick", "log_post_count", "has_discussion",
        "vader_mean", "vader_available_indicator",
        "late_preseason_post_share", "coach_post_share", "fan_post_share",
    ),
}


def prepare_regression_frame(frame: pd.DataFrame) -> pd.DataFrame:
    data = frame.copy()
    required = {
        "season", "position", "adp_preseason_pick", "finish_vs_adp",
        "log_post_count", "post_count", "has_discussion",
        "vader_mean", "sentiment_available_count",
        "late_preseason_post_share", "coach_post_share", "fan_post_share",
    }
    missing = required.difference(data.columns)
    if missing:
        raise KeyError(f"Missing regression columns: {sorted(missing)}")
    data["vader_available_indicator"] = (
        pd.to_numeric(data["sentiment_available_count"], errors="coerce").fillna(0).gt(0)
    ).astype(int)
    data["position"] = data["position"].astype(str).str.upper()
    data["modeling_eligible"] = (
        data["modeling_eligible"].fillna(False).astype(bool)
        if "modeling_eligible" in data
        else data["finish_vs_adp"].notna()
    )
    data = data.loc[
        data["modeling_eligible"]
        & data["finish_vs_adp"].notna()
        & data["adp_preseason_pick"].notna()
    ].copy()
    if data.duplicated(["season", "yahoo_player_id"]).any():
        raise ValueError("Regression population contains duplicate player-season keys.")
    return data


def _model_pipeline(alpha: float, numeric_features: Sequence[str]) -> Pipeline:
    numeric_pipeline = Pipeline([
        ("imputer", SimpleImputer(strategy="median")),
        ("scaler", StandardScaler()),
    ])
    position_pipeline = Pipeline([
        ("imputer", SimpleImputer(strategy="most_frequent")),
        ("encoder", OneHotEncoder(handle_unknown="ignore")),
    ])
    preprocessor = ColumnTransformer([
        ("numeric", numeric_pipeline, list(numeric_features)),
        ("position", position_pipeline, ["position"]),
    ])
    return Pipeline([
        ("preprocessor", preprocessor),
        ("ridge", Ridge(alpha=alpha)),
    ])


def _fit_predict(
    train: pd.DataFrame,
    evaluation: pd.DataFrame,
    numeric_features: Sequence[str],
    alpha: float,
) -> np.ndarray:
    pipeline = _model_pipeline(alpha, numeric_features)
    train_data = train.copy()
    evaluation_data = evaluation.copy()
    pipeline.fit(
        train_data,
        train["finish_vs_adp"].astype(float),
    )
    return pipeline.predict(evaluation_data)


def build_naive_predictions(evaluation: pd.DataFrame) -> np.ndarray:
    return np.zeros(len(evaluation), dtype=float)


def calculate_regression_metrics(
    actual: Iterable[float],
    predicted: Iterable[float],
) -> dict[str, float]:
    actual_array = np.asarray(list(actual), dtype=float)
    predicted_array = np.asarray(list(predicted), dtype=float)
    if len(actual_array) != len(predicted_array) or len(actual_array) == 0:
        raise ValueError("Actual and predicted arrays must be nonempty and equal.")
    mae = float(mean_absolute_error(actual_array, predicted_array))
    rmse = float(mean_squared_error(actual_array, predicted_array) ** 0.5)
    r_squared = float(r2_score(actual_array, predicted_array))
    return {
        "mae": mae,
        "rmse": rmse,
        "r_squared": r_squared,
        "n": int(len(actual_array)),
    }


def bootstrap_absolute_error_difference(
    actual: np.ndarray,
    candidate_predictions: np.ndarray,
    reference_predictions: np.ndarray,
    replicates: int = 2000,
    random_state: int = RANDOM_STATE,
) -> dict[str, float]:
    rng = np.random.default_rng(random_state)
    candidate_errors = np.abs(actual - candidate_predictions)
    reference_errors = np.abs(actual - reference_predictions)
    differences = candidate_errors - reference_errors
    bootstrapped = []
    for _ in range(replicates):
        indices = rng.integers(0, len(differences), len(differences))
        bootstrapped.append(differences[indices].mean())
    values = np.asarray(bootstrapped)
    return {
        "mean_absolute_error_difference_candidate_minus_reference": float(differences.mean()),
        "bootstrapped_mean_difference_lower": float(np.quantile(values, 0.025)),
        "bootstrapped_mean_difference_upper": float(np.quantile(values, 0.975)),
    }


def evaluate_nested_regression(
    data: pd.DataFrame,
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """Run development 2024 validation and select one specification per M group.

    The 2024 MAE primary selection and alpha grid are development-only.
    """
    data = prepare_regression_frame(data)
    train = data.loc[data["season"].eq(2023)].copy()
    validation = data.loc[data["season"].eq(2024)].copy()
    if train.empty or validation.empty:
        raise ValueError("Regression development requires 2023 and 2024 rows.")

    results: dict[str, dict[str, Any]] = {}
    selected: dict[str, float] = {}
    validation_actual = validation["finish_vs_adp"].to_numpy(dtype=float)

    for model_name, numeric_features in MODEL_SPECS.items():
        if model_name == "B0":
            predicted = build_naive_predictions(validation)
            metrics = calculate_regression_metrics(validation_actual, predicted)
            metrics.update({"alpha": None, "n_features": 0})
            results[model_name] = metrics
            continue

        numeric_features = tuple(
            feature for feature in numeric_features
            if feature in train.columns
            and train[feature].notna().any()
            and train[feature].nunique(dropna=True) > 1
        )
        if not numeric_features:
            raise ValueError(f"{model_name} has no usable predictors.")

        candidates = []
        for alpha in ALPHA_GRID:
            predicted = _fit_predict(train, validation, numeric_features, alpha)
            mae = float(mean_absolute_error(validation_actual, predicted))
            candidates.append((mae, alpha, predicted))
        best_mae, best_alpha, best_predictions = min(
            candidates, key=lambda item: (item[0], item[1])
        )
        selected[model_name] = best_alpha
        metrics = calculate_regression_metrics(validation_actual, best_predictions)
        metrics.update({
            "alpha": best_alpha,
            "n_features": len(numeric_features),
            "feature_allowlist": list(numeric_features),
        })
        results[model_name] = metrics

    b0_mae = results["B0"]["mae"]
    m0_mae = results["M0"]["mae"]
    for model_name, metrics in results.items():
        candidate_mae = metrics["mae"]
        metrics["improvement_vs_b0"] = b0_mae - candidate_mae
        metrics["pct_improvement_vs_b0"] = (
            100 * (b0_mae - candidate_mae) / b0_mae if b0_mae else float("nan")
        )
        metrics["improvement_vs_m0"] = m0_mae - candidate_mae
        metrics["pct_improvement_vs_m0"] = (
            100 * (m0_mae - candidate_mae) / m0_mae if m0_mae else float("nan")
        )

    fitted_candidates = [
        name for name in ("M0", "M1", "M2", "M3", "M4")
        if name in results
    ]
    primary_name = min(
        fitted_candidates,
        key=lambda name: (results[name]["mae"], results[name]["n_features"], name),
    )
    summary = {
        "primary_model": primary_name,
        "primary_alpha": selected.get(primary_name),
        "train_n": len(train),
        "validation_n": len(validation),
        "selected_alphas": selected,
    }
    return results, summary


def evaluate_2025_regression(
    development: pd.DataFrame,
    holdout: pd.DataFrame,
    development_results: dict[str, dict[str, Any]],
) -> tuple[dict[str, dict[str, Any]], pd.DataFrame]:
    """Apply frozen development specifications to 2025 once."""
    development = prepare_regression_frame(development)
    holdout = prepare_regression_frame(holdout)
    holdout_actual = holdout["finish_vs_adp"].to_numpy(dtype=float)

    # Refit the combined 2023–2024 population for every fitted model.
    results: dict[str, dict[str, Any]] = {}
    for model_name in ("B0", "M0", "M1", "M2", "M3", "M4"):
        if model_name == "B0":
            predicted = build_naive_predictions(holdout)
            metrics = calculate_regression_metrics(holdout_actual, predicted)
            metrics["alpha"] = None
            metrics["n_features"] = 0
            metrics["feature_allowlist"] = []
        else:
            allowlist = tuple(development_results[model_name]["feature_allowlist"])
            alpha = float(development_results[model_name]["alpha"])
            predicted = _fit_predict(development, holdout, allowlist, alpha)
            metrics = calculate_regression_metrics(holdout_actual, predicted)
            metrics["alpha"] = alpha
            metrics["n_features"] = len(allowlist)
            metrics["feature_allowlist"] = list(allowlist)
        results[model_name] = metrics

    b0_mae = results["B0"]["mae"]
    m0_mae = results["M0"]["mae"]
    for model_name, metrics in results.items():
        candidate_mae = metrics["mae"]
        metrics["improvement_vs_b0"] = b0_mae - candidate_mae
        metrics["pct_improvement_vs_b0"] = (
            100 * (b0_mae - candidate_mae) / b0_mae if b0_mae else float("nan")
        )
        metrics["improvement_vs_m0"] = m0_mae - candidate_mae
        metrics["pct_improvement_vs_m0"] = (
            100 * (m0_mae - candidate_mae) / m0_mae if m0_mae else float("nan")
        )

    predictions = holdout[[
        "season", "yahoo_player_id", "canonical_name", "position",
        "finish_vs_adp", "adp_preseason_pick", "post_count",
        "vader_mean", "late_preseason_post_share",
    ]].copy()
    predictions["b0_prediction"] = build_naive_predictions(holdout)
    predictions["b0_absolute_error"] = np.abs(
        holdout["finish_vs_adp"].to_numpy(dtype=float)
        - predictions["b0_prediction"].to_numpy(dtype=float)
    )
    for model_name in ("M0", "M1", "M2", "M3", "M4"):
        allowlist = tuple(development_results[model_name]["feature_allowlist"])
        alpha = float(development_results[model_name]["alpha"])
        fitted_predictions = _fit_predict(development, holdout, allowlist, alpha)
        predictions[f"{model_name.lower()}_prediction"] = fitted_predictions
        predictions[f"{model_name.lower()}_absolute_error"] = np.abs(
            holdout["finish_vs_adp"].to_numpy(dtype=float) - fitted_predictions
        )
    return results, predictions


def source_estimability_assessment(data: pd.DataFrame) -> pd.DataFrame:
    data = prepare_regression_frame(data)
    rows = []
    for season in sorted(data["season"].unique()):
        season_data = data.loc[data["season"].eq(season)]
        for source in ("coach", "fan", "reporter"):
            post_count = f"{source}_post_count"
            post_share = f"{source}_post_share"
            sentiment_count = f"{source}_sentiment_available_count"
            sentiment_mean = f"{source}_vader_mean"
            if post_count not in season_data:
                continue
            source_posts = pd.to_numeric(season_data[post_count], errors="coerce").fillna(0)
            source_shares = pd.to_numeric(season_data[post_share], errors="coerce")
            source_sentiment = pd.to_numeric(season_data[sentiment_count], errors="coerce").fillna(0)
            source_vader = pd.to_numeric(season_data[sentiment_mean], errors="coerce")
            player_count = int(source_posts.gt(0).sum())
            rows.append({
                "season": int(season),
                "source": source,
                "player_seasons_with_posts": player_count,
                "player_seasons_share": player_count / len(season_data),
                "source_post_count_total": int(source_posts.sum()),
                "post_share_mean": float(source_shares[source_posts.gt(0)].mean()) if player_count else float("nan"),
                "post_share_std": float(source_shares[source_posts.gt(0)].std(ddof=0)) if player_count else float("nan"),
                "player_seasons_with_vader": int(source_sentiment.gt(0).sum()),
                "vader_mean_available": int(source_vader.notna().sum()),
                "estimable_from_existing_labels": bool(player_count >= 20 and source_shares[source_posts.gt(0)].nunique() >= 2),
            })
    return pd.DataFrame(rows)


def standardized_ridge_coefficients(
    development: pd.DataFrame,
    model_name: str,
    alpha: float,
) -> pd.DataFrame:
    development = prepare_regression_frame(development)
    allowlist = tuple(
        feature for feature in MODEL_SPECS[model_name]
        if feature in development.columns
        and feature != "position"
    )
    numeric_features = tuple(
        feature for feature in allowlist
        if feature in development.columns
        and development[feature].notna().any()
        and development[feature].nunique(dropna=True) > 1
    )
    pipeline = _model_pipeline(alpha, numeric_features)
    pipeline.fit(development, development["finish_vs_adp"].astype(float))
    ridge = pipeline.named_steps["ridge"]
    preprocessor = pipeline.named_steps["preprocessor"]
    names = list(preprocessor.get_feature_names_out())
    coefficients = ridge.coef_
    if len(names) != len(coefficients):
        raise AssertionError("Coefficient names and values do not align.")
    return pd.DataFrame({
        "model": model_name,
        "feature": names,
        "standardized_coefficient": coefficients,
    }).sort_values("standardized_coefficient", key=lambda values: values.abs(), ascending=False)
