# Task 03 Report — Creative Director V1

## 1. Files Created or Modified
- **Created:** `production/creative_director.py` (`create_edit_plan()` and deterministic strategy builders)
- **Created:** `test_creative_director.py` (6 tests: 5 unit tests + 1 end-to-end automatic/manual coordinator integration test)
- **Modified:** `production/contracts.py` (extended `EditPlan` and `EditSegmentPlan` with Task 03 fields + `EditPlan.load()`)
- **Modified:** `coordinator.py` (integrated `create_edit_plan()` into `run_automatic_mode()` and `run_manual_mode()`, saving `edit_plan/edit_plan.json` and reporting it in `job_report.json`)
- **Modified:** `PROJECT_STATUS.md` (updated milestone and test status)

## 2. Creative Director Architecture
`production/creative_director.py` implements an explainable, zero-budget planning engine with `create_edit_plan(video_analysis, campaign_brief=None, user_preferences=None, ...) -> EditPlan`.
- Accepts `VideoAnalysis`, `dict`, or `Path` to `video_analysis.json`.
- Reuses existing deterministic helpers: `moment_finder.HOOK_PATTERNS` / `VALUE_TERMS` / `TOPIC_TERMS` / `parse_subtitles()`, `scene_composer.build_scene_intervals()` / `suggest_visual_treatment()` / `load_approved_assets()` / `match_supporting_assets()` / `assess_scene_pacing()`, and `enhance_clip._target_dimensions()` / `_subdivide_long_interval()`.
- Exposes `reasoning_provider = "deterministic_local_rules_v1"` on `EditPlan` so a future optional local/AI reasoning provider can plug in without changing the contract.

## 3. How It Uses `video_analysis.json`
- Reads `duration_seconds`, `width`, `height`, `fps`, `video_codec`, `audio_codec`, `has_audio`, `audio_streams`, `audio_mean_volume_db`, `audio_max_volume_db`, `subtitle_streams`, `detected_cuts`, `detected_silences`, and `transcript_path`.
- Loads transcript segments from `transcript_path` when not passed in-memory, and records all observed metrics in `verified_evidence`.

## 4. How It Makes Editing Decisions
- **Content & Hook Strategy:** Scores transcript segments using `HOOK_PATTERNS`, question marks, numeric stats, `VALUE_TERMS`, and `TOPIC_TERMS` to select the strongest authentic quote with exact `source_start`/`source_end` timestamps (never inventing words). Detects repeated phrases as weak sections. When transcript is missing, marks `hook_recommendation["status"] = "unknown"` and `strongest_message = "unknown"`.
- **Pacing Strategy:** Combines `detected_cuts` and `detected_silences` via `build_scene_intervals()` and `_subdivide_long_interval()`, flagging static beats `>= 4.5s`, long silences `>= 0.7s` (for future trimming), and natural pauses `0.35s–0.7s`.
- **Caption Strategy:** Preserves existing subtitles in `manual` mode (`add_new_captions=False`), allows dynamic `.ass`/`.srt` captions in `automatic` mode, and flags high-signal emphasis phrases and sentence-end caption breaks using exact speaker words.
- **Visual Strategy:** Recommends framing (`blur_backdrop`, `native_vertical`, `black`) and subtle zoom styles; suggests `asset_overlay` or `broll_with_speaker_inset` only when explicitly approved assets in `assets/asset_manifest.csv` match transcript keywords.
- **Audio Strategy:** Evaluates `audio_mean_volume_db` and `audio_max_volume_db` to recommend `-14 LUFS` normalization, quiet-audio boost (`< -22 dB`), or peak limiting (`> -1.0 dB`), or marks loudness `"unknown"` when measurements are absent.
- **Campaign Compliance:** Checks `mandatory_messages`, `required_disclaimers`, `cta`, and `prohibited_claims` against the transcript when a `campaign_brief` is supplied, emitting structured `risk_flags` without inventing brief facts.

## 5. How `edit_plan.json` Is Structured
`EditPlan` (`schema_version="1.0.0"`) contains:
- `source_info`, `editing_objective`, `creative_direction`
- `content_strategy`, `hook_recommendation`
- `segments` (`list[EditSegmentPlan]` with `confidence`, `evidence`, `executable_today`, `required_tool_or_specialist`)
- `pacing_instructions`, `caption_instructions`, `visual_instructions`, `audio_instructions`, `audio_policy`
- `campaign_compliance`, `cta_instructions`, `risk_flags`
- `verified_evidence`, `uncertain_observations`, `confidence_and_uncertainty`, `execution_compatibility`

## 6. Coordinator Integration
- Both `run_automatic_mode()` and `run_manual_mode()` in `coordinator.py` run `analyze_video()`, pass `understanding.analysis` (plus transcript segments and candidates) to `create_edit_plan()`, save `job.edit_plan_dir / "edit_plan.json"`, and record `"edit_plan"` in `job.json["outputs"]` and `reports/job_report.json`.
- Rendering behavior in `moment_finder.py` and `enhance_clip.py` is unchanged; `edit_plan.json` is an advisory planning artifact.

## 7. Tests Executed and Actual Results
- **Command:** `py -m unittest discover -p "test_*.py" -v`
- **Result:** **Ran 60 tests in 122.723s — `OK`** (54 existing tests + 6 new tests in `test_creative_director.py`).

## 8. Current Limitations
- Deterministic keyword/heuristic scoring only; no semantic visual frame understanding (`scdet` detects visual cuts only).
- Repeated-phrase detection is exact normalized-line matching, not semantic paraphrase detection.
- Without a transcript, content, hook, and caption emphasis decisions are marked `unknown`.

## 9. Execution Compatibility
- **Executable today by existing tools:**
  - Vertical reframing (`blur_backdrop`, `native_vertical`, `black`)
  - Subtle push-in zoom (`gentle_push_in`, `broll_push_in`)
  - `-14 LUFS` `loudnorm` + `highpass` + fade audio polish
  - Approved `asset_overlay` and `broll_with_speaker_inset` composition
  - Dynamic `.ass` / `.srt` caption burn-in in automatic mode
- **Requires future specialists:**
  - Automatic silence trimming (`future_silence_trimmer`)
  - Kinetic typography / word-emphasis styling (`future_kinetic_caption_specialist`)
  - Speaker-aware smart reframing
  - Automated CTA endcards and disclaimer overlays (`future_cta_endcard_specialist`)
