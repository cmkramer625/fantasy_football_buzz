"""Frozen chronological development and 2025 holdout evaluation."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

import numpy as np
import pandas as pd
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegressionCV, LogisticRegression
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.metrics import accuracy_score, roc_auc_score, balanced_accuracy_score
import warnings


RANDOM_STATE = 2021
FEATURE_COLUMNS = (
    "post_count", "log_post_count", "has_discussion", "player_mention_count",
    "vader_mean", "positive_sentiment_share", "negative_sentiment_share",
    "neutral_sentiment_share", "sentiment_available_count", "sentiment_coverage",
    "late_preseason_post_count", "late_preseason_post_share",
    "coach_post_count", "coach_post_share",
    "reporter_post_count", "reporter_post_share",
    "fan_post_count", "fan_post_share",
    "other_post_count", "other_post_share",
    "mixed_post_count", "mixed_post_share",
    "unknown_post_count", "unknown_post_share",
    "coach_vader_mean", "coach_sentiment_available_count",
    "reporter_vader_mean", "reporter_sentiment_available_count",
    "fan_vader_mean", "fan_sentiment_available_count",
)
ADP_FEATURE_COLUMNS = ("adp_preseason_pick",)


def naive_majority_benchmark(
    train: pd.DataFrame,
    evaluation: pd.DataFrame,
) -> dict[str, float | int]:
    counts = train["beat_adp"].value_counts()
    majority = int(counts.index[0])
    actual = evaluation["beat_adp"].astype(int).to_numpy()
    predicted = np.full(len(actual), majority, dtype=int)
    return {
        "majority_class": majority,
        "majority_prevalence_train": float(counts.max() / len(train)),
        "majority_prevalence_evaluation": float(pd.Series(actual).value_counts(normalize=True).max()),
        "accuracy": float(accuracy_score(actual, predicted)),
        "balanced_accuracy": float(balanced_accuracy_score(actual, predicted)),
    }


def freeze_feature_columns(extra_exclusions: Iterable[str] = ()) -> tuple[str, ...]:
    excluded = set(extra_exclusions)
    return tuple(
        column for column in FEATURE_COLUMNS
        if column not in excluded
        and not column.endswith("_count")
    ) + tuple(
        column for column in FEATURE_COLUMNS
        if column.endswith("_count")
        and column not in excluded
    )


def make_pipeline() -> Pipeline:
    return Pipeline([
        ("imputer", SimpleImputer(strategy="median")),
        ("scaler", StandardScaler()),
        ("classifier", LogisticRegressionCV(
            Cs=(0.001, 0.01, 0.1, 1.0, 10.0),
            cv=5,
            scoring="roc_auc",
            penalty="l1",
            solver="liblinear",
            random_state=RANDOM_STATE,
            max_iter=1000,
        )),
    ])


def evaluate_split(
    train: pd.DataFrame,
    validation: pd.DataFrame,
    feature_columns: Sequence[str],
) -> dict[str, Any]:
    if not set(feature_columns).issubset(train.columns):
        raise KeyError("Training data lacks frozen feature columns.")
    if not set(feature_columns).issubset(validation.columns):
        raise KeyError("Validation data lacks frozen feature columns.")
    missing_train = train["beat_adp"].isna().sum()
    missing_validation = validation["beat_adp"].isna().sum()
    if missing_train or missing_validation:
        raise ValueError("The target must be complete in train and validation.")

    active_columns = [
        column for column in feature_columns
        if train[column].notna().any()
        and train[column].nunique(dropna=True) > 1
    ]
    if not active_columns:
        raise ValueError("No usable frozen features remain after training-only checks.")
    x_train = train[list(active_columns)]
    y_train = train["beat_adp"].astype(int)
    x_validation = validation[list(active_columns)]
    y_validation = validation["beat_adp"].astype(int)
    if y_train.nunique() != 2:
        raise ValueError("Training target must contain both classes.")

    pipeline = make_pipeline()
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", category=FutureWarning)
        pipeline.fit(x_train, y_train)
        probabilities = pipeline.predict_proba(x_validation)[:, 1]
        predictions = pipeline.predict(x_validation)
    result: dict[str, Any] = {
        "train_n": len(train),
        "validation_n": len(validation),
        "accuracy": float(accuracy_score(y_validation, predictions)),
        "roc_auc": float(roc_auc_score(y_validation, probabilities)),
        "balanced_accuracy": float(balanced_accuracy_score(y_validation, predictions)),
        "predicted_labels": predictions.astype(int).tolist(),
        "actual_labels": y_validation.astype(int).tolist(),
    }
    classifier = pipeline.named_steps["classifier"]
    coefficients = pd.Series(
        classifier.coef_[0],
        index=list(active_columns),
    )
    result["nonzero_coefficients"] = int(coefficients.ne(0).sum())
    result["coefficients"] = coefficients.to_dict()
    selected_c = getattr(classifier, "C_", None)
    if isinstance(selected_c, np.ndarray):
        selected_c = float(selected_c[0])
    elif selected_c is not None:
        selected_c = float(selected_c)
    result["selected_c"] = selected_c
    return result


def evaluate_adp_baseline(train: pd.DataFrame, validation: pd.DataFrame) -> dict[str, Any]:
    return evaluate_split(
        train,
        validation,
        ADP_FEATURE_COLUMNS,
    )


def evaluate_text_plus_adp(
    train: pd.DataFrame,
    validation: pd.DataFrame,
    text_feature_columns: Sequence[str],
) -> dict[str, Any]:
    return evaluate_split(
        train,
        validation,
        tuple(ADP_FEATURE_COLUMNS) + tuple(text_feature_columns),
    )


def evaluate_holdout(
    development: pd.DataFrame,
    holdout: pd.DataFrame,
    feature_columns: Sequence[str],
    selected_c: float,
) -> dict[str, Any]:
    """Refit after development validation and evaluate exactly one holdout season."""
    if not set(feature_columns).issubset(development.columns):
        raise KeyError("Development data lacks holdout feature columns.")
    if not set(feature_columns).issubset(holdout.columns):
        raise KeyError("Holdout data lacks frozen feature columns.")
    if development["beat_adp"].isna().any() or holdout["beat_adp"].isna().any():
        raise ValueError("The holdout target must be complete.")
    active_columns = [
        column for column in feature_columns
        if development[column].notna().any()
        and development[column].nunique(dropna=True) > 1
        and holdout[column].notna().any()
    ]
    if not active_columns:
        raise ValueError("No frozen features remain usable for holdout evaluation.")
    pipeline = Pipeline([
        ("imputer", SimpleImputer(strategy="median")),
        ("scaler", StandardScaler()),
        ("classifier", LogisticRegression(
            penalty="l1",
            solver="liblinear",
            C=selected_c,
            random_state=RANDOM_STATE,
            max_iter=1000,
        )),
    ])
    x_train = development[list(active_columns)]
    y_train = development["beat_adp"].astype(int)
    x_holdout = holdout[list(active_columns)]
    y_holdout = holdout["beat_adp"].astype(int)
    pipeline.fit(x_train, y_train)
    probabilities = pipeline.predict_proba(x_holdout)[:, 1]
    predictions = pipeline.predict(x_holdout)
    coefficients = pd.Series(
        pipeline.named_steps["classifier"].coef_[0],
        index=active_columns,
    )
    return {
        "development_n": len(development),
        "holdout_n": len(holdout),
        "accuracy": float(accuracy_score(y_holdout, predictions)),
        "roc_auc": float(roc_auc_score(y_holdout, probabilities)),
        "balanced_accuracy": float(balanced_accuracy_score(y_holdout, predictions)),
        "predicted_labels": predictions.astype(int).tolist(),
        "actual_labels": y_holdout.astype(int).tolist(),
        "selected_c": float(selected_c),
        "nonzero_coefficients": int(coefficients.ne(0).sum()),
        "coefficients": coefficients.to_dict(),
    }
