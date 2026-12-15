import unittest

import pandas as pd

from scripts.source_classification import classify_player_post, classify_player_posts


class SourceClassificationTests(unittest.TestCase):
    def classify(self, context, **extra):
        return classify_player_post({
            "season": 2023,
            "subreddit": "fantasyfootball",
            "reddit_post_id": "post-1",
            "yahoo_player_id": "player-1",
            "canonical_name": "Player One",
            "evaluated_player_targeted_context": context,
            "attribution_status": "available",
            **extra,
        })

    def test_explicit_coach_reporter_fan_and_other(self):
        examples = [
            ("The head coach said he will start.", "coach"),
            ("The beat writer observed a larger role.", "reporter"),
            ("I think I would draft him early.", "fan"),
            ("The team announced a new role.", "other"),
        ]
        for context, expected in examples:
            with self.subTest(expected=expected):
                self.assertEqual(self.classify(context)["source_category"], expected)

    def test_reporter_relay_of_coach_statement_is_coach(self):
        result = self.classify("The reporter said the head coach expects him to start.")
        self.assertEqual(result["source_category"], "coach")

    def test_explicit_reporter_reporting_and_coach_title_are_detected(self):
        self.assertEqual(
            self.classify("The reporter reported a larger role for him.")["source_category"],
            "reporter",
        )
        self.assertEqual(
            self.classify("The Bengals expect him to start, HC Zac Taylor said Tuesday.")[
                "source_category"
            ],
            "coach",
        )

    def test_quoted_coach_first_person_is_not_fan_evidence(self):
        result = self.classify(
            "Coach KOC said, “I think he will be OK.”",
            canonical_name="Player One",
        )
        self.assertEqual(result["source_category"], "coach")
        role_quote = self.classify(
            "Seahawks OC Ryan Grubb on Kenneth Walker: “I think he gets better every day."
        )
        self.assertEqual(role_quote["source_category"], "coach")

    def test_player_statement_is_other_without_organization_keyword_leakage(self):
        result = self.classify("Player One said he is ready for camp.")
        self.assertEqual(result["source_category"], "other")
        coach_quote = self.classify("Player One will practice today, coach Mike said.")
        self.assertEqual(coach_quote["source_category"], "coach")

    def test_head_coach_role_without_named_coach_is_supported(self):
        result = self.classify(
            "Bengals' HC on Player One's injury: “The timeline is several weeks.”"
        )
        self.assertEqual(result["source_category"], "coach")

    def test_hypothetical_coach_reference_does_not_establish_attribution(self):
        result = self.classify(
            "If a head coach says he does not know when Player One is returning, that is news."
        )
        self.assertEqual(result["source_category"], "unknown")

    def test_multiple_supported_sources_are_mixed(self):
        result = self.classify("The coach said he will start, but I think he is risky.")
        self.assertEqual(result["source_category"], "mixed")

    def test_unattributed_and_ambiguous_claims_remain_unknown(self):
        for context in ("He will be great.", "Apparently he will start.", ""):
            with self.subTest(context=context):
                self.assertEqual(self.classify(context)["source_category"], "unknown")

    def test_incidental_keywords_do_not_establish_a_source(self):
        result = self.classify("The coach and reporter were discussed by fans.")
        self.assertEqual(result["source_category"], "unknown")

    def test_uncertain_player_context_is_not_classified(self):
        result = self.classify("The head coach said he will start.", attribution_status="uncertain")
        self.assertEqual(result["source_category"], "unknown")
        no_context = self.classify(None, attribution_status="uncertain")
        self.assertEqual(no_context["source_context_scope"], "no_player_specific_context")

    def test_single_player_full_text_fallback_is_explicit_and_multi_player_is_blocked(self):
        record = {
            "season": 2023, "subreddit": "ff", "reddit_post_id": "p",
            "yahoo_player_id": "1", "canonical_name": "Player One",
            "evaluated_player_targeted_context": None, "attribution_status": "missing_usable_text",
            "matched_players_in_post": 1, "source_context_player_safe": True,
            "source_text_context": "The head coach said Player One will start.",
        }
        single = classify_player_post(record)
        self.assertEqual(single["source_category"], "coach")
        self.assertEqual(single["source_context_scope"], "single_player_post_fallback")
        record["matched_players_in_post"] = 2
        multiple = classify_player_post(record)
        self.assertEqual(multiple["source_category"], "unknown")

    def test_unavailable_sentiment_fields_and_keys_are_preserved(self):
        source = pd.DataFrame([{
            "season": 2023, "subreddit": "fantasyfootball", "reddit_post_id": "post-1",
            "yahoo_player_id": "player-1", "evaluated_player_targeted_context": "I think he is a value.",
            "sentiment_available": False, "vader_compound": None,
        }])
        result = classify_player_posts(source)
        self.assertEqual(result.loc[0, "source_category"], "fan")
        self.assertEqual(result.loc[0, "sentiment_available"], False)
        self.assertTrue(pd.isna(result.loc[0, "vader_compound"]))
        self.assertEqual(result.loc[0, "reddit_post_id"], "post-1")

    def test_duplicate_keys_and_unintended_seasons_fail(self):
        row = {
            "season": 2023, "subreddit": "ff", "reddit_post_id": "p",
            "yahoo_player_id": "1", "evaluated_player_targeted_context": "",
        }
        with self.assertRaises(ValueError):
            classify_player_posts(pd.DataFrame([row, row]))
        row["season"] = 2025
        with self.assertRaises(ValueError):
            classify_player_posts(pd.DataFrame([row]))
        row["season"] = 2023
        row["yahoo_player_id"] = ""
        with self.assertRaises(ValueError):
            classify_player_posts(pd.DataFrame([row]))

    def test_classification_is_deterministic(self):
        record = {
            "season": 2023, "subreddit": "ff", "reddit_post_id": "p",
            "yahoo_player_id": "1", "evaluated_player_targeted_context": "The coach said he will start.",
        }
        self.assertEqual(classify_player_post(record), classify_player_post(record))


if __name__ == "__main__":
    unittest.main()
