import unittest

from scene_composer import (
    assess_scene_pacing,
    build_scene_intervals,
    match_supporting_assets,
    parse_scd_metadata,
    suggest_visual_treatment,
)


class SceneComposerTests(unittest.TestCase):
    def test_parse_and_cluster_scene_changes(self):
        metadata = """frame:1 pts_time:1.000\nlavfi.scd.score=0.2\n\nframe:2 pts_time:2.000\nlavfi.scd.score=5.0\n\nframe:3 pts_time:2.100\nlavfi.scd.score=6.0\n\nframe:4 pts_time:8.000\nlavfi.scd.score=4.5\n"""
        cuts = parse_scd_metadata(metadata, threshold=4.0, min_gap=0.65)
        self.assertEqual(len(cuts), 2)
        self.assertEqual(cuts[0]["time"], 2.1)
        self.assertEqual(cuts[0]["score"], 6.0)

    def test_scene_intervals_keep_outer_bounds(self):
        cuts = [{"time": 3.0, "score": 5.0}, {"time": 6.0, "score": 7.0}]
        intervals = build_scene_intervals(1.0, 9.0, cuts)
        self.assertEqual(intervals[0]["start"], 1.0)
        self.assertEqual(intervals[-1]["end"], 9.0)
        self.assertEqual(len(intervals), 3)

    def test_short_transient_interval_is_merged(self):
        cuts = [{"time": 2.0, "score": 5.0}, {"time": 2.2, "score": 8.0}, {"time": 5.0, "score": 4.5}]
        intervals = build_scene_intervals(0.0, 8.0, cuts, min_scene_seconds=0.8)
        self.assertTrue(all(item["duration"] >= 0.8 for item in intervals))

    def test_transcript_cue_suggests_chart_visual(self):
        cue = suggest_visual_treatment("The chart shows price, volume and liquidity")
        self.assertEqual(cue["cue"], "chart_or_market_data")
        self.assertIn("chart", cue["matched_words"])

    def test_asset_matching_requires_keyword_overlap(self):
        assets = [
            {"filename": "wallet.png", "role": "screen_demo", "tags": "wallet holders transactions"},
            {"filename": "car.png", "role": "supporting_broll", "tags": "luxury car lifestyle"},
        ]
        matches = match_supporting_assets("The wallet has many holders and transactions", assets)
        self.assertEqual([item["filename"] for item in matches], ["wallet.png"])
        self.assertTrue(matches[0]["requires_human_confirmation"])

    def test_synonym_and_plural_asset_matching(self):
        assets = [
            {"filename": "dex_chart.png", "role": "chart_data", "tags": "chart mcap"},
            {"filename": "holder_map.png", "role": "wallet_or_onchain", "tags": "wallet holder"},
        ]
        chart_matches = match_supporting_assets("Look at dexscreener and marketcap", assets)
        self.assertEqual([item["filename"] for item in chart_matches], ["dex_chart.png"])
        wallet_matches = match_supporting_assets("Check bubblemaps and top holders", assets)
        self.assertEqual([item["filename"] for item in wallet_matches], ["holder_map.png"])

    def test_new_crypto_cues_and_pacing_assessment(self):
        risk = suggest_visual_treatment("This bundled token is a rug trap")
        self.assertEqual(risk["cue"], "rug_or_risk_warning")
        stat = suggest_visual_treatment("It did $500k in 24 hours")
        self.assertEqual(stat["cue"], "spoken_number_or_stat")
        hook = suggest_visual_treatment("Why do most traders miss this?")
        self.assertEqual(hook["cue"], "hook_or_question")

        pacing = assess_scene_pacing(6.0, "chart_or_market_data", [{"filename": "dex.png", "role": "chart_data"}])
        self.assertEqual(pacing["pacing_flag"], "long_static_scene")
        self.assertEqual(pacing["recommended_mode"], "broll_with_speaker_inset")


if __name__ == "__main__":
    unittest.main(verbosity=2)
