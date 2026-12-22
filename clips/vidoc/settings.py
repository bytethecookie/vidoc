"""Clips product settings: the shared provider/transcription fields plus the clip,
caption and reframe knobs that only Clips uses."""
from __future__ import annotations

from dataclasses import dataclass

from vidoc_core.settings_base import BaseSettings, load as _load


@dataclass
class ClipsSettings(BaseSettings):
    clip_chunk_chars: int = 6000
    caption_accent: str = "#ffd43b"


def load(path: str | None = None) -> ClipsSettings:
    return _load(ClipsSettings, path)
