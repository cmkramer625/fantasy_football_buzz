import tempfile
import unittest
from pathlib import Path

import pandas as pd

from scripts.outcome_integration import (
    integrate_player_seasons,
    normalize_name,
)


class OutcomeIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.yahoo = root / "yahoo"
        self.nfl = root / "nfl"
        self.yahoo.mkdir()
        self.nfl.mkdir()
        pd.DataFrame([{
            "season": 2023,
            "pulled_on": "2026-10-28",
            "player_key": "423.p.1",
            "player_id": 1,
            "name": "Player One",
            "team": "ZZZ",
            "position": "WR",
            "da_preseason_average_pick": 10.0,
        }]).to_csv(self.yahoo / "adp_2023_test.csv", index=False)
        pd.DataFrame([{
            "player_id": "00-0000001",
            "player_display_name": "Player One",
            "position": "WR",
            "team": "ZZZ",
            "games": 17,
            "ppr": 200.0,
            "ppr_per_game": 11.764706,
            "finish_pos_rank": 3,
            "season": 2023,
            "name_key": "player one",
        }]).to_csv(self.nfl / "season_ppr_2023.csv", index=False)
        self.features = pd.DataFrame([{
            "season": 2023,
            "yahoo_player_id": "1",
            "canonical_name": "Player One",
            "position": "WR",
            "post_count": 1,
        }])

    def tearDown(self):
        self.temp.cleanup()

    def test_normalized_name(self):
        self.assertEqual(normalize_name("D.J. Moore"), "dj moore")
        self.assertEqual(normalize_name("James Cook III"), "james cook")

    def test_development_population_is_preserved(self):
        result = integrate_player_seasons(
            self.features,
            (2023,),
            self.yahoo,
            self.nfl,
        )
        self.assertEqual(len(result), 1)
        self.assertEqual(result.loc[0, "beat_adp"], 0)
        self.assertEqual(
            result.loc[0, "adp_provenance_status"],
            "unverified_retrospective_pull",
        )

    def test_missing_outcome_is_preserved_as_no_stats_sentinel(self):
        self.features.loc[0, "canonical_name"] = "No Outcome"
        result = integrate_player_seasons(
            self.features,
            (2023,),
            self.yahoo,
            self.nfl,
        )
        self.assertEqual(len(result), 1)
        self.assertEqual(result.loc[0, "outcome_status"], "no_regular_season_nfl_stats")
        self.assertEqual(result.loc[0, "nfl_player_id"], "NO_NFL_OUTCOME")
        self.assertEqual(result.loc[0, "ppr"], 0.0)

    def test_duplicate_feature_keys_fail(self):
        with self.assertRaises(ValueError):
            integrate_player_seasons(
                pd.concat([self.features, self.features], ignore_index=True),
                (2023,),
                self.yahoo,
                self.nfl,
            )


if __name__ == "__main__":
    unittest.main()
