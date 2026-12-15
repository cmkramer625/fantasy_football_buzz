import unittest

from scripts.player_matching import match_posts


class ProductionPlayerMatchingTests(unittest.TestCase):
    def test_full_name_and_alias_matches_preserve_offsets_and_ids(self):
        result = match_posts([{
            "season": 2023,
            "subreddit": "fantasyfootball",
            "reddit_post_id": "test-offset",
            "title": "CMC and A.J. Brown",
            "body": "CMC should be a top RB.",
        }])
        pairs = {(row["yahoo_player_id"], row["canonical_name"])
                 for row in result["player_post_matches"]}
        self.assertEqual(pairs, {("30121", "Christian McCaffrey"), ("31883", "A.J. Brown")})
        cmc = [row for row in result["occurrences"]
               if row["yahoo_player_id"] == "30121"]
        self.assertEqual(len(cmc), 2)
        for row in cmc:
            source = row["original_title"] if row["location"] == "title" else row["original_body"]
            self.assertEqual(source[row["offset_start"]:row["offset_end"]], row["matched_text"])

    def test_context_guard_rejects_uncontextual_alias(self):
        result = match_posts([{
            "season": 2023,
            "subreddit": "fantasyfootball",
            "reddit_post_id": "test-context",
            "title": "CMC",
            "body": "",
        }])
        self.assertEqual(result["player_post_matches"], [])

    def test_alias_is_season_specific_and_duplicate_pair_is_prevented(self):
        result = match_posts([{
            "season": 2024,
            "subreddit": "DynastyFF",
            "reddit_post_id": "test-season",
            "title": "Jettas",
            "body": "Justin Jefferson and Jettas in the fantasy draft.",
        }])
        pairs = [row for row in result["player_post_matches"]
                 if row["yahoo_player_id"] == "32692"]
        self.assertEqual(len(pairs), 1)

    def test_normalized_alias_handles_punctuation_without_suffix(self):
        result = match_posts([{
            "season": 2023,
            "subreddit": "fantasyfootball",
            "reddit_post_id": "test-normalized",
            "title": "Gabriel Davis",
            "body": "",
        }])
        pairs = {(row["yahoo_player_id"] for row in result["player_post_matches"])}
        self.assertIn("32798", pairs.pop())


if __name__ == "__main__":
    unittest.main()
