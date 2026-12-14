from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import coordinator as coord
from moment_finder import Segment
from production.contracts import EditPlan, UserFeedback, VideoAnalysis
from production.creative_director import create_edit_plan

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")


class CreativeDirectorUnitTests(unittest.TestCase):
    def _sample_analysis(self, **overrides) -> VideoAnalysis:
        base = dict(
            source_video="sample.mp4",
            duration_seconds=12.0,
            width=1920,
            height=1080,
            has_audio=True,
            fps=30.0,
            video_codec="h264",
            audio_codec="aac",
            audio_mean_volume_db=-24.5,
            audio_max_volume_db=-3.0,
            detected_cuts=[{"time": 6.0, "score": 6.5}],
            detected_silences=[[3.0, 3.9], [8.0, 8.45]],
            transcript_path=None,
        )
        base.update(overrides)
        return VideoAnalysis(**base)

    def test_strongest_moment_hook_captions_and_segment_timestamps(self):
        segments = [
            Segment(0.0, 3.0, "Welcome back to the stream today."),
            Segment(3.9, 7.5, "Why do most traders lose money on memecoins?"),
            Segment(7.5, 11.8, "Check liquidity and wallet holders before you buy."),
        ]
        plan = create_edit_plan(
            self._sample_analysis(),
            user_preferences=UserFeedback(job_id="j1", rating=5, style_notes="fast"),
            job_id="j1",
            mode="automatic",
            transcript_segments=segments,
        )

        self.assertEqual(plan.hook_recommendation["status"], "recommended")
        self.assertEqual(
            plan.hook_recommendation["exact_quote"],
            "Why do most traders lose money on memecoins?",
        )
        self.assertAlmostEqual(plan.hook_recommendation["source_start"], 3.9, places=2)
        self.assertAlmostEqual(plan.hook_recommendation["source_end"], 7.5, places=2)
        self.assertGreaterEqual(len(plan.content_strategy["supporting_moments"]), 2)
        self.assertGreater(len(plan.caption_instructions["emphasis_phrases"]), 0)
        self.assertGreater(len(plan.caption_instructions["caption_breaks"]), 0)

        # Segment timestamp validity
        self.assertGreater(len(plan.segments), 0)
        prev_end = 0.0
        for seg in plan.segments:
            self.assertGreaterEqual(seg.start, prev_end - 1e-6)
            self.assertGreater(seg.end, seg.start)
            self.assertLessEqual(seg.end, 12.0 + 1e-6)
            prev_end = seg.end

    def test_pacing_and_audio_recommendations(self):
        segments = [Segment(0.0, 12.0, "Watch the chart carefully.")]
        plan = create_edit_plan(
            self._sample_analysis(detected_cuts=[]),
            job_id="j2",
            mode="manual",
            transcript_segments=segments,
        )
        pacing_actions = {item["what"] for item in plan.pacing_instructions}
        self.assertIn("shorten_long_silence", pacing_actions)
        self.assertIn("preserve_meaningful_pause", pacing_actions)
        self.assertIn("tighten_or_add_visual_motion", pacing_actions)
        self.assertEqual(plan.audio_instructions["loudness_status"], "measured")
        self.assertEqual(
            plan.audio_instructions["recommendations"][0]["what"],
            "boost_and_normalize_to_minus_14_lufs",
        )

    def test_missing_transcript_scene_and_audio_handling(self):
        analysis = self._sample_analysis(
            audio_mean_volume_db=None,
            audio_max_volume_db=None,
            detected_cuts=[],
            detected_silences=[],
            fps=None,
        )
        plan = create_edit_plan(analysis, job_id="j3", mode="manual", transcript_segments=[])

        self.assertEqual(plan.hook_recommendation["status"], "unknown")
        self.assertIsNone(plan.hook_recommendation["exact_quote"])
        self.assertEqual(plan.content_strategy["strongest_message"], "unknown")
        self.assertEqual(plan.audio_instructions["loudness_status"], "unknown")
        self.assertIn("transcript", plan.confidence_and_uncertainty["unknown_fields"])
        self.assertIn("audio_loudness", plan.confidence_and_uncertainty["unknown_fields"])
        self.assertIn("fps", plan.confidence_and_uncertainty["unknown_fields"])

        risk_codes = {r["code"] for r in plan.risk_flags}
        self.assertIn("missing_transcript", risk_codes)
        self.assertIn("no_scene_cuts_detected", risk_codes)
        self.assertIn("missing_audio_measurements", risk_codes)
        self.assertGreater(len(plan.segments), 0)

    def test_campaign_brief_compliance_and_prohibited_claims(self):
        segments = [
            Segment(0.0, 4.0, "Guaranteed 100x return on $PEPE today!"),
            Segment(4.0, 8.0, "Follow our channel for more updates."),
        ]
        brief = {
            "objective": "Promote $PEPE safely",
            "brand_or_token_names": ["$PEPE"],
            "mandatory_messages": ["DYOR before trading"],
            "required_disclaimers": ["Not financial advice"],
            "cta": "Join the community link in bio",
            "required_hashtags": ["#memecoins", "#crypto"],
            "prohibited_claims": ["Guaranteed 100x"],
            "output_format_requirements": {"aspect_ratio": "9:16"},
        }
        plan = create_edit_plan(
            self._sample_analysis(duration_seconds=8.0),
            campaign_brief=brief,
            job_id="j4",
            mode="manual",
            transcript_segments=segments,
        )
        self.assertEqual(plan.editing_objective, "Promote $PEPE safely")
        self.assertIn("Guaranteed 100x", plan.campaign_compliance["prohibited_claim_hits"])
        self.assertIn("DYOR before trading", plan.campaign_compliance["missing_mandatory_messages"])
        self.assertIn("Not financial advice", plan.campaign_compliance["missing_disclaimers"])
        self.assertEqual(plan.cta_instructions["cta_text"], "Join the community link in bio")
        risk_codes = {r["code"] for r in plan.risk_flags}
        self.assertIn("prohibited_claim_detected", risk_codes)
        self.assertIn("missing_mandatory_message", risk_codes)

    def test_edit_plan_serialization_roundtrip(self):
        segments = [Segment(0.0, 5.0, "Why liquidity matters in memecoins.")]
        plan = create_edit_plan(
            self._sample_analysis(duration_seconds=5.0),
            job_id="j5",
            mode="manual",
            transcript_segments=segments,
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "edit_plan.json"
            plan.save(path)
            loaded = EditPlan.load(path)
            self.assertEqual(loaded.job_id, "j5")
            self.assertEqual(loaded.schema_version, "1.0.0")
            self.assertEqual(len(loaded.segments), len(plan.segments))
            self.assertEqual(loaded.hook_recommendation["exact_quote"], plan.hook_recommendation["exact_quote"])


@unittest.skipUnless(FFMPEG and FFPROBE, "FFmpeg/FFprobe required for coordinator integration tests")
class CreativeDirectorCoordinatorIntegrationTests(unittest.TestCase):
    def _make_video(self, path: Path, duration: int = 14) -> None:
        subprocess.run([
            FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", f"testsrc2=size=640x360:rate=30:duration={duration}",
            "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=44100:duration={duration}",
            "-shortest", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", str(path),
        ], check=True)

    def test_automatic_and_manual_coordinator_generate_edit_plan_and_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            video = root / "clip.mp4"
            self._make_video(video, duration=14)
            srt = root / "clip.srt"
            srt.write_text(
                "1\n00:00:00,000 --> 00:00:06,000\nWhy do most traders miss memecoin volume?\n\n"
                "2\n00:00:06,000 --> 00:00:12,500\nBecause they ignore liquidity and wallet distribution.\n",
                encoding="utf-8",
            )

            auto_job = coord.run_job(
                "automatic",
                video,
                project_dir=root,
                transcript=srt,
                min_seconds=10.0,
                max_seconds=20.0,
                no_render=True,
            )
            auto_plan_path = auto_job.edit_plan_dir / "edit_plan.json"
            self.assertTrue(auto_plan_path.is_file())
            auto_report = json.loads((auto_job.reports_dir / "job_report.json").read_text(encoding="utf-8"))
            self.assertEqual(auto_report["outputs"]["edit_plan"], str(auto_plan_path))
            auto_plan = EditPlan.load(auto_plan_path)
            self.assertEqual(auto_plan.mode, "automatic")
            self.assertEqual(auto_plan.hook_recommendation["status"], "recommended")

            manual_job = coord.run_job("manual", video, project_dir=root)
            manual_plan_path = manual_job.edit_plan_dir / "edit_plan.json"
            self.assertTrue(manual_plan_path.is_file())
            manual_report = json.loads((manual_job.reports_dir / "job_report.json").read_text(encoding="utf-8"))
            self.assertEqual(manual_report["outputs"]["edit_plan"], str(manual_plan_path))
            self.assertTrue(Path(manual_report["outputs"]["final_video"]).is_file())
            manual_plan = EditPlan.load(manual_plan_path)
            self.assertEqual(manual_plan.mode, "manual")
            self.assertTrue(manual_plan.preserve_existing_subtitles)


if __name__ == "__main__":
    unittest.main(verbosity=2)
