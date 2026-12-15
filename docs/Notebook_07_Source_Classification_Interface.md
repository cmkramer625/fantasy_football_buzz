# Notebook 07 — Source Classification Interface

## Purpose and scope

Notebook 07 assigns a conservative apparent originating-source category to each
accepted player-post pair. It does not identify the Reddit account, authenticate
a quote, estimate source credibility, or evaluate predictive value.

The development population is restricted to 2023–2024. The implementation uses
the accepted targeted context first. If that context is missing, original title
and body text can supplement it only when the frozen matcher reports exactly one
eligible player in the post and the upstream context is not marked uncertain.
Full-post evidence is not propagated to a multi-player post. The private
classification includes all 28,557 sentiment input records, including rows with
unavailable targeted sentiment.

## Reproduction

From the repository root, using the registered `fantasy-football` kernel:

```bash
.venv/bin/jupyter nbconvert --to notebook --execute --inplace \
  --ExecutePreprocessor.kernel_name=fantasy-football \
  notebooks/07_Source_Classification.ipynb
```

The notebook reads the accepted
`data/sentiment_output/player_post_sentiment_2023_2024.parquet` and the four
established 2023–2024 Reddit collection files under `reddit_output/`. It does
not load 2025 inputs or NFL outcomes. It rebuilds the accepted frozen matcher
on these development posts and requires exact equality of player-post keys and
mention-occurrence totals with the Notebook 06 input before classification.

## Reusable interface

```python
from scripts.source_classification import classify_player_posts

classified = classify_player_posts(player_posts)
```

The default development guard permits only 2023 and 2024. Required keys are
`season`, `subreddit`, `reddit_post_id`, and `yahoo_player_id`; keys must be
present and unique. Classification preserves every input field and one row per
input player-post pair. The routine uses `evaluated_player_targeted_context`.
Optional fallback fields are `source_text_context`,
`source_context_player_safe`, `matched_players_in_post`, and `attribution_status`.
The fallback is accepted only with an explicit safe flag and exactly one
upstream-matched player.

## Rule categories and provenance

Rule version: `source-rules-v1`. Role attribution requires a local statement,
reporting, or opinion cue; isolated words such as “coach”, “reporter”, or “said”
do not establish a category. Quoted first-person language is not attributed to
the Reddit author. Hypothetical coach statements are not treated as actual
attribution. A coach statement relayed by a reporter remains Coach unless the
text independently supports the reporter's own observation.

| Category | Operational interpretation |
|---|---|
| Coach | Text explicitly connects a coach/coaching role to a statement or report. |
| Reporter | Text explicitly identifies a journalist/reporter as the origin of reporting or observation. |
| Fan | Text contains an explicit first-person fantasy opinion or draft/roster recommendation outside quoted material. |
| Other | Text explicitly attributes a statement to the player, team, league, or agent without a more specific coach/reporter source. |
| Mixed | More than one source category has separate, supported evidence for the same player's discussion. |
| Unknown | Evidence is absent, vague, upstream-uncertain, or not safely player-specific. |

Audit columns:

| Column | Meaning |
|---|---|
| `source_category` | One mutually exclusive primary category. |
| `source_rule_id` | Versioned deterministic rule identifier. |
| `source_attribution_method` | Rule-based targeted-context method. |
| `source_evidence_categories` | Supported evidence category/category list. |
| `source_context_scope` | Targeted context, single-player fallback, or unavailable player-specific context. |
| `source_attribution_ambiguous` | Boolean ambiguity/insufficient-context indicator; not a probability. |
| `source_uncertainty_reason` | Short reason when attribution is uncertain. |

Row-level Reddit context and source evidence are private and remain under ignored
`data/`. Notebook outputs contain only aggregate tables and charts.

## Development results

Observed player-post population: 28,557 unique keys. Source percentages use all
classified player-post pairs as the denominator.

| Primary category | Records | Share |
|---|---:|---:|
| Coach | 107 | 0.375% |
| Reporter | 0 | 0.000% |
| Fan | 216 | 0.756% |
| Other | 33 | 0.116% |
| Mixed | 0 | 0.000% |
| Unknown | 28,201 | 98.753% |

Single-source coverage (Coach, Reporter, Fan, or Other) is 356/28,557 (1.247%).
Mixed attribution is 0%; unknown attribution is 98.753%. These results show the
conservatism and limits of explicit text-based evidence, not source prevalence in
all Reddit discussion.

| Season | Coach | Reporter | Fan | Other | Mixed | Unknown | Total |
|---|---:|---:|---:|---:|---:|---:|---:|
| 2023 | 52 | 0 | 107 | 21 | 0 | 14,777 | 14,957 |
| 2024 | 55 | 0 | 109 | 12 | 0 | 13,424 | 13,600 |

All 9,617 unavailable targeted-sentiment records remain in the output; they are
unknown when no safe source context is available. The remaining 18,940 records
have available sentiment. Of those, 18,584 are unknown and 356 have a single
source label. Source-specific sentiment statistics are descriptive only and
should be interpreted with their small denominators: Coach `n=107`, Reporter
`n=0`, Fan `n=216`.

## Focused diagnostic review

The notebook creates `data/source_output/source_classification_review_40.csv`,
a private 40-record, deterministic, stratified worksheet. The review covered
10 Coach, 8 Fan, 5 Other, and 17 Unknown records; it included 9 rows with
unavailable targeted sentiment, 19 title-only records, and 9 records marked
ambiguous by the upstream context extractor. No development Reporter or Mixed
examples were available in the sample. Synthetic rule tests cover these
categories and their edge cases.

The qualitative review was AI-assisted by Copilot. It was not independent human
annotation, representative sampling, or ground truth. Review identified and
prompted corrections for hypothetical coach references, quoted coach first
person, abbreviated coach roles, and broad speaker-verb proximity. Unknown
labels remain expected for short titles, lists, vague “sources” references, and
unresolved multi-player context. No accuracy or population-level precision claim
is made.

## Local output inventory

- `data/source_output/player_post_source_2023_2024.parquet` — authoritative typed private output.
- `data/source_output/player_post_source_2023_2024.csv` — convenience export.
- `data/source_output/source_category_summary.csv`
- `data/source_output/source_category_by_season_counts.csv`
- `data/source_output/source_category_by_season_shares.csv`
- `data/source_output/source_by_sentiment_availability.csv`
- `data/source_output/source_sentiment_summary.csv`
- `data/source_output/source_rule_summary.csv`
- `data/source_output/source_classification_review_40.csv` — private review worksheet.
- `docs/figures/source_07/source_category_distribution.png`
- `docs/figures/source_07/source_category_by_season.png`

Because `.gitignore` protects the complete `data/` tree, the private tables are
not committed. The two aggregate figures are committed. The frozen matcher and
sentiment module were not changed.
