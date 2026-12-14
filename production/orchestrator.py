from __future__ import annotations

"""Main Orchestrator (Task 04).

Executes, monitors, and coordinates deterministic ExecutionPlans across
existing V1.4.2 modules and extensible specialist interfaces without duplicating
editing, transcription, or creative logic.
"""

import json
import logging
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import enhance_clip as ec
import moment_finder as mf
import scene_composer as sc
from production.content_router import route_content
from production.contracts import QualityReport, RenderConfig, VideoAnalysis, utc_now_iso
from production.creative_director import create_edit_plan, validate_edit_plan
from production.job_workspace import JobWorkspace, create_job_workspace
from production.moment_discovery import MomentDiscoveryConfig, discover_moments
from production.orchestration_state import OrchestratorState, StateStore
from production.planning_engine import (
    ExecutionPlan,
    PlannedTask,
    SpecialistRegistry,
    create_execution_plan,
)
from production.video_understanding import VideoUnderstandingResult, analyze_video

logger = logging.getLogger("memecoin.orchestrator")


@dataclass
class TaskExecutionContext:
    """Validated runtime context passed between orchestrated tasks."""

    project_dir: Path
    job: JobWorkspace
    mode: str
    source_video: Path
    job_config: dict[str, Any]
    campaign_requirements: dict[str, Any]
    user_preferences: dict[str, Any]
    state: OrchestratorState
    ffmpeg: str | None = None
    ffprobe: str | None = None
    understanding: VideoUnderstandingResult | None = None
    video_analysis_dict: dict[str, Any] | None = None
    moment_discovery_result: dict[str, Any] | None = None
    routing_result: dict[str, Any] | None = None
    candidates: list[Any] = field(default_factory=list)
    outputs: dict[str, Any] = field(default_factory=dict)


def _to_candidate_objects(discovery_result: dict[str, Any], segments: list[Any]) -> list[Any]:
    """Convert selected Moment Discovery candidates to moment_finder-compatible objects."""
    selected = [
        c for c in discovery_result.get("candidates", [])
        if c.get("selection_status") == "selected"
    ]
    out: list[Any] = []
    for idx, item in enumerate(selected, start=1):
        start_s = float(item["start_ms"]) / 1000.0
        end_s = float(item["end_ms"]) / 1000.0
        text = str(item.get("transcript_excerpt", ""))
        out.append(
            mf.Candidate(
                rank=idx,
                score=int(round(float(item.get("overall_score", 0)))),
                start=start_s,
                end=end_s,
                duration=round(end_s - start_s, 3),
                word_count=len(mf.tokenize(text)),
                text=text,
                reasons=list(item.get("evidence", []))[:4],
            )
        )
    return out


