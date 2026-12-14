from __future__ import annotations

"""Review clips already rendered by V1.3.x; do not rerun moment selection."""

import argparse
import sys
from pathlib import Path
from types import SimpleNamespace

from moment_finder import parse_srt, parse_subtitles, probe_video, require_tool
from scene_composer import write_scene_composition_plan


def discover_mp4_inputs(path: Path) -> list[Path]:
    """Return a single MP4 or MP4 files directly inside a selected folder."""
    if path.is_file():
        return [path] if path.suffix.lower() == ".mp4" else []
    if path.is_dir():
        return sorted(
            item for item in path.iterdir()
            if item.is_file() and item.suffix.lower() == ".mp4"
        )
    return []


def load_optional_transcript(video_path: Path):
    """Load SRT or WebVTT sidecar when available; scene detection can run without it."""
    for ext in (".srt", ".vtt"):
        sub_path = video_path.with_suffix(ext)
        if sub_path.is_file():
            try:
                return parse_subtitles(sub_path), sub_path
            except (OSError, RuntimeError, ValueError) as exc:
                print(f"  WARNING: Could not read sidecar {sub_path.name}: {exc}")
                return [], sub_path
    return [], None


def make_whole_clip_candidate(rank: int, duration: float, segments: list) -> SimpleNamespace:
    text = " ".join(str(item.text).strip() for item in segments if str(item.text).strip())
    return SimpleNamespace(
        rank=rank,
        score=0,
        start=0.0,
        end=duration,
        duration=duration,
        word_count=len(text.split()),
        text=text,
        reasons=["Existing V1.3.x rendered clip; no new moment selection performed."],
    )


def review_clip(ffmpeg: str, ffprobe: str, video_path: Path, project_dir: Path, threshold: float) -> Path:
    info = probe_video(ffprobe, video_path)
    duration = float(info["duration"])
    if duration <= 0:
        raise RuntimeError(f"Could not determine a valid duration for {video_path.name}.")

    segments, srt_path = load_optional_transcript(video_path)
    output_dir = video_path.parent / "scene_reviews" / video_path.stem
    output_dir.mkdir(parents=True, exist_ok=True)

    candidate = make_whole_clip_candidate(1, duration, segments)
    print(f"\nReviewing existing rendered clip: {video_path.name}")
    print(f"  Duration: {duration:.1f}s | Resolution: {info['width']}x{info['height']}")
    print("  Moment selection: SKIPPED (using the clip already rendered by V1.3.x)")
    if srt_path:
        print(f"  Transcript: loaded from {srt_path.name} ({len(segments)} timed entries)")
    else:
        print("  Transcript: no matching .srt sidecar found; scene detection will work, but scene text alignment will be empty.")

    results = write_scene_composition_plan(
        ffmpeg=ffmpeg,
        source_video=video_path,
        output_dir=output_dir,
        candidates=[candidate],
        transcript_segments=segments,
        project_dir=project_dir,
        threshold=threshold,
    )
    print("  Scene storyboard:", results["storyboard"])
    print("  Review CSV:      ", results["csv"])
    print("  Edit plan JSON:  ", results["json"])
    return results["storyboard"]


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Create a scene storyboard from already-rendered V1.3.x clips without re-running clip selection."
    )
    parser.add_argument("--input", help="Path to one existing rendered MP4 or a folder containing rendered MP4 clips")
    parser.add_argument("--threshold", type=float, default=4.0, help="FFmpeg scene-change threshold (default: 4.0)")
    args = parser.parse_args()

    raw = args.input or input(
        "Paste the path to your EXISTING rendered clip MP4 or its output folder, then press Enter: "
    ).strip().strip('"').strip("'")
    if not raw:
        print("No input path provided.")
        return 1

    input_path = Path(raw).expanduser().resolve()
    videos = discover_mp4_inputs(input_path)
    if not videos:
        print("No MP4 files found. Choose a rendered .mp4 file or the folder that contains your V1.3.x rendered clips.")
        return 1

    project_dir = Path(__file__).resolve().parent
    try:
        ffmpeg = require_tool("ffmpeg")
        ffprobe = require_tool("ffprobe")
        print("MEMECOIN CLIPPING AGENT V1.4.1 — REVIEW EXISTING CLIPS")
        print(f"Found {len(videos)} existing MP4 clip(s).")
        print("This workflow does NOT transcribe the full source, search for new moments, or render new candidate clips.")

        storyboards: list[Path] = []
        for video_path in videos:
            try:
                storyboards.append(review_clip(ffmpeg, ffprobe, video_path, project_dir, args.threshold))
            except (RuntimeError, OSError, ValueError) as exc:
                print(f"  ERROR reviewing {video_path.name}: {exc}")

        if not storyboards:
            print("\nNo scene storyboards were created. Check FFmpeg's scdet support and the input files.")
            return 1

        print("\nSUCCESS — existing clips have been reviewed. No new clips were rendered.")
        print("Open each scene_storyboard.html in Chrome or Edge.")
        return 0
    except (RuntimeError, OSError) as exc:
        print(f"\nERROR: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
