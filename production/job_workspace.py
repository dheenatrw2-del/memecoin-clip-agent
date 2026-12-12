from __future__ import annotations

"""Shared per-job workspace management under workspace/jobs/<job_id>/."""

import shutil
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from production.contracts import VALID_MODES, JobManifest, utc_now_iso

SUPPORTED_VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".m4v", ".webm", ".avi"}
JOB_SUBDIRS = (
    "source",
    "analysis",
    "transcripts",
    "edit_plan",
    "assets",
    "drafts",
    "final",
    "reports",
)


@dataclass
class JobWorkspace:
    job_id: str
    root: Path
    manifest_path: Path
    manifest: JobManifest

    @property
    def source_dir(self) -> Path:
        return self.root / "source"

    @property
    def analysis_dir(self) -> Path:
        return self.root / "analysis"

    @property
    def transcripts_dir(self) -> Path:
        return self.root / "transcripts"

    @property
    def edit_plan_dir(self) -> Path:
        return self.root / "edit_plan"

    @property
    def assets_dir(self) -> Path:
        return self.root / "assets"

    @property
    def drafts_dir(self) -> Path:
        return self.root / "drafts"

    @property
    def final_dir(self) -> Path:
        return self.root / "final"

    @property
    def reports_dir(self) -> Path:
        return self.root / "reports"

    def transition(
        self,
        new_status: str,
        *,
        error: str | None = None,
        outputs: dict[str, Any] | None = None,
        note: str | None = None,
    ) -> JobManifest:
        self.manifest.status = new_status
        self.manifest.updated_at = utc_now_iso()
        if error is not None:
            self.manifest.error = error
        if outputs:
            self.manifest.outputs.update(outputs)
        if note:
            self.manifest.notes.append(note)
        self.manifest.validate()
        self.manifest.save(self.manifest_path)
        return self.manifest


def validate_source_video(video_path: Path) -> Path:
    resolved = video_path.expanduser().resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"Source video not found: {resolved}")
    if resolved.suffix.lower() not in SUPPORTED_VIDEO_EXTENSIONS:
        raise ValueError(
            f"Unsupported video format '{resolved.suffix}'. "
            f"Supported: {', '.join(sorted(SUPPORTED_VIDEO_EXTENSIONS))}"
        )
    return resolved


def generate_job_id(mode: str) -> str:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    short_id = uuid.uuid4().hex[:6]
    prefix = "auto" if mode == "automatic" else "manual"
    return f"{prefix}_{stamp}_{short_id}"


def create_job_workspace(
    project_dir: Path,
    mode: str,
    source_video: Path,
    *,
    copy_source: bool = False,
    job_id: str | None = None,
) -> JobWorkspace:
    if mode not in VALID_MODES:
        raise ValueError(f"Unsupported mode '{mode}'. Choose 'automatic' or 'manual'.")
    resolved_source = validate_source_video(source_video)

    chosen_id = job_id or generate_job_id(mode)
    job_root = (project_dir / "workspace" / "jobs" / chosen_id).resolve()
    job_root.mkdir(parents=True, exist_ok=True)
    for subdir in JOB_SUBDIRS:
        (job_root / subdir).mkdir(parents=True, exist_ok=True)

    copied_path: str | None = None
    if copy_source:
        dest = job_root / "source" / resolved_source.name
        shutil.copy2(resolved_source, dest)
        copied_path = str(dest)

    manifest = JobManifest(
        job_id=chosen_id,
        mode=mode,
        status="created",
        source_video=str(resolved_source),
        source_copied_to=copied_path,
        job_dir=str(job_root),
    )
    manifest_path = job_root / "job.json"
    manifest.save(manifest_path)
    return JobWorkspace(job_id=chosen_id, root=job_root, manifest_path=manifest_path, manifest=manifest)
