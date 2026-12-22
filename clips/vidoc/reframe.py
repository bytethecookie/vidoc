"""Reframe a clip to another aspect ratio without losing the subject.

Everything here is Python plus ffmpeg/OpenCV that are already in the image, plus one vendored
232 KB face-detection model in `clips/vidoc/models/` (MIT, hash-checked at load): no new
dependencies, no downloads, no network at runtime.

The geometry functions are deliberately side-effect free so they can be unit tested;
`track_subject` turns a list of detections into a smoothed, simplified set of crop-window
keyframes, and `build_filter_graph` turns those into an ffmpeg filter graph that is handed
to `-filter_complex_script` so the command line never gets too long.
"""
from __future__ import annotations

import hashlib
import logging
import os
import subprocess
import threading

import numpy as np

ASPECT_TARGETS = {
    "original": None,
    "9:16": (1080, 1920),
    "1:1": (1080, 1080),
    "4:5": (1080, 1350),
    "16:9": (1920, 1080),
}
FRAMINGS = ("smart", "center", "manual", "fit")

MAX_KEYFRAMES = 40
DEAD_BAND = 0.30          # the window only moves when the subject leaves the middle 30%
MAX_PAN = 240.0           # source pixels per second: pans are limited, hard cuts are instant
SMOOTHING = 2.5           # how quickly the window chases the subject (per second)
SAMPLE_FPS = 3.0
SAMPLE_WIDTH = 480        # frames are downscaled before detection
CUT_DIFF = 0.45           # fraction of pixels that must differ for a hard cut

# YuNet (OpenCV Zoo), MIT. Vendored so the image needs no network; see clips/vidoc/models/README.md
MODEL_NAME = "face_detection_yunet_2023mar.onnx"
MODEL_SHA256 = "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"
MODEL_URL = ("https://media.githubusercontent.com/media/opencv/opencv_zoo/"
             "f12e12798e8314f7c074a6656816c048dcc95b7a/models/face_detection_yunet/"
             "face_detection_yunet_2023mar.onnx")
FACE_SCORE = 0.6          # detections below this are dropped
FACE_MIN_SIZE = 24        # pixels in the downsampled frame
NMS_IOU = 0.45

_LOG = logging.getLogger("vidoc.reframe")


def even(value) -> int:
    """Round to the nearest even integer (yuv420p needs even dimensions)."""
    value = int(round(float(value)))
    return value if value % 2 == 0 else value - 1


def valid_aspect(value) -> str:
    aspect = str(value or "original").strip().lower()
    if aspect not in ASPECT_TARGETS:
        raise ValueError(f"unknown aspect '{value}' - use one of: {', '.join(ASPECT_TARGETS)}")
    return aspect


def valid_framing(value) -> str:
    framing = str(value or "smart").strip().lower()
    if framing not in FRAMINGS:
        raise ValueError(f"unknown framing '{value}' - use one of: {', '.join(FRAMINGS)}")
    return framing


def default_framing(source, target, framing: str = "smart") -> str:
    """A target wider than the source cannot be filled by a crop without throwing most of
    the picture away, so `smart` becomes `fit` there (blurred fill). Everything else is
    respected as asked."""
    framing = valid_framing(framing)
    if framing == "smart" and (target[0] / target[1]) > (source[0] / source[1]):
        return "fit"
    return framing


def effective_size(width: int, height: int, rotation: int = 0) -> tuple[int, int]:
    """Frame size after any display rotation metadata. 90/270 swap the axes."""
    width, height = int(width), int(height)
    if int(rotation) % 360 in (90, 270):
        width, height = height, width
    return even(width), even(height)


def target_size(source_w: int, source_h: int, aspect: str) -> tuple[int, int]:
    """The output frame for `aspect`: always even, never zero."""
    aspect = valid_aspect(aspect)
    if aspect == "original":
        return even(source_w), even(source_h)
    return ASPECT_TARGETS[aspect]


def crop_window(source_w: int, source_h: int, target_w: int, target_h: int) -> tuple[int, int]:
    """The largest window of the target ratio that fits inside the source frame."""
    if target_w <= 0 or target_h <= 0:
        return even(source_w), even(source_h)
    scale = min(source_w / target_w, source_h / target_h)
    width = max(2, min(int(round(target_w * scale)), source_w))
    height = max(2, min(int(round(target_h * scale)), source_h))
    return width, height


