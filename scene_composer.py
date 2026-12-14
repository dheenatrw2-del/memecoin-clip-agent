from __future__ import annotations

"""V1.4 scene composition planner.

Uses FFmpeg's scene-change detector to create a reviewable storyboard for each
candidate clip. It does not claim to understand the visual meaning of a frame;
people can label scenes and provide approved supporting assets for later renders.
No Python packages or paid APIs are required.
"""

import csv
import html
import json
import re
import shutil
import subprocess
from dataclasses import asdict
from pathlib import Path
from typing import Any, Iterable


SUPPORTED_ASSET_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".mp4", ".mov", ".m4v"}
ROLE_OPTIONS = ["unclassified", "speaker", "screen_demo", "chart_data", "wallet_or_onchain", "supporting_broll", "other"]


def run_capture(command: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command, capture_output=True, text=True, check=False,
        encoding="utf-8", errors="replace",
    )


def _ffmpeg_filter_path(path: Path) -> str:
    """Escape a path placed inside an FFmpeg filter option (works on Windows too)."""
    value = str(path.resolve()).replace("\\", "/")
    value = value.replace(":", r"\:").replace("'", r"\'")
    return value


def parse_scd_metadata(text: str, threshold: float, min_gap: float = 0.65) -> list[dict[str, float]]:
    """Parse FFmpeg metadata output and cluster consecutive frames into cut events."""
    records: list[tuple[float, float]] = []
    for block in re.split(r"\n(?=frame:)", text):
        time_match = re.search(r"pts_time:([0-9]+(?:\.[0-9]+)?)", block)
        score_match = re.search(r"lavfi\.scd\.score=([0-9]+(?:\.[0-9]+)?)", block)
        if not time_match or not score_match:
            continue
        timestamp = float(time_match.group(1))
        score = float(score_match.group(1))
        if score >= threshold:
            records.append((timestamp, score))

    records.sort(key=lambda item: item[0])
    clusters: list[list[tuple[float, float]]] = []
    for record in records:
        if not clusters or record[0] - clusters[-1][-1][0] > min_gap:
            clusters.append([record])
        else:
            clusters[-1].append(record)

    cuts: list[dict[str, float]] = []
    for cluster in clusters:
        best_time, best_score = max(cluster, key=lambda item: item[1])
        cuts.append({"time": round(best_time, 3), "score": round(best_score, 3)})
    return cuts


def detect_scene_changes(ffmpeg: str, video_path: Path, workspace: Path, threshold: float = 4.0) -> list[dict[str, float]]:
    metadata_path = workspace / "scene_change_metadata.txt"
    metadata_path.parent.mkdir(parents=True, exist_ok=True)
    if metadata_path.exists():
        metadata_path.unlink()

    metadata_arg = _ffmpeg_filter_path(metadata_path)
    video_filter = f"scdet=threshold={threshold:g},metadata=mode=print:file='{metadata_arg}'"
    command = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-i", str(video_path),
        "-vf", video_filter, "-an", "-f", "null", "-",
    ]
    result = run_capture(command)
    if result.returncode != 0:
        detail = result.stderr.strip()[-1800:]
        raise RuntimeError(
            "FFmpeg scene detection failed. Your FFmpeg build may not include the scdet filter. "
            "Update to a full FFmpeg build and check that 'scdet' is available.\n" + detail
        )
    if not metadata_path.exists():
        raise RuntimeError("FFmpeg completed but did not create scene-change metadata.")
    return parse_scd_metadata(metadata_path.read_text(encoding="utf-8", errors="replace"), threshold)


