"""The MCP tools, and the one plain endpoint (/upload) for videos this container cannot see."""
from __future__ import annotations

import re
import time
import uuid
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

import anyio
from anyio.to_thread import run_sync
from mcp.server.fastmcp import FastMCP, Image
from mcp.server.fastmcp.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse, PlainTextResponse

from . import config, sources
from .jobs import FINISHED, AppError, Jobs, request

INSTRUCTIONS = """vidoc turns a long video into short captioned clips, and a recording into a written guide.

Clips: find_clips -> job_status until done -> (preview_captions) -> export_clips -> job_status for the download links.
Guide: make_document -> job_status for the download links.
Work takes minutes: call job_status with wait_seconds=50 and repeat. Give the user the links you get back.
If the user did not describe a look, choose one that suits the platform (list_options explains them) and say what you chose."""

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "host.docker.internal"}
MAX_WAIT = 50

mcp = FastMCP("vidoc", instructions=INSTRUCTIONS, stateless_http=True, json_response=True,
              log_level="WARNING",      # at INFO every link is logged, and share links carry secrets
              # HostCheck below covers every path, not only /mcp
              transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))
jobs = Jobs()


class ClipChoice(BaseModel):
    """One clip to export. Leave start and end out to keep the times that were found."""
    id: str
    start: float | None = None
    end: float | None = None
    title: str | None = None


async def in_thread(function, *args):
    """Run blocking work off the event loop, and turn expected mistakes into tool errors."""
    try:
        return await run_sync(function, *args)
    except (ValueError, ConnectionError) as error:
        raise ToolError(str(error)) from None


# --- helpers ----------------------------------------------------------------------------

def one_of(name: str, value: str, allowed: list[dict]) -> str:
    values = [item["value"] for item in allowed]
    if value not in values:
        raise AppError(f"{name} must be one of: {', '.join(values)}")
    return value


def look(captions, accent, caption_position, caption_offset, aspect, framing, focus_x, focus_y) -> dict:
    """The look arguments, checked against what the app offers right now."""
    options = request("clips", "GET", "/options").json()
    if accent and not re.fullmatch(r"#?[0-9a-fA-F]{6}", accent):
        raise AppError("accent must be a colour like #ffd43b")
    limits = options["caption_offset"]
    if not limits["min"] <= caption_offset <= limits["max"]:
        raise AppError(f"caption_offset must be between {limits['min']} and {limits['max']}")
    if any(value is not None and not 0 <= value <= 1 for value in (focus_x, focus_y)):
        raise AppError("focus_x and focus_y must be between 0 and 1")
    if framing == "manual" and focus_x is None and focus_y is None:
        raise AppError("framing 'manual' needs focus_x and focus_y")
    return {"captions": one_of("captions", captions, options["captions"]), "accent": accent,
            "caption_position": one_of("caption_position", caption_position, options["caption_position"]),
            "caption_offset": caption_offset, "aspect": one_of("aspect", aspect, options["aspect"]),
            "framing": one_of("framing", framing, options["framing"])}


def known_job(job_id: str) -> dict:
    """One of our jobs, or a run made on a page (clips-<run> / doc-<run>)."""
    job = jobs.find(job_id)
    if job:
        return job
    page_run = re.fullmatch(r"(clips|doc)-([0-9a-f]{8})", job_id)
    if not page_run:
        raise AppError(f"there is no job '{job_id}' - list_jobs shows the ones there are")
    return {"id": job_id, "kind": "search" if page_run[1] == "clips" else "document", "run": page_run[2],
            "state": "", "stage": "", "percent": 0, "message": ""}


def found_clips(job_id: str) -> tuple[str, dict]:
    """(run, clips by id) for a finished search."""
    job = known_job(job_id)
    if job["kind"] == "document":
        raise AppError("that job made a document - use the job_id from find_clips")
    state = request("clips", "GET", f"/clips/{job['run']}").json() if job["run"] else {}
    if state.get("state") != "done":
        raise AppError("that search has not finished - check it with job_status first")
    return job["run"], {clip["id"]: clip for clip in state.get("clips", [])}


