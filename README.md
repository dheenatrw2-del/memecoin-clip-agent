
# Memecoin Clipping Agent V1.4.2 — Approved Scene Composition Renderer

V1.4.2 extends the V1.4.1 scene-review workflow. It does **not** rerun moment selection or transcription when you start from an existing V1.3.x clip.

## What is new

- A composition renderer that reads the V1.4 scene review CSV.
- Three rendering modes per detected scene:
  - `keep_source` — preserve the original scene (default).
  - `asset_overlay` — place a user-approved visual as a small inset over the original clip.
  - `broll_with_speaker_inset` — use user-approved B-roll as the background and keep the original clip in a smaller picture-in-picture window.
- Original clip audio is restored after scene assembly. Supporting-asset audio is ignored.
- A supporting asset must be approved in both the scene CSV and `assets/asset_manifest.csv`.
- The renderer validates scene times, allowed modes, filenames and approvals before rendering.
- Existing V1.4.1 plans are supported: if the JSON has no absolute source-video path, the renderer asks for the existing MP4.

## Recommended workflow

### A. Create or open a storyboard from an existing clip

1. Run `start_here.bat`.
2. Choose **1 — Review clips ALREADY rendered by V1.3.x**.
3. Paste a previously rendered V1.3.x MP4 path or its containing folder.
4. Open the generated `scene_storyboard.html`.
5. Open `scene_review.csv` beside the storyboard.

### B. Edit the scene plan

Open `scene_review.csv` in Excel or Notepad. The new composition columns are:

| Column | Values | Meaning |
|---|---|---|
| `render_mode` | `keep_source`, `asset_overlay`, `broll_with_speaker_inset` | What the renderer should do for this scene |
| `asset_filename` | Exact filename from this project's `assets` folder | Supporting image or video to use |
| `asset_position` | `top_right`, `top_left`, `bottom_right`, `bottom_left` | Position for `asset_overlay` |
| `human_approved` | `yes` or `no` | Confirm you've checked this visual and its usage permission |

Default is `keep_source`, with no asset inserted.

### C. Add a supporting visual (optional)

1. Put an image/video you own or have permission to use in this project's `assets` folder.
2. Copy `assets/asset_manifest_template.csv` to `assets/asset_manifest.csv`.
3. Add one row per asset. Set `approved=yes` only after checking its accuracy and usage rights.
4. In the relevant scene row in `scene_review.csv`, set `render_mode` to `asset_overlay` or `broll_with_speaker_inset`, set `asset_filename` to the exact filename and `human_approved=yes`.

Both approvals are required. A keyword match is only a suggestion; it does not prove that a visual supports a spoken claim. Do not use fake portfolio screenshots or fabricated profit evidence.

### D. Render the edited video

1. Run `start_here.bat`.
2. Choose **2 — Render a reviewed scene composition plan**.
3. Paste the path to `scene_composition_plan.json`.
4. For older V1.4.1 plans, paste the existing rendered MP4 when requested.
5. The finished MP4 and `composition_render_report.json` are saved in `scene_composition/rendered/`.

You can also double-click `render_scene_composition.bat`.

## What this version does not do

- It does not automatically understand the semantic meaning of each frame.
- It does not automatically download or invent B-roll.
- It does not choose an asset without human approval.
- It does not add new captions; it preserves the existing clip and its original audio. This avoids adding a second subtitle layer over your already-rendered V1.3.x clips.
- It does not guarantee campaign approval or views.

The renderer keeps the source picture uncropped in `keep_source` and `asset_overlay` modes. `broll_with_speaker_inset` is an optional composition where supplied B-roll fills the screen and the original clip appears in a smaller inset; use it only when allowed by the campaign and appropriate for the source.

## Requirements and cost

- Windows, Python launcher (`py -3`), FFmpeg and FFprobe.
- No Whisper model is required to render an existing scene plan.
- Local processing only. No paid API, OpenRouter credits, subscription or cloud hosting.

## Tests

```bat
py -3 -m unittest -v test_caption_engine test_scene_composer test_review_existing_clips test_render_scene_composition
```
