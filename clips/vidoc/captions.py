"""Word-timed captions burned into exported clips.

Everything here is pure Python: it turns a Whisper transcript into a list of `Caption`
objects for a clip range, then serialises them to ASS (for the ffmpeg `ass` filter, which
the image already has through libass) or to SRT. Nothing is fetched from the network and
the caption font (Montserrat ExtraBold, SIL OFL) is vendored in static/fonts, so the page and
libass draw with the same file; scripts it does not cover fall back to the image's DejaVu.

Layout is computed from the OUTPUT frame size (PlayResX/PlayResY = the export width and
height), never from the source, so the same code will place captions correctly once clips
are reframed for portrait feeds.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from vidoc_core.transcribe import Segment

STYLES = ("none", "clean", "pop", "box", "minimal")
STYLE_LABELS = {"none": "None", "clean": "Clean", "pop": "Pop", "box": "Box", "minimal": "Minimal"}
POSITIONS = ("auto", "top", "middle", "bottom")
POSITION_LABELS = {"auto": "Auto", "top": "Top", "middle": "Middle", "bottom": "Bottom"}
OFFSET_LIMIT = 40          # percent of the frame height the fine-tune slider can add

DEFAULT_ACCENT = "#ffd43b"
FONT = "Montserrat ExtraBold"
FALLBACK_FONT = "DejaVu Sans"

MIN_ON_SCREEN = 0.35          # a caption never disappears faster than this
MIN_WORD_SECONDS = 0.12       # an edited word is never timed shorter than this
MIN_GAP = 0.08               # gaps shorter than this are closed by extending the previous caption
PORTRAIT_RATIO = 1.5         # height/width at which we treat the frame as a vertical feed
PORTRAIT_BOTTOM = 0.22       # bottom 22% of a portrait frame is reserved for platform UI
PORTRAIT_TOP = 0.10
LANDSCAPE_BOTTOM = 0.08
LANDSCAPE_TOP = 0.06
MAX_CHARS_PER_LINE = 90

END_OF_CLAUSE = (".", "!", "?", "…", ",", ";", ":", ")", "]", "}")

# font size as a fraction of the smaller frame dimension, and the largest phrase per caption
FONT_FACTOR = {"clean": 0.066, "pop": 0.098, "box": 0.058, "minimal": 0.050}
# average glyph width per unit of ASS font size, measured on Montserrat ExtraBold with
# some room to spare (pop is set in capitals, which are wider)
GLYPH_WIDTH = {"pop": 0.60}
DEFAULT_GLYPH_WIDTH = 0.51
MAX_FONT_SIZE = 160
LOOK_VERSION = 2            # raise when the drawing changes, so cached previews are redrawn
MAX_WORDS = {"pop": 3, "clean": 8, "box": 6, "minimal": 6}
MAX_LINES = {"pop": 1, "clean": 2, "box": 2, "minimal": 2}


@dataclass
class Caption:
    """One on-screen caption. Times are seconds relative to the start of the clip."""
    start: float
    end: float
    lines: tuple[str, ...] = ()
    words: tuple[tuple[float, float, str], ...] = ()
    # the words that make up each line, so the editor can address one line at a time
    line_words: tuple[tuple[tuple[float, float, str], ...], ...] = ()

    def text(self) -> str:
        return "\n".join(self.lines)

    def as_dict(self) -> dict:
        return {"start": self.start, "end": self.end, "lines": list(self.lines),
               "words": [list(word) for word in self.words],
               "line_words": [[list(word) for word in line] for line in self.line_words]}


def font_size(style: str, width: int, height: int) -> int:
    """ASS font sizes are in PlayRes units, so a fraction of the smaller side scales with the frame."""
    factor = FONT_FACTOR.get(style, 0.05)
    return int(max(14, min(int(min(width, height) * factor), MAX_FONT_SIZE)))


def max_chars_per_line(width: int, height: int, style: str) -> int:
    """Roughly how many caption characters fit across the frame."""
    size = font_size(style, width, height)
    return int(max(10, min(MAX_CHARS_PER_LINE, 0.94 * width / (size * GLYPH_WIDTH.get(style, DEFAULT_GLYPH_WIDTH)))))


def _token_words(text: str) -> list[str]:
    return re.findall(r"\S+", str(text or ""))


def _normalise_words(raw) -> list[tuple[float, float, str]]:
    out = []
    for item in raw or []:
        if isinstance(item, dict):
            start, end, word = item.get("start"), item.get("end"), item.get("word", item.get("text", ""))
        elif isinstance(item, (list, tuple)) and len(item) >= 3:
            start, end, word = item[0], item[1], item[2]
        else:
            start = getattr(item, "start", None)
            end = getattr(item, "end", None)
            word = getattr(item, "word", getattr(item, "text", ""))
        try:
            start, end = float(start), float(end)
        except (TypeError, ValueError):
            continue
        word = str(word).strip()
        if word:
            out.append((start, end, word))
    return out


def spread_words(start: float, end: float, words) -> list[tuple[float, float, str]]:
    """Time `words` over [start, end] in proportion to their character count, keeping at
    least MIN_WORD_SECONDS per word. Returns exact tiles of the span when the floor fits."""
    start, end = float(start), float(end)
    words = [str(word) for word in words or []]
    count = len(words)
    if not count:
        return []
    span = max(0.0, end - start)
    sizes = [max(1, len(word)) for word in words]
    total = sum(sizes) or count
    out, cursor = [], start
    if span >= MIN_WORD_SECONDS * count:
        # every word gets the 0.12s floor, the rest of the span is split by character count
        spare = span - MIN_WORD_SECONDS * count
        for index, word in enumerate(words):
            share = MIN_WORD_SECONDS + spare * sizes[index] / total
            out.append((round(cursor, 3), round(end if index == count - 1 else cursor + share, 3), word))
            cursor += share
    else:
        share = span / count if span > 0 else MIN_WORD_SECONDS
        for index, word in enumerate(words):
            # the last tile ends exactly where the line did, so the next line is untouched
            out.append((round(cursor, 3), round(end if index == count - 1 else cursor + share, 3), word))
            cursor += share
    return out


def record_words(record) -> list[tuple[float, float, str]]:
    """One edit record -> the words it replaces the transcript with, in source time."""
    if record.get("deleted"):
        return []
    start, end = float(record.get("start", 0.0)), float(record.get("end", 0.0))
    if end <= start:
        end = start + MIN_WORD_SECONDS
    raw = record.get("words")
    if raw is None:
        raw = [record["text"]] if str(record.get("text", "")).strip() else []
    words = []
    for item in raw:
        if isinstance(item, dict):
            text = str(item.get("text", ""))
            word_start = item.get("start")
            word_end = item.get("end")
        else:
            text, word_start, word_end = str(item), start, end
        text = re.sub(r"\s+", " ", text).strip()
        if not text:
            continue
        try:
            word_start, word_end = float(word_start), float(word_end)
        except (TypeError, ValueError):
            word_start, word_end = start, end
        words.append((word_start, max(word_start, word_end), text))
    if not words:
        return []
    if len(words) > 1 and all(word[0] == words[0][0] and word[1] == words[0][1] for word in words):
        return spread_words(start, end, [word[2] for word in words])
    return words


def apply_edits(segments, edits) -> list[Segment]:
    """Return new segments with the word-level overrides applied.

    `edits` is either the whole caption_edits.json dict or its `records` list. A record is
    {start, end, words: [{text, start, end}], deleted}: it replaces every transcript word
    whose start falls in [start, end). Times are source seconds, so a record keeps working
    after a trim, a refind or a re-export. The input segments are never mutated.
    """
    records = edits.get("records", []) if isinstance(edits, dict) else list(edits or [])
    records = sorted((record for record in records if isinstance(record, dict)),
                     key=lambda record: (float(record.get("start", 0.0)), float(record.get("end", 0.0))))
    if not records:
        return [Segment(segment.start, segment.end, segment.text, list(getattr(segment, "words", [])))
                for segment in segments or []]

    words = [(word_start, word_end, word, index)
             for index, segment in enumerate(segments or [])
             for word_start, word_end, word in segment_words(segment)]
    out: list[tuple[float, float, str, int]] = []
    cursor = 0
    for record in records:
        start, end = float(record.get("start", 0.0)), float(record.get("end", 0.0))
        if end <= start:
            end = start + MIN_WORD_SECONDS
        while cursor < len(words) and words[cursor][1] <= start:
            out.append(words[cursor])
            cursor += 1
        owner = words[cursor][3] if cursor < len(words) else 0
        while cursor < len(words) and words[cursor][0] < end:
            owner = words[cursor][3]
            cursor += 1
        for word_start, word_end, word in record_words(record):
            out.append((word_start, word_end, word, owner))
    while cursor < len(words):
        out.append(words[cursor])
        cursor += 1

    by_segment: dict[int, list[tuple[float, float, str]]] = {}
    for word_start, word_end, word, index in out:
        by_segment.setdefault(index, []).append((word_start, word_end, word))
    edited = []
    for index, segment in enumerate(segments or []):
        segment_words_out = by_segment.get(index)
        if not segment_words_out:
            continue
        edited.append(Segment(float(getattr(segment, "start", 0.0)), float(getattr(segment, "end", 0.0)),
                             " ".join(word for _, _, word in segment_words_out), segment_words_out))
    return edited


def distribute_words(segment) -> list[tuple[float, float, str]]:
    """No word timings (old transcript, whisper_model none, a model that does not return
    words): spread the segment's duration over its words in proportion to their length."""
    start, end = float(getattr(segment, "start", 0.0)), float(getattr(segment, "end", 0.0))
    if end < start:
        start, end = end, start
    tokens = _token_words(getattr(segment, "text", ""))
    if not tokens:
        return []
    total = sum(len(token) for token in tokens) or 1
    out, elapsed = [], 0.0
    for token in tokens:
        share = (end - start) * len(token) / total
        out.append((round(start + elapsed, 3), round(start + elapsed + share, 3), token))
        elapsed += share
    return out


