# FFB 09–10 Remediation Findings

## Primary continuous findings

The development-selected primary regression model is **M2** (ADP, log attention, discussion indicator, targeted VADER mean, and VADER availability indicator; Ridge alpha 100). On 2024 validation, M2 has MAE 10.1359, RMSE 13.4231, and R-squared 0.1792 (n=173). It improves MAE by 0.7138 (6.58%) versus B0 and 0.0191 (0.19%) versus M0.

On 2025, M2 has MAE 9.0501, RMSE 11.1660, R-squared 0.1650 (n=162). It improves MAE by 0.3264 versus B0 but degrades MAE by 0.1534 versus M0. M0 remains stronger on holdout MAE and is the only fitted model to improve versus M0 in the 2025 comparison. M1 similarly degrades by 0.0523, M3 by 0.1532, and M4 by 0.2060.

## Model comparison

| Model | 2024 MAE | 2024 RMSE | 2024 R2 | 2025 MAE | 2025 RMSE | 2025 R2 | 2025 improvement vs M0 |
|---|---:|---:|---:|---:|---:|---:|---:|
| B0 | 10.8497 | 14.8157 | 0.0000 | 9.3765 | 12.2192 | 0.0000 | -0.4798 |
| M0 | 10.1550 | 13.5011 | 0.1696 | 8.8967 | 11.0341 | 0.1846 | 0.0000 |
| M1 | 10.1520 | 13.4783 | 0.1724 | 8.9490 | 11.0415 | 0.1835 | -0.0523 |
| M2 | 10.1359 | 13.4231 | 0.1792 | 9.0501 | 11.1660 | 0.1650 | -0.1534 |
| M3 | 10.1383 | 13.4194 | 0.1796 | 9.04997 | 11.1429 | 0.1684 | -0.1532 |
| M4 | 10.1148 | 13.4294 | 0.1784 | 9.1027 | 11.1934 | 0.1609 | -0.2060 |

## Paired holdout absolute-error differences versus M0

Bootstrap 95% intervals (2,000 paired resamples) for candidate minus M0 absolute error: M1 [-0.0432, 0.1458], M2 [-0.0209, 0.3466], M3 [-0.0259, 0.3448], M4 [0.0162, 0.4068]. These intervals are descriptive and not significance claims.

## Source estimability

Reporter-specific predictors are not estimable: no development 2023 or 2024 player-seasons have classified Reporter records. Coach and Fan predictors are sparse: Coach has 19/181 2023 player-seasons and 41/173 2024; Fan has 69/181 and 73/173. Fan is supported in both seasons; Coach is supported only weakly in 2023 but is variable in 2024. M4 is reported only as exploratory.

## Secondary classification

Naive 2024 majority benchmark (class 0) predicts 58.96% accuracy and 0.500 balanced accuracy. The existing ADP-only and text-plus-ADP classifications also predict 58.96% accuracy and 0.500 balanced accuracy, so neither demonstrates accuracy improvement. In 2025, the naive majority benchmark predicts 62.20% accuracy and 0.500 balanced accuracy. ADP-only matches 62.20% accuracy; text-plus-ADP has 60.37% accuracy and 0.4948 balanced accuracy. Exact rank matches are not counted as positive under the strict binary beat-ADP definition.

## Missing outcomes and ADP provenance

Aiyuk and Mixon are excluded from 2025 supervised regression because 2025 regular-season outcomes are unavailable; public evidence indicates season-long nonparticipation/injury rather than identity mismatch. The Yahoo ADP data is a conditional, unverified historical proxy because retrieval was retrospective and exact historical snapshot provenance cannot be established from the repository or authoritative API documentation inspected. Results should not be described as validated preseason predictive evidence.

## Academic findings

Development evidence is inconclusive on incremental attention and sentiment. M2 is slightly strongest under 2024 MAE, but M0 is stronger on the actual 2025 continuous holdout. No fitted text model shows a clear positive final-season MAE improvement; M4 worsens error. Attention, sentiment, timing and source findings are predictive associations and do not establish causation.
