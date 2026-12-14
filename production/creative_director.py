from __future__ import annotations

"""Creative Director (Task 05) — Evidence-based, style-aware editing planner
with campaign compliance overrides and bounded creative reflection.

Consumes VideoAnalysis, optional candidate & evaluation, ContentRoutingResult,
EditingStyle definitions, campaign rules, and user preferences to produce a
validated, versioned EditPlan without fabricating source timestamps or facts.
"""

import logging
import re
from collections import Counter
from pathlib import Path
from typing import Any, Callable

import enhance_clip as ec
import moment_finder as mf
import scene_composer as sc
from production.content_router import ContentRoutingResult, route_content
from production.contracts import (
    ContractValidationError,
    EditPlan,
    EditSegmentPlan,
    UserFeedback,
    VideoAnalysis,
    utc_now_iso,
)
from production.editing_styles import EditingStyle, get_editing_style, select_editing_style

logger = logging.getLogger("memecoin.creative_director")


def _emit_cd_event(
    events: list[dict[str, Any]],
    event_type: str,
    job_id: str,
    status: str,
    metadata: dict[str, Any] | None = None,
    event_callback: Callable[[dict[str, Any]], None] | None = None,
) -> None:
    evt = {
        "event_type": event_type,
        "job_id": job_id,
        "component": "creative_director",
        "timestamp": utc_now_iso(),
        "status": status,
        "metadata": metadata or {},
    }
    events.append(evt)
    logger.info("%s job_id=%s status=%s metadata=%s", event_type, job_id, status, metadata or {})
    if event_callback is not None:
        event_callback(evt)


def _coerce_video_analysis(source: VideoAnalysis | dict[str, Any] | Path) -> VideoAnalysis:
    if isinstance(source, VideoAnalysis):
        return source
    if isinstance(source, Path):
        return VideoAnalysis.load(source)
    if isinstance(source, dict):
        return VideoAnalysis(**source)
    raise TypeError(f"Unsupported video_analysis type: {type(source).__name__}")


def _coerce_dict(obj: UserFeedback | dict[str, Any] | None) -> dict[str, Any]:
    if obj is None:
        return {}
    if isinstance(obj, UserFeedback):
        return obj.to_dict()
    if isinstance(obj, dict):
        return dict(obj)
    return {}


def _load_transcript_segments(
    analysis: VideoAnalysis,
    provided_segments: list[Any] | None,
) -> tuple[list[Any], str | None]:
    if provided_segments is not None:
        return list(provided_segments), analysis.transcript_path
    if analysis.transcript_path:
        t_path = Path(analysis.transcript_path)
        if t_path.is_file():
            try:
                return mf.parse_subtitles(t_path), str(t_path)
            except (OSError, RuntimeError, ValueError):
                return [], str(t_path)
    return [], analysis.transcript_path


def _resolve_source_window(
    analysis: VideoAnalysis,
    selected_candidate: dict[str, Any] | Any | None,
) -> tuple[str | None, float, float]:
    """Validate and resolve real source [start_s, end_s] window for the plan."""
    duration = float(analysis.duration_seconds)
    if selected_candidate is None:
        return None, 0.0, duration

    if isinstance(selected_candidate, dict):
        cand_id = selected_candidate.get("candidate_id")
        if "start_ms" in selected_candidate and "end_ms" in selected_candidate:
            start_s = float(selected_candidate["start_ms"]) / 1000.0
            end_s = float(selected_candidate["end_ms"]) / 1000.0
        else:
            start_s = float(selected_candidate.get("start", 0.0))
            end_s = float(selected_candidate.get("end", duration))
    else:
        cand_id = getattr(selected_candidate, "candidate_id", None) or (
            f"candidate_{int(getattr(selected_candidate, 'rank', 1)):03d}"
        )
        start_s = float(getattr(selected_candidate, "start", 0.0))
        end_s = float(getattr(selected_candidate, "end", duration))

    if start_s < 0 or end_s <= start_s:
        raise ContractValidationError(
            f"Invalid candidate source timestamps: start={start_s}, end={end_s}."
        )
    if duration > 0 and end_s > duration + 0.05:
        raise ContractValidationError(
            f"Candidate end timestamp ({end_s}s) exceeds source video duration ({duration}s)."
        )
    return cand_id, round(start_s, 3), round(end_s, 3)


def _score_hook_segment(seg: Any) -> tuple[int, list[str]]:
    text = str(getattr(seg, "text", "")).strip()
    if not text:
        return 0, []
    lower = re.sub(r"\s+", " ", text.lower()).strip()
    words = mf.tokenize(text)
    score = 0
    reasons: list[str] = []
    if any(re.search(pat, lower) for pat in mf.HOOK_PATTERNS):
        score += 4
        reasons.append("matches_hook_opener_pattern")
    if "?" in text:
        score += 3
        reasons.append("question_hook")
    if re.search(r"(?:\$[0-9]+|\b[0-9]+(?:\.[0-9]+)?\s*(?:%|x|k|m|b)\b)", lower):
        score += 2
        reasons.append("concrete_number_or_stat")
    value_hits = sorted(set(words) & mf.VALUE_TERMS)
    topic_hits = sorted(set(words) & mf.TOPIC_TERMS)
    if value_hits:
        score += min(3, len(value_hits))
        reasons.append(f"value_terms:{','.join(value_hits[:3])}")
    if topic_hits:
        score += min(2, len(topic_hits))
        reasons.append(f"topic_terms:{','.join(topic_hits[:3])}")
    if len(words) < 4:
        score -= 2
    return score, reasons


