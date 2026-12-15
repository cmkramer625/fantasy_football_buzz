import unittest

import pandas as pd

from scripts import player_matching_fresh_validation as fresh


class FreshValidationTextTests(unittest.TestCase):
    def test_name_input_accepts_semicolon_and_newline_separators(self):
        self.assertEqual(
            fresh._split_player_names("A.J. Brown; D.K. Metcalf\r\nJa'Marr Chase"),
            ["A.J. Brown", "D.K. Metcalf", "Ja'Marr Chase"],
        )
        self.assertEqual(
            fresh._split_player_names("A.J. Brown, D.K. Metcalf"),
            ["A.J. Brown, D.K. Metcalf"],
        )

    def test_conservative_normalization_handles_punctuation_unicode_and_initials(self):
        self.assertEqual(fresh._normal_name("Ja’Marr Chase"), "jamarr chase")
        self.assertEqual(fresh._normal_name("Amon-Ra St. Brown"), "amon ra st brown")
        self.assertEqual(
            fresh._name_forms("A.J. Brown"),
            {"a j brown", "aj brown"},
        )

    def test_unique_and_suffix_variant_resolve_to_eligible_identity(self):
        eligible = pd.DataFrame(
            [
                {
                    "season": 2023,
                    "player_id": 32704,
                    "name": "Michael Pittman Jr.",
                    "position": "WR",
                }
            ]
        )
        broad = eligible.copy()
        eligible_index, broad_index = fresh._eligible_identity_indexes(
            eligible, broad
        )
        result = fresh._resolve_name(
            "Michael Pittman", 2023, eligible_index, broad_index
        )
        self.assertEqual(result["status"], "resolved")
        self.assertEqual(result["identity"]["player_id"], "32704")

    def test_ambiguous_names_are_not_substituted(self):
        eligible = pd.DataFrame(
            [
                {"season": 2023, "player_id": 1, "name": "A.J. Brown", "position": "WR"},
                {"season": 2023, "player_id": 2, "name": "AJ Brown", "position": "WR"},
            ]
        )
        broad = eligible.copy()
        eligible_index, broad_index = fresh._eligible_identity_indexes(
            eligible, broad
        )
        result = fresh._resolve_name(
            "AJ Brown", 2023, eligible_index, broad_index
        )
        self.assertEqual(result["status"], "ambiguous")
        self.assertEqual(
            {candidate[1] for candidate in result["candidate_identities"]},
            {"1", "2"},
        )

    def test_other_season_identity_is_reported_as_ineligible(self):
        eligible = pd.DataFrame(
            [
                {
                    "season": 2023,
                    "player_id": 123,
                    "name": "Example Player",
                    "position": "WR",
                }
            ]
        )
        broad = eligible.copy()
        eligible_index, broad_index = fresh._eligible_identity_indexes(
            eligible, broad
        )
        result = fresh._resolve_name(
            "Example Player", 2024, eligible_index, broad_index
        )
        self.assertEqual(result["status"], "season_ineligible")
        self.assertEqual(result["candidate_identities"][0][0], 2023)

    def test_unmatched_names_remain_unresolved(self):
        empty = pd.DataFrame(columns=["season", "player_id", "name", "position"])
        eligible_index, broad_index = fresh._eligible_identity_indexes(empty, empty)
        result = fresh._resolve_name(
            "Not a Yahoo player", 2023, eligible_index, broad_index
        )
        self.assertEqual(result["status"], "unresolved")
        self.assertEqual(result["candidate_identities"], [])

    def test_repeated_confirmed_identity_is_deduplicated_with_audit(self):
        eligible = pd.DataFrame(
            [
                {
                    "season": 2023,
                    "player_id": 30121,
                    "name": "Christian McCaffrey",
                    "position": "RB",
                }
            ]
        )
        eligible_index, broad_index = fresh._eligible_identity_indexes(
            eligible, eligible.copy()
        )
        identities, exceptions, duplicates = fresh._resolve_confirmed_submissions(
            ["Christian McCaffrey", "CHRISTIAN MCCAFFREY"],
            2023,
            "FV-2023-example",
            eligible_index,
            broad_index,
        )
        self.assertEqual(identities, {"30121"})
        self.assertEqual(exceptions, [])
        self.assertEqual(len(duplicates), 1)
        self.assertEqual(duplicates[0]["yahoo_player_id"], "30121")

    def test_uncertain_entries_are_kept_separate_from_confirmed_ids(self):
        eligible = pd.DataFrame(
            [
                {
                    "season": 2023,
                    "player_id": 30121,
                    "name": "Christian McCaffrey",
                    "position": "RB",
                }
            ]
        )
        eligible_index, broad_index = fresh._eligible_identity_indexes(
            eligible, eligible.copy()
        )
        ids, records = fresh._resolve_uncertain_submissions(
            ["CMC?"],
            2023,
            "FV-2023-example",
            eligible_index,
            broad_index,
        )
        self.assertEqual(ids, set())
        self.assertEqual(records[0]["resolution_status"], "unresolved")
        self.assertEqual(records[0]["uncertain_reference"], "CMC?")

    def test_completed_no_player_review_is_distinct_from_incomplete(self):
        self.assertTrue(
            fresh._is_explicit_completed_negative(
                "Complete",
                "No eligible players mentioned",
                [],
                [],
            )
        )
        self.assertFalse(
            fresh._is_explicit_completed_negative(
                "Not started",
                "No eligible players mentioned",
                [],
                [],
            )
        )

    def test_sample_draw_is_reproducible_stratified_and_without_replacement(self):
        sequence = (
            (2023, "matched"),
            (2023, "unmatched"),
            (2024, "matched"),
            (2024, "unmatched"),
        )
        populations = {
            key: [
                {
                    "season": key[0],
                    "sampling_status": key[1],
                    "reddit_post_id": f"{key[0]}-{key[1]}-{index}",
                }
                for index in range(20)
            ]
            for key in sequence
        }
        first = fresh._draw_without_replacement(populations, sequence, 5, 2021)
        second = fresh._draw_without_replacement(populations, sequence, 5, 2021)
        self.assertEqual(first, second)
        self.assertEqual(len(first), 20)
        self.assertEqual(
            len({(row["season"], row["reddit_post_id"]) for row in first}),
            20,
        )
        for key in sequence:
            self.assertEqual(
                sum(
                    row["season"] == key[0]
                    and row["sampling_status"] == key[1]
                    for row in first
                ),
                5,
            )

    def test_excel_chunking_preserves_unicode_and_line_breaks(self):
        text = "Player 🌟\r\n" + ("body\n" * 7_000)
        chunks = fresh._split_excel_text(text)
        self.assertEqual("".join(chunks), text)
        self.assertGreater(len(chunks), 1)


if __name__ == "__main__":
    unittest.main()
