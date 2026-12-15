# Fresh Phase 3 Player-Matching Validation

## Status

PASS. The completed 100-post workbook passed all repository-level integrity checks, was frozen, and was evaluated without matcher tuning.

## Annotation Integrity

- Review IDs: 100 unique expected IDs.
- Complete reviews: 100.
- Confirmed player-post pairs: 209.
- Posts with confirmed eligible players: 58.
- Posts with no eligible players: 41.
- Uncertain references only: 1 post.
- Blocking annotation exceptions: 0.
- Human annotation methodology: AI-assisted proposal followed by approval from one human reviewer.
- This is not independent human-only ground truth or inter-reviewer agreement evidence.

Three completed-workbook body cells required routine Excel carriage-return normalization. The approved text meaning and annotation columns were preserved. No semantic annotations were changed.

## Fresh Sample

The sample contains 25 posts in each of the four frozen season and baseline-stratum combinations:

| Stratum | Population | Sample | Weight |
|---|---:|---:|---:|
| 2023 matched | 5,986 | 25 | 239.44 |
| 2023 unmatched | 17,983 | 25 | 719.32 |
| 2024 matched | 4,961 | 25 | 198.44 |
| 2024 unmatched | 18,186 | 25 | 727.44 |

## Primary Pair-Level Results

Primary truth uses confirmed annotations only. Uniquely resolved uncertain references remain excluded.

| Metric | Unweighted | Design-weighted |
|---|---:|---:|
| Precision | 1.000 | 1.000 |
| Recall | 0.603 | 0.492 |
| F1 | 0.752 | 0.660 |

Counts: 126 true positives, 0 false positives, and 83 false negatives. The unresolved-predicted-pair count is 0.

## Bootstrap

A stratified post-level percentile bootstrap resampled posts with replacement within season and frozen-baseline stratum. It used 2,000 replicates and random seed 2021.

- Precision 95% CI: [1.000, 1.000]
- Recall 95% CI: [0.328, 0.677]
- F1 95% CI: [0.493, 0.807]

The precision interval is degenerate because this sample has no false positives. Sparse errors and equal allocation across unequal populations limit precision of the estimates.

## Uncertainty Sensitivity

No uniquely resolved uncertain references were promoted, so the uncertainty sensitivity scenario equals primary truth. Ambiguous and unresolved uncertain text remains excluded.

## Error Analysis

The 83 false negatives are missing approved player-post pairs. Low recall alone does not authorize alias expansion or matcher tuning. Diagnostic categories, including surname-only references, abbreviations, contextual references, punctuation, and ambiguous identities, should be treated as hypotheses unless directly verified.

## Development Versus Fresh

The 250-post Phase 3 development diagnostics are not independent validation and informed matcher tuning. The 100-post fresh sample is independent of that tuning process, while still limited to AI-assisted, human-reviewed annotations. The frozen implementation reported 245 random-sample true positives in Phase 3 development diagnostics versus 126 true positives in the fresh sample; populations and sampling design differ, so these counts are not directly population-normalized.
