import hashlib
import json
import tempfile
import unittest
from pathlib import Path

import pandas as pd
from openpyxl import Workbook, load_workbook

from scripts.export_player_matching_blind_review import validate_completed_annotations
from scripts.player_matching_bulk_entry import (
    ADDITIONAL_NOTES,
    ADDITIONAL_PLAYERS,
    COMPLETION_STATUS,
    REFERENCE_TYPES,
    UNSPECIFIED_REFERENCE_TYPE,
    _find_parts,
    _read_records,
    _serialize_preserving_carriage_returns,
    create_bulk_entry_template,
    process_bulk_entry,
)


def _chunks(text):
    chunks = []
    current = []
    units = 0
    for character in text:
        width = 2 if ord(character) > 0xFFFF else 1
        if units + width > 30_000:
            chunks.append("".join(current))
            current, units = [], 0
        current.append(character)
        units += width
    if current or not chunks:
        chunks.append("".join(current))
    return chunks


class BulkEntryWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.annotated = self.root / "annotated.xlsx"
        self.metadata = self.root / "metadata.json"
        self.bulk = self.root / "bulk.xlsx"
        self._create_source()
        create_bulk_entry_template(self.annotated, self.bulk, self.metadata)

    def tearDown(self):
        self.temp.cleanup()

    def _create_source(self):
        random_ids = [f"R-{index:03d}" for index in range(200)]
        targeted_ids = [f"T-{index:03d}" for index in range(50)]
        manifest = []
        for sample_type, ids in (("random", random_ids), ("targeted", targeted_ids)):
            for index, review_id in enumerate(ids):
                season = 2023 if index < len(ids) // 2 else 2024
                manifest.append(
                    {
                        "review_id": review_id,
                        "sample_type": sample_type,
                        "season": season,
                    }
                )
        membership = {}
        for sample_type in ("random", "targeted"):
            ids = sorted(row["review_id"] for row in manifest if row["sample_type"] == sample_type)
            membership[sample_type] = hashlib.sha256("\n".join(ids).encode()).hexdigest()
        self.metadata.write_text(
            json.dumps(
                {
                    "sample_manifest": manifest,
                    "sample_membership_sha256": membership,
                }
            ),
            encoding="utf-8",
        )

        workbook = Workbook()
        workbook.remove(workbook.active)
        review_headers = [
            "Review ID",
            "Season",
            "Subreddit",
            "Reddit Post ID",
            "Timestamp (UTC)",
            "Original Title",
            "Available Original Body",
            "Available Original Body (continued 2)",
            "Body-availability status",
            *(f"Player selection {index}" for index in range(1, 7)),
            "Additional-player indicator",
            "Uncertain reference(s)",
            "Reviewer conclusion",
            "Review status",
            "Reviewer notes",
        ]
        long_body = ("A complete post body 🙂 with exact line endings.\r\n" * 800)
        for sheet_name, ids in (("Random Review", random_ids), ("Targeted Review", targeted_ids)):
            ws = workbook.create_sheet(sheet_name)
            ws.append(review_headers)
            for index, review_id in enumerate(ids):
                season = 2023 if index < len(ids) // 2 else 2024
                flagged = index < (13 if sheet_name == "Random Review" else 7)
                body = long_body if review_id == random_ids[0] else f"Body for {review_id}"
                body_parts = _chunks(body)
                values = {
                    "Review ID": review_id,
                    "Season": season,
                    "Subreddit": "fantasyfootball",
                    "Reddit Post ID": f"post-{review_id}",
                    "Timestamp (UTC)": "2023-08-01T00:00:00Z",
                    "Original Title": f"Title for {review_id}",
                    "Available Original Body": body_parts[0],
                    "Available Original Body (continued 2)": body_parts[1] if len(body_parts) > 1 else None,
                    "Body-availability status": "available",
                    "Additional-player indicator": "Yes" if flagged else "No",
                    "Uncertain reference(s)": None,
                    "Reviewer conclusion": "No eligible player mentioned",
                    "Review status": "Complete",
                    "Reviewer notes": f"Existing note for {review_id}",
                }
                for selection in range(1, 7):
                    values[f"Player selection {selection}"] = None
                if review_id == random_ids[0]:
                    values["Player selection 1"] = "Existing Player"
                    values["Reviewer conclusion"] = "Confirmed eligible mention(s)"
                ws.append([values.get(header) for header in review_headers])
        reference = workbook.create_sheet("Player Reference")
        reference.append(["Season", "Player selection", "Canonical name", "Position", "Yahoo player ID"])
        ref_names = {
            2023: [f"Player {index:03d}" for index in range(1, 174)]
            + ["Existing Player", "Overflow Player", "Ambig.Name", "AmbigName"],
            2024: [f"Player {index:03d}" for index in range(1, 176)]
            + ["Only 2024 Player", "Other 2024 Player"],
        }
        for season, names in ref_names.items():
            for index, name in enumerate(names, 1):
                reference.append([season, name, name, "WR", f"{season}-{index:03d}"])
        annotations = workbook.create_sheet("Player Annotations")
        annotations.append(
            [
                "Review ID",
                "Mention group",
                "Season",
                "Certainty",
                "Player selection",
                "Reference type",
                "Available-text quote (optional)",
                "Candidate / context notes (optional)",
            ]
        )
        annotations.append([None] * 8)
        workbook.create_sheet("Progress").append(["Sample", "Total posts"])
        workbook.create_sheet("Sampling Metadata").append(["Field", "Value"])
        self.annotated.write_bytes(_serialize_preserving_carriage_returns(workbook))
        self.long_body = long_body
        self.random_ids = random_ids
        self.targeted_ids = targeted_ids

    def _bulk_cells(self):
        wb = load_workbook(self.bulk)
        ws = wb["Bulk Entry"]
        headers = [cell.value for cell in ws[1]]
        index = {header: column + 1 for column, header in enumerate(headers)}
        rows = {
            ws.cell(row, index["Review ID"]).value: row
            for row in range(2, ws.max_row + 1)
        }
        return wb, ws, index, rows

    def _complete_all(self, ws, index):
        for row in range(2, ws.max_row + 1):
            ws.cell(row, index[COMPLETION_STATUS]).value = "Complete"

    def _add_existing_overflow(self, review_id, certainty="Uncertain"):
        wb = load_workbook(self.annotated)
        ws = wb["Player Annotations"]
        season = 2023
        ws.append(
            [
                review_id,
                7,
                season,
                certainty,
                "Overflow Player",
                "Full name",
                None,
                "Synthetic existing annotation",
            ]
        )
        review_sheet = wb["Random Review"]
        headers = [cell.value for cell in review_sheet[1]]
        id_col = headers.index("Review ID") + 1
        row = next(
            row
            for row in range(2, review_sheet.max_row + 1)
            if review_sheet.cell(row, id_col).value == review_id
        )
        review_sheet.cell(row, headers.index("Uncertain reference(s)") + 1).value = "uncertain reference"
        review_sheet.cell(row, headers.index("Reviewer conclusion") + 1).value = (
            "Uncertain (no confirmed eligible player)"
            if certainty == "Uncertain"
            else "Confirmed eligible mention(s)"
        )
        wb.save(self.annotated)

    def test_template_has_twenty_flagged_records_and_complete_source_text(self):
        before = hashlib.sha256(self.annotated.read_bytes()).hexdigest()
        wb = load_workbook(self.bulk, data_only=False)
        self.assertEqual(wb.sheetnames, ["Instructions", "Progress", "Bulk Entry", "Player Reference"])
        bulk_ws = wb["Bulk Entry"]
        headers, records = _read_records(bulk_ws)
        self.assertEqual(len(records), 20)
        by_sheet = {name: 0 for name in ("Random Review", "Targeted Review")}
        for _, record in records:
            by_sheet[record["Review worksheet"]] += 1
            self.assertIn(record[ADDITIONAL_PLAYERS], (None, ""))
            self.assertEqual(record[COMPLETION_STATUS], "Not started")
            self.assertTrue(record["Original reviewer notes"])
        self.assertEqual(by_sheet, {"Random Review": 13, "Targeted Review": 7})
        first = records[0][1]
        actual_body = _find_parts(first, headers, "Available original body")
        self.assertTrue(
            actual_body == self.long_body,
            f"Body round-trip mismatch: source={len(self.long_body)}, output={len(actual_body)} characters",
        )
        self.assertTrue(bulk_ws.protection.sheet)
        self.assertTrue(bulk_ws.auto_filter.ref)
        self.assertTrue(wb["Player Reference"].auto_filter.ref)
        self.assertEqual(wb["Player Reference"].max_row - 1, 354)
        self.assertTrue(wb["Progress"]["B2"].data_type == "f")
        self.assertEqual(hashlib.sha256(self.annotated.read_bytes()).hexdigest(), before)

    def test_more_than_thirty_players_and_both_separators_are_processed(self):
        wb, ws, index, rows = self._bulk_cells()
        row = rows[self.random_ids[0]]
        names = [f"Player {number:03d}" for number in range(1, 36)]
        ws.cell(row, index[ADDITIONAL_PLAYERS]).value = "; ".join(names[:18]) + "\n" + "\n".join(names[18:])
        ws.cell(row, index[ADDITIONAL_NOTES]).value = "Entered manually"
        self._complete_all(ws, index)
        wb.save(self.bulk)
        result = process_bulk_entry(
            self.annotated,
            self.bulk,
            self.root / "consolidated.xlsx",
            self.root / "validation.xlsx",
            self.metadata,
        )
        self.assertIsNotNone(
            result.consolidated_path,
            [(issue.category, issue.review_id, issue.name, issue.detail) for issue in result.issues],
        )
        output = load_workbook(result.consolidated_path, data_only=True)
        annotations = output["Player Annotations"]
        values = list(annotations.iter_rows(min_row=2, values_only=True))
        additions = [row for row in values if row[0] == self.random_ids[0]]
        self.assertEqual(len(additions), 35)
        self.assertEqual([row[1] for row in additions], list(range(1, 36)))
        self.assertTrue(all(row[3] == "Confirmed" for row in additions))
        self.assertTrue(all(row[5] == UNSPECIFIED_REFERENCE_TYPE for row in additions))
        review_ws = output["Random Review"]
        review_headers = [cell.value for cell in review_ws[1]]
        review_row = next(
            row
            for row in range(2, review_ws.max_row + 1)
            if review_ws.cell(row, review_headers.index("Review ID") + 1).value == self.random_ids[0]
        )
        self.assertEqual(
            review_ws.cell(review_row, review_headers.index("Additional bulk-entry notes") + 1).value,
            "Entered manually",
        )
        self.assertEqual(
            review_ws.cell(review_row, review_headers.index("Reviewer notes") + 1).value,
            f"Existing note for {self.random_ids[0]}",
        )

    def test_blank_complete_record_reconciles_indicator_and_preserves_uncertainty(self):
        review_id = self.random_ids[1]
        self._add_existing_overflow(review_id)
        wb, ws, index, rows = self._bulk_cells()
        self._complete_all(ws, index)
        wb.save(self.bulk)
        result = process_bulk_entry(
            self.annotated,
            self.bulk,
            self.root / "consolidated.xlsx",
            self.root / "validation.xlsx",
            self.metadata,
        )
        self.assertIsNotNone(result.consolidated_path)
        output = load_workbook(result.consolidated_path, data_only=True)
        anns = [row for row in output["Player Annotations"].iter_rows(min_row=2, values_only=True) if row[0] == review_id]
        self.assertEqual(len(anns), 1)
        self.assertEqual(anns[0][3], "Uncertain")
        self.assertEqual(anns[0][4], "Overflow Player")
        reviews = output["Random Review"]
        headers = [cell.value for cell in reviews[1]]
        row = next(
            row
            for row in range(2, reviews.max_row + 1)
            if reviews.cell(row, headers.index("Review ID") + 1).value == review_id
        )
        self.assertEqual(reviews.cell(row, headers.index("Additional-player indicator") + 1).value, "Yes")
        self.assertEqual(reviews.cell(row, headers.index("Uncertain reference(s)") + 1).value, "uncertain reference")
        no_overflow_id = self.random_ids[2]
        row = next(
            row
            for row in range(2, reviews.max_row + 1)
            if reviews.cell(row, headers.index("Review ID") + 1).value == no_overflow_id
        )
        self.assertEqual(reviews.cell(row, headers.index("Additional-player indicator") + 1).value, "No")

    def test_unresolved_names_and_duplicates_are_reported_together(self):
        review_id = self.random_ids[0]
        wb = load_workbook(self.annotated)
        ws = wb["Random Review"]
        headers = [cell.value for cell in ws[1]]
        row = next(
            row
            for row in range(2, ws.max_row + 1)
            if ws.cell(row, headers.index("Review ID") + 1).value == review_id
        )
        ws.cell(row, headers.index("Reviewer conclusion") + 1).value = "Confirmed + uncertain reference(s)"
        ws.cell(row, headers.index("Uncertain reference(s)") + 1).value = "uncertain reference"
        wb["Player Annotations"].append(
            [review_id, 4, 2023, "Uncertain", "Overflow Player", "Full name", None, "preserve"]
        )
        wb.save(self.annotated)

        bulk, ws, index, rows = self._bulk_cells()
        ws.cell(rows[review_id], index[ADDITIONAL_PLAYERS]).value = (
            "Player 010; Player 010\nExisting Player; Overflow Player; "
            "Only 2024 Player; Unknown Player; Ambig.Name"
        )
        self._complete_all(ws, index)
        bulk.save(self.bulk)
        result = process_bulk_entry(
            self.annotated,
            self.bulk,
            self.root / "consolidated.xlsx",
            self.root / "validation.xlsx",
            self.metadata,
        )
        self.assertIsNone(result.consolidated_path)
        categories = {issue.category for issue in result.issues}
        self.assertTrue(
            {
                "DUPLICATE_BULK_NAME",
                "DUPLICATE_WITH_EXISTING_ANNOTATION",
                "WRONG_SEASON_PLAYER",
                "AMBIGUOUS_NAME",
                "UNRECOGNIZED_NAME",
            }.issubset(categories)
        )
        report = load_workbook(result.validation_report_path, data_only=True)["Validation Report"]
        report_categories = {report.cell(row, 1).value for row in range(2, report.max_row + 1)}
        self.assertTrue(
            {
                "DUPLICATE_BULK_NAME",
                "DUPLICATE_WITH_EXISTING_ANNOTATION",
                "WRONG_SEASON_PLAYER",
                "AMBIGUOUS_NAME",
                "UNRECOGNIZED_NAME",
            }.issubset(report_categories)
        )

    def test_existing_duplicate_inline_and_conclusion_conflict_are_reported_not_repaired(self):
        wb = load_workbook(self.annotated)
        ws = wb["Random Review"]
        headers = [cell.value for cell in ws[1]]
        row = next(
            row
            for row in range(2, ws.max_row + 1)
            if ws.cell(row, headers.index("Review ID") + 1).value == self.random_ids[0]
        )
        ws.cell(row, headers.index("Player selection 2") + 1).value = "Existing Player"
        ws.cell(row, headers.index("Reviewer conclusion") + 1).value = "No eligible player mentioned"
        wb.save(self.annotated)
        bulk, ws, index, bulk_rows = self._bulk_cells()
        ws.cell(bulk_rows[self.random_ids[0]], index["Existing player selection 2"]).value = "Existing Player"
        self._complete_all(ws, index)
        bulk.save(self.bulk)
        result = process_bulk_entry(
            self.annotated,
            self.bulk,
            self.root / "consolidated.xlsx",
            self.root / "validation.xlsx",
            self.metadata,
        )
        categories = [issue.category for issue in result.issues]
        self.assertIn("PREEXISTING_DUPLICATE_SELECTION", categories)
        self.assertIn("PREEXISTING_CONCLUSION_CONFLICT", categories)
        self.assertIsNotNone(result.consolidated_path)
        output = load_workbook(result.consolidated_path, data_only=True)
        out_ws = output["Random Review"]
        out_headers = [cell.value for cell in out_ws[1]]
        out_row = next(
            row
            for row in range(2, out_ws.max_row + 1)
            if out_ws.cell(row, out_headers.index("Review ID") + 1).value == self.random_ids[0]
        )
        self.assertEqual(out_ws.cell(out_row, out_headers.index("Reviewer conclusion") + 1).value, "No eligible player mentioned")
        self.assertEqual(out_ws.cell(out_row, out_headers.index("Player selection 1") + 1).value, "Existing Player")
        self.assertEqual(out_ws.cell(out_row, out_headers.index("Player selection 2") + 1).value, "Existing Player")

    def test_existing_output_is_never_overwritten(self):
        output = self.root / "consolidated.xlsx"
        output.write_bytes(b"keep this output")
        before = output.read_bytes()
        with self.assertRaises(FileExistsError):
            process_bulk_entry(
                self.annotated,
                self.bulk,
                output,
                self.root / "validation.xlsx",
                self.metadata,
            )
        self.assertEqual(output.read_bytes(), before)
        bulk_target = self.root / "existing-bulk.xlsx"
        bulk_target.write_bytes(b"keep this bulk workbook")
        with self.assertRaises(FileExistsError):
            create_bulk_entry_template(self.annotated, bulk_target, self.metadata)
        self.assertEqual(bulk_target.read_bytes(), b"keep this bulk workbook")

    def test_unspecified_reference_type_is_accepted_by_annotation_validator(self):
        review = pd.DataFrame(
            [
                {
                    "Review ID": "R-1",
                    "Season": 2023,
                    "Review status": "Complete",
                    "Reviewer conclusion": "Confirmed eligible mention(s)",
                    "Additional-player indicator": "Yes",
                    "Uncertain reference(s)": None,
                    "Player selection 1": None,
                    "Player selection 2": None,
                    "Player selection 3": None,
                    "Player selection 4": None,
                    "Player selection 5": None,
                    "Player selection 6": None,
                }
            ]
        )
        overflow = pd.DataFrame(
            [
                {
                    "Review ID": "R-1",
                    "Mention group": 1,
                    "Season": 2023,
                    "Certainty": "Confirmed",
                    "Player selection": "Player 001",
                    "Reference type": UNSPECIFIED_REFERENCE_TYPE,
                    "Available-text quote (optional)": None,
                    "Candidate / context notes (optional)": None,
                }
            ]
        )
        reference = pd.DataFrame(
            [{"season": 2023, "player_id": "id-1", "player_selection": "Player 001"}]
        )
        self.assertIn(UNSPECIFIED_REFERENCE_TYPE, REFERENCE_TYPES)
        result = validate_completed_annotations(review, overflow, reference)
        self.assertEqual(result["R-1"]["confirmed_player_ids"], ["id-1"])


if __name__ == "__main__":
    unittest.main()
