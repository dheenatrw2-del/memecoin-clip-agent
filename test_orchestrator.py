from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import coordinator as coord
from production.contracts import ContractValidationError
from production.orchestration_state import (
    OrchestratorState,
    StateStore,
    validate_task_status_transition,
)
from production.orchestrator import MainOrchestrator
from production.planning_engine import (
    PlannedTask,
    SpecialistRegistry,
    create_execution_plan,
    validate_plan_dependencies,
)

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")


class PlanningEngineAndStateTests(unittest.TestCase):
    def test_automatic_and_manual_plans_reflect_existing_capabilities(self):
        auto_plan = create_execution_plan({"job_id": "j_auto", "mode": "automatic", "no_render": True})
        auto_ids = [t.task_id for t in auto_plan.tasks]
        self.assertEqual(
            auto_ids,
            ["video_validation", "video_understanding", "moment_discovery", "content_routing", "creative_planning", "scene_planning", "rendering"],
        )
        by_id = {t.task_id: t for t in auto_plan.tasks}
        self.assertEqual(by_id["video_validation"].status, "READY")
        self.assertEqual(by_id["rendering"].status, "SKIPPED")
        self.assertTrue(all(h["status"] == "unregistered_interface" for h in auto_plan.extensible_hooks))

        manual_plan = create_execution_plan(
            {"job_id": "j_man", "mode": "manual"},
            video_understanding={"duration_seconds": 12.0},
        )
        m_ids = [t.task_id for t in manual_plan.tasks]
        self.assertEqual(
            m_ids,
            ["video_validation", "video_understanding", "content_routing", "creative_planning", "editing_execution", "quality_evaluation"],
        )
        self.assertEqual({t.task_id: t for t in manual_plan.tasks}["video_understanding"].status, "COMPLETED")

    def test_dependency_validation_rejects_cycles_and_unknown_deps(self):
        with self.assertRaises(ContractValidationError):
            validate_plan_dependencies([
                PlannedTask("a", "A", "m", ["missing"], 1, [], "out"),
            ])
        with self.assertRaises(ContractValidationError):
            validate_plan_dependencies([
                PlannedTask("a", "A", "m", ["b"], 1, [], "out"),
                PlannedTask("b", "B", "m", ["a"], 2, [], "out"),
            ])

    def test_state_transition_validation_and_sqlite_isolation(self):
        validate_task_status_transition("PENDING", "READY")
        validate_task_status_transition("READY", "RUNNING")
        validate_task_status_transition("RUNNING", "COMPLETED")
        with self.assertRaises(ContractValidationError):
            validate_task_status_transition("COMPLETED", "RUNNING")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "state.db"
            store1 = StateStore(db)
            s1 = OrchestratorState(job_id="job_1", source_video="a.mp4", final_job_status="running")
            s2 = OrchestratorState(job_id="job_2", source_video="b.mp4", final_job_status="completed")
            store1.save(s1, json_path=root / "j1.json")
            store1.save(s2, json_path=root / "j2.json")

            # Reopen SQLite from a fresh StateStore instance (survives restart)
            store2 = StateStore(db)
            loaded1 = store2.load("job_1")
            loaded2 = store2.load("job_2")
            self.assertIsNotNone(loaded1)
            self.assertIsNotNone(loaded2)
            assert loaded1 and loaded2
            self.assertEqual(loaded1.source_video, "a.mp4")
            self.assertEqual(loaded1.final_job_status, "running")
            self.assertEqual(loaded2.source_video, "b.mp4")
            self.assertEqual(loaded2.final_job_status, "completed")


