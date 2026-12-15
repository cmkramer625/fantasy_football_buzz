import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from scripts.outcome_integration import build_canonical_regression_outcomes
from scripts.regression_analysis import (
    MODEL_SPECS,
    build_naive_predictions,
    calculate_regression_metrics,
    prepare_regression_frame,
)
from scripts.predictive_modeling import naive_majority_benchmark


class RegressionAnalysisTests(unittest.TestCase):
    def test_canonical_outcome_direction_and_exact_rank_match(self):
        frame = pd.DataFrame([
            {
                "season": 2023, "position": "WR", "yahoo_player_id": "1",
                "adp_preseason_pick": 10.0, "adp_preseason_rank": 1,
                "finish_pos_rank": 1, "finish_vs_adp_rank": 0,
                "ppr": 200.0, "nfl_player_id": "nfl-1",
                "outcome_status": "season_outcome_available",
            },
            {
                "season": 2023, "position": "WR", "yahoo_player_id": "2",
                "adp_preseason_pick": 20.0, "adp_preseason_rank": 2,
                "finish_pos_rank": 2, "finish_vs_adp_rank": 0,
                "ppr": 100.0, "nfl_player_id": "nfl-2",
                "outcome_status": "season_outcome_available",
            },
        ])
        result = build_canonical_regression_outcomes(frame)
        self.assertEqual(result["canonical_adp_pos_rank"].tolist(), [1.0, 2.0])
        self.assertEqual(result["canonical_finish_pos_rank"].tolist(), [1.0, 2.0])
        self.assertTrue(result["exact_rank_match"].all())
        self.assertTrue(result["finish_vs_adp"].eq(0).all())

    def test_tie_uses_average_rank_and_outcome_direction(self):
        frame = pd.DataFrame([
            {"season": 2023, "position": "QB", "yahoo_player_id": "1",
             "adp_preseason_pick": 10.0, "adp_preseason_rank": 1,
             "finish_pos_rank": 1, "finish_vs_adp_rank": 0, "ppr": 300.0,
             "nfl_player_id": "nfl-1", "outcome_status": "season_outcome_available"},
            {"season": 2023, "position": "QB", "yahoo_player_id": "2",
             "adp_preseason_pick": 10.0, "adp_preseason_rank": 1,
             "finish_pos_rank": 1, "finish_vs_adp_rank": 0, "ppr": 300.0,
             "nfl_player_id": "nfl-2", "outcome_status": "season_outcome_available"},
        ])
        result = build_canonical_regression_outcomes(frame)
        self.assertTrue(result["canonical_adp_pos_rank"].eq(1.5).all())
        self.assertTrue(result["canonical_finish_pos_rank"].eq(1.5).all())
        self.assertTrue(result["exact_rank_match"].all())

    def test_missing_outcome_is_excluded_and_preserved(self):
        frame = pd.DataFrame([
            {"season": 2025, "position": "WR", "yahoo_player_id": "32695",
             "adp_preseason_pick": 129.8, "adp_preseason_rank": 10,
             "finish_pos_rank": np.nan, "finish_vs_adp_rank": np.nan,
             "ppr": np.nan, "nfl_player_id": "NO_NFL_OUTCOME",
             "outcome_status": "no_regular_season_nfl_stats"},
        ])
        result = build_canonical_regression_outcomes(frame)
        self.assertFalse(result.loc[0, "modeling_eligible"])
        self.assertTrue(pd.isna(result.loc[0, "finish_vs_adp"]))

    def test_zero_prediction_metrics(self):
        actual = np.array([3.0, -2.0, 0.0])
        predicted = np.zeros(3)
        metrics = calculate_regression_metrics(actual, predicted)
        self.assertAlmostEqual(metrics["mae"], 5 / 3)
        self.assertAlmostEqual(metrics["rmse"], np.sqrt((9 + 4) / 3))
        self.assertLessEqual(metrics["r_squared"], 0)

    def test_naive_zero_predictions_and_benchmark(self):
        frame = pd.DataFrame({"finish_vs_adp": [1.0, -1.0, 2.0]})
        np.testing.assert_array_equal(build_naive_predictions(frame), np.zeros(3))
        train = pd.DataFrame({"beat_adp": [0, 0, 1]})
        evaluation = pd.DataFrame({"beat_adp": [1, 0, 1]})
        benchmark = naive_majority_benchmark(train, evaluation)
        self.assertEqual(benchmark["majority_class"], 0)
        self.assertAlmostEqual(benchmark["accuracy"], 1 / 3)
        self.assertAlmostEqual(benchmark["balanced_accuracy"], 0.5)

    def test_explicit_predictor_allowlists(self):
        self.assertEqual(MODEL_SPECS["B0"], ())
        self.assertIn("adp_preseason_pick", MODEL_SPECS["M0"])
        self.assertIn("late_preseason_post_share", MODEL_SPECS["M3"])
        self.assertIn("coach_post_share", MODEL_SPECS["M4"])
        self.assertNotIn("reporter_post_share", MODEL_SPECS["M4"])


if __name__ == "__main__":
    unittest.main()
