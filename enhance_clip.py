from __future__ import annotations

"""Autonomous 'Enhance Existing Clip' workflow.

Accepts an already-clipped short MP4, analyzes its video/scenes/audio,
preserves any existing visible subtitles (never adds duplicate captions),
creates a deterministic Python editing plan, renders a polished MP4 with
low-RAM FFmpeg passes, and runs automated technical quality checks.
"""

import argparse
import json
import re
import shutil
import subprocess
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from moment_finder import probe_video, require_tool
from render_scene_composition import (
    _alpha_fade_filter,
    _input_asset_args,
    _position_xy,
    _smooth_zoom_filter,
    build_audio_polish_filter,
    concat_video_only,
)
from review_existing_clips import load_optional_transcript
from scene_composer import (
    build_scene_intervals,
    detect_scene_changes,
    load_approved_assets,
    match_supporting_assets,
    suggest_visual_treatment,
)

TARGET_WIDTH = 1080
TARGET_HEIGHT = 1920


@dataclass
class AudioAnalysis:
    has_audio: bool
    mean_volume_db: float | None
    max_volume_db: float | None
    silences: list[tuple[float, float]]


@dataclass
class EditSegment:
    segment_index: int
    start: float
    end: float
    duration: float
    framing_mode: str
    zoom_style: str
    render_mode: str
    asset_filename: str | None
    asset_path: str | None
    asset_position: str
    visual_cue: str
    transcript_excerpt: str
    reason: str


