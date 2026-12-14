from __future__ import annotations

"""Deterministic Planning Engine (Task 04).

Constructs an executable, dependency-aware production plan reflecting only
existing repository capabilities while exposing declarative extension slots for
future specialists (Content Router, Caption/Visual/Motion/Audio/Compliance
Workers, and Evaluator/Optimizer).
"""

from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Protocol

from production.contracts import VALID_MODES, ContractValidationError, utc_now_iso
from production.orchestration_state import TASK_STATUSES

FUTURE_SPECIALIST_SLOTS = (
    {"slot": "content_router", "role": "Route segments to specialist workers", "module": "future.content_router"},
    {"slot": "caption_worker", "role": "Kinetic typography & emphasis captions", "module": "future.caption_worker"},
    {"slot": "visual_worker", "role": "B-roll & visual asset compositor", "module": "future.visual_worker"},
    {"slot": "motion_worker", "role": "Dynamic framing & zoom motion", "module": "future.motion_worker"},
    {"slot": "audio_worker", "role": "Speech polish, EQ, and silence trimming", "module": "future.audio_worker"},
    {"slot": "compliance_worker", "role": "Campaign disclaimers & claim verification", "module": "future.compliance_worker"},
    {"slot": "evaluator_optimizer", "role": "Post-render quality & retention optimization", "module": "future.evaluator_optimizer"},
)


class SpecialistTaskHandler(Protocol):
    """Extensible interface for future specialist modules."""

    def __call__(self, context: Any) -> dict[str, Any]: ...


class SpecialistRegistry:
    """Registry allowing future specialists to attach without modifying planner core."""

    def __init__(self) -> None:
        self._handlers: dict[str, dict[str, Any]] = {}

    def register(
        self,
        task_id: str,
        *,
        task_name: str,
        responsible_module: str,
        handler: SpecialistTaskHandler,
        dependencies: list[str] | None = None,
        input_requirements: list[str] | None = None,
        expected_output: str = "",
        max_retries: int = 1,
    ) -> None:
        if not task_id.strip():
            raise ValueError("task_id cannot be empty.")
        self._handlers[task_id] = {
            "task_id": task_id,
            "task_name": task_name,
            "responsible_module": responsible_module,
            "handler": handler,
            "dependencies": list(dependencies or []),
            "input_requirements": list(input_requirements or []),
            "expected_output": expected_output,
            "max_retries": max_retries,
        }

    def get_handler(self, task_id: str) -> Callable[[Any], dict[str, Any]] | None:
        entry = self._handlers.get(task_id)
        return entry["handler"] if entry else None

    def registered_specs(self) -> list[dict[str, Any]]:
        return list(self._handlers.values())


@dataclass
class RetryPolicy:
    max_retries: int = 1
    retry_on_exceptions: list[str] = field(default_factory=lambda: ["RuntimeError", "OSError", "TimeoutError"])
    backoff_seconds: float = 0.0

    def __post_init__(self) -> None:
        if self.max_retries < 0:
            raise ContractValidationError("max_retries cannot be negative.")


@dataclass
class PlannedTask:
    task_id: str
    task_name: str
    responsible_module: str
    dependencies: list[str]
    execution_order: int
    input_requirements: list[str]
    expected_output: str
    status: str = "PENDING"
    retry_policy: dict[str, Any] = field(default_factory=lambda: asdict(RetryPolicy()))
    optional: bool = False
    skip_reason: str | None = None

    def __post_init__(self) -> None:
        if self.status not in TASK_STATUSES:
            raise ContractValidationError(f"Invalid PlannedTask status '{self.status}'.")


@dataclass
class ExecutionPlan:
    job_id: str
    mode: str
    tasks: list[PlannedTask]
    extensible_hooks: list[dict[str, Any]] = field(default_factory=list)
    schema_version: str = "1.0.0"
    created_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ExecutionPlan":
        tasks = [
            item if isinstance(item, PlannedTask) else PlannedTask(**item)
            for item in data.get("tasks", [])
        ]
        return cls(
            job_id=data["job_id"],
            mode=data["mode"],
            tasks=tasks,
            extensible_hooks=list(data.get("extensible_hooks", [])),
            schema_version=data.get("schema_version", "1.0.0"),
            created_at=data.get("created_at", utc_now_iso()),
        )