def describe(job: dict) -> dict:
    """What job_status returns."""
    result = {"job_id": job["id"], "kind": job["kind"], "state": job["state"], "stage": job["stage"],
              "percent": job["percent"], "message": job["message"], "warnings": []}
    page_run = not job["state"]
    if not page_run and job["state"] != "done":
        return result
    clips_page, docs_page = config.get("VIDOC_PUBLIC_CLIPS_URL"), config.get("VIDOC_PUBLIC_DOCS_URL")
    run = job["run"]
    if job["kind"] == "document":
        state = request("docs", "GET", f"/convert/{run}").json()
    elif job["kind"] == "export":
        state = request("clips", "GET", f"/clips/{run}/export/{job['export']}").json()
    else:
        state = request("clips", "GET", f"/clips/{run}").json()
    if page_run:
        result.update(state=state["state"], stage=state.get("stage", ""), percent=state.get("percent", 0),
                      message=str(state.get("error") or ""))
        if state["state"] != "done":
            return result
    result["warnings"] = state.get("warnings", [])
    if job["kind"] == "document":
        result.update(title=state["title"], files={name: f"{docs_page}/download/{run}/{name}"
                                                   for name in state.get("outputs", {})})
    elif job["kind"] == "export":
        base = f"{clips_page}/clips/{run}/export/{job['export']}"
        result.update(zip_url=f"{base}/zip", files=[
            {"clip_id": clip["id"], "title": clip["title"], "url": f"{base}/file/{clip['id']}",
             "srt_url": f"{base}/srt/{clip['id']}" if clip.get("srt") else None}
            for clip in state["clips"] if clip.get("file")])
    else:
        result.update(page=clips_page, clips=[
            {"id": clip["id"], "start": clip["start"], "end": clip["end"],
             "seconds": round(clip["end"] - clip["start"], 1), "title": clip.get("title", ""),
             "hook": clip.get("hook", ""), "reason": clip.get("reason", ""),
             "thumbnail": f"{clips_page}/clips/{run}/thumb/{clip['id']}"} for clip in state.get("clips", [])])
    return result


def start(kind: str, source: str, params: dict) -> dict:
    try:
        plan = sources.check(source)
    except sources.NeedsUpload as needed:
        return {"needs_upload": True, "command": needed.command,
                "message": "vidoc cannot open that path itself. Run the command on the computer that has the video, then "
                           "call this tool again with the source it prints. If you run it inside another container, "
                           "replace localhost with host.docker.internal."}
    job = jobs.add(kind, params, plan)
    return {"job_id": job["id"], "state": job["state"]}


# --- tools ------------------------------------------------------------------------------

@mcp.tool()
async def list_options() -> dict:
    """List every caption style, shape, framing, document type and format, with when to use each."""
    def read():
        result = {"tips": "Vertical feeds: aspect 9:16, captions pop. LinkedIn or YouTube: 16:9 or original, captions clean. "
                          "Screen recordings: framing fit."}
        for name, app in (("clips", "clips"), ("documents", "docs")):
            try:
                result[name] = request(app, "GET", "/options").json()
            except (ValueError, ConnectionError) as error:
                result[name] = {"error": str(error)}
        return result
    return await in_thread(read)


@mcp.tool()
async def list_videos(subfolder: str = "", limit: int = 50) -> dict:
    """List the videos in the shared folder, newest first. Pass a returned path as `source` to the other tools."""
    folder = config.get("VIDOC_FOLDER")
    if not folder:
        return {"videos": [], "message": "No folder is shared with vidoc. Links and full file paths work without one. To share a "
                                         "folder, the user sets VIDOC_FOLDER in the .env file next to docker-compose.yml and "
                                         "runs: docker compose up -d"}
    return {"folder": folder, "videos": await in_thread(sources.list_folder, subfolder, limit)}


@mcp.tool()
async def find_clips(source: str, count: int = 5, min_seconds: float = 20, max_seconds: float = 90,
                     brief: str = "", names: str = "") -> dict:
    """Find the best moments of a long video. Returns a job_id at once; read the result with job_status.

    source: a link to a video file (http or https), a full file path on the user's computer, a path from list_videos, or
        "upload:..." from an upload. If the answer says needs_upload, run its command and call again.
    brief: what to look for, for example "key advice about pricing".
    names: names and unusual words that are said in the video, so they are spelled correctly.
    """
    if not 1 <= count <= 15 or not 3 <= min_seconds < max_seconds:
        raise ToolError("count must be 1 to 15, min_seconds at least 3, and max_seconds larger than min_seconds")
    return await in_thread(start, "search", source, {
        "count": count, "min_len": min_seconds, "max_len": max_seconds, "brief": brief, "names_terms": names})


