from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import cv2
from PIL import Image

try:
    import pytesseract
except Exception:  # pragma: no cover - OCR is optional
    pytesseract = None


@dataclass
class Region:
    id: str
    frame_index: int
    box: tuple[int, int, int, int]
    text: str = ""
    source: str = ""

    @property
    def width(self) -> int:
        return self.box[2] - self.box[0]

    @property
    def height(self) -> int:
        return self.box[3] - self.box[1]


def _clean_box(box, width, height) -> tuple[int, int, int, int]:
    x1, x2 = sorted((int(box[0]), int(box[2])))
    y1, y2 = sorted((int(box[1]), int(box[3])))
    return max(0, x1), max(0, y1), min(width, x2), min(height, y2)


def _merge(boxes: list[tuple[int, int, int, int]], gap: int) -> list[tuple[int, int, int, int]]:
    boxes = list(boxes)
    changed = True
    while changed:
        changed = False
        for i in range(len(boxes)):
            for j in range(i + 1, len(boxes)):
                a, b = boxes[i], boxes[j]
                if (a[0] <= b[2] + gap and b[0] <= a[2] + gap and
                        a[1] <= b[3] + gap and b[1] <= a[3] + gap):
                    boxes[i] = (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))
                    boxes.pop(j)
                    changed = True
                    break
            if changed:
                break
    return boxes


def _word_boxes(image_path: str) -> list[tuple[int, int, int, int, str]]:
    if pytesseract is None:
        return []
    data = pytesseract.image_to_data(Image.open(image_path), output_type=pytesseract.Output.DICT)
    out = []
    for i in range(len(data["text"])):
        word = (data["text"][i] or "").strip()
        if not word or int(data["conf"][i]) < 45:
            continue
        x, y, w, h = int(data["left"][i]), int(data["top"][i]), int(data["width"][i]), int(data["height"][i])
        if w > 0 and h > 0:
            out.append((x, y, x + w, y + h, word))
    return out


def _diff_boxes(prev_gray, gray) -> list[tuple[int, int, int, int]]:
    mask = (np.abs(gray - prev_gray) > 25).astype(np.uint8) * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    total = gray.shape[0] * gray.shape[1]
    out = []
    for c in contours:
        x, y, w, h = cv2.boundingRect(c)
        if w * h > total * 0.002:
            out.append((x, y, x + w, y + h))
    return out


def detect_regions(frames) -> list[Region]:
    """Deterministic region candidates per frame: OCR text blocks + changed areas."""
    regions: list[Region] = []
    previous_gray = None
    for frame in frames:
        gray = np.array(Image.open(frame.path).convert("L"), dtype=np.int16)
        words = _word_boxes(frame.path)
        candidates = [w[:4] for w in words] + (
            _diff_boxes(previous_gray, gray) if previous_gray is not None else []
        )
        previous_gray = gray

        gap = int(max(frame.width, frame.height) * 0.03)
        blocks = _merge(candidates, gap)
        frame_regions: list[Region] = []
        for block in blocks:
            box = _clean_box(block, frame.width, frame.height)
            if box[2] - box[0] < 16 or box[3] - box[1] < 16:
                continue
            text = " ".join(
                word for x1, y1, x2, y2, word in words
                if box[0] <= (x1 + x2) / 2 <= box[2] and box[1] <= (y1 + y2) / 2 <= box[3]
            )
            frame_regions.append(Region(
                id=f"F{frame.index}R{len(frame_regions) + 1}",
                frame_index=frame.index,
                box=box,
                text=text,
                source="ocr+diff",
            ))

        for frame_region in frame_regions:
            if frame_region.width * frame_region.height > 0.55 * frame.width * frame.height:
                frame_region.source = "full-frame"
            regions.append(frame_region)
    return regions