def build_scene_intervals(start: float, end: float, cuts: Iterable[dict[str, float]], min_scene_seconds: float = 0.8) -> list[dict[str, float]]:
    boundaries = [start]
    boundaries.extend(
        float(item["time"]) for item in cuts
        if start + min_scene_seconds < float(item["time"]) < end - min_scene_seconds
    )
    boundaries.append(end)
    boundaries = sorted(boundaries)

    # Merge very short intervals by dropping the boundary that creates the
    # shortest neighboring span. Avoid turning transient UI flashes into cuts.
    while len(boundaries) > 2:
        durations = [boundaries[i + 1] - boundaries[i] for i in range(len(boundaries) - 1)]
        short_indexes = [i for i, duration in enumerate(durations) if duration < min_scene_seconds]
        if not short_indexes:
            break
        index = short_indexes[0]
        if index == 0:
            del boundaries[1]
        elif index == len(durations) - 1:
            del boundaries[-2]
        else:
            left = durations[index - 1]
            right = durations[index + 1] if index + 1 < len(durations) else left
            if left <= right:
                del boundaries[index]
            else:
                del boundaries[index + 1]

    return [
        {"start": round(boundaries[i], 3), "end": round(boundaries[i + 1], 3),
         "duration": round(boundaries[i + 1] - boundaries[i], 3)}
        for i in range(len(boundaries) - 1)
        if boundaries[i + 1] > boundaries[i]
    ]


def _overlap_text(segments: list[Any], start: float, end: float) -> str:
    parts: list[str] = []
    for segment in segments:
        if float(segment.start) < end and float(segment.end) > start:
            value = str(segment.text).strip()
            if value:
                parts.append(value)
    return " ".join(parts).strip()


def _extract_thumbnail(ffmpeg: str, video_path: Path, timestamp: float, destination: Path) -> bool:
    command = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-ss", f"{max(0.0, timestamp):.3f}", "-i", str(video_path),
        "-frames:v", "1", "-vf", "scale=480:-2", "-q:v", "4", str(destination),
    ]
    result = run_capture(command)
    return result.returncode == 0 and destination.exists() and destination.stat().st_size > 0


def _tokens(text: str) -> set[str]:
    raw = {token.lower() for token in re.findall(r"[a-z0-9]{2,}", text)}
    expanded = set(raw)
    for token in raw:
        if len(token) > 4 and token.endswith("s") and not token.endswith("ss"):
            expanded.add(token[:-1])
    synonyms = {
        "mcap": "marketcap",
        "marketcap": "mcap",
        "dexscreener": "chart",
        "birdeye": "chart",
        "candlestick": "chart",
        "candle": "chart",
        "solscan": "wallet",
        "bubblemaps": "wallet",
        "onchain": "wallet",
        "deployer": "dev",
        "developer": "dev",
    }
    for token in list(expanded):
        if token in synonyms:
            expanded.add(synonyms[token])
    return expanded


