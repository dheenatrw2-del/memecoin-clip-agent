from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from moment_finder import Segment
from production.contracts import VideoAnalysis
from production.moment_discovery import MomentDiscoveryConfig, discover_moments


class MomentDiscoveryTests(unittest.TestCase):
    def _fixture_analysis(self, root: Path, **overrides) -> tuple[Path, VideoAnalysis]:
        srt = root / "fixture.srt"
        srt.write_text(
            "1\n00:00:00,000 --> 00:00:04,500\nSo yeah welcome to the video today.\n\n"
            "2\n00:00:05,000 --> 00:00:11,000\nWhy do most traders lose money on memecoins?\n\n"
            "3\n00:00:11,000 --> 00:00:18,000\nBecause they ignore liquidity and wallet holders before buying.\n\n"
            "4\n00:00:25,000 --> 00:00:31,000\nHow do you spot a bundled rug trap early?\n\n"
            "5\n00:00:31,000 --> 00:00:38,000\nCheck developer wallets and volume spikes first.\n",
            encoding="utf-8",
        )
        base = dict(
            source_video=str(root / "fixture.mp4"),
            duration_seconds=40.0,
            width=1920,
            height=1080,
            has_audio=True,
            fps=30.0,
            video_codec="h264",
            audio_codec="aac",
            audio_mean_volume_db=-18.0,
            audio_max_volume_db=-2.0,
            detected_cuts=[{"time": 12.0, "score": 6.0}, {"time": 32.0, "score": 5.5}],
            detected_silences=[[4.5, 5.0], [18.0, 25.0]],
            transcript_path=str(srt),
            transcript_source="supplied",
        )
        base.update(overrides)
        va = VideoAnalysis(**base)
        va_path = root / "video_analysis.json"
        va.save(va_path)
        return va_path, va

    def test_valid_task02_input_and_reproducible_results(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            va_path, _ = self._fixture_analysis(root)
            cfg = MomentDiscoveryConfig(min_duration_seconds=10.0, max_duration_seconds=20.0, max_candidates=2)
            out_json = root / "moment_discovery.json"

            r1 = discover_moments(va_path, job_id="job_fixture_01", config=cfg, output_path=out_json)
            r2 = discover_moments(va_path, job_id="job_fixture_01", config=cfg)

            self.assertEqual(r1["job_id"], "job_fixture_01")
            self.assertEqual(r1["task"], "moment_discovery")
            self.assertTrue(out_json.is_file())
            self.assertGreaterEqual(r1["selected_count"], 1)
            self.assertEqual(r1["candidates"], r2["candidates"])
            for cand in r1["candidates"]:
                self.assertGreaterEqual(cand["start_ms"], 0)
                self.assertGreater(cand["end_ms"], cand["start_ms"])
                self.assertEqual(len(cand["scores"]), 7)

    def test_missing_transcript_and_empty_candidate_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, va = self._fixture_analysis(root, transcript_path=None, transcript_source=None)
            res = discover_moments(va, job_id="job_no_tx")
            self.assertEqual(res["total_candidates"], 0)
            self.assertEqual(res["selected_count"], 0)
            self.assertEqual(res["candidates"], [])

            # Too-short segments for min_duration_seconds -> empty candidates
            short_segs = [Segment(0.0, 2.0, "Short line.")]
            res2 = discover_moments(
                va,
                job_id="job_short",
                transcript_segments=short_segs,
                config=MomentDiscoveryConfig(min_duration_seconds=10.0, max_duration_seconds=20.0),
            )
            self.assertEqual(res2["total_candidates"], 0)

    def test_invalid_timestamps_and_missing_optional_visual_audio_info(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, va = self._fixture_analysis(
                root,
                detected_cuts=[],
                audio_mean_volume_db=None,
                audio_max_volume_db=None,
                transcript_path=None,
            )
            segs = [
                Segment(-1.0, 2.0, "Invalid negative start."),
                Segment(5.0, 5.0, "Invalid zero length."),
                Segment(45.0, 48.0, "Out of range start."),
                Segment(1.0, 12.0, "Why do traders watch liquidity and volume carefully? Because it prevents rugs."),
            ]
            res = discover_moments(
                va,
                job_id="job_invalid_ts",
                transcript_segments=segs,
                config=MomentDiscoveryConfig(min_duration_seconds=8.0, max_duration_seconds=20.0, min_word_count=8),
            )
            self.assertEqual(res["selected_count"], 1)
            cand = res["candidates"][0]
            self.assertEqual(cand["start_ms"], 1000)
            self.assertEqual(cand["end_ms"], 12000)
            self.assertEqual(cand["confidence"], "low")
            self.assertTrue(any("Skipped invalid segment" in w for w in cand["warnings"]))

    def test_overlapping_candidates_sentence_boundaries_and_campaign_duration(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, va = self._fixture_analysis(root, transcript_path=None)
            segs = [
                Segment(0.0, 4.0, "Why do memecoin traders lose?"),
                Segment(4.0, 8.5, "Because they ignore liquidity."),
                Segment(8.5, 13.0, "Always check wallet holders."),
                Segment(13.0, 17.5, "Never buy a bundled token!"),
            ]
            brief = {"min_duration_seconds": 8.0, "max_duration_seconds": 10.0}
            res = discover_moments(
                va,
                job_id="job_overlap",
                transcript_segments=segs,
                campaign_brief=brief,
                config=MomentDiscoveryConfig(max_candidates=3, max_overlap_ratio=0.45, min_word_count=6),
            )
            self.assertEqual(res["duration_config"]["min_duration_seconds"], 8.0)
            self.assertEqual(res["duration_config"]["max_duration_seconds"], 10.0)
            selected = [c for c in res["candidates"] if c["selection_status"] == "selected"]
            rejected = [c for c in res["candidates"] if c["selection_status"] == "rejected"]
            self.assertGreaterEqual(len(selected), 1)
            self.assertTrue(any("overlap" in " ".join(c["context_validation"]["reasons"]).lower() for c in rejected))

    def test_configurable_weights_and_event_generation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            va_path, _ = self._fixture_analysis(root)
            captured_events: list[dict] = []

            res = discover_moments(
                va_path,
                job_id="job_events",
                config=MomentDiscoveryConfig(
                    min_duration_seconds=10.0,
                    max_duration_seconds=20.0,
                    weights={"hook": 0.9, "information_value": 0.1, "emotional_engagement": 0.0, "context": 0.0, "story": 0.0, "ending": 0.0, "short_form_suitability": 0.0},
                ),
                event_callback=captured_events.append,
            )
            event_types = {e["event_type"] for e in captured_events}
            self.assertIn("moment_discovery_started", event_types)
            self.assertIn("candidate_generation_started", event_types)
            self.assertIn("candidate_created", event_types)
            self.assertIn("candidate_scored", event_types)
            self.assertIn("candidate_selected", event_types)
            self.assertIn("moment_discovery_completed", event_types)
            self.assertEqual(len(captured_events), len(res["events"]))

            # Invalid duration bounds should emit moment_discovery_failed
            fail_events: list[dict] = []
            with self.assertRaises(ValueError):
                discover_moments(
                    va_path,
                    job_id="job_fail",
                    config=MomentDiscoveryConfig(min_duration_seconds=30.0, max_duration_seconds=10.0),
                    event_callback=fail_events.append,
                )
            self.assertEqual(fail_events[-1]["event_type"], "moment_discovery_failed")


if __name__ == "__main__":
    unittest.main(verbosity=2)
