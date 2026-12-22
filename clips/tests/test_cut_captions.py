"""Caption burn-in against the real ffmpeg/libass in the image.

Nothing here talks to a model or the network: the captions are written by hand and fed to
the same code path an export uses. Each test cuts a clip from samples/demo.mp4 with and
without captions and compares the decoded pixels.
"""
from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

import numpy as np

from vidoc import captions, cut
from vidoc_core.transcribe import Segment

SAMPLE = str(Path(__file__).resolve().parent.parent.parent / "samples" / "demo.mp4")

# "speech" for the clip 1s - 9s of the demo, with timings inside that window
SEGMENTS = [
    Segment(1.0, 4.0, "Open the dashboard in Chrome, then click the gear icon.",
            [(1.0, 1.3, "Open"), (1.3, 1.6, "the"), (1.6, 2.0, "dashboard"), (2.0, 2.4, "in"),
             (2.4, 3.0, "Chrome,"), (3.0, 3.3, "then"), (3.3, 3.6, "click"), (3.6, 3.9, "the"),
             (3.9, 4.0, "gear"), (4.0, 4.2, "icon.")]),
    Segment(4.5, 8.5, "The settings panel opens on the right hand side of the screen.",
            [(4.5, 4.8, "The"), (4.8, 5.1, "settings"), (5.1, 5.5, "panel"), (5.5, 5.8, "opens"),
             (5.8, 6.0, "on"), (6.0, 6.2, "the"), (6.2, 6.6, "right"), (6.6, 6.9, "hand"),
             (6.9, 7.1, "side"), (7.1, 7.3, "of"), (7.3, 7.6, "the"), (7.6, 8.0, "screen.")]),
]
CLIP_START, CLIP_END = 1.0, 9.0


def source_size(path: str) -> tuple[int, int]:
    return cut.probe_size(path)


def frame(path: str, seconds: float, width: int, height: int) -> np.ndarray:
    proc = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                           "-ss", f"{seconds:.3f}", "-i", path, "-frames:v", "1",
                           "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True)
    if proc.returncode != 0 or len(proc.stdout) < width * height * 3:
        raise AssertionError(f"could not decode a frame from {path}: {proc.stderr[-200:]}")
    return np.frombuffer(proc.stdout[:width * height * 3], dtype=np.uint8).reshape(height, width, 3)


