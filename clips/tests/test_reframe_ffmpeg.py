"""Reframing against the real ffmpeg in the image. No model, no network.

A synthetic video with a bright block walking from the left edge to the right edge is cut
to 9:16 in every framing mode; the decoded output frames then prove that the smart window
followed the block while a centred crop lost it.
"""
from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

import numpy as np

from vidoc import cut, reframe
from vidoc_core.transcribe import Segment

WIDTH, HEIGHT = 640, 360
DURATION = 6.0
FPS = 12
BLOCK = 60


def make_moving_block(path: str, width=WIDTH, height=HEIGHT, duration=DURATION, fps=FPS,
                      block=BLOCK, background=24) -> None:
    """A dark frame with a bright square that walks left to right."""
    command = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
               "-f", "rawvideo", "-s", f"{width}x{height}", "-pix_fmt", "rgb24",
               "-r", str(fps), "-i", "-", "-c:v", "libx264", "-pix_fmt", "yuv420p", path]
    proc = subprocess.Popen(command, stdin=subprocess.PIPE)
    for index in range(int(duration * fps)):
        progress = index / (duration * fps)
        left = int((width - block) * progress)
        frame = np.full((height, width, 3), background, dtype=np.uint8)
        frame[:, left:left + block] = 235
        proc.stdin.write(frame.tobytes())
    proc.stdin.close()
    proc.wait()
    if proc.returncode != 0:
        raise AssertionError("could not build the test video")


def frames_at(path: str, times, width=None, height=None):
    width = width or cut.probe_size(path)[0]
    height = height or cut.probe_size(path)[1]
    out = []
    for time in times:
        proc = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                               "-ss", f"{time:.3f}", "-i", path, "-frames:v", "1",
                               "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True)
        data = proc.stdout[:width * height * 3]
        if len(data) < width * height * 3:
            raise AssertionError(f"could not decode a frame at {time}s from {path}")
        out.append(np.frombuffer(data, dtype=np.uint8).reshape(height, width, 3).astype(int))
    return out


def bright_pixels(frame, threshold=180) -> int:
    return int((frame.max(axis=2) > threshold).sum())


