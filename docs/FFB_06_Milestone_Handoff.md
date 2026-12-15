# FFB 06 Milestone Handoff

## Status

PASS. Notebook 06, the reusable sentiment module, focused tests, private downstream
player-post export, aggregate tables, and presentation-ready figures are implemented.

## Repository and Integration

- Repository: `cmkramer625/fantasy_football_buzz`
- Branch: `data-exploration`
- Notebook: `notebooks/06_Sentiment_Analysis.ipynb`
- Reusable module: `scripts/sentiment_analysis.py`
- Focused tests: `tests/test_sentiment_analysis.py`

## Executed Results

The clean notebook execution used the project `.venv` and `fantasy-football`
Jupyter kernel. It loaded only 2023–2024 Reddit files and did not load 2025 data,
NFL outcomes, or predictive labels.

The upstream population reconciled exactly:

| Measure | Count |
|---|---:|
| Reddit posts | 47,366 |
| Matched posts | 11,692 |
| Player-post pairs | 28,557 |
| Accepted occurrences | 33,089 |
| Ambiguous occurrences excluded | 0 |

The exported player-post data contains 28,557 unique season/subreddit/post/player
keys:

| Season | Records |
|---|---:|
| 2023 | 14,957 |
| 2024 | 13,600 |

## Sentiment Coverage

- Targeted sentiment available: 18,940
- Targeted sentiment unavailable: 9,617
- Available attribution: 18,940
- Uncertain attribution: 9,609
- Missing usable text: 8
- Single-player records: 9,828
- Multi-player records: 18,729

## Method Descriptive Results

Comparable targeted observations include 18,940 records. Categorical counts,
including unavailable as a separate status, are:

| Method | Positive | Negative | Neutral | Unavailable |
|---|---:|---:|---:|---:|
| VADER | 4,156 | 2,057 | 12,727 | 9,617 |
| TextBlob | 4,406 | 1,915 | 12,619 | 9,617 |
| AFINN | 3,912 | 1,911 | 13,117 | 9,617 |

Pearson correlations over complete targeted-score observations were:

- VADER/TextBlob: 0.4781
- VADER/AFINN: 0.7480
- TextBlob/AFINN: 0.4665

Spearman correlations are stored in the aggregate export alongside the Pearson
correlations. Categorical agreement is descriptive only; scales and thresholds differ.

VADER compound is retained as the provisional primary measure because it is
course-aligned for social-media text and uses an explicit [-1, 1] compound scale.
No TextBlob or AFINN score was forced into that scale.

## Context and Aggregation

Targeted context is selected from original-location sentence spans identified by
accepted matcher occurrences. Repeated identical sentence text is deduplicated.
When a sentence contains multiple players, conservative semicolon or transition
clause separation is used only when it isolates the target. Otherwise the record is
marked uncertain and targeted sentiment is missing.

For multiple selected segments, each segment is scored independently and the three
method scores are averaged by segment. Unavailable segments remain missing.

## Diagnostic Review

The executed diagnostic export contains 40 records drawn exclusively from 2023–
2024. It includes 20 random records plus targeted categories and a small
supplemental set. The review was AI-assisted by the GitHub Copilot AI assistant,
not human-only ground truth or independent statistical validation.

The categories cover random development records, uncertain attribution, title-only
posts, negation, injury language, and method disagreement. Generic polarity is
explicitly not equated with fantasy outlook.

The private review file is:

- `data/sentiment_output/diagnostic_review_40.csv`

## Exports

Private player-post data:

- `data/sentiment_output/player_post_sentiment_2023_2024.parquet`
- `data/sentiment_output/player_post_sentiment_2023_2024.csv`

Aggregate tables:

- `data/sentiment_output/sentiment_score_distribution.csv`
- `data/sentiment_output/sentiment_class_counts.csv`
- `data/sentiment_output/sentiment_pearson_correlations.csv`
- `data/sentiment_output/sentiment_spearman_correlations.csv`
- `data/sentiment_output/categorical_agreement.csv`
- `data/sentiment_output/attribution_coverage.csv`
- `data/sentiment_output/coverage_by_post_type.csv`
- `data/sentiment_output/selected_player_weekly_vader.csv`

Figures:

- `docs/figures/sentiment_06/bounded_score_distributions.png`
- `docs/figures/sentiment_06/afinn_score_distribution.png`
- `docs/figures/sentiment_06/class_proportions.png`
- `docs/figures/sentiment_06/selected_player_weekly_vader.png`

The `data/` and `references/` directories remain Git-ignored. The private export
does not include raw original title/body/source text, only the targeted context
evaluated by the methods. Its post URL and flair fields remain in the in-memory
contract but are omitted from the exported CSV/Parquet if future privacy settings
require that behavior.

## Tests

The final unittest discovery run passed 66 tests, including 9 new sentiment tests.
The tests cover basic and empty scoring, score ranges, negation and punctuation,
single- and multi-player context, shared-sentence uncertainty, title-only posts,
deduplication, unique keys, and 2023–2024 season guards.

## Holdout and Limitations

No 2025 Reddit text, 2025 sentiment distribution, NFL outcome, or predictive target
was loaded or used to select methods or thresholds.

Known limitations:

- Lexicon polarity is not verified fantasy outlook.
- The frozen player matcher has conservative recall.
- AFINN is raw and unbounded.
- Shared-sentence attribution can remain unavailable.
- Injury and mixed-sentiment language may reverse apparent player-level implications.
- The 40-record review is qualitative and AI-assisted, not representative validation.
- Sentiment has not been aggregated to player-season or tested predictively.

## Recommended Notebook 07–08 Use

Notebook 07 should consume the player-post export for source-attribution design.
Notebook 08 should perform player-season aggregation and model comparison without
using 2025 text or outcomes for method selection.
