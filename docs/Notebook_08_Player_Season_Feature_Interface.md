# Notebook 08 — Player-Season Feature Interface

## Purpose

Notebook 08 aggregates accepted player-post records and Notebook 07 source labels
to one row per season-eligible Yahoo player-season. Eligibility is the
authoritative preseason Yahoo ADP population exposed by
`scripts.player_matching.load_eligibility((2023, 2024))`, not the set of players
with observed discussion. Stable join keys are `(season, yahoo_player_id)`.
`canonical_name` is display-only; `position` is preseason descriptive metadata.

The development data contain 354 eligible player-seasons: 181 in 2023 and 173
in 2024. Every identity has at least one matched player-post in this observed
population; this does not imply that zero-discussion handling is unnecessary.
The reusable aggregator and tests preserve zero-discussion identities.

## Reproduction

Run Notebook 07 first, then from the repository root:

```bash
.venv/bin/jupyter nbconvert --to notebook --execute --inplace \
  --ExecutePreprocessor.kernel_name=fantasy-football \
  notebooks/08_Player_Season_Feature_Engineering.ipynb
```

The notebook rejects seasons outside 2023–2024. The reusable aggregation
function accepts another year only when the caller explicitly supplies that
season, matching eligible population, and season window; tests use synthetic
2025 rows only.

## Reusable interface

```python
from scripts.player_season_features import build_player_season_features

features = build_player_season_features(classified_posts, eligible_players)
```

The feature output contains 34 columns: 4 identity/descriptive columns and 30
candidate or supporting analytical columns. The exact column definitions,
denominators, ranges, and null semantics are in
[`Player_Season_Feature_Dictionary.json`](./Player_Season_Feature_Dictionary.json).

## Core calculations and missing values

- `post_count`: unique classified player-post pairs, not users or independent
  original statements.
- `player_mention_count`: sum of accepted occurrence counts; distinct from
  post count.
- `log_post_count`: `log(1 + post_count)`.
- `vader_mean`: mean of available targeted VADER compound scores.
- Sentiment class shares use available sentiment as denominator and preserve
  neutral as an available class.
- `sentiment_coverage`: available score count divided by post count.
- Late preseason is the final 14 days before each established exclusive cutoff:
  `[2023-08-24 00:00 UTC, 2023-09-07 00:00 UTC)` and
  `[2024-08-22 00:00 UTC, 2024-09-05 00:00 UTC)`.
- Source-category counts partition all posts. Their shares use total posts and
  include Mixed and Unknown; shares sum to 1 when a player-season has posts.
- Coach, Reporter, and Fan VADER means use available scores in that category;
  their available counts remain explicit denominators.
- Counts use zero when the count is genuinely zero. Means and ratios with zero
  denominators remain missing. No global zero-fill, model imputation, scaling,
  or outcome-based feature selection is performed.

## Verified development reconciliation

| Measure | Observed |
|---|---:|
| Accepted player-post pairs | 28,557 |
| Accepted mention occurrences | 33,089 |
| Available targeted sentiment | 18,940 |
| Unavailable targeted sentiment | 9,617 |
| Eligible player-seasons | 354 |
| Feature rows / columns | 354 / 34 |
| Aggregated post count | 28,557 |
| Aggregated occurrence count | 33,089 |
| Aggregated available sentiment count | 18,940 |
| Player-seasons with detected posts | 354 |
| Player-seasons with zero detected posts | 0 |

The observed 0/354 zero-post count is a property of the development sample, not
evidence that zero-count handling can be removed. The source-count totals
reconcile to the classified player-post population. In the 2023–2024 feature
table, source-specific sentiment denominators are Coach 107, Reporter 0, and
Fan 216. No Reporter mean is observed; it remains missing for every row.

## Outputs and downstream contract

Authoritative private Parquet:
`data/feature_output/player_season_features_2023_2024.parquet`.

Convenience CSV:
`data/feature_output/player_season_features_2023_2024.csv`.

Aggregate local tables are under `data/feature_output/`; committed figures are
under `docs/figures/features_08/`. All row-level feature and diagnostic tables
remain ignored by Git.

Notebook 09 should integrate outcomes and ADP only through validated
`(season, yahoo_player_id)` joins, without changing this feature export. Notebook
10 should not select every numeric column blindly. Identify feature roles and
redundancy, fit imputation/transformations on training data only, compare
against an ADP-only baseline, use chronological validation, and preserve the
2025 holdout. Do not treat source means with small denominators as stable signals.

## Limitations

Player matching recall is incomplete; zero detected discussion is not absence of
discussion. Source attribution is explicit-rule apparent attribution, with
98.753% unknown and no development Reporter labels. VADER is general-purpose
polarity, not fantasy outlook or a precise sentiment of a quoted source.
Duplicate posts can relay the same underlying report. Source-specific sample
sizes are small. No outcomes were used, and this work makes no predictive or
causal claims.
