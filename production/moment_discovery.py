from __future__ import annotations

"""Moment Discovery Engine (Task 03) — Offline-first candidate generation,
7-dimension evaluation, configurable ranking, context validation, and event emission.

Consumes Task 02's VideoAnalysis (video_analysis.json) without duplicating
FFprobe, Whisper, audio analysis, or scdet processing.
"""

import json
import logging
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol

import moment_finder as mf
from production.contracts import VideoAnalysis, utc_now_iso

logger = logging.getLogger("memecoin.moment_discovery")

DEFAULT_DIMENSION_WEIGHTS: dict[str, float] = {
    "hook": 0.22,
    "information_value": 0.20,
    "emotional_engagement": 0.12,
    "context": 0.16,
    "story": 0.10,
    "ending": 0.12,
    "short_form_suitability": 0.08,
}

EMOTIONAL_TERMS = {
    "insane", "crazy", "massive", "huge", "warning", "trap", "scam", "rug",
    "mistake", "never", "stop", "secret", "truth", "shocking", "panic", "fear",
    "greed", "lost", "lose", "win", "winning", "exploded", "crashed", "wiped",
}


class SemanticEvaluator(Protocol):
    """Optional interface for future semantic/LLM evaluators (disabled by default)."""

    def evaluate(
        self,
        candidate: dict[str, Any],
        video_analysis: VideoAnalysis,
    ) -> dict[str, Any] | None: ...


@dataclass
class MomentDiscoveryConfig:
    min_duration_seconds: float = mf.DEFAULT_MIN_SECONDS
    max_duration_seconds: float = mf.DEFAULT_MAX_SECONDS
    target_duration_seconds: float | None = None
    max_candidates: int = mf.DEFAULT_MAX_CLIPS
    max_overlap_ratio: float = 0.45
    min_word_count: int = 12
    weights: dict[str, float] = field(default_factory=lambda: dict(DEFAULT_DIMENSION_WEIGHTS))


def resolve_duration_config(
    config: MomentDiscoveryConfig | None,
    campaign_brief: dict[str, Any] | None,
) -> MomentDiscoveryConfig:
    """Merge default/user config with campaign-specific duration requirements."""
    cfg = config or MomentDiscoveryConfig()
    min_s = float(cfg.min_duration_seconds)
    max_s = float(cfg.max_duration_seconds)
    target_s = cfg.target_duration_seconds

    if campaign_brief:
        fmt = campaign_brief.get("output_format_requirements", {})
        if isinstance(fmt, dict):
            if fmt.get("min_duration_seconds") is not None:
                min_s = float(fmt["min_duration_seconds"])
            if fmt.get("max_duration_seconds") is not None:
                max_s = float(fmt["max_duration_seconds"])
            if fmt.get("target_duration_seconds") is not None:
                target_s = float(fmt["target_duration_seconds"])
        if campaign_brief.get("min_duration_seconds") is not None:
            min_s = float(campaign_brief["min_duration_seconds"])
        if campaign_brief.get("max_duration_seconds") is not None:
            max_s = float(campaign_brief["max_duration_seconds"])
        if campaign_brief.get("target_duration_seconds") is not None:
            target_s = float(campaign_brief["target_duration_seconds"])

    if min_s <= 0 or max_s < min_s:
        raise ValueError(f"Invalid duration constraints: min={min_s}, max={max_s}")

    return MomentDiscoveryConfig(
        min_duration_seconds=min_s,
        max_duration_seconds=max_s,
        target_duration_seconds=target_s,
        max_candidates=cfg.max_candidates,
        max_overlap_ratio=cfg.max_overlap_ratio,
        min_word_count=cfg.min_word_count,
        weights=dict(cfg.weights),
    )


def _coerce_video_analysis(source: VideoAnalysis | dict[str, Any] | Path) -> VideoAnalysis:
    if isinstance(source, VideoAnalysis):
        return source
    if isinstance(source, Path):
        return VideoAnalysis.load(source)
    if isinstance(source, dict):
        return VideoAnalysis(**source)
    raise TypeError(f"Unsupported video_analysis type: {type(source).__name__}")


