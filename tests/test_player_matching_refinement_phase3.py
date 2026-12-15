import unittest

from scripts import refine_player_matching_phase1 as phase1
from scripts import refine_player_matching_phase3 as phase3


IDENTITIES = {
    "CMC": ("30121", "Christian McCaffrey", "RB"),
    "AJB": ("31883", "A.J. Brown", "WR"),
    "Jettas": ("32692", "Justin Jefferson", "WR"),
    "Zeke": ("29238", "Ezekiel Elliott", "RB"),
    "Marquise Brown": ("31857", "Hollywood Brown", "WR"),
    "Gabriel Davis": ("32798", "Gabe Davis", "WR"),
    "Chigozeim Okonkwo": ("34099", "Chig Okonkwo", "TE"),
}


def _approved_registry(alias, season=2023, player_id=None, canonical_name=None):
    default_id, default_name, _ = IDENTITIES[alias]
    return {
        "records": [
            {
                "alias_text": alias,
                "applicable_season": season,
                "canonical_player_id": player_id or default_id,
                "canonical_yahoo_player_name": canonical_name or default_name,
                "reviewer_approval_status": "Approved",
            }
        ]
    }


def _context(alias, season=2023, player_id=None, canonical_name=None, position=None):
    default_id, default_name, default_position = IDENTITIES[alias]
    player_id = player_id or default_id
    canonical_name = canonical_name or default_name
    return {
        "reference_by_identity": {
            (season, player_id): {
                "player_id": player_id,
                "season": season,
                "player_selection": canonical_name,
                "position": position or default_position,
            }
        }
    }


def _patterns(alias, season=2023, player_id=None, canonical_name=None, broad=None):
    return phase3._make_alias_patterns(
        _approved_registry(alias, season, player_id, canonical_name),
        _context(alias, season, player_id, canonical_name),
        broad or {},
    )