def validate_plan_dependencies(tasks: list[PlannedTask]) -> None:
    """Verify every dependency exists and the dependency graph is acyclic."""
    ids = {t.task_id for t in tasks}
    for task in tasks:
        for dep in task.dependencies:
            if dep not in ids:
                raise ContractValidationError(f"Task '{task.task_id}' depends on unknown task '{dep}'.")
            if dep == task.task_id:
                raise ContractValidationError(f"Task '{task.task_id}' cannot depend on itself.")

    visiting: set[str] = set()
    visited: set[str] = set()
    by_id = {t.task_id: t for t in tasks}

    def dfs(tid: str) -> None:
        if tid in visited:
            return
        if tid in visiting:
            raise ContractValidationError(f"Dependency cycle detected involving '{tid}'.")
        visiting.add(tid)
        for dep in by_id[tid].dependencies:
            dfs(dep)
        visiting.remove(tid)
        visited.add(tid)

    for t in tasks:
        dfs(t.task_id)


def _initial_status(task_dependencies: list[str], completed_ids: set[str], skipped_ids: set[str]) -> str:
    if all(dep in completed_ids or dep in skipped_ids for dep in task_dependencies):
        return "READY"
    return "PENDING"


def create_execution_plan(
    job_configuration: dict[str, Any],
    *,
    source_info: dict[str, Any] | None = None,
    video_understanding: dict[str, Any] | None = None,
    moment_discovery: dict[str, Any] | None = None,
    campaign_requirements: dict[str, Any] | None = None,
    user_preferences: dict[str, Any] | None = None,
    specialist_registry: SpecialistRegistry | None = None,
) -> ExecutionPlan:
    """Create a deterministic ExecutionPlan reflecting existing codebase capabilities."""
    job_id = str(job_configuration.get("job_id") or "pending_job")
    mode = str(job_configuration.get("mode") or "manual").lower()
    if mode not in VALID_MODES:
        raise ContractValidationError(f"Unsupported mode '{mode}' for execution planning.")

    default_retries = int(job_configuration.get("max_retries", 1))
    no_render = bool(job_configuration.get("no_render", False))
    no_scene_plan = bool(job_configuration.get("no_scene_plan", False))

    has_valid_vu = bool(
        video_understanding
        and isinstance(video_understanding, dict)
        and float(video_understanding.get("duration_seconds", 0) or 0) > 0
    )
    has_valid_md = bool(
        moment_discovery
        and isinstance(moment_discovery, dict)
        and moment_discovery.get("task") == "moment_discovery"
        and "candidates" in moment_discovery
    )

    completed_ids: set[str] = set()
    skipped_ids: set[str] = set()
    tasks: list[PlannedTask] = []
    order = 1

    def add_task(
        task_id: str,
        task_name: str,
        responsible_module: str,
        dependencies: list[str],
        input_requirements: list[str],
        expected_output: str,
        *,
        max_retries: int | None = None,
        optional: bool = False,
        already_completed: bool = False,
        skip_reason: str | None = None,
    ) -> None:
        nonlocal order
        if skip_reason:
            status = "SKIPPED"
            skipped_ids.add(task_id)
        elif already_completed:
            status = "COMPLETED"
            completed_ids.add(task_id)
        else:
            status = _initial_status(dependencies, completed_ids, skipped_ids)

        tasks.append(
            PlannedTask(
                task_id=task_id,
                task_name=task_name,
                responsible_module=responsible_module,
                dependencies=list(dependencies),
                execution_order=order,
                input_requirements=list(input_requirements),
                expected_output=expected_output,
                status=status,
                retry_policy=asdict(RetryPolicy(max_retries=default_retries if max_retries is None else max_retries)),
                optional=optional,
                skip_reason=skip_reason,
            )
        )
        order += 1

    # 1. Video validation
    add_task(
        "video_validation",
        "Validate source video & workspace",
        "production.job_workspace",
        dependencies=[],
        input_requirements=["source_video", "mode"],
        expected_output="Validated JobWorkspace & job.json",
        max_retries=0,
        already_completed=bool(source_info and source_info.get("validated")),
    )

    # 2. Unified Video Understanding (Task 02)
    add_task(
        "video_understanding",
        "Unified video understanding",
        "production.video_understanding",
        dependencies=["video_validation"],
        input_requirements=["validated_source_video", "ffmpeg", "ffprobe"],
        expected_output="analysis/video_analysis.json",
        already_completed=has_valid_vu,
    )

    if mode == "automatic":
        # 3. Moment Discovery (Task 03)
        add_task(
            "moment_discovery",
            "Discover and rank candidate moments",
            "production.moment_discovery",
            dependencies=["video_understanding"],
            input_requirements=["analysis/video_analysis.json", "transcript_segments", "campaign_requirements"],
            expected_output="analysis/moment_discovery.json",
            already_completed=has_valid_md,
        )

        # 4. Content Routing (Task 05)
        add_task(
            "content_routing",
            "Classify content & select editing workflow",
            "production.content_router",
            dependencies=["video_understanding", "moment_discovery"],
            input_requirements=["analysis/video_analysis.json", "analysis/moment_discovery.json", "campaign_requirements", "user_preferences"],
            expected_output="analysis/content_routing.json",
            optional=True,
        )

        # 5. Creative Planning (Task 05 Creative Director)
        add_task(
            "creative_planning",
            "Generate validated creative edit plan",
            "production.creative_director",
            dependencies=["video_understanding", "moment_discovery", "content_routing"],
            input_requirements=["analysis/video_analysis.json", "analysis/moment_discovery.json", "analysis/content_routing.json", "campaign_requirements", "user_preferences"],
            expected_output="edit_plan/edit_plan.json",
            optional=True,
        )

        # 6. Scene Composition Plan (existing scene_composer)
        add_task(
            "scene_planning",
            "Generate scene storyboard & review CSV",
            "scene_composer",
            dependencies=["video_understanding", "moment_discovery"],
            input_requirements=["source_video", "candidates", "detected_cuts"],
            expected_output="edit_plan/scene_composition/scene_composition_plan.json",
            optional=True,
            skip_reason="Disabled via no_scene_plan=True" if no_scene_plan else None,
        )

        # 7. Vertical Clip Rendering (existing moment_finder renderer)
        add_task(
            "rendering",
            "Render vertical candidate MP4 clips",
            "moment_finder",
            dependencies=["moment_discovery"],
            input_requirements=["source_video", "candidates", "transcript_segments"],
            expected_output="final/clip_*.mp4",
            skip_reason="Disabled via no_render=True" if no_render else None,
        )
    else:
        # Manual mode: short pre-clipped video -> content routing -> creative planning -> enhance_clip -> QA
        add_task(
            "content_routing",
            "Classify content & select editing workflow",
            "production.content_router",
            dependencies=["video_understanding"],
            input_requirements=["analysis/video_analysis.json", "campaign_requirements", "user_preferences"],
            expected_output="analysis/content_routing.json",
            optional=True,
        )

        add_task(
            "creative_planning",
            "Generate validated creative edit plan",
            "production.creative_director",
            dependencies=["video_understanding", "content_routing"],
            input_requirements=["analysis/video_analysis.json", "analysis/content_routing.json", "campaign_requirements", "user_preferences"],
            expected_output="edit_plan/edit_plan.json",
            optional=True,
        )

        add_task(
            "editing_execution",
            "Enhance short clip (framing, motion & audio polish)",
            "enhance_clip",
            dependencies=["video_understanding"],
            input_requirements=["source_video", "precomputed_video_info", "precomputed_audio_info", "precomputed_cuts"],
            expected_output="final/*_enhanced.mp4",
        )

        add_task(
            "quality_evaluation",
            "Verify rendered MP4 technical quality",
            "enhance_clip.verify_enhanced_output",
            dependencies=["editing_execution"],
            input_requirements=["final/*_enhanced.mp4", "expected_duration", "expected_audio"],
            expected_output="reports/quality_report.json",
            max_retries=0,
        )

    # Append ONLY explicitly registered specialist hooks (never unimplemented fake modules)
    registered_ids: set[str] = set()
    if specialist_registry is not None:
        for spec in specialist_registry.registered_specs():
            registered_ids.add(spec["task_id"])
            add_task(
                spec["task_id"],
                spec["task_name"],
                spec["responsible_module"],
                dependencies=spec["dependencies"],
                input_requirements=spec["input_requirements"],
                expected_output=spec["expected_output"],
                max_retries=spec["max_retries"],
                optional=True,
            )

    validate_plan_dependencies(tasks)

    hooks = [
        {
            **slot,
            "status": "registered" if slot["slot"] in registered_ids else "unregistered_interface",
        }
        for slot in FUTURE_SPECIALIST_SLOTS
    ]

    return ExecutionPlan(
        job_id=job_id,
        mode=mode,
        tasks=tasks,
        extensible_hooks=hooks,
    )