def window_position(centre_x: float, centre_y: float, crop_w: int, crop_h: int,
                    source_w: int, source_h: int) -> tuple[float, float]:
    """Top-left of a crop window centred on a point, clamped inside the frame."""
    x = min(max(centre_x - crop_w / 2.0, 0.0), max(0.0, source_w - crop_w))
    y = min(max(centre_y - crop_h / 2.0, 0.0), max(0.0, source_h - crop_h))
    return round(x, 3), round(y, 3)


def focus_point(focus_x, focus_y, source_w: int, source_h: int) -> tuple[float, float]:
    """A 0-100 slider value becomes a point in the frame; None means the frame centre."""
    if focus_x is None:
        focus_x = 50.0
    if focus_y is None:
        focus_y = 50.0
    try:
        fx, fy = float(focus_x), float(focus_y)
    except (TypeError, ValueError):
        return source_w / 2.0, source_h / 2.0
    fx = min(max(fx, 0.0), 100.0) / 100.0
    fy = min(max(fy, 0.0), 100.0) / 100.0
    return fx * source_w, fy * source_h


def subject_centre(boxes, crop_w=None, crop_h=None) -> tuple[float, float] | None:
    """The biggest detection wins. Two or more detections are centred together when the
    combined window still fits, so nobody is cropped out of the frame."""
    boxes = [tuple(box) for box in (boxes or []) if box and len(box) >= 4]
    if not boxes:
        return None
    areas = [max(1.0, (box[2] - box[0]) * (box[3] - box[1])) for box in boxes]
    biggest = max(range(len(boxes)), key=lambda index: areas[index])
    left, top, right, bottom = boxes[biggest][:4]
    for index, box in enumerate(boxes):
        if index == biggest:
            continue
        candidate = (min(left, box[0]), min(top, box[1]), max(right, box[2]), max(bottom, box[3]))
        if crop_w is not None and candidate[2] - candidate[0] > crop_w:
            continue
        if crop_h is not None and candidate[3] - candidate[1] > crop_h:
            continue
        left, top, right, bottom = candidate
    return (left + right) / 2.0, (top + bottom) / 2.0


def _distance(point, a, b) -> float:
    (px, py), (ax, ay), (bx, by) = point, a, b
    dx, dy = bx - ax, by - ay
    if dx == 0 and dy == 0:
        return ((px - ax) ** 2 + (py - ay) ** 2) ** 0.5
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return ((px - (ax + t * dx)) ** 2 + (py - (ay + t * dy)) ** 2) ** 0.5


def simplify(points, tolerance: float) -> list[tuple[float, float]]:
    """Douglas-Peucker: drop the points that sit on the line between their neighbours."""
    points = list(points)
    if len(points) <= 2:
        return points
    start, end = points[0], points[-1]
    farthest, distance = 0, 0.0
    for index in range(1, len(points) - 1):
        d = _distance(points[index], start, end)
        if d > distance:
            farthest, distance = index, d
    if distance > tolerance:
        return simplify(points[:farthest + 1], tolerance)[:-1] + simplify(points[farthest:], tolerance)
    return [start, end]


def bound_keyframes(points, limit: int = MAX_KEYFRAMES) -> list[tuple[float, float]]:
    """Simplify harder until the polyline fits inside `limit` keyframes."""
    points = list(points)
    tolerance = 1.0
    while len(points) > limit and tolerance < 100000:
        points = simplify(points, tolerance)
        tolerance *= 2
    return points


