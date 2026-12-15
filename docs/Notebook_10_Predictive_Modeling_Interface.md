# Notebook 10 — Predictive Modeling Interface

## Development chronology

The freeze uses:

- 2023: training.
- 2024: final methodological validation.
- 2025: a single held-out evaluation after freeze.

The primary model is L1-regularized logistic regression with median imputation,
standardization, and 5-fold training-only cross-validation. Candidate C values
are `0.001, 0.01, 0.1, 1.0, 10.0`; ROC AUC is the selection metric.

The ADP-only baseline has one input:
`adp_preseason_pick`.

The text-plus-ADP model contains the frozen 30-column Notebook 08 feature
contract plus `adp_preseason_pick`.

Cross-validation never uses 2024 or 2025. A 2024 result is recorded once after
the 2023 training/freeze decisions are complete.

## Development validation results

| Model | Accuracy | ROC AUC | Selected C | Nonzero coefficients |
|---|---:|---:|---:|---:|
| ADP-only | 0.589595 | 0.605565 | 1.0 | 1 |
| Text + ADP | 0.589595 | 0.605565 | 0.1 | 1 |

The text model did not improve 2024 development accuracy or ROC AUC.

## 2025 holdout

The holdout was processed once after freeze using:

- 2023–2024 combined refit population.
- Frozen feature list.
- Frozen baseline C = 1.0.
- Frozen text-plus-ADP C = 0.1.
- No holdout tuning, threshold selection, or feature-selection refresh.

Holdout population:

- Eligible player-seasons: 164.
- Matched player-post records: 16,096.
- Beat-ADP class: 62.
- Missed-ADP class: 102.
- No regular-season NFL stats: 2. They remain in the historical 164-row
  classification population with explicit status but are excluded from the
  corrected 162-row primary regression population because their continuous
  outcome is unavailable.

| Model | Accuracy | ROC AUC | Selected C | Nonzero coefficients |
|---|---:|---:|---:|---:|
| ADP-only | 0.621951 | 0.568786 | 1.0 | 1 |
| Text + ADP | 0.603659 | 0.577483 | 0.1 | 5 |

Text-plus-ADP had 0.008697 higher ROC AUC but 0.018293 lower accuracy.
The result is a holdout evaluation, not evidence of a reliably superior
model or causal text effect.

## Missing text and holdout provenance

The text feature pipeline uses training-fitted median imputation and
standardization. Source-specific constants and unavailable columns are excluded
from fitting on the training population. Repeated reporting and matcher recall
limitations remain. Yahoo ADP data is unverified historical provenance.

Private holdout outputs:

- `data/holdout_output/player_post_sentiment_2025.parquet`
- `data/holdout_output/player_season_features_2025.parquet`
- `data/holdout_output/player_season_integrated_2025.parquet`

Aggregate public model metrics:

- `data/model_output/development_validation_metrics.csv`
- `data/model_output/2025_holdout_metrics.csv`
- `data/model_output/chronological_evaluation_metrics.csv`