class Phase3AliasMatchingTests(unittest.TestCase):
    def test_every_approved_alias_matches_its_registered_identity(self):
        examples = {
            "CMC": ("CMC in redraft", "30121"),
            "AJB": ("AJB in dynasty", "31883"),
            "Jettas": ("Jettas in dynasty", "32692"),
            "Zeke": ("Zeke is back in Dallas", "29238"),
            "Marquise Brown": ("Marquise Brown", "31857"),
            "Gabriel Davis": ("Gabriel Davis", "32798"),
            "Chigozeim Okonkwo": ("Chigozeim-Okonkwo", "34099"),
        }
        for alias, (text, player_id) in examples.items():
            with self.subTest(alias=alias):
                matches, ambiguous, _ = phase3._find_phase3_matches(
                    text, 2023, [], {}, _patterns(alias)[2023]
                )
                self.assertFalse(ambiguous)
                self.assertEqual(
                    [item["identity"]["player_id"] for item in matches],
                    [player_id],
                )

    def test_uppercase_initialisms_and_complete_token_boundaries(self):
        for alias, text in (
            ("CMC", "cmc in redraft"),
            ("AJB", "ajb in dynasty"),
            ("CMC", "xCMCinside redraft"),
            ("AJB", "notAJB player"),
        ):
            with self.subTest(alias=alias, text=text):
                matches, _, _ = phase3._find_phase3_matches(
                    text, 2023, [], {}, _patterns(alias)[2023]
                )
                self.assertEqual(matches, [])

    def test_context_required_aliases_reject_unrelated_text(self):
        for alias, text in (
            ("CMC", "CMC is a common acronym."),
            ("AJB", "AJB appeared in a spreadsheet code."),
            ("Jettas", "Jettas were parked outside."),
            ("Zeke", "Zeke lives on my street."),
            ("Zeke", "Zeke discussed a stock trade and pick."),
        ):
            with self.subTest(alias=alias):
                matches, _, rejected = phase3._find_phase3_matches(
                    text, 2023, [], {}, _patterns(alias)[2023]
                )
                self.assertEqual(matches, [])
                self.assertEqual(len(rejected), 1)
                self.assertEqual(
                    rejected[0]["reason"],
                    "no_football_context_within_120_characters",
                )

    def test_context_can_be_supplied_by_a_nearby_full_name(self):
        full_records = [
            {
                "season": 2023,
                "player_id": "40040",
                "player_selection": "Justin Fields",
                "position": "QB",
            }
        ]
        full_patterns, broad = phase1.build_season_patterns(full_records, [])
        matches, _, rejected = phase3._find_phase3_matches(
            "Jettas and Justin Fields are part of the trade.", 2023,
            full_patterns[2023], broad, _patterns("Jettas")[2023],
        )
        self.assertFalse(rejected)
        self.assertEqual(
            {item["identity"]["player_id"] for item in matches},
            {"32692", "40040"},
        )

    def test_generic_trade_and_pick_words_do_not_establish_football_context(self):
        matches, _, rejected = phase3._find_phase3_matches(
            "Zeke discussed a stock trade and pick.",
            2023,
            [],
            {},
            _patterns("Zeke")[2023],
        )
        self.assertEqual(matches, [])
        self.assertEqual(len(rejected), 1)

    def test_season_specific_alias_is_not_used_outside_registered_season(self):
        patterns = _patterns("Marquise Brown", season=2023)
        matches, _, _ = phase3._find_phase3_matches(
            "Marquise Brown", 2024, [], {}, patterns.get(2024, [])
        )
        self.assertEqual(matches, [])

    def test_full_phrase_normalization_handles_punctuation_possessives_and_offsets(self):
        patterns = _patterns("Gabriel Davis")[2023]
        for text, expected in (
            ("Before Gabriel/Davis's target share rose.", "Gabriel/Davis"),
            ("Before Gabriel/Davis’s target share rose.", "Gabriel/Davis"),
        ):
            with self.subTest(text=text):
                matches, _, _ = phase3._find_phase3_matches(
                    text, 2023, [], {}, patterns
                )
                match = matches[0]
                self.assertEqual(match["matched_text"], expected)
                self.assertEqual(
                    text[match["start"] : match["end"]],
                    match["matched_text"],
                )
                self.assertEqual((match["start"], match["end"]), (7, 20))

    def test_broad_yahoo_collision_withholds_alias_as_ambiguous(self):
        patterns = _patterns(
            "CMC",
            broad={(2023, "cmc"): {"30121", "99999"}},
        )[2023]
        matches, ambiguous, _ = phase3._find_phase3_matches(
            "CMC in redraft", 2023, [], {(2023, "cmc"): {"30121", "99999"}}, patterns
        )
        self.assertEqual(matches, [])
        self.assertEqual(len(ambiguous), 1)
        self.assertEqual(
            set(ambiguous[0]["candidate_ids"]),
            {(2023, "30121"), (2023, "99999")},
        )

    def test_overlapping_full_name_beats_same_identity_alias(self):
        identity = {"season": 2023, "player_id": "1"}
        full = {
            "start": 0,
            "end": 10,
            "matched_text": "Player One",
            "method": "exact_normalized_full_name",
            "tier": "exact_full_name",
            "identity": identity,
        }
        alias = {
            "start": 0,
            "end": 10,
            "matched_text": "Player One",
            "method": "approved_alias_exact_normalized_phrase",
            "tier": "approved_alias",
            "identity": identity,
            "alias_text": "Alias",
        }
        accepted, ambiguous = phase1.resolve_overlaps([alias, full])
        self.assertEqual(ambiguous, [])
        self.assertEqual(accepted, [full])

    def test_overlapping_conflicting_identities_are_withheld(self):
        first = {
            "start": 2,
            "end": 10,
            "matched_text": "same text",
            "method": "exact_normalized_full_name",
            "tier": "exact_full_name",
            "identity": {"season": 2023, "player_id": "1"},
        }
        second = {
            "start": 5,
            "end": 12,
            "matched_text": "text xx",
            "method": "approved_alias_complete_token",
            "tier": "approved_alias",
            "identity": {"season": 2023, "player_id": "2"},
        }
        accepted, ambiguous = phase1.resolve_overlaps([first, second])
        self.assertEqual(accepted, [])
        self.assertEqual(len(ambiguous), 1)
        self.assertEqual(
            set(ambiguous[0]["candidate_ids"]),
            {(2023, "1"), (2023, "2")},
        )

    def test_repeated_alias_mentions_keep_occurrences_but_one_identity(self):
        rows = [
            {
                "review_id": "synthetic-1",
                "season": 2023,
                "title": "CMC in redraft",
                "body": "CMC is a 49ers handcuff.",
            }
        ]
        predictions = phase3._candidate_predictions(
            rows, {}, {}, _patterns("CMC")
        )["synthetic-1"]
        self.assertEqual(predictions["predicted_ids"], {"30121"})
        self.assertEqual(len(predictions["accepted_matching_evidence"]), 2)

    def test_multiple_aliases_and_full_name_deduplicate_by_identity(self):
        registry = {
            "records": [
                {
                    "alias_text": alias,
                    "applicable_season": 2023,
                    "canonical_player_id": IDENTITIES[alias][0],
                    "canonical_yahoo_player_name": IDENTITIES[alias][1],
                    "reviewer_approval_status": "Approved",
                }
                for alias in ("CMC", "Jettas")
            ]
        }
        context = {
            "reference_by_identity": {
                (2023, "30121"): {
                    "player_id": "30121",
                    "season": 2023,
                    "player_selection": "Christian McCaffrey",
                    "position": "RB",
                },
                (2023, "32692"): {
                    "player_id": "32692",
                    "season": 2023,
                    "player_selection": "Justin Jefferson",
                    "position": "WR",
                },
            }
        }
        full_records = [
            {
                "season": 2023,
                "player_id": "30121",
                "player_selection": "Christian McCaffrey",
                "position": "RB",
            }
        ]
        full_patterns, broad = phase1.build_season_patterns(full_records, [])
        alias_patterns = phase3._make_alias_patterns(registry, context, broad)
        rows = [
            {
                "review_id": "synthetic-2",
                "season": 2023,
                "title": "CMC in redraft and Jettas",
                "body": "Christian McCaffrey is my first pick.",
            }
        ]
        prediction = phase3._candidate_predictions(
            rows, full_patterns, broad, alias_patterns
        )["synthetic-2"]
        self.assertEqual(prediction["predicted_ids"], {"30121", "32692"})
        evidence = prediction["accepted_matching_evidence"]
        self.assertEqual(len(evidence), 3)
        self.assertEqual(
            {item["alias_text"] for item in evidence if item["alias_text"]},
            {"CMC", "Jettas"},
        )
        self.assertEqual(
            sum(item["matching_method"] == "exact_normalized_full_name" for item in evidence),
            1,
        )

    def test_phase1_boundary_normalization_regressions_remain_supported(self):
        records = [
            {"season": 2023, "player_id": "1", "player_selection": "DeAndre Hopkins", "position": "WR"},
            {"season": 2023, "player_id": "2", "player_selection": "DK Metcalf", "position": "WR"},
            {"season": 2023, "player_id": "3", "player_selection": "Josh Allen", "position": "QB"},
            {"season": 2023, "player_id": "4", "player_selection": "A.J. Brown", "position": "WR"},
            {"season": 2023, "player_id": "5", "player_selection": "Amon-Ra St. Brown", "position": "WR"},
        ]
        patterns, broad = phase1.build_season_patterns(records, [])
        text = (
            "|DeAndre Hopkins|9|60%| / DK Metcalf/Josh Allen and A.J. Brown; "
            "Amon-Ra St. Brown"
        )
        matches, ambiguous, _ = phase3._find_phase3_matches(
            text, 2023, patterns[2023], broad, []
        )
        self.assertFalse(ambiguous)
        self.assertEqual(
            {item["identity"]["player_id"] for item in matches},
            {"1", "2", "3", "4", "5"},
        )
        for item in matches:
            self.assertEqual(
                text[item["start"] : item["end"]],
                item["matched_text"],
            )

    def test_no_unapproved_spelling_or_alias_is_activated(self):
        self.assertNotIn("Nojoku", phase3.EXPECTED_ALIASES)
        self.assertNotIn("Bijam", phase3.EXPECTED_ALIASES)
        self.assertEqual(len(phase3.EXPECTED_ALIASES), 7)


if __name__ == "__main__":
    unittest.main()