def _build_hook_and_content_strategy(
    analysis: VideoAnalysis,
    segments: list[Any],
    candidates: list[Any] | None,
    window_start: float,
    window_end: float,
) -> tuple[dict[str, Any], dict[str, Any]]:
    in_window = [
        s for s in segments
        if float(s.end) > window_start and float(s.start) < window_end
    ] if segments else []

    if not in_window:
        hook = {
            "status": "unknown",
            "what": "No transcript available to select a spoken hook; preserve opening visual/audio.",
            "source_start": window_start,
            "source_end": round(min(window_start + 3.0, window_end), 3),
            "exact_quote": None,
            "why": "Transcript is missing; cannot verify spoken words without fabricating.",
            "evidence": {"transcript_available": False},
            "confidence": "low",
            "executable_today": True,
        }
        content = {
            "status": "limited_no_transcript",
            "strongest_message": "unknown",
            "opening_opportunity": "unknown",
            "central_story_or_argument": "unknown",
            "supporting_moments": [],
            "weak_or_repetitive_sections": [],
            "confidence": "low",
        }
        return hook, content

    scored_lines: list[tuple[int, list[str], Any]] = []
    for seg in in_window:
        sc_val, reasons = _score_hook_segment(seg)
        scored_lines.append((sc_val, reasons, seg))
    scored_lines.sort(key=lambda item: (item[0], -float(item[2].start)), reverse=True)

    best_score, best_reasons, best_seg = scored_lines[0]
    hook = {
        "status": "recommended",
        "what": "Open with or spotlight the highest-hook original statement.",
        "source_start": round(float(best_seg.start), 3),
        "source_end": round(float(best_seg.end), 3),
        "exact_quote": str(best_seg.text).strip(),
        "why": (
            f"Scored {best_score} via deterministic hook/topic heuristics ({', '.join(best_reasons) or 'clear statement'})."
        ),
        "evidence": {
            "transcript_segment": {
                "start": round(float(best_seg.start), 3),
                "end": round(float(best_seg.end), 3),
                "text": str(best_seg.text).strip(),
            },
            "heuristic_score": best_score,
            "matched_signals": best_reasons,
        },
        "confidence": "high" if best_score >= 5 else "medium",
        "executable_today": bool(float(best_seg.start) <= window_start + 1.0),
    }

    supporting_moments: list[dict[str, Any]] = []
    if candidates:
        for cand in candidates[:3]:
            supporting_moments.append({
                "rank": int(cand.rank),
                "start": round(float(cand.start), 3),
                "end": round(float(cand.end), 3),
                "score": int(cand.score),
                "excerpt": str(cand.text)[:200],
                "reasons": list(getattr(cand, "reasons", [])),
            })
    else:
        for idx, (sc_val, reasons, seg) in enumerate(scored_lines[:3], start=1):
            supporting_moments.append({
                "rank": idx,
                "start": round(float(seg.start), 3),
                "end": round(float(seg.end), 3),
                "score": sc_val,
                "excerpt": str(seg.text).strip(),
                "reasons": reasons,
            })

    weak_sections: list[dict[str, Any]] = []
    seen_texts: dict[str, float] = {}
    for seg in in_window:
        norm = re.sub(r"\s+", " ", str(seg.text).lower()).strip()
        if norm in seen_texts and len(norm.split()) >= 4:
            weak_sections.append({
                "start": round(float(seg.start), 3),
                "end": round(float(seg.end), 3),
                "issue": "repeated_phrase",
                "evidence": f"Repeats phrasing seen at {seen_texts[norm]:.2f}s: '{str(seg.text).strip()}'",
                "confidence": "medium",
            })
        elif norm:
            seen_texts[norm] = float(seg.start)

    all_tokens = mf.tokenize(" ".join(str(s.text) for s in in_window))
    top_terms = [
        term for term, _ in Counter(t for t in all_tokens if t in (mf.TOPIC_TERMS | mf.VALUE_TERMS)).most_common(5)
    ]
    central_arg = (
        f"Discusses {', '.join(top_terms)} across {len(in_window)} transcript segments."
        if top_terms
        else f"Spoken segment sequence across {len(in_window)} transcript entries (no crypto/topic keywords matched)."
    )

    content = {
        "status": "analyzed",
        "strongest_message": str(best_seg.text).strip(),
        "opening_opportunity": (
            f"Lead with '{str(best_seg.text).strip()}' ({float(best_seg.start):.2f}s–{float(best_seg.end):.2f}s)."
        ),
        "central_story_or_argument": central_arg,
        "supporting_moments": supporting_moments,
        "weak_or_repetitive_sections": weak_sections,
        "confidence": "medium" if top_terms else "low",
    }
    return hook, content