@mcp.tool()
async def export_clips(job_id: str, clips: list[str | ClipChoice] | None = None, captions: str = "pop", accent: str = "",
                       caption_position: str = "auto", caption_offset: int = 0, aspect: str = "9:16",
                       framing: str = "smart", focus_x: float | None = None, focus_y: float | None = None,
                       srt: bool = False) -> dict:
    """Make video files from clips that find_clips found. Returns a new job_id; job_status then gives the download links.

    If the user did not say how it should look, choose what suits the platform and tell them what you chose.
    list_options describes every value, and preview_captions shows a picture first.

    job_id: from find_clips.
    clips: leave out for all of them, or ids like ["c1", "c3"], or objects to trim: [{"id": "c1", "start": 12.5, "end": 40}].
    captions: none, clean, pop, box or minimal. accent: colour of the spoken word in pop captions, as #rrggbb.
    aspect: 9:16, 4:5, 1:1, 16:9 or original. framing: smart (follows the face), center, manual (focus_x, focus_y from 0 to 1) or fit.
    srt: also make subtitle files.
    """
    def prepare():
        style = look(captions, accent, caption_position, caption_offset, aspect, framing, focus_x, focus_y)
        run, found = found_clips(job_id)
        chosen = [ClipChoice(id=item) if isinstance(item, str) else item for item in (clips or found)]
        unknown = [item.id for item in chosen if item.id not in found]
        if unknown or not chosen:
            raise AppError(f"no such clip: {', '.join(unknown)} - this search has: {', '.join(found) or 'no clips'}")
        wanted = [{"id": item.id, "title": item.title or found[item.id].get("title", ""),
                   "start": found[item.id]["start"] if item.start is None else item.start,
                   "end": found[item.id]["end"] if item.end is None else item.end,
                   "focus_x": focus_x, "focus_y": focus_y} for item in chosen]
        if any(item["end"] <= item["start"] for item in wanted):
            raise AppError("a clip must end after it starts")
        job = jobs.add("export", {**style, "srt": srt, "clips": wanted}, run=run)
        return {"job_id": job["id"], "state": job["state"]}
    return await in_thread(prepare)


@mcp.tool()
async def preview_captions(job_id: str, clip_id: str, captions: str = "pop", accent: str = "",
                           caption_position: str = "auto", caption_offset: int = 0, aspect: str = "9:16",
                           framing: str = "smart", focus_x: float | None = None, focus_y: float | None = None) -> Image:
    """Get a picture of one finished frame of a clip with this look, before exporting.

    job_id is from find_clips and clip_id is like "c1". The look arguments are the same as in export_clips.
    """
    def draw():
        style = look(captions, accent, caption_position, caption_offset, aspect, framing, focus_x, focus_y)
        run, found = found_clips(job_id)
        if clip_id not in found:
            raise AppError(f"no such clip: {clip_id} - this search has: {', '.join(found) or 'no clips'}")
        focus = {name: value for name, value in (("focus_x", focus_x), ("focus_y", focus_y)) if value is not None}
        return request("clips", "GET", f"/clips/{run}/preview", params={**style, **focus, "clip": clip_id}).content
    return Image(data=await in_thread(draw), format="jpeg")


@mcp.tool()
async def make_document(source: str, doc_type: str = "quickstart", title: str = "", style: str = "",
                        formats: list[str] | None = None) -> dict:
    """Turn a recording (usually of a screen) into a written guide with screenshots. Returns a job_id for job_status.

    source: the same as in find_clips.
    doc_type: quickstart, tutorial, runbook, reference, faq or changelog.
    style: how to write it, for example "British English, short sentences".
    formats: any of markdown, html, pdf, docx. Left out: markdown and pdf.
    """
    def prepare():
        options = request("docs", "GET", "/options").json()
        one_of("doc_type", doc_type, options["doc_type"])
        wanted = [one_of("formats", name, options["format"]) for name in (formats or ["markdown", "pdf"])]
        return start("document", source, {"doc_type": doc_type, "title": title, "style": style, "formats": wanted})
    return await in_thread(prepare)


