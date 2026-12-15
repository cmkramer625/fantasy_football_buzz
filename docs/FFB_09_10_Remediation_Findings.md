# FFB 09–10 Remediation Findings

## Primary continuous findings

The development-selected primary model is **M2** (Ridge alpha 100).
On 2024 validation M2 has MAE 10.135942, RMSE
13.423061, R-squared 0.179163,
and n=173.

On 2025 M2 has MAE 9.050146, RMSE
11.165976, R-squared 0.164958,
and n=162.
M0 remains the strongest 2025 fitted model for MAE.

## Model comparison

| model | 2024_mae | 2024_rmse | 2024_r_squared | 2025_mae | 2025_rmse | 2025_r_squared | 2025_n | improvement_vs_b0 | improvement_vs_m0 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| B0 | 10.849711 | 14.815727 | 0.000000 | 9.376543 | 12.219192 | 0.000000 | 162 | 0.000000 | -0.479805 |
| M0 | 10.155043 | 13.501140 | 0.169585 | 8.896738 | 11.034085 | 0.184568 | 162 | 0.479805 | 0.000000 |
| M1 | 10.151955 | 13.478334 | 0.172389 | 8.949044 | 11.041502 | 0.183471 | 162 | 0.427499 | -0.052306 |
| M2 | 10.135942 | 13.423061 | 0.179163 | 9.050146 | 11.165976 | 0.164958 | 162 | 0.326397 | -0.153408 |
| M3 | 10.138261 | 13.419378 | 0.179613 | 9.049969 | 11.142942 | 0.168399 | 162 | 0.326574 | -0.153232 |
| M4 | 10.114819 | 13.429373 | 0.178390 | 9.102698 | 11.193395 | 0.160852 | 162 | 0.273845 | -0.205960 |

M0 is the reference model; therefore M0's incremental MAE improvement versus
M0 is exactly `0.000000`. Positive values indicate improvement over M0 and
negative values indicate degradation.

## Population reconciliation

| season | eligible_feature_player_seasons | complete_canonical_outcome_rows | excluded_missing_outcomes |
| --- | --- | --- | --- |
| 2023 | 181 | 181 | 0 |
| 2024 | 173 | 173 | 0 |
| 2025 | 164 | 162 | 2 |

## Missing outcomes

| season | yahoo_player_id | canonical_name | position | nfl_player_id | original_treatment | corrected_treatment | supporting_evidence | outcome_effect | modeling_effect | classification_effect |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 2025 | 32695 | Brandon Aiyuk | WR | NO_NFL_OUTCOME | Temporary zero-production/no-stat sentinel in classification holdout integration | Retained with missing outcome and excluded from supervised regression | Official 2025 season ended with zero games played; torn ACL recovery, PUP/reserve status | No canonical finish rank or finish_vs_adp available | Excluded from 2025 regression; 162-row complete population | Excluded only from corrected regression, not rewritten in classification artifact |
| 2025 | 30161 | Joe Mixon | RB | NO_NFL_OUTCOME | Temporary zero-production/no-stat sentinel in classification holdout integration | Retained with missing outcome and excluded from supervised regression | 2025 season lost to foot/NFI injury; no NFL 2025 statistical row | No canonical finish rank or finish_vs_adp available | Excluded from 2025 regression; 162-row complete population | Excluded only from corrected regression, not rewritten in classification artifact |

## Source estimability

| season | source | player_seasons_with_posts | player_seasons_share | source_post_count_total | post_share_mean | post_share_std | player_seasons_with_vader | vader_mean_available | estimable_from_existing_labels |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 2023 | coach | 19 | 0.10497237569060773 | 52 | 0.025372383039594812 | 0.01710710955906293 | 19 | 19 | False |
| 2023 | fan | 69 | 0.3812154696132597 | 107 | 0.01753845641775359 | 0.010638447784404072 | 69 | 69 | True |
| 2023 | reporter | 0 | 0.0 | 0 |  |  | 0 | 0 | False |
| 2024 | coach | 41 | 0.23699421965317918 | 55 | 0.018507311217063862 | 0.012032993500230274 | 41 | 41 | True |
| 2024 | fan | 73 | 0.42196531791907516 | 109 | 0.022957877932611823 | 0.018196228688779202 | 73 | 73 | True |
| 2024 | reporter | 0 | 0.0 | 0 |  |  | 0 | 0 | False |

Reporter-specific predictors are not estimable from the existing development
labels because there are no classified Reporter records in 2023 or 2024.

## Secondary classification

| model | phase | accuracy | balanced_accuracy | roc_auc | majority_class | majority_prevalence | n |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Naive majority | 2024 validation | 0.5895953757225434 | 0.5 |  | 0.0 | 0.6243093922651933 | 173 |
| ADP-only | 2024 validation | 0.5895953757225434 | 0.5 | 0.6055647611157139 |  |  | 173 |
| Text plus ADP | 2024 validation | 0.5895953757225434 | 0.5 | 0.6055647611157139 |  |  | 173 |
| Naive majority | 2025 holdout | 0.6219512195121951 | 0.5 |  | 0.0 | 0.6219512195121951 | 164 |
| ADP-only | 2025 holdout | 0.6219512195121951 | 0.5 | 0.568785578747628 |  |  | 164 |
| Text plus ADP | 2025 holdout | 0.603658536585366 | 0.4947817836812144 | 0.577482605945604 |  |  | 164 |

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