class OrchestratorExecutionControlTests(unittest.TestCase):
    def test_prerequisite_failure_blocks_dependent_tasks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clip = root / "clip.mp4"
            clip.write_bytes(b"mp4")

            orch = MainOrchestrator(root)
            with patch.object(orch, "_handle_video_validation", return_value={"validated": True, "ffmpeg": "ffmpeg", "ffprobe": "ffprobe"}), \
                 patch.object(orch, "_handle_video_understanding", side_effect=ValueError("Corrupt stream")) as vu_mock, \
                 patch.object(orch, "_handle_moment_discovery") as md_mock, \
                 patch.object(orch, "_handle_rendering") as ren_mock:
                state = orch.run_job("automatic", clip, job_config={"max_retries": 2})

            # ValueError is non-retryable -> runs once and fails immediately
            self.assertEqual(vu_mock.call_count, 1)
            md_mock.assert_not_called()
            ren_mock.assert_not_called()
            self.assertEqual(state.task_statuses["video_understanding"], "FAILED")
            self.assertEqual(state.task_statuses["moment_discovery"], "BLOCKED")
            self.assertEqual(state.task_statuses["rendering"], "BLOCKED")
            self.assertEqual(state.final_job_status, "failed")

    def test_retry_eligible_failure_recovers_and_completes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clip = root / "clip.mp4"
            clip.write_bytes(b"mp4")

            orch = MainOrchestrator(root)
            attempts = {"n": 0}

            def flaky_vu(ctx):
                attempts["n"] += 1
                if attempts["n"] == 1:
                    raise RuntimeError("Transient FFprobe timeout")
                return {"duration_seconds": 10.0}

            with patch.object(orch, "_handle_video_validation", return_value={"validated": True, "ffmpeg": "ffmpeg", "ffprobe": "ffprobe"}), \
                 patch.object(orch, "_handle_video_understanding", side_effect=flaky_vu), \
                 patch.object(orch, "_handle_content_routing", return_value={"detected_content_type": "other_unknown"}), \
                 patch.object(orch, "_handle_creative_planning", return_value={"ok": True}), \
                 patch.object(orch, "_handle_editing_execution", return_value={"ok": True}), \
                 patch.object(orch, "_handle_quality_evaluation", return_value={"passed": True}):
                state = orch.run_job("manual", clip, job_config={"max_retries": 1})

            self.assertEqual(attempts["n"], 2)
            self.assertEqual(state.retry_counts["video_understanding"], 1)
            self.assertEqual(state.task_statuses["video_understanding"], "COMPLETED")
            self.assertEqual(state.final_job_status, "completed")
            self.assertTrue(any(e["event_type"] == "task_retried" for e in state.events))

    def test_resume_after_failure_skips_completed_tasks_and_runs_extensible_specialist(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clip = root / "clip.mp4"
            clip.write_bytes(b"mp4")

            registry = SpecialistRegistry()
            registry.register(
                "custom_evaluator",
                task_name="Custom specialist hook",
                responsible_module="future.evaluator_optimizer",
                handler=lambda ctx: {"custom_ok": True},
                dependencies=["quality_evaluation"],
                expected_output="custom_eval.json",
            )

            orch1 = MainOrchestrator(root, specialist_registry=registry)
            with patch.object(orch1, "_handle_video_validation", return_value={"validated": True, "ffmpeg": "ffmpeg", "ffprobe": "ffprobe"}), \
                 patch.object(orch1, "_handle_video_understanding", return_value={"duration_seconds": 5.0}), \
                 patch.object(orch1, "_handle_content_routing", return_value={"detected_content_type": "other_unknown"}), \
                 patch.object(orch1, "_handle_creative_planning", return_value={"ok": True}), \
                 patch.object(orch1, "_handle_editing_execution", side_effect=RuntimeError("Disk busy")), \
                 patch.object(orch1, "_handle_quality_evaluation") as qa_mock:
                failed_state = orch1.run_job("manual", clip, job_config={"max_retries": 0})
                qa_mock.assert_not_called()
                self.assertEqual(failed_state.final_job_status, "failed")
                self.assertEqual(failed_state.task_statuses["video_understanding"], "COMPLETED")
                self.assertEqual(failed_state.task_statuses["editing_execution"], "FAILED")
                self.assertEqual(failed_state.task_statuses["quality_evaluation"], "BLOCKED")

            # Restart orchestrator (new instance) and resume: completed tasks must NOT re-run
            orch2 = MainOrchestrator(root, specialist_registry=registry)
            with patch.object(orch2, "_handle_video_validation") as val_mock, \
                 patch.object(orch2, "_handle_video_understanding") as vu_mock, \
                 patch.object(orch2, "_handle_content_routing") as cr_mock, \
                 patch.object(orch2, "_handle_creative_planning") as cp_mock, \
                 patch.object(orch2, "_handle_editing_execution", return_value={"final_video": "v.mp4"}) as ed_mock, \
                 patch.object(orch2, "_handle_quality_evaluation", return_value={"passed": True}):
                resumed = orch2.resume_job(failed_state.job_id)

            val_mock.assert_not_called()
            vu_mock.assert_not_called()
            cr_mock.assert_not_called()
            cp_mock.assert_not_called()
            ed_mock.assert_called_once()
            self.assertEqual(resumed.final_job_status, "completed")
            self.assertEqual(resumed.task_statuses["custom_evaluator"], "COMPLETED")


@unittest.skipUnless(FFMPEG and FFPROBE, "FFmpeg/FFprobe required for orchestrated integration tests")
class OrchestratorIntegrationTests(unittest.TestCase):
    def _make_video(self, path: Path, duration: int = 14) -> None:
        subprocess.run([
            FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", f"testsrc2=size=640x360:rate=30:duration={duration}",
            "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=44100:duration={duration}",
            "-shortest", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", str(path),
        ], check=True)

    def test_orchestrated_automatic_and_manual_jobs_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            video = root / "source.mp4"
            self._make_video(video, duration=14)
            srt = root / "source.srt"
            srt.write_text(
                "1\n00:00:00,000 --> 00:00:06,000\nWhy do most traders miss memecoin volume?\n\n"
                "2\n00:00:06,000 --> 00:00:12,500\nBecause they ignore liquidity and wallet holders.\n",
                encoding="utf-8",
            )

            auto_job = coord.run_orchestrated_job(
                "automatic",
                video,
                project_dir=root,
                transcript=srt,
                min_seconds=10.0,
                max_seconds=20.0,
                no_render=True,
            )
            self.assertEqual(auto_job.manifest.status, "completed")
            self.assertTrue((auto_job.analysis_dir / "video_analysis.json").is_file())
            self.assertTrue((auto_job.analysis_dir / "moment_discovery.json").is_file())
            self.assertTrue((auto_job.edit_plan_dir / "edit_plan.json").is_file())
            self.assertTrue((auto_job.reports_dir / "orchestrator_state.json").is_file())

            manual_job = coord.run_orchestrated_job("manual", video, project_dir=root)
            self.assertEqual(manual_job.manifest.status, "completed")
            self.assertTrue(Path(manual_job.manifest.outputs["final_video"]).is_file())
            state_json = json.loads((manual_job.reports_dir / "orchestrator_state.json").read_text(encoding="utf-8"))
            self.assertEqual(state_json["final_job_status"], "completed")
            self.assertEqual(state_json["task_statuses"]["quality_evaluation"], "COMPLETED")


if __name__ == "__main__":
    unittest.main(verbosity=2)