def segment_words(segment) -> list[tuple[float, float, str]]:
    """Word timings for one transcript segment, falling back to a character-weighted spread."""
    words = _normalise_words(getattr(segment, "words", None) or [])
    if not words and isinstance(segment, dict):
        words = _normalise_words(segment.get("words") or [])
    if not words:
        return distribute_words(segment)
    return words


def clip_words(segments, start: float, end: float) -> list[tuple[float, float, str]]:
    """Every word spoken inside [start, end], shifted and clipped to that range.

    Times stay in source-video seconds here; build_captions rebases them to the clip.
    """
    start, end = float(start), float(end)
    if end <= start:
        return []
    out = []
    for segment in segments or []:
        for word_start, word_end, word in segment_words(segment):
            if word_end <= start or word_start >= end:
                continue
            out.append((max(start, word_start), min(end, max(word_start, word_end)), word))
    out.sort(key=lambda item: (item[0], item[1]))
    return out


def _ends_clause(word: str) -> bool:
    stripped = word.rstrip("\"')]}")
    return stripped.endswith(END_OF_CLAUSE)


def group_words(words, style: str, width: int, height: int) -> list[Caption]:
    """Split words into captions: break on punctuation, keep lines inside the frame width,
    at most MAX_LINES lines, and never more than MAX_WORDS words."""
    chars = max_chars_per_line(width, height, style)
    max_words = MAX_WORDS.get(style, 6)
    max_lines = MAX_LINES.get(style, 2)

    captions: list[Caption] = []
    group: list[tuple[float, float, str]] = []
    lines: list[str] = []
    line_words: list[tuple[tuple[float, float, str], ...]] = []
    line: list[tuple[float, float, str]] = []
    line_chars = 0

    def flush_line() -> None:
        nonlocal line, line_chars
        if line:
            lines.append(" ".join(word[2] for word in line))
            line_words.append(tuple(line))
            line = []
            line_chars = 0

    def flush() -> None:
        nonlocal group, lines, line_words, line, line_chars
        flush_line()
        if group:
            captions.append(Caption(group[0][0], group[-1][1], tuple(lines), tuple(group),
                                   tuple(line_words)))
        group, lines, line_words, line, line_chars = [], [], [], [], 0

    for word in words:
        word_start, word_end, text = word
        if line and line_chars + 1 + len(text) > chars:
            if len(lines) >= max_lines or len(group) >= max_words:
                flush()
            else:
                flush_line()
        line.append(word)
        line_chars += len(text) + 1
        group.append(word)
        if _ends_clause(text) or len(group) >= max_words:
            flush()
    flush()
    return captions