class MainOrchestrator:
    """Central dependency-aware orchestrator with SQLite + JSON state persistence."""

    def __init__(
        self,
        project_dir: Path,
        *,
        db_path: Path | None = None,
        specialist_registry: SpecialistRegistry | None = None,
        event_callback: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.project_dir = project_dir.resolve()
        self.db_path = (db_path or (self.project_dir / "workspace" / "orchestrator_state.db")).resolve()
        self.store = StateStore(self.db_path)
        self.registry = specialist_registry or SpecialistRegistry()
        self.event_callback = event_callback

    def _emit(self, state: OrchestratorState, event_type: str, details: dict[str, Any] | None = None) -> None:
        event = {
            "event_type": event_type,
            "job_id": state.job_id,
            "timestamp": utc_now_iso(),
            "details": details or {},
        }
        state.events.append(event)
        logger.info("%s job_id=%s details=%s", event_type, state.job_id, details or {})
        if self.event_callback is not None:
            self.event_callback(event)

    def _persist(self, state: OrchestratorState, job: JobWorkspace) -> None:
        self.store.save(state, json_path=job.reports_dir / "orchestrator_state.json")

    def _is_retryable(self, exc: Exception, retry_policy: dict[str, Any]) -> bool:
        retryable_names = set(retry_policy.get("retry_on_exceptions", []))
        return type(exc).__name__ in retryable_names

    # --- Task handlers (delegate only; never implement editing/analysis logic inline) ---

    def _handle_video_validation(self, ctx: TaskExecutionContext) -> dict[str, Any]:
        ctx.ffmpeg = mf.require_tool("ffmpeg")
        ctx.ffprobe = mf.require_tool("ffprobe")
        if not ctx.source_video.is_file():
            raise FileNotFoundError(f"Source video not found: {ctx.source_video}")
        transcript_arg = ctx.job_config.get("transcript")
        if transcript_arg:
            t_path = Path(transcript_arg).expanduser().resolve()
            if not t_path.is_file():
                raise FileNotFoundError(f"Supplied transcript not found: {t_path}")
        return {"validated": True, "ffmpeg": ctx.ffmpeg, "ffprobe": ctx.ffprobe}

    def _handle_video_understanding(self, ctx: TaskExecutionContext) -> dict[str, Any]:
        assert ctx.ffmpeg and ctx.ffprobe
        transcript_arg = ctx.job_config.get("transcript")
        supplied_transcript = Path(transcript_arg) if transcript_arg else None
        understanding = analyze_video(
            ffmpeg=ctx.ffmpeg,
            ffprobe=ctx.ffprobe,
            source=ctx.source_video,
            project_dir=self.project_dir,
            analysis_dir=ctx.job.analysis_dir,
            transcripts_dir=ctx.job.transcripts_dir,
            supplied_transcript=supplied_transcript,
            allow_transcribe=(ctx.mode == "automatic"),
            scene_threshold=float(ctx.job_config.get("scene_threshold", 4.0)),
            run_scene_detection=not bool(ctx.job_config.get("no_scene_plan", False)) or ctx.mode == "manual",
            run_audio_analysis=True,
        )
        ctx.understanding = understanding
        ctx.video_analysis_dict = understanding.analysis.to_dict()
        ctx.state.video_understanding_result = {
            "analysis_json_path": str(understanding.analysis_json_path),
            "duration_seconds": understanding.analysis.duration_seconds,
            "width": understanding.analysis.width,
            "height": understanding.analysis.height,
            "has_audio": understanding.analysis.has_audio,
            "transcript_path": understanding.analysis.transcript_path,
            "detected_cut_count": len(understanding.cuts),
        }
        ctx.outputs["video_analysis"] = str(understanding.analysis_json_path)
        if understanding.transcript_path:
            ctx.outputs["transcript_srt"] = str(understanding.transcript_path)
        return dict(ctx.state.video_understanding_result)

    def _hydrate_understanding_from_disk(self, ctx: TaskExecutionContext) -> None:
        if ctx.understanding is not None:
            return
        va_path = ctx.job.analysis_dir / "video_analysis.json"
        if not va_path.is_file():
            return
        analysis = VideoAnalysis.load(va_path)
        ctx.video_analysis_dict = analysis.to_dict()
        segments: list[Any] = []
        t_path: Path | None = None
        if analysis.transcript_path and Path(analysis.transcript_path).is_file():
            t_path = Path(analysis.transcript_path)
            segments = mf.parse_subtitles(t_path)
        ctx.understanding = VideoUnderstandingResult(
            analysis=analysis,
            video_info={
                "duration": analysis.duration_seconds,
                "width": analysis.width,
                "height": analysis.height,
                "fps": analysis.fps,
                "video_codec": analysis.video_codec,
                "has_audio": analysis.has_audio,
                "audio_codec": analysis.audio_codec,
                "audio_streams": analysis.audio_streams,
                "subtitle_streams": analysis.subtitle_streams,
            },
            audio_info=ec.AudioAnalysis(
                has_audio=analysis.has_audio,
                mean_volume_db=analysis.audio_mean_volume_db,
                max_volume_db=analysis.audio_max_volume_db,
                silences=[(float(s[0]), float(s[1])) for s in analysis.detected_silences if len(s) == 2],
            ),
            cuts=list(analysis.detected_cuts),
            transcript_segments=segments,
            transcript_path=t_path,
            analysis_json_path=va_path,
        )

    def _handle_moment_discovery(self, ctx: TaskExecutionContext) -> dict[str, Any]:
        self._hydrate_understanding_from_disk(ctx)
        if ctx.understanding is None:
            raise RuntimeError("Cannot run moment_discovery without video_understanding output.")
        min_s = float(ctx.job_config.get("min_seconds", mf.DEFAULT_MIN_SECONDS))
        max_s = float(ctx.job_config.get("max_seconds", mf.DEFAULT_MAX_SECONDS))
        max_clips = int(ctx.job_config.get("max_clips", mf.DEFAULT_MAX_CLIPS))
        md_path = ctx.job.analysis_dir / "moment_discovery.json"
        md_result = discover_moments(
            ctx.understanding.analysis,
            job_id=ctx.job.job_id,
            transcript_segments=ctx.understanding.transcript_segments,
            campaign_brief=ctx.campaign_requirements or None,
            config=MomentDiscoveryConfig(
                min_duration_seconds=min_s,
                max_duration_seconds=max_s,
                max_candidates=max_clips,
            ),
            output_path=md_path,
        )
        ctx.moment_discovery_result = md_result
        ctx.candidates = _to_candidate_objects(md_result, ctx.understanding.transcript_segments)
        if not ctx.candidates and ctx.understanding.transcript_segments:
            ctx.candidates = mf.build_candidates(
                ctx.understanding.transcript_segments, min_s, max_s, max_clips
            )
        if not ctx.candidates:
            raise RuntimeError(
                f"No complete candidate was found between {min_s:g} and {max_s:g} seconds."
            )

        t_txt, csv_out, plan_out = mf.write_analysis_files(
            ctx.job.analysis_dir,
            ctx.source_video,
            ctx.understanding.transcript_segments,
            ctx.candidates,
            min_s,
            max_s,
        )
        ctx.state.moment_discovery_result = {
            "moment_discovery_json_path": str(md_path),
            "selected_count": md_result["selected_count"],
            "total_candidates": md_result["total_candidates"],
        }
        ctx.outputs["moment_discovery"] = str(md_path)
        ctx.outputs["transcript_txt"] = str(t_txt)
        ctx.outputs["candidates_csv"] = str(csv_out)
        ctx.outputs["clip_plan_json"] = str(plan_out)
        return dict(ctx.state.moment_discovery_result)

    def _handle_content_routing(self, ctx: TaskExecutionContext) -> dict[str, Any]:
        self._hydrate_understanding_from_disk(ctx)
        if ctx.understanding is None:
            raise RuntimeError("Cannot run content_routing without video_understanding output.")
        top_cand = None
        if ctx.moment_discovery_result:
            selected = [
                c for c in ctx.moment_discovery_result.get("candidates", [])
                if c.get("selection_status") == "selected"
            ]
            top_cand = selected[0] if selected else None
        routing = route_content(
            ctx.understanding.analysis,
            job_id=ctx.job.job_id,
            candidate=top_cand or (ctx.candidates[0] if ctx.candidates else None),
            transcript_segments=ctx.understanding.transcript_segments,
            campaign_requirements=ctx.campaign_requirements or None,
            user_preferences=ctx.user_preferences or None,
            events=ctx.state.events,
            event_callback=self.event_callback,
        )
        routing_dict = routing.to_dict()
        routing_path = ctx.job.analysis_dir / "content_routing.json"
        routing_path.write_text(json.dumps(routing_dict, indent=2, ensure_ascii=False), encoding="utf-8")
        ctx.routing_result = routing_dict
        ctx.outputs["content_routing"] = str(routing_path)
        return routing_dict

    def _handle_creative_planning(self, ctx: TaskExecutionContext) -> dict[str, Any]:
        self._hydrate_understanding_from_disk(ctx)
        if ctx.understanding is None:
            raise RuntimeError("Cannot run creative_planning without video_understanding output.")
        top_cand_eval = None
        if ctx.moment_discovery_result:
            selected = [
                c for c in ctx.moment_discovery_result.get("candidates", [])
                if c.get("selection_status") == "selected"
            ]
            top_cand_eval = selected[0] if selected else None

        if ctx.routing_result is None:
            cr_path = ctx.job.analysis_dir / "content_routing.json"
            if cr_path.is_file():
                ctx.routing_result = json.loads(cr_path.read_text(encoding="utf-8"))

        edit_plan = create_edit_plan(
            ctx.understanding.analysis,
            campaign_brief=ctx.campaign_requirements or None,
            user_preferences=ctx.user_preferences or None,
            job_id=ctx.job.job_id,
            mode=ctx.mode,
            project_dir=self.project_dir,
            transcript_segments=ctx.understanding.transcript_segments,
            candidates=ctx.candidates or None,
            selected_candidate=top_cand_eval or (ctx.candidates[0] if ctx.candidates else None),
            candidate_evaluation=top_cand_eval,
            routing_result=ctx.routing_result,
            framing_preference=str(ctx.job_config.get("framing", "auto")),
            event_callback=lambda evt: (ctx.state.events.append(evt), self.event_callback(evt) if self.event_callback else None),
        )
        validate_edit_plan(edit_plan, ctx.understanding.analysis)
        ep_path = edit_plan.save(ctx.job.edit_plan_dir / "edit_plan.json")
        ctx.outputs["edit_plan"] = str(ep_path)
        return {
            "edit_plan_path": str(ep_path),
            "segments_count": len(edit_plan.segments),
            "content_type": edit_plan.content_type,
            "selected_style": edit_plan.selected_style,
            "plan_version": edit_plan.plan_version,
        }

    def _handle_scene_planning(self, ctx: TaskExecutionContext) -> dict[str, Any]:
        self._hydrate_understanding_from_disk(ctx)
        assert ctx.ffmpeg and ctx.understanding
        scene_files = sc.write_scene_composition_plan(
            ctx.ffmpeg,
            ctx.source_video,
            ctx.job.edit_plan_dir,
            ctx.candidates,
            ctx.understanding.transcript_segments,
            self.project_dir,
            threshold=float(ctx.job_config.get("scene_threshold", 4.0)),
            precomputed_cuts=ctx.understanding.cuts,
        )
        ctx.outputs["scene_storyboard"] = str(scene_files["storyboard"])
        ctx.outputs["scene_review_csv"] = str(scene_files["csv"])
        ctx.outputs["scene_composition_plan"] = str(scene_files["json"])
        return {k: str(v) for k, v in scene_files.items()}

    def _handle_rendering(self, ctx: TaskExecutionContext) -> dict[str, Any]:
        self._hydrate_understanding_from_disk(ctx)
        assert ctx.ffmpeg and ctx.understanding
        info = ctx.understanding.video_info
        segments = ctx.understanding.transcript_segments
        max_seconds = float(ctx.job_config.get("max_seconds", mf.DEFAULT_MAX_SECONDS))
        no_captions = bool(ctx.job_config.get("no_captions", False))
        burned = bool(ctx.job_config.get("source_has_burned_subtitles", False))
        video_mode = str(ctx.job_config.get("video_mode", "blur"))
        normalize_audio = bool(ctx.job_config.get("normalize_audio", True))

        burn_captions = mf.should_burn_generated_captions(no_captions, burned)
        if burn_captions and not mf.has_ffmpeg_ass_filter(ctx.ffmpeg):
            raise RuntimeError("FFmpeg build does not include the ASS/libass subtitle filter.")

        rendered: list[str] = []
        for item in ctx.candidates:
            out_clip = ctx.job.final_dir / f"clip_{item.rank:02d}_{int(item.start):04d}s_vertical_1080x1920.mp4"
            ass_path = out_clip.with_suffix(".ass")
            render_item = mf.add_boundary_handles(
                item, float(info["duration"]), segments, max_seconds=max_seconds + 0.8
            )
            if burn_captions:
                mf.write_clip_ass(segments, render_item, ass_path)
            mf.render_candidate(
                ctx.ffmpeg,
                ctx.source_video,
                render_item,
                out_clip,
                video_mode,
                ass_path.name if burn_captions else None,
                has_audio=bool(info["has_audio"]),
                normalize_audio=normalize_audio,
            )
            if burn_captions:
                mf.write_clip_srt(segments, render_item, out_clip.with_suffix(".srt"))
            rendered.append(str(out_clip))

        ctx.outputs["rendered_clips"] = rendered
        return {"rendered_clips": rendered}

    def _handle_editing_execution(self, ctx: TaskExecutionContext) -> dict[str, Any]:
        self._hydrate_understanding_from_disk(ctx)
        assert ctx.understanding
        framing = str(ctx.job_config.get("framing", "auto"))
        scene_threshold = float(ctx.job_config.get("scene_threshold", 4.0))
        rc_path = RenderConfig(framing=framing).save(ctx.job.edit_plan_dir / "render_config.json")

        result = ec.enhance_clip(
            ctx.source_video,
            output_dir=ctx.job.drafts_dir,
            framing=framing,
            scene_threshold=scene_threshold,
            precomputed_video_info=ctx.understanding.video_info,
            precomputed_audio_info=ctx.understanding.audio_info,
            precomputed_cuts=ctx.understanding.cuts,
            precomputed_transcript=(ctx.understanding.transcript_segments, ctx.understanding.transcript_path),
        )
        final_video = ctx.job.final_dir / result["video"].name
        shutil.move(str(result["video"]), str(final_video))
        plan_dest = ctx.job.edit_plan_dir / result["plan"].name
        shutil.move(str(result["plan"]), str(plan_dest))
        qa_dest = ctx.job.reports_dir / result["report"].name
        shutil.move(str(result["report"]), str(qa_dest))

        ctx.outputs["final_video"] = str(final_video)
        ctx.outputs["editing_plan"] = str(plan_dest)
        ctx.outputs["quality_report"] = str(qa_dest)
        ctx.outputs["render_config"] = str(rc_path)
        return {
            "final_video": str(final_video),
            "editing_plan": str(plan_dest),
            "quality_report": str(qa_dest),
        }

    def _handle_quality_evaluation(self, ctx: TaskExecutionContext) -> dict[str, Any]:
        qa_dest = ctx.job.reports_dir / "quality_report.json"
        if not qa_dest.is_file():
            raise FileNotFoundError(f"Quality report missing: {qa_dest}")
        qa_data = json.loads(qa_dest.read_text(encoding="utf-8"))
        report = QualityReport(
            job_id=ctx.job.job_id,
            passed=bool(qa_data.get("passed", False)),
            checks=dict(qa_data.get("checks", {})),
            output_metrics=dict(qa_data.get("output_metrics", {})),
        )
        report.save(qa_dest)
        if not report.passed:
            raise RuntimeError(f"Quality evaluation failed: {report.checks}")
        return {"passed": report.passed, "quality_report": str(qa_dest)}

    def _dispatch_task(self, task: PlannedTask, ctx: TaskExecutionContext) -> dict[str, Any]:
        custom = self.registry.get_handler(task.task_id)
        if custom is not None:
            return custom(ctx)
        builtin = {
            "video_validation": self._handle_video_validation,
            "video_understanding": self._handle_video_understanding,
            "moment_discovery": self._handle_moment_discovery,
            "content_routing": self._handle_content_routing,
            "creative_planning": self._handle_creative_planning,
            "scene_planning": self._handle_scene_planning,
            "rendering": self._handle_rendering,
            "editing_execution": self._handle_editing_execution,
            "quality_evaluation": self._handle_quality_evaluation,
        }
        handler = builtin.get(task.task_id)
        if handler is None:
            raise RuntimeError(f"No handler registered for planned task '{task.task_id}'.")
        return handler(ctx)

    # --- Core execution & resume entry points ---

    def run_job(
        self,
        mode: str,
        source_video: Path,
        *,
        job_config: dict[str, Any] | None = None,
        campaign_requirements: dict[str, Any] | None = None,
        user_preferences: dict[str, Any] | None = None,
        copy_source: bool = False,
        job: JobWorkspace | None = None,
        video_understanding_override: dict[str, Any] | None = None,
        moment_discovery_override: dict[str, Any] | None = None,
    ) -> OrchestratorState:
        """Create workspace + execution plan and run orchestrated workflow."""
        normalized_mode = mode.strip().lower()
        if job is None:
            job = create_job_workspace(self.project_dir, normalized_mode, source_video, copy_source=copy_source)

        cfg = dict(job_config or {})
        cfg.setdefault("job_id", job.job_id)
        cfg.setdefault("mode", normalized_mode)

        plan = create_execution_plan(
            cfg,
            video_understanding=video_understanding_override,
            moment_discovery=moment_discovery_override,
            campaign_requirements=campaign_requirements,
            user_preferences=user_preferences,
            specialist_registry=self.registry,
        )

        state = OrchestratorState(
            job_id=job.job_id,
            source_video=job.manifest.source_video,
            job_configuration=cfg,
            campaign_requirements=dict(campaign_requirements or {}),
            video_understanding_result=video_understanding_override,
            moment_discovery_result=moment_discovery_override,
            execution_plan=plan.to_dict(),
            task_statuses={t.task_id: t.status for t in plan.tasks},
            timestamps={"created_at": utc_now_iso()},
            current_execution_stage="planning_complete",
            final_job_status="running",
        )
        self._emit(state, "orchestration_started", {"mode": normalized_mode})
        self._emit(state, "plan_created", {"task_count": len(plan.tasks)})
        job.transition("running")
        self._persist(state, job)

        ctx = TaskExecutionContext(
            project_dir=self.project_dir,
            job=job,
            mode=normalized_mode,
            source_video=Path(job.manifest.source_video),
            job_config=cfg,
            campaign_requirements=dict(campaign_requirements or {}),
            user_preferences=dict(user_preferences or {}),
            state=state,
        )
        return self._execute_plan(plan, state, ctx)

    def resume_job(self, job_id: str) -> OrchestratorState:
        """Reload persisted state and resume unfinished/failed tasks without re-running completed ones."""
        job_dir = (self.project_dir / "workspace" / "jobs" / job_id).resolve()
        manifest_path = job_dir / "job.json"
        if not manifest_path.is_file():
            raise FileNotFoundError(f"Job manifest not found for '{job_id}'.")
        from production.contracts import JobManifest

        manifest = JobManifest.load(manifest_path)
        job = JobWorkspace(job_id=job_id, root=job_dir, manifest_path=manifest_path, manifest=manifest)
        state = self.store.load(job_id, json_path=job.reports_dir / "orchestrator_state.json")
        if state is None:
            raise FileNotFoundError(f"No persisted orchestrator state found for '{job_id}'.")

        plan = ExecutionPlan.from_dict(state.execution_plan)
        # Re-open FAILED/BLOCKED tasks for retry on resume while keeping COMPLETED/SKIPPED intact
        for task in plan.tasks:
            saved_status = state.task_statuses.get(task.task_id, task.status)
            if saved_status in {"FAILED", "BLOCKED"}:
                state.set_task_status(task.task_id, "READY")
                task.status = "READY"
            else:
                task.status = saved_status

        state.final_job_status = "running"
        state.current_execution_stage = "resuming"
        self._emit(state, "orchestration_resumed", {"job_id": job_id})
        job.transition("running")
        self._persist(state, job)

        ctx = TaskExecutionContext(
            project_dir=self.project_dir,
            job=job,
            mode=str(state.job_configuration.get("mode", manifest.mode)),
            source_video=Path(state.source_video),
            job_config=dict(state.job_configuration),
            campaign_requirements=dict(state.campaign_requirements),
            user_preferences={},
            state=state,
            outputs=dict(manifest.outputs),
        )
        # Ensure tool paths are populated if video_validation was already completed
        val_res = state.task_results.get("video_validation", {})
        if val_res:
            ctx.ffmpeg = val_res.get("ffmpeg")
            ctx.ffprobe = val_res.get("ffprobe")
        if state.moment_discovery_result and Path(state.moment_discovery_result.get("moment_discovery_json_path", "")).is_file():
            md_path = Path(state.moment_discovery_result["moment_discovery_json_path"])
            ctx.moment_discovery_result = json.loads(md_path.read_text(encoding="utf-8"))
            self._hydrate_understanding_from_disk(ctx)
            if ctx.understanding:
                ctx.candidates = _to_candidate_objects(ctx.moment_discovery_result, ctx.understanding.transcript_segments)
        return self._execute_plan(plan, state, ctx)

    def _execute_plan(
        self,
        plan: ExecutionPlan,
        state: OrchestratorState,
        ctx: TaskExecutionContext,
    ) -> OrchestratorState:
        required_failed = False
        first_error: str | None = None
        by_id = {t.task_id: t for t in plan.tasks}

        for task in sorted(plan.tasks, key=lambda item: item.execution_order):
            current_status = state.task_statuses.get(task.task_id, task.status)

            if current_status == "COMPLETED":
                task.status = "COMPLETED"
                continue
            if current_status == "SKIPPED":
                task.status = "SKIPPED"
                self._emit(state, "task_skipped", {"task_id": task.task_id, "reason": task.skip_reason})
                continue

            # Dependency check
            unmet_bad = [
                dep for dep in task.dependencies
                if state.task_statuses.get(dep) in {"FAILED", "BLOCKED"}
            ]
            unmet_pending = [
                dep for dep in task.dependencies
                if state.task_statuses.get(dep) not in {"COMPLETED", "SKIPPED"}
            ]
            if unmet_bad or unmet_pending:
                reason = f"Blocked by prerequisite(s): {', '.join(unmet_bad or unmet_pending)}"
                state.set_task_status(task.task_id, "BLOCKED")
                task.status = "BLOCKED"
                state.errors.append({"task_id": task.task_id, "error": reason, "timestamp": utc_now_iso()})
                self._emit(state, "task_blocked", {"task_id": task.task_id, "reason": reason})
                if not task.optional:
                    required_failed = True
                    first_error = first_error or reason
                self._persist(state, ctx.job)
                continue

            # Ready -> Running
            if current_status != "READY":
                state.set_task_status(task.task_id, "READY")
            state.set_task_status(task.task_id, "RUNNING")
            task.status = "RUNNING"
            state.current_execution_stage = task.task_id
            self._emit(state, "task_started", {"task_id": task.task_id, "module": task.responsible_module})
            self._persist(state, ctx.job)

            max_retries = int(task.retry_policy.get("max_retries", 0))
            backoff = float(task.retry_policy.get("backoff_seconds", 0.0))
            attempts = 0
            succeeded = False

            while True:
                try:
                    result = self._dispatch_task(task, ctx)
                    state.task_results[task.task_id] = result
                    state.set_task_status(task.task_id, "COMPLETED")
                    task.status = "COMPLETED"
                    self._emit(state, "task_completed", {"task_id": task.task_id})
                    self._persist(state, ctx.job)
                    succeeded = True
                    break
                except Exception as exc:
                    err_entry = {
                        "task_id": task.task_id,
                        "attempt": attempts + 1,
                        "exception": type(exc).__name__,
                        "error": str(exc),
                        "timestamp": utc_now_iso(),
                    }
                    state.errors.append(err_entry)
                    can_retry = attempts < max_retries and self._is_retryable(exc, task.retry_policy)
                    if can_retry:
                        attempts += 1
                        state.retry_counts[task.task_id] = state.retry_counts.get(task.task_id, 0) + 1
                        state.set_task_status(task.task_id, "READY")
                        state.set_task_status(task.task_id, "RUNNING")
                        self._emit(state, "task_retried", {"task_id": task.task_id, "attempt": attempts, "error": str(exc)})
                        self._persist(state, ctx.job)
                        if backoff > 0:
                            time.sleep(backoff)
                        continue

                    state.set_task_status(task.task_id, "FAILED")
                    task.status = "FAILED"
                    self._emit(state, "task_failed", {"task_id": task.task_id, "error": str(exc)})
                    self._persist(state, ctx.job)
                    if not task.optional:
                        required_failed = True
                        first_error = first_error or str(exc)
                    break

            # Keep serialized plan statuses in sync
            for t_dict in state.execution_plan.get("tasks", []):
                if t_dict.get("task_id") in by_id:
                    t_dict["status"] = state.task_statuses.get(t_dict["task_id"], t_dict["status"])
            if not succeeded:
                self._persist(state, ctx.job)

        state.timestamps["completed_at"] = utc_now_iso()
        if required_failed:
            state.final_job_status = "failed"
            state.current_execution_stage = "failed"
            self._emit(state, "orchestration_failed", {"error": first_error})
            ctx.job.transition("failed", error=first_error or "One or more required tasks failed.", outputs=ctx.outputs)
        else:
            state.final_job_status = "completed"
            state.current_execution_stage = "completed"
            self._emit(state, "orchestration_completed", {"outputs_count": len(ctx.outputs)})
            ctx.job.transition("completed", outputs=ctx.outputs)

        for t_dict in state.execution_plan.get("tasks", []):
            if t_dict.get("task_id") in by_id:
                t_dict["status"] = state.task_statuses.get(t_dict["task_id"], t_dict["status"])
        self._persist(state, ctx.job)
        return state
