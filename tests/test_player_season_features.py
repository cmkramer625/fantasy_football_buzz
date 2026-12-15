import unittest

import pandas as pd

from scripts.player_season_features import build_player_season_features


def make_post(post_id, player_id, timestamp, score=None, vader_class="unavailable",
              source="unknown", available=False, mentions=1, season=2023):
    return {
        "season": season, "subreddit": "ff", "reddit_post_id": post_id,
        "yahoo_player_id": player_id, "vader_compound": score,
        "sentiment_available": available, "vader_class": vader_class,
        "original_post_timestamp": timestamp, "source_category": source,
        "player_mention_count": mentions,
    }


class PlayerSeasonFeatureTests(unittest.TestCase):
    def setUp(self):
        self.eligible = pd.DataFrame([
            {"season": 2023, "player_id": "1", "name": "Player One", "position": "WR"},
            {"season": 2023, "player_id": "2", "name": "Player Two", "position": "RB"},
        ])
        self.posts = pd.DataFrame([
            make_post("p1", "1", "2023-09-01T00:00:00Z", 0.0, "neutral", "fan", True, 2),
            make_post("p2", "1", "2023-09-06T00:00:00Z", 0.7, "positive", "coach", True),
            make_post("p4", "1", "2023-08-25T00:00:00Z", -0.5, "negative", "fan", True),
            make_post("p3", "1", "2023-08-20T00:00:00Z", None, "unavailable", "unknown"),
        ])

    def test_population_zero_discussion_and_missing_sentiment_semantics(self):
        result = build_player_season_features(self.posts, self.eligible)
        self.assertEqual(len(result), 2)
        observed = result.set_index("yahoo_player_id").loc["1"]
        zero = result.set_index("yahoo_player_id").loc["2"]
        self.assertEqual(observed["post_count"], 4)
        self.assertEqual(observed["sentiment_available_count"], 3)
        self.assertAlmostEqual(observed["vader_mean"], 0.2 / 3)
        self.assertAlmostEqual(observed["positive_sentiment_share"], 1 / 3)
        self.assertAlmostEqual(observed["negative_sentiment_share"], 1 / 3)
        self.assertAlmostEqual(observed["neutral_sentiment_share"], 1 / 3)
        self.assertEqual(zero["post_count"], 0)
        self.assertEqual(zero["has_discussion"], 0)
        self.assertEqual(zero["log_post_count"], 0)
        self.assertTrue(pd.isna(zero["vader_mean"]))
        self.assertTrue(pd.isna(zero["sentiment_coverage"]))

    def test_source_denominators_and_source_sentiment_missingness(self):
        result = build_player_season_features(self.posts, self.eligible)
        row = result.set_index("yahoo_player_id").loc["1"]
        self.assertEqual(row["coach_post_count"], 1)
        self.assertAlmostEqual(row["coach_post_share"], 1 / 4)
        self.assertEqual(row["fan_sentiment_available_count"], 2)
        self.assertEqual(row["reporter_sentiment_available_count"], 0)
        self.assertTrue(pd.isna(row["reporter_vader_mean"]))
        self.assertEqual(row["unknown_post_count"], 1)

    def test_final_fourteen_days_and_exclusive_cutoff(self):
        rows = pd.DataFrame([
            make_post("a", "1", "2023-08-23T00:00:00Z", 0.1, "positive", "fan", True),
            make_post("b", "1", "2023-08-24T00:00:00Z", 0.1, "positive", "fan", True),
            make_post("c", "1", "2023-09-07T00:00:00Z", 0.1, "positive", "fan", True),
        ])
        with self.assertRaises(ValueError):
            build_player_season_features(rows, self.eligible)
        rows = rows.iloc[:2]
        result = build_player_season_features(rows, self.eligible)
        row = result.set_index("yahoo_player_id").loc["1"]
        self.assertEqual(row["late_preseason_post_count"], 1)
        self.assertAlmostEqual(row["late_preseason_post_share"], 0.5)

    def test_duplicate_keys_and_unintended_seasons_fail(self):
        duplicate = pd.concat([self.posts.iloc[[0]], self.posts.iloc[[0]]], ignore_index=True)
        with self.assertRaises(ValueError):
            build_player_season_features(duplicate, self.eligible)
        unexpected = self.posts.iloc[[0]].copy()
        unexpected["yahoo_player_id"] = "999"
        with self.assertRaises(ValueError):
            build_player_season_features(unexpected, self.eligible)
        future = self.posts.copy()
        future["season"] = 2025
        future_eligible = pd.DataFrame([
            {"season": 2025, "player_id": "1", "name": "Player One", "position": "WR"}
        ])
        with self.assertRaises(ValueError):
            build_player_season_features(future, future_eligible)

    def test_generic_processor_accepts_explicit_synthetic_future_season(self):
        future = pd.DataFrame([
            make_post("p", "1", "2025-08-20T00:00:00Z", None, "unavailable", "unknown", season=2025)
        ])
        future_eligible = pd.DataFrame([
            {"season": 2025, "player_id": "1", "name": "Player One", "position": "WR"}
        ])
        result = build_player_season_features(
            future,
            future_eligible,
            season_windows={2025: ("2025-05-01", "2025-09-01")},
            development_seasons=(2025,),
        )
        self.assertEqual(len(result), 1)
        self.assertEqual(result.loc[0, "post_count"], 1)

    def test_output_schema_is_explicit_and_excludes_outcomes_and_engagement(self):
        result = build_player_season_features(self.posts, self.eligible)
        self.assertEqual(len(result.columns), 34)
        forbidden = ("fantasy_points", "finish", "upvotes", "score", "comment_count")
        self.assertFalse(any(any(term in column.lower() for term in forbidden) for column in result))

    def test_aggregation_is_deterministic(self):
        first = build_player_season_features(self.posts, self.eligible)
        second = build_player_season_features(self.posts, self.eligible)
        pd.testing.assert_frame_equal(first, second)


if __name__ == "__main__":
    unittest.main()
