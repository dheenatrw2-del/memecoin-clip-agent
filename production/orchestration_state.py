from __future__ import annotations

"""Shared structured job state with per-job JSON and SQLite persistence.

Stores file paths and structured metadata (never video binaries), validates
state transitions, isolates state by job_id, and survives restarts so
completed tasks do not have to be re-executed on resume.
"""

import contextlib
import json
import sqlite3
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from production.contracts import VALID_JOB_STATUSES, ContractValidationError, utc_now_iso

TASK_STATUSES = {
    "PENDING",
    "READY",
    "RUNNING",
    "COMPLETED",
    "FAILED",
    "BLOCKED",
    "SKIPPED",
}

ALLOWED_TASK_TRANSITIONS: dict[str, set[str]] = {
    "PENDING": {"READY", "RUNNING", "COMPLETED", "BLOCKED", "SKIPPED"},
    "READY": {"RUNNING", "COMPLETED", "FAILED", "BLOCKED", "SKIPPED"},
    "RUNNING": {"COMPLETED", "FAILED", "READY"},
    "FAILED": {"READY", "RUNNING", "BLOCKED"},
    "BLOCKED": {"READY", "SKIPPED"},
    "COMPLETED": set(),
    "SKIPPED": set(),
}


def validate_task_status_transition(current: str, target: str) -> None:
    if current not in TASK_STATUSES:
        raise ContractValidationError(f"Unknown current task status: {current}")
    if target not in TASK_STATUSES:
        raise ContractValidationError(f"Unknown target task status: {target}")
    if current == target:
        return
    allowed = ALLOWED_TASK_TRANSITIONS[current]
    if target not in allowed:
        raise ContractValidationError(
            f"Invalid task transition '{current}' -> '{target}'. Allowed: {sorted(allowed)}"
        )


@dataclass
class OrchestratorState:
    job_id: str
    source_video: str
    job_configuration: dict[str, Any] = field(default_factory=dict)
    campaign_requirements: dict[str, Any] = field(default_factory=dict)
    video_understanding_result: dict[str, Any] | None = None
    moment_discovery_result: dict[str, Any] | None = None
    execution_plan: dict[str, Any] = field(default_factory=dict)
    task_statuses: dict[str, str] = field(default_factory=dict)
    task_results: dict[str, dict[str, Any]] = field(default_factory=dict)
    errors: list[dict[str, Any]] = field(default_factory=list)
    retry_counts: dict[str, int] = field(default_factory=dict)
    timestamps: dict[str, Any] = field(default_factory=dict)
    current_execution_stage: str = "initialized"
    final_job_status: str = "created"
    events: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        if not self.job_id.strip():
            raise ContractValidationError("job_id cannot be empty.")
        if not self.source_video.strip():
            raise ContractValidationError("source_video cannot be empty.")
        if self.final_job_status not in VALID_JOB_STATUSES:
            raise ContractValidationError(f"Invalid final_job_status '{self.final_job_status}'.")
        for tid, status in self.task_statuses.items():
            if status not in TASK_STATUSES:
                raise ContractValidationError(f"Invalid task status '{status}' for '{tid}'.")

    def set_task_status(self, task_id: str, new_status: str) -> None:
        current = self.task_statuses.get(task_id, "PENDING")
        validate_task_status_transition(current, new_status)
        self.task_statuses[task_id] = new_status
        task_ts = self.timestamps.setdefault("tasks", {}).setdefault(task_id, {})
        now = utc_now_iso()
        if new_status == "RUNNING":
            task_ts.setdefault("started_at", now)
        elif new_status in {"COMPLETED", "FAILED", "BLOCKED", "SKIPPED"}:
            task_ts["finished_at"] = now
        self.timestamps["updated_at"] = now

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "OrchestratorState":
        return cls(**data)


class StateStore:
    """Dual persistence: per-job JSON file + lightweight SQLite index by job_id."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path.resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(str(self.db_path), timeout=10.0)

    def _init_db(self) -> None:
        with contextlib.closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS orchestrator_jobs (
                        job_id TEXT PRIMARY KEY,
                        source_video TEXT NOT NULL,
                        current_stage TEXT NOT NULL,
                        final_job_status TEXT NOT NULL,
                        state_json TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    )
                    """
                )

    def save(self, state: OrchestratorState, json_path: Path | None = None) -> None:
        state.validate()
        state.timestamps.setdefault("created_at", utc_now_iso())
        state.timestamps["updated_at"] = utc_now_iso()
        payload = json.dumps(state.to_dict(), indent=2, ensure_ascii=False)

        with contextlib.closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    INSERT INTO orchestrator_jobs (
                        job_id, source_video, current_stage, final_job_status, state_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(job_id) DO UPDATE SET
                        source_video = excluded.source_video,
                        current_stage = excluded.current_stage,
                        final_job_status = excluded.final_job_status,
                        state_json = excluded.state_json,
                        updated_at = excluded.updated_at
                    """,
                    (
                        state.job_id,
                        state.source_video,
                        state.current_execution_stage,
                        state.final_job_status,
                        payload,
                        state.timestamps["updated_at"],
                    ),
                )

        if json_path is not None:
            json_path.parent.mkdir(parents=True, exist_ok=True)
            json_path.write_text(payload, encoding="utf-8")

    def load(self, job_id: str, json_path: Path | None = None) -> OrchestratorState | None:
        with contextlib.closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT state_json FROM orchestrator_jobs WHERE job_id = ?",
                (job_id,),
            ).fetchone()
        if row is not None:
            return OrchestratorState.from_dict(json.loads(row[0]))
        if json_path is not None and json_path.is_file():
            return OrchestratorState.from_dict(json.loads(json_path.read_text(encoding="utf-8")))
        return None
