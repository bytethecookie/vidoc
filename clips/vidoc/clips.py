"""Clips mode: find the best short, self-contained moments in a video.

Transcript only (no OCR, no keyframe analysis) so it is fast. A model is used when one
is configured; otherwise - or when every chunk of the model call fails - the picker
falls back to a deterministic heuristic over pauses in the transcript, and finally to
scene-change density when there is no speech at all.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import asdict, dataclass

from vidoc_core.providers import make_provider
from vidoc_core.transcribe import Segment, transcribe

DEFAULT_COUNT = 5
DEFAULT_MIN_LEN = 20.0
DEFAULT_MAX_LEN = 90.0
MIN_CHUNK_CHARS = 1500
CHUNK_OVERLAP = 0.15
PAUSE_SECONDS = 0.8

STAGES = ["transcribing", "finding_moments", "preparing_previews"]


@dataclass
class Clip:
    id: str
    start: float
    end: float
    title: str
    hook: str
    score: int
    reason: str
    source: str
    thumb: str | None = None

    def as_dict(self) -> dict:
        return asdict(self)


def timestamp(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    return f"{int(seconds // 60):02d}:{int(seconds % 60):02d}"


def normalize_params(params: dict | None) -> dict:
    params = dict(params or {})
    try:
        count = int(params.get("count", DEFAULT_COUNT))
    except (TypeError, ValueError):
        count = DEFAULT_COUNT
    count = max(1, min(15, count))
    try:
        min_len = float(params.get("min_len", DEFAULT_MIN_LEN))
    except (TypeError, ValueError):
        min_len = DEFAULT_MIN_LEN
    try:
        max_len = float(params.get("max_len", DEFAULT_MAX_LEN))
    except (TypeError, ValueError):
        max_len = DEFAULT_MAX_LEN
    if min_len <= 0:
        min_len = DEFAULT_MIN_LEN
    if max_len <= 0:
        max_len = DEFAULT_MAX_LEN
    if max_len < min_len:
        min_len, max_len = max_len, min_len
    min_len = max(1.0, min_len)
    max_len = max(min_len, min(max_len, 600.0))
    return {
        "count": count,
        "min_len": min_len,
        "max_len": max_len,
        "brief": str(params.get("brief") or "").strip(),
    }


def chunk_chars(settings) -> int:
    value = getattr(settings, "clip_chunk_chars", 6000)
    try:
        value = int(value)
    except (TypeError, ValueError):
        value = 6000
    return max(MIN_CHUNK_CHARS, value)


def chunk_transcript(segments: list[Segment], limit: int = 6000, overlap: float = CHUNK_OVERLAP) -> list[list[Segment]]:
    """Split a transcript into overlapping chunks that break on segment boundaries."""
    limit = max(MIN_CHUNK_CHARS, int(limit))
    overlap = min(0.4, max(0.05, float(overlap)))
    total = sum(len(s.text) + 1 for s in segments)
    if total <= limit:
        return [list(segments)]
    chunks: list[list[Segment]] = []
    index = 0
    guard = 0
    while index < len(segments) and guard < len(segments) * 2 + 2:
        guard += 1
        end = index
        size = 0
        while end < len(segments) and size < limit:
            size += len(segments[end].text) + 1
            end += 1
        chunks.append(segments[index:end])
        # walk back so the next chunk repeats ~overlap of this one
        back = end
        chars = 0
        while back > index and chars < limit * overlap:
            chars += len(segments[back - 1].text) + 1
            back -= 1
        if back >= end:
            back = end
        index = back
    return chunks


def transcript_text(chunks: list[list[Segment]]) -> str:
    return "\n".join(f"[{timestamp(segment.start)}] {segment.text}" for segment in chunks)


def build_prompt(segments: list[Segment], params: dict, duration: float) -> str:
    return (
        "You are finding short clips to post on social media from one longer video.\n"
        f"Video length: {timestamp(duration)} ({duration:.0f} seconds).\n"
        f"Give up to {params['count']} clips, each between {params['min_len']:.0f} and "
        f"{params['max_len']:.0f} seconds long.\n"
        f"What the viewer wants: {params['brief'] or 'the most self-contained, watchable moments'}\n\n"
        "Rules:\n"
        "- each clip must make sense on its own, without the part before it\n"
        "- start at the beginning of a thought and end at a natural finish\n"
        "- never cut in the middle of a sentence\n"
        "- prefer a strong hook in the first sentence\n"
        "- times are seconds from the start of the video\n\n"
        "Transcript lines are [mm:ss] the time that line starts:\n"
        f"{transcript_text(segments)}\n\n"
        "Answer with ONLY a JSON array, no prose, no code fence:\n"
        '[{"start": 12.5, "end": 58.0, "title": "short title", "hook": "first line said", '
        '"score": 82, "reason": "why this works as a standalone post"}]'
    )


def _balanced(text: str, opener: str, closer: str) -> str | None:
    depth = 0
    start = -1
    for index, character in enumerate(text):
        if character == opener:
            if depth == 0:
                start = index
            depth += 1
        elif character == closer and depth:
            depth -= 1
            if depth == 0 and start >= 0:
                return text[start:index + 1]
    return text[start:] if start >= 0 else None


def extract_json(text: str):
    """Pull a JSON array/object out of messy model output (fences, prose, truncation)."""
    if not text:
        return None
    candidates = re.findall(r"```(?:json|JSON)?\s*(.*?)```", text, re.S) + [text]
    for candidate in candidates:
        positions = [position for position in (candidate.find("["), candidate.find("{")) if position >= 0]
        if not positions:
            continue
        first = min(positions)
        if candidate[first] == "[":
            start = first
            end = candidate.rfind("]")
            piece = candidate[start:end + 1] if end > start else candidate[start:]
            for attempt in (piece, re.sub(r",\s*([\]}])", r"\1", piece)):
                try:
                    return json.loads(attempt)
                except Exception:
                    continue
            # truncated array: salvage every complete object we can find
            salvaged = []
            for match in re.findall(r"\{[^{}]*\}", piece, re.S):
                try:
                    salvaged.append(json.loads(match))
                except Exception:
                    continue
            tail = re.search(r"\{[^{}]*$", piece, re.S)  # cut off mid-object: close it and try
            if tail:
                try:
                    salvaged.append(json.loads(tail.group(0) + "}"))
                except Exception:
                    pass
            if salvaged:
                return salvaged
            continue
        piece = _balanced(candidate, "{", "}") or candidate[first:]
        for attempt in (piece, re.sub(r",\s*([\]}])", r"\1", piece)):
            try:
                data = json.loads(attempt)
            except Exception:
                continue
            if isinstance(data, dict) and any(isinstance(data.get(key), list)
                                             for key in ("clips", "moments", "items", "results")):
                return data
            if isinstance(data, dict) and any(key in data for key in ("start", "begin", "from")):
                return [data]  # a single object where an array was expected
            return data
    return None


def _number(value):
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        value = value.strip()
        if re.fullmatch(r"\d+([.,]\d+)?", value):
            return float(value.replace(",", "."))
        match = re.fullmatch(r"(\d+):(\d+)(?:[.,](\d+))?", value)
        if match:
            minutes, seconds, fraction = match.groups()
            return int(minutes) * 60 + int(seconds) + (int(fraction) / 10 if fraction else 0)
    return None


def coerce_clips(data) -> list[dict]:
    if data is None:
        return []
    if isinstance(data, dict):
        for key in ("clips", "moments", "items", "results"):
            if isinstance(data.get(key), list):
                data = data[key]
                break
    if not isinstance(data, list):
        return []
    out = []
    for item in data:
        if not isinstance(item, dict):
            continue
        start = _number(item.get("start", item.get("begin", item.get("from"))) if item else None)
        end = _number(item.get("end", item.get("stop", item.get("to"))) if item else None)
        if start is None or end is None or end <= start:
            continue
        try:
            score = int(float(item.get("score", 50)))
        except (TypeError, ValueError):
            score = 50
        out.append({
            "start": start,
            "end": end,
            "title": str(item.get("title") or item.get("hook") or "").strip()[:120],
            "hook": str(item.get("hook") or item.get("title") or "").strip()[:200],
            "score": max(0, min(100, score)),
            "reason": str(item.get("reason") or item.get("why") or "").strip()[:300],
        })
    return out


def snap_pair(start: float, end: float, segments: list[Segment], duration: float, params: dict):
    """Clamp a pair of times to the video, then snap to transcript boundaries and fit min/max."""
    start = max(0.0, min(float(duration), float(start)))
    end = max(start, min(float(duration), float(end)))
    if not segments:
        if end - start < params["min_len"]:
            end = min(float(duration), start + params["min_len"])
        if end - start > params["max_len"]:
            end = start + params["max_len"]
        return (start, end) if end - start >= min(params["min_len"], float(duration)) else None

    starts = [s.start for s in segments]
    ends = [s.end for s in segments]
    start = min(starts, key=lambda value: abs(value - start))
    end = min(ends, key=lambda value: abs(value - end))
    if end < start:
        end = start

    if end - start < params["min_len"]:
        forward = [value for value in ends if value >= start + params["min_len"]]
        if forward:
            end = min(forward)
        else:
            backward = [value for value in starts if value <= end - params["min_len"]]
            if backward:
                start = max(backward)
                end = max(end, start + params["min_len"])
    if end - start < params["min_len"]:
        return None

    if end - start > params["max_len"]:
        inside = [value for value in ends if start < value <= start + params["max_len"]]
        end = max(inside) if inside else start + params["max_len"]
        end = min(end, float(duration))
    if end - start < params["min_len"]:
        return None
    return round(start, 2), round(end, 2)


def dedupe(clips: list[Clip], count: int) -> list[Clip]:
    """Keep the highest scoring clip when two overlap by more than half of the shorter one."""
    ranked = sorted(clips, key=lambda clip: (-clip.score, clip.start, clip.end))
    kept: list[Clip] = []
    for clip in ranked:
        clash = False
        for other in kept:
            overlap = max(0.0, min(clip.end, other.end) - max(clip.start, other.start))
            smaller = min(clip.end - clip.start, other.end - other.start)
            if smaller > 0 and overlap > 0.5 * smaller:
                clash = True
                break
        if not clash:
            kept.append(clip)
    kept = kept[:count]
    return sorted(kept, key=lambda clip: clip.start)


def relax_minimum_length(params, duration):
    """A video shorter than the requested minimum still gets picks: shrink the range."""
    if duration and params["min_len"] > duration:
        params["min_len"] = max(1.0, duration * 0.6)
        params["max_len"] = max(params["max_len"], params["min_len"])
        return f"this video is only {timestamp(duration)} long, so the minimum clip length was lowered to {params['min_len']:.0f}s"
    return None


def find_clips(segments: list[Segment], duration: float, settings, params: dict | None = None):
    """Return (clips, warnings). Never raises for a bad model answer."""
    params = normalize_params(params)
    warnings: list[str] = []
    relaxed = relax_minimum_length(params, duration)
    if relaxed:
        warnings.append(relaxed)
    provider = make_provider(settings)

    candidates: list[dict] = []
    if provider.name == "stub":
        warnings.append("no model connected - these picks come from pauses in the transcript")
    else:
        chunks = chunk_transcript(segments, chunk_chars(settings))
        if not chunks:
            warnings.append("the transcript is empty")
        for number, chunk in enumerate(chunks, start=1):
            if not chunk:
                continue
            prompt = build_prompt(chunk, params, duration)
            items: list[dict] = []
            for attempt in (1, 2):
                # AuthExpired / provider errors propagate so the caller can offer a sign-in
                text = provider.generate(prompt if attempt == 1 else prompt + "\n\n"
                                        "Your last reply was not valid JSON. "
                                        "Reply with ONLY the JSON array.")
                items = coerce_clips(extract_json(text))
                if items:
                    break
                warnings.append(f"chunk {number}/{len(chunks)}: the model did not return usable JSON")
            candidates.extend(items)

    if not candidates:
        return [Clip(**clip, source="heuristic") for clip in heuristic_clips(segments, duration, params)], warnings

    clips: list[Clip] = []
    for item in candidates:
        pair = snap_pair(item["start"], item["end"], segments, duration, params)
        if pair is None:
            warnings.append(f"dropped a pick at {timestamp(item['start'])} that did not fit the length range")
            continue
        clips.append(Clip(id="", start=pair[0], end=pair[1], title=item["title"] or timestamp(pair[0]),
                         hook=item["hook"] or "", score=item["score"], reason=item["reason"], source="llm"))
    if not clips:
        warnings.append("no pick survived the length rules - falling back to pauses in the transcript")
        clips = [Clip(**clip, source="heuristic") for clip in heuristic_clips(segments, duration, params)]

    clips = dedupe(clips, params["count"])
    for index, clip in enumerate(clips, start=1):
        clip.id = f"c{index}"
    return clips, warnings


def sentence_spans(segments):
    """Whisper merges the pauses between sentences into one segment, so split each
    segment into sentences and spread the timestamps over them by word count."""
    spans = []
    for segment in segments:
        text = segment.text.strip()
        if not text:
            continue
        parts = [part.strip() for part in re.split(r"(?<=[.!?])\s+", text) if part.strip()] or [text]
        words = [len(part.split()) for part in parts]
        total = sum(words) or 1
        elapsed = 0.0
        for part, count in zip(parts, words):
            share = (segment.end - segment.start) * count / total
            spans.append((round(segment.start + elapsed, 2), round(segment.start + elapsed + share, 2), part))
            elapsed += share
    return spans


def _overlap_ratio(a, b):
    overlap = max(0.0, min(a[1], b[1]) - max(a[0], b[0]))
    smaller = min(a[1] - a[0], b[1] - b[0])
    return overlap / smaller if smaller else 1.0


def clip_title(text, limit=70):
    """A title that stops at the end of the first sentence (or clause if that is all that
    fits), never in the middle of a phrase."""
    sentence = re.split(r"(?<=[.!?])\s+", text.strip())[0].strip()
    if len(sentence) <= limit:
        return sentence.rstrip(".!?") or ""
    cut = sentence[:limit].rstrip(" ,;:")
    clause = cut.rfind(",")
    if clause >= 25:
        cut = cut[:clause]
    return cut.rstrip(" ,;:") + "…"


def heuristic_clips(segments, duration, params):
    """Slide windows over the sentences: start at the beginning of a thought, finish on
    a complete sentence, score by how densely the window speaks. Used with no model at
    all, or when the model returned nothing usable."""
    spans = sentence_spans(segments)
    if not spans:
        return []
    target = (params["min_len"] + params["max_len"]) / 2.0
    brief_words = [word.lower() for word in re.findall(r"[A-Za-z]+", params.get("brief", "")) if len(word) > 3]
    candidates = []
    for end in range(len(spans)):
        for start in range(end, -1, -1):
            span = spans[end][1] - spans[start][0]
            if span > params["max_len"]:
                break
            if span < params["min_len"]:
                continue
            inside = spans[start:end + 1]
            text = " ".join(part for _, _, part in inside)
            words = len(text.split())
            silence = sum(max(0.0, inside[k + 1][0] - inside[k][1]) for k in range(len(inside) - 1))
            gaps = [gap for gap in (spans[k + 1][0] - spans[k][1] for k in range(start, end)) if gap >= PAUSE_SECONDS]
            talking = max(1.0, span - silence)
            density = words / talking
            score = 35
            score += min(25, density * 8)                    # dense speech is usually the good part
            score += 8 if start == 0 or gaps else 0          # starts right after a pause
            score += 8 if inside[-1][2].rstrip().endswith((".", "?", "!")) else 0
            score -= min(20, silence * 6)
            score -= min(12, abs(span - target) / 4.0)
            if brief_words:
                score += min(15, sum(1 for word in brief_words if word in text.lower()) * 5)
            first_sentence = re.split(r"(?<=[.!?])\s+", text.strip())[0].strip()
            candidates.append({
                "start": round(spans[start][0], 2), "end": round(spans[end][1], 2),
                "title": clip_title(text) or f"moment at {timestamp(spans[start][0])}",
                "hook": first_sentence[:120],
                "score": max(1, min(100, round(score))),
                "reason": f"{words} words in {span:.0f}s, ends on a complete sentence, {len(gaps)} pause inside",
            })
    kept = []
    for clip in sorted(candidates, key=lambda clip: (-clip["score"], clip["start"])):
        if any(_overlap_ratio((clip["start"], clip["end"]), (other["start"], other["end"])) > 0.5 for other in kept):
            continue
        kept.append(clip)
    kept = sorted(kept[:params["count"]], key=lambda clip: clip["start"])
    for index, clip in enumerate(kept, start=1):
        clip["id"] = f"c{index}"
    return kept


def scene_clips(video: str, duration: float, settings, params: dict, work: str) -> list[dict]:
    """No speech at all: lean on where the picture actually changes."""
    from vidoc_core.frame_extractor import extract_frames

    try:
        frames = extract_frames(video, os.path.join(work, "frames"),
                                 sample_fps=max(1.0, settings.sample_fps), max_frames=400)
    except Exception:
        return []
    changes = [frame.time for frame in frames]
    if len(changes) < 2:
        return []
    candidates: list[dict] = []
    for index, start in enumerate(changes):
        inside = [t for t in changes[index:] if t <= start + params["max_len"]]
        if not inside:
            continue
        end = inside[-1]
        if end - start < params["min_len"]:
            end = min(duration, start + params["min_len"])
        if end - start > params["max_len"]:
            end = start + params["max_len"]
        candidates.append({
            "start": round(start, 2), "end": round(end, 2),
            "title": f"Scene change at {timestamp(start)}",
            "hook": f"{len(inside)} visible changes in this stretch",
            "score": max(1, min(100, 30 + 10 * len(inside))),
            "reason": f"{len(inside)} scene changes between {timestamp(start)} and {timestamp(end)} - no speech found",
        })
    kept: list[dict] = []
    for clip in sorted(candidates, key=lambda c: (-c["score"], c["start"])):
        clash = any(max(0.0, min(clip["end"], other["end"]) - max(clip["start"], other["start"]))
                    > 0.5 * min(clip["end"] - clip["start"], other["end"] - other["start"]) for other in kept)
        if not clash:
            kept.append(clip)
    kept = sorted(kept[:params["count"]], key=lambda c: c["start"])
    for index, clip in enumerate(kept, start=1):
        clip["id"] = f"c{index}"
    return kept


def video_duration(video: str) -> float:
    proc = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                           "-of", "default=noprint_wrappers=1:nokey=1", video], capture_output=True, text=True)
    try:
        return max(0.0, float(proc.stdout.strip()))
    except (ValueError, AttributeError):
        return 0.0


def make_thumbnail(video: str, clip: Clip, out_dir: str) -> str | None:
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, f"{clip.id}.jpg")
    mid = max(0.0, (clip.start + clip.end) / 2.0)
    proc = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                           "-ss", f"{mid:.2f}", "-i", video, "-frames:v", "1",
                           "-vf", "scale=480:-2", path], capture_output=True, text=True)
    if proc.returncode != 0 or not os.path.exists(path):
        return None
    return path


def load_transcript(path: str):
    try:
        with open(path) as handle:
            data = json.load(handle)
    except Exception:
        return None
    segments = [Segment(float(s["start"]), float(s["end"]), s["text"], s.get("words") or [])
                for s in data.get("segments", []) if s.get("text")]
    return segments, float(data.get("duration", 0.0))


def run_clips(video: str, out_dir: str, settings, params: dict | None = None, progress_cb=None) -> dict:
    os.makedirs(out_dir, exist_ok=True)
    work = os.path.join(out_dir, "work")
    os.makedirs(work, exist_ok=True)
    transcript_path = os.path.join(work, "transcript.json")

    def progress(stage: str, percent: int) -> None:
        if progress_cb:
            progress_cb(stage, percent)

    progress("transcribing", 5)
    cached = load_transcript(transcript_path)
    reused = cached is not None
    if cached:
        segments, duration = cached
        if not duration:
            duration = video_duration(video)
    else:
        duration = video_duration(video)
        segments = transcribe(video, settings)
        with open(transcript_path, "w") as handle:
            json.dump({"duration": duration,
                       "segments": [{"start": s.start, "end": s.end, "text": s.text,
                                     "words": getattr(s, "words", [])} for s in segments]},
                      handle)

    progress("finding_moments", 40)
    params = normalize_params(params)
    warnings = []
    relaxed = relax_minimum_length(params, duration)
    if relaxed:
        warnings.append(relaxed)
    if not segments:
        warnings.append(f"no speech found in this video - picks come from scene changes ({timestamp(duration)})")
        candidates = scene_clips(video, duration, settings, params, work)
        clips = [Clip(**clip, source="heuristic") for clip in candidates]
        for index, clip in enumerate(clips, start=1):
            clip.id = f"c{index}"
        if not clips:
            return {"clips": [], "segments": 0, "duration": duration, "params": params,
                    "reused_transcript": reused, "no_speech": True,
                    "warnings": ["no speech and no scene changes found - the video looks blank"]}
    else:
        found, extra = find_clips(segments, duration, settings, params)
        clips = found
        warnings.extend(extra)

    progress("preparing_previews", 80)
    thumb_dir = os.path.join(out_dir, "clips", "thumbs")
    for clip in clips:
        path = make_thumbnail(video, clip, thumb_dir)
        clip.thumb = os.path.relpath(path, out_dir) if path else None
    progress("done", 100)
    return {"clips": [clip.as_dict() for clip in clips], "warnings": warnings,
            "segments": len(segments), "duration": duration, "params": params,
            "reused_transcript": reused, "no_speech": False}
