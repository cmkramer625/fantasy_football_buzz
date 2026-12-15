"""Reproduce the frozen nested continuous regression results from integrated artifacts."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pandas as pd

from scripts.outcome_integration import build_canonical_regression_outcomes
from scripts.regression_analysis import (
    MODEL_SPECS,
    evaluate_nested_regression,
    evaluate_2025_regression,
)


def validate_freeze(freeze: dict) -> None:
    freeze_allowlists = freeze["feature_allowlists"]
    expected_numeric = {
        model: tuple(
            feature for feature in freeze_allowlists[model]
            if feature != "position"
        )
        for model in freeze_allowlists
    }
    actual_numeric = {
        model: tuple(MODEL_SPECS[model])
        for model in MODEL_SPECS
    }
    if expected_numeric != actual_numeric:
        raise AssertionError(
            "Supplemental freeze predictor allowlists do not match the implementation."
        )
    if tuple(freeze["model"]["alpha_grid"]) != (0.1, 1.0, 10.0, 100.0):
        raise AssertionError("Supplemental freeze alpha grid differs from implementation.")
    if freeze["development_selection"]["selected_primary_model"] != "M2":
        raise AssertionError("Supplemental freeze primary model differs.")
    if freeze["development_selection"]["selected_primary_alpha"] != 100.0:
        raise AssertionError("Supplemental freeze primary alpha differs.")


def reproduce(root: Path | None = None) -> pd.DataFrame:
    root = Path.cwd() if root is None else root
    freeze_path = root / "docs/Methodology_Freeze_Regression_09_10.json"
    freeze = json.loads(freeze_path.read_text())
    validate_freeze(freeze)

    development = pd.read_parquet(
        root / "data/integration_output/player_season_integrated_2023_2024.parquet"
    )
    holdout = pd.read_parquet(
        root / "data/holdout_output/player_season_integrated_2025.parquet"
    )
    canonical_development = build_canonical_regression_outcomes(development)
    canonical_holdout = build_canonical_regression_outcomes(holdout)

    development_results, summary = evaluate_nested_regression(canonical_development)
    holdout_results, _ = evaluate_2025_regression(
        canonical_development,
        canonical_holdout,
        development_results,
    )
    if summary["primary_model"] != "M2" or summary["primary_alpha"] != 100.0:
        raise AssertionError("Replay did not reproduce the frozen primary selection.")

    rows = []
    for model in ("B0", "M0", "M1", "M2", "M3", "M4"):
        development_row = development_results[model]
        holdout_row = holdout_results[model]
        rows.append({
            "model": model,
            "2024_mae": development_row["mae"],
            "2024_rmse": development_row["rmse"],
            "2024_r_squared": development_row["r_squared"],
            "2024_n": development_row["n"],
            "2024_alpha": development_row["alpha"],
            "2025_mae": holdout_row["mae"],
            "2025_rmse": holdout_row["rmse"],
            "2025_r_squared": holdout_row["r_squared"],
            "2025_n": holdout_row["n"],
            "2025_alpha": holdout_row["alpha"],
            "improvement_vs_b0": holdout_row["improvement_vs_b0"],
            "improvement_vs_m0": holdout_row["improvement_vs_m0"],
        })
    comparison = pd.DataFrame(rows)

    authoritative = pd.read_csv(
        root / "data/regression_output/regression_model_comparison.csv"
    )
    replay_keys = [
        "model", "2024_mae", "2024_rmse", "2024_r_squared", "2024_n",
        "2025_mae", "2025_rmse", "2025_r_squared", "2025_n",
    ]
    left = comparison[replay_keys].reset_index(drop=True)
    right = authoritative[replay_keys].reset_index(drop=True)
    if left[["model", "2024_n", "2025_n"]].astype(str).equals(
        right[["model", "2024_n", "2025_n"]].astype(str)
    ) is False:
        raise AssertionError("Replay populations differ from authoritative artifact.")
    numeric_columns = [
        column for column in replay_keys
        if column not in {"model", "2024_n", "2025_n"}
    ]
    for column in numeric_columns:
        if not pd.Series(left[column]).equals(pd.Series(right[column])):
            if not pd.Series(left[column]).round(10).equals(
                pd.Series(right[column]).round(10)
            ):
                raise AssertionError(
                    f"Replay metric differs for {column}: "
                    f"{left[column].tolist()} != {right[column].tolist()}."
                )
    return comparison


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional CSV path for the replayed comparison.",
    )
    args = parser.parse_args()
    comparison = reproduce(args.root)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        comparison.to_csv(args.output, index=False)
    print(comparison.to_string(index=False))
    print("Frozen replay verification: PASS")


if __name__ == "__main__":
    main()
