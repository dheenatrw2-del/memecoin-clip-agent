# Project Structure — Architecture V2

**Project Root:** `D:\clipping agent\memecoin_clipping_agent_v1_4_2`  
**Status:** Step 01 — Directory scaffold established; existing modules and launchers remain in place untouched.

This document defines the target Architecture V2 layout for reorganising the Memecoin Clipping Agent into a Supervisor-based multi-agent system while preserving backward compatibility with existing V1.4.x workflows, CLI entry points, batch launchers, and runtime directories.

---

## 1. Directory Responsibilities & Planned File Mapping

| Directory | Responsibility | Existing Files Planned to Move / Split Here |
| --- | --- | --- |
| `orchestration/` | Supervisor coordinator, deterministic planning engine, task registry, execution control, and state machine transitions. | `production/orchestrator.py`, `production/planning_engine.py`, `production/orchestration_state.py`, coordination dispatch logic from `coordinator.py`. |
| `agents/` | Specialist decision-making agents (content routing, moment discovery, creative direction, reflection/critique, quality review). | `production/content_router.py`, `production/moment_discovery.py`, agentic planning/reflection parts of `production/creative_director.py`. |
| `workers/` | Deterministic execution workers invoked by the Supervisor/orchestrator for concrete media/clip workflows. | Workflow execution pipelines extracted from `enhance_clip.py` (`enhance_clip()`), `review_existing_clips.py` (`review_clip()`), `clip_agent_manual.py`, and `moment_finder.py`. |
| `media/` | Low-level media probing (`ffprobe`), audio analysis, local Whisper transcription, subtitle parsing (`.srt`/`.vtt`), and `scdet` scene-change detection. | `production/video_understanding.py`, plus media/probing/transcription/subtitle/scdet functions split out of `moment_finder.py`, `enhance_clip.py`, `scene_composer.py`, `clip_agent_manual.py`, and `review_existing_clips.py`. |
| `editing/` | Editing styles, pacing assessment, hook/segment strategy, keyword visual cues, and approved asset matching. | `production/editing_styles.py`, deterministic editing-strategy helpers from `production/creative_director.py`, editing-plan & pacing/asset helpers split from `enhance_clip.py` and `scene_composer.py`. |
| `rendering/` | Deterministic FFmpeg video/audio filtergraphs, ASS/SRT caption rendering, scene composition rendering, and storyboard export. | Rendering/caption functions split from `moment_finder.py`, `render_scene_composition.py`, `enhance_clip.py`, `clip_agent_manual.py`, and storyboard output generation from `scene_composer.py`. |
| `quality/` | Post-render quality verification, compliance checks, human-approval CSV validation, and feedback evaluation. | `verify_enhanced_output()` from `enhance_clip.py`, `validate_rows()` / `ensure_render_columns()` / `read_approved_assets()` from `render_scene_composition.py`, and `validate_edit_plan()` from `production/creative_director.py`. |
| `contracts/` | Shared validated dataclasses and schemas (`JobManifest`, `VideoAnalysis`, `EditPlan`, `EditSegmentPlan`, `RenderConfig`, `QualityReport`, `UserFeedback`, `ContractValidationError`). | `production/contracts.py` (split into focused contract modules or kept cleanly organised under `contracts/`). |
| `infrastructure/` | Job workspace lifecycle, SQLite/JSON persistence adapters, external binary discovery (`ffmpeg`, `ffprobe`, `whisper-cli.exe`), Windows memory checks, and logging. | `production/job_workspace.py`, `StateStore` from `production/orchestration_state.py`, `require_tool()` / `find_tool()` / `run_capture()` / `windows_free_memory_mb()` from root scripts. |
| `ai/` | Model/LLM adapter interfaces (e.g., `SemanticEvaluator`, `SemanticClassifier` implementations) and provider-agnostic AI wrappers. | Adapter implementations for protocols currently defined in `production/moment_discovery.py` and `production/content_router.py`. |
| `ai/prompts/` | Versioned prompt templates, system instructions, and structured output schemas for AI-assisted agents. | New V2 prompt templates (replacing or augmenting static rule tables where AI inference is configured). |
| `dashboard/` | Local `127.0.0.1` HTTP server, HTML/JS frontend, and dashboard launcher helpers. | `production/dashboard_server.py`, `production/dashboard_ui.html`, and server-launch logic from `dashboard.py`. |
| `tests/unit/` | Fast, isolated unit tests for pure logic, contracts, styles, caption formatting, and state transitions. | Unit test cases from `test_caption_engine.py`, `test_scene_composer.py`, `test_review_existing_clips.py`, `test_moment_discovery.py`, `test_creative_director.py`, `test_task05_router_director.py`, and unit classes from `test_coordinator.py` / `test_video_understanding.py`. |
| `tests/integration/` | End-to-end tests invoking FFmpeg/FFprobe, filesystem workspaces, and the local HTTP server. | Integration test classes from `test_enhance_clip.py`, `test_render_scene_composition.py`, `test_dashboard.py`, `test_coordinator.py`, and `test_video_understanding.py`. |
| `tests/agent_tests/` | Tests for Supervisor planning, agent routing, bounded reflection, compliance overrides, and multi-agent state handoffs. | Agent/orchestration test cases from `test_orchestrator.py`, `test_creative_director.py`, `test_moment_discovery.py`, and `test_task05_router_director.py`. |
| `scripts/` | Internal setup, helper, and launcher scripts (while root `.bat` entry points remain preserved). | Copies or modular targets of `setup_transcriber.ps1`, `setup_transcriber.bat`, `check_setup.bat`, and `.bat` launchers (root `.bat` files remain as entry wrappers). |
| `docs/` | Architecture specifications, migration plans, audits, status reports, and user guides. | `README.md` (stays at root or linked), `BASELINE_AUDIT.md`, `IMPLEMENTATION_STATUS.md`, `PROJECT_STATUS.md`, `TASK02_AUDIT.md`, `TASK03_REPORT.md`, `DASHBOARD_REPORT.md`, `SCENE_RENDER_GUIDE.txt`, `SUBTITLE_FIX_README.txt`, `V1_4*_CHANGELOG.txt`, `V1_4_2_QUICK_START.txt`. |

