from __future__ import annotations

"""Render a human-approved V1.4 scene composition plan.

This is a deterministic, local renderer. It does not claim to understand the
meaning of supplied visuals. Supporting assets must be manually approved in
both the scene CSV and assets/asset_manifest.csv before they are rendered.
"""

import argparse
import csv
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

SUPPORTED_ASSET_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".mp4", ".mov", ".m4v"}
RENDER_MODES = {"keep_source", "asset_overlay", "broll_with_speaker_inset"}
POSITIONS = {"top_right", "top_left", "bottom_right", "bottom_left"}
RENDER_COLUMNS = {"render_mode", "asset_filename", "asset_position", "human_approved"}


class PreparationRequired(RuntimeError):
    """Raised when a legacy V1.4.1 CSV has just been upgraded for manual edits."""


def find_tool(name: str) -> str:
    tool = shutil.which(name)
    if not tool:
        raise RuntimeError(f"{name} was not found on PATH. Install FFmpeg and reopen Command Prompt.")
    return tool


def run(command: list[str]) -> None:
    result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "Unknown FFmpeg error").strip()[-3000:]
        raise RuntimeError(f"Command failed (exit {result.returncode}):\n{detail}")


def ffmpeg_path(path: Path) -> str:
    value = str(path.resolve()).replace("\\", "/")
    return value.replace(":", r"\:").replace("'", r"\'")


