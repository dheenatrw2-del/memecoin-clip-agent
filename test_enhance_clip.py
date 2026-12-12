from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from enhance_clip import (
    AudioAnalysis,
    _subdivide_long_interval,
    _target_dimensions,
    build_editing_plan,
    enhance_clip,
)
from moment_finder import Segment

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")


class EnhanceClipPlanTests(unittest.TestCase):
    def test_subdivide_long_interval_prefers_silence_midpoints(self):
        beats = _subdivide_long_interval(0.0, 10.0, silences=[(4.2, 4.8)], max_beat_seconds=5.0)
        self.assertGreaterEqual(len(beats), 2)
        self.assertEqual(beats[0][0], 0.0)
        self.assertEqual(beats[-1][1], 10.0)
        self.assertAlmostEqual(beats[0][1], 4.5, places=1)

    def test_plan_preserves_subtitles_and_uses_approved_assets_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            clip = Path(tmp) / "short.mp4"
            clip.write_bytes(b"x")
            video_info = {"duration": 8.0, "width": 1920, "height": 1080, "has_audio": True}
            audio_info = AudioAnalysis(has_audio=True, mean_volume_db=-22.0, max_volume_db=-6.0, silences=[(3.8, 4.3)])
            transcript = [
                Segment(0.0, 4.0, "Check the dexscreener chart before buying."),
                Segment(4.3, 8.0, "Never ignore volume and liquidity."),
            ]
            assets = [
                {"filename": "dex.png", "path": "assets/dex.png", "role": "chart_data", "tags": "chart dexscreener"}
            ]
            plan = build_editing_plan(clip, video_info, audio_info, cuts=[], transcript_segments=transcript, approved_assets=assets)
            self.assertTrue(plan["subtitle_policy"]["preserve_existing_visible_subtitles"])
            self.assertFalse(plan["subtitle_policy"]["add_new_captions"])
            self.assertEqual(plan["segments"][0]["framing_mode"], "blur_backdrop")
            self.assertEqual(plan["segments"][0]["asset_filename"], "dex.png")
            self.assertIn(plan["segments"][0]["render_mode"], {"asset_overlay", "broll_with_speaker_inset"})
            self.assertEqual(plan["segments"][1]["render_mode"], "keep_source")

    def test_native_vertical_resolution_is_preserved_without_upscaling(self):
        self.assertEqual(_target_dimensions(720, 1280, "auto"), (720, 1280, "native_vertical"))
        self.assertEqual(_target_dimensions(2160, 3840, "auto"), (2160, 3840, "native_vertical"))
        self.assertEqual(_target_dimensions(1920, 1080, "auto"), (1080, 1920, "blur_backdrop"))


@unittest.skipUnless(FFMPEG and FFPROBE, "FFmpeg/FFprobe required for integration tests")
class EnhanceClipIntegrationTests(unittest.TestCase):
    def test_enhance_clip_renders_and_passes_qa(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "sample_short.mp4"
            out_dir = root / "enhanced_out"
            subprocess.run([
                FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30:duration=4",
                "-f", "lavfi", "-i", "sine=frequency=330:sample_rate=44100:duration=4",
                "-shortest", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", str(source),
            ], check=True)

            result = enhance_clip(source, output_dir=out_dir)
            self.assertTrue(result["video"].is_file())
            self.assertTrue(result["plan"].is_file())
            self.assertTrue(result["report"].is_file())

            qa = json.loads(result["report"].read_text(encoding="utf-8"))
            self.assertTrue(qa["passed"])
            self.assertTrue(qa["checks"]["vertical_resolution_valid"])
            self.assertTrue(qa["checks"]["no_duplicate_subtitle_streams"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
