from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

WIDTH = 1080
HEIGHT = 1920
FPS = 30
DEFAULT_MIN_SECONDS = 15.0
DEFAULT_MAX_SECONDS = 60.0


def run_capture(command: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, capture_output=True, text=True, check=False)


def require_tool(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise RuntimeError(
            f"Could not find {name}. Install FFmpeg and add its bin folder to PATH, "
            "then close and reopen Command Prompt."
        )
    return path


def parse_time(value: str) -> float:
    """Accept seconds, MM:SS, or HH:MM:SS."""
    raw = value.strip()
    if not raw:
        raise ValueError("Time cannot be empty.")
    try:
        if ":" not in raw:
            seconds = float(raw)
        else:
            parts = raw.split(":")
            if len(parts) == 2:
                minutes, secs = parts
                if float(secs) >= 60:
                    raise ValueError("Seconds must be below 60 in MM:SS format.")
                seconds = float(minutes) * 60 + float(secs)
            elif len(parts) == 3:
                hours, minutes, secs = parts
                if float(minutes) >= 60 or float(secs) >= 60:
                    raise ValueError("Minutes and seconds must be below 60 in HH:MM:SS format.")
                seconds = float(hours) * 3600 + float(minutes) * 60 + float(secs)
            else:
                raise ValueError("Use seconds, MM:SS, or HH:MM:SS.")
    except ValueError as exc:
        raise ValueError(f"Invalid time '{value}'. Use seconds, MM:SS, or HH:MM:SS.") from exc
    if seconds < 0:
        raise ValueError("Time cannot be negative.")
    return seconds


def fmt_time(seconds: float) -> str:
    total_ms = max(0, int(round(seconds * 1000)))
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{millis:03d}"


def probe_video(ffprobe: str, input_path: Path) -> dict[str, Any]:
    command = [
        ffprobe, "-v", "error", "-show_entries",
        "format=duration:stream=codec_type,width,height,avg_frame_rate",
        "-of", "json", str(input_path),
    ]
    result = run_capture(command)
    if result.returncode != 0:
        raise RuntimeError(f"FFprobe could not read this video:\n{result.stderr.strip()}")
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError("FFprobe returned unreadable video information.") from exc

    streams = data.get("streams", [])
    video_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    if not video_stream:
        raise RuntimeError("No video stream was found in the selected file.")

    duration = float(data.get("format", {}).get("duration", 0) or 0)
    width = int(video_stream.get("width", 0) or 0)
    height = int(video_stream.get("height", 0) or 0)
    has_audio = any(s.get("codec_type") == "audio" for s in streams)
    return {
        "duration_seconds": duration,
        "width": width,
        "height": height,
        "has_audio": has_audio,
        "frame_rate": video_stream.get("avg_frame_rate", "unknown"),
    }


def build_filter(mode: str) -> str:
    if mode == "blur":
        # Background may be enlarged/cropped; the main foreground video is always fitted without cropping.
        return (
            "[0:v]split=2[background_source][foreground_source];"
            "[background_source]scale=1080:1920:force_original_aspect_ratio=increase,"
            "crop=1080:1920,boxblur=28:12[background];"
            "[foreground_source]scale=1080:1920:force_original_aspect_ratio=decrease[foreground];"
            "[background][foreground]overlay=(W-w)/2:(H-h)/2,"
            "setsar=1,fps=30,format=yuv420p[vertical]"
        )
    return (
        "[0:v]scale=1080:1920:force_original_aspect_ratio=decrease,"
        "pad=1080:1920:(ow-iw)/2:(oh-ih)/2:color=black,"
        "setsar=1,fps=30,format=yuv420p[vertical]"
    )


def unique_output_path(output_dir: Path, stem: str) -> Path:
    candidate = output_dir / f"{stem}_vertical_1080x1920.mp4"
    counter = 2
    while candidate.exists():
        candidate = output_dir / f"{stem}_vertical_1080x1920_{counter}.mp4"
        counter += 1
    return candidate


def render_video(
    ffmpeg: str,
    input_path: Path,
    output_path: Path,
    mode: str,
    start_seconds: float,
    clip_duration: float,
) -> None:
    command = [
        ffmpeg,
        "-hide_banner", "-loglevel", "error", "-stats_period", "1",
        "-ss", f"{start_seconds:.3f}", "-i", str(input_path),
        "-t", f"{clip_duration:.3f}",
        "-filter_complex", build_filter(mode),
        "-map", "[vertical]", "-map", "0:a:0?",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
        "-progress", "pipe:1", "-nostats", str(output_path),
    ]

    print("\nRendering your selected clip...")
    print("Progress will appear below. Keep this window open.\n")
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )
    assert process.stdout is not None
    last_lines: list[str] = []
    last_percent = -1
    for line in process.stdout:
        line = line.strip()
        if not line:
            continue
        last_lines.append(line)
        if len(last_lines) > 30:
            last_lines.pop(0)
        if line.startswith("out_time="):
            timestamp = line.partition("=")[2]
            try:
                elapsed = parse_time(timestamp)
                percent = min(100, int((elapsed / max(clip_duration, 0.001)) * 100))
                if percent != last_percent:
                    print(f"\rProgress: {percent:3d}%", end="", flush=True)
                    last_percent = percent
            except ValueError:
                pass
        elif line.startswith("progress=") and line.endswith("end"):
            print("\rProgress: 100%")

    return_code = process.wait()
    if return_code != 0:
        details = "\n".join(last_lines[-15:]) or "No FFmpeg error details returned."
        raise RuntimeError(f"FFmpeg could not create the vertical clip:\n{details}")
    print("\nRendering finished.")


