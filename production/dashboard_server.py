from __future__ import annotations

"""Local HTTP dashboard server for Memecoin Clipping Agent.

Binds strictly to 127.0.0.1 using Python's stdlib ThreadingHTTPServer:
- Streams large video uploads in 64 KB chunks directly to disk.
- Dispatches jobs to coordinator.run_job() on background threads.
- Serves source/rendered MP4s with HTTP Range (206) support.
- Exposes job history, video_analysis.json, edit_plan.json, and file downloads.
"""

import json
import mimetypes
import re
import threading
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import coordinator as coord
from production.contracts import JobManifest, utc_now_iso
from production.job_workspace import (
    JOB_SUBDIRS,
    SUPPORTED_VIDEO_EXTENSIONS,
    JobWorkspace,
    generate_job_id,
)

CHUNK_SIZE = 65_536
UI_PATH = Path(__file__).resolve().parent / "dashboard_ui.html"


def sanitize_filename(raw_name: str) -> str:
    """Return a safe single-segment filename with a supported video extension."""
    base = Path(raw_name.replace("\\", "/")).name.strip()
    cleaned = re.sub(r"[^A-Za-z0-9._ -]", "_", base).strip(" .")
    if not cleaned:
        raise ValueError("Invalid video filename.")
    ext = Path(cleaned).suffix.lower()
    if ext not in SUPPORTED_VIDEO_EXTENSIONS:
        raise ValueError(
            f"Unsupported video format '{ext}'. Supported: {', '.join(sorted(SUPPORTED_VIDEO_EXTENSIONS))}"
        )
    return cleaned


def parse_campaign_brief(raw_text: str) -> dict[str, Any] | None:
    """Parse optional campaign brief from JSON or plain text without inventing facts."""
    text = raw_text.strip()
    if not text:
        return None
    if text.startswith("{"):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return {
        "objective": lines[0] if lines else text,
        "mandatory_messages": lines,
    }


def _safe_read_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _derive_stage(job_dir: Path, manifest: dict[str, Any], active_jobs: set[str]) -> str:
    status = manifest.get("status", "created")
    if status == "completed":
        return "completed"
    if status == "failed":
        return "failed"
    if status == "created":
        src_files = list((job_dir / "source").glob("*"))
        return "ready_to_analyze" if src_files else "awaiting_upload"
    if (job_dir / "edit_plan" / "edit_plan.json").is_file():
        return "finalizing_outputs"
    if (job_dir / "analysis" / "video_analysis.json").is_file():
        return "running_creative_director"
    if manifest.get("job_id") in active_jobs:
        return "analyzing_video"
    return "running"


def _collect_job_files(job_dir: Path, job_id: str) -> list[dict[str, Any]]:
    files: list[dict[str, Any]] = []
    for category in ("analysis", "edit_plan", "reports", "transcripts", "final"):
        cat_dir = job_dir / category
        if not cat_dir.is_dir():
            continue
        for item in sorted(cat_dir.iterdir()):
            if item.is_file():
                enc_name = urllib.parse.quote(item.name)
                files.append({
                    "name": item.name,
                    "category": category,
                    "size_bytes": item.stat().st_size,
                    "url": f"/api/jobs/{job_id}/files/{category}/{enc_name}",
                    "download_url": f"/api/jobs/{job_id}/files/{category}/{enc_name}?download=1",
                })
    return files


