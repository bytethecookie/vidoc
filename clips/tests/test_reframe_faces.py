"""YuNet face detection: the vendored model, its hash check, and a real human face.

Nothing is downloaded here. `clips/vidoc/models/face_detection_yunet_2023mar.onnx` (232 KB, MIT)
is in the repo and the portrait in `clips/tests/assets/face-synthetic.jpg` is an AI-generated
face of a person who does not exist (see THIRD_PARTY.md). The video test composites that face onto a plain
background and walks it from the left edge of a 1280x720 frame to the right, then cuts the
clip to 9:16 with smart and with center framing and detects the face again in the output.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import numpy as np

from vidoc import cut, reframe

ROOT = str(Path(__file__).resolve().parents[2])  # repo root
MODEL = os.path.join(ROOT, "clips", "vidoc", "models", "face_detection_yunet_2023mar.onnx")
PORTRAIT = os.path.join(ROOT, "clips", "tests", "assets", "face-synthetic.jpg")
WIDTH, HEIGHT, DURATION = 1280, 720, 6.0


def frame_at(path, time, width=None, height=None):
    width = width or cut.probe_size(path)[0]
    height = height or cut.probe_size(path)[1]
    proc = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                           "-ss", f"{time:.3f}", "-i", path, "-frames:v", "1",
                           "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True)
    data = proc.stdout[:width * height * 3]
    if len(data) < width * height * 3:
        raise AssertionError(f"could not decode a frame at {time}s from {path}")
    return np.frombuffer(data, dtype=np.uint8).reshape(height, width, 3).astype(int)


def faces_in(path, time, detector_width=480):
    """Faces in a frame of the clip, measured on a downscaled copy so the face is within
    YuNet's working size range (10-300 px)."""
    source = cut.probe_size(path)
    scale = min(detector_width, source[0])
    height = reframe.even(source[1] * scale / source[0])
    proc = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                           "-ss", f"{time:.3f}", "-i", path, "-frames:v", "1",
                           "-vf", f"scale={scale}:{height}",
                           "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True)
    frame = np.frombuffer(proc.stdout[:scale * height * 3], dtype=np.uint8).reshape(height, scale, 3)
    return reframe.detect_faces(frame), (scale, height)


def make_face_video(path, mode="moving", background="0x1b2733"):
    """Plain background with the portrait. `moving` slides one face from near the left edge of a
    1280x720 frame to the right; `two` puts two static faces side by side so the tracker has
    to keep both in the window."""
    inputs = ["-f", "lavfi", "-i", f"color=c={background}:s={WIDTH}x{HEIGHT}:d={DURATION}",
              "-i", PORTRAIT]
    if mode == "moving":
        graph = (f"[1:v]scale=220:360[face];"
                f"[0:v][face]overlay=x='60+800*t/{DURATION}':y=120")
    else:
        graph = ("[1:v]split=2[a][b];"
                 "[a]scale=120:196[one];[b]scale=120:196[two];"
                 "[0:v][one]overlay=x=120:y=300[tmp];"
                 "[tmp][two]overlay=x=320:y=300")
    proc = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *inputs,
                           "-filter_complex", graph, "-r", "12", "-c:v", "libx264",
                           "-pix_fmt", "yuv420p", path], capture_output=True)
    if proc.returncode != 0:
        raise AssertionError("could not build the face test video: " + proc.stderr.decode()[-400:])
    return path


