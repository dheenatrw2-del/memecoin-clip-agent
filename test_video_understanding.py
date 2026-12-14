from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import coordinator as coord
import enhance_clip as ec
import moment_finder as mf
from production.contracts import VideoAnalysis
from production.video_understanding import analyze_video

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")


class VideoUnderstandingUnitTests(unittest.TestCase):
    def test_probe_video_extracts_fps_codecs_and_audio_streams(self):
        fake_ffprobe_json = json.dumps({
            "format": {"duration": "42.5"},
            "streams": [
                {
                    "codec_type": "video",
                    "codec_name": "h264",
                    "width": 1920,
                    "height": 1080,
                    "avg_frame_rate": "30000/1001",
                    "r_frame_rate": "30/1",
                },
                {
                    "codec_type": "audio",
                    "codec_name": "aac",
                    "sample_rate": "48000",
                    "channels": 2,
                    "tags": {"language": "eng"},
                },
                {
                    "codec_type": "subtitle",
                    "codec_name": "mov_text",
                    "tags": {"language": "eng", "title": "English"},
                },
            ],
        })
        fake_result = subprocess.CompletedProcess(args=[], returncode=0, stdout=fake_ffprobe_json, stderr="")
        with patch("moment_finder.run_capture", return_value=fake_result):
            info = mf.probe_video("ffprobe", Path("dummy.mp4"))

        self.assertEqual(info["duration"], 42.5)
        self.assertEqual(info["width"], 1920)
        self.assertEqual(info["height"], 1080)
        self.assertAlmostEqual(info["fps"], 29.97, places=2)
        self.assertEqual(info["video_codec"], "h264")
        self.assertTrue(info["has_audio"])
        self.assertEqual(info["audio_codec"], "aac")
        self.assertEqual(len(info["audio_streams"]), 1)
        self.assertEqual(info["audio_streams"][0]["sample_rate"], 48000)
        self.assertEqual(info["audio_streams"][0]["channels"], 2)
        self.assertEqual(info["audio_streams"][0]["language"], "eng")
        self.assertEqual(len(info["subtitle_streams"]), 1)

    def test_srt_and_vtt_parsing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            srt_path = root / "sample.srt"
            srt_path.write_text(
                "1\n00:00:01,000 --> 00:00:03,500\nCheck the chart.\n\n"
                "2\n00:00:03,600 --> 00:00:06,000\nWatch liquidity.\n",
                encoding="utf-8",
            )
            srt_segs = mf.parse_subtitles(srt_path)
            self.assertEqual(len(srt_segs), 2)
            self.assertEqual(srt_segs[0].start, 1.0)
            self.assertEqual(srt_segs[0].text, "Check the chart.")

            vtt_path = root / "sample.vtt"
            vtt_path.write_text(
                "WEBVTT\n\n"
                "NOTE comment block\n\n"
                "00:01.250 --> 00:04.000 align:start position:0%\n"
                "<c>Solana</c> volume spiked.\n\n"
                "00:00:04.500 --> 00:00:07.000\n"
                "Never chase green candles.\n",
                encoding="utf-8",
            )
            vtt_segs = mf.parse_subtitles(vtt_path)
            self.assertEqual(len(vtt_segs), 2)
            self.assertAlmostEqual(vtt_segs[0].start, 1.25, places=3)
            self.assertEqual(vtt_segs[0].text, "Solana volume spiked.")
            self.assertAlmostEqual(vtt_segs[1].start, 4.5, places=3)

    def test_analyze_video_reuses_existing_transcript_without_whisper(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "clip.mp4"
            source.write_bytes(b"mp4")
            analysis_dir = root / "analysis"
            transcripts_dir = root / "transcripts"
            transcripts_dir.mkdir(parents=True, exist_ok=True)
            cached_vtt = transcripts_dir / "clip_transcript.vtt"
            cached_vtt.write_text(
                "WEBVTT\n\n00:00.000 --> 00:02.500\nCached transcript line.\n",
                encoding="utf-8",
            )

            fake_info = {
                "duration": 10.0,
                "width": 1080,
                "height": 1920,
                "fps": 30.0,
                "video_codec": "h264",
                "has_audio": True,
                "audio_codec": "aac",
                "audio_streams": [{"codec": "aac", "sample_rate": 44100, "channels": 2, "language": "und"}],
                "subtitle_streams": [],
            }
            fake_audio = ec.AudioAnalysis(has_audio=True, mean_volume_db=-16.0, max_volume_db=-3.0, silences=[(2.0, 2.6)])
            fake_cuts = [{"time": 4.5, "score": 7.2}]

            with patch("production.video_understanding.mf.probe_video", return_value=fake_info), \
                 patch("production.video_understanding.ec.analyze_audio", return_value=fake_audio), \
                 patch("production.video_understanding.sc.detect_scene_changes", return_value=fake_cuts), \
                 patch("production.video_understanding.mf.transcribe_video") as whisper_mock:
                result = analyze_video(
                    ffmpeg="ffmpeg",
                    ffprobe="ffprobe",
                    source=source,
                    project_dir=root,
                    analysis_dir=analysis_dir,
                    transcripts_dir=transcripts_dir,
                    allow_transcribe=True,
                )

            whisper_mock.assert_not_called()
            self.assertEqual(result.analysis.transcript_source, "job_reused")
            self.assertEqual(result.analysis.fps, 30.0)
            self.assertEqual(result.analysis.video_codec, "h264")
            self.assertEqual(result.analysis.audio_codec, "aac")
            self.assertEqual(result.analysis.detected_cuts, fake_cuts)
            self.assertEqual(result.analysis.detected_silences, [[2.0, 2.6]])
            self.assertTrue((analysis_dir / "video_analysis.json").is_file())

    def test_enhance_clip_reuses_precomputed_analysis_without_reprobing_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "short.mp4"
            source.write_bytes(b"mp4")
            out_dir = root / "out"

            pre_info = {"duration": 3.0, "width": 1080, "height": 1920, "has_audio": False}
            pre_audio = ec.AudioAnalysis(has_audio=False, mean_volume_db=None, max_volume_db=None, silences=[])
            pre_cuts = [{"time": 1.5, "score": 5.0}]

            with patch("enhance_clip.require_tool", side_effect=["ffmpeg", "ffprobe"]), \
                 patch("enhance_clip.probe_video") as probe_mock, \
                 patch("enhance_clip.analyze_audio") as audio_mock, \
                 patch("enhance_clip.detect_scene_changes") as scd_mock, \
                 patch("enhance_clip.render_edit_segment", side_effect=lambda *a, **kw: a[4].write_bytes(b"seg")), \
                 patch("enhance_clip.concat_video_only", side_effect=lambda f, parts, out, w: out.write_bytes(b"vid")), \
                 patch("enhance_clip.mux_leveled_audio", side_effect=lambda f, v, s, out, **kw: out.write_bytes(b"x" * 12000)), \
                 patch("enhance_clip.verify_enhanced_output", return_value={"passed": True, "checks": {}, "output_metrics": {}}):
                ec.enhance_clip(
                    source,
                    output_dir=out_dir,
                    precomputed_video_info=pre_info,
                    precomputed_audio_info=pre_audio,
                    precomputed_cuts=pre_cuts,
                    precomputed_transcript=([], None),
                )

            probe_mock.assert_not_called()
            audio_mock.assert_not_called()
            scd_mock.assert_not_called()


@unittest.skipUnless(FFMPEG and FFPROBE, "FFmpeg/FFprobe required for integration tests")
class VideoUnderstandingIntegrationTests(unittest.TestCase):
    def _make_test_video(self, path: Path, duration: int = 16) -> None:
        subprocess.run([
            FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", f"testsrc2=size=640x360:rate=30:duration={duration}",
            "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=44100:duration={duration}",
            "-shortest", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", str(path),
        ], check=True)

    def test_automatic_and_manual_modes_produce_consistent_video_analysis_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            video = root / "demo.mp4"
            self._make_test_video(video, duration=16)

            vtt_path = root / "demo.vtt"
            vtt_path.write_text(
                "WEBVTT\n\n"
                "00:00.000 --> 00:06.000\n"
                "Why do most traders miss early memecoin volume?\n\n"
                "00:06.000 --> 00:13.000\n"
                "Because they ignore liquidity and wallet distribution.\n",
                encoding="utf-8",
            )

            with patch("production.video_understanding.mf.transcribe_video") as whisper_mock:
                auto_job = coord.run_job(
                    "automatic",
                    video,
                    project_dir=root,
                    transcript=vtt_path,
                    min_seconds=10.0,
                    max_seconds=20.0,
                    no_render=True,
                )
            whisper_mock.assert_not_called()

            manual_job = coord.run_job("manual", video, project_dir=root)

            auto_json = json.loads((auto_job.analysis_dir / "video_analysis.json").read_text(encoding="utf-8"))
            manual_json = json.loads((manual_job.analysis_dir / "video_analysis.json").read_text(encoding="utf-8"))

            self.assertEqual(set(auto_json.keys()), set(manual_json.keys()))
            for payload in (auto_json, manual_json):
                loaded = VideoAnalysis(**payload)
                self.assertAlmostEqual(loaded.fps or 0.0, 30.0, places=1)
                self.assertEqual(loaded.video_codec, "h264")
                self.assertEqual(loaded.audio_codec, "aac")
                self.assertTrue(loaded.has_audio)
                self.assertEqual(len(loaded.audio_streams), 1)
                self.assertIsNotNone(loaded.audio_mean_volume_db)
                self.assertIsNotNone(loaded.audio_max_volume_db)


if __name__ == "__main__":
    unittest.main(verbosity=2)