### Preserved Runtime & External Directories (Do Not Relocate)
- `assets/` — User-supplied supporting media and `asset_manifest.csv` / `asset_manifest_template.csv`.
- `workspace/` — Runtime per-job workspaces (`workspace/jobs/<job_id>/`), source inputs, and `orchestrator_state.db`.
- `tools/` — Local `whisper.cpp` / `ggml` / `parakeet` Windows binaries and DLLs.
- `models/` — Local downloaded Whisper model (`ggml-tiny.en-q5_1.bin`).
- `output/` & `test_output/` — Generated pipeline and test render outputs.
- `production/` — Retained intact during migration as the active V1.4.2 package, later converted to compatibility re-exports before final retirement.

---

## 2. Mixed-Responsibility Files Requiring Splitting Before Migration

The following files combine multiple architectural layers and **must not be moved wholesale**; each needs clean decomposition before its pieces migrate:

1. **`moment_finder.py` (1,175 lines)**
   - *Infrastructure / Tooling:* `require_tool()`, `run_capture()`, `windows_free_memory_mb()` → `infrastructure/`
   - *Media / Transcription / Subtitles:* `probe_video()`, `find_whisper_assets()`, `build_whisper_command()`, `transcribe_video()`, `parse_srt()`, `parse_vtt()`, `parse_subtitles()`, `clean_subtitle_text()`, `format_time()`, `parse_timestamp()` → `media/`
   - *Discovery / Scoring:* `tokenize()`, `join_transcript_parts()`, `score_candidate()`, `build_candidates()`, `add_boundary_handles()`, `write_analysis_files()` → `agents/` / `editing/`
   - *Rendering / Captions:* `ass_timestamp()`, `ass_escape_text()`, `wrap_caption_words()`, `normalize_word_segments()`, `group_caption_words()`, `make_dynamic_caption_text()`, `write_clip_ass()`, `write_clip_srt()`, `has_ffmpeg_ass_filter()`, `build_video_filter()`, `build_audio_filter()`, `render_candidate()`, `should_burn_generated_captions()` → `rendering/`
   - *CLI:* `prompt_yes_no()`, `prompt_caption_source()`, `main()` → root compatibility CLI wrapper / `scripts/`

