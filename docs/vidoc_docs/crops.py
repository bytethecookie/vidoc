from __future__ import annotations

import os

import numpy as np
import cv2
from PIL import Image, ImageDraw



def _has_content(strip: np.ndarray, threshold: int = 30) -> bool:
    background = np.median(strip)
    return bool((np.abs(strip.astype(int) - int(background)) > threshold).any())


def snap_to_content(gray, box, max_extra: int, step: int = 4):
    """Grow the box outward while the next strip still contains ink, stop at whitespace."""
    height, width = gray.shape
    x1, y1, x2, y2 = box
    grown = 0
    while (x1 - step >= 0 and x2 + step < width and grown < max_extra and
           _has_content(gray[y1:y2 + 1, x1 - step:x1]) and
           _has_content(gray[y1:y2 + 1, x2:x2 + step])):
        x1 -= step
        x2 += step
        grown += step
    return x1, y1, x2, y2


def resolve_crop(frame, box, out_dir: str, name: str, padding: float = 0.10,
                 min_pad: int = 24, min_width: int = 140, min_height: int = 120) -> str | None:
    image = Image.open(frame.path).convert("RGB")
    gray = np.array(image.convert("L"))
    width, height = image.size

    x1, y1, x2, y2 = (int(v) for v in box)
    x1, x2 = sorted((max(0, x1), min(width, x2)))
    y1, y2 = sorted((max(0, y1), min(height, y2)))

    pad_x = max(min_pad, int((x2 - x1) * padding))
    pad_y = max(min_pad, int((y2 - y1) * padding))
    max_extra = int(min(width, height) * 0.12)
    box = snap_to_content(gray, (x1, y1, x2, y2), max_extra)

    crop_box = (
        max(0, box[0] - pad_x),
        max(0, box[1] - pad_y),
        min(width, box[2] + pad_x),
        min(height, box[3] + pad_y),
    )
    if (crop_box[2] - crop_box[0]) < min_width:
        extra = min_width - (crop_box[2] - crop_box[0])
        crop_box = (max(0, crop_box[0] - extra // 2), crop_box[1],
                    min(width, crop_box[2] + extra // 2), crop_box[3])
    if (crop_box[3] - crop_box[1]) < min_height:
        extra = min_height - (crop_box[3] - crop_box[1])
        crop_box = (crop_box[0], max(0, crop_box[1] - extra // 2),
                    crop_box[2], min(height, crop_box[3] + extra // 2))

    crop = image.crop(crop_box)
    path = os.path.join(out_dir, f"{name}.png")
    crop.save(path)
    return path


def annotate(frame, box, out_dir: str, name: str) -> str:
    """Whole frame with the area outlined - opt-in via --highlight, never a fallback."""
    image = Image.open(frame.path).convert("RGB")
    ImageDraw.Draw(image).rectangle(box, outline=(60, 108, 158), width=2)
    path = os.path.join(out_dir, f"{name}.png")
    image.save(path)
    return path


class CropCache:
    def __init__(self, out_dir: str, padding: float = 0.10, mode: str = "crop"):
        self.out_dir = out_dir
        self.padding = padding
        self.mode = mode
        self.by_key: dict[str, str] = {}
        self.method: dict[str, str] = {}
        os.makedirs(out_dir, exist_ok=True)

    def _iou(self, a, b) -> float:
        ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
        ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
        if ix2 <= ix1 or iy2 <= iy1:
            return 0.0
        inter = (ix2 - ix1) * (iy2 - iy1)
        union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
        return inter / union if union else 0.0

    def get(self, frame, region_id: str, box) -> str | None:
        key = f"F{frame.index}_{region_id}"
        if key in self.by_key:
            return self.by_key[key]
        for existing_key, existing_box in self._seen_boxes(frame.index):
            if self._iou(box, existing_box) > 0.7:
                return self.by_key[existing_key]
        if self.mode == "highlight":
            path, method = annotate(frame, box, self.out_dir, key), "highlighted-frame"
        else:
            path, method = resolve_crop(frame, box, self.out_dir, key, self.padding), "crop"
        self.method[key] = method
        self.by_key[key] = path
        self._boxes = getattr(self, "_boxes", {})
        self._boxes[frame.index] = self._boxes.get(frame.index, []) + [(key, box)]
        return path

    def _seen_boxes(self, frame_index: int):
        return getattr(self, "_boxes", {}).get(frame_index, [])