def _emit_event(
    events: list[dict[str, Any]],
    event_type: str,
    job_id: str,
    details: dict[str, Any] | None = None,
    event_callback: Callable[[dict[str, Any]], None] | None = None,
) -> None:
    event = {
        "event_type": event_type,
        "job_id": job_id,
        "timestamp": utc_now_iso(),
        "details": details or {},
    }
    events.append(event)
    logger.info("%s job_id=%s details=%s", event_type, job_id, details or {})
    if event_callback is not None:
        event_callback(event)


def _validate_and_clean_segments(
    raw_segments: list[Any],
    duration_seconds: float,
) -> tuple[list[mf.Segment], list[str]]:
    """Filter invalid timestamps without inventing or altering spoken text."""
    valid: list[mf.Segment] = []
    warnings: list[str] = []
    for idx, seg in enumerate(raw_segments):
        start = float(getattr(seg, "start", -1.0))
        end = float(getattr(seg, "end", -1.0))
        text = str(getattr(seg, "text", "")).strip()
        if start < 0 or end <= start:
            warnings.append(f"Skipped invalid segment #{idx + 1}: start={start}, end={end}.")
            continue
        if duration_seconds > 0 and start >= duration_seconds:
            warnings.append(f"Skipped out-of-range segment #{idx + 1}: start={start} >= duration={duration_seconds}.")
            continue
        clamped_end = min(end, duration_seconds) if duration_seconds > 0 else end
        if clamped_end <= start:
            continue
        if not text:
            continue
        valid.append(mf.Segment(start=start, end=clamped_end, text=text))
    valid.sort(key=lambda item: (item.start, item.end))
    return valid, warnings


def _generate_candidate_spans(
    segments: list[mf.Segment],
    cfg: MomentDiscoveryConfig,
) -> list[dict[str, Any]]:
    """Combine consecutive segments into candidate spans respecting boundaries & durations."""
    if not segments:
        return []

    spans: list[dict[str, Any]] = []
    seen_keys: set[tuple[int, int]] = set()
    natural_starts = [i for i in range(len(segments)) if mf._is_natural_start(segments, i)]
    start_indices = natural_starts if natural_starts else list(range(len(segments)))

    # Include non-natural starts as fallback only if no natural starts yield valid spans.
    for pass_indices in (start_indices, list(range(len(segments)))):
        for i in pass_indices:
            start = segments[i].start
            collected_segs: list[mf.Segment] = []
            for j in range(i, len(segments)):
                if j > i and segments[j].start - segments[j - 1].end > 4.5:
                    break
                collected_segs.append(segments[j])
                end = segments[j].end
                dur = end - start
                if dur > cfg.max_duration_seconds:
                    break
                if dur < cfg.min_duration_seconds:
                    continue
                # Prefer ending at a natural sentence boundary when available, but keep all valid spans for scoring.
                key = (int(round(start * 1000)), int(round(end * 1000)))
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                full_text = mf.join_transcript_parts([s.text for s in collected_segs]).strip()
                spans.append({
                    "start": start,
                    "end": end,
                    "duration_seconds": round(dur, 3),
                    "segments": list(collected_segs),
                    "transcript_excerpt": full_text,
                    "opening_excerpt": collected_segs[0].text.strip(),
                    "closing_excerpt": collected_segs[-1].text.strip(),
                    "natural_start": mf._is_natural_start(segments, i),
                    "sentence_end": mf._is_sentence_end(collected_segs[-1].text),
                })
        if spans:
            break
    return spans


