from __future__ import annotations

"""Content Router (Task 05 — Part 1).

Deterministically classifies candidate/video content into one of 8 supported
categories using available transcript, candidate, visual, audio, speaker,
campaign, and user-preference signals, with an optional SemanticClassifier
extension interface disabled by default.
"""

import logging
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol

import moment_finder as mf
from production.contracts import VideoAnalysis, utc_now_iso
from production.editing_styles import CONTENT_TYPE_TO_STYLE

logger = logging.getLogger("memecoin.content_router")

CONTENT_CATEGORIES = (
    "podcast_interview",
    "crypto_news_commentary",
    "educational_explainer",
    "screen_recording_demo",
    "meme_reaction",
    "storytelling_narrative",
    "promotional_campaign",
    "other_unknown",
)

WORKFLOW_FOR_CATEGORY: dict[str, str] = {
    "podcast_interview": "podcast_speaker_workflow",
    "crypto_news_commentary": "crypto_commentary_workflow",
    "educational_explainer": "explainer_graphics_workflow",
    "screen_recording_demo": "screen_demo_preservation_workflow",
    "meme_reaction": "reaction_punchline_workflow",
    "storytelling_narrative": "narrative_broll_workflow",
    "promotional_campaign": "campaign_compliant_promo_workflow",
    "other_unknown": "conservative_clean_workflow",
}

CATEGORY_KEYWORDS: dict[str, set[str]] = {
    "podcast_interview": {"podcast", "interview", "guest", "host", "asked", "question", "conversation", "episode"},
    "crypto_news_commentary": {
        "memecoin", "memecoins", "crypto", "token", "solana", "dexscreener", "raydium",
        "pump", "dump", "rug", "marketcap", "liquidity", "whale", "bull", "bear", "breaking", "news",
    },
    "educational_explainer": {
        "how", "why", "explain", "step", "tutorial", "guide", "learn", "lesson",
        "example", "reason", "understand", "difference", "strategy", "mistake", "avoid",
    },
    "screen_recording_demo": {
        "screen", "dashboard", "click", "button", "tab", "chart", "wallet", "solscan",
        "bubblemaps", "dexscreener", "interface", "cursor", "demo", "walkthrough", "browser",
    },
    "meme_reaction": {
        "lol", "lmao", "bro", "insane", "crazy", "hilarious", "react", "reaction",
        "meme", "no way", "wtf", "cooked", "unbelievable", "crying",
    },
    "storytelling_narrative": {
        "story", "remember", "happened", "started", "journey", "then", "finally",
        "experience", "night", "morning", "month", "year", "lost", "turned",
    },
    "promotional_campaign": {
        "sponsored", "partner", "discount", "code", "link", "bio", "join", "signup",
        "campaign", "giveaway", "airdrop", "presale", "promo", "official",
    },
}


class SemanticClassifier(Protocol):
    """Optional interface for future semantic/LLM classification (disabled by default)."""

    def classify(
        self,
        transcript_text: str,
        video_analysis: VideoAnalysis,
        candidate: dict[str, Any] | None,
    ) -> dict[str, Any] | None: ...


@dataclass
class ContentRoutingResult:
    detected_content_type: str
    confidence: str
    supporting_evidence: list[str] = field(default_factory=list)
    selected_editing_workflow: str = "conservative_clean_workflow"
    recommended_style_id: str = "balanced_clean"
    alternative_workflows: list[dict[str, Any]] = field(default_factory=list)
    routing_warnings: list[str] = field(default_factory=list)
    semantic_classifier_used: bool = False
    category_scores: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _emit_router_event(
    events: list[dict[str, Any]] | None,
    event_type: str,
    job_id: str,
    status: str,
    metadata: dict[str, Any] | None = None,
    event_callback: Callable[[dict[str, Any]], None] | None = None,
) -> None:
    evt = {
        "event_type": event_type,
        "job_id": job_id,
        "component": "content_router",
        "timestamp": utc_now_iso(),
        "status": status,
        "metadata": metadata or {},
    }
    if events is not None:
        events.append(evt)
    logger.info("%s job_id=%s status=%s metadata=%s", event_type, job_id, status, metadata or {})
    if event_callback is not None:
        event_callback(evt)


def _coerce_analysis(source: VideoAnalysis | dict[str, Any] | Path) -> VideoAnalysis:
    if isinstance(source, VideoAnalysis):
        return source
    if isinstance(source, Path):
        return VideoAnalysis.load(source)
    if isinstance(source, dict):
        return VideoAnalysis(**source)
    raise TypeError(f"Unsupported video_analysis type: {type(source).__name__}")


