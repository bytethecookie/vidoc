"""Cut the clips found by clips/vidoc/clips.py into downloadable MP4 files.

Frame-accurate enough for social posts: ffmpeg re-encodes between the requested times
(-ss before -i, libx264 + aac, +faststart), sources with no audio track work, and the clip
can be cropped to another aspect ratio in the same pass. Captions are burned in during the
same encode with libass, so there is no second pass. Every cut is checked with ffprobe.
"""
from __future__ import annotations

import os
import re
import subprocess
import zipfile
import zipfile

from .captions import DEFAULT_ACCENT, build_captions, to_ass, to_srt, valid_style, valid_offset, valid_position
from .reframe import (build_filter_graph, crop_window, default_framing, has_audio, probe_source,
                      target_size, track_clip, valid_aspect, valid_framing, window_position)

MIN_CLIP_SECONDS = 1.0
MAX_CLIP_SECONDS = 600.0
DURATION_TOLERANCE = 0.15
SAFE_NAME = re.compile(r"[A-Za-z0-9_.-]+")

# the fonts Debian installs with fonts-dejavu-core; libass needs a fontsdir to find them
FONTS_DIR = os.environ.get("VIDOC_FONTS_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                           "static", "fonts"))


def probe_duration(path: str) -> float:
    proc = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                           "-of", "default=noprint_wrappers=1:nokey=1", path],
                          capture_output=True, text=True)
    try:
        return float(proc.stdout.strip())
    except (ValueError, AttributeError):
        return 0.0


def probe_size(path: str) -> tuple[int, int]:
    """Width and height of the first video stream; (0, 0) if ffprobe cannot tell."""
    proc = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                           "-show_entries", "stream=width,height",
                           "-of", "csv=p=0:s=x", path], capture_output=True, text=True)
    try:
        width, height = (int(value) for value in proc.stdout.strip().split("x"))
    except (ValueError, AttributeError):
        return 0, 0
    return width, height


def slug(text: str, fallback: str = "clip") -> str:
    """A filesystem-safe, readable slug: 'The salt thing is worth' -> 'the-salt-thing-is-worth'."""
    cleaned = re.sub(r"[^A-Za-z0-9]+", "-", str(text or "").strip()).strip("-").lower()
    cleaned = re.sub(r"-{2,}", "-", cleaned)[:40].strip("-")
    return cleaned or fallback


def clip_filename(index: int, title: str, clip_id: str = "") -> str:
    return f"{int(index):02d}-{slug(title, clip_id or 'clip')}.mp4"


def validate_range(start, end, duration: float) -> tuple[float, float]:
    """Return (start, end) in seconds, or raise ValueError for nonsense ranges."""
    try:
        start, end = float(start), float(end)
    except (TypeError, ValueError):
        raise ValueError("start and end must be numbers of seconds")
    if duration and duration <= 0:
        raise ValueError("the source video has no duration")
    if start < 0:
        start = 0.0
    if end > duration:
        end = duration
    if end <= start:
        raise ValueError(f"clip end ({end:.1f}s) must be after its start ({start:.1f}s)")
    length = end - start
    if length < MIN_CLIP_SECONDS:
        raise ValueError(f"a clip must be at least {MIN_CLIP_SECONDS:.0f}s (got {length:.1f}s)")
    if length > MAX_CLIP_SECONDS:
        raise ValueError(f"a clip can be at most {MAX_CLIP_SECONDS:.0f}s (got {length:.1f}s)")
    return round(start, 3), round(end, 3)


def safe_path(base: str, *parts: str) -> str:
    """Join inside `base` and refuse anything that escapes it."""
    joined = os.path.normpath(os.path.join(base, *parts))
    base = os.path.normpath(base)
    if not joined.startswith(base + os.sep) and joined != base:
        raise ValueError("path outside the job directory")
    if not SAFE_NAME.fullmatch(os.path.basename(joined)):
        raise ValueError("unsafe file name")
    return joined


def escape_filter_arg(value: str) -> str:
    """Escape a filter argument the way ffmpeg's filter parser expects it."""
    return "".join("\\" + character if character in "\\':" else character for character in str(value))


def caption_filter(ass_path: str) -> str:
    """The ffmpeg video filter that burns an ASS file in, with the vendored caption font."""
    parts = [f"ass={escape_filter_arg(ass_path)}"]
    if os.path.isdir(FONTS_DIR):
        parts.append(f"fontsdir={escape_filter_arg(FONTS_DIR)}")
    return ":".join(parts)


