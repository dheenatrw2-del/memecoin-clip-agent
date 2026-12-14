# Task 02 Audit — Execution Flow, `video_analysis.json`, Duplicate Processing, Tests & Engineering Decision

*Inspection-only audit of `d:\clipping agent\memecoin_clipping_agent_v1_4_2`. No application source code was modified.*

---

## 1. Actual Execution Flow

Entry point for both modes is `coordinator.main()` → `coordinator.run_job()` ([coordinator.py](file:///d:/clipping%20agent/memecoin_clipping_agent_v1_4_2/coordinator.py#L228-L286)), which:
1. Calls `production.job_workspace.create_job_workspace()` ([job_workspace.py](file:///d:/clipping%20agent/memecoin_clipping_agent_v1_4_2/production/job_workspace.py#L106-L140)) → creates `workspace/jobs/<job_id>/` and `job.json` (`status="created"`).
2. Transitions `job.json` to `"running"`.
3. Calls `moment_finder.require_tool("ffmpeg")` and `moment_finder.require_tool("ffprobe")`.
4. Dispatches to either `run_automatic_mode()` or `run_manual_mode()`.

### A. Automatic Mode (`coordinator.run_automatic_mode`, `coordinator.py:68-171`)

| Step | Function Called | Analysis / Work Performed | Data Returned | Where Stored | Downstream Consumers |
|---|---|---|---|---|---|
| 1 | `moment_finder.probe_video(ffprobe, source)` (`moment_finder.py:128`) | FFprobe query for duration, width, height, `has_audio`, and subtitle stream metadata | `dict`: `duration`, `width`, `height`, `has_audio`, `subtitle_streams` | In-memory `info` dict | `run_automatic_mode` (audio guard, `VideoAnalysis`, boundary handles, render `has_audio`) |
| 2a | *(If `--transcript` passed)* `shutil.copy2()` (`coordinator.py:88-95`) | Copies supplied `.srt` | `active_transcript: Path` | `job.transcripts_dir/<name>.srt` | `mf.parse_srt()` |
| 2b | *(If no `--transcript`)* `moment_finder.transcribe_video()` (`moment_finder.py:185`) | Extracts 16 kHz mono WAV via FFmpeg, runs `whisper-cli.exe` (`-ml 1 -osrt`) | `transcript_srt: Path` | `job.transcripts_dir/<stem>_audio_16k.wav` and `<stem>_transcript.srt` | `mf.parse_srt()` |
| 3 | `moment_finder.parse_srt(active_transcript)` (`moment_finder.py:103`) | Parses `.srt` timestamps and cleaned text | `list[Segment]` | In-memory `segments` | `build_candidates`, `write_analysis_files`, `write_scene_composition_plan`, `add_boundary_handles`, `write_clip_ass`, `write_clip_srt` |
| 4 | `moment_finder.build_candidates()` (`moment_finder.py:412`) | Scores and selects non-overlapping candidate spans | `list[Candidate]` | In-memory `candidates` | `write_analysis_files`, `write_scene_composition_plan`, render loop |
| 5 | `moment_finder.write_analysis_files()` (`moment_finder.py:441`) | Groups words into readable transcript chunks; formats candidate CSV & JSON | `(transcript_txt, csv_out, plan_out)` | `job.analysis_dir/<stem>_transcript.txt`, `_clip_candidates.csv`, `_clip_plan.json` | Recorded in `job.json["outputs"]` (no code reads them back) |
| 6 | `VideoAnalysis(...).save()` (`coordinator.py:112-120`) | Serializes partial metadata + `transcript_path` | `Path` | `job.analysis_dir/video_analysis.json` | **None** (write-only) |
| 7 | *(Unless `--no-scene-plan`)* `scene_composer.write_scene_composition_plan()` (`scene_composer.py:314`) | Runs `detect_scene_changes()` (FFmpeg `scdet`), builds intervals, extracts midpoint JPEGs, matches cues/assets, assesses pacing | `dict` (`storyboard`, `csv`, `json`) | `job.edit_plan_dir/workspace/scene_change_metadata.txt` and `scene_composition/` (`thumbnails/`, `scene_composition_plan.json`, `scene_review.csv`, `scene_storyboard.html`) | Recorded in `job.json["outputs"]`; `render_scene_composition.py` can later consume the CSV/JSON if invoked manually |
| 8 | *(Unless `--no-render`)* `mf.add_boundary_handles()`, `mf.write_clip_ass()`, `mf.render_candidate()`, `mf.write_clip_srt()` (`coordinator.py:138-158`) | Snaps clip handles to sentence boundaries, generates ASS/SRT captions, renders vertical 1080x1920 MP4s with `loudnorm` | Rendered clip files | `job.final_dir/clip_<rank>_<start>s_vertical_1080x1920.mp4` (`.ass`, `.srt`) | Recorded in `job.json["outputs"]["rendered_clips"]` |
| 9 | `job.transition("completed")` & `coordinator.write_job_report()` | Updates `job.json` and writes summary report | `Path` | `job/job.json`, `job.reports_dir/job_report.json` | User / CLI output |

### B. Manual Mode (`coordinator.run_manual_mode`, `coordinator.py:174-225`)

| Step | Function Called | Analysis / Work Performed | Data Returned | Where Stored | Downstream Consumers |
|---|---|---|---|---|---|
| 1 | `RenderConfig(framing=framing).save()` (`coordinator.py:182`) | Validates and writes render config | `Path` | `job.edit_plan_dir/render_config.json` | **None** (not passed to `enhance_clip()`) |
| 2 | `enhance_clip.enhance_clip(source, output_dir=job.drafts_dir, ...)` (`enhance_clip.py:455`) | **2a.** `mf.probe_video(ffprobe, source)`<br>**2b.** `ec.analyze_audio(ffmpeg, source, has_audio)` (`volumedetect` + `silencedetect`)<br>**2c.** `sc.detect_scene_changes(ffmpeg, source, work_dir)` (`scdet`)<br>**2d.** `review_existing_clips.load_optional_transcript(source)` (sidecar `<source>.srt` only)<br>**2e.** `sc.load_approved_assets(project_dir)`<br>**2f.** `ec.build_editing_plan(...)` (subdivides intervals at silences, matches cues/assets, assigns zoom)<br>**2g.** `ec.render_edit_segment()` + `concat_video_only()` + `ec.mux_leveled_audio()` (`loudnorm`)<br>**2h.** `ec.verify_enhanced_output()` (re-runs `probe_video()` + `analyze_audio()` on rendered MP4) | `dict`: `{"video": Path, "plan": Path, "report": Path}` | Initially written in `job.drafts_dir` (`_work/` deleted after QA); `coordinator.py` moves them to `job.final_dir/<stem>_enhanced.mp4`, `job.edit_plan_dir/editing_plan.json`, `job.reports_dir/quality_report.json` | `coordinator.py` reads `editing_plan.json` and `quality_report.json` to populate `VideoAnalysis` and `QualityReport` |
| 3 | `VideoAnalysis(...).save()` (`coordinator.py:202-210`) | Reads `plan_data["source_info"]` and writes `VideoAnalysis` | `Path` | `job.analysis_dir/video_analysis.json` | **None** (write-only) |
| 4 | `QualityReport(...).save(qa_dest)` (`coordinator.py:212-218`) | Wraps `quality_report.json` in `QualityReport` schema | `Path` | `job.reports_dir/quality_report.json` | Recorded in `job.json["outputs"]` |
| 5 | `job.transition("completed")` & `coordinator.write_job_report()` | Updates `job.json` and writes summary report | `Path` | `job/job.json`, `job.reports_dir/job_report.json` | User / CLI output |

---

## 2. Investigation of `video_analysis.json`

- **Does it exist at runtime?** **Yes.** Confirmed both in code (`coordinator.py:120, 210`) and in the executed integration test `test_manual_mode_end_to_end_inside_job_workspace` (`test_coordinator.py:161`).
- **Which function creates it?** `VideoAnalysis(...).save(job.analysis_dir / "video_analysis.json")` called directly inside `coordinator.run_automatic_mode()` (`coordinator.py:112-120`) and `coordinator.run_manual_mode()` (`coordinator.py:202-210`).
- **Written in both modes?** **Yes.**
- **Same schema?** **Yes** — both instantiate `production.contracts.VideoAnalysis` (`production/contracts.py:71-97`).
- **Populated vs. missing fields by mode:**

| `VideoAnalysis` Field | Automatic Mode (`coordinator.py:112-120`) | Manual Mode (`coordinator.py:202-210`) |
|---|---|---|
| `source_video` | Populated | Populated |
| `duration_seconds` | Populated | Populated |
| `width` | Populated | Populated |
| `height` | Populated | Populated |
| `has_audio` | Populated | Populated |
| `fps` | **Missing (`None`)** | **Missing (`None`)** |
| `audio_mean_volume_db` | **Missing (`None`)** | Populated |
| `audio_max_volume_db` | **Missing (`None`)** | Populated |
| `subtitle_streams` | Populated | **Missing (`[]`)** |
| `detected_cuts` | **Missing (`[]`)** *(even when `scene_composer` ran)* | **Missing (`[]`)** *(even though `enhance_clip` detected `cuts`)* |
| `detected_silences` | **Missing (`[]`)** | **Missing (`[]`)** *(even though `enhance_clip` detected `silences`)* |
| `transcript_path` | Populated | **Missing (`None`)** *(even if sidecar `.srt` was used)* |

- **Does any downstream component read it?** **No.** Searching all `.py` files for `video_analysis` shows only the two `.save(...)` calls in `coordinator.py` and the existence assertion in `test_coordinator.py:161`.
- **Report vs. shared analysis data:** Currently it is **strictly a write-only report artifact**, not shared analysis data consumed by downstream planners or renderers.

---

## 3. Audit of Duplicate Processing

| Operation | Where Repeated | Necessary or Avoidable? | Reuse Opportunity |
|---|---|---|---|
| **FFprobe metadata extraction** | `enhance_clip.py` runs `probe_video(ffprobe, source)` on input (`L478`) and again on rendered output in `verify_enhanced_output()` (`L422`). `moment_finder.probe_video()` and `clip_agent_manual.probe_video()` also duplicate FFprobe logic. | Output probe in QA is **necessary** (verifies rendered file). Input probe in `enhance_clip()` is **avoidable** if called from a coordinator that already probed the source. | Accept optional pre-probed `video_info` in `enhance_clip()` (or run one unified probe in a Video Understanding step and pass it in). |
| **Whisper transcription & WAV extraction** | `moment_finder.transcribe_video()` (`L185-L226`) unconditionally extracts `<stem>_audio_16k.wav` and runs `whisper-cli.exe` whenever `--transcript` is not passed, even if `job.transcripts_dir` (or workspace) already has a matching `.srt`. `run_manual_mode()` only checks `<source>.srt`, ignoring `job.transcripts_dir`. | **Avoidable** when a valid `.srt` already exists in the job workspace or alongside the source. | Check for an existing non-empty `.srt` in `job.transcripts_dir` / sidecar before extracting WAV and running Whisper. |
| **Audio analysis (`volumedetect` + `silencedetect`)** | `enhance_clip.py` runs `analyze_audio()` on input (`L483`) and on output in `verify_enhanced_output()` (`L423`). Automatic mode does **not** run `analyze_audio()` at all. | Output audio check in QA is **necessary**. Input audio analysis is not duplicated within a single run, but is missing from automatic mode. | Allow `enhance_clip()` to accept pre-computed `AudioAnalysis`, and optionally run `analyze_audio()` once in the unified analysis pass. |
| **Scene detection (`scdet`)** | In automatic mode, `scene_composer.write_scene_composition_plan()` runs `detect_scene_changes()` on the full source video (`L331`), writing `scene_change_metadata.txt` under `edit_plan/workspace/`, but `VideoAnalysis` does not receive those cuts. If `review_existing_clips.py` or `enhance_clip.py` is later run on a rendered clip, `scdet` runs again on that clip. | Running `scdet` on a newly rendered clip is **necessary** (timestamps differ from full source), but discarding `cuts` instead of storing them in `VideoAnalysis` is **avoidable**. | Accept optional `cuts` in `build_editing_plan()` / `write_scene_composition_plan()`, and persist `detected_cuts` into `VideoAnalysis`. |

---

## 4. Audit of Tests

### Full Test Run Executed
Command: `py -m unittest discover -p "test_*.py" -v`
Result: **Ran 49 tests in 56.412s — `OK`** (0 failures, 0 errors, 0 skipped).

| Audit Topic | Existing Tests | Coverage Assessment |
|---|---|---|
| **Video metadata** | `test_manual_mode_end_to_end_inside_job_workspace` (`test_coordinator.py:144`), `test_enhance_clip_renders_and_passes_qa` (`test_enhance_clip.py:60`) | Tested indirectly via real FFprobe calls on synthetic MP4s; no dedicated unit test for `probe_video()`. |
| **FPS and codec extraction** | **None** | Not tested (and FPS / video+audio codecs are not extracted by `moment_finder.probe_video()`). |
| **Transcription & timestamps** | `test_whisper_transcription_requests_word_timestamps`, `test_word_segments_are_grouped_and_active_word_changes`, `test_phrase_level_source_is_split_with_estimated_word_times`, `test_ass_timestamp`, `test_ass_is_written_with_clip_relative_time` (`test_caption_engine.py`) | Well-covered for Whisper CLI flags (`-ml 1`), word segmentation, and ASS timestamps. |
| **SRT / VTT handling** | `test_load_matching_srt`, `test_no_srt_is_allowed` (`test_review_existing_clips.py`) | SRT sidecar loading tested; **no VTT tests** (VTT is not supported). |
| **Scene detection** | `test_parse_and_cluster_scene_changes`, `test_scene_intervals_keep_outer_bounds`, `test_short_transient_interval_is_merged` (`test_scene_composer.py`) | Unit tests cover `parse_scd_metadata()` and `build_scene_intervals()`; real FFmpeg `scdet` runs in `test_enhance_clip_renders_and_passes_qa` and `test_manual_mode_end_to_end_inside_job_workspace`. |
| **Audio analysis** | `test_subdivide_long_interval_prefers_silence_midpoints` (`test_enhance_clip.py:24`), `test_audio_filter_includes_polish_and_fades` (`test_caption_engine.py:134`) | Silence-based beat splitting tested with mock `AudioAnalysis`; real FFmpeg `volumedetect`/`silencedetect` runs in `test_enhance_clip_renders_and_passes_qa`. |
| **`VideoAnalysis` construction** | `test_shared_contract_validation` (`test_coordinator.py:74-87`) | Only tests instantiating `VideoAnalysis` with minimal fields and `.to_dict()["width"] == 1080`. |
| **Coordinator integration** | `test_automatic_and_manual_dispatch_with_mocks` (`test_coordinator.py:121`), `test_manual_mode_end_to_end_inside_job_workspace` (`test_coordinator.py:144`) | Manual mode has a real FFmpeg end-to-end test; **automatic mode is only tested with mocks** (`run_automatic_mode` is mocked). |
| **JSON output consistency** | `test_manual_mode_end_to_end_inside_job_workspace` (`test_coordinator.py:161`) checks `(job.analysis_dir / "video_analysis.json").is_file()` only | **No test** validates the contents or cross-mode field consistency of `video_analysis.json`. |

---

## 5. Final Engineering Decision

1. **What parts of Task 2 already work?**
   - `moment_finder.probe_video()` (duration, resolution, `has_audio`, subtitle streams).
   - `moment_finder.transcribe_video()`, `parse_srt()`, and `normalize_word_segments()` (local Whisper `-ml 1` + SRT parsing).
   - `scene_composer.detect_scene_changes()`, `build_scene_intervals()`, and `_extract_thumbnail()` (FFmpeg `scdet` + midpoint thumbnails).
   - `enhance_clip.analyze_audio()` (FFmpeg `volumedetect` + `silencedetect`).
   - `production.contracts.VideoAnalysis` dataclass schema and `.save()`/`.to_dict()`.

2. **What parts exist but are not integrated?**
   - `VideoAnalysis` has fields (`fps`, `audio_mean_volume_db`, `audio_max_volume_db`, `detected_cuts`, `detected_silences`, `transcript_path`, `subtitle_streams`) that are only partially populated by `coordinator.py` and never populated consistently across modes.
   - `enhance_clip.py` computes `cuts` and `audio_info.silences`, and `scene_composer.py` computes `cuts`, but neither returns or writes them into `VideoAnalysis`.
   - `enhance_clip.analyze_audio()` is not called in automatic mode.

3. **What parts are genuinely missing?**
   - A central `VideoUnderstanding` / `analyze_video()` module (e.g., `production/video_understanding.py`) that runs metadata, audio, scene, and optional transcript/SRT/VTT discovery once and returns a complete `VideoAnalysis`.
   - FPS (`avg_frame_rate`) and video/audio codec extraction in `moment_finder.probe_video()` (and corresponding fields on `VideoAnalysis` if codecs are needed).
   - `.vtt` subtitle parsing support.
   - Downstream consumption of `video_analysis.json` (and optional pre-computed inputs in `enhance_clip()` / `scene_composer()` to skip duplicate probing/detection).
   - Tests asserting `video_analysis.json` field completeness and cross-mode consistency.

4. **What should be reused rather than rebuilt?**
   - Reuse `moment_finder.probe_video()` (extend it with `avg_frame_rate` and video/audio codec), `moment_finder.transcribe_video()` / `parse_srt()`, `enhance_clip.analyze_audio()`, `scene_composer.detect_scene_changes()`, and `production.contracts.VideoAnalysis`.
   - Reuse FFmpeg (`scdet`, `volumedetect`, `silencedetect`), FFprobe, and `whisper-cli.exe` — zero new dependencies or paid APIs.

5. **What is the smallest implementation needed to complete Task 2?**
   - Extend `moment_finder.probe_video()` to parse `avg_frame_rate` -> `fps` and video/audio `codec_name`, and add a lightweight `.vtt` fallback to `parse_srt()` (or `parse_subtitles()`).
   - Create one small module `production/video_understanding.py` with `analyze_video(...) -> VideoAnalysis` that calls `probe_video()`, `analyze_audio()`, `detect_scene_changes()`, and resolves/loads an existing `.srt`/`.vtt` (or runs `transcribe_video()` when requested), saving a complete `analysis/video_analysis.json`.
   - Have `coordinator.py` call `analyze_video()` before mode dispatch and pass the resulting `VideoAnalysis` / pre-computed `cuts` & `audio_info` into `run_automatic_mode()` and `run_manual_mode()` (via optional parameters on `enhance_clip()` / `write_scene_composition_plan()`).
   - Add unit tests verifying `VideoAnalysis` field population, FPS/codec extraction, VTT parsing, and cross-mode `video_analysis.json` consistency.

6. **What should explicitly remain outside Task 2?**
   - Semantic AI / VLM vision understanding, cloud APIs, or new binary/Python dependencies.
   - Creative Director / EditPlan redesign, kinetic typography, or new rendering effects (Milestone 3+).
   - Quality Inspector expansions (black-frame detection, caption-overlap audits) and Style Memory persistence.

---

## 6. Implementation Results (Task 02 Completed)

### Files Created / Modified
- **Created:** `production/video_understanding.py` (`analyze_video()`, `VideoUnderstandingResult`, `_resolve_transcript()`, `_find_reusable_transcript()`)
- **Created:** `test_video_understanding.py` (5 tests: 4 unit tests + 1 end-to-end automatic/manual FFmpeg integration test)
- **Modified:** `production/contracts.py` (`VideoAnalysis` extended with `video_codec`, `audio_codec`, `audio_streams`, `transcript_source`, `analyzed_at`, and `load()`)
- **Modified:** `moment_finder.py` (`probe_video()` now extracts `fps`, `video_codec`, `audio_codec`, `audio_streams`; added `parse_vtt()`, `parse_subtitles()`, and `MM:SS.mmm` support in `parse_timestamp()`)
- **Modified:** `review_existing_clips.py` (`load_optional_transcript()` now supports `.srt` and `.vtt` sidecars via `parse_subtitles()`)
- **Modified:** `scene_composer.py` (`write_scene_composition_plan()` accepts `precomputed_cuts` to skip duplicate `scdet`)
- **Modified:** `enhance_clip.py` (`enhance_clip()` accepts `precomputed_video_info`, `precomputed_audio_info`, `precomputed_cuts`, and `precomputed_transcript`)
- **Modified:** `coordinator.py` (both `run_automatic_mode()` and `run_manual_mode()` call `analyze_video()` and pass precomputed results downstream)

### Verification
- Command: `py -m unittest discover -p "test_*.py" -v`
- Result: **Ran 54 tests in 78.070s — `OK`** (all 49 existing tests + 5 new `test_video_understanding.py` tests passed).