def tidy_captions(captions: list[Caption], start: float, end: float, style: str = "clean",
                  width: int = 1280, height: int = 720) -> list[Caption]:
    """Clip to the range, then make the timing watchable:

    * a caption that would flash for less than MIN_ON_SCREEN is merged into the previous
      one when the style's word/line budget allows it, otherwise it is stretched to fill
      the free time on either side of it;
    * gaps shorter than MIN_GAP are closed by extending the previous caption;
    * two captions never overlap.
    """
    start, end = float(start), float(end)
    max_words = MAX_WORDS.get(style, 6)
    max_lines = MAX_LINES.get(style, 2)
    chars = max_chars_per_line(width, height, style)

    out: list[Caption] = []
    for caption in captions:
        caption_start = min(max(caption.start, start), end)
        caption_end = min(max(caption.end, caption_start), end)
        if caption_end > caption_start:
            out.append(Caption(round(caption_start, 3), round(caption_end, 3),
                              list(caption.lines), list(caption.words), list(caption.line_words)))

    merged: list[Caption] = []
    for caption in out:
        if merged and caption.end - caption.start < MIN_ON_SCREEN:
            previous = merged[-1]
            words = list(previous.words) + list(caption.words)
            lines = list(previous.lines) + list(caption.lines)
            line_words = list(previous.line_words) + list(caption.line_words)
            if len(lines) == 2 and len(lines[0]) + 1 + len(lines[1]) <= chars:
                lines = [lines[0] + " " + lines[1]]
                line_words = [tuple(line_words[0]) + tuple(line_words[1])]
            if len(words) <= max_words and len(lines) <= max_lines:
                previous.end, previous.lines, previous.words, previous.line_words = caption.end, lines, words, line_words
                continue
        merged.append(caption)

    # tile the timeline: a caption that would flash for too long is stretched forward and
    # the ones after it start at its end, so nothing overlaps and nothing flickers
    previous_end = 0.0
    clip_length = end - start
    for index, caption in enumerate(merged):
        caption.start = round(max(caption.start, previous_end), 3)
        if caption.end - caption.start < MIN_ON_SCREEN:
            caption.end = round(caption.start + MIN_ON_SCREEN, 3)
        if caption.end > clip_length:
            caption.end = round(clip_length, 3)
            caption.start = round(min(caption.start, max(previous_end, caption.end - MIN_ON_SCREEN)), 3)
            short = MIN_ON_SCREEN - (caption.end - caption.start)
            if index and short > 0:
                # nothing left after it: borrow the time from the caption before, if it has any
                previous = merged[index - 1]
                spare = previous.end - previous.start - MIN_ON_SCREEN
                if spare > 0:
                    caption.start = round(caption.start - min(short, spare), 3)
                    previous.end = min(previous.end, caption.start)
        previous_end = caption.end

    for previous, current in zip(merged, merged[1:]):
        gap = current.start - previous.end
        if 0 <= gap < MIN_GAP:
            previous.end = round(current.start, 3)      # extend, so there is no flicker
        elif previous.end > current.start:
            previous.end = round(current.start, 3)      # never overlap
    return [caption for caption in merged if caption.end > caption.start]