def cut_clip(video: str, start: float, end: float, out_path: str, captions_ass: str | None = None,
             filter_graph: str | None = None) -> float:
    """Cut [start, end] out of `video` into `out_path`; returns the measured duration.

    `captions_ass` is a path to an ASS file whose times are relative to the clip start;
    libass renders it inside the same encode, so there is no second pass.

    `filter_graph` is a filter_complex script (reframing, and the captions when the picture
    is being reframed). It is written to a temp file next to the output and removed after,
    which keeps the command line short no matter how many crop keyframes there are.
    """
    if not os.path.exists(video):
        raise ValueError("the source video is no longer on disk")
    duration = end - start
    command = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-ss", f"{start:.3f}", "-i", video, "-t", f"{duration:.3f}",
    ]
    script_path = None
    if filter_graph:
        script_path = os.path.splitext(out_path)[0] + ".filter.txt"
        with open(script_path, "w", encoding="utf-8") as handle:
            handle.write(filter_graph)
        command += ["-filter_complex_script", script_path, "-map", "[outv]"]
        if has_audio(video):
            command += ["-map", "0:a"]
    elif captions_ass:
        command += ["-vf", caption_filter(captions_ass)]
    command += [
        "-c:v", "libx264", "-crf", "20", "-preset", "veryfast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", out_path,
    ]
    try:
        proc = subprocess.run(command, capture_output=True, text=True)
    finally:
        if script_path and os.path.exists(script_path):
            os.remove(script_path)
    if proc.returncode != 0 or not os.path.exists(out_path):
        if os.path.exists(out_path):
            os.remove(out_path)
        raise RuntimeError(f"ffmpeg could not cut the clip: {(proc.stderr or '').strip()[-300:]}")
    actual = probe_duration(out_path)
    if abs(actual - duration) > DURATION_TOLERANCE:
        os.remove(out_path)
        raise RuntimeError(f"the cut is {actual:.2f}s long, expected {duration:.2f}s")
    return actual


def write_zip(directory: str, zip_path: str) -> int:
    """ZIP_STORED: mp4 is already compressed, so deflating it is wasted CPU. SRT sidecars
    are tiny and are included next to the clip they belong to."""
    names = sorted(name for name in os.listdir(directory)
                   if name.lower().endswith((".mp4", ".srt")))
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_STORED) as archive:
        for name in names:
            archive.write(os.path.join(directory, name), arcname=name)
    return len(names)


def run_export(video: str, clips: list[dict], out_dir: str, progress_cb=None,
               caption_style: str = "none", segments=None, srt: bool = False,
               accent: str = DEFAULT_ACCENT, aspect: str = "original",
               framing: str = "smart", caption_position: str = "auto",
               caption_offset: int = 0, edits=None) -> dict:
    """Cut every clip into out_dir. progress_cb(done, total, current_id).

    `caption_style` is one of none/clean/pop/box/minimal: anything but none burns the
    captions into the video with libass. `caption_position` (auto/top/middle/bottom) and
    `caption_offset` (-40..40 percent of the frame height) say where they sit; the layout is
    computed from the *output* frame, so it follows the reframe. `srt` writes a matching
    sidecar file per clip - the sidecar is unaffected by position. `edits` is the caption
    editor's record list (word corrections in source time), applied before grouping.
    """
    caption_style = valid_style(caption_style)
    caption_position = valid_position(caption_position)
    caption_offset = valid_offset(caption_offset)
    aspect = valid_aspect(aspect)
    os.makedirs(out_dir, exist_ok=True)
    source_w, source_h = probe_source(video)
    target = target_size(source_w, source_h, aspect)
    framing = default_framing((source_w, source_h), target, framing)
    results = []
    for index, clip in enumerate(clips, start=1):
        name = clip_filename(index, clip.get("title", ""), clip.get("id", f"clip{index}"))
        path = os.path.join(out_dir, name)
        entry = {"id": clip.get("id") or f"c{index}", "index": index, "file": name,
                 "start": clip.get("start"), "end": clip.get("end"), "status": "running",
                 "captions": 0, "srt": None, "aspect": aspect, "framing": framing,
                 "caption_position": caption_position, "caption_offset": caption_offset,
                 "size": list(target)}
        # an .srt sidecar is useful even when nothing is burned into the picture, so the
        # grouping is done with the clean layout when the burn-in style is none
        grouping = caption_style if caption_style != "none" else "clean"
        caption_list = build_captions(segments, clip.get("start"), clip.get("end"),
                                      target[0], target[1], grouping, edits)
        ass_path = None
        if caption_style != "none" and caption_list:
            ass_path = os.path.join(out_dir, f"{os.path.splitext(name)[0]}.ass")
            try:
                with open(ass_path, "w", encoding="utf-8") as handle:
                    handle.write(to_ass(caption_list, target[0], target[1], caption_style, accent,
                                        position=caption_position, offset=caption_offset))
            except Exception:
                ass_path = None
        try:
            keyframes = None
            if framing == "smart" and crop_window(source_w, source_h, *target) != (source_w, source_h):
                keyframes = track_clip(video, (source_w, source_h), target, clip["start"], clip["end"])
            graph = build_filter_graph((source_w, source_h), target, framing, keyframes,
                                       (clip.get("focus_x"), clip.get("focus_y")),
                                       caption_filter(ass_path) if ass_path else None)
            entry["duration"] = cut_clip(video, clip.get("start"), clip.get("end"), path,
                                         captions_ass=ass_path if graph is None else None,
                                         filter_graph=graph)
            entry["status"] = "done"
            entry["captions"] = len(caption_list) if caption_style != "none" else 0
            entry["tracking"] = len(keyframes) if keyframes else 0
            if srt and caption_list:
                srt_name = os.path.splitext(name)[0] + ".srt"
                with open(os.path.join(out_dir, srt_name), "w", encoding="utf-8") as handle:
                    handle.write(to_srt(caption_list))
                entry["srt"] = srt_name
        except Exception as error:
            entry["status"] = "failed"
            entry["error"] = str(error)
        finally:
            if ass_path and os.path.exists(ass_path):
                os.remove(ass_path)   # the .ass is a temp file, not part of the export
        results.append(entry)
        if progress_cb:
            progress_cb(len(results), len(clips), entry["id"])
    return {"clips": results, "directory": out_dir}
