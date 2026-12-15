import unittest

import pandas as pd

from scripts.predictive_modeling import (
    ADP_FEATURE_COLUMNS,
    evaluate_adp_baseline,
    evaluate_split,
    evaluate_holdout,
    freeze_feature_columns,
)


class PredictiveModelingTests(unittest.TestCase):
    def setUp(self):
        train = []
        validation = []
        for i in range(20):
            train.append({
                "beat_adp": i % 2,
                "adp_preseason_pick": 1 + i,
                "post_count": i % 5,
                "vader_mean": (i % 3 - 1) / 2,
            })
        for i in range(20):
            validation.append({
                "beat_adp": (i + 1) % 2,
                "adp_preseason_pick": 21 + i,
                "post_count": i % 4,
                "vader_mean": (i % 3 - 1) / 2,
            })
        self.train = pd.DataFrame(train)
        self.validation = pd.DataFrame(validation)

    def test_adp_only_baseline(self):
        result = evaluate_adp_baseline(self.train, self.validation)
        self.assertIn("accuracy", result)
        self.assertIn("roc_auc", result)
        self.assertGreaterEqual(result["accuracy"], 0)
        self.assertLessEqual(result["accuracy"], 1)
        self.assertGreaterEqual(result["roc_auc"], 0)
        self.assertLessEqual(result["roc_auc"], 1)

    def test_missing_validation_feature_fails(self):
        with self.assertRaises(KeyError):
            evaluate_split(self.train, self.validation, ("missing_feature",))

    def test_missing_target_fails(self):
        train = self.train.copy()
        train.loc[0, "beat_adp"] = None
        with self.assertRaises(ValueError):
            evaluate_adp_baseline(train, self.validation)

    def test_frozen_feature_column_tuple_is_deterministic(self):
        first = freeze_feature_columns()
        second = freeze_feature_columns()
        self.assertEqual(first, second)
        self.assertTrue(all(isinstance(column, str) for column in first))

    def test_imputed_missing_text_feature_is_supported(self):
        train = self.train.copy()
        validation = self.validation.copy()
        train["vader_mean"] = None
        validation["vader_mean"] = None
        result = evaluate_split(
            train,
            validation,
            ("adp_preseason_pick", "vader_mean"),
        )
        self.assertIn("coefficients", result)

    def test_holdout_requires_explicit_selected_c_and_population(self):
        holdout = self.validation.copy()
        result = evaluate_holdout(
            self.train,
            holdout,
            ("adp_preseason_pick", "post_count"),
            selected_c=0.1,
        )
        self.assertEqual(result["holdout_n"], len(holdout))
        self.assertEqual(result["selected_c"], 0.1)


if __name__ == "__main__":
    unittest.main()