def build_captions(segments, start: float, end: float, width: int, height: int,
                   style: str = "clean", edits=None) -> list[Caption]:
    """Captions for the range [start, end] of the source video, sized for a `width`x`height` output.

    `edits` is the caption_edits.json content (or its records list): word-level corrections in
    source time, applied here so the burned-in captions, the .srt and the previews all agree.
    """
    if style == "none" or not segments or width <= 0 or height <= 0:
        return []
    start, end = float(start), float(end)
    records = edits.get("records", []) if isinstance(edits, dict) else list(edits or [])
    if records:
        segments = apply_edits(segments, records)
    # rebase so 0 is the clip start - that is what the ass filter and the SRT file use
    words = [(word_start - start, word_end - start, word)
             for word_start, word_end, word in clip_words(segments, start, end)]
    if not words:
        return []
    grouped = group_words(words, style, width, height)
    return tidy_captions(grouped, 0.0, max(0.0, end - start), style, width, height)


def caption_position(width: int, height: int, style: str) -> tuple[int, int]:
    """(ASS alignment, MarginV in PlayRes units) for a frame of this size.

    Portrait feeds leave the bottom 22% and the top 10% free for platform chrome;
    landscape gets a plain 8% bottom margin. `pop` sits around 70% of the height.
    MarginV is measured from the bottom edge, so a bigger number lifts the text up.
    """
    portrait = height / width >= PORTRAIT_RATIO
    if style == "pop":
        margin = int(round(0.30 * height))
    elif style == "minimal":
        margin = int(round((0.25 if portrait else 0.10) * height))
    else:  # clean, box
        margin = int(round((PORTRAIT_BOTTOM if portrait else LANDSCAPE_BOTTOM) * height))
    if portrait:
        # never let a two-line caption creep into the top band either
        tallest = MAX_LINES.get(style, 2) * font_size(style, width, height) * 1.2
        margin = min(margin, int(round((1.0 - PORTRAIT_TOP) * height - tallest)))
    return 2, max(0, margin)


