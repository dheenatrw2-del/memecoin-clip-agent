from __future__ import annotations

"""Shared validated data contracts for the Memecoin Clipping Agent."""

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

VALID_MODES = {"automatic", "manual"}
VALID_JOB_STATUSES = {"created", "running", "completed", "failed"}
VALID_RENDER_MODES = {"keep_source", "asset_overlay", "broll_with_speaker_inset"}


def utc_now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


class ContractValidationError(ValueError):
    """Raised when a shared contract fails schema or invariant validation."""


@dataclass
class JobManifest:
    job_id: str
    mode: str
    status: str
    source_video: str
    job_dir: str
    created_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)
    source_copied_to: str | None = None
    error: str | None = None
    outputs: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        if not self.job_id.strip():
            raise ContractValidationError("job_id cannot be empty.")
        if self.mode not in VALID_MODES:
            raise ContractValidationError(f"Invalid mode '{self.mode}'. Expected one of {sorted(VALID_MODES)}.")
        if self.status not in VALID_JOB_STATUSES:
            raise ContractValidationError(
                f"Invalid status '{self.status}'. Expected one of {sorted(VALID_JOB_STATUSES)}."
            )
        if not self.source_video.strip():
            raise ContractValidationError("source_video cannot be empty.")
        if not self.job_dir.strip():
            raise ContractValidationError("job_dir cannot be empty.")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def save(self, path: Path) -> Path:
        self.validate()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
        return path

    @classmethod
    def load(cls, path: Path) -> "JobManifest":
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls(**data)