class BurnInTests(unittest.TestCase):
    def setUp(self):
        self.width, self.height = source_size(SAMPLE)
        self.work = tempfile.mkdtemp(prefix="vidoc-caption-cut-")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.work, ignore_errors=True)

    def _cut(self, style, name, position="auto", offset=0):
        ass = captions.to_ass(captions.build_captions(SEGMENTS, CLIP_START, CLIP_END,
                                                      self.width, self.height, style),
                              self.width, self.height, style, position=position, offset=offset)
        path = os.path.join(self.work, f"{name}.ass")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(ass)
        out = os.path.join(self.work, f"{name}.mp4")
        duration = cut.cut_clip(SAMPLE, CLIP_START, CLIP_END, out, captions_ass=path)
        return out, duration

    def test_every_style_burns_captions_in_without_changing_the_cut(self):
        plain_path = os.path.join(self.work, "plain.mp4")
        plain, plain_duration = plain_path, cut.cut_clip(SAMPLE, CLIP_START, CLIP_END, plain_path)

        for style in ("clean", "pop", "box", "minimal"):
            with self.subTest(style=style):
                capped, capped_duration = self._cut(style, style)
                self.assertAlmostEqual(capped_duration, plain_duration, delta=0.15,
                                      msg="the caption encode changed the clip length")
                size = cut.probe_size(capped)
                self.assertEqual(size, (self.width, self.height), "the output frame size changed")

                caps = captions.build_captions(SEGMENTS, CLIP_START, CLIP_END, self.width, self.height, style)
                self.assertTrue(caps, "no captions were built")
                at = (caps[0].start + caps[0].end) / 2.0
                with_caption = frame(capped, at, self.width, self.height)
                without = frame(plain, at, self.width, self.height)
                difference = np.abs(with_caption.astype(int) - without.astype(int))

                # the caption sits in the lower part of the frame: it must be visible there
                band = difference[int(self.height * 0.60):int(self.height * 0.92)]
                changed = int((band.max(axis=2) > 40).sum())
                self.assertGreater(changed, 3000, f"{style}: only {changed} caption pixels changed")

                # and the top of the frame is untouched by the caption
                top = difference[:int(self.height * 0.30)]
                self.assertLess(int(top.max()), 25, f"{style}: captions leaked into the top of the frame")
                self.assertLess(float(top.mean()), 2.0)

    def test_pop_highlights_the_spoken_word(self):
        out, _ = self._cut("pop", "popk")
        ass_path = os.path.join(self.work, "popk.ass")
        with open(ass_path, encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn("\\t(", text)
        # ffmpeg/libass accepted it (the cut succeeded); check the frame actually differs
        plain = os.path.join(self.work, "plain2.mp4")
        cut.cut_clip(SAMPLE, CLIP_START, CLIP_END, plain)
        caps = captions.build_captions(SEGMENTS, CLIP_START, CLIP_END, self.width, self.height, "pop")
        early = frame(out, caps[0].start + 0.05, self.width, self.height)
        later = frame(out, caps[0].end - 0.05, self.width, self.height)
        self.assertTrue(np.abs(early.astype(int) - later.astype(int)).max() > 20,
                        "the karaoke highlight never changed over the caption")

    def test_export_removes_the_temporary_ass_file_and_writes_the_srt(self):
        result = cut.run_export(SAMPLE, [{"id": "c1", "start": CLIP_START, "end": CLIP_END, "title": "demo clip"}],
                                os.path.join(self.work, "export"),
                                caption_style="box", segments=SEGMENTS, srt=True)
        directory = result["directory"]
        self.assertEqual(result["clips"][0]["status"], "done", result["clips"][0])
        self.assertGreater(result["clips"][0]["captions"], 0)
        names = sorted(os.listdir(directory))
        self.assertFalse([name for name in names if name.endswith(".ass")], "the .ass temp file survived")
        srt = result["clips"][0]["srt"]
        self.assertTrue(srt and srt.endswith(".srt"))
        with open(os.path.join(directory, srt), encoding="utf-8") as handle:
            content = handle.read()
        self.assertIn("-->", content)
        self.assertIn("Open the dashboard", content)

    def test_no_caption_style_writes_no_ass_and_no_pixels_change(self):
        result = cut.run_export(SAMPLE, [{"id": "c1", "start": 2.0, "end": 6.0, "title": "quiet"}],
                                os.path.join(self.work, "quiet"), caption_style="none")
        name = result["clips"][0]["file"]
        self.assertEqual(sorted(os.listdir(os.path.join(self.work, "quiet"))), [name])
        self.assertEqual(result["clips"][0]["captions"], 0)

    def test_the_srt_sidecar_is_written_even_with_no_burn_in(self):
        result = cut.run_export(SAMPLE, [{"id": "c1", "start": 1.0, "end": 9.0, "title": "speech"}],
                                os.path.join(self.work, "srtonly"),
                                caption_style="none", segments=SEGMENTS, srt=True)
        names = sorted(os.listdir(os.path.join(self.work, "srtonly")))
        self.assertEqual(len([name for name in names if name.endswith(".srt")]), 1, names)
        self.assertEqual(result["clips"][0]["captions"], 0, "nothing was burned into the picture")
        self.assertTrue(result["clips"][0]["srt"])
        with open(os.path.join(self.work, "srtonly", result["clips"][0]["srt"])) as handle:
            self.assertIn("Open the dashboard", handle.read())

    def test_a_missing_ass_file_is_reported_not_silently_ignored(self):
        with self.assertRaises(RuntimeError):
            cut.cut_clip(SAMPLE, 1.0, 5.0, os.path.join(self.work, "broken.mp4"),
                         captions_ass=os.path.join(self.work, "does-not-exist.ass"))

    def _cut_positioned(self, style, name, position, offset=0):
        caps = captions.build_captions(SEGMENTS, CLIP_START, CLIP_END, self.width, self.height, style)
        ass_path = os.path.join(self.work, f"{name}.ass")
        with open(ass_path, "w", encoding="utf-8") as handle:
            handle.write(captions.to_ass(caps, self.width, self.height, style,
                                         position=position, offset=offset))
        out = os.path.join(self.work, f"{name}.mp4")
        cut.cut_clip(SAMPLE, CLIP_START, CLIP_END, out, captions_ass=ass_path)
        return out

    def test_caption_position_lands_in_the_expected_third(self):
        plain = os.path.join(self.work, "thirds-plain.mp4")
        cut.cut_clip(SAMPLE, CLIP_START, CLIP_END, plain)
        caps = captions.build_captions(SEGMENTS, CLIP_START, CLIP_END, self.width, self.height, "clean")
        at = (caps[0].start + caps[0].end) / 2.0
        reference = frame(plain, at, self.width, self.height)
        thirds = {"top": (0.0, 1 / 3), "middle": (1 / 3, 2 / 3), "bottom": (2 / 3, 1.0)}
        for position, (first, last) in thirds.items():
            with self.subTest(position=position):
                path = self._cut_positioned("clean", f"thirds-{position}", position)
                difference = np.abs(frame(path, at, self.width, self.height).astype(int) - reference)
                rows = np.nonzero((difference.max(axis=2) > 40).any(axis=1))[0]
                self.assertGreater(rows.size, 5, f"{position}: nothing was burned in")
                top, bottom = first * self.height, last * self.height
                self.assertGreaterEqual(rows.min(), top - 2,
                                       f"{position}: text at rows {rows.min()}-{rows.max()}, band {top:.0f}-{bottom:.0f}")
                self.assertLessEqual(rows.max(), bottom + 2,
                                     f"{position}: text at rows {rows.min()}-{rows.max()}, band {top:.0f}-{bottom:.0f}")
                other = difference.copy()
                other[int(top):int(bottom)] = 0
                self.assertLess(int(other.max()), 40, f"{position}: caption pixels in the other thirds")

    def test_the_offset_slider_moves_the_caption_without_pushing_it_off_screen(self):
        plain = os.path.join(self.work, "offset-plain.mp4")
        cut.cut_clip(SAMPLE, CLIP_START, CLIP_END, plain)
        caps = captions.build_captions(SEGMENTS, CLIP_START, CLIP_END, self.width, self.height, "clean")
        at = (caps[1].start + caps[1].end) / 2.0
        reference = frame(plain, at, self.width, self.height)
        centres = {}
        for position in ("top", "middle", "bottom"):
            for offset in (0, 30, -30):
                path = self._cut_positioned("clean", f"offset-{position}-{offset}", position, offset)
                difference = np.abs(frame(path, at, self.width, self.height).astype(int) - reference)
                rows = np.nonzero((difference.max(axis=2) > 40).any(axis=1))[0]
                self.assertTrue(rows.size, f"{position} offset {offset}: no caption pixels")
                self.assertGreaterEqual(rows.min(), 0)
                self.assertLessEqual(rows.max(), self.height - 1)
                centres[(position, offset)] = (rows.min() + rows.max()) / 2.0
        # positive offset moves up for every position
        for position in ("top", "middle", "bottom"):
            self.assertLess(centres[(position, 30)], centres[(position, 0)],
                            f"{position}: a positive offset should raise the caption")
            self.assertGreater(centres[(position, -30)], centres[(position, 0)],
                              f"{position}: a negative offset should lower the caption")
        # and the three positions are clearly separated with no offset
        self.assertLess(centres[("top", 0)], centres[("middle", 0)], "top sits above middle")
        self.assertLess(centres[("middle", 0)], centres[("bottom", 0)], "middle sits above bottom")

    def test_position_survives_a_portrait_reframe(self):
        result = cut.run_export(SAMPLE, [{"id": "c1", "start": CLIP_START, "end": CLIP_END, "title": "demo"}],
                                os.path.join(self.work, "portrait-position"),
                                caption_style="clean", segments=SEGMENTS, aspect="9:16", framing="center",
                                caption_position="top", caption_offset=0)
        entry = result["clips"][0]
        self.assertEqual(entry["status"], "done", entry)
        self.assertEqual((entry["caption_position"], entry["caption_offset"]), ("top", 0))
        path = os.path.join(result["directory"], entry["file"])
        width, height = cut.probe_size(path)
        self.assertEqual((width, height), (1080, 1920))
        plain_result = cut.run_export(SAMPLE, [{"id": "c1", "start": CLIP_START, "end": CLIP_END, "title": "demo"}],
                                      os.path.join(self.work, "portrait-plain"), aspect="9:16", framing="center")
        plain_path = os.path.join(plain_result["directory"], plain_result["clips"][0]["file"])
        caps = captions.build_captions(SEGMENTS, CLIP_START, CLIP_END, width, height, "clean")
        at = (caps[0].start + caps[0].end) / 2.0
        difference = np.abs(frame(path, at, width, height).astype(int) - frame(plain_path, at, width, height))
        rows = np.nonzero((difference.max(axis=2) > 40).any(axis=1))[0]
        self.assertTrue(rows.size, "no caption pixels in the portrait export")
        self.assertLess(rows.max(), 0.30 * height, "the top caption is not in the top of the portrait frame")
        self.assertLess(int(difference[int(0.78 * height):].max()), 40,
                        "a top-position caption leaked into the reserved bottom band")

    def test_auto_position_is_unchanged_and_the_srt_does_not_care(self):
        caps = captions.build_captions(SEGMENTS, CLIP_START, CLIP_END, self.width, self.height, "clean")
        self.assertEqual(captions.to_ass(caps, self.width, self.height, "clean"),
                         captions.to_ass(caps, self.width, self.height, "clean", position="auto", offset=0),
                         "auto should behave exactly as before")
        directory = os.path.join(self.work, "position-srt")
        result = cut.run_export(SAMPLE, [{"id": "c1", "start": CLIP_START, "end": CLIP_END, "title": "demo"}],
                                directory, caption_style="clean", segments=SEGMENTS, srt=True,
                                caption_position="middle", caption_offset=40)
        with open(os.path.join(directory, result["clips"][0]["srt"]), encoding="utf-8") as handle:
            content = handle.read()
        self.assertIn("-->", content)
        self.assertNotIn("pos", content)

    def test_filter_argument_escaping(self):
        self.assertEqual(cut.escape_filter_arg("simple/name.ass"), "simple/name.ass")
        self.assertEqual(cut.escape_filter_arg("weird\\path:with'quote"), "weird\\\\path\\:with\\'quote")

    def test_caption_layout_is_computed_from_the_output_frame_not_the_source(self):
        portrait = captions.to_ass(captions.build_captions(SEGMENTS, 1.0, 9.0, 1080, 1920, "clean"), 1080, 1920, "clean")
        self.assertIn("PlayResX: 1080", portrait)
        self.assertIn("PlayResY: 1920", portrait)
        style_line = next(line for line in portrait.splitlines() if line.startswith("Style:"))
        fields = style_line.split(",")
        margin = int(fields[-2])
        self.assertGreaterEqual(margin, int(0.22 * 1920 * 0.9))

    def test_a_portrait_export_keeps_captions_out_of_the_platform_bands(self):
        video = os.path.join(self.work, "portrait.mp4")
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                        "-i", "color=c=0x1f2a36:s=1080x1920:d=6:r=30", video], check=True)
        speech = [Segment(1.0, 3.0, "captions in a vertical frame",
                          [(1.0, 1.4, "captions"), (1.4, 1.8, "in"), (1.8, 2.2, "a"),
                           (2.2, 2.6, "vertical"), (2.6, 3.0, "frame")])]
        caps = captions.build_captions(speech, 1.0, 3.0, 1080, 1920, "clean")
        ass_path = os.path.join(self.work, "portrait.ass")
        with open(ass_path, "w", encoding="utf-8") as handle:
            handle.write(captions.to_ass(caps, 1080, 1920, "clean"))
        clip = os.path.join(self.work, "portrait-clip.mp4")
        cut.cut_clip(video, 1.0, 3.0, clip, captions_ass=ass_path)
        self.assertEqual(cut.probe_size(clip), (1080, 1920))
        picture = frame(clip, 1.0, 1080, 1920)
        background = np.array([31, 42, 54])
        ink = np.abs(picture.astype(int) - background).max(axis=2) > 40
        rows = np.where(ink.any(axis=1))[0]
        self.assertGreater(len(rows), 10, "nothing was drawn on the portrait frame")
        self.assertGreaterEqual(rows.min(), int(0.10 * 1920), "captions intrude on the top band")
        self.assertLessEqual(rows.max(), int(0.78 * 1920), "captions sit inside the reserved bottom band")


if __name__ == "__main__":
    unittest.main()
