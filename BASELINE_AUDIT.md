# Baseline Audit — Memecoin Clipping Agent (V1.4.2 + Enhance Milestone)

**Project Root:** `D:\clipping agent\memecoin_clipping_agent_v1_4_2`  
**Target Environment:** Windows 11, 7 GB RAM, zero-budget local processing (no paid APIs or cloud inference).

---

## 1. Existing Python Modules & Reusable Functions

| Module | Role | Key Reusable Functions |
|---|---|---|
| `moment_finder.py` | Full-video local transcription (Whisper.cpp), heuristic moment ranking, dynamic ASS/SRT captioning, vertical rendering, and V1.4 scene plan generation | `probe_video()`, `require_tool()`, `windows_free_memory_mb()`, `parse_srt()`, `transcribe_video()`, `score_candidate()`, `build_candidates()`, `add_boundary_handles()`, `write_clip_ass()`, `write_clip_srt()`, `build_video_filter()`, `build_audio_filter()`, `render_candidate()`, `should_burn_generated_captions()` |
| `clip_agent_manual.py` | Standalone manual timestamp trimmer to 1080x1920 vertical MP4 | `parse_time()`, `probe_video()`, `choose_segment()`, `build_filter()`, `render_video()` |
| `review_existing_clips.py` | V1.4.1/V1.4.2 entry point to inspect already-rendered MP4s without rerunning moment selection | `discover_mp4_inputs()`, `load_optional_transcript()`, `make_whole_clip_candidate()`, `review_clip()` |
| `scene_composer.py` | FFmpeg `scdet` scene-change detection, thumbnail extraction, keyword-based visual cues, approved asset matching, pacing assessment, and HTML/CSV/JSON storyboard generation | `detect_scene_changes()`, `parse_scd_metadata()`, `build_scene_intervals()`, `suggest_visual_treatment()`, `load_approved_assets()`, `match_supporting_assets()`, `assess_scene_pacing()`, `write_scene_composition_plan()` |
| `render_scene_composition.py` | Validated deterministic compositor for `keep_source`, `asset_overlay`, and `broll_with_speaker_inset`, with lossless concat and audio polish | `read_approved_assets()`, `ensure_render_columns()`, `validate_rows()`, `_smooth_zoom_filter()`, `_alpha_fade_filter()`, `build_audio_polish_filter()`, `render_one_scene()`, `concat_video_only()`, `mux_original_audio()`, `render_plan()` |
| `enhance_clip.py` | Autonomous "Enhance Existing Clip" pipeline for user-supplied short MP4s (preserves existing subtitles, levels audio, applies subtle motion, runs QA) | `analyze_audio()`, `_subdivide_long_interval()`, `_target_dimensions()`, `build_editing_plan()`, `render_edit_segment()`, `mux_leveled_audio()`, `verify_enhanced_output()`, `enhance_clip()` |

### Batch Launchers
- `start_here.bat` — Interactive menu (Option 1: `review_existing_clips.py`, Option 2: `render_scene_composition.py`, Option 3: `moment_finder.py`, Option 4: `check_setup.bat`).
- `run_moment_finder.bat`, `run_full_video_pipeline.bat`, `run_manual_trim.bat`, `render_scene_composition.bat`, `check_setup.bat`, `setup_transcriber.bat`, `setup_transcriber.ps1`.

---

## 2. Current Architecture
The codebase currently operates as **three loosely coupled CLI workflows** rather than a unified multi-agent production system:
1. **Automatic Full-Video Pipeline (`moment_finder.py`)**: Extracts 16 kHz WAV → runs `whisper-cli.exe` → ranks candidate spans via transcript heuristics → optionally calls `scene_composer.write_scene_composition_plan()` → renders vertical MP4s + `.ass`/`.srt` into `output/<source_stem>/`.
2. **Existing-Clip Review & Composition (`review_existing_clips.py` → `scene_composer.py` → `render_scene_composition.py`)**: Detects scene cuts on an already-rendered clip → builds `scene_storyboard.html` and `scene_review.csv` → user manually edits CSV & `assets/asset_manifest.csv` → renders composed MP4 into `scene_composition/rendered/`.
3. **Autonomous Short-Clip Enhancer (`enhance_clip.py`)**: Analyzes video/scenes/audio of a supplied short MP4 → builds `editing_plan.json` (preserving existing subtitles) → renders `CRF 18` H.264 segments with subtle zoom and `-14 LUFS` audio leveling → verifies output in `quality_report.json`.

