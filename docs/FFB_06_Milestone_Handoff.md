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

Every input Reddit timestamp and every output player-post timestamp passed the
season-specific windows already established in Notebook 05: 2023-05-01 inclusive
to 2023-09-07 exclusive, and 2024-05-01 inclusive to 2024-09-05 exclusive.
The notebook raises an explicit error for invalid timestamps, unknown seasons, or
records outside those windows.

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

All three methods scored 18,940 records; unavailable scores were kept distinct
from neutral. The class table below reports the full player-post population
(28,557) as its denominator:

| Method | Positive | Negative | Neutral | Unavailable |
|---|---:|---:|---:|---:|
| VADER | 4,156 | 2,057 | 12,727 | 9,617 |
| TextBlob | 4,406 | 1,915 | 12,619 | 9,617 |
| AFINN | 3,912 | 1,911 | 13,117 | 9,617 |

Correlations use the same 18,940 complete cases with all three scores available.
Pearson correlations were:

- VADER/TextBlob: 0.4781
- VADER/AFINN: 0.7480
- TextBlob/AFINN: 0.4665

Spearman correlations were:

- VADER/TextBlob: 0.4173
- VADER/AFINN: 0.7165
- TextBlob/AFINN: 0.4096

Corrected categorical agreement also uses only rows where both methods have
available classifications. Each pair has n=18,940:

| Pair | Agreement | Rate |
|---|---:|---:|
| VADER/TextBlob | 14,182 | 0.7488 |
| VADER/AFINN | 16,718 | 0.8827 |
| TextBlob/AFINN | 14,071 | 0.7429 |

Agreement remains descriptive only; the methods have different scales and
classification thresholds.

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
2024: 20 seeded random cases, targeted cases for uncertain attribution, title-only
posts, negation, injury language, method disagreement, and irony/sarcasm, plus
supplemental records. The record-specific source review is AI-assisted by the
GitHub Copilot AI assistant; no human review or independent ground truth is claimed.
The assistant assessed source context and player attribution before comparing
individual method outputs where practical. The annotations were not generated
from VADER, TextBlob, AFINN, or matcher attribution classifications.

Representative findings:

- **Success:** A headline reporting continued team commitment to Joe Mixon receives
  positive VADER/AFINN language scores, consistent with a plausible role-security
  implication.
- **Failure:** A post clearly expresses low expectations for Kenneth Walker, while
  all three targeted classifications are positive or neutral.
- **Failure:** A sarcastic sentence praises a player's size while comparing him
  with Kyler Murray. Kyler is only an analogy; the sentiment belongs to Deuce
  Vaughn, so the extracted player attribution is wrong.
- **Mixed interpretation:** A Tyjae Spears injury report contrasts a narrow
  reassuring statement about knee stability with severe arthritis and ACL
  information. TextBlob turns positive on the local negation; that is not the
  overall fantasy outlook.
- **Context limitation:** A sentence says another player will back up Breece Hall
  after Hall recovers. The adverse backup-role wording describes the teammate, not
  Hall.

These are diagnostic examples, not estimates of population accuracy. Generic
emotional polarity is not equated with fantasy outlook.

The private review file is:

- `data/sentiment_output/diagnostic_review_40.csv`
- `data/sentiment_output/diagnostic_review_annotations.csv`

The review CSV contains private Reddit source text; both files are Git-ignored.
The annotation sidecar contains record-specific judgments and is required to
reproduce the qualitative review in a local execution. No source examples or
individual annotations are saved in the tracked notebook outputs.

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

The `data/` and `references/` directories remain Git-ignored. The private
player-post export contains the evaluated targeted context plus post URL and flair,
but not the full original title or body. Keep these local artifacts private; omit
URL/flair/context fields before any future sharing if required by privacy review.

## Tests

The final unittest discovery run passed 69 tests, including 12 focused sentiment
tests.
The tests cover basic and empty scoring, score ranges, negation and punctuation,
single- and multi-player context, shared-sentence uncertainty, title-only posts,
deduplication, unique keys, 2023–2024 season guards, strict timestamp windows,
paired available-classification agreement, and explicit empty comparison handling.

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
