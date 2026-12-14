from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from moment_finder import Segment
from production.content_router import CONTENT_CATEGORIES, route_content
from production.contracts import ContractValidationError, EditPlan, VideoAnalysis
from production.creative_director import (
    _critique_edit_plan,
    create_edit_plan,
    validate_edit_plan,
)
from production.editing_styles import DEFAULT_EDITING_STYLES, select_editing_style
from production.orchestrator import MainOrchestrator


class ContentRouterAndStylesTests(unittest.TestCase):
    def _base_analysis(self, **overrides) -> VideoAnalysis:
        data = dict(
            source_video="sample.mp4",
            duration_seconds=30.0,
            width=1920,
            height=1080,
            has_audio=True,
            fps=30.0,
            video_codec="h264",
            audio_codec="aac",
            audio_mean_volume_db=-18.0,
            audio_max_volume_db=-2.0,
            detected_cuts=[{"time": 10.0, "score": 6.0}],
            detected_silences=[],
        )
        data.update(overrides)
        return VideoAnalysis(**data)

    def test_every_supported_content_category_and_unknown(self):
        cases = [
            ("podcast_interview", "In this podcast interview the host asked the guest a question.", {"speaker_count": 2}),
            ("crypto_news_commentary", "Breaking memecoin news on Solana: raydium liquidity and whale pump.", None),
            ("educational_explainer", "Step 1: learn how to explain this strategy and avoid mistakes.", None),
            ("screen_recording_demo", "Click the button on this dashboard tab to inspect the browser screen demo.", None),
            ("meme_reaction", "Bro lmao no way that reaction is crazy hilarious!", None),
            ("storytelling_narrative", "I remember the night my journey started and what happened next year.", None),
            ("promotional_campaign", "Official sponsored giveaway campaign! Use promo discount code and link in bio.", None),
        ]
        for expected_cat, text, speaker in cases:
            res = route_content(
                self._base_analysis(),
                job_id=f"job_{expected_cat}",
                transcript_segments=[Segment(0.0, 5.0, text)],
                speaker_info=speaker,
            )
            self.assertEqual(res.detected_content_type, expected_cat)
            self.assertIn(res.detected_content_type, CONTENT_CATEGORIES)

        # Unknown routing when transcript and signals are absent
        unknown_res = route_content(
            self._base_analysis(detected_cuts=[]),
            job_id="job_unknown",
            transcript_segments=[],
        )
        self.assertEqual(unknown_res.detected_content_type, "other_unknown")
        self.assertEqual(unknown_res.confidence, "low")

    def test_style_selection_and_campaign_overrides(self):
        for style_id in DEFAULT_EDITING_STYLES:
            self.assertIn(style_id, DEFAULT_EDITING_STYLES)

        style_pod, _ = select_editing_style("podcast_interview")
        self.assertEqual(style_pod.style_id, "premium_podcast")
        self.assertTrue(style_pod.allows_zoom)

        style_scr, _ = select_editing_style("screen_recording_demo")
        self.assertEqual(style_scr.style_id, "screen_recording")
        self.assertFalse(style_scr.allows_crop)
        self.assertFalse(style_scr.allows_zoom)

        restricted, reasons = select_editing_style(
            "crypto_news_commentary",
            campaign_rules={"restricted_crop": True, "restricted_zoom": True},
        )
        self.assertFalse(restricted.allows_crop)
        self.assertFalse(restricted.allows_zoom)
        self.assertEqual(restricted.motion_policy["default_zoom"], "steady")
        self.assertTrue(any("restriction" in r.lower() for r in reasons))


