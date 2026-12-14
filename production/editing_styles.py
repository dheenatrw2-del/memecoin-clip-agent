from __future__ import annotations

"""Configurable Editing Style System (Task 05 — Part 2).

Defines reusable editing styles and deterministic style selection with
campaign-restriction awareness.
"""

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class EditingStyle:
    style_id: str
    display_name: str
    description: str
    framing_preference: str
    caption_style: dict[str, Any] = field(default_factory=dict)
    visual_treatment: dict[str, Any] = field(default_factory=dict)
    motion_policy: dict[str, Any] = field(default_factory=dict)
    audio_policy: dict[str, Any] = field(default_factory=dict)
    pacing_target_seconds: float = 4.0
    allows_crop: bool = True
    allows_zoom: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


DEFAULT_EDITING_STYLES: dict[str, EditingStyle] = {
    "premium_podcast": EditingStyle(
        style_id="premium_podcast",
        display_name="Premium Podcast",
        description="Natural cuts, speaker-focused framing, clean captions, limited visuals, subtle motion.",
        framing_preference="auto",
        caption_style={"density": "clean_phrase", "emphasis_level": "restrained", "preserve_speaker_words": True},
        visual_treatment={"overlay_frequency": "low", "prefer_speaker": True},
        motion_policy={"default_zoom": "gentle_push_in", "intensity": "subtle"},
        audio_policy={"target_lufs": -14, "sfx_level": "none", "music_level": "none"},
        pacing_target_seconds=5.0,
        allows_crop=True,
        allows_zoom=True,
    ),
    "high_energy_crypto": EditingStyle(
        style_id="high_energy_crypto",
        display_name="High-Energy Crypto",
        description="Strong opening, dynamic captions, relevant visual emphasis, fast understandable pacing, selective sound design.",
        framing_preference="blur_backdrop",
        caption_style={"density": "dynamic_short_phrase", "emphasis_level": "high", "preserve_speaker_words": True},
        visual_treatment={"overlay_frequency": "moderate_evidence_only", "prefer_speaker": False},
        motion_policy={"default_zoom": "gentle_push_in", "intensity": "moderate"},
        audio_policy={"target_lufs": -14, "sfx_level": "selective", "music_level": "optional_subtle"},
        pacing_target_seconds=3.2,
        allows_crop=True,
        allows_zoom=True,
    ),
    "educational_explainer": EditingStyle(
        style_id="educational_explainer",
        display_name="Educational Explainer",
        description="Information-focused captions, screen highlights where needed, supporting graphics, clear idea transitions.",
        framing_preference="blur_backdrop",
        caption_style={"density": "clear_informative", "emphasis_level": "medium", "preserve_speaker_words": True},
        visual_treatment={"overlay_frequency": "supporting_graphics", "prefer_speaker": False},
        motion_policy={"default_zoom": "gentle_push_in", "intensity": "subtle"},
        audio_policy={"target_lufs": -14, "sfx_level": "minimal_transition", "music_level": "none"},
        pacing_target_seconds=4.2,
        allows_crop=True,
        allows_zoom=True,
    ),
    "meme_reaction": EditingStyle(
        style_id="meme_reaction",
        display_name="Meme / Reaction",
        description="Reaction timing, comedic visual emphasis, appropriate sound effects, strong punchline delivery.",
        framing_preference="auto",
        caption_style={"density": "punchy_short", "emphasis_level": "high", "preserve_speaker_words": True},
        visual_treatment={"overlay_frequency": "reaction_emphasis", "prefer_speaker": True},
        motion_policy={"default_zoom": "gentle_push_in", "intensity": "punchy"},
        audio_policy={"target_lufs": -14, "sfx_level": "comedic_accents", "music_level": "none"},
        pacing_target_seconds=2.8,
        allows_crop=True,
        allows_zoom=True,
    ),
    "screen_recording": EditingStyle(
        style_id="screen_recording",
        display_name="Screen Recording",
        description="Preserve interface readability, use annotations where beneficial, respect crop/zoom restrictions.",
        framing_preference="blur_backdrop",
        caption_style={"density": "clean_non_obstructive", "emphasis_level": "low", "preserve_speaker_words": True},
        visual_treatment={"overlay_frequency": "annotations_only", "preserve_ui": True},
        motion_policy={"default_zoom": "steady", "intensity": "none"},
        audio_policy={"target_lufs": -14, "sfx_level": "none", "music_level": "none"},
        pacing_target_seconds=5.5,
        allows_crop=False,
        allows_zoom=False,
    ),
    "cinematic_storytelling": EditingStyle(
        style_id="cinematic_storytelling",
        display_name="Cinematic Storytelling",
        description="Narrative progression, natural pacing, selective B-roll, music and visual transitions.",
        framing_preference="auto",
        caption_style={"density": "clean_narrative", "emphasis_level": "medium", "preserve_speaker_words": True},
        visual_treatment={"overlay_frequency": "selective_broll", "prefer_speaker": False},
        motion_policy={"default_zoom": "gentle_push_in", "intensity": "smooth"},
        audio_policy={"target_lufs": -14, "sfx_level": "subtle_risers", "music_level": "subtle_bed"},
        pacing_target_seconds=4.8,
        allows_crop=True,
        allows_zoom=True,
    ),
    "balanced_clean": EditingStyle(
        style_id="balanced_clean",
        display_name="Balanced Clean (Fallback)",
        description="Safe, readable vertical framing and speech clarity when content type is unknown.",
        framing_preference="auto",
        caption_style={"density": "clean_phrase", "emphasis_level": "medium", "preserve_speaker_words": True},
        visual_treatment={"overlay_frequency": "conservative", "prefer_speaker": True},
        motion_policy={"default_zoom": "steady", "intensity": "minimal"},
        audio_policy={"target_lufs": -14, "sfx_level": "none", "music_level": "none"},
        pacing_target_seconds=4.5,
        allows_crop=True,
        allows_zoom=True,
    ),
}