2. **`enhance_clip.py` (588 lines)**
   - *Media:* `analyze_audio()`, `AudioAnalysis` → `media/`
   - *Editing:* `EditSegment`, `_subdivide_long_interval()`, `_overlap_text()`, `_target_dimensions()`, `build_editing_plan()` → `editing/`
   - *Rendering:* `_framing_filter()`, `render_edit_segment()`, `mux_leveled_audio()` → `rendering/`
   - *Quality:* `verify_enhanced_output()` → `quality/`
   - *Worker / CLI:* `enhance_clip()` → `workers/`; `main()` → root CLI wrapper

3. **`scene_composer.py` (495 lines)**
   - *Media:* `parse_scd_metadata()`, `detect_scene_changes()`, `build_scene_intervals()`, `_extract_thumbnail()` → `media/`
   - *Editing:* `suggest_visual_treatment()`, `load_approved_assets()`, `match_supporting_assets()`, `assess_scene_pacing()` → `editing/`
   - *Rendering / Storyboard:* `write_scene_composition_plan()` (HTML/CSV/JSON generation) → `rendering/`

4. **`render_scene_composition.py` (424 lines)**
   - *Infrastructure:* `find_tool()`, `run()`, `ffmpeg_path()` → `infrastructure/`
   - *Quality / Validation:* `read_approved_assets()`, `ensure_render_columns()`, `validate_rows()` → `quality/`
   - *Rendering:* `_smooth_zoom_filter()`, `_alpha_fade_filter()`, `build_audio_polish_filter()`, `render_one_scene()`, `concat_video_only()`, `mux_original_audio()`, `render_plan()` → `rendering/`
   - *CLI:* `main()` → root CLI wrapper

5. **`clip_agent_manual.py` (346 lines)**
   - *Infrastructure / Media:* `require_tool()`, `run_capture()`, `probe_video()`, `parse_time()`, `fmt_time()` → `infrastructure/` & `media/`
   - *Editing:* `choose_segment()` → `editing/`
   - *Rendering:* `build_filter()`, `render_video()` → `rendering/`
   - *Worker / CLI:* `write_report()`, `main()` → `workers/` & root CLI wrapper

6. **`review_existing_clips.py` (136 lines)**
   - *Media:* `discover_mp4_inputs()`, `load_optional_transcript()` → `media/`
   - *Worker / CLI:* `make_whole_clip_candidate()`, `review_clip()` → `workers/`; `main()` → root CLI wrapper

7. **`coordinator.py` (469 lines)**
   - *Orchestration:* `run_automatic_mode()`, `run_manual_mode()`, `run_job()`, `run_orchestrated_job()`, `write_job_report()` → `orchestration/`
   - *CLI:* `normalize_mode()`, `prompt_input_mode()`, `main()` → root CLI entry point

8. **`production/creative_director.py` (1,099 lines)**
   - *Editing Strategy:* `_build_hook_and_content_strategy()`, `_build_pacing_and_segments()`, `_build_caption_strategy()`, `_build_audio_strategy()` → `editing/`
   - *Quality / Compliance:* `_build_campaign_and_risks()`, `validate_edit_plan()` → `quality/`
   - *Agent / Reflection:* `_critique_edit_plan()`, `_revise_edit_plan()`, `create_edit_plan()` → `agents/`

