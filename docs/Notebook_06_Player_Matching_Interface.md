# Notebook 06 Player-Matching Interface

## Purpose

Notebook 06 consumes the frozen Phase 3 player matcher to turn Reddit post text into canonical player-post matches. It must not rerun development annotations or use private manual-validation workbooks.

## Python Interface

```python
from scripts.player_matching import match_posts

result = match_posts(posts, seasons=(2023, 2024))
player_post_matches = result["player_post_matches"]
occurrences = result["occurrences"]
ambiguities = result["ambiguities"]
```

## Input Records

Each post dictionary requires:

- `season`: 2023 or 2024.
- `reddit_post_id`: stable post identifier.
- `title`: original Reddit title; an empty string is allowed.
- `body`: original Reddit body; an empty string is allowed for deleted or removed posts.

Recommended optional fields: `subreddit`, `url`, `author`, and `created_utc`. These fields are preserved in downstream joins only when supplied, but are not needed for matching.

## Output: Player-Post Matches

`player_post_matches` contains one record per unique season/post/player pair with:

- `season`, `subreddit`, `reddit_post_id`
- `original_title`, `original_body`, `original_combined_text`
- `yahoo_player_id`, `canonical_name`, `position`
- `matching_methods`: sorted distinct methods used for the player
- `occurrence_count`: number of accepted occurrences

## Output: Occurrences

`occurrences` contains accepted match occurrences with:

- Post identity and original text fields
- `location`: `title` or `body`
- `offset_start`, `offset_end`: half-open offsets into the original location text
- `matched_text`: exact source slice
- `matching_method`, `match_tier`
- `alias_text`, `matching_policy`, `context_support`
- Canonical `yahoo_player_id`, `canonical_name`, and `position`

## Ambiguities

`ambiguities` reports overlapping or broad-population identity ambiguity. Ambiguous occurrences are not emitted as player-post matches. Notebook 06 should preserve this flag for quality analysis and should not silently select one identity.

## Multiple-Player Posts

One post may produce multiple player-post records and multiple occurrence records. Aggregate sentiment or player-specific features by canonical Yahoo identity, not merely by post text.

## Preprocessing and Quality Flags

Preserve the original title and body. Do not normalize or rewrite source text before matching. The matcher performs its own exact, frozen normalization internally. Recommended downstream flags include deleted/removed body status, ambiguity count, occurrence count, and whether a match came from the title or body.

## Zero-Mention Handling

A post absent from `player_post_matches` may contain no eligible player mention, or it may contain a miss or an ambiguity. It must not be interpreted as proof that no player is discussed. For player-season aggregation, also distinguish zero matched posts from players with no detected Reddit discussion.

## Known Limitations

- The matcher is conservative and incomplete recall may bias coverage toward explicitly surfaced names.
- Only 2023 and 2024 populations are supported.
- No fuzzy or surname-only matching is introduced.
- Context-dependent aliases remain subject to the frozen football-context rule.
- Fresh validation precision was high in a small sample, but population-level precision must not be assumed perfect.
- Private annotation workbooks are not runtime dependencies.