def track_subject(samples, source_w: int, source_h: int, crop_w: int, crop_h: int,
                  deadband: float = DEAD_BAND, max_pan: float = MAX_PAN,
                  cut_fraction: float = CUT_DIFF) -> list[tuple[float, float, float]]:
    """Smooth a series of detections into crop-window keyframes [(t, x, y), ...].

    `samples` is [(time, boxes, hard_cut), ...] in time order, where boxes are
    (x1, y1, x2, y2) normalised to 0..1 of the sampled frame.

    Rules: the window chases the subject with exponential smoothing and a deadband (it does
    nothing while the subject sits in the middle), the pan speed is capped, a hard cut jumps
    the window instantly, and an undetected subject leaves the window where it is.
    """
    samples = sorted(samples, key=lambda item: float(item[0]))
    if not samples:
        return [(0.0, 0.0, 0.0)]

    centre_x, centre_y = source_w / 2.0, source_h / 2.0
    path = []
    previous_time = None
    for time, boxes, cut in samples:
        time = float(time)
        scaled = [(box[0] * source_w, box[1] * source_h, box[2] * source_w, box[3] * source_h)
                  for box in (boxes or [])]
        target = subject_centre(scaled, crop_w, crop_h)
        if cut:
            centre_x, centre_y = target if target else (source_w / 2.0, source_h / 2.0)
        elif target:
            if previous_time is None:
                centre_x, centre_y = target
            else:
                dt = max(1e-6, time - previous_time)
                left, top = window_position(centre_x, centre_y, crop_w, crop_h, source_w, source_h)
                inside_x = left + deadband * crop_w <= target[0] <= left + (1 - deadband) * crop_w
                inside_y = top + deadband * crop_h <= target[1] <= top + (1 - deadband) * crop_h
                if not (inside_x and inside_y):
                    alpha = min(1.0, SMOOTHING * dt)
                    limit = max_pan * dt
                    centre_x += max(-limit, min(limit, (target[0] - centre_x) * alpha))
                    centre_y += max(-limit, min(limit, (target[1] - centre_y) * alpha))
        left, top = window_position(centre_x, centre_y, crop_w, crop_h, source_w, source_h)
        path.append((round(time, 3), left, top))
        previous_time = time

    per_axis = MAX_KEYFRAMES // 2
    xs = bound_keyframes([(t, x) for t, x, _ in path], per_axis)
    ys = bound_keyframes([(t, y) for t, _, y in path], per_axis)
    times = sorted({t for t, _ in xs} | {t for t, _ in ys})
    keyframes = [(t, round(_interpolate(xs, t), 3), round(_interpolate(ys, t), 3)) for t in times]
    return keyframes or [(0.0, 0.0, 0.0)]


def _interpolate(points, time) -> float:
    if not points:
        return 0.0
    if time <= points[0][0]:
        return points[0][1]
    for index in range(1, len(points)):
        t1, value1 = points[index]
        if time <= t1:
            t0, value0 = points[index - 1]
            return value0 if t1 == t0 else value0 + (value1 - value0) * (time - t0) / (t1 - t0)
    return points[-1][1]


def position_expression(keyframes, axis: int) -> str:
    """A piecewise-linear ffmpeg expression for the crop position over time.

    value(t) = v0 + sum over segments (v1 - v0) * clip((t - t0) / (t1 - t0), 0, 1), which is
    flat before the first keyframe and after the last one.
    """
    points = [(float(frame[0]), float(frame[axis + 1])) for frame in keyframes]
    if not points:
        return "0"
    if len(points) == 1:
        return f"{points[0][1]}"
    parts = [f"{points[0][1]}"]
    for (t0, v0), (t1, v1) in zip(points, points[1:]):
        if v0 == v1 or t1 <= t0:
            continue
        parts.append(f"({v1} - {v0}) * clip((t - {t0}) / {t1 - t0}, 0, 1)")
    return " + ".join(parts)


def quote_expression(expression: str) -> str:
    """ffmpeg splits filter arguments on commas, so an expression containing commas (clip())
    has to be quoted."""
    if "," in expression:
        return "'" + expression.replace("'", "\\'") + "'"
    return expression


def build_filter_graph(source, target, framing, keyframes=None, focus=None, ass_filter=None) -> str | None:
    """A filter_complex script: trim -> reframe -> exact target size -> captions -> [outv].

    Returns None when nothing needs to be done to the video stream at all.
    """
    source_w, source_h = int(source[0]), int(source[1])
    target_w, target_h = int(target[0]), int(target[1])
    framing = default_framing((source_w, source_h), (target_w, target_h), framing)
    reframing = (source_w, source_h) != (target_w, target_h)
    if not reframing and not ass_filter:
        return None                      # nothing to change on the video stream

    if framing == "fit" and reframing:
        graph = (
            "[0:v]split=2[vidoc_bg][vidoc_fg];"
            f"[vidoc_bg]scale={target_w}:{target_h}:force_original_aspect_ratio=increase,"
            f"crop={target_w}:{target_h},boxblur=10:3,gblur=sigma=8[vidoc_back];"
            f"[vidoc_fg]scale={target_w}:{target_h}:force_original_aspect_ratio=decrease[vidoc_main];"
            "[vidoc_back][vidoc_main]overlay=(W-w)/2:(H-h)/2"
        )
    elif not reframing:
        graph = "[0:v]null"
    else:
        crop_w, crop_h = crop_window(source_w, source_h, target_w, target_h)
        if framing == "smart" and keyframes:
            x_expression = position_expression(keyframes, 0)
            y_expression = position_expression(keyframes, 1)
        elif framing == "manual":
            centre = focus_point(focus[0] if focus else 50, focus[1] if focus else 50,
                                 source_w, source_h)
            x_expression, y_expression = map(str, window_position(centre[0], centre[1],
                                                       crop_w, crop_h, source_w, source_h))
        else:
            x_expression, y_expression = map(str, window_position(source_w / 2.0, source_h / 2.0,
                                                       crop_w, crop_h, source_w, source_h))
        graph = (f"[0:v]crop={crop_w}:{crop_h}:"
                 f"{quote_expression(x_expression)}:{quote_expression(y_expression)},"
                 f"scale={target_w}:{target_h}")
    if ass_filter:
        graph += "," + ass_filter
    return graph + "[outv]"


