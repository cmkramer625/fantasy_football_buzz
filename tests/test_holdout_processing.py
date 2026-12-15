import tempfile
import unittest
from pathlib import Path

from scripts.holdout_processing import assert_methodology_frozen


class HoldoutProcessingTests(unittest.TestCase):
    def test_missing_freeze_blocks_holdout(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "docs").mkdir()
            with self.assertRaises(FileExistsError):
                assert_methodology_frozen(root)

    def test_freeze_requires_explicit_holdout_gate(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "docs").mkdir()
            (root / "docs" / "Methodology_Freeze_2023_2024.json").write_text(
                '{"freeze_version":"test","holdout_season":2025,' +
                '"holdout_gates":{"development_validation_complete":true,' +
                '"2025_not_used_for_feature_selection":false,' +
                '"2025_not_used_for_C_selection":true}}'
            )
            with self.assertRaises(PermissionError):
                assert_methodology_frozen(root)


if __name__ == "__main__":
    unittest.main()