def _build_pacing_and_segments(
    analysis: VideoAnalysis,
    segments: list[Any],
    approved_assets: list[dict[str, str]],
    framing_preference: str,
    style: EditingStyle,
    window_start: float,
    window_end: float,
) -> tuple[list[EditSegmentPlan], list[dict[str, Any]], list[dict[str, Any]]]:
    if window_end <= window_start:
        return [], [], []

    _, _, framing_mode = ec._target_dimensions(analysis.width, analysis.height, framing_preference)
    if not style.allows_crop and framing_mode == "native_vertical":
        framing_mode = "blur_backdrop"

    silences = [
        (float(s[0]), float(s[1]))
        for s in analysis.detected_silences
        if len(s) == 2 and float(s[1]) > window_start and float(s[0]) < window_end
    ]
    cuts = [
        c for c in analysis.detected_cuts
        if window_start < float(c.get("time", -1)) < window_end
    ]
    raw_intervals = sc.build_scene_intervals(window_start, window_end, cuts, min_scene_seconds=1.0)

    max_beat = max(2.5, float(style.pacing_target_seconds))
    beat_intervals: list[tuple[float, float]] = []
    for interval in raw_intervals:
        beat_intervals.extend(
            ec._subdivide_long_interval(interval["start"], interval["end"], silences, max_beat_seconds=max_beat)
        )

    plan_segments: list[EditSegmentPlan] = []
    pacing_instructions: list[dict[str, Any]] = []
    visual_instructions: list[dict[str, Any]] = []
    used_assets: set[str] = set()

    for idx, (seg_start, seg_end) in enumerate(beat_intervals, start=1):
        seg_dur = round(seg_end - seg_start, 3)
        excerpt = sc._overlap_text(segments, seg_start, seg_end) if segments else ""
        cue_info = sc.suggest_visual_treatment(excerpt) if excerpt else {
            "cue": "speaker_or_original_scene",
            "matched_words": "",
            "instruction": "No transcript text; preserve original scene with clean framing.",
        }
        matches = sc.match_supporting_assets(excerpt, approved_assets) if excerpt else []
        pacing_assess = sc.assess_scene_pacing(seg_dur, cue_info["cue"], matches)

        render_mode = "keep_source"
        asset_filename: str | None = None
        asset_path: str | None = None
        reason = pacing_assess["editing_note"]
        chosen_match = next((m for m in matches if m["filename"] not in used_assets), None)
        if chosen_match and seg_dur >= 2.0 and style.visual_treatment.get("overlay_frequency") != "none":
            asset_record = next((a for a in approved_assets if a["filename"] == chosen_match["filename"]), None)
            if asset_record:
                asset_filename = asset_record["filename"]
                asset_path = asset_record["path"]
                used_assets.add(asset_filename)
                render_mode = (
                    "broll_with_speaker_inset"
                    if asset_record.get("role") == "supporting_broll" or seg_dur >= 4.0
                    else "asset_overlay"
                )

        if not style.allows_zoom:
            zoom_style = "steady"
        elif render_mode == "broll_with_speaker_inset":
            zoom_style = "broll_push_in"
        elif idx % 2 == 1 and seg_dur >= 1.8 and style.motion_policy.get("default_zoom") != "steady":
            zoom_style = str(style.motion_policy.get("default_zoom", "gentle_push_in"))
        else:
            zoom_style = "steady"

        seg_evidence = {
            "has_transcript": bool(excerpt),
            "scene_cut_count": len(cuts),
            "matched_cue_words": cue_info.get("matched_words", ""),
            "approved_asset_matched": asset_filename,
            "style_id": style.style_id,
        }
        plan_segments.append(
            EditSegmentPlan(
                segment_index=idx,
                start=round(seg_start, 3),
                end=round(seg_end, 3),
                duration=seg_dur,
                framing_mode=framing_mode,
                zoom_style=zoom_style,
                render_mode=render_mode,
                asset_filename=asset_filename,
                asset_path=asset_path,
                visual_cue=cue_info["cue"],
                transcript_excerpt=excerpt,
                reason=reason,
                confidence="high" if excerpt else "medium",
                evidence=seg_evidence,
                executable_today=True,
                required_tool_or_specialist="existing_ffmpeg_renderer",
            )
        )

        visual_instructions.append({
            "segment_index": idx,
            "start": round(seg_start, 3),
            "end": round(seg_end, 3),
            "what": f"Apply framing='{framing_mode}', render_mode='{render_mode}', zoom='{zoom_style}'.",
            "why": reason,
            "evidence": seg_evidence,
            "confidence": "medium" if excerpt else "low",
            "executable_today": True,
        })

        if seg_dur >= 4.5:
            pacing_instructions.append({
                "what": "tighten_or_add_visual_motion",
                "start": round(seg_start, 3),
                "end": round(seg_end, 3),
                "why": f"Static beat lasts {seg_dur:.2f}s (>= 4.5s threshold).",
                "evidence": {"duration_seconds": seg_dur, "pacing_flag": pacing_assess["pacing_flag"]},
                "confidence": "high",
                "executable_today": True,
            })

    for s_start, s_end in silences:
        s_dur = round(s_end - s_start, 3)
        if s_dur >= 0.7:
            pacing_instructions.append({
                "what": "shorten_long_silence",
                "start": round(s_start, 3),
                "end": round(s_end, 3),
                "why": f"Detected {s_dur:.2f}s silence exceeding 0.70s; trimming improves retention.",
                "evidence": {"silence_interval": [round(s_start, 3), round(s_end, 3)]},
                "confidence": "high",
                "executable_today": False,
                "required_specialist": "future_silence_trimmer",
            })
        elif s_dur >= 0.35:
            pacing_instructions.append({
                "what": "preserve_meaningful_pause",
                "start": round(s_start, 3),
                "end": round(s_end, 3),
                "why": f"Natural {s_dur:.2f}s breath/pause suitable for beat boundary.",
                "evidence": {"silence_interval": [round(s_start, 3), round(s_end, 3)]},
                "confidence": "medium",
                "executable_today": True,
            })

    return plan_segments, pacing_instructions, visual_instructions


