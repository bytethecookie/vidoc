"""Documentation product settings: the shared provider/transcription fields plus the
document type, keyframe, crop and output knobs only the docs pipeline uses.

vidoc-docs writes its own settings file: VIDOC_DOCS_CONFIG, default
/data/vidoc-docs-settings.json.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from vidoc_core.settings_base import DOCS_CONFIG_FILES, BaseSettings, load as _load


@dataclass
class DocsSettings(BaseSettings):
    CONFIG_ENV = "VIDOC_DOCS_CONFIG"
    CONFIG_FILES = DOCS_CONFIG_FILES

    doc_type: str = "quickstart"
    title: str = ""
    style: str = ""
    max_frames: int = 120
    padding: float = 0.10
    vision: bool = False
    crop_mode: str = "crop"
    formats: list[str] = field(default_factory=lambda: ["markdown", "html", "pdf", "docx"])


def load(path: str | None = None) -> DocsSettings:
    return _load(DocsSettings, path)
