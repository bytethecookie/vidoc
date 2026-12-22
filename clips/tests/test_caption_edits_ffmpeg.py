"""Caption edits through the real ffmpeg/libass encode.

The Clips image is slimmed (no Tesseract), so the burned-in text is verified from the
pixels instead of by OCR: the caption must paint ink, and editing a word must change
exactly which pixels the caption paints. (In a full checkout with Tesseract installed the
optional `ocr()` helper below still reads the caption and prints what it sees.)

  docker run --rm --entrypoint python vidoc -m unittest clips.tests.test_caption_edits_ffmpeg
"""
from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

from vidoc import caption_edits, captions, cut
from vidoc_core.transcribe import Segment

WIDTH, HEIGHT = 1280, 720
CLIP_START, CLIP_END = 1.0, 4.0
WORDS = [(1.2, 1.6, "the"), (1.6, 2.4, "dashboard"), (2.4, 2.8, "glows")]
BACKGROUND = np.array([31, 42, 54])  # 0x1f2a36, the flat colour the test video is made of


def make_video(path: str, duration: float = 6.0) -> None:
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                    "-i", f"color=c=0x1f2a36:s={WIDTH}x{HEIGHT}:d={duration}:r=30", path], check=True)


def frame(path: str, seconds: float) -> np.ndarray:
    proc = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                           "-ss", f"{seconds:.3f}", "-i", path, "-frames:v", "1",
                           "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True)
    if proc.returncode != 0 or len(proc.stdout) < WIDTH * HEIGHT * 3:
        raise AssertionError(f"could not decode a frame: {proc.stderr[-200:]}")
    return np.frombuffer(proc.stdout[:WIDTH * HEIGHT * 3], dtype=np.uint8).reshape(HEIGHT, WIDTH, 3)


def caption_ink(path: str, seconds: float):
    """The pixels a caption paints: a boolean mask plus its bounding box."""
    picture = frame(path, seconds)
    mask = np.abs(picture.astype(int) - BACKGROUND).max(axis=2) > 40
    rows = np.nonzero(mask.any(axis=1))[0]
    cols = np.nonzero(mask.any(axis=0))[0]
    if not len(rows):
        return mask, None
    return mask, (int(rows.min()), int(rows.max()), int(cols.min()), int(cols.max()))


def ocr(path: str, seconds: float) -> str:
    """Read the lower band of the frame where a bottom caption sits. Returns "" when
    Tesseract is not installed (it is not in the slim Clips image)."""
    picture = frame(path, seconds)
    crop = Image.fromarray(picture[int(0.62 * HEIGHT):int(0.92 * HEIGHT)]).convert("L")
    crop = crop.resize((crop.width * 2, crop.height * 2), Image.LANCZOS)
    try:
        import pytesseract
        return pytesseract.image_to_string(crop).strip()
    except Exception:
        return ""


