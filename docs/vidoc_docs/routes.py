"""Every HTTP endpoint belonging to the Documentation product.

The Documentation-only endpoints: /convert, /retry and the /runs HTML page.
/history, the DELETE /runs/{job_id}, /settings, /auth/*, /source and /sample.mp4 come from
vidoc_core.web and are the same in both products.
"""
from __future__ import annotations

import json
import os
import shutil
import threading
import time
import uuid

from fastapi import APIRouter, File, Form, HTTPException, Response, UploadFile
from fastapi.responses import HTMLResponse, FileResponse

from vidoc_core.history import load as load_history, record, remove, timestamp
from vidoc_core.providers import AuthExpired
from vidoc_core.web import VIDEO_SUFFIXES, jobs_dir
from vidoc_core.settings_base import load as load_settings

from .doc import DOC_TYPES
from .pipeline import run
from .render import markdown_to_html, parse_blocks
from .settings import DocsSettings

# vidoc-docs keeps its own history file, separate from the clip runs
HISTORY = os.environ.get("VIDOC_DOCS_HISTORY", "/data/vidoc-docs-history.json")

# the outputs dict uses friendly names; the files on disk are these
FORMAT_FILES = {"markdown": "document.md", "md": "document.md", "html": "document.html",
                "pdf": "document.pdf", "docx": "document.docx"}

FORMAT_NOTES = {"markdown": "Plain text with images, for wikis and Git.", "html": "One web page.",
                "pdf": "For reading, printing and sending.", "docx": "Word, for further editing."}

# like the clips app, a document run happens in a background thread so no request blocks
DOC_JOBS: dict[str, dict] = {}
DOC_LOCK = threading.Lock()
STAGES = ["keyframes", "transcript", "regions", "writing", "cropping", "rendering"]


def _state_file(job_id: str) -> str:
    return os.path.join(jobs_dir(), job_id, "work", "run_state.json")


def _save_state(state: dict) -> None:
    try:
        os.makedirs(os.path.dirname(_state_file(state["job"])), exist_ok=True)
        with open(_state_file(state["job"]), "w") as handle:
            json.dump(state, handle, indent=2)
    except Exception:
        pass


def _doc_state(job_id: str) -> dict | None:
    if job_id in DOC_JOBS:
        return DOC_JOBS[job_id]
    path = _state_file(job_id)
    if os.path.exists(path):
        try:
            with open(path) as handle:
                state = json.load(handle)
        except Exception:
            return None
        state.setdefault("state", "done")
        DOC_JOBS[job_id] = state
        return state
    return None


def _history_entry(state: dict, result: dict) -> dict:
    return {
        "job": state["job"],
        "type": "document",
        "video": state["video"],
        "title": state["title"],
        "doc_type": state["doc_type"],
        "provider": state["provider"],
        "style": state["style"],
        "created": state["created"],
        "seconds": result["seconds"],
        "frames": result["frames"],
        "steps": result["steps"],
        "crops": result["crops"],
        "crops_full_frame": result.get("crops_full_frame", 0),
        "outputs": {name: os.path.basename(path) for name, path in result["outputs"].items()},
        "assets": sorted(os.listdir(os.path.join(jobs_dir(), state["job"], "assets")))
                    if os.path.exists(os.path.join(jobs_dir(), state["job"], "assets")) else [],
    }


def _video_of(job_id: str) -> str:
    directory = os.path.join(jobs_dir(), job_id)
    files = [name for name in os.listdir(directory)
             if name.lower().endswith(VIDEO_SUFFIXES)] if os.path.isdir(directory) else []
    if not files:
        raise HTTPException(404, "the source video for that run is gone")
    return os.path.join(directory, files[0])