def read_approved_assets(project_dir: Path) -> dict[str, Path]:
    assets_dir = project_dir / "assets"
    manifest = assets_dir / "asset_manifest.csv"
    approved: dict[str, Path] = {}
    if not manifest.exists():
        return approved
    with manifest.open("r", encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            filename = (row.get("filename") or "").strip()
            status = (row.get("approved") or "").strip().lower()
            if not filename or status not in {"yes", "true", "1", "approved"}:
                continue
            candidate = (assets_dir / filename).resolve()
            if assets_dir.resolve() not in candidate.parents:
                continue
            if candidate.is_file() and candidate.suffix.lower() in SUPPORTED_ASSET_EXTENSIONS:
                approved[filename] = candidate
    return approved


def ensure_render_columns(csv_path: Path) -> list[dict[str, str]]:
    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        fieldnames = list(reader.fieldnames or [])
        rows = list(reader)
    additions = {
        "render_mode": "keep_source",
        "asset_filename": "",
        "asset_position": "top_right",
        "human_approved": "no",
    }
    for name in additions:
        if name not in fieldnames:
            fieldnames.append(name)
    for row in rows:
        for name, default in additions.items():
            if not (row.get(name) or "").strip():
                row[name] = default
    # Re-save the CSV so the user can edit the new columns in Excel or Notepad.
    with csv_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    return rows


def parse_bool(value: str) -> bool:
    return (value or "").strip().lower() in {"yes", "true", "1", "approved"}


def validate_rows(rows: list[dict[str, str]], duration: float, approved_assets: dict[str, Path]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for index, row in enumerate(rows, start=1):
        try:
            start = float(row.get("source_start_seconds", ""))
            end = float(row.get("source_end_seconds", ""))
        except (TypeError, ValueError):
            raise ValueError(f"Scene row {index}: start/end time must be numeric.")
        if start < 0 or end <= start or end > duration + 0.15:
            raise ValueError(f"Scene row {index}: invalid time range {start:.3f}–{end:.3f}s for a {duration:.3f}s clip.")
        mode = (row.get("render_mode") or "keep_source").strip().lower()
        if mode not in RENDER_MODES:
            raise ValueError(f"Scene row {index}: render_mode must be one of {', '.join(sorted(RENDER_MODES))}.")
        position = (row.get("asset_position") or "top_right").strip().lower()
        if position not in POSITIONS:
            raise ValueError(f"Scene row {index}: asset_position must be one of {', '.join(sorted(POSITIONS))}.")
        asset_name = (row.get("asset_filename") or "").strip()
        asset_path = None
        if mode != "keep_source":
            if not parse_bool(row.get("human_approved", "")):
                raise ValueError(f"Scene row {index}: set human_approved=yes only after checking this visual is relevant and permitted.")
            if not asset_name:
                raise ValueError(f"Scene row {index}: {mode} requires asset_filename.")
            if asset_name not in approved_assets:
                raise ValueError(
                    f"Scene row {index}: {asset_name!r} is not in assets/asset_manifest.csv as approved=yes, "
                    "or the file is missing."
                )
            asset_path = approved_assets[asset_name]
        normalized.append({
            "row_number": index,
            "start": start,
            "end": end,
            "duration": end - start,
            "render_mode": mode,
            "asset_filename": asset_name,
            "asset_path": asset_path,
            "asset_position": position,
            "transcript_excerpt": (row.get("transcript_excerpt") or "").strip(),
        })
    normalized.sort(key=lambda item: item["start"])
    previous_end = 0.0
    for item in normalized:
        if item["start"] < previous_end - 0.05:
            raise ValueError("Scene rows overlap. Check source_start_seconds and source_end_seconds in scene_review.csv.")
        previous_end = item["end"]
    if not normalized:
        raise ValueError("scene_review.csv contains no scene rows.")
    return normalized


def _input_asset_args(asset_path: Path, duration: float) -> list[str]:
    if asset_path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}:
        return ["-loop", "1", "-framerate", "30", "-t", f"{duration:.3f}", "-i", str(asset_path)]
    return ["-stream_loop", "-1", "-i", str(asset_path)]


def _position_xy(position: str, width: int = 420, height: int = 500) -> tuple[str, str]:
    return {
        "top_right": (f"W-{width}-48", "190"),
        "top_left": ("48", "190"),
        "bottom_right": (f"W-{width}-48", f"H-{height}-250"),
        "bottom_left": ("48", f"H-{height}-250"),
    }[position]


def _smooth_zoom_filter(
    duration: float, zoom_amount: float = 0.05, width: int = 1080, height: int = 1920,
) -> str:
    """Apply a subtle, lightweight push-in zoom without heavy memory usage."""
    safe_dur = max(0.5, duration)
    return (
        f"scale=w='trunc({width}*(1+{zoom_amount:.3f}*t/{safe_dur:.3f})/2)*2':"
        f"h='trunc({height}*(1+{zoom_amount:.3f}*t/{safe_dur:.3f})/2)*2':"
        f"eval=frame:flags=lanczos,crop={width}:{height}:(iw-{width})/2:(ih-{height})/2"
    )


def _alpha_fade_filter(duration: float, fade_in_start: float = 0.12, fade_dur: float = 0.22) -> str:
    """Fade an RGBA overlay or PIP inset smoothly in and out."""
    if duration <= fade_in_start + fade_dur * 2 + 0.05:
        return "format=rgba"
    fade_out_start = max(fade_in_start + fade_dur, duration - fade_dur - 0.08)
    return (
        f"format=rgba,"
        f"fade=t=in:st={fade_in_start:.3f}:d={fade_dur:.3f}:alpha=1,"
        f"fade=t=out:st={fade_out_start:.3f}:d={fade_dur:.3f}:alpha=1"
    )


def build_audio_polish_filter() -> str:
    """Return lightweight FFmpeg voice-clarity and loudness normalization filters."""
    return "highpass=f=80,acompressor=threshold=-18dB:ratio=2.5:attack=15:release=120,loudnorm=I=-14:TP=-1.5:LRA=11"


def render_one_scene(
    ffmpeg: str, source: Path, item: dict[str, Any], destination: Path, subtle_zoom: bool = False,
) -> None:
    start, duration = item["start"], item["duration"]
    mode = item["render_mode"]
    common = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{start:.3f}", "-i", str(source)]

    if mode == "keep_source":
        vf = (
            "scale=1080:1920:force_original_aspect_ratio=decrease,"
            "pad=1080:1920:(ow-iw)/2:(oh-ih)/2:color=black,fps=30,setsar=1"
        )
        if subtle_zoom and duration >= 1.2:
            vf += "," + _smooth_zoom_filter(duration, zoom_amount=0.035)
        vf += ",format=yuv420p"
        command = common + [
            "-t", f"{duration:.3f}", "-map", "0:v:0", "-an",
            "-vf", vf,
            "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-threads", "2",
            "-movflags", "+faststart", str(destination),
        ]
        run(command)
        return

    asset_path: Path = item["asset_path"]
    asset_args = _input_asset_args(asset_path, duration)
    command = common + asset_args
    alpha_fade = _alpha_fade_filter(duration)

    if mode == "asset_overlay":
        x_expr, y_expr = _position_xy(item["asset_position"])
        filter_complex = (
            f"[0:v]trim=duration={duration:.3f},setpts=PTS-STARTPTS,scale=1080:1920:force_original_aspect_ratio=decrease,"
            "pad=1080:1920:(ow-iw)/2:(oh-ih)/2:color=black,fps=30,setsar=1,format=yuv420p[base];"
            "[1:v]trim=duration=" + f"{duration:.3f},setpts=PTS-STARTPTS,"
            "scale=420:500:force_original_aspect_ratio=decrease,"
            "pad=420:500:(ow-iw)/2:(oh-ih)/2:color=black@0.25,"
            "drawbox=x=0:y=0:w=iw-1:h=ih-1:color=white@0.92:t=3,"
            f"{alpha_fade},colorchannelmixer=aa=0.98[asset];"
            f"[base][asset]overlay=x='{x_expr}':y='{y_expr}':shortest=1[v]"
        )
    elif mode == "broll_with_speaker_inset":
        # Supporting footage becomes the background with subtle push-in motion;
        # the original clip remains visible as a framed, smoothly faded inset.
        broll_zoom = _smooth_zoom_filter(duration, zoom_amount=0.06)
        filter_complex = (
            f"[1:v]trim=duration={duration:.3f},setpts=PTS-STARTPTS,"
            "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
            f"fps=30,setsar=1,{broll_zoom},eq=brightness=-0.12:saturation=0.90[bg];"
            f"[0:v]trim=duration={duration:.3f},setpts=PTS-STARTPTS,"
            "scale=420:746:force_original_aspect_ratio=decrease,"
            "pad=420:746:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,"
            "drawbox=x=0:y=0:w=iw-1:h=ih-1:color=white@0.88:t=3,"
            f"{alpha_fade}[spk];"
            "[bg][spk]overlay=x=W-w-52:y=H-h-240:shortest=1[v]"
        )
    else:  # validated above
        raise ValueError(f"Unsupported render mode: {mode}")

    command += [
        "-filter_complex", filter_complex, "-map", "[v]", "-an",
        "-t", f"{duration:.3f}", "-c:v", "libx264", "-preset", "medium", "-crf", "18",
        "-threads", "2", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(destination),
    ]
    run(command)


def concat_video_only(ffmpeg: str, parts: list[Path], destination: Path, work_dir: Path) -> None:
    list_path = work_dir / "concat_parts.txt"
    lines = []
    for part in parts:
        escaped = str(part.resolve()).replace("\\", "/").replace("'", "'\\''")
        lines.append(f"file '{escaped}'")
    list_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    # All parts share identical codec, resolution, fps and yuv420p format, so stream-copy
    # avoids a second lossy H.264 re-encode.
    run([
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0",
        "-i", str(list_path), "-an", "-c:v", "copy", "-movflags", "+faststart", str(destination),
    ])


def mux_original_audio(
    ffmpeg: str, video_only: Path, original: Path, destination: Path, normalize_audio: bool = True,
) -> bool:
    # Map the original clip's audio, not any audio from supporting B-roll.
    command = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(video_only), "-i", str(original),
        "-map", "0:v:0", "-map", "1:a:0?", "-c:v", "copy",
    ]
    if normalize_audio:
        command.extend(["-af", build_audio_polish_filter()])
    command.extend(["-c:a", "aac", "-b:a", "160k", "-shortest", "-movflags", "+faststart", str(destination)])
    result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode == 0:
        return True
    detail = (result.stderr or "").strip()
    # No-audio source: let caller use video-only output. Other failure should be explicit.
    if "matches no streams" in detail.lower() or "does not contain any stream" in detail.lower():
        shutil.copy2(video_only, destination)
        return False
    raise RuntimeError(f"Could not restore original audio:\n{detail[-2000:]}")


