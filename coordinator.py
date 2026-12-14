from __future__ import annotations

"""Central coordinator for Memecoin Clipping Agent — Professional Edition.

Supports two input modes:
  - automatic: long video -> transcription -> moment discovery -> candidate rendering
  - manual:    pre-clipped short video -> analysis -> edit plan -> enhanced render + QA

All job artifacts are stored inside workspace/jobs/<job_id>/.
"""

import argparse
import json
import shutil
from pathlib import Path
from typing import Any

import enhance_clip as ec
import moment_finder as mf
from production.contracts import QualityReport, RenderConfig, utc_now_iso
from production.creative_director import create_edit_plan
from production.job_workspace import JobWorkspace, create_job_workspace
from production.moment_discovery import MomentDiscoveryConfig, discover_moments
from production.orchestrator import MainOrchestrator
from production.video_understanding import analyze_video
from scene_composer import write_scene_composition_plan

PROJECT_DIR = Path(__file__).resolve().parent


def normalize_mode(raw: str) -> str:
    value = raw.strip().lower()
    if value in {"1", "a", "auto", "automatic"}:
        return "automatic"
    if value in {"2", "m", "manual"}:
        return "manual"
    raise ValueError(f"Invalid mode '{raw}'. Choose 1 (automatic) or 2 (manual).")


def prompt_input_mode() -> str:
    print("\nMEMECOIN CLIPPING AGENT — COORDINATOR")
    print("  1. Automatic mode (long video -> discover & render best moments)")
    print("  2. Manual mode    (already-clipped short MP4 -> analyze, enhance & QA)")
    while True:
        choice = input("Select mode [1 or 2]: ").strip()
        try:
            return normalize_mode(choice)
        except ValueError as exc:
            print(f"  {exc}")


def write_job_report(job: JobWorkspace, extra: dict[str, Any] | None = None) -> Path:
    report_path = job.reports_dir / "job_report.json"
    payload = {
        "job_id": job.job_id,
        "mode": job.manifest.mode,
        "status": job.manifest.status,
        "source_video": job.manifest.source_video,
        "created_at": job.manifest.created_at,
        "updated_at": job.manifest.updated_at,
        "error": job.manifest.error,
        "outputs": job.manifest.outputs,
        "notes": job.manifest.notes,
        "reported_at": utc_now_iso(),
    }
    if extra:
        payload.update(extra)
    report_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return report_path


