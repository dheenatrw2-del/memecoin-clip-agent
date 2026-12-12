import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from review_existing_clips import discover_mp4_inputs, make_whole_clip_candidate, load_optional_transcript
from moment_finder import Segment


class ExistingClipReviewTests(unittest.TestCase):
    def test_discover_single_mp4(self):
        with tempfile.TemporaryDirectory() as tmp:
            clip = Path(tmp) / "clip_01.mp4"
            clip.write_bytes(b"x")
            self.assertEqual(discover_mp4_inputs(clip), [clip])

    def test_discover_folder_mp4s_only_top_level(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "clip_01.mp4").write_bytes(b"x")
            (root / "clip_02.MP4").write_bytes(b"x")
            (root / "notes.txt").write_text("x")
            nested = root / "nested"
            nested.mkdir()
            (nested / "clip_03.mp4").write_bytes(b"x")
            self.assertEqual([p.name for p in discover_mp4_inputs(root)], ["clip_01.mp4", "clip_02.MP4"])

    def test_no_srt_is_allowed(self):
        with tempfile.TemporaryDirectory() as tmp:
            clip = Path(tmp) / "clip.mp4"
            clip.write_bytes(b"x")
            segments, srt = load_optional_transcript(clip)
            self.assertEqual(segments, [])
            self.assertIsNone(srt)

    def test_load_matching_srt(self):
        with tempfile.TemporaryDirectory() as tmp:
            clip = Path(tmp) / "clip.mp4"
            clip.write_bytes(b"x")
            clip.with_suffix(".srt").write_text(
                "1\n00:00:00,000 --> 00:00:01,000\nHello world\n", encoding="utf-8"
            )
            segments, srt = load_optional_transcript(clip)
            self.assertEqual(len(segments), 1)
            self.assertEqual(segments[0].text, "Hello world")
            self.assertEqual(srt.name, "clip.srt")

    def test_whole_clip_candidate_spans_entire_clip(self):
        segments = [Segment(0, 1, "Hello world"), Segment(1, 2, "from crypto")]
        candidate = make_whole_clip_candidate(1, 35.5, segments)
        self.assertEqual(candidate.start, 0.0)
        self.assertEqual(candidate.end, 35.5)
        self.assertEqual(candidate.duration, 35.5)
        self.assertEqual(candidate.text, "Hello world from crypto")
        self.assertIn("no new moment selection", candidate.reasons[0].lower())


if __name__ == "__main__":
    unittest.main()
