# Notebook 09 — Data Integration Interface

## Purpose

Notebook 09 creates one outcome-integrated player-season table for 2023–2024.
It anchors to the frozen 354-row player-season feature population and adds
preseason Yahoo ADP, nflverse PPR outcomes, and binary beat-ADP labels.

The primary identity key is `(season, yahoo_player_id)`. `canonical_name`,
`position`, and NFL name keys are reconciliation fields; only stable Yahoo
identity is used for the ADP join.

## Primary outcome

For each player-season:

- `adp_preseason_rank`: within-position rank of `da_preseason_average_pick`,
  ranked ascending with the minimum-rank method.
- `finish_pos_rank`: within-position seasonal PPR rank from nflverse.
- Historical source rank difference:
  `source_finish_vs_adp_rank = source_adp_preseason_rank - source_finish_pos_rank`.
- Canonical primary outcome:
  `finish_vs_adp = canonical_adp_pos_rank - canonical_finish_pos_rank`.
- `beat_adp = 1` if `finish_pos_rank < adp_preseason_rank`, otherwise `0`.

No ADP position ranking or NFL outcome rank was fitted from text or outcomes
during 2023–2024 feature engineering.

## ADP provenance

Available Yahoo ADP files have `pulled_on = 2026-10-28`, after the modeled
seasons. They are not documented preseason snapshots. Every integrated row
therefore carries `adp_provenance_status = unverified_retrospective_pull`.
The available `da_preseason_average_pick` field is used descriptively and
predictively, but conclusions must disclose this provenance limitation.

## Output

Private authoritative table:
`data/integration_output/player_season_integrated_2023_2024.parquet`.

Convenience CSV:
`data/integration_output/player_season_integrated_2023_2024.csv`.

The table preserves all 354 development player-seasons: 181 in 2023 and 173
in 2024. Development class counts are 139 beat-ADP and 215 missed-ADP.
No holdout 2025 row, 2025 model, or 2025 metric is used here.

## Name reconciliation

ADP uses stable Yahoo IDs. NFL outcomes use normalized display name plus
position. Transparent alias corrections include `Hollywood Brown` → `Marquise
Brown` and `Joshua Palmer` → `Josh Palmer`. Unmatched names are detectable
through `outcome_status` and `nfl_player_id`.
