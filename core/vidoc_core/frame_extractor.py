from __future__ import annotations

from dataclasses import dataclass


class Frame:
    def __init__(self, index: int, time: float, path: str, width: int, height: int):
        self.index = index
        self.time = time
        self.path = path
        self.width = width
        self.height = height


def _sample_frames(video: str, out_dir: str, fps: float) -> list[tuple[float, str]]:
    import os
    import shutil
    import subprocess

    os.makedirs(out_dir, exist_ok=True)
    proc = subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", video,
         "-vf", f"fps={fps}", "-y", os.path.join(out_dir, "raw_%05d.png")],
        capture_output=True, text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {proc.stderr[-600:]}")
    step = 1.0 / fps
    files = sorted(f for f in os.listdir(out_dir) if f.startswith("raw_"))
    return [((i - 1) * step + step, os.path.join(out_dir, name)) for i, name in enumerate(files, 1)]


def extract_frames(video: str, out_dir: str, sample_fps: float = 2.0,
                   change_ratio: float = 0.003, max_frames: int = 200,
                   min_interval: float = 1.0) -> list[Frame]:
    """Candidate keyframes: sample at a fixed rate, keep only frames that actually change.

    The transcript then decides which of these become steps (see doc.group_by_transcript).
    """
    import os
    import shutil

    import numpy as np
    from PIL import Image

    raw_dir = os.path.join(out_dir, "raw")
    frames: list[Frame] = []
    previous_gray = None

    for time, source in _sample_frames(video, raw_dir, sample_fps):
        gray = np.array(Image.open(source).convert("L"), dtype=np.int16)
        if previous_gray is not None:
            changed = np.count_nonzero(np.abs(gray - previous_gray) > 8)
            if changed < gray.size * change_ratio or time - frames[-1].time < min_interval:
                os.remove(source)
                continue
        target = os.path.join(out_dir, f"frame_{len(frames):04d}.png")
        shutil.move(source, target)
        frames.append(Frame(len(frames), time, target, gray.shape[1], gray.shape[0]))
        previous_gray = gray
        if len(frames) >= max_frames:
            break

    shutil.rmtree(raw_dir, ignore_errors=True)
    return frames
