from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import coordinator as coord
from production.contracts import (
    ContractValidationError,
    EditPlan,
    JobManifest,
    QualityReport,
    RenderConfig,
    UserFeedback,
    VideoAnalysis,
)
from production.job_workspace import JOB_SUBDIRS, create_job_workspace, validate_source_video

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")


class CoordinatorContractsAndWorkspaceTests(unittest.TestCase):
    def test_input_mode_selection_and_prompt(self):
        self.assertEqual(coord.normalize_mode("1"), "automatic")
        self.assertEqual(coord.normalize_mode("auto"), "automatic")
        self.assertEqual(coord.normalize_mode("2"), "manual")
        self.assertEqual(coord.normalize_mode("MANUAL"), "manual")
        with self.assertRaises(ValueError):
            coord.normalize_mode("invalid")
        with patch("builtins.input", side_effect=["bad", "2"]):
            self.assertEqual(coord.prompt_input_mode(), "manual")

    def test_video_path_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            missing = root / "does_not_exist.mp4"
            with self.assertRaises(FileNotFoundError):
                validate_source_video(missing)

            bad_ext = root / "notes.txt"
            bad_ext.write_text("hi", encoding="utf-8")
            with self.assertRaises(ValueError):
                validate_source_video(bad_ext)

            valid_mp4 = root / "clip.mp4"
            valid_mp4.write_bytes(b"mp4")
            self.assertEqual(validate_source_video(valid_mp4), valid_mp4.resolve())

    def test_job_folder_manifest_and_status_transitions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clip = root / "sample.mp4"
            clip.write_bytes(b"mp4")
            job = create_job_workspace(root, "manual", clip, job_id="test_job_01")

            for sub in JOB_SUBDIRS:
                self.assertTrue((job.root / sub).is_dir(), f"Missing subdir: {sub}")
            self.assertTrue(job.manifest_path.is_file())
            self.assertEqual(job.manifest.status, "created")

            job.transition("running", note="Started")
            self.assertEqual(JobManifest.load(job.manifest_path).status, "running")

            job.transition("completed", outputs={"final_video": "final/out.mp4"})
            loaded = JobManifest.load(job.manifest_path)
            self.assertEqual(loaded.status, "completed")
            self.assertEqual(loaded.outputs["final_video"], "final/out.mp4")

    def test_shared_contract_validation(self):
        with self.assertRaises(ContractValidationError):
            JobManifest(job_id="", mode="manual", status="created", source_video="a.mp4", job_dir=".")
        with self.assertRaises(ContractValidationError):
            EditPlan(job_id="j1", mode="unknown", source_video="a.mp4")
        with self.assertRaises(ContractValidationError):
            RenderConfig(crf=99)
        with self.assertRaises(ContractValidationError):
            UserFeedback(job_id="j1", rating=7)

        va = VideoAnalysis(source_video="a.mp4", duration_seconds=10.0, width=1080, height=1920, has_audio=True)
        self.assertEqual(va.to_dict()["width"], 1080)
        qr = QualityReport(job_id="j1", passed=True, checks={"ok": True})
        self.assertTrue(qr.to_dict()["passed"])

    def test_missing_ffmpeg_records_failed_job_and_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clip = root / "sample.mp4"
            clip.write_bytes(b"mp4")
            with patch("coordinator.mf.require_tool", side_effect=RuntimeError("ffmpeg was not found")):
                with self.assertRaisesRegex(RuntimeError, "ffmpeg was not found"):
                    coord.run_job("manual", clip, project_dir=root)

            jobs = list((root / "workspace" / "jobs").iterdir())
            self.assertEqual(len(jobs), 1)
            manifest = JobManifest.load(jobs[0] / "job.json")
            self.assertEqual(manifest.status, "failed")
            self.assertIn("ffmpeg was not found", manifest.error or "")
            report = json.loads((jobs[0] / "reports" / "job_report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["status"], "failed")

    def test_processing_failure_records_failed_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clip = root / "sample.mp4"
            clip.write_bytes(b"mp4")
            with patch("coordinator.mf.require_tool", side_effect=["ffmpeg", "ffprobe"]), \
                 patch("coordinator.run_manual_mode", side_effect=RuntimeError("Simulated render crash")):
                with self.assertRaisesRegex(RuntimeError, "Simulated render crash"):
                    coord.run_job("manual", clip, project_dir=root)

            jobs = list((root / "workspace" / "jobs").iterdir())
            manifest = JobManifest.load(jobs[0] / "job.json")
            self.assertEqual(manifest.status, "failed")
            self.assertIn("Simulated render crash", manifest.error or "")

    def test_automatic_and_manual_dispatch_with_mocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clip = root / "video.mp4"
            clip.write_bytes(b"mp4")

            with patch("coordinator.mf.require_tool", side_effect=["ffmpeg", "ffprobe"]), \
                 patch("coordinator.run_automatic_mode", return_value={"rendered_clips": ["c1.mp4"]}) as auto_mock:
                auto_job = coord.run_job("automatic", clip, project_dir=root)
                self.assertTrue(auto_mock.called)
                self.assertEqual(auto_job.manifest.status, "completed")
                self.assertEqual(auto_job.manifest.mode, "automatic")

            with patch("coordinator.mf.require_tool", side_effect=["ffmpeg", "ffprobe"]), \
                 patch("coordinator.run_manual_mode", return_value={"final_video": "f.mp4"}) as man_mock:
                manual_job = coord.run_job("manual", clip, project_dir=root)
                self.assertTrue(man_mock.called)
                self.assertEqual(manual_job.manifest.status, "completed")
                self.assertEqual(manual_job.manifest.mode, "manual")


@unittest.skipUnless(FFMPEG and FFPROBE, "FFmpeg/FFprobe required for coordinator integration test")
class CoordinatorIntegrationTests(unittest.TestCase):
    def test_manual_mode_end_to_end_inside_job_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clip = root / "short_clip.mp4"
            subprocess.run([
                FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30:duration=3",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=3",
                "-shortest", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", str(clip),
            ], check=True)

            job = coord.run_job("manual", clip, project_dir=root)
            self.assertEqual(job.manifest.status, "completed")
            self.assertTrue(Path(job.manifest.outputs["final_video"]).is_file())
            self.assertTrue(Path(job.manifest.outputs["editing_plan"]).is_file())
            self.assertTrue(Path(job.manifest.outputs["quality_report"]).is_file())
            self.assertTrue((job.analysis_dir / "video_analysis.json").is_file())
            self.assertTrue((job.reports_dir / "job_report.json").is_file())


if __name__ == "__main__":
    unittest.main(verbosity=2)
