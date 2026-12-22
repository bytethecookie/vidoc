"""Shared FastAPI helpers and the routers both products expose identically.

The /auth/*, /settings, /history, /source and /sample.mp4 endpoints are the same for
Clips and Documentation, so they live here and the app - combined for now, split in
step 2 - includes them.
"""
from __future__ import annotations

import json
import os
import re
import shutil
from dataclasses import MISSING, asdict, fields as dataclass_fields

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from starlette.concurrency import run_in_threadpool

from .auth import (install_status, login_status, start_install, start_login,
                   status as auth_status, submit_code)
from .history import load as load_history, remove
from .settings_base import PROVIDER_FIELDS, VISION_PROVIDERS, load

# the fields every product's settings drawer posts; each product adds its own extras
SHARED_SETTINGS_FIELDS = ["provider", "model", "api_key", "base_url", "ollama_url", "cli_command",
                         "whisper_model", "sample_fps"]


# what the page accepts, and so what a run's folder may hold
VIDEO_SUFFIXES = (".mp4", ".webm", ".mkv", ".mov", ".avi", ".m4v", ".ogv")


def jobs_dir() -> str:
    return os.environ.get("VIDOC_JOBS", "/data/jobs")


async def json_body(request: Request):
    """Read a JSON body whatever Content-Type the client sent.

    `fetch(url, {method: 'POST', body: JSON.stringify(x)})` defaults to text/plain, and a
    `payload: dict` parameter makes FastAPI answer 422 for that (it only json-decodes bodies
    tagged as JSON), so the CLI sign-in flow died with "Install failed: undefined".
    Returns None for a malformed body.
    """
    raw = await request.body()
    if not raw or not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def bad_body():
    return JSONResponse(status_code=400, content={"error": "the request body must be a JSON object"})


def option_list(values, selected, labels=None):
    return "".join(f'<option value="{value}"{" selected" if value == selected else ""}>'
                   f"{(labels or {}).get(value, value)}</option>"
                   for value in values)


def auth_router(settings_cls) -> APIRouter:
    router = APIRouter()

    @router.get("/auth/status")
    def auth(provider: str = ""):
        """provider comes from the Settings dropdown, not from the saved settings."""
        return auth_status(load(settings_cls), provider or None)

    @router.post("/auth/install")
    async def auth_install(request: Request):
        payload = await json_body(request)
        if payload is None:
            return bad_body()
        return start_install(payload.get("provider", load(settings_cls).provider), payload.get("version"))

    @router.get("/auth/install/{job_id}")
    def auth_install_job(job_id: str):
        return install_status(job_id)

    @router.post("/auth/login")
    async def auth_login(request: Request):
        payload = await json_body(request)
        if payload is None:
            return bad_body()
        settings = load(settings_cls)
        # the CLI start can take a few seconds; keep it off the event loop
        return await run_in_threadpool(start_login, payload.get("provider", settings.provider),
                                       payload.get("command"))

    @router.post("/auth/login/{session_id}")
    async def auth_code(session_id: str, request: Request):
        payload = await json_body(request)
        if payload is None:
            return bad_body()
        return submit_code(session_id, payload.get("code", ""))

    @router.get("/auth/login/{session_id}")
    def auth_login_status(session_id: str):
        return login_status(session_id)

    return router


def settings_router(settings_cls, extra_fields: list[str] | None = None) -> APIRouter:
    """GET/POST /settings.

    `extra_fields` are the product-specific fields that product's drawer sends; a field
    the drawer does not send keeps whatever the settings file already had."""
    names = [f.name for f in dataclass_fields(settings_cls)]
    field_names = [name for name in SHARED_SETTINGS_FIELDS + list(extra_fields or []) if name in names]
    defaults = {f.name: (f.default_factory() if f.default_factory is not MISSING else f.default)
                for f in dataclass_fields(settings_cls)}
    defaults["vision"] = ""

    router = APIRouter()

    @router.get("/settings")
    def get_settings():
        settings = load(settings_cls)
        return {**asdict(settings), "path": settings.path()}

    @router.post("/settings")
    async def save_settings(request: Request):
        form = await request.form()
        settings = load(settings_cls)
        for name in field_names:
            raw = form.getlist(name) if name == "formats" else form.get(name, defaults[name])
            if name == "provider":
                settings.provider = raw
            elif name == "model":
                settings.model = raw or settings.model
            elif name == "api_key":
                settings.api_key = raw or settings.api_key
            elif name == "clip_chunk_chars":
                settings.clip_chunk_chars = max(1500, int(raw or 6000))
            elif name == "caption_accent":
                accent = str(raw or "").strip()
                settings.caption_accent = accent if re.fullmatch(r"#?[0-9a-fA-F]{6}", accent) else "#ffd43b"
            elif name == "names_terms":
                settings.names_terms = str(raw or "").strip()[:400]
            elif name == "vision":
                settings.vision = bool(raw) and settings.provider in VISION_PROVIDERS
            elif name == "formats":
                settings.formats = raw or ["markdown"]
            elif name in ("padding", "sample_fps"):
                setattr(settings, name, float(raw))
            elif name == "max_frames":
                setattr(settings, name, int(raw))
            else:
                setattr(settings, name, raw)
        if settings.provider in PROVIDER_FIELDS and not PROVIDER_FIELDS[settings.provider]:
            settings.api_key = ""
        return {"saved": settings.save(), "settings": asdict(settings)}

    return router


def history_router(history_path: str | None = None) -> APIRouter:
    """The run index and the "delete this run" button every product's UI uses."""
    router = APIRouter()

    @router.get("/history")
    def history():
        return load_history(path=history_path)

    @router.delete("/runs/{job_id}")
    def delete_run(job_id: str):
        remove(job_id, history_path)
        shutil.rmtree(os.path.join(jobs_dir(), job_id), ignore_errors=True)
        return {"deleted": job_id}

    return router


def source_router() -> APIRouter:
    """Serve the uploaded source video of any job, whichever product created it."""
    router = APIRouter()

    @router.get("/source/{job_id}")
    def source(job_id: str):
        directory = os.path.join(jobs_dir(), job_id)
        files = [name for name in os.listdir(directory)
                 if name.lower().endswith(VIDEO_SUFFIXES)] if os.path.isdir(directory) else []
        if not files:
            raise HTTPException(404)
        return FileResponse(os.path.join(directory, files[0]), filename=files[0])

    return router


def sample_router(sample_video: str) -> APIRouter:
    router = APIRouter()

    @router.get("/sample.mp4")
    def sample_video_file():
        """The demo clip bundled in the image, so a browser test (or a user) can pull the
        sample from the app itself instead of some external host."""
        if not os.path.exists(sample_video):
            raise HTTPException(404, "no sample video bundled in this image")
        return FileResponse(sample_video, filename="demo.mp4")

    return router


def core_router(settings_cls, sample_video: str | None = None,
                history_path: str | None = None,
                settings_fields: list[str] | None = None) -> APIRouter:
    """Everything both products need, mounted at the same URLs as before the split."""
    router = APIRouter()
    router.include_router(auth_router(settings_cls))
    router.include_router(settings_router(settings_cls, settings_fields))
    router.include_router(history_router(history_path))
    router.include_router(source_router())
    if sample_video:
        router.include_router(sample_router(sample_video))
    return router
