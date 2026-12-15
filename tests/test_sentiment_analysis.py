import math
import unittest

import pandas as pd

from scripts.sentiment_analysis import (
    aggregate_segment_scores,
    build_sentiment_dataset,
    classification_agreement,
    extract_player_targeted_context,
    minimize_sentiment_text,
    score_text,
    validate_season_windows,
)


class SentimentAnalysisTests(unittest.TestCase):
    def test_basic_scores_and_ranges(self):
        result = score_text("This player is great! :)")
        self.assertTrue(result["sentiment_available"])
        self.assertGreater(result["vader_compound"], 0)
        self.assertGreaterEqual(result["textblob_polarity"], -1)
        self.assertLessEqual(result["textblob_polarity"], 1)
        self.assertTrue(math.isfinite(result["afinn_score"]))

    def test_empty_text_is_unavailable_not_neutral(self):
        result = score_text("")
        self.assertFalse(result["sentiment_available"])
        self.assertIsNone(result["vader_compound"])
        self.assertEqual(result["vader_class"], "unavailable")

    def test_cleaning_preserves_negation_punctuation_and_link_anchor(self):
        cleaned = minimize_sentiment_text(
            "[removed] I am not good!!! See [fantasy news](https://example.com)"
        )
        self.assertIn("not good!!!", cleaned)
        self.assertIn("fantasy news", cleaned)
        self.assertNotIn("https://", cleaned)

    def test_single_player_context(self):
        pair = {
            "yahoo_player_id": "1",
            "original_title": "Player One is injured.",
            "original_body": "He should miss the opener.",
        }
        occurrences = [{
            "yahoo_player_id": "1",
            "location": "title",
            "offset_start": 0,
            "offset_end": 10,
        }]
        context = extract_player_targeted_context(pair, occurrences)
        self.assertEqual(context["attribution_status"], "available")
        self.assertIn("Player One", context["evaluated_player_targeted_context"])

    def test_multi_player_shared_sentence_is_uncertain(self):
        pair = {
            "yahoo_player_id": "1",
            "original_title": "Player One and Player Two",
            "original_body": "",
        }
        occurrences = [
            {"yahoo_player_id": "1", "location": "title", "offset_start": 0, "offset_end": 10},
            {"yahoo_player_id": "2", "location": "title", "offset_start": 15, "offset_end": 25},
        ]
        context = extract_player_targeted_context(pair, occurrences)
        self.assertEqual(context["attribution_status"], "uncertain")

    def test_conservative_clause_separation(self):
        pair = {
            "yahoo_player_id": "1",
            "original_title": "Player One is great; Player Two is terrible",
            "original_body": "",
        }
        occurrences = [
            {"yahoo_player_id": "1", "location": "title", "offset_start": 0, "offset_end": 10},
            {"yahoo_player_id": "2", "location": "title", "offset_start": 22, "offset_end": 32},
        ]
        context = extract_player_targeted_context(pair, occurrences)
        self.assertEqual(context["attribution_status"], "available")
        self.assertIn("Player One", context["evaluated_player_targeted_context"])

    def test_title_only_post_and_repeated_mention_deduplication(self):
        pair = {
            "yahoo_player_id": "1",
            "original_title": "Player One is great. Player One is elite.",
            "original_body": "",
        }
        occurrences = [
            {"yahoo_player_id": "1", "location": "title", "offset_start": 0, "offset_end": 10},
            {"yahoo_player_id": "1", "location": "title", "offset_start": 22, "offset_end": 32},
        ]
        context = extract_player_targeted_context(pair, occurrences)
        self.assertGreaterEqual(context["selected_context_segment_count"], 1)

    def test_segment_average_is_documented_and_deterministic(self):
        first = aggregate_segment_scores(["Good player.", "Great player."])
        second = aggregate_segment_scores(["Good player.", "Great player."])
        self.assertEqual(first["vader_compound"], second["vader_compound"])

    def test_classification_agreement_excludes_unavailable_from_both_counts(self):
        result = classification_agreement(
            ["positive", "negative", "unavailable", None, "neutral", " "],
            ["positive", "positive", "neutral", "negative", "neutral", "positive"],
        )
        self.assertEqual(result["agree"], 2)
        self.assertEqual(result["comparable_records"], 3)
        self.assertAlmostEqual(result["agreement_rate"], 2 / 3)
        self.assertGreaterEqual(result["agreement_rate"], 0)
        self.assertLessEqual(result["agreement_rate"], 1)

    def test_classification_agreement_empty_population_is_explicit(self):
        result = classification_agreement(["unavailable", None], [None, "unavailable"])
        self.assertEqual(result["agree"], 0)
        self.assertEqual(result["comparable_records"], 0)
        self.assertIsNone(result["agreement_rate"])

    def test_season_window_validation_uses_inclusive_start_exclusive_end(self):
        windows = {2023: ("2023-05-01", "2023-09-07")}
        valid = pd.DataFrame({
            "season": [2023, 2023],
            "timestamp": ["2023-05-01T00:00:00Z", "2023-09-06T23:59:59Z"],
        })
        validate_season_windows(valid, windows, "season", "timestamp")
        invalid = pd.DataFrame({
            "season": [2023],
            "timestamp": ["2023-09-07T00:00:00Z"],
        })
        with self.assertRaises(ValueError):
            validate_season_windows(invalid, windows, "season", "timestamp")

    def test_unique_keys_and_development_season_guard(self):
        pair = {
            "season": 2023,
            "subreddit": "fantasyfootball",
            "reddit_post_id": "post-1",
            "yahoo_player_id": "1",
            "canonical_name": "Player One",
            "position": "WR",
            "occurrence_count": 1,
            "original_title": "Player One is great",
            "original_body": "",
        }
        occurrence = {
            "season": 2023,
            "subreddit": "fantasyfootball",
            "reddit_post_id": "post-1",
            "yahoo_player_id": "1",
            "location": "title",
            "offset_start": 0,
            "offset_end": 10,
        }
        output = build_sentiment_dataset([pair], [occurrence], [{
            "season": 2023,
            "subreddit": "fantasyfootball",
            "id": "post-1",
            "created_utc": 1682899406,
        }])
        self.assertEqual(len(output), 1)
        bad = dict(pair)
        bad["season"] = 2025
        with self.assertRaises(ValueError):
            build_sentiment_dataset([bad], [occurrence], [])

    def test_2025_support_does_not_change_default_2023_2024_behavior(self):
        pair = {
            "season": 2023,
            "subreddit": "fantasyfootball",
            "reddit_post_id": "post-1",
            "yahoo_player_id": "1",
            "canonical_name": "Player One",
            "position": "WR",
            "occurrence_count": 1,
            "original_title": "Player One is great",
            "original_body": "",
        }
        occurrence = {
            "season": 2023,
            "subreddit": "fantasyfootball",
            "reddit_post_id": "post-1",
            "yahoo_player_id": "1",
            "location": "title",
            "offset_start": 0,
            "offset_end": 10,
        }
        posts = [{
            "season": 2023,
            "subreddit": "fantasyfootball",
            "id": "post-1",
            "created_utc": 1682899406,
        }]
        default_output = build_sentiment_dataset([pair], [occurrence], posts)
        explicit_output = build_sentiment_dataset(
            [pair], [occurrence], posts, allowed_seasons=(2023, 2024)
        )
        self.assertEqual(default_output, explicit_output)


if __name__ == "__main__":
    unittest.main()
