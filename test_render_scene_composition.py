from __future__ import annotations

import csv
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from render_scene_composition import (
    PreparationRequired,
    _alpha_fade_filter,
    _smooth_zoom_filter,
    build_audio_polish_filter,
    ensure_render_columns,
    render_one_scene,
    render_plan,
    validate_rows,
)

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")


@unittest.skipUnless(FFMPEG and FFPROBE, "FFmpeg/FFprobe required for integration tests")
class SceneRendererTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.source = self.root / "source.mp4"
        self.asset = self.root / "chart.png"
        subprocess.run([
            FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=360x640:rate=15:duration=4",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=4",
            "-shortest", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", str(self.source),
        ], check=True)
        subprocess.run([
            FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
            "-i", "color=c=red:s=640x480", "-frames:v", "1", str(self.asset),
        ], check=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_ensure_render_columns_adds_safe_defaults(self):
        csv_path = self.root / "scene_review.csv"
        with csv_path.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=["source_start_seconds", "source_end_seconds"])
            writer.writeheader()
            writer.writerow({"source_start_seconds": "0", "source_end_seconds": "2"})
        rows = ensure_render_columns(csv_path)
        self.assertEqual(rows[0]["render_mode"], "keep_source")
        self.assertEqual(rows[0]["human_approved"], "no")

    def test_non_source_visual_requires_human_approval(self):
        rows = [{
            "source_start_seconds": "0", "source_end_seconds": "2",
            "render_mode": "asset_overlay", "asset_filename": "chart.png",
            "asset_position": "top_right", "human_approved": "no",
        }]
        with self.assertRaisesRegex(ValueError, "human_approved=yes"):
            validate_rows(rows, 4.0, {"chart.png": self.asset})

    def test_non_source_visual_requires_approved_manifest_asset(self):
        rows = [{
            "source_start_seconds": "0", "source_end_seconds": "2",
            "render_mode": "asset_overlay", "asset_filename": "chart.png",
            "asset_position": "top_right", "human_approved": "yes",
        }]
        with self.assertRaisesRegex(ValueError, "not in assets/asset_manifest.csv"):
            validate_rows(rows, 4.0, {})

    def test_validate_accepts_approved_overlay(self):
        rows = [{
            "source_start_seconds": "0", "source_end_seconds": "2",
            "render_mode": "asset_overlay", "asset_filename": "chart.png",
            "asset_position": "top_right", "human_approved": "yes",
        }]
        result = validate_rows(rows, 4.0, {"chart.png": self.asset})
        self.assertEqual(result[0]["asset_path"], self.asset)

    def test_render_keep_source_preserves_vertical_canvas(self):
        output = self.root / "keep.mp4"
        render_one_scene(FFMPEG, self.source, {
            "start": 0.0, "duration": 2.0, "render_mode": "keep_source",
        }, output)
        self.assertTrue(output.is_file())
        probe = subprocess.run([
            FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries",
            "stream=width,height", "-of", "csv=s=x:p=0", str(output),
        ], capture_output=True, text=True, check=True)
        self.assertIn("1080x1920", probe.stdout.strip())

    def test_render_asset_overlay(self):
        output = self.root / "overlay.mp4"
        render_one_scene(FFMPEG, self.source, {
            "start": 0.0, "duration": 2.0, "render_mode": "asset_overlay",
            "asset_path": self.asset, "asset_position": "top_right",
        }, output)
        self.assertTrue(output.is_file())
        self.assertGreater(output.stat().st_size, 1000)

    def test_render_broll_with_speaker_inset(self):
        output = self.root / "broll.mp4"
        render_one_scene(FFMPEG, self.source, {
            "start": 0.0, "duration": 2.0, "render_mode": "broll_with_speaker_inset",
            "asset_path": self.asset, "asset_position": "top_right",
        }, output)
        self.assertTrue(output.is_file())
        self.assertGreater(output.stat().st_size, 1000)

    def test_full_plan_render_retains_original_audio(self):
        plan_dir = self.root / "scene_composition"
        plan_dir.mkdir()
        plan_path = plan_dir / "scene_composition_plan.json"
        plan_path.write_text(json.dumps({
            "version": "1.4.1",
            "source_video": self.source.name,
            "source_duration_seconds": 4.0,
        }), encoding="utf-8")
        with (plan_dir / "scene_review.csv").open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=["source_start_seconds", "source_end_seconds"])
            writer.writeheader()
            writer.writerow({"source_start_seconds": "0", "source_end_seconds": "2"})
            writer.writerow({"source_start_seconds": "2", "source_end_seconds": "4"})
        output_dir = self.root / "rendered_out"
        # Legacy V1.4.1 scene CSVs are upgraded first; no render occurs until
        # the user has had a chance to inspect/edit the new composition columns.
        with self.assertRaises(PreparationRequired):
            render_plan(plan_path, self.source, output_dir)
        with (plan_dir / "scene_review.csv").open("r", encoding="utf-8-sig", newline="") as handle:
            upgraded = list(csv.DictReader(handle))
        self.assertEqual(upgraded[0]["render_mode"], "keep_source")
        output = render_plan(plan_path, self.source, output_dir)
        self.assertTrue(output.is_file())
        probe = subprocess.run([
            FFPROBE, "-v", "error", "-select_streams", "a:0", "-show_entries",
            "stream=codec_type", "-of", "default=noprint_wrappers=1:nokey=1", str(output),
        ], capture_output=True, text=True, check=True)
        self.assertEqual(probe.stdout.strip(), "audio")

    def test_alpha_fade_and_zoom_filters_are_valid(self):
        fade_graph = _alpha_fade_filter(2.5)
        self.assertIn("fade=t=in:", fade_graph)
        self.assertIn("fade=t=out:", fade_graph)
        short_fade = _alpha_fade_filter(0.4)
        self.assertEqual(short_fade, "format=rgba")
        zoom = _smooth_zoom_filter(2.0, zoom_amount=0.05)
        self.assertIn("eval=frame", zoom)
        self.assertIn("crop=1080:1920", zoom)
        audio = build_audio_polish_filter()
        self.assertIn("loudnorm=I=-14", audio)

    def test_render_keep_source_with_subtle_zoom(self):
        output = self.root / "keep_zoom.mp4"
        render_one_scene(FFMPEG, self.source, {
            "start": 0.0, "duration": 2.0, "render_mode": "keep_source",
        }, output, subtle_zoom=True)
        self.assertTrue(output.is_file())
        self.assertGreater(output.stat().st_size, 1000)


if __name__ == "__main__":
    unittest.main(verbosity=2)