def docs_router(css: str = "") -> APIRouter:
    router = APIRouter()

    @router.get("/options")
    def options():
        """The choices for /convert in words, for programs that cannot see the page."""
        return {
            "doc_type": [{"value": name, "description": text} for name, text in DOC_TYPES.items()],
            "format": [{"value": name, "description": text} for name, text in FORMAT_NOTES.items()],
            "title": {"description": "Title of the document. Left empty, the file name is used."},
            "style": {"description": "Free text on how to write it, for example 'British English, short sentences'."},
        }

    @router.post("/convert")
    def convert(video: UploadFile = File(...), doc_type: str = Form("quickstart"),
                title: str = Form(""), style: str = Form(""), sync: str = Form(""),
                formats: list[str] = Form([])):
        """Start a document run.

        By default the work runs in a background thread and this answers at once with
        {"job", "state": "running", ...}; poll GET /convert/{job} for the stage and the
        finished entry. Pass sync=1 for the old one-shot behaviour that returned the
        finished entry directly.
        """
        settings = load_settings(DocsSettings)
        settings.doc_type = doc_type
        settings.title = title or settings.title
        settings.style = style or settings.style
        chosen = [name for name in ("markdown", "html", "pdf", "docx") if name in formats]
        if chosen:      # the buttons on the page; without them the saved formats are used
            settings.formats = chosen

        job_id = uuid.uuid4().hex[:8]
        work = os.path.join(jobs_dir(), job_id)
        os.makedirs(work, exist_ok=True)
        path = os.path.join(work, os.path.basename(video.filename or "input.mp4"))
        with open(path, "wb") as handle:
            shutil.copyfileobj(video.file, handle)

        if str(sync).strip().lower() in ("1", "true", "on", "yes"):
            start = time.time()
            try:
                result = run(path, work, settings)
            except AuthExpired as error:
                return {"error": str(error), "kind": "auth", "job": job_id, "provider": settings.provider}
            except Exception as error:
                return {"error": f"{error} - check provider settings (base URL, model, CLI command)"}
            state = {"job": job_id, "video": os.path.basename(path),
                     "title": settings.title or os.path.splitext(os.path.basename(path))[0],
                     "doc_type": settings.doc_type, "provider": settings.provider,
                     "style": settings.style, "created": timestamp()}
            entry = _history_entry(state, {**result, "seconds": round(time.time() - start, 1)})
            record(entry, HISTORY)
            return {"job": job_id, **entry}

        state = {
            "job": job_id,
            "type": "document",
            "state": "running",
            "stage": "queued",
            "percent": 0,
            "video": os.path.basename(path),
            "doc_type": settings.doc_type,
            "title": settings.title or os.path.splitext(os.path.basename(path))[0],
            "provider": settings.provider,
            "style": settings.style,
            "created": timestamp(),
        }
        with DOC_LOCK:
            DOC_JOBS[job_id] = state
        _save_state(state)

        def _report(state):
            def callback(stage, percent):
                state["stage"] = stage
                state["percent"] = percent
                stages_seen = state.setdefault("stages_seen", [])
                if stage not in stages_seen:
                    stages_seen.append(stage)
                _save_state(state)
            return callback

        def worker():
            started = time.time()
            try:
                result = run(path, work, settings, progress_cb=_report(state))
                result["seconds"] = round(time.time() - started, 1)
                entry = _history_entry(state, result)
                state.update(**entry, state="done", stage="done", percent=100)
                record(entry, HISTORY)
            except AuthExpired as error:
                state.update(state="failed", kind="auth", error=str(error), stage="failed")
            except Exception as error:
                state.update(state="failed", error=str(error), stage="failed")
            _save_state(state)

        threading.Thread(target=worker, daemon=True).start()
        return {"job": job_id, "state": "running", "stage": "queued", "percent": 0,
                "video": state["video"], "doc_type": state["doc_type"], "created": state["created"]}

    @router.get("/convert/{job_id}")
    def convert_status(job_id: str):
        state = _doc_state(job_id)
        if state is None:
            raise HTTPException(404, "no such document run")
        return state

    @router.post("/retry/{job_id}")
    def retry_run(job_id: str):
        """Re-run the writing step of a failed job, reusing cached keyframes/transcript/OCR."""
        work = os.path.join(jobs_dir(), job_id)
        if not os.path.isdir(work):
            raise HTTPException(404, "that run is no longer on disk")
        files = [name for name in os.listdir(work) if name.lower().endswith(VIDEO_SUFFIXES)]
        if not files:
            raise HTTPException(404, "the source video for that run is gone")
        entry = next((item for item in load_history(path=HISTORY) if item.get("job") == job_id), None)
        settings = load_settings(DocsSettings)
        if entry:
            settings.doc_type = entry.get("doc_type", settings.doc_type)
            settings.title = entry.get("title", settings.title)
            settings.style = entry.get("style", settings.style)
        path = os.path.join(work, files[0])
        start = time.time()
        try:
            result = run(path, work, settings, resume=True)
        except AuthExpired as error:
            return {"error": str(error), "kind": "auth", "job": job_id, "provider": settings.provider}
        except Exception as error:
            return {"error": f"{error} - check provider settings (base URL, model, CLI command)"}

        new_entry = {
            "job": job_id,
            "video": files[0],
            "title": settings.title or os.path.splitext(files[0])[0],
            "doc_type": settings.doc_type,
            "provider": settings.provider,
            "style": settings.style,
            "created": timestamp(),
            "seconds": round(time.time() - start, 1),
            "frames": result["frames"],
            "steps": result["steps"],
            "crops": result["crops"],
            "crops_full_frame": result.get("crops_full_frame", 0),
            "outputs": {name: os.path.basename(target) for name, target in result["outputs"].items()},
            "assets": sorted(os.listdir(os.path.join(work, "assets"))) if os.path.exists(os.path.join(work, "assets")) else [],
        }
        remove(job_id, HISTORY)
        record(new_entry, HISTORY)
        return {"job": job_id, "reused_stages": result["stages_reused"], **new_entry}

    @router.get("/runs/{job_id}", response_class=HTMLResponse)
    def run_page(job_id: str):
        entry = next((item for item in load_history(path=HISTORY) if item.get("job") == job_id), None)
        if not entry:
            raise HTTPException(404)
        markdown_path = os.path.join(jobs_dir(), job_id, "document.md")
        if not os.path.exists(markdown_path):
            raise HTTPException(404)
        markdown = open(markdown_path).read()
        body = markdown_to_html(parse_blocks(markdown), entry["title"],
                                f"{entry['steps']} steps · {entry['crops']} crops · {entry['created']}")
        body = body.replace('src="assets/', f'src="/assets/{job_id}/')
        return (f"<html lang='en'><head><meta charset='utf-8'>"
               f"<meta name='viewport' content='width=device-width, initial-scale=1'>"
               f"<title>{entry['title']}</title><style>{css}</style></head><body><main class='doc'>{body}</main></body></html>")

    @router.get("/runs/{job_id}/preview")
    def run_preview(job_id: str):
        """The generated document, served for the inline preview: sandboxed in the UI and
        with a CSP that forbids script, so markup coming out of a model cannot execute."""
        work = os.path.join(jobs_dir(), job_id)
        html_path = os.path.join(work, "document.html")
        markdown_path = os.path.join(work, "document.md")
        entry = next((item for item in load_history(path=HISTORY) if item.get("job") == job_id), None)
        if os.path.exists(html_path):
            content = open(html_path).read()
        elif os.path.exists(markdown_path):
            markdown = open(markdown_path).read()
            title = entry["title"] if entry else os.path.splitext(markdown.splitlines()[0])[0]
            meta = f"{entry['steps'] if entry else 0} steps · {entry['crops'] if entry else 0} crops"
            content = markdown_to_html(parse_blocks(markdown), title, meta)
        else:
            raise HTTPException(404, "that run has no document")
        content = content.replace('src="assets/', f'src="/assets/{job_id}/')
        return Response(content, media_type="text/html", headers={
            "Content-Security-Policy": "default-src 'self' data:; script-src 'none'; style-src 'self' 'unsafe-inline'",
            "X-Content-Type-Options": "nosniff",
        })

    @router.get("/assets/{job_id}/{name}")
    def asset(job_id: str, name: str):
        path = os.path.join(jobs_dir(), job_id, "assets", name)
        return FileResponse(path) if os.path.exists(path) else HTTPException(404)

    @router.get("/download/{job_id}/{fmt}")
    def download(job_id: str, fmt: str):
        name = FORMAT_FILES.get(str(fmt).lower())
        if not name:
            raise HTTPException(404, f"no such format: {fmt}")
        path = os.path.join(jobs_dir(), job_id, name)
        if not os.path.exists(path):
            raise HTTPException(404, "that run did not produce a " + name)
        return FileResponse(path, filename=name)

    return router
