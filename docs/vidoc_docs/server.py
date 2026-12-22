"""The Documentation web app.

FastAPI app = the shared core routers (auth, settings, history, source, sample) + the
docs API + the docs page. Entry point: `uvicorn vidoc_docs.server:app`, or
`python -m vidoc_docs.cli --serve`. Port: VIDOC_PORT, default 8001.
"""
from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from vidoc_core import CORE_STATIC
from vidoc_core.settings_base import PROVIDER_LABELS, PROVIDERS, WHISPER_LABELS, WHISPER_MODELS
from vidoc_core.web import core_router, option_list

from .doc import DOC_TYPES
from .routes import docs_router
from .settings import DocsSettings, load

STATIC = Path(__file__).with_name("static")
PAGE = (CORE_STATIC / "page.html").read_text()
PANEL = (STATIC / "docs.html").read_text()
FIELDS = (STATIC / "settings.html").read_text()
CSS = (CORE_STATIC / "base.css").read_text() + (STATIC / "docs.css").read_text()

# the sample bundled in the image: <repo>/samples/demo.mp4, two levels above the product dir
SAMPLE_VIDEO = str(Path(__file__).resolve().parents[2] / "samples" / "demo.mp4")

DOCS_HISTORY = os.environ.get("VIDOC_DOCS_HISTORY", "/data/vidoc-docs-history.json")
DOCS_SETTINGS_FIELDS = ["padding", "max_frames", "crop_mode", "vision", "formats"]

# one inline SVG glyph per document type - no external assets
TYPE_ICONS = {
    "quickstart": '<path d="M12 3v10M8 7l4-4 4 4M5 15h14v6H5z" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>',
    "tutorial": '<path d="M4 5h16v14H4zM8 9h8M8 13h5" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>',
    "runbook": '<path d="M5 4h14v16H5zM9 4v16" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"/>',
    "reference": '<path d="M4 4h16v16H4zM4 10h16M10 4v16" fill="none" stroke="currentColor" stroke-width="2"/>',
    "faq": '<path d="M12 12a4 4 0 1 1 0-8 4 4 0 0 1 0 8zM9 15l3 4 3-4" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>',
    "changelog": '<path d="M4 6h16M4 12h16M4 18h10" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>',
}


TYPE_NAMES = {"faq": "FAQ"}


def type_cards_html(selected: str) -> str:
    cards = []
    for doc_type, description in DOC_TYPES.items():
        cards.append(
            f'<button type="button" class="type-card" data-doc-type="{doc_type}" '
            f'aria-pressed="{str(doc_type == selected).lower()}">'
            f'<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">{TYPE_ICONS[doc_type]}</svg>'
            f'<span><span class="type-name">{TYPE_NAMES.get(doc_type, doc_type.capitalize())}</span>'
            f'<span class="type-desc">{description}</span></span></button>'
        )
    return "\n".join(cards)


ICON = quote(
    "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'>"
    "<rect x='4' y='3' width='16' height='18' rx='3' fill='none' stroke='#0f766e' stroke-width='2'/>"
    "<path d='M8 8h8M8 12h8M8 16h5' fill='none' stroke='#0f766e' stroke-width='2'/></svg>")

MARK = """<svg class="mark" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
      <rect x="4" y="3" width="16" height="18" rx="3" fill="none" stroke="currentColor" stroke-width="2"/>
      <path d="M8 8h8M8 12h8M8 16h5" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>
    </svg>"""


def default_port() -> int:
    return int(os.environ.get("VIDOC_PORT", "8001"))


app = FastAPI(title="vidoc-docs")
app.mount("/static/core", StaticFiles(directory=CORE_STATIC))
app.mount("/static", StaticFiles(directory=STATIC))
app.include_router(core_router(DocsSettings, sample_video=SAMPLE_VIDEO,
                               history_path=DOCS_HISTORY,
                               settings_fields=DOCS_SETTINGS_FIELDS))
app.include_router(docs_router(css=CSS))


@app.get("/", response_class=HTMLResponse)
def index():
    settings = load()
    formats = "".join(
        f'<label class="check"><input type="checkbox" value="{format}"{" checked" if format in settings.formats else ""}> {format}</label>'
        for format in ["markdown", "html", "pdf", "docx"]
    )
    return (PAGE
            .replace("__TITLE__", "vidoc docs")
            .replace("__MARK__", MARK)
            .replace("__ICON__", ICON)
            .replace("__BRAND__", "vidoc docs")
            .replace("__NEW_RUN__", "New document")
            .replace("__HERO__", "Record it once.<br>Hand over the manual.")
            .replace("__HERO_SUB__", "Drop in a screen recording or a walkthrough. vidoc docs listens, "
                                     "watches, and writes it up with the right screenshots cropped in.")
            .replace("__HERO_ART__", "")
            .replace("__PANELS__", PANEL)
            .replace("__DOC_CARDS__", type_cards_html(settings.doc_type))
            .replace("__PRODUCT_CSS__", "docs.css")
            .replace("__PRODUCT_JS__", "docs.js")
            .replace("__PRODUCT_FIELDS__", FIELDS.replace("__FORMATS__", formats))
            .replace("__DOC_TYPES__", option_list(DOC_TYPES, settings.doc_type))
            .replace("__PROVIDERS__", option_list(PROVIDERS, settings.provider, PROVIDER_LABELS))
            .replace("__WHISPER__", option_list(WHISPER_MODELS, settings.whisper_model,
                                               WHISPER_LABELS))
            .replace("__FOOTER__", "Everything runs on this machine. For short social clips from the "
                                   "same video, use vidoc."))