def suggest_visual_treatment(text: str) -> dict[str, str]:
    """Return transparent transcript-keyword cues, not claims of visual understanding."""
    tokens = _tokens(text)
    has_numeric_stat = bool(re.search(r"(?:\$[0-9]+|\b[0-9]+(?:\.[0-9]+)?\s*(?:%|x|k|m|b)\b)", text.lower()))
    groups = [
        ({"rug", "scam", "honeypot", "bundle", "bundled", "drain", "risk", "warning", "avoid", "mistake", "trap", "dump", "dumped"},
         "rug_or_risk_warning", "Highlight the risk or warning with a relevant chart/wallet proof or a subtle punch-in zoom."),
        ({"chart", "price", "volume", "liquidity", "market", "marketcap", "mcap", "candlestick", "candle", "pump", "pumped", "ath", "dip", "breakout", "dexscreener", "birdeye", "raydium"},
         "chart_or_market_data", "Use a matching chart/dashboard asset (asset_overlay or broll_with_speaker_inset) if supplied and factually relevant."),
        ({"wallet", "holder", "transaction", "onchain", "deployer", "address", "sniper", "insider", "solscan", "bubblemaps", "dev"},
         "wallet_or_onchain_data", "Use a matching wallet/on-chain screen only if it accurately supports the narration."),
        ({"dollar", "million", "thousand", "billion", "percent", "percentage", "profit", "loss", "return", "roi", "10x", "100x"},
         "spoken_number_or_stat", "A restrained callout or chart overlay may emphasize the spoken number; verify it against the source."),
        ({"story", "remember", "happened", "experience", "believe", "think", "learned", "lesson"},
         "speaker_story", "Keep the speaker prominent; use a supporting visual only if it reinforces the story."),
    ]
    for keywords, cue, instruction in groups:
        matched = sorted(tokens & keywords)
        if matched:
            return {"cue": cue, "matched_words": ", ".join(matched), "instruction": instruction}
    if has_numeric_stat:
        return {
            "cue": "spoken_number_or_stat",
            "matched_words": "numeric_stat",
            "instruction": "A restrained callout or chart overlay may emphasize the spoken number; verify it against the source.",
        }
    if "?" in text or any(word in tokens for word in {"why", "how", "never", "stop", "secret", "truth"}):
        return {
            "cue": "hook_or_question",
            "matched_words": "hook",
            "instruction": "Strong hook/retention beat: keep the speaker clear and consider a subtle punch-in zoom.",
        }
    return {
        "cue": "speaker_or_original_scene",
        "matched_words": "",
        "instruction": "Keep the original scene; do not add a decorative visual without a clear purpose.",
    }

