import unittest

from scripts.refine_player_matching_phase1 import (
    _boundary_cause,
    build_season_patterns,
    find_matches,
    normalize_identity,
    normalize_variants,
    normalize_with_mapping,
)


def _reference(name, player_id, season=2023):
    return {
        "season": season,
        "player_id": player_id,
        "player_selection": name,
        "position": "WR",
    }


def _broad(name, player_id, season=2023):
    return {
        "season": season,
        "player_id": player_id,
        "name": name,
        "position": "WR",
    }


class PhaseOnePlayerMatcherTests(unittest.TestCase):
    def setUp(self):
        self.references = [
            _reference("DeAndre Hopkins", "1"),
            _reference("D.K. Metcalf", "2"),
            _reference("Michael Pittman Jr.", "3"),
            _reference("DJ Moore", "4"),
            _reference("Josh Allen", "5"),
            _reference("Ja'Marr Chase", "6"),
            _reference("A.J. Brown", "7"),
            _reference("Amon-Ra St. Brown", "8"),
            _reference("Chris Godwin Jr.", "9"),
            _reference("Deebo Samuel Sr.", "10"),
            _reference("Kenneth Walker III", "11"),
            _reference("José Ramírez", "12"),
            _reference("Malik Nabers", "13"),
        ]
        self.broad = [
            _broad(row["player_selection"], row["player_id"], row["season"])
            for row in self.references
        ]
        self.patterns, self.registry = build_season_patterns(
            self.references, self.broad
        )

    def _find(self, text, season=2023):
        return find_matches(text, self.patterns.get(season, []), self.registry, season)

    def test_markdown_table_name_adjacent_to_numeric_cell_and_offsets(self):
        text = "|DeAndre Hopkins|9|WR1|"
        normalized, starts, ends = normalize_with_mapping(text)
        accepted, ambiguous = self._find(text)

        self.assertEqual(normalized, "deandre hopkins 9 wr1")
        self.assertEqual(ambiguous, [])
        self.assertEqual([item["identity"]["player_id"] for item in accepted], ["1"])
        match = accepted[0]
        self.assertEqual(text[match["start"] : match["end"]], "DeAndre Hopkins")
        self.assertEqual(match["start"], text.index("DeAndre Hopkins"))
        self.assertEqual(match["end"], text.index("DeAndre Hopkins") + len("DeAndre Hopkins"))
        self.assertEqual(len(normalized), len(starts))
        self.assertEqual(len(normalized), len(ends))

    def test_slash_separated_names_preserve_each_boundary(self):
        text = "DK Metcalf/Michael Pittman/DJ Moore"
        accepted, ambiguous = self._find(text)

        self.assertEqual(ambiguous, [])
        self.assertEqual(
            {item["identity"]["player_id"] for item in accepted},
            {"2", "3", "4"},
        )
        self.assertEqual(
            {item["matched_text"] for item in accepted},
            {"DK Metcalf", "Michael Pittman", "DJ Moore"},
        )

    def test_straight_and_curly_possessives_remain_match_boundaries(self):
        for text in ("Josh Allen's target", "Josh Allen’s target"):
            with self.subTest(text=text):
                accepted, ambiguous = self._find(text)
                self.assertEqual(ambiguous, [])
                self.assertEqual([item["identity"]["player_id"] for item in accepted], ["5"])
                self.assertEqual(text[accepted[0]["start"] : accepted[0]["end"]], "Josh Allen")

    def test_apostrophe_before_name_final_s_does_not_drop_the_identity(self):
        text = "Malik naber's ADP"
        accepted, ambiguous = self._find(text)

        self.assertEqual(ambiguous, [])
        self.assertEqual([item["identity"]["player_id"] for item in accepted], ["13"])
        self.assertEqual(
            text[accepted[0]["start"] : accepted[0]["end"]],
            "Malik naber's",
        )

    def test_internal_apostrophe_initials_and_hyphens(self):
        text = "Ja'Marr Chase; A.J. Brown; AJ Brown; D.K. Metcalf; Amon-Ra St. Brown"
        accepted, ambiguous = self._find(text)

        self.assertEqual(ambiguous, [])
        self.assertEqual(
            {item["identity"]["player_id"] for item in accepted},
            {"6", "7", "2", "8"},
        )
        self.assertEqual(normalize_identity("Ja'Marr Chase"), "jamarr chase")
        self.assertIn("amon ra st brown", normalize_variants("Amon-Ra St. Brown"))
        self.assertEqual(
            [item["matched_text"] for item in accepted if item["identity"]["player_id"] == "7"],
            ["A.J. Brown", "AJ Brown"],
        )

    def test_suffix_names_and_suffix_removed_variants(self):
        text = (
            "Chris Godwin Jr. / Chris Godwin; "
            "Deebo Samuel Sr. / Deebo Samuel; "
            "Kenneth Walker III / Kenneth Walker"
        )
        accepted, ambiguous = self._find(text)

        self.assertEqual(ambiguous, [])
        self.assertEqual(
            {item["identity"]["player_id"] for item in accepted},
            {"9", "10", "11"},
        )
        self.assertEqual(len(accepted), 6)
        for suffix in ("Jr.", "Sr.", "II", "III", "IV", "V"):
            name = f"Sample Player {suffix}"
            self.assertIn("sample player", normalize_variants(name))

    def test_unicode_identity_and_original_offsets(self):
        text = "Preview — José Ramírez | 12"
        accepted, ambiguous = self._find(text)

        self.assertEqual(ambiguous, [])
        self.assertEqual(len(accepted), 1)
        match = accepted[0]
        self.assertEqual(text[match["start"] : match["end"]], "José Ramírez")
        self.assertEqual(match["start"], text.index("José Ramírez"))

    def test_multiple_and_repeated_mentions_are_retained_as_occurrences(self):
        text = "Josh Allen compares with Josh Allen"
        accepted, ambiguous = self._find(text)

        self.assertEqual(ambiguous, [])
        self.assertEqual(len(accepted), 2)
        self.assertEqual({item["identity"]["player_id"] for item in accepted}, {"5"})
        self.assertEqual(
            {text[item["start"] : item["end"]] for item in accepted},
            {"Josh Allen"},
        )

    def test_season_isolation_uses_only_requested_seasons_patterns(self):
        references = [
            _reference("A.J. Brown", "2023-player", 2023),
            _reference("Taylor Example", "2024-player", 2024),
        ]
        broad = [
            _broad("A.J. Brown", "2023-player", 2023),
            _broad("Taylor Example", "2024-player", 2024),
        ]
        patterns, registry = build_season_patterns(references, broad)

        accepted_2023, _ = find_matches(
            "Taylor Example", patterns[2023], registry, 2023
        )
        accepted_2024, _ = find_matches(
            "Taylor Example", patterns[2024], registry, 2024
        )
        self.assertEqual(accepted_2023, [])
        self.assertEqual(
            [item["identity"]["player_id"] for item in accepted_2024],
            ["2024-player"],
        )

    def test_full_yahoo_collision_is_ambiguous_and_not_accepted(self):
        references = [_reference("A.J. Brown", "eligible-1")]
        broad = [
            _broad("A.J. Brown", "eligible-1"),
            _broad("AJ Brown", "other-yahoo-id"),
        ]
        patterns, registry = build_season_patterns(references, broad)

        accepted, ambiguous = find_matches("AJ Brown", patterns[2023], registry, 2023)
        self.assertEqual(accepted, [])
        self.assertEqual(len(ambiguous), 1)
        self.assertEqual(
            {player_id for _, player_id in ambiguous[0]["candidate_ids"]},
            {"eligible-1", "other-yahoo-id"},
        )

    def test_overlapping_identity_variants_are_withheld_as_ambiguous(self):
        references = [
            _reference("Chris Godwin", "short-name"),
            _reference("Chris Godwin Jr.", "suffix-name"),
        ]
        broad = [
            _broad("Chris Godwin", "short-name"),
            _broad("Chris Godwin Jr.", "suffix-name"),
        ]
        patterns, registry = build_season_patterns(references, broad)

        accepted, ambiguous = find_matches(
            "Chris Godwin Jr.", patterns[2023], registry, 2023
        )
        self.assertEqual(accepted, [])
        self.assertTrue(ambiguous)

    def test_unrelated_embedded_names_and_near_matches_are_not_matched(self):
        for text in (
            "Kenneth Walkerson",
            "XKenneth Walker",
            "Kenneth Walker2",
            "Brown",
        ):
            with self.subTest(text=text):
                accepted, ambiguous = self._find(text)
                self.assertEqual(accepted, [])
                self.assertEqual(ambiguous, [])

    def test_pair_change_cause_identifies_separator_and_possessive_failures(self):
        table = {
            "title": "",
            "body": "|DeAndre Hopkins|9|",
        }
        slash = {
            "title": "",
            "body": "DK Metcalf/Michael Pittman",
        }
        possessive = {
            "title": "",
            "body": "Josh Allen’s target share",
        }
        self.assertEqual(
            _boundary_cause(
                table,
                {"location": "body", "offset_start": 1, "offset_end": 16},
            ),
            "markdown_table_pipe_before_numeric_cell",
        )
        self.assertEqual(
            _boundary_cause(
                slash,
                {"location": "body", "offset_start": 0, "offset_end": 10},
            ),
            "slash_delimited_names",
        )
        self.assertEqual(
            _boundary_cause(
                possessive,
                {"location": "body", "offset_start": 0, "offset_end": 10},
            ),
            "possessive_apostrophe",
        )


if __name__ == "__main__":
    unittest.main()
