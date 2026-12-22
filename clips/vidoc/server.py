"""The Clips web app.

FastAPI app = the shared core routers (auth, settings, history, source, sample) + the
Clips API + the Clips page. Entry point: `uvicorn vidoc.server:app`, or
`python -m vidoc.cli --serve`. Port: VIDOC_PORT, default 8000.

This file used to be the one combined vidoc server (vidoc/server.py ->
integration/app.py -> here); the documentation half now lives in
docs/vidoc_docs/server.py.
"""
from __future__ import annotations

import math
import os
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from vidoc_core import CORE_STATIC
from vidoc_core.settings_base import PROVIDER_LABELS, PROVIDERS, WHISPER_LABELS, WHISPER_MODELS
from vidoc_core.web import core_router, option_list

from .routes import clips_router
from .settings import ClipsSettings, load

STATIC = Path(__file__).with_name("static")
PAGE = (CORE_STATIC / "page.html").read_text()
PANEL = (STATIC / "clips.html").read_text()
FIELDS = (STATIC / "settings.html").read_text()

# the sample bundled in the image: <repo>/samples/demo.mp4, two levels above the product dir
SAMPLE_VIDEO = str(Path(__file__).resolve().parents[2] / "samples" / "demo.mp4")

CLIPS_SETTINGS_FIELDS = ["clip_chunk_chars", "caption_accent", "names_terms"]

ICON = quote(
    "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'>"
    "<rect x='2' y='4' width='20' height='16' rx='5' fill='none' stroke='#cc390d' stroke-width='2'/>"
    "<path d='M9 9l5 3-5 3z' fill='#cc390d'/></svg>")

MARK = """<svg class="mark" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
      <rect x="6" y="1" width="12" height="22" rx="4" fill="currentColor"/>
      <path d="M1.5 6v12M22.5 6v12" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" opacity=".45"/>
      <path d="M10 8.4v7.2l5.6-3.6z" style="fill:var(--bg)"/>
    </svg>"""


def _strip() -> str:
    """One long recording drawn as a waveform, with three moments lifted out of it."""
    picks, bars, step = ((13, 21), (41, 53), (74, 83)), [], 8
    for index in range(96):
        height = 10 + 34 * abs(math.sin(index * 0.53) * math.cos(index * 0.19 + 0.6))
        picked = any(first <= index <= last for first, last in picks)
        bars.append(f'<rect class="{"pick" if picked else "quiet"}" x="{index * step + 2}" '
                    f'y="{32 - height / 2:.1f}" width="4" height="{height:.1f}" rx="2"/>')
    frames = "".join(f'<rect class="frame" x="{first * step - 5}" y="2" width="{(last - first + 1) * step + 6}" '
                     f'height="60" rx="9"/>' for first, last in picks)
    return (f'<svg class="strip" viewBox="0 0 {96 * step} 64" preserveAspectRatio="none" aria-hidden="true" '
            f'focusable="false">{"".join(bars)}{frames}</svg>')


def default_port() -> int:
    return int(os.environ.get("VIDOC_PORT", "8000"))


app = FastAPI(title="vidoc - clips")
app.mount("/static/core", StaticFiles(directory=CORE_STATIC))
app.mount("/static", StaticFiles(directory=STATIC))
app.include_router(core_router(ClipsSettings, sample_video=SAMPLE_VIDEO,
                               settings_fields=CLIPS_SETTINGS_FIELDS))
app.include_router(clips_router())


@app.get("/", response_class=HTMLResponse)
def index():
    settings = load()
    return (PAGE
            .replace("__TITLE__", "vidoc - ready-to-post clips")
            .replace("__MARK__", MARK)
            .replace("__ICON__", ICON)
            .replace("__BRAND__", "vidoc")
            .replace("__NEW_RUN__", "New video")
            .replace("__HERO__", "One long video in.<br>A week of posts out.")
            .replace("__HERO_SUB__", "vidoc watches the whole thing, finds the moments that stand on their "
                                     "own, and turns them into captioned, ready-to-post clips.")
            .replace("__HERO_ART__", _strip())
            .replace("__PANELS__", PANEL)
            .replace("__PRODUCT_CSS__", "clips.css")
            .replace("__PRODUCT_JS__", "clips.js")
            .replace("__PRODUCT_FIELDS__", FIELDS)
            .replace("__PROVIDERS__", option_list(PROVIDERS, settings.provider, PROVIDER_LABELS))
            .replace("__WHISPER__", option_list(WHISPER_MODELS, settings.whisper_model,
                                               WHISPER_LABELS))
            .replace("__FOOTER__", "Everything runs on this machine. To turn a video into written "
                                   "documentation instead, use vidoc-docs."))