def probe_source(video: str) -> tuple[int, int]:
    """Size of the first video stream, honouring rotation side data. Not even-rounded:
    the *target* size is what gets rounded, so an odd source still gets a real reframe."""
    proc = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                           "-show_entries", "stream=width,height",
                           "-show_entries", "stream_side_data=rotation",
                           "-of", "csv=p=0:s=x", video], capture_output=True, text=True)
    lines = [line for line in proc.stdout.strip().split("\n") if line]
    if not lines:
        return 0, 0
    try:
        width, height = (int(value) for value in lines[0].split("x")[:2])
    except (ValueError, TypeError):
        return 0, 0
    rotation = 0
    for line in lines[1:]:
        try:
            rotation = int(float(line))
            break
        except (ValueError, TypeError):
            continue
    if rotation % 360 in (90, 270):
        width, height = height, width
    return width, height


def has_audio(video: str) -> bool:
    proc = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a",
                           "-show_entries", "stream=codec_type", "-of", "csv=p=0", video],
                          capture_output=True, text=True)
    return "audio" in proc.stdout


# ---------------------------------------------------------------- detection ----------------------------------------------------------------

_DETECTOR_CACHE = {"tried": False, "detector": None}
# OpenCV's DNN net is not thread-safe and the server answers previews/crop-boxes from a
# thread pool, so one shared detector is guarded by a lock rather than cloned per thread.
_DETECTOR_LOCK = threading.Lock()


def model_path() -> str:
    """Where the vendored YuNet model lives (VIDOC_FACE_MODEL overrides it)."""
    override = os.environ.get("VIDOC_FACE_MODEL")
    if override:
        return override
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "models", MODEL_NAME)


def file_sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_face_detector(path=None):
    """Build the YuNet detector, or return None after logging why.

    The file is refused if it is missing or its SHA-256 is not the one recorded in
    clips/vidoc/models/README.md, so a tampered or half-copied model never runs.
    """
    path = path or model_path()
    if not os.path.isfile(path):
        _LOG.warning("vidoc: face model %s is missing - smart framing will use motion instead", path)
        return None
    digest = file_sha256(path)
    if digest != MODEL_SHA256:
        _LOG.warning("vidoc: face model %s has hash %s, expected %s - not using it", path, digest, MODEL_SHA256)
        return None
    try:
        import cv2
        detector = cv2.FaceDetectorYN_create(path, "", (SAMPLE_WIDTH, SAMPLE_WIDTH), FACE_SCORE)
        _LOG.info("vidoc: face model loaded (%s, %s bytes)", MODEL_NAME, os.path.getsize(path))
        return detector
    except Exception as error:
        _LOG.warning("vidoc: could not load the face model: %s", error)
        return None


def _cached_detector():
    with _DETECTOR_LOCK:
        if not _DETECTOR_CACHE["tried"]:
            _DETECTOR_CACHE["tried"] = True
            _DETECTOR_CACHE["detector"] = load_face_detector()
    return _DETECTOR_CACHE["detector"]


def _iou(a, b) -> float:
    overlap = max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    area = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - overlap
    return overlap / area if area else 0.0