@dataclass
class VideoAnalysis:
    source_video: str
    duration_seconds: float
    width: int
    height: int
    has_audio: bool
    fps: float | None = None
    video_codec: str | None = None
    audio_codec: str | None = None
    audio_streams: list[dict[str, Any]] = field(default_factory=list)
    audio_mean_volume_db: float | None = None
    audio_max_volume_db: float | None = None
    subtitle_streams: list[dict[str, Any]] = field(default_factory=list)
    detected_cuts: list[dict[str, float]] = field(default_factory=list)
    detected_silences: list[list[float]] = field(default_factory=list)
    transcript_path: str | None = None
    transcript_source: str | None = None
    analyzed_at: str = field(default_factory=utc_now_iso)

    def __post_init__(self) -> None:
        if self.duration_seconds < 0:
            raise ContractValidationError("duration_seconds cannot be negative.")
        if self.width < 0 or self.height < 0:
            raise ContractValidationError("width and height cannot be negative.")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def save(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
        return path

    @classmethod
    def load(cls, path: Path) -> "VideoAnalysis":
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls(**data)


@dataclass
class EditSegmentPlan:
    segment_index: int
    start: float
    end: float
    duration: float
    framing_mode: str
    zoom_style: str
    render_mode: str = "keep_source"
    asset_filename: str | None = None
    asset_path: str | None = None
    asset_position: str = "top_right"
    visual_cue: str = "speaker_or_original_scene"
    transcript_excerpt: str = ""
    reason: str = ""
    confidence: str = "medium"
    evidence: dict[str, Any] = field(default_factory=dict)
    executable_today: bool = True
    required_tool_or_specialist: str = "existing_ffmpeg_renderer"

    def __post_init__(self) -> None:
        if self.segment_index < 1:
            raise ContractValidationError("segment_index must be >= 1.")
        if self.end < self.start:
            raise ContractValidationError("segment end cannot be before start.")
        if self.render_mode not in VALID_RENDER_MODES:
            raise ContractValidationError(f"Unsupported render_mode '{self.render_mode}'.")


@dataclass
class EditPlan:
    job_id: str
    mode: str
    source_video: str
    target_width: int = 1080
    target_height: int = 1920
    preserve_existing_subtitles: bool = True
    add_new_captions: bool = False
    decision_basis: str = "deterministic_local_rules"
    limitations_note: str = (
        "Decisions are based on transparent transcript heuristics, FFmpeg scdet cuts, "
        "and audio loudness/silence rules, not semantic AI understanding."
    )
    segments: list[EditSegmentPlan] = field(default_factory=list)
    audio_policy: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=utc_now_iso)
    schema_version: str = "1.0.0"
    reasoning_provider: str = "deterministic_local_rules_v1"
    source_info: dict[str, Any] = field(default_factory=dict)
    editing_objective: str = ""
    creative_direction: dict[str, Any] = field(default_factory=dict)
    content_strategy: dict[str, Any] = field(default_factory=dict)
    hook_recommendation: dict[str, Any] = field(default_factory=dict)
    pacing_instructions: list[dict[str, Any]] = field(default_factory=list)
    caption_instructions: dict[str, Any] = field(default_factory=dict)
    visual_instructions: list[dict[str, Any]] = field(default_factory=list)
    audio_instructions: dict[str, Any] = field(default_factory=dict)
    campaign_compliance: dict[str, Any] = field(default_factory=dict)
    cta_instructions: dict[str, Any] = field(default_factory=dict)
    risk_flags: list[dict[str, Any]] = field(default_factory=list)
    confidence_and_uncertainty: dict[str, Any] = field(default_factory=dict)
    verified_evidence: dict[str, Any] = field(default_factory=dict)
    uncertain_observations: list[str] = field(default_factory=list)
    execution_compatibility: dict[str, Any] = field(default_factory=dict)
    candidate_id: str | None = None
    plan_version: int = 1
    content_type: str = "other_unknown"
    selected_style: str = "balanced_clean"
    creative_decisions: dict[str, Any] = field(default_factory=dict)
    timeline: dict[str, Any] = field(default_factory=dict)
    caption_plan: dict[str, Any] = field(default_factory=dict)
    visual_plan: dict[str, Any] = field(default_factory=dict)
    motion_plan: dict[str, Any] = field(default_factory=dict)
    audio_plan: dict[str, Any] = field(default_factory=dict)
    framing_plan: dict[str, Any] = field(default_factory=dict)
    creative_rationale: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    requires_user_approval: bool = True
    reflection_history: list[dict[str, Any]] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        if self.mode not in VALID_MODES:
            raise ContractValidationError(f"Invalid EditPlan mode '{self.mode}'.")
        if self.plan_version < 1:
            raise ContractValidationError("plan_version must be >= 1.")
        if self.timeline:
            s_ms = int(self.timeline.get("source_start_ms", 0))
            e_ms = int(self.timeline.get("source_end_ms", 0))
            if s_ms < 0 or e_ms < s_ms:
                raise ContractValidationError(f"Invalid timeline bounds: {s_ms}..{e_ms}")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def save(self, path: Path) -> Path:
        self.validate()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
        return path

    @classmethod
    def load(cls, path: Path) -> "EditPlan":
        data = json.loads(path.read_text(encoding="utf-8"))
        raw_segments = data.pop("segments", [])
        segments = [
            item if isinstance(item, EditSegmentPlan) else EditSegmentPlan(**item)
            for item in raw_segments
        ]
        return cls(segments=segments, **data)


@dataclass
class RenderConfig:
    target_width: int = 1080
    target_height: int = 1920
    fps: int = 30
    video_codec: str = "libx264"
    crf: int = 18
    preset: str = "medium"
    threads: int = 2
    audio_codec: str = "aac"
    audio_bitrate: str = "160k"
    framing: str = "auto"
    normalize_audio: bool = True

    def __post_init__(self) -> None:
        if not (0 <= self.crf <= 51):
            raise ContractValidationError("crf must be between 0 and 51.")
        if self.threads < 1:
            raise ContractValidationError("threads must be >= 1.")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def save(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
        return path


@dataclass
class QualityReport:
    job_id: str
    passed: bool
    checks: dict[str, bool]
    output_metrics: dict[str, Any] = field(default_factory=dict)
    issues: list[str] = field(default_factory=list)
    checked_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def save(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
        return path


@dataclass
class UserFeedback:
    job_id: str
    rating: int
    liked: list[str] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)
    style_notes: str = ""
    created_at: str = field(default_factory=utc_now_iso)

    def __post_init__(self) -> None:
        if not (1 <= self.rating <= 5):
            raise ContractValidationError("rating must be between 1 and 5.")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def save(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
        return path
