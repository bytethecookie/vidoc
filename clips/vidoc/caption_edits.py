"""Caption corrections the user makes before export.

The Whisper transcript is never rewritten. Every fix lives in `work/caption_edits.json` as
a list of *records*, each one anchored to a span of **source** time:

    {"start": 10.0, "end": 12.5,
     "words": [{"text": "Zanzibar", "start": 10.0, "end": 12.5}],
     "deleted": false}

A record replaces every transcript word that starts inside [start, end) with its own words.
Because the times are source times, an edit survives a trim, a refind, a re-export and a
change of caption style; `clips/vidoc/captions.py applies it before grouping, so the burned-in
captions, the .srt sidecar and the previews all show the corrected text.

Line ids in the API are the centisecond span of the line, e.g. `l1000-1250` for 10.00-12.50s.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime

from . import captions

LINE_LIMIT = 300
CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]+")
WORD_CORE = re.compile(r"[A-Za-z0-9'\u00c0-\u017f-]+")


def edits_path(job_dir: str) -> str:
    return os.path.join(job_dir, "work", "caption_edits.json")


def sanitise(text) -> str:
    """Strip control characters, collapse whitespace and cap the length of one line."""
    text = CONTROL.sub(" ", str(text if text is not None else ""))
    text = re.sub(r"\s+", " ", text).strip()
    return text[:LINE_LIMIT]


def core_of(token: str) -> str:
    return "".join(WORD_CORE.findall(str(token or "")))


def line_id(index: int) -> str:
    """A line's id is its position in the caption grouping of this clip: `l3`."""
    return f"l{int(index)}"


def parse_line_id(value):
    match = re.fullmatch(r"l(\d+)", str(value or "").strip().lower())
    if not match:
        raise ValueError(f"unknown caption line id: {value!r}")
    return int(match.group(1))