class ModelTests(unittest.TestCase):
    def test_the_vendored_model_is_there_and_matches_its_recorded_hash(self):
        self.assertTrue(os.path.isfile(MODEL), "the YuNet model should be committed in clips/vidoc/models")
        self.assertEqual(reframe.file_sha256(MODEL), reframe.MODEL_SHA256)
        self.assertGreater(os.path.getsize(MODEL), 100000)
        self.assertTrue(reframe.MODEL_URL.startswith("https://media.githubusercontent.com/media/opencv/opencv_zoo/"))

    def test_load_from_the_vendored_path_gives_a_working_detector(self):
        detector = reframe.load_face_detector(MODEL)
        self.assertIsNotNone(detector)
        portrait = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                                   "-i", PORTRAIT, "-frames:v", "1", "-f", "rawvideo",
                                   "-pix_fmt", "rgb24", "-"], capture_output=True)
        width, height = cut.probe_size(PORTRAIT)
        frame = np.frombuffer(portrait.stdout[:width * height * 3], dtype=np.uint8).reshape(height, width, 3)
        boxes = reframe.detect_faces(frame, detector)
        self.assertEqual(len(boxes), 1, "YuNet should find exactly one face in the portrait")
        self.assertGreater(boxes[0][2] - boxes[0][0], 0.3)
        self.assertGreater(boxes[0][3] - boxes[0][1], 0.3)

    def test_a_missing_model_is_refused_with_a_warning(self):
        with self.assertLogs("vidoc.reframe", level="WARNING") as logs:
            self.assertIsNone(reframe.load_face_detector("/does/not/exist.onnx"))
        self.assertTrue(any("missing" in line for line in logs.output))

    def test_a_tampered_model_is_refused(self):
        work = tempfile.mkdtemp(prefix="vidoc-model-")
        try:
            tampered = os.path.join(work, "face_detection_yunet_2023mar.onnx")
            shutil.copyfile(MODEL, tampered)
            with open(tampered, "r+b") as handle:
                handle.seek(1000)
                handle.write(b"\x00")
            with self.assertLogs("vidoc.reframe", level="WARNING") as logs:
                self.assertIsNone(reframe.load_face_detector(tampered))
            self.assertTrue(any("hash" in line for line in logs.output))
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def test_a_black_frame_and_a_tiny_frame_return_no_faces_without_error(self):
        detector = reframe.load_face_detector(MODEL)
        self.assertEqual(reframe.detect_faces(np.zeros((270, 480, 3), dtype=np.uint8), detector), [])
        self.assertEqual(reframe.detect_faces(np.full((10, 10, 3), 200, dtype=np.uint8), detector), [])
        self.assertEqual(reframe.detect_faces(np.zeros((270, 480, 3), dtype=np.uint8), None), [])

    def test_no_faces_means_the_motion_fallback_still_tracks(self):
        frames = [(index / 3.0, np.full((270, 480, 3), 30, dtype=np.uint8)) for index in range(12)]
        frames[6] = (2.0, np.full((270, 480, 3), 30, dtype=np.uint8))
        keyframes = reframe.track_samples(frames, (1280, 720), (1080, 1920), detector=lambda frame: [])
        self.assertTrue(keyframes)
        self.assertLessEqual(len(keyframes), reframe.MAX_KEYFRAMES)

    def test_the_detector_survives_many_threads_at_once(self):
        # the server answers preview and crop-box requests from a thread pool; one shared
        # YuNet net is not thread-safe, so detect_faces serialises access to it
        import threading
        frames = [np.full((270, 480, 3), shade, dtype=np.uint8) for shade in (20, 90, 160, 240)]
        results = []
        def worker(index):
            for frame in frames * 5:
                results.append(reframe.detect_faces(frame))
        threads = [threading.Thread(target=worker, args=(index,)) for index in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(results), 8 * 20, "every thread should have run every frame")
        self.assertTrue(all(isinstance(boxes, list) for boxes in results))

    def test_detector_is_pluggable(self):
        def fake(frame):
            return [(0.25, 0.25, 0.75, 0.75)]
        keyframes = reframe.track_samples([(0.0, np.zeros((270, 480, 3), np.uint8)),
                                          (1.0, np.zeros((270, 480, 3), np.uint8))],
                                          (1280, 720), (1080, 1920), detector=fake)
        self.assertTrue(keyframes)
        _, x, y = keyframes[0]
        self.assertAlmostEqual(x, 1280 * 0.5 - 202.5, delta=1)