def _build_caption_strategy(
    mode: str,
    analysis: VideoAnalysis,
    segments: list[Any],
    prefs: dict[str, Any],
    style: EditingStyle,
    campaign_brief: dict[str, Any] | None,
) -> dict[str, Any]:
    preserve = True if mode == "manual" else bool(prefs.get("preserve_existing_subtitles", True))
    add_captions = False if mode == "manual" else bool(prefs.get("add_new_captions", len(analysis.subtitle_streams) == 0))
    if campaign_brief and campaign_brief.get("required_captions") is True:
        add_captions = True

    emphasis_phrases: list[dict[str, Any]] = []
    caption_breaks: list[dict[str, Any]] = []
    for seg in segments:
        text = str(getattr(seg, "text", "")).strip()
        if not text:
            continue
        tokens = set(mf.tokenize(text))
        hits = sorted(tokens & (mf.VALUE_TERMS | mf.TOPIC_TERMS))
        if hits or re.search(r"(?:\$[0-9]+|\b[0-9]+(?:\.[0-9]+)?\s*(?:%|x|k|m|b)\b)", text.lower()):
            emphasis_phrases.append({
                "start": round(float(seg.start), 3),
                "end": round(float(seg.end), 3),
                "exact_text": text,
                "matched_terms": hits[:5],
                "why": "Contains high-signal topic/value terms or numeric claim.",
                "confidence": "medium",
                "executable_today": False,
                "required_specialist": "future_kinetic_caption_specialist",
            })
        if mf._is_sentence_end(text):
            caption_breaks.append({"timestamp": round(float(seg.end), 3), "reason": "sentence_end"})

    return {
        "style_id": style.style_id,
        "caption_style": style.caption_style,
        "preserve_existing_subtitles": preserve,
        "add_new_captions": add_captions,
        "preserve_speaker_exact_words": True,
        "emphasis_phrases": emphasis_phrases[:10],
        "caption_breaks": caption_breaks[:15],
        "confidence": "high" if segments else "low",
        "executable_today": True,
        "note": (
            f"Style '{style.display_name}': preserves speaker words; manual mode avoids duplicate captions over burned subtitles."
            if segments
            else "Transcript missing; caption emphasis and break timing are unknown."
        ),
    }


def _build_audio_strategy(analysis: VideoAnalysis, style: EditingStyle) -> dict[str, Any]:
    if not analysis.has_audio:
        return {
            "has_audio": False,
            "loudness_status": "no_audio_stream",
            "style_audio_policy": style.audio_policy,
            "recommendations": [{
                "what": "skip_audio_processing",
                "why": "Source video has no audio stream.",
                "evidence": {"has_audio": False},
                "confidence": "high",
                "executable_today": True,
            }],
        }

    mean_db = analysis.audio_mean_volume_db
    max_db = analysis.audio_max_volume_db
    recs: list[dict[str, Any]] = []
    if mean_db is None or max_db is None:
        loudness_status = "unknown"
        recs.append({
            "what": "apply_standard_speech_polish_loudnorm_minus_14_lufs",
            "why": "Audio stream exists but loudness measurements are unavailable; apply safe -14 LUFS normalization.",
            "evidence": {"has_audio": True, "audio_mean_volume_db": None, "audio_max_volume_db": None},
            "confidence": "low",
            "executable_today": True,
        })
    else:
        loudness_status = "measured"
        if mean_db < -22.0:
            recs.append({
                "what": "boost_and_normalize_to_minus_14_lufs",
                "why": f"Mean volume ({mean_db:.1f} dB) is quiet (< -22 dB).",
                "evidence": {"audio_mean_volume_db": mean_db, "audio_max_volume_db": max_db},
                "confidence": "high",
                "executable_today": True,
            })
        elif max_db > -1.0:
            recs.append({
                "what": "limit_peaks_and_normalize_to_minus_14_lufs",
                "why": f"Peak volume ({max_db:.1f} dB) is near clipping (> -1.0 dB).",
                "evidence": {"audio_mean_volume_db": mean_db, "audio_max_volume_db": max_db},
                "confidence": "high",
                "executable_today": True,
            })
        else:
            recs.append({
                "what": "preserve_speech_clarity_with_loudnorm_minus_14_lufs",
                "why": f"Measured loudness (mean {mean_db:.1f} dB, max {max_db:.1f} dB) is within normal speech range.",
                "evidence": {"audio_mean_volume_db": mean_db, "audio_max_volume_db": max_db},
                "confidence": "high",
                "executable_today": True,
            })

    return {
        "has_audio": True,
        "audio_codec": analysis.audio_codec,
        "audio_streams": analysis.audio_streams,
        "loudness_status": loudness_status,
        "audio_mean_volume_db": mean_db,
        "audio_max_volume_db": max_db,
        "silence_count": len(analysis.detected_silences),
        "style_audio_policy": style.audio_policy,
        "recommendations": recs,
    }


