"""Cutting and export tests. Everything runs with ffmpeg/ffprobe that are in the image;
no vendor, no network, no files outside the repo or a temp directory."""
from __future__ import annotations

import io
import os
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

from vidoc import cut

SAMPLE = str(Path(__file__).resolve().parent.parent.parent / "samples" / "demo.mp4")


def make_video(path: str, lavfi: str) -> None:
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", lavfi, path], check=True)


class CutTests(unittest.TestCase):
    def test_cut_is_frame_accurate_on_the_sample(self):
        with tempfile.TemporaryDirectory() as work:
            out = os.path.join(work, "piece.mp4")
            measured = cut.cut_clip(SAMPLE, 3.0, 8.0, out)
            self.assertTrue(os.path.exists(out))
            self.assertAlmostEqual(measured, 5.0, delta=0.15)
            probed = cut.probe_duration(out)
            self.assertAlmostEqual(probed, 5.0, delta=0.15)
            info = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                                   "-show_entries", "stream=codec_name,pix_fmt", "-of", "csv=p=0", out],
                                  capture_output=True, text=True).stdout.strip()
            self.assertIn("h264", info)
            self.assertIn("yuv420p", info)

    def test_cut_with_no_audio_track_works(self):
        with tempfile.TemporaryDirectory() as work:
            video = os.path.join(work, "silent.mp4")
            make_video(video, "testsrc=duration=30:size=320x240:rate=30")
            out = os.path.join(work, "silent-clip.mp4")
            measured = cut.cut_clip(video, 4.0, 12.0, out)
            self.assertAlmostEqual(measured, 8.0, delta=0.15)
            streams = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type",
                                      "-of", "csv=p=0", out], capture_output=True, text=True).stdout.strip()
            self.assertNotIn("audio", streams, "a silent source should not gain an audio track")

    def test_cut_keeps_the_source_resolution(self):
        with tempfile.TemporaryDirectory() as work:
            out = os.path.join(work, "clip.mp4")
            cut.cut_clip(SAMPLE, 1.0, 6.0, out)
            size = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                                   "-show_entries", "stream=width,height", "-of", "csv=p=0", out],
                                  capture_output=True, text=True).stdout.strip().split(",")
            source = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                                     "-show_entries", "stream=width,height", "-of", "csv=p=0", SAMPLE],
                                    capture_output=True, text=True).stdout.strip().split(",")
            self.assertEqual(size, source)

    def test_missing_or_bad_source_raises(self):
        with tempfile.TemporaryDirectory() as work:
            with self.assertRaises(ValueError):
                cut.cut_clip(os.path.join(work, "nope.mp4"), 1, 4, os.path.join(work, "out.mp4"))

    def test_validate_range_rejects_nonsense(self):
        with self.assertRaises(ValueError):
            cut.validate_range(10, 5, 60)
        with self.assertRaises(ValueError):
            cut.validate_range("abc", 5, 60)
        with self.assertRaises(ValueError):
            cut.validate_range(5, 5.4, 60)          # under one second
        with self.assertRaises(ValueError):
            cut.validate_range(0, 900, 1000)       # over the 600s ceiling
        self.assertEqual(cut.validate_range(5, 70, 60), (5.0, 60.0))   # clamped to the video
        self.assertEqual(cut.validate_range(-2, 10, 60), (0.0, 10.0))

    def test_filenames_are_safe_slugs(self):
        self.assertEqual(cut.clip_filename(1, "The salt thing is worth repeating!"), "01-the-salt-thing-is-worth-repeating.mp4")
        self.assertEqual(cut.clip_filename(12, "Two  things, and/or: more…"), "12-two-things-and-or-more.mp4")
        self.assertEqual(cut.clip_filename(3, ""), "03-clip.mp4")
        self.assertEqual(cut.clip_filename(3, "!!!"), "03-clip.mp4")
        self.assertEqual(cut.clip_filename(2, None, "c7"), "02-c7.mp4")
        self.assertEqual(cut.clip_filename(1, "a" * 200), "01-" + "a" * 40 + ".mp4")
        self.assertEqual(cut.clip_filename(1, "../../etc/passwd"), "01-etc-passwd.mp4")

    def test_safe_path_refuses_traversal(self):
        base = "/data/jobs/abc123"
        self.assertEqual(cut.safe_path(base, "exports", "ex1", "01-clip.mp4"), "/data/jobs/abc123/exports/ex1/01-clip.mp4")
        with self.assertRaises(ValueError):
            cut.safe_path(base, "exports", "..", "..", "etc", "passwd")
        with self.assertRaises(ValueError):
            cut.safe_path(base, "/etc/passwd")
        with self.assertRaises(ValueError):
            cut.safe_path(base, "exports", "ex1", "bad name.mp4")

    def test_zip_contains_the_cut_files_uncompressed(self):
        with tempfile.TemporaryDirectory() as work:
            first = os.path.join(work, "01-first.mp4")
            second = os.path.join(work, "02-second.mp4")
            cut.cut_clip(SAMPLE, 1.0, 4.0, first)
            cut.cut_clip(SAMPLE, 6.0, 9.0, second)
            archive = os.path.join(work, "clips.zip")
            count = cut.write_zip(work, archive)
            self.assertEqual(count, 2)
            with zipfile.ZipFile(archive) as handle:
                names = handle.namelist()
                self.assertEqual(sorted(names), ["01-first.mp4", "02-second.mp4"])
                self.assertTrue(all(item.compress_type == zipfile.ZIP_STORED for item in handle.infolist()))
                self.assertEqual(len(handle.read("01-first.mp4")), os.path.getsize(first))

    def test_run_export_reports_each_clip(self):
        with tempfile.TemporaryDirectory() as work:
            stages = []
            result = cut.run_export(SAMPLE, [
                {"id": "c1", "start": 1.0, "end": 5.0, "title": "Opening"},
                {"id": "c2", "start": 999.0, "end": 1005.0, "title": "Out of range"},
            ], os.path.join(work, "exports"), progress_cb=lambda done, total, cid: stages.append((done, total, cid)))
            self.assertEqual(len(result["clips"]), 2)
            self.assertEqual(result["clips"][0]["status"], "done")
            self.assertEqual(result["clips"][1]["status"], "failed")
            self.assertTrue(result["clips"][1]["error"])
            self.assertFalse(os.path.exists(os.path.join(work, "exports", "02-out-of-range.mp4")))
            self.assertEqual(stages[-1], (2, 2, "c2"))
            self.assertTrue(os.path.exists(os.path.join(work, "exports", "01-opening.mp4")))


if __name__ == "__main__":
    unittest.main()