def analyze_audio(ffmpeg: str, video_path: Path, has_audio: bool) -> AudioAnalysis:
    """Measure clip loudness and silence intervals using FFmpeg."""
    if not has_audio:
        return AudioAnalysis(has_audio=False, mean_volume_db=None, max_volume_db=None, silences=[])

    cmd = [
        ffmpeg, "-hide_banner", "-i", str(video_path),
        "-vn", "-af", "volumedetect,silencedetect=noise=-35dB:d=0.45",
        "-f", "null", "-",
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    stderr = result.stderr or ""

    mean_match = re.search(r"mean_volume:\s*(-?[0-9]+(?:\.[0-9]+)?)\s*dB", stderr)
    max_match = re.search(r"max_volume:\s*(-?[0-9]+(?:\.[0-9]+)?)\s*dB", stderr)
    mean_db = float(mean_match.group(1)) if mean_match else None
    max_db = float(max_match.group(1)) if max_match else None

    silences: list[tuple[float, float]] = []
    pending_start: float | None = None
    for line in stderr.splitlines():
        start_m = re.search(r"silence_start:\s*([0-9]+(?:\.[0-9]+)?)", line)
        if start_m:
            pending_start = float(start_m.group(1))
            continue
        end_m = re.search(r"silence_end:\s*([0-9]+(?:\.[0-9]+)?)", line)
        if end_m and pending_start is not None:
            silences.append((pending_start, float(end_m.group(1))))
            pending_start = None

    return AudioAnalysis(
        has_audio=True,
        mean_volume_db=mean_db,
        max_volume_db=max_db,
        silences=silences,
    )


def _subdivide_long_interval(
    start: float,
    end: float,
    silences: list[tuple[float, float]],
    max_beat_seconds: float = 5.0,
    min_beat_seconds: float = 2.0,
) -> list[tuple[float, float]]:
    """Split long static intervals into gentle pacing beats near natural pauses."""
    duration = end - start
    if duration <= max_beat_seconds:
        return [(round(start, 3), round(end, 3))]

    midpoints = [
        (s_start + s_end) / 2.0
        for s_start, s_end in silences
        if start + min_beat_seconds <= (s_start + s_end) / 2.0 <= end - min_beat_seconds
    ]

    cuts = [start]
    cursor = start
    while end - cursor > max_beat_seconds:
        target = cursor + max_beat_seconds * 0.8
        candidates = [m for m in midpoints if cursor + min_beat_seconds <= m <= end - min_beat_seconds]
        if candidates:
            split_at = min(candidates, key=lambda m: abs(m - target))
        else:
            split_at = min(end - min_beat_seconds, cursor + max_beat_seconds * 0.85)
        if split_at <= cursor + 0.5:
            break
        cuts.append(split_at)
        cursor = split_at
    cuts.append(end)

    return [
        (round(cuts[i], 3), round(cuts[i + 1], 3))
        for i in range(len(cuts) - 1)
        if cuts[i + 1] - cuts[i] >= 0.4
    ]


def _overlap_text(segments: list[Any], start: float, end: float) -> str:
    parts = [
        str(seg.text).strip()
        for seg in segments
        if float(seg.start) < end and float(seg.end) > start and str(seg.text).strip()
    ]
    return " ".join(parts).strip()


def _target_dimensions(width: int, height: int, framing_preference: str) -> tuple[int, int, str]:
    """Preserve native vertical dimensions; convert non-vertical inputs to 1080x1920."""
    is_vertical = height > width and width > 0
    if framing_preference == "auto":
        if is_vertical:
            even_w = width - (width % 2)
            even_h = height - (height % 2)
            return even_w, even_h, "native_vertical"
        return TARGET_WIDTH, TARGET_HEIGHT, "blur_backdrop"
    if framing_preference == "native_vertical" and is_vertical:
        return width - (width % 2), height - (height % 2), "native_vertical"
    return TARGET_WIDTH, TARGET_HEIGHT, framing_preference


def build_editing_plan(
    video_path: Path,
    video_info: dict[str, Any],
    audio_info: AudioAnalysis,
    cuts: list[dict[str, float]],
    transcript_segments: list[Any],
    approved_assets: list[dict[str, str]],
    framing_preference: str = "auto",
) -> dict[str, Any]:
    """Create a deterministic editing plan preserving existing subtitles."""
    duration = float(video_info["duration"])
    width = int(video_info["width"])
    height = int(video_info["height"])

    target_w, target_h, framing_mode = _target_dimensions(width, height, framing_preference)

    raw_intervals = build_scene_intervals(0.0, duration, cuts, min_scene_seconds=1.0)
    beat_intervals: list[tuple[float, float]] = []
    for interval in raw_intervals:
        beat_intervals.extend(
            _subdivide_long_interval(interval["start"], interval["end"], audio_info.silences)
        )

    segments_plan: list[EditSegment] = []
    used_assets: set[str] = set()

    for idx, (seg_start, seg_end) in enumerate(beat_intervals, start=1):
        seg_dur = round(seg_end - seg_start, 3)
        excerpt = _overlap_text(transcript_segments, seg_start, seg_end)
        cue_info = suggest_visual_treatment(excerpt) if excerpt else {"cue": "speaker_or_original_scene"}
        matches = match_supporting_assets(excerpt, approved_assets) if excerpt else []

        render_mode = "keep_source"
        asset_filename: str | None = None
        asset_path: str | None = None
        asset_position = "top_right"
        reason = "Preserves original footage with clean vertical framing."

        # Insert B-roll/PIP only when an explicitly approved, keyword-matched asset exists.
        chosen_match = next((m for m in matches if m["filename"] not in used_assets), None)
        if chosen_match and seg_dur >= 2.0:
            asset_record = next((a for a in approved_assets if a["filename"] == chosen_match["filename"]), None)
            if asset_record:
                asset_filename = asset_record["filename"]
                asset_path = asset_record["path"]
                used_assets.add(asset_filename)
                if asset_record.get("role") == "supporting_broll" or seg_dur >= 4.0:
                    render_mode = "broll_with_speaker_inset"
                    reason = f"Approved B-roll matched transcript tags: {', '.join(chosen_match['matched_tags'])}."
                else:
                    render_mode = "asset_overlay"
                    reason = f"Approved visual overlay matched transcript tags: {', '.join(chosen_match['matched_tags'])}."

        # Alternate subtle push-in zooms on steady talking-head segments for retention.
        if render_mode == "broll_with_speaker_inset":
            zoom_style = "broll_push_in"
        elif idx % 2 == 1 and seg_dur >= 1.8:
            zoom_style = "gentle_push_in"
        else:
            zoom_style = "steady"

        segments_plan.append(
            EditSegment(
                segment_index=idx,
                start=seg_start,
                end=seg_end,
                duration=seg_dur,
                framing_mode=framing_mode,
                zoom_style=zoom_style,
                render_mode=render_mode,
                asset_filename=asset_filename,
                asset_path=asset_path,
                asset_position=asset_position,
                visual_cue=cue_info["cue"],
                transcript_excerpt=excerpt,
                reason=reason,
            )
        )

    return {
        "workflow": "enhance_existing_clip",
        "created": datetime.now().astimezone().isoformat(timespec="seconds"),
        "source_video": str(video_path.resolve()),
        "source_info": {
            "duration_seconds": round(duration, 3),
            "width": width,
            "height": height,
            "target_width": target_w,
            "target_height": target_h,
            "has_audio": bool(video_info["has_audio"]),
            "audio_mean_volume_db": audio_info.mean_volume_db,
            "audio_max_volume_db": audio_info.max_volume_db,
            "detected_cuts": len(cuts),
            "detected_silences": len(audio_info.silences),
        },
        "subtitle_policy": {
            "preserve_existing_visible_subtitles": True,
            "add_new_captions": False,
            "reason": "Avoids adding duplicate captions over existing short-clip subtitles.",
        },
        "audio_policy": {
            "leveling_enabled": bool(video_info["has_audio"]),
            "target_lufs": -14,
            "fade_in_seconds": 0.12,
            "fade_out_seconds": 0.24,
        },
        "segments": [asdict(item) for item in segments_plan],
    }


def _framing_filter(framing_mode: str, target_w: int = TARGET_WIDTH, target_h: int = TARGET_HEIGHT) -> str:
    if framing_mode == "native_vertical":
        return f"scale={target_w}:{target_h}:force_original_aspect_ratio=decrease:flags=lanczos,pad={target_w}:{target_h}:(ow-iw)/2:(oh-ih)/2:color=black,fps=30,setsar=1"
    if framing_mode == "black":
        return f"scale={target_w}:{target_h}:force_original_aspect_ratio=decrease:flags=lanczos,pad={target_w}:{target_h}:(ow-iw)/2:(oh-ih)/2:color=black,fps=30,setsar=1"
    return (
        "split=2[bgsrc][fgsrc];"
        f"[bgsrc]scale=360:640:force_original_aspect_ratio=increase:flags=bilinear,crop=360:640,boxblur=16:4,scale={target_w}:{target_h}:flags=bilinear[bg];"
        f"[fgsrc]scale={target_w}:{target_h}:force_original_aspect_ratio=decrease:flags=lanczos[fg];"
        "[bg][fg]overlay=(W-w)/2:(H-h)/2,fps=30,setsar=1"
    )


def render_edit_segment(
    ffmpeg: str,
    source: Path,
    segment: dict[str, Any],
    total_segments: int,
    destination: Path,
    target_w: int = TARGET_WIDTH,
    target_h: int = TARGET_HEIGHT,
) -> None:
    start = float(segment["start"])
    duration = float(segment["duration"])
    index = int(segment["segment_index"])
    framing = str(segment["framing_mode"])
    zoom_style = str(segment["zoom_style"])
    render_mode = str(segment["render_mode"])

    common = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{start:.3f}", "-i", str(source)]
    edge_fades: list[str] = []
    if index == 1 and duration > 0.6:
        edge_fades.append("fade=t=in:st=0:d=0.18")
    if index == total_segments and duration > 0.6:
        edge_fades.append(f"fade=t=out:st={max(0.0, duration - 0.24):.3f}:d=0.24")
    edge_fade_chain = ("," + ",".join(edge_fades)) if edge_fades else ""

    if render_mode == "keep_source":
        if framing == "native_vertical" and zoom_style != "gentle_push_in":
            base_graph = "fps=30,setsar=1"
        else:
            base_graph = _framing_filter(framing, target_w, target_h)
        zoom_chain = ""
        if zoom_style == "gentle_push_in" and duration >= 1.2:
            zoom_chain = "," + _smooth_zoom_filter(duration, zoom_amount=0.045, width=target_w, height=target_h)
        filter_complex = f"[0:v]trim=duration={duration:.3f},setpts=PTS-STARTPTS,{base_graph}{zoom_chain}{edge_fade_chain},format=yuv420p[v]"
        cmd = common + [
            "-filter_complex", filter_complex, "-map", "[v]", "-an",
            "-t", f"{duration:.3f}", "-c:v", "libx264", "-preset", "medium", "-crf", "18",
            "-threads", "2", "-movflags", "+faststart", str(destination),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if res.returncode != 0:
            raise RuntimeError(f"FFmpeg failed on segment {index}:\n{res.stderr[-1500:]}")
        return

    asset_path = Path(str(segment["asset_path"]))
    asset_args = _input_asset_args(asset_path, duration)
    alpha_fade = _alpha_fade_filter(duration)

    if render_mode == "asset_overlay":
        x_expr, y_expr = _position_xy(str(segment.get("asset_position") or "top_right"))
        base_graph = _framing_filter(framing, target_w, target_h)
        filter_complex = (
            f"[0:v]trim=duration={duration:.3f},setpts=PTS-STARTPTS,{base_graph},format=yuv420p[base];"
            f"[1:v]trim=duration={duration:.3f},setpts=PTS-STARTPTS,"
            "scale=420:500:force_original_aspect_ratio=decrease:flags=lanczos,"
            "pad=420:500:(ow-iw)/2:(oh-ih)/2:color=black@0.25,"
            "drawbox=x=0:y=0:w=iw-1:h=ih-1:color=white@0.92:t=3,"
            f"{alpha_fade},colorchannelmixer=aa=0.98[asset];"
            f"[base][asset]overlay=x='{x_expr}':y='{y_expr}':shortest=1{edge_fade_chain},format=yuv420p[v]"
        )
    elif render_mode == "broll_with_speaker_inset":
        broll_zoom = _smooth_zoom_filter(duration, zoom_amount=0.06, width=target_w, height=target_h)
        filter_complex = (
            f"[1:v]trim=duration={duration:.3f},setpts=PTS-STARTPTS,"
            f"scale={target_w}:{target_h}:force_original_aspect_ratio=increase:flags=lanczos,crop={target_w}:{target_h},"
            f"fps=30,setsar=1,{broll_zoom},eq=brightness=-0.12:saturation=0.90[bg];"
            f"[0:v]trim=duration={duration:.3f},setpts=PTS-STARTPTS,"
            "scale=420:746:force_original_aspect_ratio=decrease:flags=lanczos,"
            "pad=420:746:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,"
            "drawbox=x=0:y=0:w=iw-1:h=ih-1:color=white@0.88:t=3,"
            f"{alpha_fade}[spk];"
            f"[bg][spk]overlay=x=W-w-52:y=H-h-240:shortest=1{edge_fade_chain},format=yuv420p[v]"
        )
    else:
        raise ValueError(f"Unsupported render_mode: {render_mode}")

    cmd = common + asset_args + [
        "-filter_complex", filter_complex, "-map", "[v]", "-an",
        "-t", f"{duration:.3f}", "-c:v", "libx264", "-preset", "medium", "-crf", "18",
        "-threads", "2", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(destination),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if res.returncode != 0:
        raise RuntimeError(f"FFmpeg failed on segment {index}:\n{res.stderr[-1500:]}")


def mux_leveled_audio(
    ffmpeg: str,
    video_only: Path,
    original: Path,
    destination: Path,
    duration: float,
    has_audio: bool,
) -> bool:
    if not has_audio:
        shutil.copy2(video_only, destination)
        return False

    audio_filters = [build_audio_polish_filter()]
    if duration > 0.6:
        fade_out_start = max(0.0, duration - 0.24)
        audio_filters.append("afade=t=in:st=0:d=0.12")
        audio_filters.append(f"afade=t=out:st={fade_out_start:.3f}:d=0.24")

    cmd = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(video_only), "-i", str(original),
        "-map", "0:v:0", "-map", "1:a:0?",
        "-c:v", "copy", "-af", ",".join(audio_filters),
        "-c:a", "aac", "-b:a", "160k", "-shortest", "-movflags", "+faststart",
        str(destination),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if res.returncode != 0:
        raise RuntimeError(f"Could not mux leveled audio:\n{res.stderr[-1500:]}")
    return True


def verify_enhanced_output(
    ffmpeg: str,
    ffprobe: str,
    output_path: Path,
    expected_duration: float,
    expected_audio: bool,
    expected_width: int = TARGET_WIDTH,
    expected_height: int = TARGET_HEIGHT,
) -> dict[str, Any]:
    """Run technical quality checks on the rendered MP4."""
    if not output_path.is_file() or output_path.stat().st_size < 10_000:
        raise RuntimeError(f"Enhanced output is missing or unexpectedly small: {output_path}")

    info = probe_video(ffprobe, output_path)
    out_audio = analyze_audio(ffmpeg, output_path, has_audio=bool(info["has_audio"]))
    duration_diff = abs(float(info["duration"]) - expected_duration)

    checks = {
        "file_exists_and_nonempty": True,
        "vertical_resolution_valid": (info["width"], info["height"]) == (expected_width, expected_height),
        "duration_matches_source": duration_diff <= 0.6,
        "audio_presence_matches_source": bool(info["has_audio"]) == expected_audio,
        "no_duplicate_subtitle_streams": len(info.get("subtitle_streams", [])) == 0,
        "audio_level_healthy": (
            True if not expected_audio
            else (out_audio.mean_volume_db is not None and -24.0 <= out_audio.mean_volume_db <= -9.0)
        ),
    }

    return {
        "passed": all(checks.values()),
        "checks": checks,
        "output_metrics": {
            "path": str(output_path),
            "size_bytes": output_path.stat().st_size,
            "width": info["width"],
            "height": info["height"],
            "duration_seconds": round(float(info["duration"]), 3),
            "duration_diff_seconds": round(duration_diff, 3),
            "has_audio": bool(info["has_audio"]),
            "audio_mean_volume_db": out_audio.mean_volume_db,
            "audio_max_volume_db": out_audio.max_volume_db,
        },
    }


def enhance_clip(
    input_path: Path,
    output_dir: Path | None = None,
    framing: str = "auto",
    scene_threshold: float = 4.0,
    precomputed_video_info: dict[str, Any] | None = None,
    precomputed_audio_info: AudioAnalysis | None = None,
    precomputed_cuts: list[dict[str, float]] | None = None,
    precomputed_transcript: tuple[list[Any], Path | None] | None = None,
) -> dict[str, Path]:
    ffmpeg = require_tool("ffmpeg")
    ffprobe = require_tool("ffprobe")
    source = input_path.expanduser().resolve()
    if not source.is_file() or source.suffix.lower() != ".mp4":
        raise FileNotFoundError(f"Input must be an existing .mp4 file: {source}")

    project_dir = Path(__file__).resolve().parent
    out_dir = (output_dir.expanduser().resolve() if output_dir else source.parent / "enhanced" / source.stem)
    work_dir = out_dir / "_work"
    if work_dir.exists():
        shutil.rmtree(work_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)

    print("\nMEMECOIN CLIPPING AGENT — ENHANCE EXISTING CLIP")
    print(f"Input: {source.name}")

    video_info = precomputed_video_info if precomputed_video_info is not None else probe_video(ffprobe, source)
    if float(video_info["duration"]) <= 0:
        raise RuntimeError("Could not read a valid video duration.")

    print("[1/5] Analyzing audio loudness & pauses...")
    audio_info = (
        precomputed_audio_info
        if precomputed_audio_info is not None
        else analyze_audio(ffmpeg, source, has_audio=bool(video_info["has_audio"]))
    )

    print("[2/5] Detecting scene cuts...")
    cuts = (
        list(precomputed_cuts)
        if precomputed_cuts is not None
        else detect_scene_changes(ffmpeg, source, work_dir, threshold=scene_threshold)
    )
    transcript_segments, srt_path = (
        precomputed_transcript
        if precomputed_transcript is not None
        else load_optional_transcript(source)
    )
    approved_assets = load_approved_assets(project_dir)

    print("[3/5] Building editing plan (preserving existing subtitles)...")
    plan = build_editing_plan(
        source, video_info, audio_info, cuts, transcript_segments, approved_assets, framing_preference=framing,
    )
    plan_path = out_dir / "editing_plan.json"
    plan_path.write_text(json.dumps(plan, indent=2, ensure_ascii=False), encoding="utf-8")

    print(f"[4/5] Rendering {len(plan['segments'])} segment(s)...")
    parts: list[Path] = []
    total = len(plan["segments"])
    target_w = int(plan["source_info"]["target_width"])
    target_h = int(plan["source_info"]["target_height"])
    for segment in plan["segments"]:
        part_path = work_dir / f"seg_{segment['segment_index']:03d}.mp4"
        print(
            f"  Segment {segment['segment_index']}/{total}: "
            f"{segment['render_mode']} | {segment['zoom_style']} ({segment['duration']:.1f}s)"
        )
        render_edit_segment(ffmpeg, source, segment, total, part_path, target_w=target_w, target_h=target_h)
        parts.append(part_path)

    video_only = work_dir / "enhanced_video_only.mp4"
    if len(parts) == 1:
        shutil.copy2(parts[0], video_only)
    else:
        concat_video_only(ffmpeg, parts, video_only, work_dir)

    enhanced_path = out_dir / f"{source.stem}_enhanced.mp4"
    mux_leveled_audio(
        ffmpeg, video_only, source, enhanced_path,
        duration=float(video_info["duration"]), has_audio=bool(video_info["has_audio"]),
    )

    print("[5/5] Running technical quality checks...")
    qa = verify_enhanced_output(
        ffmpeg, ffprobe, enhanced_path,
        expected_duration=float(video_info["duration"]),
        expected_audio=bool(video_info["has_audio"]),
        expected_width=target_w,
        expected_height=target_h,
    )
    qa_path = out_dir / "quality_report.json"
    qa_path.write_text(json.dumps(qa, indent=2), encoding="utf-8")

    shutil.rmtree(work_dir, ignore_errors=True)

    if not qa["passed"]:
        raise RuntimeError(f"Output failed technical quality checks: {qa['checks']}")

    print(f"\nSUCCESS — Enhanced clip ready: {enhanced_path}")
    print(f"Editing plan:   {plan_path}")
    print(f"Quality report: {qa_path}")
    if srt_path:
        print(f"Transcript alignment: used {srt_path.name} (existing subtitles preserved; no duplicate layer added)")
    return {"video": enhanced_path, "plan": plan_path, "report": qa_path}


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Autonomously enhance an already-clipped short MP4 while preserving existing subtitles."
    )
    parser.add_argument("--input", help="Path to the short MP4 clip to enhance")
    parser.add_argument("--output-dir", help="Optional separate output directory")
    parser.add_argument("--framing", choices=["auto", "blur_backdrop", "native_vertical", "black"], default="auto")
    parser.add_argument("--scene-threshold", type=float, default=4.0)
    args = parser.parse_args()

    raw = args.input or input("Paste the path to your existing short MP4 clip, then press Enter: ").strip().strip('"').strip("'")
    if not raw:
        print("No input MP4 path provided.")
        return 1

    try:
        out_dir = Path(args.output_dir) if args.output_dir else None
        enhance_clip(Path(raw), output_dir=out_dir, framing=args.framing, scene_threshold=args.scene_threshold)
        return 0
    except (OSError, ValueError, RuntimeError, FileNotFoundError) as exc:
        print(f"\nERROR: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
