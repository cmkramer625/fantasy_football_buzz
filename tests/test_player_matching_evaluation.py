import unittest

from scripts.evaluate_player_matching import (
    calculate_metrics,
    calculate_pair_counts,
    stratified_post_bootstrap,
    summarize_posts,
)


class PlayerMatchingEvaluationTests(unittest.TestCase):
    def test_pair_counts_deduplicate_and_hold_uncertain_predictions_out_of_fp(self):
        result = calculate_pair_counts(
            ["p1", "p1", "p2", "p3"],
            {"p1", "p4"},
            {"p2"},
        )

        self.assertEqual(result["tp"], 1)
        self.assertEqual(result["fp"], 1)
        self.assertEqual(result["fn"], 1)
        self.assertEqual(result["unresolved_predicted"], 1)
        self.assertEqual(result["tp_ids"], {"p1"})
        self.assertEqual(result["fp_ids"], {"p3"})
        self.assertEqual(result["fn_ids"], {"p4"})

    def test_metrics_use_aggregate_pair_counts(self):
        posts = [
            {"tp": 1, "fp": 0, "fn": 1, "unresolved_predicted": 0, "design_weight": 2},
            {"tp": 0, "fp": 1, "fn": 0, "unresolved_predicted": 0, "design_weight": 3},
        ]
        summary = summarize_posts(posts)

        self.assertEqual((summary["tp"], summary["fp"], summary["fn"]), (1, 1, 1))
        self.assertEqual((summary["weighted_tp"], summary["weighted_fp"], summary["weighted_fn"]), (2, 3, 2))
        self.assertAlmostEqual(summary["precision"], 0.5)
        self.assertAlmostEqual(summary["recall"], 0.5)
        self.assertAlmostEqual(summary["f1"], 0.5)
        self.assertAlmostEqual(summary["weighted_precision_recall_f1"]["precision"], 0.4)
        self.assertAlmostEqual(summary["weighted_precision_recall_f1"]["recall"], 0.5)
        self.assertAlmostEqual(summary["weighted_precision_recall_f1"]["f1"], 4 / 9)

    def test_sensitivity_promotion_changes_uncertain_candidate_to_tp_or_fn(self):
        primary = calculate_pair_counts({"p1"}, set(), {"p1"})
        promoted = calculate_pair_counts({"p1"}, {"p1"})

        self.assertEqual(primary["fp"], 0)
        self.assertEqual(primary["fn"], 0)
        self.assertEqual(primary["unresolved_predicted"], 1)
        self.assertEqual(promoted["tp"], 1)

        missed = calculate_pair_counts(set(), {"p1"})
        self.assertEqual(missed["fn"], 1)

    def test_stratified_bootstrap_is_reproducible_and_returns_bounded_intervals(self):
        posts = [
            {
                "season": 2023,
                "sample_stratum": "random_matched",
                "tp": 1,
                "fp": 0,
                "fn": 1,
                "design_weight": 3.0,
            },
            {
                "season": 2023,
                "sample_stratum": "random_matched",
                "tp": 1,
                "fp": 1,
                "fn": 0,
                "design_weight": 3.0,
            },
            {
                "season": 2024,
                "sample_stratum": "random_unmatched",
                "tp": 0,
                "fp": 0,
                "fn": 1,
                "design_weight": 5.0,
            },
            {
                "season": 2024,
                "sample_stratum": "random_unmatched",
                "tp": 0,
                "fp": 0,
                "fn": 1,
                "design_weight": 5.0,
            },
        ]

        first = stratified_post_bootstrap(posts, n_bootstrap=100, random_state=2021)
        second = stratified_post_bootstrap(posts, n_bootstrap=100, random_state=2021)

        self.assertEqual(first, second)
        self.assertEqual(first["valid_replicates"], 100)
        for key in ("precision_95_ci", "recall_95_ci", "f1_95_ci"):
            lower, upper = first[key]
            self.assertLessEqual(0.0, lower)
            self.assertLessEqual(lower, upper)
            self.assertLessEqual(upper, 1.0)

    def test_undefined_precision_is_not_reported_as_zero(self):
        metrics = calculate_metrics(tp=0, fp=0, fn=4)
        self.assertIsNone(metrics["precision"])
        self.assertEqual(metrics["recall"], 0.0)
        self.assertEqual(metrics["f1"], 0.0)

    def test_bootstrap_reports_valid_draws_for_each_metric(self):
        result = stratified_post_bootstrap(
            [
                {
                    "season": 2024,
                    "sample_stratum": "random_unmatched",
                    "tp": 0,
                    "fp": 0,
                    "fn": 2,
                    "design_weight": 4.0,
                },
                {
                    "season": 2024,
                    "sample_stratum": "random_unmatched",
                    "tp": 0,
                    "fp": 0,
                    "fn": 1,
                    "design_weight": 4.0,
                },
            ],
            n_bootstrap=100,
            random_state=2021,
        )

        self.assertEqual(result["valid_replicates"], 0)
        self.assertEqual(
            result["valid_replicates_by_metric"],
            {"precision": 0, "recall": 100, "f1": 100},
        )
        self.assertIsNone(result["precision_95_ci"])
        self.assertEqual(result["recall_95_ci"], [0.0, 0.0])
        self.assertEqual(result["f1_95_ci"], [0.0, 0.0])


if __name__ == "__main__":
    unittest.main()