class EditBurnInTests(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="vidoc-edit-burn-")
        self.video = os.path.join(self.work, "source.mp4")
        make_video(self.video)
        self.segments = [Segment(1.0, 3.0, "the dashboard glows", WORDS)]

    def tearDown(self):
        import shutil
        shutil.rmtree(self.work, ignore_errors=True)

    def _export(self, records, name):
        directory = os.path.join(self.work, name)
        result = cut.run_export(self.video, [{"id": "c1", "start": CLIP_START, "end": CLIP_END,
                                             "title": "caption test"}],
                                directory, caption_style="box", segments=self.segments,
                                srt=True, edits=records)
        entry = result["clips"][0]
        if entry.get("srt"):
            entry["srt"] = os.path.join(directory, entry["srt"])
        return os.path.join(directory, entry["file"]), entry

    def test_an_edited_word_is_really_burned_into_the_picture(self):
        line = caption_edits.grouped_lines(self.segments, CLIP_START, CLIP_END, "box", WIDTH, HEIGHT)[0]
        record = caption_edits.make_record(self.segments, line["source_start"], line["source_end"], "Zanzibar")
        edited_clip, entry = self._export([record], "edited")
        plain_clip, _ = self._export([], "plain")
        self.assertEqual(cut.probe_size(edited_clip), (WIDTH, HEIGHT))
        self.assertGreater(entry["captions"], 0)

        edited_mask, edited_box = caption_ink(edited_clip, 1.4)
        plain_mask, plain_box = caption_ink(plain_clip, 1.4)
        self.assertIsNotNone(edited_box, "the edited caption painted no ink at all")
        self.assertIsNotNone(plain_box, "the unedited caption painted no ink at all")
        # the edit replaced the word, so the caption pixels themselves changed
        self.assertTrue((edited_mask != plain_mask).any(),
                        f"the edited caption rendered identically to the unedited one ({edited_box} vs {plain_box})")
        # a caption is drawn as one block: swapping a 19-character line for an 8-character
        # word changes how wide the ink is, it is not merely shifted
        edited_width = edited_box[3] - edited_box[2]
        plain_width = plain_box[3] - plain_box[2]
        self.assertGreater(abs(edited_width - plain_width), 10,
                           f"the caption ink did not change shape ({edited_width}px vs {plain_width}px)")
        text = ocr(edited_clip, 1.4)
        if text:
            print(f"  OCR of the edited caption frame (optional, tesseract present): {text!r}")
            self.assertIn("zanzibar", text.lower().replace(" ", ""))
            self.assertNotIn("dashboard", text.lower())

        with open(entry["srt"], encoding="utf-8") as handle:
            srt = handle.read()
        self.assertIn("Zanzibar", srt)
        self.assertNotIn("dashboard", srt)

    def test_the_unedited_export_still_says_dashboard(self):
        clip, entry = self._export([], "plain")
        mask, box = caption_ink(clip, 1.4)
        self.assertIsNotNone(box, "the box caption did not render at all")
        # the ink of the real caption must not be a solid rectangle: "the dashboard glows"
        # leaves gaps between words, so some pixels inside the box stay background
        top, bottom, left, right = box
        self.assertGreater(right - left, 200)
        self.assertFalse(mask[top:bottom + 1, left:right + 1].all(),
                         "the caption painted a solid block - nothing was rendered")
        with open(entry["srt"], encoding="utf-8") as handle:
            self.assertIn("dashboard", handle.read())
        text = ocr(clip, 1.4)
        if text:
            print(f"  OCR of the untouched caption frame (optional): {text!r}")
            self.assertIn("dashboard", text.lower())
            self.assertNotIn("zanzibar", text.lower())

    def test_a_deleted_line_leaves_no_caption_ink(self):
        line = caption_edits.grouped_lines(self.segments, CLIP_START, CLIP_END, "box", WIDTH, HEIGHT)[0]
        record = caption_edits.make_record(self.segments, line["source_start"], line["source_end"], "",
                                          deleted=True)
        clip, entry = self._export([record], "deleted")
        self.assertEqual(entry["captions"], 0)
        pixels = frame(clip, 1.4)
        self.assertLess(int(np.abs(pixels.astype(int) - BACKGROUND).max()), 40,
                        "a deleted caption still painted something")
        text = ocr(clip, 1.4)
        self.assertNotIn("dashboard", text.lower())

    def test_braces_in_the_edited_text_render_literally(self):
        line = caption_edits.grouped_lines(self.segments, CLIP_START, CLIP_END, "clean", WIDTH, HEIGHT)[0]
        record = caption_edits.make_record(self.segments, line["source_start"], line["source_end"],
                                          r"Zanzibar {\an8}")
        caps = captions.build_captions(self.segments, CLIP_START, CLIP_END, WIDTH, HEIGHT, "clean", [record])
        ass = captions.to_ass(caps, WIDTH, HEIGHT, "clean")
        self.assertIn(r"\{\\an8\}", ass)
        self.assertNotIn("{\\an8}", ass)
        clip, entry = self._export([record], "escape")
        mask, box = caption_ink(clip, 1.4)
        self.assertIsNotNone(box, "the escaped caption did not render at all")
        # the injected override did not move the text to the top of the frame
        self.assertGreater(box[0], int(0.5 * HEIGHT),
                           "{\\an8} jumped the caption to the top of the frame")


if __name__ == "__main__":
    unittest.main()
