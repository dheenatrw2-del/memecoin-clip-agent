from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import moment_finder as m


class CaptionEngineTests(unittest.TestCase):
    def test_ass_timestamp(self):
        self.assertEqual(m.ass_timestamp(65.25), "0:01:05.25")

    def test_currently_spoken_word_is_highlighted_dynamically(self):
        words = ["Check", "liquidity", "before", "you", "buy"]
        rendered, _ = m.make_dynamic_caption_text(words, active_index=1)
        self.assertIn(r"{\c&H0000D7FF&}liquidity", rendered)
        self.assertIn(r"{\c&H00FFFFFF&}Check", rendered)
        next_rendered, _ = m.make_dynamic_caption_text(words, active_index=4)
        self.assertIn(r"{\c&H0000D7FF&}buy", next_rendered)
        self.assertIn(r"{\c&H00FFFFFF&}liquidity", next_rendered)

    def test_existing_burned_subtitles_disable_new_caption_layer(self):
        self.assertFalse(m.should_burn_generated_captions(False, True))
        self.assertFalse(m.should_burn_generated_captions(True, False))
        self.assertTrue(m.should_burn_generated_captions(False, False))

    def test_ass_is_written_with_clip_relative_time(self):
        segments = [m.Segment(10.0, 12.0, "Most people enter memecoins too late.")]
        candidate = m.Candidate(1, 80, 9.0, 15.0, 6.0, 7, segments[0].text, ["test"])
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "caption.ass"
            count = m.write_clip_ass(segments, candidate, path)
            body = path.read_text(encoding="utf-8-sig")
            self.assertEqual(count, 6)
            self.assertIn("Dialogue: 0,0:00:01.00,", body)
            self.assertIn(r"\fad(100,0)", body)
            self.assertIn(r"\pos(540,1585)", body)
            self.assertIn(r"{\c&H0000D7FF&}Most", body)

    def test_default_subtitle_choice_is_safe_skip(self):
        with patch("builtins.input", return_value=""):
            self.assertTrue(m.prompt_caption_source())

    def test_no_visible_source_subtitles_allows_new_captions(self):
        with patch("builtins.input", return_value="2"):
            self.assertFalse(m.prompt_caption_source())

    def test_boundary_handles_add_lead_in_and_tail(self):
        candidate = m.Candidate(1, 80, 10.0, 40.0, 30.0, 100, "text", ["test"])
        adjusted = m.add_boundary_handles(candidate, 100.0)
        self.assertAlmostEqual(adjusted.start, 9.45)
        self.assertAlmostEqual(adjusted.end, 40.25)
        self.assertAlmostEqual(adjusted.duration, 30.8)

    def test_video_filter_contains_smooth_fades(self):
        graph = m.build_video_filter("black", duration=30.0)
        self.assertIn("fade=t=in:st=0:d=0.24", graph)
        self.assertIn("fade=t=out:st=29.760:d=0.24", graph)

    def test_word_segments_are_grouped_and_active_word_changes(self):
        words = [
            m.Segment(1.00, 1.20, "Most"),
            m.Segment(1.20, 1.55, "people"),
            m.Segment(1.55, 1.90, "enter"),
            m.Segment(1.90, 2.35, "memecoins"),
            m.Segment(2.35, 2.55, "late."),
        ]
        candidate = m.Candidate(1, 80, 0.5, 3.0, 2.5, 5, "Most people enter memecoins late.", ["test"])
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "dynamic.ass"
            count = m.write_clip_ass(words, candidate, path)
            body = path.read_text(encoding="utf-8-sig")
        self.assertEqual(count, 5)
        self.assertGreaterEqual(body.count("Dialogue: 0,"), 5)
        self.assertIn(r"{\c&H0000D7FF&}Most", body)
        self.assertIn(r"{\c&H0000D7FF&}people", body)
        self.assertIn(r"{\c&H0000D7FF&}memecoins", body)

    def test_phrase_level_source_is_split_with_estimated_word_times(self):
        words, estimated = m.normalize_word_segments([m.Segment(1.0, 3.0, "Check liquidity before buying.")])
        self.assertTrue(estimated)
        self.assertGreaterEqual(len(words), 4)
        self.assertTrue(words[-1].text.endswith("."))

    def test_whisper_transcription_requests_word_timestamps(self):
        command = m.build_whisper_command(Path("whisper-cli.exe"), Path("model.bin"), Path("audio.wav"), Path("transcript"))
        self.assertIn("-ml", command)
        self.assertIn("1", command)

    def test_boundary_handles_snap_to_sentence_without_pulling_previous_word(self):
        segments = [
            m.Segment(0.0, 0.5, "earlier"),
            m.Segment(0.5, 1.0, "sentence."),
            m.Segment(1.3, 1.8, "Why"),
            m.Segment(1.8, 2.3, "liquidity"),
            m.Segment(2.3, 2.9, "matters"),
            m.Segment(2.9, 3.4, "here."),
            m.Segment(3.8, 4.3, "Next"),
        ]
        # Candidate starts on "liquidity" (mid-sentence) and ends on "matters" (mid-sentence)
        candidate = m.Candidate(1, 80, 1.8, 2.9, 1.1, 2, "liquidity matters", ["test"])
        adjusted = m.add_boundary_handles(candidate, 10.0, segments=segments)
        self.assertAlmostEqual(adjusted.start, 1.3)
        self.assertAlmostEqual(adjusted.end, 3.4)

    def test_boundary_handles_already_sentence_aligned_adds_gentle_breath(self):
        segments = [
            m.Segment(0.0, 1.0, "Done."),
            m.Segment(1.4, 2.0, "How"),
            m.Segment(2.0, 2.5, "it"),
            m.Segment(2.5, 3.0, "works."),
            m.Segment(3.5, 4.0, "Later"),
        ]
        candidate = m.Candidate(1, 80, 1.4, 3.0, 1.6, 3, "How it works.", ["test"])
        adjusted = m.add_boundary_handles(candidate, 10.0, segments=segments)
        self.assertGreater(adjusted.start, 1.0)
        self.assertLessEqual(adjusted.start, 1.4)
        self.assertGreaterEqual(adjusted.end, 3.0)
        self.assertLess(adjusted.end, 3.5)

    def test_build_candidates_prefers_natural_sentence_starts(self):
        segments = [
            m.Segment(0.0, 2.0, "random middle words"),
            m.Segment(2.0, 4.0, "before the real point."),
            m.Segment(4.2, 8.0, "Why do most memecoin traders lose money early?"),
            m.Segment(8.0, 14.0, "Because they ignore liquidity and wallet distribution."),
            m.Segment(14.0, 21.0, "Always check top holders before entering any position."),
            m.Segment(21.0, 27.0, "That single habit saves your capital."),
        ]
        chosen = m.build_candidates(segments, min_seconds=20.0, max_seconds=30.0, max_clips=1)
        self.assertEqual(len(chosen), 1)
        self.assertTrue(chosen[0].text.startswith("Why do most"))

    def test_audio_filter_includes_polish_and_fades(self):
        polished = m.build_audio_filter(30.0, normalize_audio=True)
        self.assertIn("highpass=f=80", polished)
        self.assertIn("acompressor=", polished)
        self.assertIn("loudnorm=I=-14", polished)
        self.assertIn("afade=t=in", polished)
        self.assertIn("afade=t=out", polished)

        raw = m.build_audio_filter(30.0, normalize_audio=False)
        self.assertNotIn("loudnorm", raw)
        self.assertIn("afade=t=in", raw)


if __name__ == "__main__":
    unittest.main(verbosity=2)
