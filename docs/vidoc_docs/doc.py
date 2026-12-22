from __future__ import annotations

import json
import os
import re

DOC_TYPES = {
    "quickstart": "A short getting-started guide: prerequisites, numbered steps, one screenshot per step.",
    "tutorial": "A step-by-step walkthrough following the order shown in the video, with why each step matters.",
    "runbook": "An operational procedure: purpose, when to use it, exact steps, verification, rollback notes.",
    "reference": "A reference page describing every screen, control and option that appears in the video.",
    "faq": "Question/answer pairs derived from what the video demonstrates.",
    "changelog": "Release-notes style: what changed, shown in the video, as bullets with screenshots.",
}

CROP_TOKEN = re.compile(r"!\[([^\]]*)\]\(crop:([^)]+)\)")


def _similar(a, b) -> bool:
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    if ix2 <= ix1 or iy2 <= iy1:
        return False
    inter = (ix2 - ix1) * (iy2 - iy1)
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return union > 0 and inter / union > 0.6


def group_frames_by_transcript(frames, segments) -> list[dict]:
    """Group adjacent keyframes that share the same narration, so each step is one sentence
    of the transcript and one representative screen. This is the Whisper does the selection part."""
    if not segments:
        return [{"frames": [frame], "text": "", "time": frame.time} for frame in frames]

    covering: dict[int, tuple[int, ...]] = {}
    for frame in frames:
        hits = tuple(i for i, seg in enumerate(segments)
                     if seg.start <= frame.time <= seg.end + 0.5)
        covering[frame.index] = hits

    groups: list[dict] = []
    for frame in frames:
        hits = covering[frame.index]
        if groups and groups[-1]["key"] == hits:
            groups[-1]["frames"].append(frame)
        else:
            groups.append({"key": hits, "frames": [frame],
                           "time": frame.time,
                           "text": " ".join(segments[i].text for i in hits)})
    merged_groups: list[dict] = []
    for group in groups:
        if not group["text"] and merged_groups and group["time"] - merged_groups[-1]["time"] < 3.0:
            merged_groups[-1]["frames"] += group["frames"]
        elif group["text"]:
            merged_groups.append(group)
    return merged_groups or groups


def build_payload(video: str, title: str, doc_type: str, frames, segments, regions) -> dict:
    by_frame: dict[int, list] = {}
    for region in regions:
        by_frame.setdefault(region.frame_index, []).append(region)

    steps = []
    for group in group_frames_by_transcript(frames, segments):
        representative = group["frames"][-1]
        merged: list = []
        for frame in group["frames"]:
            for region in by_frame.get(frame.index, []):
                if not any(_similar(region.box, existing.box) for existing in merged):
                    merged.append(region)
        steps.append({
            "number": len(steps) + 1,
            "time": round(group["time"], 2),
            "narration": group["text"],
            "frame": representative.index,
            "regions": [
                {"id": r.id, "box": list(r.box), "text": r.text[:160]}
                for r in merged[:12]
            ],
        })
    return {"video": video, "title": title, "doc_type": doc_type, "steps": steps}


def build_prompt(payload: dict, vision: bool = False, style: str = "") -> str:
    rules = (
        "Write the documentation as Markdown. For every screenshot you need, emit "
        "![caption](crop:<region-id>) using only region ids from the list. Never invent coordinates."
    )
    if style:
        rules += f" Style the document like this: {style}"
    if vision:
        rules += (
            " Grid-stamped frames use column letters A-J and row numbers 1-10; you may also write "
            "![caption](crop:F<frame>:<cellA><rowA>:<cellB><rowB>) to describe a new area."
        )
    return (
        f"{DOC_TYPES.get(payload['doc_type'], DOC_TYPES['quickstart'])}\n\n"
        f"{rules}\n\nInput:\n{json.dumps(payload, indent=2)}\n\n"
        f"Output a Markdown document titled {payload['title']!r}. Steps: 1-8 max, "
        "each with one or two crops. Return only Markdown."
    )


def grid_images(frames, out_dir: str, limit: int = 12) -> list[str]:
    from .grid import stamp_grid
    return [stamp_grid(frame, os.path.join(out_dir, f"grid_{frame.index}.png"))
            for frame in frames[:limit]]


def tokens(markdown: str) -> list[tuple[str, str]]:
    return [(caption, token) for caption, token in CROP_TOKEN.findall(markdown)]


def replace_tokens(markdown: str, resolved: dict[str, str]) -> str:
    def sub(match):
        caption, token = match.group(1), match.group(2)
        path = resolved.get(token)
        if path is None:
            return ""
        return f"![{caption or 'screenshot'}]({path})"
    return CROP_TOKEN.sub(sub, markdown)


def stub_markdown(payload: dict) -> str:
    lines = [f"# {payload['title']}", ""]
    for step in payload["steps"]:
        heading = step["narration"][:80] or f"Screen at {step['time']}s"
        lines.append(f"## Step {step['number']}: {heading}")
        for region in step["regions"][:2]:
            lines.append(f"![{region['text'][:40] or region['id']}](crop:{region['id']})")
        lines.append("")
    return "\n".join(lines)