def _build_campaign_and_risks(
    campaign_brief: dict[str, Any] | None,
    segments: list[Any],
    analysis: VideoAnalysis,
    style: EditingStyle,
    target_w: int,
    target_h: int,
    window_start: float,
    window_end: float,
) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    risk_flags: list[dict[str, Any]] = []
    if not segments:
        risk_flags.append({
            "code": "missing_transcript",
            "severity": "medium",
            "message": "Transcript is unavailable; content, hook, and caption decisions are limited to metadata/scenes/audio.",
        })
    if not analysis.detected_cuts:
        risk_flags.append({
            "code": "no_scene_cuts_detected",
            "severity": "low",
            "message": "No FFmpeg scdet cuts detected (single continuous shot or scene detection not run).",
        })
    if analysis.has_audio and analysis.audio_mean_volume_db is None:
        risk_flags.append({
            "code": "missing_audio_measurements",
            "severity": "low",
            "message": "Audio stream present but loudness measurements were unavailable.",
        })

    if not campaign_brief:
        return (
            {"brief_provided": False, "status": "no_campaign_brief", "conflicts": []},
            {"status": "none_specified", "cta_text": None, "executable_today": False},
            risk_flags,
        )

    full_text = " ".join(str(s.text) for s in segments).lower() if segments else ""
    mandatory = list(campaign_brief.get("mandatory_messages") or campaign_brief.get("required_text") or [])
    prohibited = list(campaign_brief.get("prohibited_claims", []))
    disclaimers = list(campaign_brief.get("required_disclaimers") or campaign_brief.get("required_disclosures") or [])
    hashtags = list(campaign_brief.get("required_hashtags") or campaign_brief.get("required_tags") or [])
    cta_text = campaign_brief.get("cta")
    brand_names = list(campaign_brief.get("brand_or_token_names", []))
    output_format = dict(campaign_brief.get("output_format_requirements", {}))

    missing_mandatory = [m for m in mandatory if not full_text or m.lower() not in full_text]
    prohibited_hits = [p for p in prohibited if full_text and p.lower() in full_text]
    missing_disclaimers = [d for d in disclaimers if not full_text or d.lower() not in full_text]

    conflicts: list[str] = []
    window_dur = round(window_end - window_start, 3)
    min_d = campaign_brief.get("min_duration_seconds") or output_format.get("min_duration_seconds")
    max_d = campaign_brief.get("max_duration_seconds") or output_format.get("max_duration_seconds")
    if min_d is not None and window_dur < float(min_d):
        conflicts.append(f"Selected duration {window_dur:.2f}s is below campaign minimum {float(min_d):.2f}s.")
    if max_d is not None and window_dur > float(max_d):
        conflicts.append(f"Selected duration {window_dur:.2f}s exceeds campaign maximum {float(max_d):.2f}s.")

    req_ar = campaign_brief.get("required_aspect_ratio") or output_format.get("aspect_ratio")
    if req_ar == "9:16" and target_w > target_h:
        conflicts.append(f"Target dimensions {target_w}x{target_h} do not satisfy required 9:16 vertical aspect ratio.")

    if campaign_brief.get("restricted_zoom") and style.allows_zoom:
        conflicts.append(f"Campaign restricted_zoom=True overrode style '{style.style_id}' zoom policy.")
    if campaign_brief.get("restricted_crop") and style.allows_crop:
        conflicts.append(f"Campaign restricted_crop=True overrode style '{style.style_id}' crop policy.")

    for hit in prohibited_hits:
        risk_flags.append({
            "code": "prohibited_claim_detected",
            "severity": "high",
            "message": f"Transcript contains prohibited claim: '{hit}'.",
        })
    for msg in missing_mandatory:
        risk_flags.append({
            "code": "missing_mandatory_message",
            "severity": "medium",
            "message": f"Mandatory campaign message not verified in transcript: '{msg}'.",
        })
    for conflict in conflicts:
        risk_flags.append({
            "code": "campaign_constraint_conflict",
            "severity": "medium",
            "message": conflict,
        })

    compliance = {
        "brief_provided": True,
        "status": "checked_against_transcript" if segments else "unverified_missing_transcript",
        "brand_or_token_names": brand_names,
        "mandatory_messages": mandatory,
        "missing_mandatory_messages": missing_mandatory,
        "required_disclaimers": disclaimers,
        "missing_disclaimers": missing_disclaimers,
        "required_hashtags": hashtags,
        "prohibited_claims": prohibited,
        "prohibited_claim_hits": prohibited_hits,
        "restricted_crop": bool(campaign_brief.get("restricted_crop", False)),
        "restricted_zoom": bool(campaign_brief.get("restricted_zoom", False)),
        "required_captions": bool(campaign_brief.get("required_captions", False)),
        "required_aspect_ratio": req_ar,
        "conflicts": conflicts,
        "output_format_requirements": output_format,
    }
    cta_instructions = {
        "status": "required_by_brief" if cta_text else "none_specified",
        "cta_text": cta_text,
        "present_in_transcript": bool(cta_text and full_text and str(cta_text).lower() in full_text),
        "executable_today": False if cta_text else True,
        "required_specialist": "future_cta_endcard_specialist" if cta_text else None,
    }
    return compliance, cta_instructions, risk_flags


