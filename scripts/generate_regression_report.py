"""Generate aggregate-only report artifacts from authoritative computed outputs."""

from __future__ import annotations

from pathlib import Path

import matplotlib.pyplot as plt
import pandas as pd
import seaborn as sns


def dataframe_markdown(frame: pd.DataFrame) -> str:
    headers = [str(column) for column in frame.columns]
    rows = [
        ["" if pd.isna(value) else str(value) for value in row]
        for row in frame.itertuples(index=False, name=None)
    ]
    header = "| " + " | ".join(headers) + " |"
    separator = "| " + " | ".join(["---"] * len(headers)) + " |"
    body = "\n".join("| " + " | ".join(row) + " |" for row in rows)
    return "\n".join([header, separator, body])


def generate(root: Path) -> None:
    root = root.resolve()
    comparison = pd.read_csv(
        root / "data/regression_output/regression_model_comparison.csv"
    )
    population = pd.read_csv(
        root / "data/regression_output/population_reconciliation.csv"
    )
    missing = pd.read_csv(
        root / "data/regression_output/missing_outcome_audit.csv"
    )
    source = pd.read_csv(
        root / "data/regression_output/source_estimability_assessment.csv"
    )
    classification = pd.read_csv(
        root / "data/regression_output/secondary_classification_comparison.csv"
    )
    coefficients = pd.read_csv(
        root / "data/regression_output/m2_standardized_coefficients.csv"
    )
    development = pd.read_parquet(
        root / "data/regression_output/player_season_regression_2023_2024.parquet"
    )
    predictions = pd.read_parquet(
        root / "data/regression_output/2025_regression_predictions.parquet"
    )

    figures = root / "docs/figures/regression_09_10"
    figures.mkdir(parents=True, exist_ok=True)
    sns.set_theme(style="whitegrid")

    fig, ax = plt.subplots(figsize=(8, 5))
    sns.histplot(
        data=development,
        x="finish_vs_adp",
        hue="season",
        bins=20,
        element="step",
        common_norm=False,
        ax=ax,
    )
    ax.axvline(0, color="black", linewidth=1)
    ax.set(
        title="Continuous finish-versus-ADP distribution",
        xlabel="finish_vs_adp = canonical_adp_pos_rank - canonical_finish_pos_rank",
        ylabel="Player-seasons",
    )
    fig.tight_layout()
    fig.savefig(figures / "continuous_outcome_distribution.png", dpi=180)
    plt.close(fig)

    fig, ax = plt.subplots(figsize=(8, 5))
    sns.scatterplot(
        data=development,
        x="vader_mean",
        y="finish_vs_adp",
        hue="season",
        alpha=0.65,
        ax=ax,
    )
    ax.axhline(0, color="black", linewidth=1)
    ax.set(
        title="Development targeted sentiment versus finish-versus-ADP",
        xlabel="Available targeted VADER compound mean",
        ylabel="finish_vs_adp = canonical_adp_pos_rank - canonical_finish_pos_rank",
    )
    fig.tight_layout()
    fig.savefig(figures / "sentiment_vs_outcome.png", dpi=180)
    plt.close(fig)

    fig, ax = plt.subplots(figsize=(8, 5))
    sns.scatterplot(
        data=development,
        x="late_preseason_post_share",
        y="finish_vs_adp",
        hue="season",
        alpha=0.65,
        ax=ax,
    )
    ax.axhline(0, color="black", linewidth=1)
    ax.set(
        title="Development late-preseason share versus finish-versus-ADP",
        xlabel="Late-preseason detected posts / all detected posts",
        ylabel="finish_vs_adp = canonical_adp_pos_rank - canonical_finish_pos_rank",
    )
    fig.tight_layout()
    fig.savefig(figures / "timing_vs_outcome.png", dpi=180)
    plt.close(fig)

    fig, ax = plt.subplots(figsize=(9, 5))
    sns.barplot(
        data=source,
        x="source",
        y="player_seasons_with_posts",
        hue="season",
        ax=ax,
    )
    ax.set(
        title="Development source-attributed discussion coverage",
        xlabel="Primary source category",
        ylabel="Player-seasons with at least one post",
    )
    fig.tight_layout()
    fig.savefig(figures / "source_coverage.png", dpi=180)
    plt.close(fig)

    fig, ax = plt.subplots(figsize=(8, 5))
    sns.scatterplot(
        data=predictions,
        x="finish_vs_adp",
        y="m2_prediction",
        hue="position",
        alpha=0.72,
        ax=ax,
    )
    limits = [
        min(predictions["finish_vs_adp"].min(), predictions["m2_prediction"].min()),
        max(predictions["finish_vs_adp"].max(), predictions["m2_prediction"].max()),
    ]
    ax.plot(limits, limits, "--", color="black", linewidth=1)
    ax.set(
        title="2025 actual versus M2 predicted finish-versus-ADP",
        xlabel="finish_vs_adp = canonical_adp_pos_rank - canonical_finish_pos_rank",
        ylabel="M2 predicted finish_vs_adp",
    )
    fig.tight_layout()
    fig.savefig(figures / "actual_vs_predicted.png", dpi=180)
    plt.close(fig)

    fig, ax = plt.subplots(figsize=(9, 5.2))
    top = coefficients.assign(
        absolute=coefficients["standardized_coefficient"].abs()
    ).nlargest(15, "absolute")
    sns.barplot(
        data=top,
        x="standardized_coefficient",
        y="feature",
        ax=ax,
        color="#4c78a8",
    )
    ax.axvline(0, color="black", linewidth=1)
    ax.set(
        title="Frozen M2 standardized Ridge coefficients",
        xlabel="Standardized coefficient",
        ylabel="Feature",
    )
    fig.tight_layout()
    fig.savefig(figures / "m2_standardized_coefficients.png", dpi=180)
    plt.close(fig)

    population_text = dataframe_markdown(population)
    source_text = dataframe_markdown(source)
    missing_text = dataframe_markdown(missing)
    classification_text = dataframe_markdown(classification)

    primary = comparison.loc[comparison["model"].eq("M2")].iloc[0]
    m0 = comparison.loc[comparison["model"].eq("M0")].iloc[0]
    table = comparison[[
        "model", "2024_mae", "2024_rmse", "2024_r_squared",
        "2025_mae", "2025_rmse", "2025_r_squared",
        "2025_n", "improvement_vs_b0", "improvement_vs_m0",
    ]].copy()
    table["2024_mae"] = table["2024_mae"].map(lambda value: f"{value:.6f}")
    table["2024_rmse"] = table["2024_rmse"].map(lambda value: f"{value:.6f}")
    table["2024_r_squared"] = table["2024_r_squared"].map(lambda value: f"{value:.6f}")
    table["2025_mae"] = table["2025_mae"].map(lambda value: f"{value:.6f}")
    table["2025_rmse"] = table["2025_rmse"].map(lambda value: f"{value:.6f}")
    table["2025_r_squared"] = table["2025_r_squared"].map(lambda value: f"{value:.6f}")
    table["improvement_vs_b0"] = table["improvement_vs_b0"].map(
        lambda value: f"{value:.6f}"
    )
    table["improvement_vs_m0"] = table["improvement_vs_m0"].map(
        lambda value: f"{value:.6f}"
    )

    findings = f"""# FFB 09–10 Remediation Findings

## Primary continuous findings

The development-selected primary model is **M2** (Ridge alpha 100).
On 2024 validation M2 has MAE {primary["2024_mae"]:.6f}, RMSE
{primary["2024_rmse"]:.6f}, R-squared {primary["2024_r_squared"]:.6f},
and n={int(primary["2024_n"])}.

On 2025 M2 has MAE {primary["2025_mae"]:.6f}, RMSE
{primary["2025_rmse"]:.6f}, R-squared {primary["2025_r_squared"]:.6f},
and n={int(primary["2025_n"])}.
M0 remains the strongest 2025 fitted model for MAE.

## Model comparison

{dataframe_markdown(table)}

M0 is the reference model; therefore M0's incremental MAE improvement versus
M0 is exactly `0.000000`. Positive values indicate improvement over M0 and
negative values indicate degradation.

## Population reconciliation

{population_text}

## Missing outcomes

{missing_text}

## Source estimability

{source_text}

Reporter-specific predictors are not estimable from the existing development
labels because there are no classified Reporter records in 2023 or 2024.

## Secondary classification

{classification_text}

## Outcome direction

All continuous-outcome figures use:

`finish_vs_adp = canonical_adp_pos_rank - canonical_finish_pos_rank`

Positive means outperformed preseason ADP; negative means underperformed
preseason ADP; zero is an exact canonical rank match.

## ADP and academic interpretation

Yahoo ADP was retrieved on 2026-10-28. Season-specific Yahoo game keys establish
season alignment, but exact historical preseason snapshot provenance could not
be established. Results are conditional on the historical ADP proxy. Text
features and source findings remain predictive associations, not causal effects.

No 2025 distribution or outcome was used to reselect M2 or its Ridge alpha.
"""
    (root / "docs/FFB_09_10_Remediation_Findings.md").write_text(findings)


if __name__ == "__main__":
    generate(Path.cwd())
