"""The Clips product's HTTP API: /clips*, clip exports, previews and caption editing.

URLs and response shapes are unchanged from the single-app server; only the module
moved. The job-state dictionaries stay on disk under VIDOC_JOBS so a restart can still
show an old run.
"""
from __future__ import annotations

import functools
import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse

from vidoc_core.history import record, timestamp
from vidoc_core.providers import AuthExpired
from vidoc_core.settings_base import load as load_settings
from vidoc_core.web import VIDEO_SUFFIXES, bad_body, jobs_dir, json_body

from .caption_edits import (editor_lines, load_edits, replace_everywhere, reset_records,
                           save_edits, save_lines)
from . import captions
from .captions import build_captions, to_ass, valid_position, valid_offset, valid_style
from .clips import load_transcript, normalize_params, run_clips
from .cut import (caption_filter, probe_duration, run_export, safe_path, validate_range, write_zip)
from .options import clip_options
from .reframe import (build_filter_graph, crop_window, default_framing, focus_point,
                      probe_source, target_size, track_clip, valid_aspect, valid_framing,
                      window_position)
from .settings import ClipsSettings

JOB_DIR = jobs_dir()

# clip jobs run in a background thread so no request ever blocks on a model call
CLIP_JOBS: dict[str, dict] = {}
CLIP_LOCK = threading.Lock()
EXPORT_JOBS: dict[str, dict] = {}
EXPORT_LOCK = threading.Lock()


@functools.lru_cache(maxsize=64)
def _preview_track(video_path: str, source, target, start: float, end: float):
    """Following the subject means reading the whole clip, so the previews reuse the answer
    while only the captions change."""
    return track_clip(video_path, source, target, start, end)


def valid_accent(value) -> str:
    """The colour asked for, or the saved one when nothing was asked for."""
    text = str(value or "").strip()
    if not text:
        return load_settings(ClipsSettings).caption_accent
    if not re.fullmatch(r"#?[0-9a-fA-F]{6}", text):
        raise ValueError(f"accent must be a colour like #ffd43b, got '{text[:20]}'")
    return "#" + text.lstrip("#").lower()


def _clip_state_file(job_id: str) -> str:
    return os.path.join(JOB_DIR, job_id, "work", "clip_job.json")


def _save_clip_state(state: dict) -> None:
    try:
        os.makedirs(os.path.dirname(_clip_state_file(state["job"])), exist_ok=True)
        with open(_clip_state_file(state["job"]), "w") as handle:
            json.dump({key: value for key, value in state.items() if key != "thread"}, handle, indent=2)
    except Exception:
        pass


def _clip_state(job_id: str) -> dict | None:
    if job_id in CLIP_JOBS:
        return CLIP_JOBS[job_id]
    path = _clip_state_file(job_id)
    if os.path.exists(path):
        try:
            with open(path) as handle:
                state = json.load(handle)
        except Exception:
            return None
        state.setdefault("state", "done")
        CLIP_JOBS[job_id] = state
        return state
    return None


def _record_clip_history(state: dict) -> None:
    record({
        "job": state["job"],
        "type": "clips",
        "video": state.get("video", ""),
        "title": state.get("title") or os.path.splitext(state.get("video", "clip run"))[0],
        "provider": state.get("provider", "stub"),
        "created": state.get("created", timestamp()),
        "seconds": state.get("seconds", 0),
        "duration": state.get("duration", 0),
        "params": state.get("params", {}),
        "clip_count": len(state.get("clips", [])),
    })


def _start_clip_job(job_id: str, video_path: str, settings, params: dict) -> dict:
    state = {
        "job": job_id,
        "type": "clips",
        "state": "running",
        "stage": "queued",
        "percent": 0,
        "warnings": [],
        "clips": [],
        "video": os.path.basename(video_path),
        "params": params,
        "provider": settings.provider,
        "created": timestamp(),
    }
    with CLIP_LOCK:
        CLIP_JOBS[job_id] = state
    _save_clip_state(state)

    def worker():
        started = time.time()
        try:
            result = run_clips(video_path, os.path.join(JOB_DIR, job_id), settings, params,
                               progress_cb=lambda stage, percent: (
                                   state.update(stage=stage, percent=percent), _save_clip_state(state)))
            state.update(clips=result["clips"], warnings=result["warnings"], state="done", stage="done",
                        percent=100, seconds=round(time.time() - started, 1),
                        duration=result["duration"], transcript_segments=result["segments"],
                        no_speech=result.get("no_speech", False), reused_transcript=result.get("reused_transcript", False))
            _record_clip_history(state)
        except AuthExpired as error:
            state.update(state="failed", kind="auth", error=str(error), stage="failed")
        except Exception as error:
            state.update(state="failed", error=str(error), stage="failed")
        _save_clip_state(state)

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    return state