def choose_segment(duration: float, min_seconds: float, max_seconds: float,
                   start_arg: float | None, end_arg: float | None) -> tuple[float, float]:
    if (start_arg is None) != (end_arg is None):
        raise ValueError("Provide both --start and --end, or leave both out.")

    if start_arg is not None and end_arg is not None:
        start, end = start_arg, end_arg
    elif duration <= max_seconds:
        start, end = 0.0, duration
    else:
        print("\nYour source video is longer than the campaign's maximum duration.")
        print(f"Source length: {fmt_time(duration)}")
        print(f"Allowed clip length: {min_seconds:g}–{max_seconds:g} seconds")
        print("Example timestamps: 00:01:25 or 85 (seconds).")
        for attempt in range(3):
            try:
                start_text = input("Start time for your selected moment [0]: ").strip()
                start = parse_time(start_text) if start_text else 0.0
                default_end = min(duration, start + max_seconds)
                end_text = input(
                    f"End time [{fmt_time(default_end)}] (press Enter for default): "
                ).strip()
                end = parse_time(end_text) if end_text else default_end
                clip_length = end - start
                if start >= duration:
                    raise ValueError("Start time must be before the end of the source video.")
                if end > duration:
                    raise ValueError("End time cannot be beyond the source video duration.")
                if clip_length < min_seconds or clip_length > max_seconds:
                    raise ValueError(
                        f"Selected length is {clip_length:.1f}s. It must be {min_seconds:g}–{max_seconds:g}s."
                    )
                break
            except ValueError as exc:
                print(f"Selection problem: {exc}")
                if attempt == 2:
                    raise ValueError("Could not get a valid clip selection after three attempts.") from exc
        else:
            raise ValueError("No valid clip selection was supplied.")

    clip_length = end - start
    if start < 0 or end > duration or end <= start:
        raise ValueError("The selected start/end times are outside the source video.")
    if clip_length < min_seconds or clip_length > max_seconds:
        raise ValueError(
            f"Selected clip is {clip_length:.1f}s; required duration is {min_seconds:g}–{max_seconds:g}s."
        )
    return start, clip_length