def _evaluate_dimensions(
    span: dict[str, Any],
    analysis: VideoAnalysis,
    cfg: MomentDiscoveryConfig,
) -> dict[str, dict[str, Any]]:
    """Score 7 dimensions offline-first with explicit evidence, confidence, and warnings."""
    text = span["transcript_excerpt"]
    opening = span["opening_excerpt"]
    closing = span["closing_excerpt"]
    dur = float(span["duration_seconds"])
    words = mf.tokenize(text)
    word_count = len(words)
    norm_open = re.sub(r"\s+", " ", opening.lower()).strip()

    # 1. Hook potential
    hook_match = any(re.search(pat, norm_open) for pat in mf.HOOK_PATTERNS)
    has_q = "?" in opening
    hook_score = 35
    hook_evidence: list[str] = []
    if hook_match:
        hook_score += 35
        hook_evidence.append(f"Opening matches hook pattern: '{opening[:80]}'")
    if has_q:
        hook_score += 20
        hook_evidence.append("Opening poses a direct question.")
    if span["natural_start"]:
        hook_score += 10
        hook_evidence.append("Starts on a natural sentence/pause boundary.")
    if words and words[0] in mf.BAD_OPENERS and not hook_match:
        hook_score = max(10, hook_score - 20)
        hook_evidence.append(f"Starts with weak/filler opener '{words[0]}'.")
    hook_dim = {
        "score": min(100, hook_score),
        "evidence": hook_evidence or ["Evaluated opening transcript text."],
        "explanation": "Heuristic hook score from opening syntax, question presence, and boundary cleanliness.",
        "confidence": "medium",
        "warnings": [] if hook_match or has_q else ["Opening lacks explicit question or strong hook pattern."],
    }

    # 2. Information value
    val_hits = sorted(set(words) & mf.VALUE_TERMS)
    topic_hits = sorted(set(words) & mf.TOPIC_TERMS)
    has_nums = bool(re.search(r"(?:\$[0-9]+|\b[0-9]+(?:\.[0-9]+)?\s*(?:%|x|k|m|b)\b)", text.lower()))
    info_score = min(100, 25 + len(val_hits) * 12 + len(topic_hits) * 10 + (15 if has_nums else 0))
    info_dim = {
        "score": info_score,
        "evidence": [
            f"Value terms ({len(val_hits)}): {', '.join(val_hits[:5]) or 'none'}",
            f"Topic terms ({len(topic_hits)}): {', '.join(topic_hits[:5]) or 'none'}",
        ],
        "explanation": "Measured from explanatory/crypto-domain vocabulary and concrete numeric claims.",
        "confidence": "medium",
        "warnings": [] if (val_hits or topic_hits) else ["Low domain/explanatory keyword density."],
    }

    # 3. Emotional engagement
    emo_hits = sorted(set(words) & EMOTIONAL_TERMS)
    exclamations = text.count("!") + text.count("?")
    emo_score = min(100, 25 + len(emo_hits) * 18 + min(25, exclamations * 12))
    emo_dim = {
        "score": emo_score,
        "evidence": [f"High-arousal/risk words: {', '.join(emo_hits[:5]) or 'none'}", f"Punctuation emphasis count: {exclamations}"],
        "explanation": "Heuristic engagement estimate from high-signal emotional/risk terms and punctuation.",
        "confidence": "low",
        "warnings": ["Deterministic text heuristics cannot measure vocal tone or facial emotion."],
    }

    # 4. Context completeness
    ctx_score = 40
    ctx_evidence: list[str] = []
    ctx_warnings: list[str] = []
    if span["natural_start"]:
        ctx_score += 25
        ctx_evidence.append("Begins at a natural sentence/pause boundary.")
    else:
        ctx_warnings.append("Begins mid-flow without a clear sentence break.")
    if word_count >= cfg.min_word_count:
        ctx_score += 20
        ctx_evidence.append(f"Contains {word_count} spoken words (>= {cfg.min_word_count}).")
    else:
        ctx_warnings.append(f"Low word count ({word_count} < {cfg.min_word_count}).")
    if words and words[0] not in {"it", "they", "them", "this", "that", "these", "those"}:
        ctx_score += 15
    else:
        ctx_warnings.append("Opening pronoun may depend on prior context.")
    ctx_dim = {
        "score": min(100, ctx_score),
        "evidence": ctx_evidence or ["Evaluated transcript boundary and word count."],
        "explanation": "Assesses whether the excerpt starts cleanly and contains enough spoken context.",
        "confidence": "medium",
        "warnings": ctx_warnings,
    }

    # 5. Story development
    seg_count = len(span["segments"])
    cuts_in_span = [
        c for c in analysis.detected_cuts
        if span["start"] < float(c.get("time", -1)) < span["end"]
    ]
    story_score = min(100, 30 + min(40, seg_count * 10) + min(30, len(cuts_in_span) * 15))
    story_warnings = [] if analysis.detected_cuts else ["Scene cut metadata unavailable or zero cuts detected."]
    story_dim = {
        "score": story_score,
        "evidence": [
            f"Combines {seg_count} consecutive transcript segment(s).",
            f"Measured FFmpeg scdet cuts inside span: {len(cuts_in_span)}.",
        ],
        "explanation": "Combines multi-segment progression with measured visual scene changes.",
        "confidence": "low" if not analysis.detected_cuts else "medium",
        "warnings": story_warnings,
    }

    # 6. Ending and payoff
    last_word = words[-1] if words else ""
    end_score = 30
    end_warnings: list[str] = []
    if span["sentence_end"]:
        end_score += 45
    else:
        end_warnings.append("Closing line lacks terminal sentence punctuation.")
    if last_word not in mf.BAD_ENDINGS:
        end_score += 25
    else:
        end_warnings.append(f"Ends on trailing word '{last_word}'.")
    end_dim = {
        "score": min(100, end_score),
        "evidence": [f"Closing excerpt: '{closing[:80]}'"],
        "explanation": "Evaluates whether the closing line completes a thought without cutting off mid-clause.",
        "confidence": "medium",
        "warnings": end_warnings,
    }

    # 7. Short-form suitability
    target = cfg.target_duration_seconds or min(
        cfg.max_duration_seconds, max(cfg.min_duration_seconds, 30.0)
    )
    dur_diff = abs(dur - target)
    suit_score = int(round(max(20, min(100, 95 - dur_diff * 2.5))))
    suit_warnings: list[str] = []
    if not analysis.has_audio:
        suit_score = max(10, suit_score - 25)
        suit_warnings.append("Source video has no audio track.")
    elif analysis.audio_mean_volume_db is None:
        suit_warnings.append("Audio loudness measurements unavailable.")
    suit_dim = {
        "score": suit_score,
        "evidence": [
            f"Duration {dur:.2f}s vs target {target:.2f}s (allowed {cfg.min_duration_seconds:.1f}s–{cfg.max_duration_seconds:.1f}s).",
            f"Has audio: {analysis.has_audio}, mean loudness: {analysis.audio_mean_volume_db} dB.",
        ],
        "explanation": "Measured duration alignment with short-form target and audio readiness.",
        "confidence": "high",
        "warnings": suit_warnings,
    }

    return {
        "hook": hook_dim,
        "information_value": info_dim,
        "emotional_engagement": emo_dim,
        "context": ctx_dim,
        "story": story_dim,
        "ending": end_dim,
        "short_form_suitability": suit_dim,
    }


