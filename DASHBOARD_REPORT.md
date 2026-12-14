# Task 04 Report — Local Web Dashboard

## 1. Frontend and Backend Architecture
- **Backend (`production/dashboard_server.py`):** Zero-dependency Python stdlib `ThreadingHTTPServer` bound strictly to `127.0.0.1` (default port `8765`). Uses `DashboardState` with a `threading.Lock` to manage active jobs and prevent duplicate submissions.
- **Frontend (`production/dashboard_ui.html`):** Dark-themed, single-page two-panel studio UI:
  - **Left panel:** Drag-and-drop + file-picker video upload, filename/size display, Automatic/Manual mode selector, optional automatic-mode clip render toggle, campaign brief textarea, Analyze button, `XMLHttpRequest` upload progress bar, processing stage indicator, and Previous Jobs history list.
  - **Right panel:** Status/stage badges, error banner, `<video controls>` source preview + rendered MP4 preview section, and 4 tabbed views (**Overview & Hook**, **Creative Plan**, **Compliance & Uncertainty**, **Files & `edit_plan.json`**).

## 2. Files Created and Modified
- **Created:** `production/dashboard_server.py`
- **Created:** `production/dashboard_ui.html`
- **Created:** `dashboard.py`
- **Created:** `start_dashboard.bat`
- **Created:** `test_dashboard.py`
- **Created:** `DASHBOARD_REPORT.md`
- **Modified:** `coordinator.py` (added optional `campaign_brief` and `job` parameters to `run_job()`, `run_automatic_mode()`, and `run_manual_mode()`)
- **Modified:** `PROJECT_STATUS.md`

## 3. How the Dashboard Connects to the Coordinator
- `POST /api/jobs/create` creates a `workspace/jobs/<job_id>/` workspace and `job.json`, and saves any `campaign_brief` to `edit_plan/campaign_brief.json`.
- `POST /api/jobs/<job_id>/upload` streams the uploaded video into `job.source_dir/<safe_filename>`.
- `POST /api/jobs/<job_id>/start` launches a daemon `threading.Thread` calling `coordinator.run_job(mode, source_path, project_dir=..., no_render=..., campaign_brief=..., job=workspace)`.
- `GET /api/jobs/<job_id>` polls `job.json`, derived processing stage (`awaiting_upload` -> `ready_to_analyze` -> `analyzing_video` -> `running_creative_director` -> `finalizing_outputs` -> `completed`/`failed`), `video_analysis.json`, `edit_plan.json`, `job_report.json`, and generated file links.

## 4. How Uploads and Job Storage Work
- Filenames are sanitized via `sanitize_filename()` (stripping directory traversal, replacing unsafe characters, and enforcing `SUPPORTED_VIDEO_EXTENSIONS`).
- Uploads stream directly to `workspace/jobs/<job_id>/source/<safe_filename>` in **64 KB (`65,536`-byte) chunks**, avoiding loading large videos into memory.
- All job artifacts remain inside `workspace/jobs/<job_id>/` (`source/`, `analysis/`, `transcripts/`, `edit_plan/`, `final/`, `reports/`).

## 5. How Users Access Results
- **Live & after refresh:** Active job ID is stored in `localStorage` and the URL query string (`?job=<job_id>`), so refreshing the browser reloads the job's results.
- **Previous jobs:** Listed in the left-hand **Previous Jobs** panel via `GET /api/jobs` and reopened on click.
- **Video & file downloads:** Source and rendered MP4s stream with HTTP `Range` (`206 Partial Content`) seeking support; `edit_plan.json` and all job artifacts can be downloaded via `?download=1`.

## 6. Launch Instructions
- **Windows:** Double-click `start_dashboard.bat` (or run `py -3 dashboard.py` in the project root).
- Opens `http://127.0.0.1:8765/` in the default browser (pass `--no-browser` or `--port <N>` as needed).
- Existing CLI workflows (`coordinator.py`, `moment_finder.py`, `enhance_clip.py`, `start_here.bat`) remain unchanged.

## 7. Test Results
- **Command:** `py -m unittest discover -p "test_*.py" -v`
- **Result:** **Ran 65 tests in 116.333s — `OK`** (60 existing tests + 5 new tests in `test_dashboard.py`).
- Verified: server startup (`/` and `/api/health`), filename sanitization and invalid-extension error (`400`), 2.5 MB chunked streaming upload and job reopening, automatic/manual coordinator dispatch, real FFmpeg manual-mode end-to-end job with `campaign_brief` compliance, HTTP `206` Range video preview, and `edit_plan.json` attachment download.

## 8. Remaining Limitations
- Automatic mode in the UI defaults to `no_render=True` unless the user checks **Also render vertical candidate clips** (to keep interactive analysis fast).
- Creative Director's `edit_plan.json` remains an advisory plan; executing new specialist instructions (silence trimming, kinetic captions, CTA endcards) is reserved for future specialist/rendering tasks.
- Single-user local tool (`127.0.0.1` only; no authentication or multi-user isolation).