---

## 3. Existing Test Coverage
Five `unittest` modules cover unit logic and real FFmpeg/FFprobe integration (41 tests total):
- `test_caption_engine.py` (15 tests): ASS timestamps, dynamic word highlighting, subtitle safety guards, boundary snapping, candidate start preference, audio/video filter graphs.
- `test_scene_composer.py` (7 tests): `scdet` parsing, interval merging, crypto cue matching, synonym/plural asset matching, pacing assessment.
- `test_review_existing_clips.py` (5 tests): MP4 discovery, optional SRT loading, whole-clip candidate wrapping.
- `test_render_scene_composition.py` (10 tests): CSV column upgrades, dual human-approval validation, `keep_source`, `asset_overlay`, `broll_with_speaker_inset`, subtle zoom, audio restoration.
- `test_enhance_clip.py` (4 tests): silence-aligned beat splitting, native vertical resolution preservation, subtitle preservation, end-to-end render + QA.

---

## 4. Missing Functionality (Relative to Professional Edition)
- **No central coordinator or unified job workspace:** Each script writes to ad-hoc folders (`output/<stem>/`, `enhanced/<stem>/`, `workspace/`).
- **No shared typed data contracts:** Modules pass raw `dict`s and `SimpleNamespace`s rather than validated schemas for Job Manifest, Video Analysis, Edit Plan, Render Config, Quality Report, and User Feedback.
- **No Style Memory:** No persistent storage for user feedback, style profiles, or past quality issues.
- **No dedicated Creative Director / Specialist layer yet:** Kinetic typography, animated titles/lower thirds, animated chart/number callouts, split-screen layouts, and speaker-aware reframing are not yet modularized.
- **Incomplete Quality Inspector checks:** `verify_enhanced_output()` checks dimensions, duration, audio levels, and subtitle streams, but does not yet check black frames or full caption timing / missing asset audits.
- **No semantic video understanding:** Visual cues are deterministic keyword/regex rules (transparent and fast, not semantic AI).

---

## 5. Performance Risks (7 GB RAM Windows 11)
1. **Local Whisper transcription:** `whisper-cli.exe` on long videos can consume significant memory; mitigated via `ggml-tiny.en-q5_1.bin` quantized model, `-t 2`, and `windows_free_memory_mb()` pre-flight warning.
2. **H.264 `CRF 18 -preset medium` encoding:** Higher quality than `veryfast -crf 20`, but slower on CPU; mitigated by `-threads 2` and per-segment encoding followed by lossless `-c:v copy` concatenation.
3. **Multi-stream FFmpeg filtergraphs:** Avoid chaining `xfade` across many simultaneous decoded streams in one FFmpeg process (high RAM spike); keep per-segment rendering + stream-copy concat.

---

## 6. Dependencies
- **Python:** 3.15 (standard library: `argparse`, `csv`, `ctypes`, `dataclasses`, `datetime`, `html`, `json`, `pathlib`, `re`, `shutil`, `subprocess`, `uuid`).
- **Installed Python packages:** `numpy 2.5.4`, `Pillow 13.0.0` (`cv2` / OpenCV is **not** installed and is not required for Milestone 1).
- **External local binaries:** `ffmpeg` (8.1.1, with `libass` and `scdet` filters), `ffprobe`, `tools/whisper-cli.exe` + `models/ggml-tiny.en-q5_1.bin`.
- **Paid APIs / Cloud Services:** None (0).