class FaceVideoTests(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="vidoc-face-")
        self.video = make_face_video(os.path.join(self.work, "face.mp4"))

    def tearDown(self):
        shutil.rmtree(self.work, ignore_errors=True)

    def export(self, aspect, framing, directory, video=None):
        clips = [{"id": "c1", "start": 0.0, "end": DURATION, "title": "talking head"}]
        result = cut.run_export(video or self.video, clips, directory, aspect=aspect, framing=framing)
        entry = result["clips"][0]
        self.assertEqual(entry["status"], "done", entry.get("error"))
        return os.path.join(directory, entry["file"]), entry

    def test_the_detector_finds_the_real_face_in_the_source(self):
        frames = reframe.sample_clip(self.video, 0.0, DURATION, (WIDTH, HEIGHT))
        self.assertTrue(frames, "sampling produced no frames")
        detections = [reframe.detect_faces(frame) for _, frame in frames]
        found = [boxes for boxes in detections if boxes]
        self.assertGreaterEqual(len(found), len(frames) * 0.8,
                                f"YuNet only saw a face in {len(found)}/{len(frames)} frames")
        first = found[0][0]
        self.assertGreater(first[2] - first[0], 0.08, "the face box is implausibly small")

    def test_smart_9_16_keeps_the_face_in_frame_at_start_middle_and_end(self):
        path, entry = self.export("9:16", "smart", os.path.join(self.work, "smart"))
        self.assertEqual(cut.probe_size(path), (1080, 1920))
        self.assertGreater(entry.get("tracking", 0), 0, "smart framing should have produced keyframes")
        centres = []
        for time in (0.2, DURATION / 2, DURATION - 0.2):
            boxes, size = faces_in(path, time)
            self.assertTrue(boxes, f"the face was cropped out at {time}s with smart framing")
            centre_x = (boxes[0][0] + boxes[0][2]) / 2.0
            self.assertTrue(0.30 <= centre_x <= 0.70,
                            f"the face was near the edge at {time}s (x={centre_x:.2f})")
            centres.append(centre_x)
        # the window really moved: the crop position differs between the ends of the clip
        window = reframe.track_clip(self.video, (WIDTH, HEIGHT), (1080, 1920), 0.0, DURATION)
        self.assertGreater(window[-1][1] - window[0][1], 300,
                           "the crop window did not pan with the face")

    def test_center_9_16_loses_the_face_at_the_edges(self):
        path, _ = self.export("9:16", "center", os.path.join(self.work, "center"))
        start_boxes, _ = faces_in(path, 0.2)
        end_boxes, _ = faces_in(path, DURATION - 0.2)
        middle_boxes, _ = faces_in(path, DURATION / 2)
        self.assertFalse(start_boxes, "a centred 9:16 crop should not contain the face at the start")
        self.assertFalse(end_boxes, "a centred 9:16 crop should not contain the face at the end")
        self.assertTrue(middle_boxes, "the face passes through the centre of the frame")

    def test_manual_focus_can_point_at_the_face_at_the_start(self):
        path, _ = self.export("9:16", "manual", os.path.join(self.work, "manual"))
        # no focus given -> centre; with focus_x=10 the left edge is kept
        clips = [{"id": "c1", "start": 0.0, "end": DURATION, "title": "head", "focus_x": 10, "focus_y": 50}]
        result = cut.run_export(self.video, clips, os.path.join(self.work, "manual-left"),
                                aspect="9:16", framing="manual")
        left_path = os.path.join(os.path.join(self.work, "manual-left"), result["clips"][0]["file"])
        boxes, _ = faces_in(left_path, 0.2)
        self.assertTrue(boxes, "focus_x=10 should keep the face at the left of the clip")
        boxes, _ = faces_in(left_path, DURATION - 0.2)
        self.assertFalse(boxes, "a fixed left window should lose the face when it walks right")

    def test_two_faces_are_both_kept_when_they_fit_the_window(self):
        video = make_face_video(os.path.join(self.work, "two-faces.mp4"), mode="two")
        crop_w, crop_h = reframe.crop_window(WIDTH, HEIGHT, 1080, 1920)
        boxes = reframe.detect_faces(reframe.sample_clip(video, 1.0, 4.0, (WIDTH, HEIGHT))[0][1])
        self.assertGreaterEqual(len(boxes), 2, "YuNet should see both faces")
        # subject_centre works in source pixels, exactly like the tracker feeds it
        scaled = [(box[0] * WIDTH, box[1] * HEIGHT, box[2] * WIDTH, box[3] * HEIGHT) for box in boxes]
        centre = reframe.subject_centre(scaled, crop_w, crop_h)
        left, top = reframe.window_position(centre[0], centre[1], crop_w, crop_h, WIDTH, HEIGHT)
        for box in scaled:
            x1, x2 = box[0], box[2]
            self.assertGreaterEqual(x1, left - 1, "the smart window cut off a face")
            self.assertLessEqual(x2, left + crop_w + 1, "the smart window cut off a face")
        path, _ = self.export("9:16", "smart", os.path.join(self.work, "two-export"), video=video)
        seen, _ = faces_in(path, 2.0)
        self.assertGreaterEqual(len(seen), 2, "both faces should survive the crop")
        centred_path, _ = self.export("9:16", "center", os.path.join(self.work, "two-center"), video=video)
        centred, _ = faces_in(centred_path, 2.0)
        self.assertLess(len(centred), 2, "a fixed centre crop does drop one of the two faces")


if __name__ == "__main__":
    unittest.main()