def _export_dir(job_id: str, export_id: str) -> str:
    return os.path.join(JOB_DIR, job_id, "exports", export_id)


def _export_state(job_id: str, export_id: str) -> dict | None:
    if export_id in EXPORT_JOBS:
        return EXPORT_JOBS[export_id]
    path = os.path.join(_export_dir(job_id, export_id), "state.json")
    if os.path.exists(path):
        try:
            with open(path) as handle:
                state = json.load(handle)
        except Exception:
            return None
        state.setdefault("state", "done")
        EXPORT_JOBS[export_id] = state
        return state
    return None


def _save_export_state(state: dict) -> None:
    try:
        os.makedirs(_export_dir(state["job"], state["export"]), exist_ok=True)
        with open(os.path.join(_export_dir(state["job"], state["export"]), "state.json"), "w") as handle:
            json.dump(state, handle, indent=2)
    except Exception:
        pass


def _start_export(job_id: str, video_path: str, clips: list[dict], caption_style: str = "none",
                  srt: bool = False, accent: str = "#ffd43b", segments=None,
                  aspect: str = "original", framing: str = "smart",
                  caption_position: str = "auto", caption_offset: int = 0, edits=None) -> dict:
    export_id = uuid.uuid4().hex[:8]
    state = {
        "export": export_id,
        "job": job_id,
        "state": "running",
        "percent": 0,
        "created": timestamp(),
        "captions": caption_style,
        "caption_position": caption_position,
        "caption_offset": caption_offset,
        "accent": accent,
        "srt": srt,
        "aspect": aspect,
        "framing": framing,
        "clips": [{"id": clip["id"], "title": clip.get("title", ""), "start": clip["start"],
                   "end": clip["end"], "status": "queued"} for clip in clips],
    }
    with EXPORT_LOCK:
        EXPORT_JOBS[export_id] = state
    _save_export_state(state)

    def worker():
        started = time.time()
        directory = _export_dir(job_id, export_id)
        try:
            result = run_export(video_path, clips, directory,
                                progress_cb=lambda done, total, clip_id: (
                                    state.update(percent=int(100 * done / max(1, total))),
                                    _save_export_state(state)),
                                caption_style=caption_style, segments=segments, srt=srt, accent=accent,
                                aspect=aspect, framing=framing,
                                caption_position=caption_position, caption_offset=caption_offset,
                                edits=edits)
            for entry, item in zip(state["clips"], result["clips"]):
                entry.update(status=item["status"], file=item["file"],
                             seconds=item.get("duration"), error=item.get("error"),
                             captions=item.get("captions", 0), srt=item.get("srt"),
                             size=item.get("size"), tracking=item.get("tracking", 0))
            state["state"] = "done" if all(entry["status"] == "done" for entry in state["clips"]) else "failed"
            state["seconds"] = round(time.time() - started, 1)
            state["percent"] = 100
            state["zip"] = f"{export_id}.zip" if any(entry["status"] == "done" for entry in state["clips"]) else None
            if state["zip"]:
                write_zip(directory, os.path.join(directory, state["zip"]))
        except Exception as error:
            state.update(state="failed", error=str(error))
        _save_export_state(state)

    threading.Thread(target=worker, daemon=True).start()
    return state


def _job_video(job_id: str) -> tuple[str, str]:
    """(work directory, source video path) of a clip run, or a 404."""
    work = os.path.join(JOB_DIR, job_id)
    if not os.path.isdir(work):
        raise HTTPException(404, "no such clip run")
    files = [name for name in os.listdir(work) if name.lower().endswith(VIDEO_SUFFIXES)]
    if not files:
        raise HTTPException(404, "the source video for that run is gone")
    return work, os.path.join(work, files[0])