def run_automatic_mode(
    job: JobWorkspace,
    source: Path,
    *,
    ffmpeg: str,
    ffprobe: str,
    transcript: Path | None = None,
    min_seconds: float = mf.DEFAULT_MIN_SECONDS,
    max_seconds: float = mf.DEFAULT_MAX_SECONDS,
    max_clips: int = mf.DEFAULT_MAX_CLIPS,
    video_mode: str = "blur",
    no_captions: bool = False,
    source_has_burned_subtitles: bool = False,
    no_render: bool = False,
    no_scene_plan: bool = False,
    normalize_audio: bool = True,
    campaign_brief: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Dispatch a long video through the unified analysis and moment_finder pipeline."""
    understanding = analyze_video(
        ffmpeg=ffmpeg,
        ffprobe=ffprobe,
        source=source,
        project_dir=PROJECT_DIR,
        analysis_dir=job.analysis_dir,
        transcripts_dir=job.transcripts_dir,
        supplied_transcript=transcript,
        allow_transcribe=True,
        run_scene_detection=not no_scene_plan,
        run_audio_analysis=True,
    )
    info = understanding.video_info
    active_transcript = understanding.transcript_path
    segments = understanding.transcript_segments
    if active_transcript is None or not segments:
        raise RuntimeError("No usable transcript segments were produced for automatic mode.")

    candidates = mf.build_candidates(segments, min_seconds, max_seconds, max_clips)
    if not candidates:
        raise RuntimeError(
            f"No complete candidate was found between {min_seconds:g} and {max_seconds:g} seconds."
        )

    transcript_txt, csv_out, plan_out = mf.write_analysis_files(
        job.analysis_dir, source, segments, candidates, min_seconds, max_seconds
    )

    moment_discovery_path = job.analysis_dir / "moment_discovery.json"
    discover_moments(
        understanding.analysis,
        job_id=job.job_id,
        transcript_segments=segments,
        campaign_brief=campaign_brief,
        config=MomentDiscoveryConfig(
            min_duration_seconds=min_seconds,
            max_duration_seconds=max_seconds,
            max_candidates=max_clips,
        ),
        output_path=moment_discovery_path,
    )

    edit_plan = create_edit_plan(
        understanding.analysis,
        campaign_brief=campaign_brief,
        job_id=job.job_id,
        mode="automatic",
        project_dir=PROJECT_DIR,
        transcript_segments=segments,
        candidates=candidates,
    )
    edit_plan_path = edit_plan.save(job.edit_plan_dir / "edit_plan.json")

    scene_files: dict[str, Path] | None = None
    if not no_scene_plan:
        try:
            scene_files = write_scene_composition_plan(
                ffmpeg,
                source,
                job.edit_plan_dir,
                candidates,
                segments,
                PROJECT_DIR,
                threshold=4.0,
                precomputed_cuts=understanding.cuts,
            )
        except RuntimeError as exc:
            job.manifest.notes.append(f"Scene plan skipped: {exc}")

    rendered_clips: list[str] = []
    if not no_render:
        burn_captions = mf.should_burn_generated_captions(no_captions, source_has_burned_subtitles)
        if burn_captions and not mf.has_ffmpeg_ass_filter(ffmpeg):
            raise RuntimeError(
                "FFmpeg build does not include the ASS/libass subtitle filter. Rerun with --no-captions."
            )
        for item in candidates:
            out_clip = job.final_dir / f"clip_{item.rank:02d}_{int(item.start):04d}s_vertical_1080x1920.mp4"
            ass_path = out_clip.with_suffix(".ass")
            render_item = mf.add_boundary_handles(
                item, float(info["duration"]), segments, max_seconds=max_seconds + 0.8
            )
            if burn_captions:
                mf.write_clip_ass(segments, render_item, ass_path)
            mf.render_candidate(
                ffmpeg,
                source,
                render_item,
                out_clip,
                video_mode,
                ass_path.name if burn_captions else None,
                has_audio=bool(info["has_audio"]),
                normalize_audio=normalize_audio,
            )
            if burn_captions:
                mf.write_clip_srt(segments, render_item, out_clip.with_suffix(".srt"))
            rendered_clips.append(str(out_clip))

    outputs: dict[str, Any] = {
        "video_analysis": str(understanding.analysis_json_path),
        "moment_discovery": str(moment_discovery_path),
        "edit_plan": str(edit_plan_path),
        "transcript_srt": str(active_transcript),
        "transcript_txt": str(transcript_txt),
        "candidates_csv": str(csv_out),
        "clip_plan_json": str(plan_out),
        "rendered_clips": rendered_clips,
    }
    if scene_files:
        outputs["scene_storyboard"] = str(scene_files["storyboard"])
        outputs["scene_review_csv"] = str(scene_files["csv"])
        outputs["scene_composition_plan"] = str(scene_files["json"])
    return outputs


def run_manual_mode(
    job: JobWorkspace,
    source: Path,
    *,
    ffmpeg: str | None = None,
    ffprobe: str | None = None,
    transcript: Path | None = None,
    framing: str = "auto",
    scene_threshold: float = 4.0,
    campaign_brief: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Dispatch an already-selected clip through unified analysis and enhance_clip."""
    active_ffmpeg = ffmpeg or mf.require_tool("ffmpeg")
    active_ffprobe = ffprobe or mf.require_tool("ffprobe")
    understanding = analyze_video(
        ffmpeg=active_ffmpeg,
        ffprobe=active_ffprobe,
        source=source,
        project_dir=PROJECT_DIR,
        analysis_dir=job.analysis_dir,
        transcripts_dir=job.transcripts_dir,
        supplied_transcript=transcript,
        allow_transcribe=False,
        scene_threshold=scene_threshold,
        run_scene_detection=True,
        run_audio_analysis=True,
    )

    edit_plan = create_edit_plan(
        understanding.analysis,
        campaign_brief=campaign_brief,
        job_id=job.job_id,
        mode="manual",
        project_dir=PROJECT_DIR,
        transcript_segments=understanding.transcript_segments,
        framing_preference=framing,
    )
    edit_plan_path = edit_plan.save(job.edit_plan_dir / "edit_plan.json")

    RenderConfig(framing=framing).save(job.edit_plan_dir / "render_config.json")

    result = ec.enhance_clip(
        source,
        output_dir=job.drafts_dir,
        framing=framing,
        scene_threshold=scene_threshold,
        precomputed_video_info=understanding.video_info,
        precomputed_audio_info=understanding.audio_info,
        precomputed_cuts=understanding.cuts,
        precomputed_transcript=(understanding.transcript_segments, understanding.transcript_path),
    )

    final_video = job.final_dir / result["video"].name
    shutil.move(str(result["video"]), str(final_video))

    plan_dest = job.edit_plan_dir / result["plan"].name
    shutil.move(str(result["plan"]), str(plan_dest))

    qa_dest = job.reports_dir / result["report"].name
    shutil.move(str(result["report"]), str(qa_dest))

    qa_data = json.loads(qa_dest.read_text(encoding="utf-8"))
    QualityReport(
        job_id=job.job_id,
        passed=bool(qa_data.get("passed", False)),
        checks=dict(qa_data.get("checks", {})),
        output_metrics=dict(qa_data.get("output_metrics", {})),
    ).save(qa_dest)

    return {
        "video_analysis": str(understanding.analysis_json_path),
        "edit_plan": str(edit_plan_path),
        "final_video": str(final_video),
        "editing_plan": str(plan_dest),
        "quality_report": str(qa_dest),
        "render_config": str(job.edit_plan_dir / "render_config.json"),
    }


def run_job(
    mode: str,
    source_video: Path,
    *,
    project_dir: Path = PROJECT_DIR,
    copy_source: bool = False,
    transcript: Path | None = None,
    min_seconds: float = mf.DEFAULT_MIN_SECONDS,
    max_seconds: float = mf.DEFAULT_MAX_SECONDS,
    max_clips: int = mf.DEFAULT_MAX_CLIPS,
    video_mode: str = "blur",
    framing: str = "auto",
    no_captions: bool = False,
    source_has_burned_subtitles: bool = False,
    no_render: bool = False,
    no_scene_plan: bool = False,
    normalize_audio: bool = True,
    campaign_brief: dict[str, Any] | None = None,
    job: JobWorkspace | None = None,
) -> JobWorkspace:
    """Create (or reuse) a job workspace, validate tools, dispatch to the mode handler, and record outcome."""
    normalized_mode = normalize_mode(mode)
    if job is None:
        job = create_job_workspace(project_dir, normalized_mode, source_video, copy_source=copy_source)
    job.transition("running")

    try:
        ffmpeg = mf.require_tool("ffmpeg")
        ffprobe = mf.require_tool("ffprobe")
        resolved_source = Path(job.manifest.source_video)

        if normalized_mode == "automatic":
            outputs = run_automatic_mode(
                job,
                resolved_source,
                ffmpeg=ffmpeg,
                ffprobe=ffprobe,
                transcript=transcript,
                min_seconds=min_seconds,
                max_seconds=max_seconds,
                max_clips=max_clips,
                video_mode=video_mode,
                no_captions=no_captions,
                source_has_burned_subtitles=source_has_burned_subtitles,
                no_render=no_render,
                no_scene_plan=no_scene_plan,
                normalize_audio=normalize_audio,
                campaign_brief=campaign_brief,
            )
        else:
            outputs = run_manual_mode(
                job,
                resolved_source,
                ffmpeg=ffmpeg,
                ffprobe=ffprobe,
                transcript=transcript,
                framing=framing,
                campaign_brief=campaign_brief,
            )

        job.transition("completed", outputs=outputs)
        write_job_report(job)
        return job
    except Exception as exc:
        job.transition("failed", error=str(exc))
        write_job_report(job)
        raise


def run_orchestrated_job(
    mode: str,
    source_video: Path,
    *,
    project_dir: Path = PROJECT_DIR,
    copy_source: bool = False,
    transcript: Path | None = None,
    min_seconds: float = mf.DEFAULT_MIN_SECONDS,
    max_seconds: float = mf.DEFAULT_MAX_SECONDS,
    max_clips: int = mf.DEFAULT_MAX_CLIPS,
    video_mode: str = "blur",
    framing: str = "auto",
    no_captions: bool = False,
    source_has_burned_subtitles: bool = False,
    no_render: bool = False,
    no_scene_plan: bool = False,
    normalize_audio: bool = True,
    max_retries: int = 1,
    campaign_brief: dict[str, Any] | None = None,
    user_preferences: dict[str, Any] | None = None,
    job: JobWorkspace | None = None,
) -> JobWorkspace:
    """Run a production job through the Task 04 Planning Engine & Main Orchestrator."""
    normalized_mode = normalize_mode(mode)
    if job is None:
        job = create_job_workspace(project_dir, normalized_mode, source_video, copy_source=copy_source)

    orchestrator = MainOrchestrator(project_dir)
    state = orchestrator.run_job(
        normalized_mode,
        Path(job.manifest.source_video),
        job_config={
            "job_id": job.job_id,
            "mode": normalized_mode,
            "transcript": str(transcript) if transcript else None,
            "min_seconds": min_seconds,
            "max_seconds": max_seconds,
            "max_clips": max_clips,
            "video_mode": video_mode,
            "framing": framing,
            "no_captions": no_captions,
            "source_has_burned_subtitles": source_has_burned_subtitles,
            "no_render": no_render,
            "no_scene_plan": no_scene_plan,
            "normalize_audio": normalize_audio,
            "max_retries": max_retries,
        },
        campaign_requirements=campaign_brief,
        user_preferences=user_preferences,
        job=job,
    )
    write_job_report(job, extra={"orchestrator_stage": state.current_execution_stage})
    if state.final_job_status == "failed":
        root_err = state.errors[0]["error"] if state.errors else "Orchestrated job failed."
        raise RuntimeError(root_err)
    return job


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Central coordinator for Memecoin Clipping Agent (Automatic & Manual modes)."
    )
    parser.add_argument("--mode", help="Input mode: 'automatic' (1) or 'manual' (2)")
    parser.add_argument("--input", help="Path to source video (long video for automatic, short clip for manual)")
    parser.add_argument("--transcript", help="Optional .srt transcript for automatic mode")
    parser.add_argument("--min-seconds", type=float, default=mf.DEFAULT_MIN_SECONDS)
    parser.add_argument("--max-seconds", type=float, default=mf.DEFAULT_MAX_SECONDS)
    parser.add_argument("--max-clips", type=int, default=mf.DEFAULT_MAX_CLIPS)
    parser.add_argument("--video-mode", choices=["blur", "black"], default="blur")
    parser.add_argument("--framing", choices=["auto", "blur_backdrop", "native_vertical", "black"], default="auto")
    parser.add_argument("--no-captions", action="store_true")
    parser.add_argument("--source-has-burned-subtitles", action="store_true")
    parser.add_argument("--no-render", action="store_true")
    parser.add_argument("--no-scene-plan", action="store_true")
    parser.add_argument("--no-audio-polish", action="store_true")
    parser.add_argument("--copy-source", action="store_true", help="Copy source video into job/source/")
    parser.add_argument("--orchestrate", action="store_true", help="Run via Task 04 Planning Engine & Main Orchestrator")
    args = parser.parse_args()

    try:
        mode = normalize_mode(args.mode) if args.mode else prompt_input_mode()
        raw_input = args.input or input("Paste the path to your video file, then press Enter: ").strip().strip('"').strip("'")
        if not raw_input:
            print("ERROR: No source video path provided.")
            return 1

        transcript = Path(args.transcript) if args.transcript else None
        runner = run_orchestrated_job if args.orchestrate else run_job
        job = runner(
            mode,
            Path(raw_input),
            copy_source=args.copy_source,
            transcript=transcript,
            min_seconds=args.min_seconds,
            max_seconds=args.max_seconds,
            max_clips=args.max_clips,
            video_mode=args.video_mode,
            framing=args.framing,
            no_captions=args.no_captions,
            source_has_burned_subtitles=args.source_has_burned_subtitles,
            no_render=args.no_render,
            no_scene_plan=args.no_scene_plan,
            normalize_audio=not args.no_audio_polish,
        )
        print(f"\nSUCCESS — Job {job.job_id} ({job.manifest.mode}) completed.")
        print(f"Job folder: {job.root}")
        print(f"Manifest:   {job.manifest_path}")
        print(f"Report:     {job.reports_dir / 'job_report.json'}")
        return 0
    except (ValueError, FileNotFoundError, RuntimeError, OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