CONTENT_TYPE_TO_STYLE: dict[str, str] = {
    "podcast_interview": "premium_podcast",
    "crypto_news_commentary": "high_energy_crypto",
    "educational_explainer": "educational_explainer",
    "screen_recording_demo": "screen_recording",
    "meme_reaction": "meme_reaction",
    "storytelling_narrative": "cinematic_storytelling",
    "promotional_campaign": "high_energy_crypto",
    "other_unknown": "balanced_clean",
}


def get_editing_style(
    style_id: str,
    custom_styles: dict[str, EditingStyle] | None = None,
) -> EditingStyle:
    catalog = dict(DEFAULT_EDITING_STYLES)
    if custom_styles:
        catalog.update(custom_styles)
    if style_id not in catalog:
        raise ValueError(f"Unknown editing style '{style_id}'.")
    return catalog[style_id]


def select_editing_style(
    content_type: str,
    *,
    campaign_rules: dict[str, Any] | None = None,
    user_preferences: dict[str, Any] | None = None,
    custom_styles: dict[str, EditingStyle] | None = None,
) -> tuple[EditingStyle, list[str]]:
    """Select and configure an EditingStyle, respecting preferences and campaign rules."""
    reasons: list[str] = []
    preferred = (user_preferences or {}).get("preferred_style")
    campaign_style = (campaign_rules or {}).get("preferred_style")

    if campaign_style and campaign_style in DEFAULT_EDITING_STYLES:
        chosen_id = str(campaign_style)
        reasons.append(f"Selected style '{chosen_id}' from campaign rules.")
    elif preferred and preferred in DEFAULT_EDITING_STYLES:
        chosen_id = str(preferred)
        reasons.append(f"Selected style '{chosen_id}' from user preferences.")
    else:
        chosen_id = CONTENT_TYPE_TO_STYLE.get(content_type, "balanced_clean")
        reasons.append(f"Mapped content_type '{content_type}' to style '{chosen_id}'.")

    base = get_editing_style(chosen_id, custom_styles=custom_styles)
    # Return a fresh configurable copy
    configured = EditingStyle(**base.to_dict())
    if campaign_rules:
        if campaign_rules.get("restricted_crop"):
            configured.allows_crop = False
            if configured.framing_preference == "auto":
                configured.framing_preference = "blur_backdrop"
            reasons.append("Campaign restriction disabled cropping.")
        if campaign_rules.get("restricted_zoom"):
            configured.allows_zoom = False
            configured.motion_policy = {**configured.motion_policy, "default_zoom": "steady", "intensity": "none"}
            reasons.append("Campaign restriction disabled zooming.")
    return configured, reasons