@mcp.tool()
async def job_status(job_id: str, wait_seconds: int = 0) -> dict:
    """Check a job. state is queued, running, done or failed; when it is done the results and download links are here.

    wait_seconds: wait up to this long (at most 50) for it to finish. Use 50 and call again while it is still running.
    """
    until = time.monotonic() + max(0, min(MAX_WAIT, wait_seconds))
    while True:
        result = await in_thread(lambda: describe(known_job(job_id)))
        if result["state"] in FINISHED or time.monotonic() >= until:
            return result
        await anyio.sleep(1)


@mcp.tool()
async def list_jobs(limit: int = 20) -> dict:
    """List recent jobs, newest first, including runs made on the vidoc pages. Their ids work in the other tools."""
    def read():
        with jobs.lock:
            own = list(jobs.jobs)
        listed = [{"job_id": job["id"], "kind": job["kind"], "state": job["state"], "created": job["created"],
                   "title": job["params"].get("title") or (job["source"] or {}).get("name", "")} for job in own]
        errors = []
        for app, prefix, kind in (("clips", "clips", "search"), ("docs", "doc", "document")):
            ours = {job["run"] for job in own if job["kind"] == kind}
            try:
                history = request(app, "GET", "/history").json()
            except (ValueError, ConnectionError) as error:
                errors.append(str(error))
                continue
            listed += [{"job_id": f"{prefix}-{entry['job']}", "kind": kind, "state": "done",
                        "created": entry.get("created", ""), "title": entry.get("title", "")}
                       for entry in history if entry["job"] not in ours]
        listed.sort(key=lambda item: item["created"], reverse=True)
        return {"jobs": listed[:max(1, limit)], "errors": errors}
    return await in_thread(read)


# --- plain HTTP -------------------------------------------------------------------------

@mcp.custom_route("/health", methods=["GET"])
async def health(_: Request) -> JSONResponse:
    return JSONResponse({"ok": True})


@mcp.custom_route("/upload", methods=["PUT"])
async def upload(request: Request) -> JSONResponse:
    """The raw bytes of a video. curl -T sends exactly this."""
    file_id = uuid.uuid4().hex[:12]
    sources.purge(jobs.files_in_use())
    incoming = sources.Incoming(file_id)
    try:
        async for block in request.stream():
            if block:
                await run_sync(incoming.write, block)
        name = incoming.finish(request.query_params.get("name", ""))
    except sources.SourceError as error:
        incoming.abort()
        return JSONResponse({"error": str(error)}, status_code=400)
    except (ClientDisconnect, OSError) as error:
        incoming.abort()
        return JSONResponse({"error": f"the upload did not finish ({type(error).__name__})"}, status_code=500)
    return JSONResponse({"source": f"upload:{file_id}", "name": name})


class HostCheck:
    """There is no password, so a web page must not be able to reach this through the user's
    browser: the Host (and Origin, when a browser sends one) has to be an address we expect."""

    def __init__(self, app):
        self.app = app

    @staticmethod
    def allowed(address: str) -> bool:
        extra = {name.strip().lower() for name in config.get("VIDOC_ALLOWED_HOSTS").split(",") if name.strip()}
        try:
            return (urlsplit(address).hostname or "") in LOCAL_HOSTS | extra
        except ValueError:
            return False

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            headers = {name.decode("latin-1"): value.decode("latin-1") for name, value in scope["headers"]}
            origin = headers.get("origin")
            if not self.allowed("//" + headers.get("host", "")) or (origin and not self.allowed(origin)):
                await PlainTextResponse("this address is not allowed - see VIDOC_ALLOWED_HOSTS\n", 403)(scope, receive, send)
                return
        await self.app(scope, receive, send)


def build_app():
    app = mcp.streamable_http_app()
    inner = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(started):
        jobs.start()
        async with inner(started):
            yield

    app.router.lifespan_context = lifespan
    app.add_middleware(HostCheck)
    return app