class DashboardState:
    """Thread-safe coordinator state shared across HTTP request handlers."""

    def __init__(self, project_dir: Path) -> None:
        self.project_dir = project_dir.resolve()
        self.jobs_root = self.project_dir / "workspace" / "jobs"
        self.jobs_root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.active_jobs: set[str] = set()
        self.job_options: dict[str, dict[str, Any]] = {}

    def resolve_job_dir(self, job_id: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9_-]+", job_id):
            raise ValueError("Invalid job_id.")
        job_dir = (self.jobs_root / job_id).resolve()
        if self.jobs_root not in job_dir.parents:
            raise ValueError("Invalid job path.")
        return job_dir

    def create_upload_job(
        self,
        *,
        mode: str,
        filename: str,
        campaign_brief_text: str = "",
        no_render: bool = True,
    ) -> dict[str, Any]:
        normalized_mode = coord.normalize_mode(mode)
        safe_name = sanitize_filename(filename)
        job_id = generate_job_id(normalized_mode)
        job_dir = self.resolve_job_dir(job_id)
        for subdir in JOB_SUBDIRS:
            (job_dir / subdir).mkdir(parents=True, exist_ok=True)

        dest_path = job_dir / "source" / safe_name
        manifest = JobManifest(
            job_id=job_id,
            mode=normalized_mode,
            status="created",
            source_video=str(dest_path),
            source_copied_to=str(dest_path),
            job_dir=str(job_dir),
        )
        manifest.save(job_dir / "job.json")

        brief = parse_campaign_brief(campaign_brief_text)
        if brief is not None:
            (job_dir / "edit_plan" / "campaign_brief.json").write_text(
                json.dumps(brief, indent=2, ensure_ascii=False), encoding="utf-8"
            )

        with self.lock:
            self.job_options[job_id] = {
                "campaign_brief": brief,
                "no_render": bool(no_render),
            }

        return {
            "job_id": job_id,
            "mode": normalized_mode,
            "filename": safe_name,
            "upload_url": f"/api/jobs/{job_id}/upload",
            "start_url": f"/api/jobs/{job_id}/start",
        }

    def list_jobs(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        if not self.jobs_root.is_dir():
            return items
        for entry in self.jobs_root.iterdir():
            if not entry.is_dir():
                continue
            manifest = _safe_read_json(entry / "job.json")
            if not manifest:
                continue
            items.append({
                "job_id": manifest.get("job_id", entry.name),
                "mode": manifest.get("mode"),
                "status": manifest.get("status"),
                "created_at": manifest.get("created_at"),
                "updated_at": manifest.get("updated_at"),
                "source_name": Path(manifest.get("source_video", "")).name,
                "error": manifest.get("error"),
            })
        items.sort(key=lambda x: str(x.get("created_at") or ""), reverse=True)
        return items

    def get_job_detail(self, job_id: str) -> dict[str, Any] | None:
        job_dir = self.resolve_job_dir(job_id)
        manifest = _safe_read_json(job_dir / "job.json")
        if not manifest:
            return None

        with self.lock:
            active_snapshot = set(self.active_jobs)

        video_analysis = _safe_read_json(job_dir / "analysis" / "video_analysis.json")
        edit_plan = _safe_read_json(job_dir / "edit_plan" / "edit_plan.json")
        job_report = _safe_read_json(job_dir / "reports" / "job_report.json")
        files = _collect_job_files(job_dir, job_id)

        transcript_text = ""
        for txt_file in sorted((job_dir / "analysis").glob("*_transcript.txt")):
            transcript_text = txt_file.read_text(encoding="utf-8", errors="replace")[:12000]
            break

        source_path = Path(manifest.get("source_video", ""))
        source_url = f"/api/jobs/{job_id}/source" if source_path.is_file() else None
        rendered_videos = [
            f for f in files if f["category"] == "final" and f["name"].lower().endswith(".mp4")
        ]

        return {
            "manifest": manifest,
            "stage": _derive_stage(job_dir, manifest, active_snapshot),
            "video_analysis": video_analysis,
            "edit_plan": edit_plan,
            "job_report": job_report,
            "transcript_text": transcript_text,
            "source_url": source_url,
            "rendered_videos": rendered_videos,
            "files": files,
        }

    def start_job(self, job_id: str) -> dict[str, Any]:
        job_dir = self.resolve_job_dir(job_id)
        manifest_path = job_dir / "job.json"
        if not manifest_path.is_file():
            raise FileNotFoundError(f"Job not found: {job_id}")
        manifest = JobManifest.load(manifest_path)
        source_path = Path(manifest.source_video)
        if not source_path.is_file():
            raise FileNotFoundError("Source video has not been uploaded yet.")

        with self.lock:
            if job_id in self.active_jobs or manifest.status == "running":
                raise RuntimeError(f"Job {job_id} is already running.")
            self.active_jobs.add(job_id)
            opts = self.job_options.get(job_id, {})

        brief = opts.get("campaign_brief") or _safe_read_json(job_dir / "edit_plan" / "campaign_brief.json")
        no_render = bool(opts.get("no_render", True))
        workspace = JobWorkspace(job_id=job_id, root=job_dir, manifest_path=manifest_path, manifest=manifest)

        def _worker() -> None:
            try:
                coord.run_job(
                    manifest.mode,
                    source_path,
                    project_dir=self.project_dir,
                    no_render=no_render,
                    campaign_brief=brief,
                    job=workspace,
                )
            except Exception:
                # coordinator.run_job already records failed status & job_report.json
                pass
            finally:
                with self.lock:
                    self.active_jobs.discard(job_id)

        thread = threading.Thread(target=_worker, name=f"job-{job_id}", daemon=True)
        thread.start()
        return {"job_id": job_id, "status": "running", "started_at": utc_now_iso()}


def make_handler(state: DashboardState):
    class DashboardHandler(BaseHTTPRequestHandler):
        server_version = "MemecoinClippingDashboard/1.0"

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, status: int, payload: Any) -> None:
            body = json.dumps(payload, indent=2, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _read_json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length <= 0 or length > 2_000_000:
                raise ValueError("Invalid JSON request body size.")
            raw = self.rfile.read(length)
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("JSON body must be an object.")
            return data

        def _serve_file(self, file_path: Path, *, as_attachment: bool = False) -> None:
            if not file_path.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "File not found."})
                return

            size = file_path.stat().st_size
            mime, _ = mimetypes.guess_type(str(file_path))
            content_type = mime or "application/octet-stream"

            range_header = self.headers.get("Range")
            start = 0
            end = size - 1
            status = HTTPStatus.OK

            if range_header and range_header.startswith("bytes="):
                spec = range_header[6:].split(",")[0].strip()
                if "-" in spec:
                    s_part, e_part = spec.split("-", 1)
                    if s_part:
                        start = int(s_part)
                    if e_part:
                        end = min(int(e_part), size - 1)
                    if start > end or start >= size:
                        self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                        self.send_header("Content-Range", f"bytes */{size}")
                        self.end_headers()
                        return
                    status = HTTPStatus.PARTIAL_CONTENT

            length = max(0, end - start + 1)
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(length))
            if status == HTTPStatus.PARTIAL_CONTENT:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            if as_attachment:
                self.send_header("Content-Disposition", f'attachment; filename="{file_path.name}"')
            self.end_headers()

            with file_path.open("rb") as handle:
                handle.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = handle.read(min(CHUNK_SIZE, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            query = urllib.parse.parse_qs(parsed.query)

            if path == "/" or path == "/index.html":
                if not UI_PATH.is_file():
                    self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Dashboard UI not found."})
                    return
                data = UI_PATH.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return

            if path == "/api/health":
                self._send_json(HTTPStatus.OK, {"status": "ok"})
                return

            if path == "/api/jobs":
                self._send_json(HTTPStatus.OK, {"jobs": state.list_jobs()})
                return

            m_job = re.fullmatch(r"/api/jobs/([A-Za-z0-9_-]+)", path)
            if m_job:
                try:
                    detail = state.get_job_detail(m_job.group(1))
                    if detail is None:
                        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Job not found."})
                        return
                    self._send_json(HTTPStatus.OK, detail)
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            m_src = re.fullmatch(r"/api/jobs/([A-Za-z0-9_-]+)/source", path)
            if m_src:
                try:
                    job_dir = state.resolve_job_dir(m_src.group(1))
                    manifest = _safe_read_json(job_dir / "job.json")
                    if not manifest:
                        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Job not found."})
                        return
                    self._serve_file(Path(manifest["source_video"]))
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            m_file = re.fullmatch(r"/api/jobs/([A-Za-z0-9_-]+)/files/([A-Za-z0-9_-]+)/(.+)", path)
            if m_file:
                job_id, category, raw_name = m_file.groups()
                if category not in {"analysis", "edit_plan", "reports", "transcripts", "final"}:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid file category."})
                    return
                try:
                    job_dir = state.resolve_job_dir(job_id)
                    filename = urllib.parse.unquote(raw_name)
                    target = (job_dir / category / filename).resolve()
                    cat_root = (job_dir / category).resolve()
                    if cat_root not in target.parents:
                        self._send_json(HTTPStatus.FORBIDDEN, {"error": "Access denied."})
                        return
                    as_dl = query.get("download", ["0"])[0] == "1"
                    self._serve_file(target, as_attachment=as_dl)
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Endpoint not found."})

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path

            if path == "/api/jobs/create":
                try:
                    body = self._read_json_body()
                    created = state.create_upload_job(
                        mode=str(body.get("mode", "manual")),
                        filename=str(body.get("filename", "")),
                        campaign_brief_text=str(body.get("campaign_brief", "")),
                        no_render=bool(body.get("no_render", True)),
                    )
                    self._send_json(HTTPStatus.CREATED, created)
                except (ValueError, json.JSONDecodeError) as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            m_upload = re.fullmatch(r"/api/jobs/([A-Za-z0-9_-]+)/upload", path)
            if m_upload:
                job_id = m_upload.group(1)
                try:
                    job_dir = state.resolve_job_dir(job_id)
                    manifest_path = job_dir / "job.json"
                    if not manifest_path.is_file():
                        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Job not found."})
                        return
                    manifest = JobManifest.load(manifest_path)
                    dest = Path(manifest.source_video)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    total_bytes = int(self.headers.get("Content-Length", "0") or 0)
                    if total_bytes <= 0:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Empty upload body."})
                        return

                    written = 0
                    with dest.open("wb") as out_handle:
                        remaining = total_bytes
                        while remaining > 0:
                            chunk = self.rfile.read(min(CHUNK_SIZE, remaining))
                            if not chunk:
                                break
                            out_handle.write(chunk)
                            written += len(chunk)
                            remaining -= len(chunk)

                    self._send_json(HTTPStatus.OK, {
                        "job_id": job_id,
                        "bytes_written": written,
                        "source_video": str(dest),
                    })
                except (ValueError, OSError) as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            m_start = re.fullmatch(r"/api/jobs/([A-Za-z0-9_-]+)/start", path)
            if m_start:
                try:
                    started = state.start_job(m_start.group(1))
                    self._send_json(HTTPStatus.ACCEPTED, started)
                except FileNotFoundError as exc:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                except RuntimeError as exc:
                    self._send_json(HTTPStatus.CONFLICT, {"error": str(exc)})
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Endpoint not found."})

    return DashboardHandler


def create_server(
    project_dir: Path,
    host: str = "127.0.0.1",
    port: int = 8765,
) -> tuple[ThreadingHTTPServer, DashboardState]:
    state = DashboardState(project_dir)
    server = ThreadingHTTPServer((host, port), make_handler(state))
    return server, state