9. **`production/orchestration_state.py` (177 lines)**
   - *Orchestration State Machine:* `TASK_STATUSES`, `validate_task_status_transition()`, `OrchestratorState` → `orchestration/`
   - *Persistence Adapter:* `StateStore` (JSON + SQLite storage) → `infrastructure/`

---

## 3. Proposed Migration Order

Migration will proceed bottom-up along the dependency graph so every stage remains testable:

1. **Phase 1 — Foundation (`contracts/`, `infrastructure/`)**
   - Move `production/contracts.py` schemas into `contracts/`.
   - Move `production/job_workspace.py`, `StateStore`, and shared subprocess/tool/memory utilities into `infrastructure/`.
2. **Phase 2 — Core Domain Utilities (`media/`, `editing/`, `rendering/`, `quality/`)**
   - Extract probing, transcription, subtitle parsing, and `scdet` detection into `media/`.
   - Migrate `production/editing_styles.py` and extracted plan/pacing/asset-matching helpers into `editing/`.
   - Extract FFmpeg rendering, ASS/SRT captioning, and scene composition into `rendering/`.
   - Extract `verify_enhanced_output()`, approval validation, and plan/compliance validation into `quality/`.
3. **Phase 3 — Agentic & Execution Layer (`ai/`, `ai/prompts/`, `agents/`, `workers/`, `orchestration/`)**
   - Define AI provider interfaces and prompt templates in `ai/` and `ai/prompts/`.
   - Migrate `content_router`, `moment_discovery`, and refactored `creative_director` into `agents/`.
   - Encapsulate deterministic clip workflows (`enhance_clip`, `review_existing_clips`, `clip_agent_manual`, `moment_finder` render runner) into `workers/`.
   - Build the Supervisor, `planning_engine`, and state machine in `orchestration/`.
4. **Phase 4 — Interface, Docs & Tests (`dashboard/`, `docs/`, `scripts/`, `tests/`)**
   - Move `dashboard_server.py` and `dashboard_ui.html` into `dashboard/`.
   - Split and migrate existing root `test_*.py` suites into `tests/unit/`, `tests/integration/`, and `tests/agent_tests/`.
   - Archive/relocate historical reports and guides into `docs/` while keeping `README.md` at root.

---

## 4. Backward Compatibility Strategy

1. **Root CLI Entry Points Preserved:** Existing root Python entry points (`coordinator.py`, `dashboard.py`, `moment_finder.py`, `enhance_clip.py`, `scene_composer.py`, `render_scene_composition.py`, `review_existing_clips.py`, `clip_agent_manual.py`) will remain runnable from the project root—either untouched during early phases or as thin compatibility shims importing and delegating to V2 modules once migrated.
2. **Batch Launchers Preserved:** All `.bat` launchers (`start_here.bat`, `start_dashboard.bat`, `run_coordinator.bat`, `run_full_video_pipeline.bat`, `run_manual_trim.bat`, `run_moment_finder.bat`, `render_scene_composition.bat`, `check_setup.bat`, `setup_transcriber.bat`) will continue to work without requiring users to change how they invoke workflows.
3. **Transitional Package Shims:** During migration, `production/*.py` and existing root module exports (such as `moment_finder.probe_video`, `moment_finder.Segment`, etc., imported by tests and sibling modules) will re-export migrated symbols so existing imports do not break prematurely.
4. **Runtime Data & Contract Compatibility:** Existing `workspace/jobs/<job_id>/` directory layouts, `orchestrator_state.db`, `assets/asset_manifest.csv`, `tools/`, and `models/` paths remain unchanged, and `contracts/` preserves existing JSON serialization schemas (`job_manifest.json`, `video_analysis.json`, `edit_plan.json`, `quality_report.json`).