def _critique_edit_plan(
    plan: EditPlan,
    analysis: VideoAnalysis,
    style: EditingStyle,
    campaign_brief: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Critique an EditPlan for source-evidence, campaign, or unnecessary-effect issues."""
    issues: list[dict[str, Any]] = []
    brief = campaign_brief or {}

    if brief.get("restricted_zoom") or not style.allows_zoom:
        zoomed = [s.segment_index for s in plan.segments if s.zoom_style != "steady"]
        if zoomed:
            issues.append({
                "code": "disallowed_zoom",
                "reason": f"Segments {zoomed} use zoom despite zoom restriction/style policy.",
                "fix": "set_zoom_steady",
            })

    if brief.get("restricted_crop") or not style.allows_crop:
        cropped = [s.segment_index for s in plan.segments if s.framing_mode == "native_vertical"]
        if cropped:
            issues.append({
                "code": "disallowed_crop",
                "reason": f"Segments {cropped} use native_vertical framing while crop is restricted.",
                "fix": "set_framing_blur_backdrop",
            })

    if brief.get("required_captions") and not plan.add_new_captions:
        issues.append({
            "code": "missing_required_captions",
            "reason": "Campaign requires captions but add_new_captions was False.",
            "fix": "enable_captions",
        })

    if not plan.creative_rationale:
        issues.append({
            "code": "missing_creative_rationale",
            "reason": "Plan lacks structured evidence-backed rationale entries.",
            "fix": "populate_rationale",
        })

    # Ensure no segment falls outside source bounds
    s_min = float(plan.timeline.get("source_start_ms", 0)) / 1000.0
    s_max = float(plan.timeline.get("source_end_ms", int(round(analysis.duration_seconds * 1000)))) / 1000.0
    for seg in plan.segments:
        if seg.start < s_min - 0.01 or seg.end > s_max + 0.01:
            issues.append({
                "code": "segment_out_of_source_bounds",
                "reason": f"Segment {seg.segment_index} ({seg.start}..{seg.end}) exceeds window ({s_min}..{s_max}).",
                "fix": "clamp_segments",
            })
            break

    return issues


def _revise_edit_plan(
    plan: EditPlan,
    issues: list[dict[str, Any]],
    style: EditingStyle,
) -> list[str]:
    """Apply targeted fixes for critique issues and return revision summaries."""
    applied: list[str] = []
    codes = {i["code"] for i in issues}

    if "disallowed_zoom" in codes:
        for seg in plan.segments:
            seg.zoom_style = "steady"
        plan.motion_plan["default_zoom"] = "steady"
        applied.append("Set all segments to zoom_style='steady' to honor zoom restriction.")

    if "disallowed_crop" in codes:
        for seg in plan.segments:
            if seg.framing_mode == "native_vertical":
                seg.framing_mode = "blur_backdrop"
        plan.framing_plan["framing_mode"] = "blur_backdrop"
        applied.append("Switched framing_mode to 'blur_backdrop' to avoid cropping.")

    if "missing_required_captions" in codes:
        plan.add_new_captions = True
        plan.caption_instructions["add_new_captions"] = True
        plan.caption_plan["add_new_captions"] = True
        applied.append("Enabled add_new_captions=True per campaign requirement.")

    if "segment_out_of_source_bounds" in codes:
        s_min = float(plan.timeline.get("source_start_ms", 0)) / 1000.0
        s_max = float(plan.timeline.get("source_end_ms", 0)) / 1000.0
        for seg in plan.segments:
            seg.start = round(max(s_min, min(s_max, seg.start)), 3)
            seg.end = round(max(seg.start, min(s_max, seg.end)), 3)
            seg.duration = round(seg.end - seg.start, 3)
        applied.append("Clamped segment timestamps to source timeline window.")

    if "missing_creative_rationale" in codes:
        plan.creative_rationale.append({
            "decision": "style_alignment",
            "evidence": f"Style '{style.style_id}' applied across {len(plan.segments)} source segment(s).",
        })
        applied.append("Added source-backed creative_rationale summary.")

    if applied:
        plan.plan_version += 1
        plan.timeline["segments"] = [
            {
                "segment_index": s.segment_index,
                "start_ms": int(round(s.start * 1000)),
                "end_ms": int(round(s.end * 1000)),
                "render_mode": s.render_mode,
                "zoom_style": s.zoom_style,
                "framing_mode": s.framing_mode,
            }
            for s in plan.segments
        ]
    return applied


def validate_edit_plan(plan: EditPlan, analysis: VideoAnalysis) -> None:
    """Validate final EditPlan schema and real source timestamp integrity."""
    plan.validate()
    prev_end = -1.0
    duration = float(analysis.duration_seconds)
    for seg in plan.segments:
        if seg.start < prev_end - 1e-3:
            raise ContractValidationError(f"Overlapping or non-monotonic segment at index {seg.segment_index}.")
        if duration > 0 and seg.end > duration + 0.05:
            raise ContractValidationError(f"Segment {seg.segment_index} end ({seg.end}s) exceeds video duration ({duration}s).")
        prev_end = seg.end


def create_edit_plan(
    video_analysis: VideoAnalysis | dict[str, Any] | Path,
    campaign_brief: dict[str, Any] | None = None,
    user_preferences: UserFeedback | dict[str, Any] | None = None,
    *,
    job_id: str = "ad_hoc",
    mode: str = "manual",
    project_dir: Path | None = None,
    transcript_segments: list[Any] | None = None,
    candidates: list[Any] | None = None,
    selected_candidate: dict[str, Any] | Any | None = None,
    candidate_evaluation: dict[str, Any] | None = None,
    routing_result: ContentRoutingResult | dict[str, Any] | None = None,
    editing_style: EditingStyle | str | None = None,
    framing_preference: str = "auto",
    max_reflection_attempts: int = 2,
    event_callback: Callable[[dict[str, Any]], None] | None = None,
) -> EditPlan:
    """Create, critique (bounded reflection), and validate an evidence-based EditPlan."""
    events: list[dict[str, Any]] = []
    _emit_cd_event(events, "creative_director_started", job_id, "started", {"mode": mode}, event_callback)

    try:
        analysis = _coerce_video_analysis(video_analysis)
        prefs = _coerce_dict(user_preferences)
        segments, resolved_transcript_path = _load_transcript_segments(analysis, transcript_segments)
        approved_assets = sc.load_approved_assets(project_dir) if project_dir is not None else []

        cand_id, window_start, window_end = _resolve_source_window(analysis, selected_candidate)

        # 1. Resolve Content Routing
        if routing_result is None:
            routing = route_content(
                analysis,
                job_id=job_id,
                candidate=selected_candidate,
                transcript_segments=segments,
                campaign_requirements=campaign_brief,
                user_preferences=prefs,
                events=events,
                event_callback=event_callback,
            )
        elif isinstance(routing_result, dict):
            routing = ContentRoutingResult(**routing_result)
        else:
            routing = routing_result

        # 2. Select Editing Style (campaign restrictions override style defaults)
        if isinstance(editing_style, EditingStyle):
            style = editing_style
            style_reasons = [f"Using caller-supplied style '{style.style_id}'."]
        elif isinstance(editing_style, str):
            style = get_editing_style(editing_style)
            style_reasons = [f"Using caller-supplied style_id '{style.style_id}'."]
        else:
            style, style_reasons = select_editing_style(
                routing.detected_content_type,
                campaign_rules=campaign_brief,
                user_preferences=prefs,
            )

        _emit_cd_event(
            events,
            "editing_style_selected",
            job_id,
            "completed",
            {"style_id": style.style_id, "content_type": routing.detected_content_type, "reasons": style_reasons},
            event_callback,
        )

        effective_framing = style.framing_preference if framing_preference == "auto" else framing_preference
        if campaign_brief and campaign_brief.get("restricted_crop") and effective_framing in {"auto", "native_vertical"}:
            effective_framing = "blur_backdrop"

        target_w, target_h, framing_mode = ec._target_dimensions(
            analysis.width, analysis.height, effective_framing
        )

        # 3. Build strategy sections
        hook, content_strategy = _build_hook_and_content_strategy(
            analysis, segments, candidates, window_start, window_end
        )
        plan_segments, pacing_instructions, visual_instructions = _build_pacing_and_segments(
            analysis, segments, approved_assets, effective_framing, style, window_start, window_end
        )
        caption_instructions = _build_caption_strategy(mode, analysis, segments, prefs, style, campaign_brief)
        audio_instructions = _build_audio_strategy(analysis, style)
        compliance, cta_instructions, risk_flags = _build_campaign_and_risks(
            campaign_brief, segments, analysis, style, target_w, target_h, window_start, window_end
        )

        uncertain_observations = list(routing.routing_warnings) + [
            "FFmpeg scdet detects visual change boundaries only; it does not inspect whether frames show a speaker, chart, or wallet.",
            "Visual asset matches are keyword-based suggestions and require human confirmation.",
        ]
        if not segments:
            uncertain_observations.append("Spoken content, hook quality, and caption emphasis are unknown because no transcript was available.")
        if analysis.fps is None:
            uncertain_observations.append("Source FPS could not be determined from metadata.")

        verified_evidence = {
            "source_video": analysis.source_video,
            "duration_seconds": analysis.duration_seconds,
            "resolution": f"{analysis.width}x{analysis.height}",
            "fps": analysis.fps,
            "video_codec": analysis.video_codec,
            "audio_codec": analysis.audio_codec,
            "has_audio": analysis.has_audio,
            "audio_mean_volume_db": analysis.audio_mean_volume_db,
            "audio_max_volume_db": analysis.audio_max_volume_db,
            "detected_cut_count": len(analysis.detected_cuts),
            "detected_silence_count": len(analysis.detected_silences),
            "transcript_path": resolved_transcript_path,
            "transcript_segment_count": len(segments),
            "approved_asset_count": len(approved_assets),
            "candidate_evaluation_score": (candidate_evaluation or {}).get("overall_score") if isinstance(candidate_evaluation, dict) else None,
        }

        rationale: list[dict[str, Any]] = [
            {
                "decision": "content_routing_and_style",
                "value": f"{routing.detected_content_type} -> {style.style_id}",
                "evidence": routing.supporting_evidence or style_reasons,
            },
            {
                "decision": "hook_selection",
                "value": hook.get("status"),
                "evidence": hook.get("evidence"),
            },
        ]

        warnings_list: list[str] = [r["message"] for r in risk_flags]
        if approved_assets == [] and any(
            s.visual_cue in {"chart_or_market_data", "wallet_or_onchain_data"} for s in plan_segments
        ):
            warnings_list.append("Visual cue suggests supporting chart/wallet asset, but no approved assets exist in assets/asset_manifest.csv.")

        timeline = {
            "source_start_ms": int(round(window_start * 1000)),
            "source_end_ms": int(round(window_end * 1000)),
            "segments": [
                {
                    "segment_index": s.segment_index,
                    "start_ms": int(round(s.start * 1000)),
                    "end_ms": int(round(s.end * 1000)),
                    "render_mode": s.render_mode,
                    "zoom_style": s.zoom_style,
                    "framing_mode": s.framing_mode,
                }
                for s in plan_segments
            ],
        }

        objective = (
            str(campaign_brief.get("objective"))
            if campaign_brief and campaign_brief.get("objective")
            else (
                "Discover and frame high-retention vertical moments from long-form source."
                if mode == "automatic"
                else "Polish pre-clipped short video with clean vertical framing, subtle motion, and balanced audio."
            )
        )

        plan = EditPlan(
            job_id=job_id,
            mode=mode,
            source_video=analysis.source_video,
            target_width=target_w,
            target_height=target_h,
            preserve_existing_subtitles=caption_instructions["preserve_existing_subtitles"],
            add_new_captions=caption_instructions["add_new_captions"],
            segments=plan_segments,
            audio_policy={
                "leveling_enabled": analysis.has_audio,
                "target_lufs": style.audio_policy.get("target_lufs", -14),
                "fade_in_seconds": 0.12,
                "fade_out_seconds": 0.24,
            },
            source_info={
                "duration_seconds": analysis.duration_seconds,
                "width": analysis.width,
                "height": analysis.height,
                "fps": analysis.fps,
                "video_codec": analysis.video_codec,
                "audio_codec": analysis.audio_codec,
                "has_audio": analysis.has_audio,
            },
            editing_objective=objective,
            creative_direction={
                "overall_style": f"{framing_mode}_vertical_retention_edit",
                "style_id": style.style_id,
                "content_type": routing.detected_content_type,
                "user_preferences_applied": prefs,
                "total_segments": len(plan_segments),
            },
            content_strategy=content_strategy,
            hook_recommendation=hook,
            pacing_instructions=pacing_instructions,
            caption_instructions=caption_instructions,
            visual_instructions=visual_instructions,
            audio_instructions=audio_instructions,
            campaign_compliance=compliance,
            cta_instructions=cta_instructions,
            risk_flags=risk_flags,
            confidence_and_uncertainty={
                "overall_confidence": "medium" if segments else "low",
                "uncertain_count": len(uncertain_observations),
                "unknown_fields": [
                    k for k, v in (
                        ("transcript", bool(segments)),
                        ("fps", analysis.fps is not None),
                        ("audio_loudness", (not analysis.has_audio) or (analysis.audio_mean_volume_db is not None)),
                    )
                    if not v
                ],
            },
            verified_evidence=verified_evidence,
            uncertain_observations=uncertain_observations,
            execution_compatibility={
                "executable_today": [
                    "vertical_reframing_and_blur_backdrop",
                    "subtle_push_in_zoom",
                    "loudnorm_minus_14_lufs_audio_polish",
                    "approved_asset_overlay_and_broll_inset",
                    "ass_srt_captions_in_automatic_mode",
                ],
                "requires_future_specialists": [
                    "automatic_silence_trimming",
                    "kinetic_typography_and_emphasis_captions",
                    "speaker_aware_smart_reframing",
                    "automated_cta_endcard_and_disclaimer_cards",
                ],
            },
            candidate_id=cand_id,
            plan_version=1,
            content_type=routing.detected_content_type,
            selected_style=style.style_id,
            creative_decisions={
                "hook_strategy": "source_based_hook" if hook.get("status") == "recommended" else "unknown_no_transcript",
                "story_structure": [s.visual_cue for s in plan_segments],
                "ending_strategy": "natural_conclusion" if segments else "source_end",
            },
            timeline=timeline,
            caption_plan=caption_instructions,
            visual_plan={"style_treatment": style.visual_treatment, "instructions": visual_instructions},
            motion_plan=style.motion_policy,
            audio_plan=audio_instructions,
            framing_plan={
                "framing_mode": framing_mode,
                "target_width": target_w,
                "target_height": target_h,
                "allows_crop": style.allows_crop,
            },
            creative_rationale=rationale,
            warnings=warnings_list,
            requires_user_approval=True,
        )
        _emit_cd_event(events, "creative_plan_generated", job_id, "completed", {"plan_version": plan.plan_version}, event_callback)

        # 4. Bounded Creative Reflection
        for attempt in range(1, max(0, max_reflection_attempts) + 1):
            issues = _critique_edit_plan(plan, analysis, style, campaign_brief)
            _emit_cd_event(
                events,
                "creative_critique_completed",
                job_id,
                "completed",
                {"attempt": attempt, "issue_count": len(issues)},
                event_callback,
            )
            if not issues:
                break
            changes = _revise_edit_plan(plan, issues, style)
            if not changes:
                break
            plan.reflection_history.append({
                "attempt": attempt,
                "issues_found": [i["code"] for i in issues],
                "reasons": [i["reason"] for i in issues],
                "changes_applied": changes,
                "resulting_plan_version": plan.plan_version,
            })
            _emit_cd_event(
                events,
                "creative_plan_revised",
                job_id,
                "completed",
                {"attempt": attempt, "plan_version": plan.plan_version, "changes": changes},
                event_callback,
            )

        # 5. Final schema & source timestamp validation
        validate_edit_plan(plan, analysis)
        _emit_cd_event(events, "edit_plan_validated", job_id, "completed", {"plan_version": plan.plan_version}, event_callback)
        _emit_cd_event(events, "creative_director_completed", job_id, "completed", {"plan_version": plan.plan_version}, event_callback)
        plan.events = events
        return plan
    except Exception as exc:
        _emit_cd_event(events, "creative_director_failed", job_id, "failed", {"error": str(exc)}, event_callback)
        raise