def load_edits(job_dir: str) -> dict:
    try:
        with open(edits_path(job_dir), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    records = data.get("records")
    if not isinstance(records, list):
        records = []
    try:
        version = int(data.get("version", 0))
    except (TypeError, ValueError):
        version = 0
    return {"version": version, "records": [record for record in records if isinstance(record, dict)]}


def save_edits(job_dir: str, data: dict) -> dict:
    records = sorted((record for record in data.get("records", []) if isinstance(record, dict)),
                     key=lambda record: (float(record.get("start", 0.0)), float(record.get("end", 0.0))))
    edited = {"version": int(data.get("version", 0)) + 1,
              "updated": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
              "records": records}
    os.makedirs(os.path.dirname(edits_path(job_dir)), exist_ok=True)
    with open(edits_path(job_dir), "w", encoding="utf-8") as handle:
        json.dump(edited, handle, indent=2)
    return edited


def records_touching(records, start: float, end: float) -> list[dict]:
    """Records whose span overlaps [start, end). Lines that merely touch at a boundary do not."""
    return [record for record in records
            if float(record.get("start", 0.0)) < end - 1e-6 and float(record.get("end", 0.0)) > start + 1e-6]


def covers(word_start: float, word_end: float, records) -> bool:
    # is this transcript word already replaced by an edit record?
    return any(float(record.get("end", 0.0)) > word_start + 1e-6 and float(record.get("start", 0.0)) < word_end - 1e-6
               for record in records)


def make_record(segments, start: float, end: float, text, deleted: bool = False) -> dict:
    """Build one edit record for a caption line.

    Same number of words -> the new words take the old word timings one for one. A different
    number -> they are spread over the line's original span in proportion to their character
    count, never shorter than 0.12 s.
    """
    tokens = sanitise(text).split()
    original = captions.clip_words(segments, start, end)
    if deleted or not tokens:
        return {"start": start, "end": end, "words": [], "deleted": True}
    if len(tokens) == len(original):
        words = [{"text": token, "start": word_start, "end": word_end}
                 for token, (word_start, word_end, _) in zip(tokens, original)]
    else:
        words = [{"text": token, "start": word_start, "end": word_end}
                 for token, (word_start, word_end, _) in zip(tokens, captions.spread_words(start, end, tokens))]
    return {"start": start, "end": end, "words": words, "deleted": False}


def grouped_lines(segments, start: float, end: float, style: str, width: int, height: int) -> list[dict]:
    """The caption lines of a clip as the burn-in groups them, before any edits."""
    grouping = "clean" if style in ("none", "") else style
    lines = []
    for caption in captions.build_captions(segments, start, end, width, height, grouping):
        for line in caption.line_words:
            clip_start, clip_end = min(word[0] for word in line), max(word[1] for word in line)
            lines.append({"id": line_id(len(lines)),
                         "start": clip_start, "end": clip_end,
                         "source_start": clip_start + start,
                         "source_end": clip_end + start,
                         "original": " ".join(word[2] for word in line)})
    return lines


def editor_lines(segments, records, start: float, end: float, style: str,
                 width: int, height: int) -> list[dict]:
    """Caption lines for a clip, each with the text it currently shows.

    The grouping comes from the untouched transcript so a deleted line keeps a row the user
    can restore, and the ids stay stable while the user is typing.
    """
    edited_words = captions.clip_words(captions.apply_edits(segments, records), start, end)
    lines = []
    for line in grouped_lines(segments, start, end, style, width, height):
        text = " ".join(word for word_start, _, word in edited_words
                        if line["source_start"] - 1e-6 <= word_start < line["source_end"] - 1e-6)
        lines.append({**line,
                      "text": text,
                      "edited": bool(records_touching(records, line["source_start"], line["source_end"])),
                      "deleted": not text})
    return lines


def save_lines(job_dir: str, segments, clip_start: float, clip_end: float, style: str,
               width: int, height: int, lines) -> dict:
    """Apply one or more line edits, write them, and return the resulting lines."""
    data = load_edits(job_dir)
    records = list(data["records"])
    known = {line["id"]: line for line in grouped_lines(segments, clip_start, clip_end, style, width, height)}
    for line in lines:
        if not isinstance(line, dict):
            raise ValueError("each line must be an object with an id")
        index = parse_line_id(line.get("id"))
        known_line = known.get(line_id(index))
        if known_line is None:
            raise ValueError(f"no caption line {line.get('id')!r} in this clip")
        record = make_record(segments, known_line["source_start"], known_line["source_end"],
                            line.get("text", ""), bool(line.get("deleted")))
        records = [kept for kept in records if not records_touching([kept],
                    known_line["source_start"], known_line["source_end"])] + [record]
    saved = save_edits(job_dir, {"version": data["version"], "records": records})
    return {"version": saved["version"],
            "lines": editor_lines(segments, saved["records"], clip_start, clip_end, style, width, height)}


def replace_everywhere(segments, records, find: str, replace: str) -> int:
    """Whole-word, case-insensitive find/replace over the whole job transcript."""
    target = core_of(find)
    if not target:
        raise ValueError("find needs at least one letter or number")
    replacement = sanitise(replace)

    def render(token: str) -> str:
        core = core_of(token)
        if not replacement:
            return ""                    # deleting the word takes the punctuation with it
        position = token.find(core) if core else 0
        leading, trailing = token[:position], token[position + len(core):]
        new = replacement
        if new and core[:1].isupper():
            new = new[0].upper() + new[1:]
        return leading + new + trailing

    replaced = 0
    for record in records:
        if record.get("deleted"):
            continue
        for word in record.get("words") or []:
            if core_of(word.get("text", "")).lower() == target.lower():
                word["text"] = render(str(word.get("text", "")))
                replaced += 1
    for segment in segments or []:
        for word_start, word_end, word in captions.segment_words(segment):
            if covers(word_start, word_end, records):
                continue
            if core_of(word).lower() == target.lower():
                new_word = render(word)
                records.append({"start": round(word_start, 3), "end": round(word_end, 3),
                                "words": [{"text": new_word, "start": round(word_start, 3),
                                          "end": round(word_end, 3)}] if new_word else [],
                                "deleted": not new_word})
                replaced += 1
    return replaced


def reset_records(records, clip_start=None, clip_end=None):
    """Drop every record, or only the ones inside a clip's range."""
    if clip_start is None or clip_end is None:
        return [], len(records)
    kept = [record for record in records if not records_touching([record], float(clip_start), float(clip_end))]
    return kept, len(records) - len(kept)