def detect_faces(frame, detector=None) -> list[tuple[float, float, float, float]]:
    """Faces as normalised (x1, y1, x2, y2) boxes of the given frame.

    Pluggable: pass your own `detector(frame)` to `track_samples`, or monkeypatch this
    function. YuNet is the default; if the model is absent or corrupt the function returns
    nothing and the tracker falls back to the motion centroid.
    """
    detector = detector if detector is not None else _cached_detector()
    if detector is None or frame is None or not hasattr(frame, "shape"):
        return []
    height, width = frame.shape[:2]
    if width < FACE_MIN_SIZE or height < FACE_MIN_SIZE:
        return []
    shared = detector is _DETECTOR_CACHE.get("detector")
    try:
        import cv2
        if shared:
            with _DETECTOR_LOCK:
                detector.setInputSize((int(width), int(height)))
                found = detector.detect(cv2.cvtColor(frame, cv2.COLOR_RGB2BGR) if frame.shape[2] == 3 else frame)[1]
        else:
            detector.setInputSize((int(width), int(height)))
            found = detector.detect(cv2.cvtColor(frame, cv2.COLOR_RGB2BGR) if frame.shape[2] == 3 else frame)[1]
    except Exception:
        return []
    boxes = []
    for row in (found if found is not None else []):
        left, top, box_w, box_h, score = float(row[0]), float(row[1]), float(row[2]), float(row[3]), float(row[-1])
        if score < FACE_SCORE or box_w < FACE_MIN_SIZE or box_h < FACE_MIN_SIZE:
            continue
        boxes.append((left, top, min(left + box_w, width), min(top + box_h, height), score))
    boxes.sort(key=lambda box: -box[4])
    kept = []
    for box in boxes:
        if any(_iou(box[:4], other[:4]) > NMS_IOU for other in kept):
            continue
        kept.append(box)
    return [(box[0] / width, box[1] / height, box[2] / width, box[3] / height) for box in kept]


def motion_centroid(frame, previous) -> list[tuple[float, float, float, float]]:
    """Where the picture changed between two samples - the fallback when no face is found."""
    difference = np.abs(frame.astype(np.int32) - previous.astype(np.int32)).max(axis=2)
    mask = difference > 28
    if not mask.any():
        return []
    rows, columns = np.nonzero(mask)
    height, width = frame.shape[:2]
    return [(float(columns.min()) / width, float(rows.min()) / height,
            float(columns.max() + 1) / width, float(rows.max() + 1) / height)]


def saliency_centroid(frame) -> list[tuple[float, float, float, float]]:
    """The bright/contrasty part of a single frame, used to seed the tracker."""
    background = np.median(frame.reshape(-1, 3), axis=0)
    mask = np.abs(frame.astype(np.int32) - background.astype(np.int32)).max(axis=2) > 40
    if not mask.any():
        return []
    rows, columns = np.nonzero(mask)
    height, width = frame.shape[:2]
    return [(float(columns.min()) / width, float(rows.min()) / height,
            float(columns.max() + 1) / width, float(rows.max() + 1) / height)]


def sample_clip(video: str, start: float, end: float, source=None, fps: float = SAMPLE_FPS,
                width: int = SAMPLE_WIDTH):
    """Decode the clip range at a few frames per second as numpy RGB arrays."""
    duration = max(0.1, float(end) - float(start))
    if source is None:
        source = probe_source(video)
    scale_width = min(width, max(2, int(source[0])))
    scale_height = max(2, even(source[1] * scale_width / source[0])) if source[0] else scale_width
    proc = subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
         "-ss", f"{start:.3f}", "-i", video, "-t", f"{duration:.3f}",
         "-vf", f"fps={fps},scale={scale_width}:{scale_height}",
         "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        capture_output=True,
    )
    if proc.returncode != 0 or not proc.stdout:
        return []
    step = scale_width * scale_height * 3
    count = len(proc.stdout) // step
    if count < 1:
        return []
    frames = np.frombuffer(proc.stdout[:count * step], dtype=np.uint8).reshape(count, scale_height, scale_width, 3)
    return [(index / fps, frame) for index, frame in enumerate(frames)]


def track_samples(frames, source, target, detector=detect_faces) -> list[tuple[float, float, float]]:
    """Turn decoded frames into keyframes using a pluggable detector."""
    source_w, source_h = source
    crop_w, crop_h = crop_window(source_w, source_h, target[0], target[1])
    samples, previous = [], None
    for time, frame in frames:
        boxes = detector(frame) or []
        if not boxes and previous is not None:
            boxes = motion_centroid(frame, previous)
        if not boxes and previous is None:
            boxes = saliency_centroid(frame)
        cut = False
        if previous is not None:
            difference = np.abs(frame.astype(np.int32) - previous.astype(np.int32)).max(axis=2)
            cut = float((difference > 60).mean()) > CUT_DIFF
        samples.append((time, boxes, cut))
        previous = frame
    return track_subject(samples, source_w, source_h, crop_w, crop_h)


def track_clip(video: str, source: tuple[int, int], target: tuple[int, int],
               start: float, end: float) -> list[tuple[float, float, float]]:
    """Keyframes for the smart crop window of one clip, sampled at ~3 fps."""
    return track_samples(sample_clip(video, start, end, source), source, target)
