"""Every look a clip can have, described in words. The page shows samples instead; this is
for programs (and the AI agents behind vidoc-mcp) that have to choose without seeing them."""
from __future__ import annotations

from .captions import OFFSET_LIMIT, POSITIONS, STYLES
from .reframe import ASPECT_TARGETS, FRAMINGS

CAPTIONS = {
    "none": "No captions.",
    "clean": "Sentence case, up to two lines. A safe choice for interviews, business and tutorials.",
    "pop": "Big capitals, up to three words at a time, the spoken word in the accent colour. For Reels, TikTok and Shorts.",
    "box": "Text on a solid box. The easiest to read over busy or bright pictures.",
    "minimal": "The smallest and quietest. For calm or cinematic footage.",
}
CAPTION_POSITIONS = {
    "auto": "vidoc picks the place, clear of the buttons on vertical feeds.",
    "top": "Near the top. Use it when the action or on-screen text is at the bottom.",
    "middle": "Across the centre. Bold, but it can cover a face.",
    "bottom": "The usual place for subtitles.",
}
ASPECTS = {
    "original": "The shape it was filmed in.",
    "9:16": "Vertical, full screen on a phone: Reels, TikTok, YouTube Shorts.",
    "1:1": "Square.",
    "4:5": "Slightly tall: the Instagram feed.",
    "16:9": "Wide: YouTube, LinkedIn, websites.",
}
FRAMING = {
    "smart": "Crops to the new shape and follows the person's face. Best for people talking.",
    "center": "Crops to the middle and stays there.",
    "manual": "Crops around the point given by focus_x and focus_y.",
    "fit": "Keeps the whole picture, with a blurred fill around it. Best for screen recordings and slides.",
}


def choices(values, descriptions) -> list[dict]:
    return [{"value": value, "description": descriptions[value]} for value in values]


def clip_options(accent: str) -> dict:
    return {
        "captions": choices(STYLES, CAPTIONS),
        "caption_position": choices(POSITIONS, CAPTION_POSITIONS),
        "caption_offset": {"min": -OFFSET_LIMIT, "max": OFFSET_LIMIT, "default": 0,
                           "description": "Moves the captions up (positive) or down (negative), in percent of the height. "
                                          "Ignored when caption_position is auto."},
        "accent": {"default": accent, "description": "Colour of the word being spoken, as #rrggbb, for example a "
                                                          "brand colour. Only the pop style uses it."},
        "aspect": choices(ASPECT_TARGETS, ASPECTS),
        "framing": choices(FRAMINGS, FRAMING),
        "srt": {"default": False, "description": "Also make a separate .srt subtitle file for each clip."},
    }