def _preview_range(job_id: str, clip: str, start, end):
    """Resolve a clip id (or an explicit range) into validated start/end seconds."""
    work, video_path = _job_video(job_id)
    state = _clip_state(job_id) or {}
    known = {item["id"]: item for item in state.get("clips", [])}
    clip = str(clip or "")
    if start is not None and end is not None:
        # an explicit range wins over the stored clip: this is the card's trim
        clip_start, clip_end = start, end
    elif clip and clip in known:
        clip_start, clip_end = known[clip]["start"], known[clip]["end"]
    else:
        raise ValueError("unknown clip id, or pass start and end")
    return work, video_path, validate_range(clip_start, clip_end,
                                           state.get("duration") or probe_duration(video_path))


def _render_preview(job_id, clip, aspect, framing, focus, style, clip_start, clip_end,
                    position="auto", offset=0, accent=""):
    """One JPEG of the final frame through the exact filter chain the export uses."""
    work, video_path, (clip_start, clip_end) = _preview_range(job_id, clip, clip_start, clip_end)
    source = probe_source(video_path)
    if not source[0] or not source[1]:
        raise HTTPException(400, "could not read the size of the source video")
    target = target_size(source[0], source[1], aspect)
    framing = default_framing(source, target, framing)
    preview_width = min(540, target[0])

    keyframes = None
    if framing == "smart" and crop_window(source[0], source[1], *target) != source:
        keyframes = _preview_track(video_path, tuple(source), tuple(target), clip_start, clip_end)

    transcript = load_transcript(os.path.join(work, "work", "transcript.json"))
    segments = transcript[0] if transcript else []
    edits = load_edits(work)
    caption_list = build_captions(segments, clip_start, clip_end, target[0], target[1],
                                  style if style != "none" else "clean", edits["records"])

    accent = accent or load_settings(ClipsSettings).caption_accent
    key = hashlib.sha1(f"{job_id}|{clip}|{aspect}|{framing}|{focus[0]}|{focus[1]}|{style}|"
                      f"{position}|{offset}|{clip_start}|{clip_end}|{target[0]}x{target[1]}|"
                      f"edits{edits['version']}|{accent}|look{captions.LOOK_VERSION}".encode()).hexdigest()
    directory = safe_path(work, "previews")
    os.makedirs(directory, exist_ok=True)
    out_path = os.path.join(directory, f"{key}.jpg")
    if os.path.exists(out_path):
        return out_path

    ass_path = None
    ass_filter = None
    if style != "none" and caption_list:
        ass_path = os.path.join(directory, f"{key}.ass")
        with open(ass_path, "w", encoding="utf-8") as handle:
            handle.write(to_ass(caption_list, target[0], target[1], style, accent,
                                position=position, offset=offset))
        ass_filter = caption_filter(ass_path)

    command = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
               "-ss", f"{clip_start:.3f}", "-i", video_path, "-t", f"{clip_end - clip_start:.3f}"]
    script_path = None
    graph = build_filter_graph(source, target, framing, keyframes, focus, ass_filter)
    if graph:
        # preview width is capped at 540 but the ratio stays exact
        graph = graph[:-len("[outv]")] + f",scale={preview_width}:-2[outv]"
        script_path = os.path.join(directory, f"{key}.filter.txt")
        with open(script_path, "w", encoding="utf-8") as handle:
            handle.write(graph)
        command += ["-filter_complex_script", script_path, "-map", "[outv]"]
    else:
        command += ["-vf", f"scale={preview_width}:-2"]

    mid = clip_start + ((caption_list[0].start + caption_list[0].end) / 2.0
                        if style != "none" and caption_list else (clip_end - clip_start) / 2.0)
    command += ["-ss", f"{max(0.0, mid - clip_start):.3f}", "-frames:v", "1", out_path]
    try:
        proc = subprocess.run(command, capture_output=True, text=True, timeout=20)
    except subprocess.TimeoutExpired:
        raise HTTPException(500, "the preview took too long")
    finally:
        if script_path and os.path.exists(script_path):
            os.remove(script_path)
        if ass_path and os.path.exists(ass_path):
            os.remove(ass_path)
    return out_path if proc.returncode == 0 and os.path.exists(out_path) else None