def render_plan(
    plan_path: Path,
    video_override: Path | None = None,
    output_override: Path | None = None,
    subtle_zoom: bool = False,
    normalize_audio: bool = True,
) -> Path:
    ffmpeg = find_tool("ffmpeg")
    plan_path = plan_path.resolve()
    scene_dir = plan_path.parent
    csv_path = scene_dir / "scene_review.csv"
    if not csv_path.exists():
        raise FileNotFoundError(f"Could not find {csv_path.name} beside the plan JSON.")
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    # V1.4.1 scene CSVs predate the editable composition fields. Add those fields
    # and stop so the user can choose a layout before anything is rendered.
    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        existing_fields = set(csv.DictReader(handle).fieldnames or [])
    missing_fields = RENDER_COLUMNS - existing_fields
    if missing_fields:
        ensure_render_columns(csv_path)
        raise PreparationRequired(
            "This is an older V1.4.1 scene plan. I added the new composition columns to scene_review.csv. "
            "Open that CSV in Excel, choose render_mode/asset_filename/asset_position, and set human_approved=yes "
            "only for visuals you have checked. Save it, then run the scene composer again. No video was rendered yet."
        )
    video_value = str(plan.get("source_video_path") or "").strip()
    source = video_override.resolve() if video_override else (Path(video_value).resolve() if video_value else None)
    if source is None or not source.is_file():
        raw = input("Paste the EXISTING rendered V1.3.x MP4 path for this plan, then press Enter: ").strip().strip('"').strip("'")
        source = Path(raw).expanduser().resolve()
    if not source.is_file() or source.suffix.lower() != ".mp4":
        raise FileNotFoundError("The source must be an existing rendered MP4 clip from V1.3.x.")

    try:
        duration = float(plan.get("source_duration_seconds", 0))
    except (TypeError, ValueError):
        duration = 0.0
    if duration <= 0:
        # The CSV timeline provides the best available duration boundary for older V1.4.1 plans.
        with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
            values = list(csv.DictReader(handle))
        duration = max((float(row.get("source_end_seconds", 0) or 0) for row in values), default=0.0)

    rows = ensure_render_columns(csv_path)
    approved_assets = read_approved_assets(Path(__file__).resolve().parent)
    scenes = validate_rows(rows, duration, approved_assets)

    output_dir = output_override.resolve() if output_override else scene_dir / "rendered"
    output_dir.mkdir(parents=True, exist_ok=True)
    work_dir = output_dir / "_render_work"
    if work_dir.exists():
        shutil.rmtree(work_dir)
    work_dir.mkdir(parents=True)

    print("\nMEMECOIN CLIPPING AGENT — SCENE COMPOSER")
    print(f"Input clip: {source.name}")
    print(f"Scenes: {len(scenes)}")
    print("Audio: original clip audio will be preserved; supporting-asset audio will be ignored.")
    parts: list[Path] = []
    render_log: list[dict[str, Any]] = []
    for number, item in enumerate(scenes, start=1):
        part_path = work_dir / f"scene_{number:03d}.mp4"
        print(f"Rendering scene {number}/{len(scenes)} — {item['render_mode']} ({item['duration']:.1f}s)")
        render_one_scene(ffmpeg, source, item, part_path, subtle_zoom=subtle_zoom)
        parts.append(part_path)
        render_log.append({
            "scene": number,
            "start": item["start"],
            "end": item["end"],
            "mode": item["render_mode"],
            "asset": item["asset_filename"] or None,
        })

    video_only = work_dir / "composed_video_only.mp4"
    concat_video_only(ffmpeg, parts, video_only, work_dir)
    final_path = output_dir / f"{source.stem}_composed.mp4"
    audio_restored = mux_original_audio(ffmpeg, video_only, source, final_path, normalize_audio=normalize_audio)
    report = {
        "version": "1.4.2",
        "input_video": str(source),
        "output_video": str(final_path),
        "original_audio_preserved": audio_restored,
        "scene_count": len(scenes),
        "rendered_scenes": render_log,
        "note": "Supporting assets were used only where both the scene CSV and asset manifest marked them approved.",
    }
    (output_dir / "composition_render_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print("\nSUCCESS — composed video:", final_path)
    print("Report:", output_dir / "composition_render_report.json")
    if not audio_restored:
        print("WARNING: no original audio track was restored; check the source MP4 audio.")
    return final_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Render an approved V1.4 scene composition plan.")
    parser.add_argument("--plan", help="Path to scene_composition_plan.json")
    parser.add_argument("--video", help="Existing rendered MP4 (needed for older V1.4.1 plans without a stored path)")
    parser.add_argument("--output", help="Optional output directory")
    parser.add_argument("--subtle-zoom", action="store_true", help="Apply a gentle push-in zoom on keep_source scenes")
    parser.add_argument("--no-audio-polish", action="store_true", help="Disable voice compression and loudness normalization")
    args = parser.parse_args()
    raw_plan = args.plan or input("Paste the path to scene_composition_plan.json, then press Enter: ").strip().strip('"').strip("'")
    if not raw_plan:
        print("No plan path provided.")
        return 1
    try:
        output = Path(args.output).expanduser() if args.output else None
        video = Path(args.video).expanduser() if args.video else None
        render_plan(
            Path(raw_plan).expanduser(),
            video,
            output,
            subtle_zoom=args.subtle_zoom,
            normalize_audio=not args.no_audio_polish,
        )
        return 0
    except PreparationRequired as exc:
        print(f"\nREADY FOR YOUR EDITS:\n{exc}")
        return 0
    except (OSError, ValueError, RuntimeError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