def block_height(size: int, lines: int) -> int:
    """How tall a rendered caption block is, in PlayRes units (measured with libass: the
    first line is ~0.65em and each extra line adds ~0.825em)."""
    return max(size, int(round(size * (0.65 + 0.825 * (max(1, int(lines)) - 1)))))


def caption_layout(width: int, height: int, style: str, position: str = "auto",
                   offset: int = 0, lines: int = 1):
    r"""(alignment, MarginV, anchor) for one caption block.

    `anchor` is None, or an (x, y) libass \pos override used for the middle position,
    where MarginV does not move the text. Positive offset moves the caption up.
    Alignment families: top 7/8/9, middle 4/5/6, bottom 1/2/3.
    """
    position = valid_position(position)
    offset = valid_offset(offset)
    if position == "auto":
        return caption_position(width, height, style) + (None,)
    portrait = height / width >= PORTRAIT_RATIO
    size = font_size(style, width, height)
    block = block_height(size, lines)
    shift = offset / 100.0 * height
    if position == "top":
        base = (PORTRAIT_TOP if portrait else LANDSCAPE_TOP) * height
        margin = int(round(min(max(base - shift, 0.0), max(0.0, height - block))))
        return 8, margin, None
    if position == "bottom":
        base = (PORTRAIT_BOTTOM if portrait else LANDSCAPE_BOTTOM) * height
        margin = int(round(min(max(base + shift, 0.0), max(0.0, height - block))))
        return 2, margin, None
    # middle: libass centres the block vertically and ignores MarginV, so place it with \pos
    centre_y = height / 2.0 - shift
    half = (block + 1) // 2      # whole pixels, so rounding cannot push it over the edge
    centre_y = min(max(centre_y, half), height - half)
    return 5, 0, (int(round(width / 2.0)), int(round(centre_y)))


def valid_position(value) -> str:
    position = str(value or "auto").strip().lower()
    if position not in POSITIONS:
        raise ValueError(f"unknown caption position '{value}' - use one of: {', '.join(POSITIONS)}")
    return position


def valid_offset(value) -> int:
    """The fine-tune slider is clamped to +-40 percent; anything unparseable is an error."""
    if value is None or str(value).strip() == "":
        return 0
    try:
        offset = float(str(value).strip())
    except (TypeError, ValueError):
        raise ValueError(f"caption offset must be a number between -40 and 40, got '{value}'")
    return max(-OFFSET_LIMIT, min(OFFSET_LIMIT, int(round(offset))))


def ass_hex(color: str, alpha: int = 0) -> str:
    """#rrggbb -> &HAaBbGgRr. ASS stores colours blue-first, and the alpha is inverted:
    00 is opaque, ff is invisible. Anything unparseable falls back to the default accent."""
    match = re.fullmatch(r"#?([0-9a-fA-F]{6})", str(color or "").strip())
    rgb = match.group(1) if match else DEFAULT_ACCENT.lstrip("#")
    red, green, blue = rgb[0:2], rgb[2:4], rgb[4:6]
    return f"&H{alpha:02X}{blue}{green}{red}".upper()


def escape_ass(text: str) -> str:
    """Escape the characters libass treats as control, keeping Unicode as it is."""
    out = []
    for character in str(text):
        if character == "\n" or character == "\r":
            out.append("\\N")
        elif character == "{":
            out.append("\\{")
        elif character == "}":
            out.append("\\}")
        elif character == "\\":
            out.append("\\\\")
        else:
            out.append(character)
    return "".join(out)


def _ass_time(seconds: float) -> str:
    centis = max(0, int(round(float(seconds) * 100)))
    hours, rest = divmod(centis, 360000)
    minutes, rest = divmod(rest, 6000)
    seconds_part, centis = divmod(rest, 100)
    return f"{hours}:{minutes:02d}:{seconds_part:02d}.{centis:02d}"


def _style_line(name, font, size, primary, secondary, outline, back, border_style,
                outline_width, shadow, alignment, margin_v) -> str:
    fields = [name, font, str(size), primary, secondary, outline, back,
              "1", "0", "0", "0", "100", "100", "0", "0",
              str(border_style), str(outline_width), str(shadow), str(alignment),
              "20", "20", str(margin_v), "UTF-8"]
    return "Style: " + ",".join(fields)


