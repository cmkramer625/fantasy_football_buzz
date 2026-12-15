import unittest

from openpyxl import Workbook

from scripts.correct_and_evaluate_player_matching_phase2 import (
    _apply_annotation_corrections,
)


class Phase2AnnotationCorrectionTests(unittest.TestCase):
    def setUp(self):
        self.workbook = Workbook()
        targeted = self.workbook.active
        targeted.title = "Targeted Review"
        random = self.workbook.create_sheet("Random Review")
        headers = [
            "Review ID",
            "Player selection 1",
            "Player selection 2",
            "Uncertain reference(s)",
            "Reviewer conclusion",
            "Reviewer notes",
        ]
        for sheet in (targeted, random):
            sheet.append(headers)
        targeted.cell(39, 1, "T-2024-DynastyFF-1ex5f7p")
        targeted.cell(39, 2, "Anthony Richardson Sr.")
        targeted.cell(39, 5, "Confirmed eligible mention(s)")
        random.cell(164, 1, "R-2023-fantasyfootball-161ge81")
        random.cell(164, 2, "David Njoku")
        random.cell(164, 3, "A.J. Brown")
        random.cell(164, 4, "Bijam")
        random.cell(164, 5, "Confirmed + uncertain reference(s)")
        random.cell(164, 6, "Original note")
        self.context = {
            "review_by_id": {
                "T-2024-DynastyFF-1ex5f7p": {
                    "worksheet": "Targeted Review",
                    "original_row": 39,
                    "season": 2024,
                    "source_text": "Anthony Richardson. What makes him different than Justin Fields?",
                    "body": "What makes him different than Justin Fields?",
                    "title": "*whispers* Are we sure Anthony Richardson is actually good?",
                    "body_availability": "available",
                    "Player selection 1": "Anthony Richardson Sr.",
                    "Player selection 2": None,
                    "Reviewer conclusion": "Confirmed eligible mention(s)",
                    "Reviewer notes": None,
                    "Uncertain reference(s)": None,
                },
                "R-2023-fantasyfootball-161ge81": {
                    "worksheet": "Random Review",
                    "original_row": 164,
                    "season": 2023,
                    "source_text": "I get bijam an Nojoku do I accept ?",
                    "body": "",
                    "title": "I get bijam an Nojoku do I accept ?",
                    "body_availability": "null",
                    "Player selection 1": "David Njoku",
                    "Player selection 2": "A.J. Brown",
                    "Uncertain reference(s)": "Bijam",
                    "Reviewer conclusion": "Confirmed + uncertain reference(s)",
                    "Reviewer notes": "Original note",
                    "confirmed_ids": {"30142", "31883"},
                    "uncertain_candidate_ids": {"40055"},
                },
            },
            "reference_by_selection": {
                (2024, "Justin Fields"): [{"player_id": "33399"}],
                (2024, "Anthony Richardson Sr."): [{"player_id": "40040"}],
                (2023, "A.J. Brown"): [{"player_id": "31883"}],
                (2023, "David Njoku"): [{"player_id": "30142"}],
                (2023, "Bijan Robinson"): [{"player_id": "40055"}],
            },
        }

    def test_only_approved_selections_change_and_uncertainty_is_preserved(self):
        corrections = _apply_annotation_corrections(self.workbook, self.context, "2026-12-11")
        targeted = self.workbook["Targeted Review"]
        random = self.workbook["Random Review"]

        self.assertEqual(targeted.cell(39, 3).value, "Justin Fields")
        self.assertEqual(targeted.cell(39, 2).value, "Anthony Richardson Sr.")
        self.assertIsNone(random.cell(164, 3).value)
        self.assertEqual(random.cell(164, 2).value, "David Njoku")
        self.assertEqual(random.cell(164, 4).value, "Bijam")
        self.assertEqual(random.cell(164, 5).value, "Confirmed + uncertain reference(s)")
        self.assertTrue(random.cell(164, 6).value.startswith("Original note\n\n"))
        self.assertEqual(corrections[0]["yahoo_player_ids"]["Justin Fields_added"], "33399")
        self.assertEqual(
            corrections[1]["yahoo_player_ids"]["Bijan Robinson_uncertain_not_confirmed"],
            "40055",
        )

    def test_unexpected_record_value_blocks_correction(self):
        self.context["review_by_id"]["R-2023-fantasyfootball-161ge81"][
            "Player selection 2"
        ] = "Unexpected player"

        with self.assertRaisesRegex(RuntimeError, "annotations differ"):
            _apply_annotation_corrections(self.workbook, self.context, "2026-12-11")


if __name__ == "__main__":
    unittest.main()