def _validate_context(
    span: dict[str, Any],
    dim_details: dict[str, dict[str, Any]],
    analysis: VideoAnalysis,
    cfg: MomentDiscoveryConfig,
) -> tuple[bool, list[str]]:
    """Validate independence, context, ending, campaign duration, and timestamp integrity."""
    reasons: list[str] = []
    dur = float(span["duration_seconds"])
    words = mf.tokenize(span["transcript_excerpt"])

    if span["start"] < 0 or span["end"] <= span["start"]:
        reasons.append("Invalid source timestamps.")
    if analysis.duration_seconds > 0 and span["end"] > analysis.duration_seconds + 0.05:
        reasons.append("Candidate end exceeds source video duration.")
    if dur < cfg.min_duration_seconds or dur > cfg.max_duration_seconds:
        reasons.append(
            f"Duration {dur:.2f}s outside campaign bounds [{cfg.min_duration_seconds:.1f}s, {cfg.max_duration_seconds:.1f}s]."
        )
    if len(words) < cfg.min_word_count:
        reasons.append(f"Insufficient spoken material ({len(words)} words < {cfg.min_word_count}).")
    if dim_details["context"]["score"] < 40:
        reasons.append("Insufficient standalone context.")
    if not span["sentence_end"] and dim_details["ending"]["score"] < 45:
        reasons.append("Incomplete ending (cuts off mid-thought).")

    return len(reasons) == 0, reasons


