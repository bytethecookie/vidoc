from __future__ import annotations

import json
import os
import re
import shutil
import subprocess

from .crops import CropCache
from .doc import build_payload, build_prompt, grid_images, replace_tokens, stub_markdown, tokens
from vidoc_core.frame_extractor import Frame, extract_frames
from vidoc_core.providers import availability, make_provider
from .regions import Region, detect_regions
from .settings import DocsSettings
from vidoc_core.transcribe import Segment, transcribe
from .render import render_document

STAGE_FILE = "stage.json"

# the stages the UI shows in its stepper, in order
STAGES = ["keyframes", "transcript", "regions", "writing", "cropping", "rendering"]
STAGE_PERCENT = {"queued": 0, "keyframes": 15, "transcript": 30, "regions": 45,
                 "writing": 70, "cropping": 85, "rendering": 95, "done": 100}


def _lookup(token: str, region_index: dict, frames_index: dict):
    """Resolve 'F3R2' or 'F3:B2:D5' to (frame, box)."""
    from .grid import cell_range_to_box

    match = re.match(r"F(\d+)(?:R(\d+))?(?::([A-J]\d+(?::[A-J]\d+)?))?$", token.upper())
    if not match:
        return None
    frame = frames_index.get(int(match.group(1)))
    if frame is None:
        return None
    if match.group(2):
        region = region_index.get(f"F{frame.index}R{match.group(2)}")
        return frame, region.box if region else None
    cells = match.group(3)
    if cells:
        return frame, cell_range_to_box(cells, frame.width, frame.height)
    return frame, (0, 0, frame.width, frame.height)


def _save_stage(work: str, frames, segments, regions) -> None:
    payload = {
        "frames": [{"index": f.index, "time": f.time, "path": f.path, "width": f.width, "height": f.height}
                    for f in frames],
        "segments": [{"start": s.start, "end": s.end, "text": s.text,
                      "words": getattr(s, "words", [])} for s in segments],
        "regions": [{"id": r.id, "frame_index": r.frame_index, "box": list(r.box), "text": r.text,
                     "source": r.source} for r in regions],
    }
    with open(os.path.join(work, STAGE_FILE), "w") as handle:
        json.dump(payload, handle)


def _load_stage(work: str):
    """Keyframes + transcript + OCR regions from an earlier attempt, if still on disk."""
    path = os.path.join(work, STAGE_FILE)
    if not os.path.exists(path):
        return None
    try:
        with open(path) as handle:
            data = json.load(handle)
    except Exception:
        return None
    frames = [Frame(f["index"], f["time"], f["path"], f["width"], f["height"]) for f in data.get("frames", [])]
    if not frames or not all(os.path.exists(frame.path) for frame in frames):
        return None
    segments = [Segment(s["start"], s["end"], s["text"], s.get("words") or [])
                for s in data.get("segments", [])]
    regions = [Region(r["id"], r["frame_index"], tuple(r["box"]), r.get("text", ""), r.get("source", ""))
               for r in data.get("regions", [])]
    return frames, segments, regions


def run(video: str, out_dir: str, settings: DocsSettings, resume: bool = False,
        progress_cb=None) -> dict:
    """Run the pipeline. `progress_cb(stage, percent)` is called at the start of each
    stage so the web app can show a stepper without blocking a request."""
    def report(stage):
        if progress_cb:
            try:
                progress_cb(stage, STAGE_PERCENT.get(stage, 0))
            except Exception:
                pass

    os.makedirs(out_dir, exist_ok=True)
    work = os.path.join(out_dir, "work")
    assets = os.path.join(out_dir, "assets")
    os.makedirs(work, exist_ok=True)

    cached = _load_stage(work) if resume else None
    if cached:
        frames, segments, regions = cached
        resumed = True
    else:
        report("keyframes")
        frames = extract_frames(video, os.path.join(work, "frames"),
                                sample_fps=settings.sample_fps, max_frames=settings.max_frames)
        report("transcript")
        segments = transcribe(video, settings)
        report("regions")
        regions = detect_regions(frames)
        _save_stage(work, frames, segments, regions)
        resumed = False
    payload = build_payload(video, settings.title or os.path.splitext(os.path.basename(video))[0],
                            settings.doc_type, frames, segments, regions)

    problem = availability(settings)
    if problem:
        raise ValueError(problem)
    report("writing")
    provider_instance = make_provider(settings)
    if provider_instance.name == "stub":
        markdown = stub_markdown(payload)
    else:
        images = grid_images(frames, work) if settings.vision else None
        markdown = provider_instance.generate(build_prompt(payload, settings.vision, settings.style), images)

    report("cropping")
    region_index = {region.id: region for region in regions}
    frames_index = {frame.index: frame for frame in frames}
    cache = CropCache(assets, settings.padding, settings.crop_mode)
    resolved: dict[str, str] = {}
    used_frames: set[int] = set()

    for _, token in tokens(markdown):
        found = _lookup(token, region_index, frames_index)
        if found is None:
            continue
        frame, box = found
        if box is None:
            continue
        path = cache.get(frame, token, box)
        if path:
            resolved[token] = os.path.relpath(path, out_dir)
            used_frames.add(frame.index)

    if not resolved:
        for frame in frames:
            target = os.path.join(assets, f"full_F{frame.index}.png")
            shutil.copy(frame.path, target)
            resolved[f"F{frame.index}"] = os.path.relpath(target, out_dir)
        markdown += "\n\n## Key screens\n" + "\n".join(
            f"![screen at {frame.time:.0f}s]({resolved[f'F{frame.index}']})" for frame in frames
        )

    report("rendering")
    markdown = replace_tokens(markdown, resolved)
    outputs = render_document(markdown, out_dir, frames, segments, settings.formats)
    report("done")
    return {"outputs": outputs, "frames": len(frames), "regions": len(regions),
           "transcript_segments": len(segments), "crops": len(resolved),
           "steps": len(payload["steps"]),
           "resumed": resumed,
           "stages_reused": ["keyframes", "transcript", "ocr"] if resumed else [],
           "crops_full_frame": sum(1 for method in cache.method.values() if method == "highlighted-frame")}