def load_approved_assets(project_dir: Path) -> list[dict[str, str]]:
    """Load only asset rows explicitly marked approved=yes."""
    assets_dir = project_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    manifest = assets_dir / "asset_manifest.csv"
    template = assets_dir / "asset_manifest_template.csv"
    if not template.exists():
        template.write_text(
            "filename,tags,role,source_or_permission,approved\n"
            "example_wallet_dashboard.png,wallet dashboard holders,screen_demo,owned or permitted,no\n",
            encoding="utf-8-sig",
        )
    if not manifest.exists():
        manifest.write_text(
            "filename,tags,role,source_or_permission,approved\n",
            encoding="utf-8-sig",
        )
        return []

    results: list[dict[str, str]] = []
    try:
        with manifest.open("r", encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                filename = (row.get("filename") or "").strip()
                approved = (row.get("approved") or "").strip().lower()
                if not filename or approved not in {"yes", "true", "1", "approved"}:
                    continue
                path = (assets_dir / filename).resolve()
                if assets_dir.resolve() not in path.parents:
                    continue
                if not path.is_file() or path.suffix.lower() not in SUPPORTED_ASSET_EXTENSIONS:
                    continue
                results.append({
                    "filename": filename,
                    "path": str(path),
                    "tags": (row.get("tags") or "").strip(),
                    "role": (row.get("role") or "supporting_broll").strip(),
                    "source_or_permission": (row.get("source_or_permission") or "").strip(),
                })
    except (OSError, csv.Error):
        return []
    return results


def match_supporting_assets(text: str, assets: list[dict[str, str]], max_matches: int = 3) -> list[dict[str, Any]]:
    content_tokens = _tokens(text)
    matches: list[dict[str, Any]] = []
    for asset in assets:
        tag_tokens = _tokens(asset.get("tags", ""))
        overlap = sorted(content_tokens & tag_tokens)
        if overlap:
            matches.append({
                "filename": asset["filename"],
                "role": asset.get("role", "supporting_broll"),
                "matched_tags": overlap,
                "match_count": len(overlap),
                "requires_human_confirmation": True,
                "note": "Keyword match only. Confirm this visual accurately supports the spoken claim before use.",
            })
    matches.sort(key=lambda item: item["match_count"], reverse=True)
    return matches[:max_matches]


def assess_scene_pacing(
    duration: float, cue: str, matched_assets: list[dict[str, Any]],
) -> dict[str, str]:
    """Flag long static scenes and suggest a safe, non-destructive composition mode."""
    long_scene = duration >= 4.5
    if matched_assets:
        top_role = matched_assets[0].get("role", "supporting_broll")
        if long_scene or top_role == "supporting_broll":
            recommended_mode = "broll_with_speaker_inset"
            note = (
                f"Long/B-roll beat ({duration:.1f}s): consider broll_with_speaker_inset with "
                f"'{matched_assets[0]['filename']}' (or asset_overlay) and human_approved=yes."
            )
        else:
            recommended_mode = "asset_overlay"
            note = (
                f"Supporting proof cue ({cue}): consider asset_overlay with "
                f"'{matched_assets[0]['filename']}' and human_approved=yes."
            )
    elif long_scene:
        recommended_mode = "keep_source"
        note = (
            f"Long static scene ({duration:.1f}s): consider adding an approved B-roll/overlay "
            "or rendering with --subtle-zoom to keep viewer retention high."
        )
    else:
        recommended_mode = "keep_source"
        note = "Keep the original scene as-is; pacing is already tight."
    return {
        "pacing_flag": "long_static_scene" if long_scene else "normal_pacing",
        "recommended_mode": recommended_mode,
        "editing_note": note,
    }


def _escape(value: Any) -> str:
    return html.escape(str(value), quote=True)


def write_scene_composition_plan(
    ffmpeg: str,
    source_video: Path,
    output_dir: Path,
    candidates: list[Any],
    transcript_segments: list[Any],
    project_dir: Path,
    threshold: float = 4.0,
    precomputed_cuts: list[dict[str, float]] | None = None,
) -> dict[str, Path]:
    """Create a storyboard, editable scene CSV, JSON plan and asset manifest."""
    scene_dir = output_dir / "scene_composition"
    thumb_dir = scene_dir / "thumbnails"
    workspace = output_dir / "workspace"
    scene_dir.mkdir(parents=True, exist_ok=True)
    thumb_dir.mkdir(parents=True, exist_ok=True)
    workspace.mkdir(parents=True, exist_ok=True)

    cuts = (
        list(precomputed_cuts)
        if precomputed_cuts is not None
        else detect_scene_changes(ffmpeg, source_video, workspace, threshold)
    )
    assets = load_approved_assets(project_dir)

    scene_rows: list[dict[str, Any]] = []
    candidate_plans: list[dict[str, Any]] = []
    html_cards: list[str] = []

    for candidate in candidates:
        intervals = build_scene_intervals(float(candidate.start), float(candidate.end), cuts)
        planned_scenes: list[dict[str, Any]] = []
        for scene_index, interval in enumerate(intervals, start=1):
            scene_start = interval["start"]
            scene_end = interval["end"]
            midpoint = scene_start + (scene_end - scene_start) / 2
            thumb_name = f"candidate_{candidate.rank:02d}_scene_{scene_index:02d}.jpg"
            thumb_path = thumb_dir / thumb_name
            thumb_ok = _extract_thumbnail(ffmpeg, source_video, midpoint, thumb_path)
            relative_thumb = f"thumbnails/{thumb_name}" if thumb_ok else ""
            transcript_text = _overlap_text(transcript_segments, scene_start, scene_end)
            matched_assets = match_supporting_assets(transcript_text, assets)
            visual_treatment = suggest_visual_treatment(transcript_text)
            pacing = assess_scene_pacing(interval["duration"], visual_treatment["cue"], matched_assets)

            row = {
                "candidate_rank": candidate.rank,
                "scene_index": scene_index,
                "source_start_seconds": scene_start,
                "source_end_seconds": scene_end,
                "duration_seconds": interval["duration"],
                "visual_role": "unclassified",
                "layout": "preserve_full_source_with_blurred_fill",
                "transition": "retain_original_source_cut",
                "thumbnail": relative_thumb,
                "transcript_excerpt": transcript_text,
                "supporting_asset_suggestions": "; ".join(item["filename"] for item in matched_assets),
                "suggested_visual_treatment": visual_treatment["cue"],
                "visual_cue_words": visual_treatment["matched_words"],
                # V1.4.2 composition controls. The default keeps the original scene unchanged.
                "render_mode": "keep_source",
                "asset_filename": "",
                "asset_position": "top_right",
                "human_approved": "no",
            }
            scene_rows.append(row)
            planned_scenes.append({
                **row,
                "supporting_asset_candidates": matched_assets,
                "visual_treatment": visual_treatment,
                "pacing": pacing,
                "asset_rendered": False,
                "editing_note": pacing["editing_note"],
            })

            visual = (
                f'<img src="{_escape(relative_thumb)}" alt="Scene frame">'
                if relative_thumb else '<div class="missing">Preview unavailable</div>'
            )
            asset_text = ""
            if matched_assets:
                names = ", ".join(item["filename"] for item in matched_assets)
                asset_text = f'<p><b>Possible supporting assets:</b> {_escape(names)} <span class="small">(confirm relevance)</span></p>'
            cue_text = f'<p><b>Visual cue:</b> {_escape(visual_treatment["cue"])}</p><p class="small">{_escape(visual_treatment["instruction"])}</p>'
            pacing_badge = (
                f'<span class="badge warn">LONG SCENE ({interval["duration"]:.1f}s)</span>'
                if pacing["pacing_flag"] == "long_static_scene" else ""
            )
            excerpt = transcript_text[:260] + ("…" if len(transcript_text) > 260 else "")
            html_cards.append(f"""
            <article class="scene-card">
              <div class="thumb">{visual}</div>
              <div class="card-body">
                <div class="meta">CANDIDATE #{candidate.rank} · SCENE {scene_index} {pacing_badge}</div>
                <h3>{scene_start:.2f}s – {scene_end:.2f}s <span>({interval['duration']:.1f}s)</span></h3>
                <p>{_escape(excerpt or 'No transcript text overlapped this scene.')}</p>
                {cue_text}
                {asset_text}
                <p class="small"><b>Edit hint:</b> {_escape(pacing["editing_note"])}</p>
              </div>
            </article>
            """)

        candidate_plans.append({
            "rank": candidate.rank,
            "score": candidate.score,
            "source_start": candidate.start,
            "source_end": candidate.end,
            "scenes": planned_scenes,
        })

    csv_path = scene_dir / "scene_review.csv"
    fieldnames = [
        "candidate_rank", "scene_index", "source_start_seconds", "source_end_seconds",
        "duration_seconds", "visual_role", "layout", "transition", "thumbnail",
        "transcript_excerpt", "supporting_asset_suggestions", "suggested_visual_treatment",
        "visual_cue_words", "render_mode", "asset_filename", "asset_position", "human_approved",
    ]
    with csv_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(scene_rows)

    plan_path = scene_dir / "scene_composition_plan.json"
    plan = {
        "version": "1.4.2",
        "source_video": source_video.name,
        "source_video_path": str(source_video.resolve()),
        "source_duration_seconds": round(max((float(item.end) for item in candidates), default=0.0), 3),
        "scene_detector": "FFmpeg scdet",
        "scene_threshold": threshold,
        "detected_source_cut_count": len(cuts),
        "detected_source_cuts": cuts,
        "scene_count_in_shortlisted_candidates": len(scene_rows),
        "capabilities": {
            "detects_visual_change_boundaries": True,
            "extracts_representative_frames": True,
            "maps_transcript_to_scene_time": True,
            "matches_only_user_approved_supporting_assets": True,
            "understands_visual_semantics_automatically": False,
            "renders_human_approved_supporting_assets": True,
            "automatically_selects_semantically_relevant_assets": False,
        },
        "limitations": [
            "Scene detection finds visual changes; it does not know whether a frame shows a speaker, chart, wallet or trading dashboard.",
            "Supporting-asset matches are keyword suggestions and require human confirmation.",
            "V1.4.2 can render user-approved assets only after the scene CSV and asset manifest are explicitly approved.",
            "Asset relevance is not understood automatically; keyword matches require human confirmation.",
            "The source video is kept intact by default. Original source footage is not cropped or zoomed by the default layout.",
        ],
        "candidates": candidate_plans,
    }
    plan_path.write_text(json.dumps(plan, indent=2, ensure_ascii=False), encoding="utf-8")

    html_path = scene_dir / "scene_storyboard.html"
    html_doc = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Memecoin Clipping Agent — Scene Storyboard</title>
<style>
:root {{ color-scheme: dark; --bg:#101216; --panel:#191d24; --muted:#a9b2bf; --accent:#f2c94c; }}
* {{ box-sizing:border-box; }} body {{ margin:0; font-family:Segoe UI,Arial,sans-serif; background:var(--bg); color:#f4f6f8; }}
header {{ padding:28px max(20px,calc((100vw - 1100px)/2)); background:#171b22; border-bottom:1px solid #303744; }}
h1 {{ margin:0 0 8px; font-size:26px; }} header p,.muted {{ color:var(--muted); margin:5px 0; }} main {{ max-width:1100px; margin:24px auto; padding:0 18px 40px; }}
.notice {{ background:#2c2718; border:1px solid #655521; padding:14px 16px; border-radius:12px; color:#f5e7b1; line-height:1.5; margin-bottom:20px; }}
.grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(280px,1fr)); gap:16px; }}
.scene-card {{ background:var(--panel); border:1px solid #303744; border-radius:14px; overflow:hidden; }}
.thumb {{ background:#08090c; min-height:145px; display:flex; align-items:center; justify-content:center; }}
.thumb img {{ width:100%; height:auto; display:block; }} .missing {{ color:var(--muted); padding:40px; }}
.card-body {{ padding:15px; }} .meta {{ color:var(--accent); font-size:11px; font-weight:700; letter-spacing:1px; }}
.badge.warn {{ display:inline-block; background:#4a2b13; color:#ffd19a; padding:2px 6px; border-radius:6px; margin-left:6px; font-size:10px; }}
h3 {{ margin:7px 0 10px; font-size:18px; }} h3 span,.small {{ color:var(--muted); font-size:12px; }} .card-body p {{ line-height:1.45; font-size:14px; }}
footer {{ max-width:1100px; margin:0 auto; padding:0 18px 32px; color:var(--muted); font-size:13px; }}
</style></head><body>
<header><h1>Scene Composition Storyboard</h1><p>{_escape(source_video.name)}</p>
<p>{len(cuts)} detected visual change point(s) · {len(scene_rows)} scene segment(s) across {len(candidates)} candidate clip(s)</p></header>
<main><div class="notice"><b>Review before rendering:</b> Open <b>scene_review.csv</b> in Excel or Notepad. The default <code>render_mode=keep_source</code> preserves the source. To add a supporting visual, put its filename in <code>asset_filename</code>, choose <code>asset_overlay</code> or <code>broll_with_speaker_inset</code>, then set <code>human_approved=yes</code>. The asset must also be listed as <code>approved=yes</code> in <b>assets/asset_manifest.csv</b>. Run <b>render_scene_composition.bat</b> to render the approved plan. Keyword suggestions are not proof that an asset supports a claim.</div>
<div class="grid">{''.join(html_cards)}</div></main>
<footer>V1.4.2 · Local processing · Original footage remains unchanged unless you explicitly choose an approved composition mode. Supporting visuals must be supplied by you and fact-checked before use.</footer>
</body></html>"""
    html_path.write_text(html_doc, encoding="utf-8")

    return {"storyboard": html_path, "csv": csv_path, "json": plan_path, "assets_manifest": project_dir / "assets" / "asset_manifest.csv"}