def caption_text(caption: Caption, style: str, accent: str = DEFAULT_ACCENT) -> str:
    if style == "pop":
        # only the word being spoken wears the accent; it keeps it until the next one starts.
        # \t times are milliseconds from the start of the caption.
        on, off = (f"\\1c&H{ass_hex(colour)[4:]}&" for colour in (accent, "#ffffff"))
        starts = [max(0, int(round((word[0] - caption.start) * 1000))) for word in caption.words]
        parts = []
        for index, (_, _, word) in enumerate(caption.words):
            tag = on if index == 0 else f"{off}\\t({starts[index]},{starts[index] + 1},{on})"
            if index + 1 < len(starts):
                tag += f"\\t({starts[index + 1]},{starts[index + 1] + 1},{off})"
            parts.append(f"{{{tag}}}{escape_ass(word).upper()}")
        return " ".join(parts) or escape_ass(" ".join(caption.lines)).upper()
    return "\\N".join(escape_ass(line) for line in caption.lines)


def to_ass(captions, width: int, height: int, style: str = "clean",
           accent: str = DEFAULT_ACCENT, font: str = FONT,
           position: str = "auto", offset: int = 0) -> str:
    """An ASS script whose PlayRes is the output frame, so every size/margin scales with it.

    `position` is auto/top/middle/bottom and `offset` nudges it by up to +-40% of the frame
    height; the margin is recomputed per dialogue so a two-line block never runs off-screen.
    """
    if style not in STYLES:
        raise ValueError(f"unknown caption style: {style}")
    position = valid_position(position)
    offset = valid_offset(offset)
    alignment, margin_v, _ = caption_layout(width, height, style, position, offset, 1)
    size = font_size(style, width, height)
    white = ass_hex("#ffffff")
    black = ass_hex("#0b1220")
    soft_black = ass_hex("#0b1220", alpha=0x55)   # soft shadow
    outline = max(1, round(size * {"pop": 0.085, "clean": 0.06, "box": 0.22}.get(style, 0.05), 1))

    if style == "clean":
        style_line = _style_line("Caption", font, size, white, white, black, soft_black,
                                 0, outline, 2, alignment, margin_v)
    elif style == "pop":
        style_line = _style_line("Caption", font, size, white, white, black, ass_hex("#000000", 0xFF),
                                 0, outline, 2, alignment, margin_v)
    elif style == "box":
        style_line = _style_line("Caption", font, size, white, white, black, ass_hex("#111827"),
                                 3, outline, 0, alignment, margin_v)
    else:  # minimal
        style_line = _style_line("Caption", font, size, white, white, black, ass_hex("#000000", 0xFF),
                                 0, outline, 1, alignment, margin_v)

    lines = [
        "[Script Info]",
        "Title: vidoc captions",
        "ScriptType: v4.00+",
        "WrapStyle: 0",
        f"ScaledResX: {int(width)}",
        f"ScaledResY: {int(height)}",
        f"PlayResX: {int(width)}",
        f"PlayResY: {int(height)}",
        "",
        # libass only reads a styles section under [V4+ Styles]; [Styles] is ignored
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        style_line,
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    for caption in captions:
        text = caption_text(caption, style, accent)
        if not text:
            continue
        _, dialogue_margin, anchor = caption_layout(width, height, style, position, offset,
                                                   len(caption.lines) or 1)
        if anchor:
            text = "{\\pos(%d,%d)}%s" % (anchor[0], anchor[1], text)
        lines.append(f"Dialogue: 0,{_ass_time(caption.start)},{_ass_time(caption.end)},Caption,"
                     f",0,0,{dialogue_margin},,{text}")
    return "\n".join(lines) + "\n"


def to_srt(captions) -> str:
    """SubRip sidecar: the same grouping, times relative to the clip start."""
    def stamp(seconds: float) -> str:
        centis = max(0, int(round(float(seconds) * 1000)))
        hours, rest = divmod(centis, 3600000)
        minutes, rest = divmod(rest, 60000)
        seconds_part, millis = divmod(rest, 1000)
        return f"{hours:02d}:{minutes:02d}:{seconds_part:02d}.{millis:03d}"

    blocks = []
    for index, caption in enumerate(captions, start=1):
        text = "\n".join(caption.lines) if caption.lines else " ".join(word for _, _, word in caption.words)
        blocks.append(f"{index}\n{stamp(caption.start)} --> {stamp(caption.end)}\n{text}\n")
    return "\n".join(blocks)


def valid_style(style) -> str:
    style = str(style or "none").strip().lower()
    if style not in STYLES:
        raise ValueError(f"unknown caption style '{style}' - use one of: {', '.join(STYLES)}")
    return style