def _weighted_overall_score(
    dim_details: dict[str, dict[str, Any]],
    weights: dict[str, float],
) -> float:
    total_w = sum(max(0.0, float(weights.get(k, 0.0))) for k in dim_details)
    if total_w <= 0:
        return 0.0
    weighted = sum(
        dim_details[k]["score"] * max(0.0, float(weights.get(k, 0.0)))
        for k in dim_details
    )
    return round(weighted / total_w, 2)


def discover_moments(
    video_analysis: VideoAnalysis | dict[str, Any] | Path,
    *,
    job_id: str = "ad_hoc",
    transcript_segments: list[Any] | None = None,
    campaign_brief: dict[str, Any] | None = None,
    config: MomentDiscoveryConfig | None = None,
    semantic_evaluator: SemanticEvaluator | None = None,
    output_path: Path | None = None,
    event_callback: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Run Moment Discovery on Task 02 VideoAnalysis output."""
    events: list[dict[str, Any]] = []
    _emit_event(events, "moment_discovery_started", job_id, {"semantic_evaluator_enabled": semantic_evaluator is not None}, event_callback)

    try:
        analysis = _coerce_video_analysis(video_analysis)
        cfg = resolve_duration_config(config, campaign_brief)

        raw_segments: list[Any] = []
        if transcript_segments is not None:
            raw_segments = list(transcript_segments)
        elif analysis.transcript_path:
            t_path = Path(analysis.transcript_path)
            if t_path.is_file():
                raw_segments = mf.parse_subtitles(t_path)

        segments, seg_warnings = _validate_and_clean_segments(raw_segments, analysis.duration_seconds)

        _emit_event(
            events,
            "candidate_generation_started",
            job_id,
            {
                "segment_count": len(segments),
                "min_duration_seconds": cfg.min_duration_seconds,
                "max_duration_seconds": cfg.max_duration_seconds,
            },
            event_callback,
        )

        spans = _generate_candidate_spans(segments, cfg)
        evaluated: list[dict[str, Any]] = []

        for idx, span in enumerate(spans, start=1):
            cid = f"candidate_{idx:03d}"
            start_ms = int(round(span["start"] * 1000))
            end_ms = int(round(span["end"] * 1000))
            _emit_event(events, "candidate_created", job_id, {"candidate_id": cid, "start_ms": start_ms, "end_ms": end_ms}, event_callback)

            dim_details = _evaluate_dimensions(span, analysis, cfg)
            overall = _weighted_overall_score(dim_details, cfg.weights)

            if semantic_evaluator is not None:
                sem_res = semantic_evaluator.evaluate(
                    {"candidate_id": cid, "start_ms": start_ms, "end_ms": end_ms, "transcript_excerpt": span["transcript_excerpt"]},
                    analysis,
                )
                if sem_res and isinstance(sem_res.get("score_adjustment"), (int, float)):
                    overall = round(max(0.0, min(100.0, overall + float(sem_res["score_adjustment"]))), 2)

            scores = {k: dim_details[k]["score"] for k in dim_details}
            evidence = [ev for d in dim_details.values() for ev in d["evidence"]]
            warnings = list(seg_warnings) + [w for d in dim_details.values() for w in d["warnings"]]
            weaknesses = [w for d in dim_details.values() for w in d["warnings"]]

            is_valid, reject_reasons = _validate_context(span, dim_details, analysis, cfg)
            confidence = "medium" if (analysis.detected_cuts or analysis.audio_mean_volume_db is not None) else "low"

            cand_entry = {
                "candidate_id": cid,
                "rank": 0,
                "start_ms": start_ms,
                "end_ms": end_ms,
                "duration_seconds": span["duration_seconds"],
                "transcript_excerpt": span["transcript_excerpt"],
                "opening_excerpt": span["opening_excerpt"],
                "closing_excerpt": span["closing_excerpt"],
                "scores": scores,
                "dimension_details": dim_details,
                "overall_score": overall,
                "confidence": confidence,
                "evidence": evidence,
                "warnings": warnings,
                "weaknesses": weaknesses,
                "context_validation": {"valid": is_valid, "reasons": reject_reasons},
                "selection_status": "candidate" if is_valid else "rejected",
            }
            _emit_event(events, "candidate_scored", job_id, {"candidate_id": cid, "overall_score": overall, "valid": is_valid}, event_callback)
            if not is_valid:
                _emit_event(events, "candidate_rejected", job_id, {"candidate_id": cid, "reasons": reject_reasons}, event_callback)
            evaluated.append(cand_entry)

        # Rank all candidates by overall_score descending, then duration proximity.
        target_dur = cfg.target_duration_seconds or min(cfg.max_duration_seconds, max(cfg.min_duration_seconds, 30.0))
        evaluated.sort(
            key=lambda c: (c["context_validation"]["valid"], c["overall_score"], -abs(c["duration_seconds"] - target_dur)),
            reverse=True,
        )

        selected: list[dict[str, Any]] = []
        for rank, cand in enumerate(evaluated, start=1):
            cand["rank"] = rank
            if cand["selection_status"] == "rejected":
                continue
            if len(selected) >= cfg.max_candidates:
                continue
            overlaps = False
            for chosen in selected:
                inter = max(0, min(cand["end_ms"], chosen["end_ms"]) - max(cand["start_ms"], chosen["start_ms"]))
                min_len = max(1, min(cand["end_ms"] - cand["start_ms"], chosen["end_ms"] - chosen["start_ms"]))
                if (inter / min_len) >= cfg.max_overlap_ratio:
                    overlaps = True
                    break
            if overlaps:
                cand["selection_status"] = "rejected"
                cand["context_validation"]["reasons"].append("Excessive overlap with higher-ranked selected candidate.")
                _emit_event(events, "candidate_rejected", job_id, {"candidate_id": cand["candidate_id"], "reasons": ["overlap"]}, event_callback)
            else:
                cand["selection_status"] = "selected"
                selected.append(cand)
                _emit_event(events, "candidate_selected", job_id, {"candidate_id": cand["candidate_id"], "rank": rank, "overall_score": cand["overall_score"]}, event_callback)

        result = {
            "job_id": job_id,
            "task": "moment_discovery",
            "schema_version": "1.0.0",
            "source_video": analysis.source_video,
            "duration_config": {
                "min_duration_seconds": cfg.min_duration_seconds,
                "max_duration_seconds": cfg.max_duration_seconds,
                "target_duration_seconds": cfg.target_duration_seconds,
                "max_candidates": cfg.max_candidates,
                "max_overlap_ratio": cfg.max_overlap_ratio,
            },
            "weights": cfg.weights,
            "semantic_evaluator_used": semantic_evaluator is not None,
            "selected_count": len(selected),
            "total_candidates": len(evaluated),
            "candidates": evaluated,
            "events": events,
            "limitations_note": (
                "Offline-first scoring uses measurable transcript, scene-cut, and audio signals; "
                "deterministic heuristics do not understand full semantic narrative quality."
            ),
        }

        _emit_event(
            events,
            "moment_discovery_completed",
            job_id,
            {"selected_count": len(selected), "total_candidates": len(evaluated)},
            event_callback,
        )

        if output_path is not None:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")

        return result
    except Exception as exc:
        _emit_event(events, "moment_discovery_failed", job_id, {"error": str(exc)}, event_callback)
        raise