def write_report(output_path: Path, input_info: dict[str, Any], output_info: dict[str, Any],
                 min_seconds: float, max_seconds: float, mode: str,
                 start_seconds: float, clip_duration: float) -> Path:
    output_duration = output_info["duration_seconds"]
    duration_ok = min_seconds <= output_duration <= max_seconds
    lines = [
        "MEMECOIN CLIPPING AGENT — V1.1 PROCESSING REPORT",
        f"Created: {datetime.now().astimezone().isoformat(timespec='seconds')}",
        f"Output: {output_path.name}",
        "",
        "SOURCE VIDEO",
        f"Duration: {input_info['duration_seconds']:.1f} seconds",
        f"Dimensions: {input_info['width']} x {input_info['height']}",
        f"Audio track: {'Yes' if input_info['has_audio'] else 'No'}",
        "",
        "SELECTED SECTION",
        f"Start: {fmt_time(start_seconds)}",
        f"End: {fmt_time(start_seconds + clip_duration)}",
        f"Requested duration: {clip_duration:.1f} seconds",
        "",
        "OUTPUT VIDEO",
        f"Duration: {output_duration:.1f} seconds",
        f"Dimensions: {output_info['width']} x {output_info['height']}",
        f"Background mode: {mode}",
        "Original foreground image: fitted; no crop applied to the foreground.",
        f"Audio preserved: {'Yes' if input_info['has_audio'] and output_info['has_audio'] else 'No audio in output'}",
        "",
        "AUTOMATED CHECKS",
        f"Vertical 9:16 canvas: {'PASS' if (output_info['width'], output_info['height']) == (WIDTH, HEIGHT) else 'FAIL'}",
        f"Duration {min_seconds:g}–{max_seconds:g} seconds: {'PASS' if duration_ok else 'FAIL'}",
        "Burned-in captions: NOT INCLUDED in V1.1.",
        "Campaign text/hashtags/tag/link: MANUAL CHECK REQUIRED.",
        "Meaning/source context and final visual quality: HUMAN REVIEW REQUIRED.",
        "",
        "IMPORTANT: This is a technical pre-check, not a campaign approval or views guarantee.",
    ]
    report_path = output_path.with_suffix(".report.txt")
    report_path.write_text("\n".join(lines), encoding="utf-8")
    return report_path


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Trim one supplied clip to campaign length and convert it to vertical 1080x1920 without cropping the main footage."
    )
    parser.add_argument("video", nargs="?", help="Path to the source video")
    parser.add_argument("--mode", choices=["blur", "black"], default="blur",
                        help="Background style: blurred duplicate or black")
    parser.add_argument("--output-dir", default="output", help="Output folder")
    parser.add_argument("--min-seconds", type=float, default=DEFAULT_MIN_SECONDS)
    parser.add_argument("--max-seconds", type=float, default=DEFAULT_MAX_SECONDS)
    parser.add_argument("--start", type=parse_time, help="Selected section start (seconds, MM:SS, or HH:MM:SS)")
    parser.add_argument("--end", type=parse_time, help="Selected section end (seconds, MM:SS, or HH:MM:SS)")
    args = parser.parse_args()

    raw_path = args.video
    if not raw_path:
        raw_path = input("Paste or drag your video file here, then press Enter: ").strip().strip('"').strip("'")
    input_path = Path(raw_path).expanduser().resolve()
    if not input_path.is_file():
        print(f"ERROR: File not found: {input_path}")
        return 1
    if args.min_seconds < 0 or args.max_seconds <= args.min_seconds:
        print("ERROR: Check the minimum and maximum duration settings.")
        return 1

    try:
        ffmpeg = require_tool("ffmpeg")
        ffprobe = require_tool("ffprobe")
        input_info = probe_video(ffprobe, input_path)
        start_seconds, clip_duration = choose_segment(
            input_info["duration_seconds"], args.min_seconds, args.max_seconds,
            args.start, args.end,
        )

        output_dir = Path(args.output_dir).expanduser().resolve()
        output_dir.mkdir(parents=True, exist_ok=True)
        output_path = unique_output_path(output_dir, input_path.stem)

        print("\nMEMECOIN CLIPPING AGENT — V1.1")
        print(f"Input: {input_path.name}")
        print(f"Source size: {input_info['width']} x {input_info['height']}")
        print(f"Selected section: {fmt_time(start_seconds)} to {fmt_time(start_seconds + clip_duration)}")
        print(f"Selected duration: {clip_duration:.1f} seconds")
        print(f"Background: {args.mode}")

        render_video(ffmpeg, input_path, output_path, args.mode, start_seconds, clip_duration)
        output_info = probe_video(ffprobe, output_path)
        report_path = write_report(
            output_path, input_info, output_info, args.min_seconds, args.max_seconds,
            args.mode, start_seconds, clip_duration,
        )

        print("\nSUCCESS — your selected vertical clip is ready.")
        print(f"Video:  {output_path}")
        print(f"Report: {report_path}")
        print("NEXT: Review the clip. Captions, animations and AI editing decisions are not included yet.")
        if not (args.min_seconds <= output_info["duration_seconds"] <= args.max_seconds):
            print(f"WARNING: Output duration is outside {args.min_seconds:g}–{args.max_seconds:g} seconds.")
        return 0
    except (RuntimeError, ValueError, OSError) as exc:
        print(f"\nERROR: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
