from __future__ import annotations

import re

from PIL import Image, ImageDraw

COLS = "ABCDEFGHIJ"


def stamp_grid(frame, out_path: str, rows: int = 10, cols: int = COLS) -> str:
    """Labelled grid overlay so the model can say 'crop B2:D5' instead of pixel coords."""
    img = Image.open(frame.path).convert("RGB")
    draw = ImageDraw.Draw(img)
    w, h = img.size
    cw, ch = w / cols, h / rows
    for x in range(cols):
        for y in range(rows):
            x0, y0 = int(x * cw), int(y * ch)
            x1, y1 = int((x + 1) * cw), int((y + 1) * ch)
            draw.rectangle((x0, y0, x1, y1), outline=(90, 90, 90), width=1)
            draw.text((x0 + 6, y0 + 4), f"{cols[x]}{y + 1}", fill=(200, 40, 40))
    img.save(out_path)
    return out_path


def cell_range_to_box(text: str, width: int, height: int, rows: int = 10, cols: str = COLS):
    """'B2:D5' or 'C3' -> pixel box."""
    match = re.search(r"([A-J])(\d+)(?::([A-J])(\d+))?", text.upper())
    if not match:
        return None
    c1, r1 = cols.index(match.group(1)), int(match.group(2)) - 1
    c2 = cols.index(match.group(3)) if match.group(3) else c1
    r2 = int(match.group(4)) - 1 if match.group(4) else r1
    c1, c2 = min(c1, c2), max(c1, c2)
    r1, r2 = min(r1, r2), max(r1, r2)
    cw, ch = width / len(cols), height / rows
    return int(c1 * cw), int(r1 * ch), int((c2 + 1) * cw), int((r2 + 1) * ch)