def _caption_context(job_id: str, clip: str, start, end, aspect: str = "original"):
    """Clip range, transcript and output frame size for the caption editor."""
    work, video_path, (clip_start, clip_end) = _preview_range(job_id, clip, start, end)
    source = probe_source(video_path)
    if not source[0] or not source[1]:
        raise ValueError("could not read the size of the source video")
    target = target_size(source[0], source[1], valid_aspect(aspect))
    transcript = load_transcript(os.path.join(work, "work", "transcript.json"))
    return work, (clip_start, clip_end), (transcript[0] if transcript else []), target


def clips_router() -> APIRouter:
    router = APIRouter()

    @router.get("/options")
    def options():
        return clip_options(load_settings(ClipsSettings).caption_accent)

    @router.post("/clips")
    def clips(file: UploadFile = File(...), count: int = Form(5), min_len: float = Form(20),
              max_len: float = Form(90), brief: str = Form(""), names_terms: str = Form("")):
        """Start a clip search in the background and return immediately."""
        settings = load_settings(ClipsSettings)
        terms = str(names_terms or "").strip()[:400]
        if terms:
            settings.names_terms = terms   # only affects a NEW transcription
        params = normalize_params({"count": count, "min_len": min_len, "max_len": max_len, "brief": brief})
        job_id = uuid.uuid4().hex[:8]
        work = os.path.join(JOB_DIR, job_id)
        os.makedirs(work, exist_ok=True)
        path = os.path.join(work, os.path.basename(file.filename or "input.mp4"))
        with open(path, "wb") as handle:
            shutil.copyfileobj(file.file, handle)
        state = _start_clip_job(job_id, path, settings, params)
        return {"job": job_id, "state": state["state"], "video": state["video"], "params": params}

    @router.get("/clips/{job_id}")
    def clip_job(job_id: str):
        state = _clip_state(job_id)
        if state is None:
            raise HTTPException(404, "no such clip run")
        return state

    @router.post("/clips/{job_id}/refind")
    async def clip_refind(job_id: str, request: Request):
        """Search again with different params, reusing the transcript already on disk."""
        payload = await json_body(request)
        if payload is None:
            return bad_body()
        work = os.path.join(JOB_DIR, job_id)
        if not os.path.isdir(work):
            raise HTTPException(404, "that run is no longer on disk")
        files = [name for name in os.listdir(work) if name.lower().endswith(VIDEO_SUFFIXES)]
        if not files:
            raise HTTPException(404, "the source video for that run is gone")
        state = _clip_state(job_id) or {"job": job_id, "type": "clips", "video": files[0]}
        params = normalize_params({**state.get("params", {}), **payload})
        settings = load_settings(ClipsSettings)
        terms = str(payload.get("names_terms") or "").strip()[:400]
        if terms:
            settings.names_terms = terms
        new_state = _start_clip_job(job_id, os.path.join(work, files[0]), settings, params)
        new_state["refind"] = True
        _save_clip_state(new_state)
        return {"job": job_id, "state": "running", "params": params}

    @router.get("/clips/{job_id}/thumb/{clip_id}")
    def clip_thumb(job_id: str, clip_id: str):
        safe = re.sub(r"[^A-Za-z0-9_.-]", "", clip_id)
        path = os.path.join(JOB_DIR, job_id, "clips", "thumbs", f"{safe}.jpg")
        return FileResponse(path) if os.path.exists(path) else HTTPException(404)

    @router.post("/clips/{job_id}/export")
    async def clip_export(job_id: str, request: Request):
        """Cut the selected (optionally trimmed) clips in the background."""
        payload = await json_body(request)
        if payload is None:
            return bad_body()
        work = os.path.join(JOB_DIR, job_id)
        if not os.path.isdir(work):
            raise HTTPException(404, "no such clip run")
        files = [name for name in os.listdir(work) if name.lower().endswith(VIDEO_SUFFIXES)]
        if not files:
            raise HTTPException(404, "the source video for that run is gone")
        video_path = os.path.join(work, files[0])
        duration = _clip_state(job_id).get("duration") if _clip_state(job_id) else None
        if duration is None:
            duration = probe_duration(video_path)
        requested = payload.get("clips") or []
        if not isinstance(requested, list) or not requested:
            return JSONResponse(status_code=400, content={"error": "send a list of clips to export"})
        try:
            caption_style = valid_style(payload.get("captions", "none"))
            caption_position = valid_position(payload.get("caption_position", "auto"))
            caption_offset = valid_offset(payload.get("caption_offset", 0))
            aspect = valid_aspect(payload.get("aspect", "original"))
            framing = valid_framing(payload.get("framing", "smart"))
            accent = valid_accent(payload.get("accent"))
        except ValueError as error:
            return JSONResponse(status_code=400, content={"error": str(error)})
        want_srt = bool(payload.get("srt", False))
        transcript = load_transcript(os.path.join(work, "work", "transcript.json"))
        segments = transcript[0] if transcript else []
        edits = load_edits(work)["records"]
        titles = {clip["id"]: clip.get("title", "") for clip in (_clip_state(job_id) or {}).get("clips", [])}
        clips = []
        for position, item in enumerate(requested[:30], start=1):
            if not isinstance(item, dict):
                return JSONResponse(status_code=400, content={"error": f"clip {position} is not an object"})
            clip_id = str(item.get("id") or f"c{position}")
            if clip_id not in titles:
                return JSONResponse(status_code=400, content={"error": f"unknown clip id: {clip_id}"})
            try:
                start, end = validate_range(item.get("start"), item.get("end"), duration)
            except ValueError as error:
                return JSONResponse(status_code=400, content={"error": f"clip {clip_id}: {error}"})
            clips.append({"id": clip_id, "start": start, "end": end, "title": str(item.get("title") or titles.get(clip_id) or "")[:120],
                          "focus_x": item.get("focus_x"), "focus_y": item.get("focus_y")})
        if not clips:
            return JSONResponse(status_code=400, content={"error": "nothing to export"})
        state = _start_export(job_id, video_path, clips, caption_style, want_srt,
                              accent, segments, aspect, framing,
                              caption_position, caption_offset, edits)
        return {"export": state["export"], "job": job_id, "state": state["state"],
                "clips": state["clips"], "captions": caption_style, "srt": want_srt,
                "caption_position": caption_position, "caption_offset": caption_offset,
                "aspect": aspect, "framing": framing}

    @router.get("/clips/{job_id}/export/{export_id}")
    def export_status(job_id: str, export_id: str):
        state = _export_state(job_id, export_id)
        if state is None:
            raise HTTPException(404, "no such export")
        return state

    @router.get("/clips/{job_id}/export/{export_id}/file/{clip_id}")
    def export_file(job_id: str, export_id: str, clip_id: str):
        state = _export_state(job_id, export_id)
        if state is None:
            raise HTTPException(404, "no such export")
        entry = next((item for item in state["clips"] if item["id"] == clip_id and item.get("file")), None)
        if entry is None:
            raise HTTPException(404, "that clip was not cut")
        path = safe_path(_export_dir(job_id, export_id), entry["file"])
        return FileResponse(path, filename=entry["file"]) if os.path.exists(path) else HTTPException(404)

    @router.get("/clips/{job_id}/export/{export_id}/srt/{clip_id}")
    def export_srt(job_id: str, export_id: str, clip_id: str):
        """The .srt sidecar written next to a cut clip when the export asked for one."""
        state = _export_state(job_id, export_id)
        if state is None:
            raise HTTPException(404, "no such export")
        entry = next((item for item in state["clips"] if item["id"] == clip_id and item.get("srt")), None)
        if entry is None:
            raise HTTPException(404, "no .srt file for that clip")
        path = safe_path(_export_dir(job_id, export_id), entry["srt"])
        return FileResponse(path, media_type="text/plain",
                            filename=entry["srt"]) if os.path.exists(path) else HTTPException(404)

    @router.get("/clips/{job_id}/preview")
    def frame_preview(job_id: str, clip: str = "", aspect: str = "original", framing: str = "smart",
                      focus_x: float | None = None, focus_y: float | None = None,
                      captions: str = "none", caption_position: str = "auto", caption_offset: str = "0",
                      start: float | None = None, end: float | None = None, accent: str = ""):
        """A JPEG of the finished frame - reframed and captioned - at the midpoint of the clip."""
        try:
            aspect = valid_aspect(aspect)
            framing = valid_framing(framing)
            style = valid_style(captions)
            position = valid_position(caption_position)
            offset = valid_offset(caption_offset)
            accent = valid_accent(accent)
        except ValueError as error:
            return JSONResponse(status_code=400, content={"error": str(error)})
        try:
            path = _render_preview(job_id, clip, aspect, framing, (focus_x, focus_y), style,
                                   start, end, position, offset, accent)
        except ValueError as error:
            return JSONResponse(status_code=400, content={"error": str(error)})
        if path is None:
            return JSONResponse(status_code=500, content={"error": "could not render the preview"})
        return FileResponse(path, media_type="image/jpeg")

    @router.get("/clips/{job_id}/caption-preview")
    def caption_preview(job_id: str, clip: str = "", style: str = "clean",
                        caption_position: str = "auto", caption_offset: str = "0",
                        start: float | None = None, end: float | None = None):
        """The spec-6 endpoint: the same preview without reframing. Kept so existing links work."""
        try:
            style = valid_style(style)
            position = valid_position(caption_position)
            offset = valid_offset(caption_offset)
        except ValueError as error:
            return JSONResponse(status_code=400, content={"error": str(error)})
        try:
            path = _render_preview(job_id, clip, "original", "center", (None, None), style,
                                   start, end, position, offset)
        except ValueError as error:
            return JSONResponse(status_code=400, content={"error": str(error)})
        if path is None:
            return JSONResponse(status_code=500, content={"error": "could not render the preview"})
        return FileResponse(path, media_type="image/jpeg")

    @router.get("/clips/{job_id}/captions")
    def clip_captions(job_id: str, clip: str = "", style: str = "clean",
                      start: float | None = None, end: float | None = None,
                      aspect: str = "original"):
        """The caption lines of a clip, as the editor sees them.

        Each line carries its span in clip-relative seconds (what the burn-in uses) and in
        source seconds (what the edit records are anchored to), so a time chip on the card can
        seek the player straight to that line.
        """
        try:
            style = valid_style(style)
            work, (clip_start, clip_end), segments, target = _caption_context(job_id, clip, start, end, aspect)
        except ValueError as error:
            return JSONResponse(status_code=400, content={"error": str(error)})
        edits = load_edits(work)
        return {"clip": clip, "start": clip_start, "end": clip_end, "style": style,
                "version": edits["version"],
                "lines": editor_lines(segments, edits["records"], clip_start, clip_end, style,
                                      target[0], target[1])}

    @router.post("/clips/{job_id}/captions")
    async def clip_captions_save(job_id: str, request: Request):
        """Save caption line edits: {clip, style, lines: [{id, text, deleted}]} -> the saved lines."""
        payload = await json_body(request)
        if payload is None:
            return bad_body()
        lines = payload.get("lines")
        if not isinstance(lines, list) or not lines:
            return JSONResponse(status_code=400, content={"error": "send a list of caption lines"})
        if len(lines) > 300:
            return JSONResponse(status_code=400, content={"error": "too many caption lines in one save"})
        try:
            style = valid_style(payload.get("style", "clean"))
            work, (clip_start, clip_end), segments, target = _caption_context(
                job_id, payload.get("clip", ""), payload.get("start"), payload.get("end"),
                payload.get("aspect", "original"))
            result = save_lines(work, segments, clip_start, clip_end, style, target[0], target[1], lines)
        except ValueError as error:
            return JSONResponse(status_code=400, content={"error": str(error)})
        return {"job": job_id, "clip": payload.get("clip", ""), "style": style, **result}

    @router.post("/clips/{job_id}/captions/replace")
    async def clip_captions_replace(job_id: str, request: Request):
        """Whole-word, case-insensitive find/replace across the whole transcript."""
        payload = await json_body(request)
        if payload is None:
            return bad_body()
        work = os.path.join(JOB_DIR, job_id)
        if not os.path.isdir(work):
            raise HTTPException(404, "no such clip run")
        find = str(payload.get("find", "")).strip()
        replace = str(payload.get("replace", ""))
        if not find:
            return JSONResponse(status_code=400, content={"error": "find needs a word to look for"})
        transcript = load_transcript(os.path.join(work, "work", "transcript.json"))
        segments = transcript[0] if transcript else []
        if not segments:
            return JSONResponse(status_code=400, content={"error": "this run has no transcript to fix"})
        edits = load_edits(work)
        try:
            replaced = replace_everywhere(segments, edits["records"], find, replace)
        except ValueError as error:
            return JSONResponse(status_code=400, content={"error": str(error)})
        if not replaced:
            return {"replaced": 0, "version": edits["version"]}
        saved = save_edits(work, {"version": edits["version"], "records": edits["records"]})
        return {"replaced": replaced, "version": saved["version"]}

    @router.post("/clips/{job_id}/captions/reset")
    async def clip_captions_reset(job_id: str, request: Request):
        """Drop the caption edits for one clip (with {clip}), or for the whole run."""
        payload = await json_body(request)
        if payload is None:
            return bad_body()
        work = os.path.join(JOB_DIR, job_id)
        if not os.path.isdir(work):
            raise HTTPException(404, "no such clip run")
        edits = load_edits(work)
        clip = payload.get("clip")
        clip_start = clip_end = None
        if clip:
            try:
                _, (clip_start, clip_end), _, _ = _caption_context(job_id, clip, payload.get("start"),
                                                                   payload.get("end"))
            except ValueError as error:
                return JSONResponse(status_code=400, content={"error": str(error)})
        records, dropped = reset_records(edits["records"], clip_start, clip_end)
        if not dropped:
            return {"reset": 0, "version": edits["version"]}
        saved = save_edits(work, {"version": edits["version"], "records": records})
        return {"reset": dropped, "version": saved["version"]}

    @router.get("/clips/{job_id}/crop-box")
    def crop_box(job_id: str, clip: str = "", aspect: str = "original", framing: str = "center",
                 focus_x: float | None = None, focus_y: float | None = None):
        """The crop window for a clip in source pixels, so the card thumbnail can show where it
        sits. No ffmpeg involved, so it is cheap enough to call on every slider move."""
        try:
            aspect = valid_aspect(aspect)
            framing = valid_framing(framing)
            if not clip:
                raise ValueError("a clip id is required")
            _, video_path, _ = _preview_range(job_id, clip, None, None)
        except ValueError as error:
            return JSONResponse(status_code=400, content={"error": str(error)})
        source = probe_source(video_path)
        target = target_size(source[0], source[1], aspect)
        framing = default_framing(source, target, framing)
        if framing == "fit" or (source[0], source[1]) == (target[0], target[1]):
            box = (0, 0, source[0], source[1])
        else:
            crop_w, crop_h = crop_window(source[0], source[1], target[0], target[1])
            if framing == "manual":
                centre = focus_point(focus_x, focus_y, source[0], source[1])
                x, y = window_position(centre[0], centre[1], crop_w, crop_h, source[0], source[1])
            else:
                x, y = window_position(source[0] / 2.0, source[1] / 2.0, crop_w, crop_h,
                                       source[0], source[1])
            box = (x, y, crop_w, crop_h)
        return {"clip": clip, "source": list(source), "target": list(target),
               "box": list(box), "aspect": aspect, "framing": framing}

    @router.get("/clips/{job_id}/export/{export_id}/zip")
    def export_zip(job_id: str, export_id: str):
        state = _export_state(job_id, export_id)
        if state is None:
            raise HTTPException(404, "no such export")
        directory = _export_dir(job_id, export_id)
        if not any(item.get("file") and os.path.exists(os.path.join(directory, item["file"])) for item in state["clips"]):
            raise HTTPException(404, "nothing was cut in that export")
        zip_name = state.get("zip") or f"{export_id}.zip"
        zip_path = safe_path(directory, zip_name)
        write_zip(directory, zip_path)
        return FileResponse(zip_path, filename=zip_name)

    return router