class CreativeDirectorTask05Tests(unittest.TestCase):
    def _analysis(self, **overrides) -> VideoAnalysis:
        base = dict(
            source_video="demo.mp4",
            duration_seconds=25.0,
            width=1920,
            height=1080,
            has_audio=True,
            fps=30.0,
            video_codec="h264",
            audio_codec="aac",
            audio_mean_volume_db=-18.5,
            audio_max_volume_db=-2.5,
            detected_cuts=[{"time": 12.0, "score": 6.5}],
            detected_silences=[[9.0, 9.6]],
        )
        base.update(overrides)
        return VideoAnalysis(**base)

    def test_creative_plan_timestamps_campaign_compliance_and_missing_visuals(self):
        segs = [
            Segment(5.0, 11.0, "Why do traders miss memecoin liquidity signals?"),
            Segment(11.0, 18.0, "Check the dexscreener chart and wallet holders first."),
        ]
        candidate = {"candidate_id": "candidate_001", "start_ms": 5000, "end_ms": 18000, "overall_score": 88.5}
        brief = {
            "objective": "Educate safely on $SOL",
            "required_aspect_ratio": "9:16",
            "min_duration_seconds": 10.0,
            "max_duration_seconds": 20.0,
            "required_captions": True,
            "restricted_crop": True,
            "restricted_zoom": True,
            "required_disclosures": ["Not financial advice"],
            "prohibited_claims": ["Guaranteed 100x"],
            "required_tags": ["#solana"],
        }
        plan = create_edit_plan(
            self._analysis(detected_cuts=[]),
            campaign_brief=brief,
            job_id="job_t05_01",
            mode="automatic",
            transcript_segments=segs,
            selected_candidate=candidate,
            candidate_evaluation=candidate,
        )

        self.assertEqual(plan.candidate_id, "candidate_001")
        self.assertEqual(plan.timeline["source_start_ms"], 5000)
        self.assertEqual(plan.timeline["source_end_ms"], 18000)
        for seg in plan.segments:
            self.assertGreaterEqual(seg.start, 5.0)
            self.assertLessEqual(seg.end, 18.0)
            self.assertEqual(seg.zoom_style, "steady")
            self.assertNotEqual(seg.framing_mode, "native_vertical")

        self.assertTrue(plan.add_new_captions)
        self.assertEqual(plan.campaign_compliance["required_hashtags"], ["#solana"])
        self.assertIn("Not financial advice", plan.campaign_compliance["missing_disclaimers"])
        self.assertTrue(any("no_scene_cuts_detected" == r["code"] for r in plan.risk_flags))

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "edit_plan.json"
            plan.save(p)
            loaded = EditPlan.load(p)
            validate_edit_plan(loaded, self._analysis())
            self.assertEqual(loaded.candidate_id, "candidate_001")

    def test_invalid_source_references_and_failure_event(self):
        events: list[dict] = []
        with self.assertRaises(ContractValidationError):
            create_edit_plan(
                self._analysis(duration_seconds=10.0),
                job_id="job_bad_ts",
                selected_candidate={"candidate_id": "bad_1", "start_ms": 2000, "end_ms": 25000},
                event_callback=events.append,
            )
        self.assertEqual(events[-1]["event_type"], "creative_director_failed")
        self.assertEqual(events[-1]["status"], "failed")

    def test_reflection_revises_when_needed_and_respects_bounds(self):
        segs = [Segment(0.0, 6.0, "Click the screen chart in the browser demo.")]
        events: list[dict] = []

        # Force initial critique failure via mock to test genuine revision + event flow
        with patch(
            "production.creative_director._critique_edit_plan",
            side_effect=[
                [{"code": "disallowed_zoom", "reason": "Test critique found unwanted zoom.", "fix": "set_zoom_steady"}],
                [],
            ],
        ):
            plan = create_edit_plan(
                self._analysis(duration_seconds=6.0),
                job_id="job_reflect",
                mode="manual",
                transcript_segments=segs,
                max_reflection_attempts=2,
                event_callback=events.append,
            )

        self.assertEqual(plan.plan_version, 2)
        self.assertEqual(len(plan.reflection_history), 1)
        self.assertEqual(plan.reflection_history[0]["issues_found"], ["disallowed_zoom"])

        event_names = {e["event_type"] for e in events}
        expected = {
            "content_routing_started",
            "content_type_detected",
            "editing_style_selected",
            "creative_director_started",
            "creative_plan_generated",
            "creative_critique_completed",
            "creative_plan_revised",
            "edit_plan_validated",
            "creative_director_completed",
        }
        self.assertTrue(expected.issubset(event_names))

        # Reflection limit max_reflection_attempts=0 skips critique/revision completely
        no_reflect_events: list[dict] = []
        plan_no_ref = create_edit_plan(
            self._analysis(duration_seconds=6.0),
            job_id="job_no_ref",
            mode="manual",
            transcript_segments=segs,
            max_reflection_attempts=0,
            event_callback=no_reflect_events.append,
        )
        self.assertEqual(plan_no_ref.plan_version, 1)
        self.assertEqual(plan_no_ref.reflection_history, [])
        self.assertNotIn("creative_plan_revised", {e["event_type"] for e in no_reflect_events})

    def test_task04_orchestrator_runs_content_routing_and_creative_director(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clip = root / "clip.mp4"
            clip.write_bytes(b"mp4")
            srt = root / "clip.srt"
            srt.write_text("1\n00:00:00,000 --> 00:00:06,000\nHow to check Solana liquidity on screen.\n", encoding="utf-8")

            orch = MainOrchestrator(root)
            from production.video_understanding import VideoUnderstandingResult
            import enhance_clip as ec

            va = self._analysis(duration_seconds=6.0, transcript_path=str(srt))
            fake_vu = VideoUnderstandingResult(
                analysis=va,
                video_info={"duration": 6.0, "width": 1920, "height": 1080, "has_audio": True, "fps": 30.0},
                audio_info=ec.AudioAnalysis(has_audio=True, mean_volume_db=-18.5, max_volume_db=-2.5, silences=[]),
                cuts=[],
                transcript_segments=[Segment(0.0, 6.0, "How to check Solana liquidity on screen.")],
                transcript_path=srt,
                analysis_json_path=root / "va.json",
            )

            def fake_vu_handler(ctx):
                ctx.understanding = fake_vu
                return {"duration_seconds": 6.0}

            with patch.object(orch, "_handle_video_validation", return_value={"validated": True, "ffmpeg": "ffmpeg", "ffprobe": "ffprobe"}), \
                 patch.object(orch, "_handle_video_understanding", side_effect=fake_vu_handler), \
                 patch.object(orch, "_handle_editing_execution", return_value={"final_video": "out.mp4"}), \
                 patch.object(orch, "_handle_quality_evaluation", return_value={"passed": True}):
                state = orch.run_job("manual", clip)

            self.assertEqual(state.final_job_status, "completed")
            self.assertEqual(state.task_statuses["content_routing"], "COMPLETED")
            self.assertEqual(state.task_statuses["creative_planning"], "COMPLETED")
            ep_path = Path(state.task_results["creative_planning"]["edit_plan_path"])
            self.assertTrue(ep_path.is_file())
            ep_data = json.loads(ep_path.read_text(encoding="utf-8"))
            self.assertEqual(ep_data["content_type"], state.task_results["content_routing"]["detected_content_type"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
