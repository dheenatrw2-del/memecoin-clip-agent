from __future__ import annotations

"""Unified Video Understanding pipeline for Memecoin Clipping Agent.

Orchestrates existing FFprobe metadata extraction, audio loudness/silence
analysis, FFmpeg scdet scene detection, and SRT/VTT/Whisper transcription
into a single VideoAnalysis artifact without duplicating expensive work.
"""

import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import enhance_clip as ec
import moment_finder as mf
import scene_composer as sc
from production.contracts import VideoAnalysis


@dataclass
class VideoUnderstandingResult:
    """In-memory bundle of unified analysis and reusable intermediate objects."""

    analysis: VideoAnalysis
    video_info: dict[str, Any]
    audio_info: ec.AudioAnalysis
    cuts: list[dict[str, float]]
    transcript_segments: list[Any]
    transcript_path: Path | None
    analysis_json_path: Path | None = None


def _find_reusable_transcript(source: Path, transcripts_dir: Path) -> Path | None:
    """Locate an existing SRT or VTT transcript in the job folder or beside source."""
    candidates: list[Path] = []
    for ext in (".srt", ".vtt"):
        candidates.append(transcripts_dir / f"{source.stem}_transcript{ext}")
        candidates.append(transcripts_dir / f"{source.stem}{ext}")
    if transcripts_dir.is_dir():
        for ext in ("*.srt", "*.vtt"):
            candidates.extend(sorted(transcripts_dir.glob(ext)))
    for ext in (".srt", ".vtt"):
        candidates.append(source.with_suffix(ext))

    for candidate in candidates:
        if candidate.is_file() and candidate.stat().st_size > 0:
            return candidate
    return None


def _resolve_transcript(
    *,
    ffmpeg: str,
    source: Path,
    has_audio: bool,
    project_dir: Path,
    transcripts_dir: Path,
    supplied_transcript: Path | None = None,
    allow_transcribe: bool = False,
) -> tuple[Path | None, list[Any], str | None]:
    """Resolve, reuse, or transcribe subtitles without running Whisper twice."""
    transcripts_dir.mkdir(parents=True, exist_ok=True)

    if supplied_transcript is not None:
        resolved = supplied_transcript.expanduser().resolve()
        if not resolved.is_file():
            raise FileNotFoundError(f"Supplied transcript not found: {resolved}")
        dest = transcripts_dir / resolved.name
        if dest.resolve() != resolved:
            shutil.copy2(resolved, dest)
        segments = mf.parse_subtitles(dest)
        return dest, segments, "supplied"

    reused = _find_reusable_transcript(source, transcripts_dir)
    if reused is not None:
        try:
            segments = mf.parse_subtitles(reused)
            dest = transcripts_dir / reused.name
            if dest.resolve() != reused.resolve():
                shutil.copy2(reused, dest)
                return dest, segments, "sidecar_reused"
            return reused, segments, "job_reused"
        except (OSError, RuntimeError, ValueError):
            pass

    if not allow_transcribe:
        return None, [], None

    if not has_audio:
        raise RuntimeError("The source video has no audio track to transcribe.")

    srt_path = mf.transcribe_video(ffmpeg, source, project_dir, transcripts_dir)
    segments = mf.parse_subtitles(srt_path)
    return srt_path, segments, "whisper"


def analyze_video(
    *,
    ffmpeg: str,
    ffprobe: str,
    source: Path,
    project_dir: Path,
    analysis_dir: Path,
    transcripts_dir: Path,
    supplied_transcript: Path | None = None,
    allow_transcribe: bool = False,
    scene_threshold: float = 4.0,
    run_scene_detection: bool = True,
    run_audio_analysis: bool = True,
) -> VideoUnderstandingResult:
    """Run unified video understanding once and persist analysis/video_analysis.json."""
    resolved_source = source.expanduser().resolve()
    analysis_dir.mkdir(parents=True, exist_ok=True)
    transcripts_dir.mkdir(parents=True, exist_ok=True)

    video_info = mf.probe_video(ffprobe, resolved_source)
    has_audio = bool(video_info.get("has_audio", False))

    if run_audio_analysis:
        audio_info = ec.analyze_audio(ffmpeg, resolved_source, has_audio=has_audio)
    else:
        audio_info = ec.AudioAnalysis(
            has_audio=has_audio, mean_volume_db=None, max_volume_db=None, silences=[]
        )

    cuts: list[dict[str, float]] = []
    if run_scene_detection:
        try:
            cuts = sc.detect_scene_changes(
                ffmpeg, resolved_source, analysis_dir, threshold=scene_threshold
            )
        except RuntimeError:
            cuts = []

    transcript_path, transcript_segments, transcript_source = _resolve_transcript(
        ffmpeg=ffmpeg,
        source=resolved_source,
        has_audio=has_audio,
        project_dir=project_dir,
        transcripts_dir=transcripts_dir,
        supplied_transcript=supplied_transcript,
        allow_transcribe=allow_transcribe,
    )

    analysis = VideoAnalysis(
        source_video=str(resolved_source),
        duration_seconds=float(video_info["duration"]),
        width=int(video_info["width"]),
        height=int(video_info["height"]),
        has_audio=has_audio,
        fps=video_info.get("fps"),
        video_codec=video_info.get("video_codec"),
        audio_codec=video_info.get("audio_codec"),
        audio_streams=list(video_info.get("audio_streams", [])),
        audio_mean_volume_db=audio_info.mean_volume_db,
        audio_max_volume_db=audio_info.max_volume_db,
        subtitle_streams=list(video_info.get("subtitle_streams", [])),
        detected_cuts=cuts,
        detected_silences=[[round(s, 3), round(e, 3)] for s, e in audio_info.silences],
        transcript_path=str(transcript_path) if transcript_path else None,
        transcript_source=transcript_source,
    )
    analysis_json_path = analysis.save(analysis_dir / "video_analysis.json")

    return VideoUnderstandingResult(
        analysis=analysis,
        video_info=video_info,
        audio_info=audio_info,
        cuts=cuts,
        transcript_segments=transcript_segments,
        transcript_path=transcript_path,
        analysis_json_path=analysis_json_path,
    )