class ReframeExportTests(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="vidoc-reframe-")
        self.video = os.path.join(self.work, "moving-block.mp4")
        make_moving_block(self.video)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.work, ignore_errors=True)

    def export(self, aspect, framing, focus=None, style="none", directory=None, segments=None):
        clips = [{"id": "c1", "start": 0.0, "end": DURATION, "title": "walking block"}]
        if focus:
            clips[0]["focus_x"], clips[0]["focus_y"] = focus
        out_dir = directory or os.path.join(self.work, f"{aspect}-{framing}-{style}")
        result = cut.run_export(self.video, clips, out_dir, caption_style=style,
                                segments=segments or [], aspect=aspect, framing=framing)
        entry = result["clips"][0]
        self.assertEqual(entry["status"], "done", entry.get("error"))
        path = os.path.join(out_dir, entry["file"])
        return path, entry

    def test_smart_framing_keeps_the_block_in_a_9_16_crop(self):
        path, entry = self.export("9:16", "smart")
        self.assertEqual(cut.probe_size(path), (1080, 1920))
        self.assertAlmostEqual(cut.probe_duration(path), DURATION, delta=0.15)
        self.assertGreater(entry.get("tracking", 0), 0)
        for time in (0.3, DURATION / 2, DURATION - 0.3):
            self.assertGreater(bright_pixels(frames_at(path, [time])[0]), 5000,
                               f"the block was out of frame at {time}s in smart framing")

    def test_center_framing_loses_the_block_at_the_edges(self):
        path, _ = self.export("9:16", "center")
        self.assertEqual(cut.probe_size(path), (1080, 1920))
        first, middle, last = frames_at(path, [0.3, DURATION / 2, DURATION - 0.3])
        self.assertLess(bright_pixels(first), 500, "a centred crop should not contain the block at the start")
        self.assertLess(bright_pixels(last), 500, "a centred crop should not contain the block at the end")
        self.assertGreater(bright_pixels(middle), 5000, "the block passes through the middle of the frame")

    def test_manual_focus_places_the_window_where_the_user_said(self):
        path, _ = self.export("9:16", "manual", focus=(0, 50))
        first, last = frames_at(path, [0.3, DURATION - 0.3])
        self.assertGreater(bright_pixels(first), 5000, "focus_x=0 should keep the left edge")
        self.assertLess(bright_pixels(last), 500, "focus_x=0 should lose the block at the right edge")
        path, _ = self.export("9:16", "manual", focus=(100, 50), directory=os.path.join(self.work, "manual-right"))
        first, last = frames_at(path, [0.3, DURATION - 0.3])
        self.assertLess(bright_pixels(first), 500)
        self.assertGreater(bright_pixels(last), 5000)

    def test_original_aspect_is_untouched(self):
        path, entry = self.export("original", "smart")
        self.assertEqual(cut.probe_size(path), (WIDTH, HEIGHT))
        self.assertAlmostEqual(cut.probe_duration(path), DURATION, delta=0.15)
        self.assertEqual(cut.probe_size(self.video), (WIDTH, HEIGHT))

    def test_an_odd_sized_source_still_exports_even_frames(self):
        odd = os.path.join(self.work, "odd.mp4")
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                        "-i", "testsrc=size=641x361:duration=4:rate=15", odd], check=True)
        self.assertEqual(reframe.probe_source(odd), (641, 361))
        for aspect in ("original", "9:16", "1:1"):
            directory = os.path.join(self.work, "odd-" + aspect.replace(":", "x"))
            result = cut.run_export(odd, [{"id": "c1", "start": 0.0, "end": 4.0, "title": "odd"}],
                                    directory, aspect=aspect, framing="center")
            entry = result["clips"][0]
            self.assertEqual(entry["status"], "done", entry.get("error"))
            out = cut.probe_size(os.path.join(directory, entry["file"]))
            self.assertEqual(out, reframe.target_size(641, 361, aspect), aspect)
            self.assertEqual(out[0] % 2, 0)
            self.assertEqual(out[1] % 2, 0)

    def test_square_and_4_5_targets_are_exact_and_even(self):
        for aspect, expected in (("1:1", (1080, 1080)), ("4:5", (1080, 1350)), ("16:9", (1920, 1080))):
            path, _ = self.export(aspect, "center", directory=os.path.join(self.work, f"target-{aspect}"))
            self.assertEqual(cut.probe_size(path), expected, aspect)

    def test_fit_blurs_a_portrait_source_into_16_9(self):
        portrait = os.path.join(self.work, "portrait.mp4")
        make_moving_block(portrait, width=360, height=640, duration=4.0, fps=10, block=60,
                          background=110)
        result = cut.run_export(portrait, [{"id": "c1", "start": 0.0, "end": 4.0, "title": "vertical"}],
                                os.path.join(self.work, "fit"), aspect="16:9", framing="smart")
        self.assertEqual(result["clips"][0]["framing"], "fit",
                         "smart framing on a portrait source should fall back to the blurred fill")
        path = os.path.join(os.path.join(self.work, "fit"), result["clips"][0]["file"])
        self.assertEqual(cut.probe_size(path), (1920, 1080))
        self.assertAlmostEqual(cut.probe_duration(path), 4.0, delta=0.15)
        frame = frames_at(path, [2.0], 1920, 1080)[0]
        left_bar = frame[:, 40:200]
        centre = frame[:, 700:1200]
        self.assertGreater(left_bar.mean(), 40, "the side bars are empty black rather than a blurred fill")
        self.assertLess(left_bar.mean(), 220)
        self.assertGreater(bright_pixels(centre), 4000, "the source content is not in the middle")
        self.assertGreater(abs(centre.mean() - left_bar.mean()), 20,
                           "the blurred fill is indistinguishable from the content")

    def test_captions_are_laid_out_for_the_target_frame(self):
        segments = [Segment(0.5, 4.5, "the block walks across the frame",
                            [(0.5, 1.0, "the"), (1.0, 1.5, "block"), (1.5, 2.0, "walks"),
                             (2.0, 2.5, "across"), (2.5, 3.0, "the"), (3.0, 3.5, "frame.")])]
        plain, _ = self.export("9:16", "center", directory=os.path.join(self.work, "no-captions"))
        captioned, entry = self.export("9:16", "center", style="clean", segments=segments,
                                       directory=os.path.join(self.work, "with-captions"))
        self.assertEqual(cut.probe_size(captioned), (1080, 1920))
        self.assertGreater(entry["captions"], 0)
        at = frames_at(captioned, [2.0], 1080, 1920)[0]
        base = frames_at(plain, [2.0], 1080, 1920)[0]
        difference = np.abs(at - base)
        band = difference[int(1920 * 0.60):int(1920 * 0.90)]
        self.assertGreater(int((band.max(axis=2) > 40).sum()), 1500, "no captions were burned in")
        self.assertLess(int(difference[:int(1920 * 0.30)].max()), 30, "captions leaked into the top band")

    def test_no_temporary_filter_or_ass_files_are_left_behind(self):
        path, entry = self.export("9:16", "smart", style="pop",
                                  segments=[Segment(0.0, 5.0, "one two three four five")],
                                  directory=os.path.join(self.work, "clean-up"))
        names = sorted(os.listdir(os.path.join(self.work, "clean-up")))
        self.assertFalse([name for name in names if name.endswith((".ass", ".filter.txt"))], names)
        self.assertTrue(any(name.endswith(".mp4") for name in names))

    def test_invalid_aspect_or_framing_raises(self):
        with self.assertRaises(ValueError):
            cut.run_export(self.video, [{"id": "c1", "start": 0, "end": 4, "title": "x"}],
                           os.path.join(self.work, "bad"), aspect="21:9")
        with self.assertRaises(ValueError):
            cut.run_export(self.video, [{"id": "c1", "start": 0, "end": 4, "title": "x"}],
                           os.path.join(self.work, "bad2"), framing="zoom")

    def test_smart_keyframes_in_the_graph_stay_bounded(self):
        long_video = os.path.join(self.work, "long.mp4")
        make_moving_block(long_video, width=1280, height=720, duration=40.0, fps=10, block=120)
        keyframes = reframe.track_clip(long_video, (1280, 720), (1080, 1920), 0.0, 40.0)
        self.assertLessEqual(len(keyframes), reframe.MAX_KEYFRAMES)
        graph = reframe.build_filter_graph((1280, 720), (1080, 1920), "smart", keyframes)
        self.assertLessEqual(graph.count("clip("), reframe.MAX_KEYFRAMES * 2)
        result = cut.run_export(long_video, [{"id": "c1", "start": 0.0, "end": 40.0, "title": "long"}],
                                os.path.join(self.work, "long-export"), aspect="9:16", framing="smart")
        path = os.path.join(os.path.join(self.work, "long-export"), result["clips"][0]["file"])
        self.assertEqual(cut.probe_size(path), (1080, 1920))
        self.assertAlmostEqual(cut.probe_duration(path), 40.0, delta=0.15)
        for time in (1.0, 20.0, 39.0):
            self.assertGreater(bright_pixels(frames_at(path, [time], 1080, 1920)[0]), 8000,
                               f"the tracking lost the block at {time}s of a 40s clip")

    def test_silent_source_still_reframes(self):
        silent = os.path.join(self.work, "silent.mp4")
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                        "-i", "testsrc=duration=5:size=640x360:rate=15", silent], check=True)
        result = cut.run_export(silent, [{"id": "c1", "start": 0.0, "end": 5.0, "title": "no audio"}],
                                os.path.join(self.work, "silent"), aspect="1:1", framing="smart")
        path = os.path.join(os.path.join(self.work, "silent"), result["clips"][0]["file"])
        self.assertEqual(result["clips"][0]["status"], "done", result["clips"][0])
        self.assertEqual(cut.probe_size(path), (1080, 1080))
        streams = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type",
                                  "-of", "csv=p=0", path], capture_output=True, text=True).stdout
        self.assertNotIn("audio", streams)


if __name__ == "__main__":
    unittest.main()