def route_content(
    video_analysis: VideoAnalysis | dict[str, Any] | Path,
    *,
    job_id: str = "ad_hoc",
    candidate: dict[str, Any] | Any | None = None,
    transcript_segments: list[Any] | None = None,
    speaker_info: dict[str, Any] | None = None,
    campaign_requirements: dict[str, Any] | None = None,
    user_preferences: dict[str, Any] | None = None,
    semantic_classifier: SemanticClassifier | None = None,
    events: list[dict[str, Any]] | None = None,
    event_callback: Callable[[dict[str, Any]], None] | None = None,
) -> ContentRoutingResult:
    """Analyze available signals and route candidate/video to an editing workflow."""
    _emit_router_event(
        events,
        "content_routing_started",
        job_id,
        "started",
        {"semantic_classifier_enabled": semantic_classifier is not None},
        event_callback,
    )

    analysis = _coerce_analysis(video_analysis)
    warnings: list[str] = [
        "Deterministic keyword/structural classification is heuristic-based and does not perform human-level semantic video understanding."
    ]
    evidence: list[str] = []

    # Collect text from candidate or transcript segments
    text_parts: list[str] = []
    if candidate is not None:
        if isinstance(candidate, dict):
            if candidate.get("transcript_excerpt"):
                text_parts.append(str(candidate["transcript_excerpt"]))
        elif getattr(candidate, "text", None):
            text_parts.append(str(candidate.text))
    if not text_parts and transcript_segments:
        text_parts.extend(str(getattr(s, "text", "")).strip() for s in transcript_segments)
    if not text_parts and analysis.transcript_path:
        t_path = Path(analysis.transcript_path)
        if t_path.is_file():
            try:
                segs = mf.parse_subtitles(t_path)
                text_parts.extend(s.text for s in segs)
            except (OSError, RuntimeError, ValueError):
                pass

    full_text = " ".join(p for p in text_parts if p).strip()
    tokens = set(mf.tokenize(full_text))
    lower_text = full_text.lower()

    if not full_text:
        warnings.append("Transcript unavailable; content routing relies on video/audio metadata only.")
    if not analysis.detected_cuts:
        warnings.append("No scene cuts detected or scdet unavailable; visual pacing signals are limited.")

    scores: dict[str, int] = {cat: 0 for cat in CONTENT_CATEGORIES if cat != "other_unknown"}

    # 1. Keyword signals from transcript
    for cat, kw_set in CATEGORY_KEYWORDS.items():
        hits = sorted(tokens & kw_set)
        if hits:
            scores[cat] += len(hits) * 10
            evidence.append(f"{cat} keyword hits: {', '.join(hits[:5])}")

    # Phrase-level reaction / explainer / promo patterns
    if re.search(r"\bno way\b|\boh my god\b|!{1,}", lower_text):
        scores["meme_reaction"] += 12
    if re.search(r"^(?:how|why)\b|\bstep\s+(?:one|two|1|2)\b", lower_text):
        scores["educational_explainer"] += 12

    # 2. Visual / structural / audio / speaker signals
    if analysis.width > analysis.height and len(analysis.detected_cuts) <= 1 and any(
        w in tokens for w in {"click", "chart", "wallet", "dashboard", "solscan", "dexscreener", "screen", "tab"}
    ):
        scores["screen_recording_demo"] += 20
        evidence.append("Landscape aspect ratio with few cuts and UI/chart terms favors screen_recording_demo.")

    if speaker_info and int(speaker_info.get("speaker_count", 0) or 0) >= 2:
        scores["podcast_interview"] += 25
        evidence.append(f"Multiple speakers reported ({speaker_info['speaker_count']}).")

    if len(analysis.detected_cuts) == 0 and analysis.has_audio and (
        analysis.audio_mean_volume_db is not None and analysis.audio_mean_volume_db > -25.0
    ) and not full_text:
        # Without transcript, cannot safely classify beyond other_unknown
        warnings.append("Insufficient spoken evidence to infer a specific content category.")

    if campaign_requirements:
        if campaign_requirements.get("cta") or campaign_requirements.get("mandatory_messages") or campaign_requirements.get("required_disclosures"):
            scores["promotional_campaign"] += 15
            evidence.append("Campaign requirements include CTA/mandatory messages/disclosures.")
        explicit_cat = campaign_requirements.get("content_type")
        if explicit_cat in CONTENT_CATEGORIES and explicit_cat != "other_unknown":
            scores[explicit_cat] += 40
            evidence.append(f"Campaign requirements specified content_type='{explicit_cat}'.")

    if user_preferences:
        pref_cat = user_preferences.get("content_type")
        if pref_cat in CONTENT_CATEGORIES and pref_cat != "other_unknown":
            scores[pref_cat] += 30
            evidence.append(f"User preferences specified content_type='{pref_cat}'.")

    # Optional semantic classifier hook (disabled by default)
    semantic_used = False
    if semantic_classifier is not None:
        sem_out = semantic_classifier.classify(
            full_text,
            analysis,
            candidate if isinstance(candidate, dict) else None,
        )
        if sem_out and sem_out.get("content_type") in scores:
            semantic_used = True
            scores[sem_out["content_type"]] += int(sem_out.get("boost", 25))
            evidence.append(f"Semantic classifier suggested '{sem_out['content_type']}'.")

    ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
    top_cat, top_score = ranked[0]

    if top_score < 15:
        detected = "other_unknown"
        confidence = "low"
        evidence.append("No category reached confidence threshold; routed to other_unknown.")
    else:
        detected = top_cat
        second_score = ranked[1][1] if len(ranked) > 1 else 0
        if top_score >= 30 and (top_score - second_score) >= 10:
            confidence = "high"
        elif top_score >= 20:
            confidence = "medium"
        else:
            confidence = "low"

    alternatives = [
        {
            "content_type": cat,
            "workflow": WORKFLOW_FOR_CATEGORY[cat],
            "style_id": CONTENT_TYPE_TO_STYLE[cat],
            "score": sc_val,
        }
        for cat, sc_val in ranked[1:4]
        if sc_val > 0
    ]

    result = ContentRoutingResult(
        detected_content_type=detected,
        confidence=confidence,
        supporting_evidence=evidence,
        selected_editing_workflow=WORKFLOW_FOR_CATEGORY[detected],
        recommended_style_id=CONTENT_TYPE_TO_STYLE[detected],
        alternative_workflows=alternatives,
        routing_warnings=warnings,
        semantic_classifier_used=semantic_used,
        category_scores=scores,
    )

    _emit_router_event(
        events,
        "content_type_detected",
        job_id,
        "completed",
        {
            "detected_content_type": detected,
            "confidence": confidence,
            "workflow": result.selected_editing_workflow,
            "recommended_style_id": result.recommended_style_id,
        },
        event_callback,
    )
    return result
