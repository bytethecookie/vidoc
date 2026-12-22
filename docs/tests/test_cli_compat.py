"""`python -m vidoc_docs.cli` is the documentation CLI: the old docs flags, no mode
switch, no clip flags. Runs offline (stub provider, Whisper disabled)."""
from __future__ import annotations

import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
SAMPLE = str(REPO / "samples" / "demo.mp4")


def run_cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "vidoc_docs.cli", *args],
                          capture_output=True, text=True, timeout=300)


class DocsCliTests(unittest.TestCase):
    def test_help_keeps_every_documentation_flag(self):
        result = run_cli("--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        for flag in ("--serve", "--port", "-o", "--out", "--settings", "--provider", "--model",
                    "--api-key", "--base-url", "--ollama-url", "--cli", "--doc-type", "--title",
                    "--style", "--whisper", "--padding", "--fps", "--max-frames", "--vision",
                    "--formats", "--crop-mode"):
            self.assertIn(flag, result.stdout, f"{flag} disappeared from the docs CLI")
        self.assertIn("Turn a video into documentation", result.stdout)

    def test_the_clip_flags_are_gone(self):
        options = set(re.findall(r"--([a-z][a-z-]*)", run_cli("--help").stdout))
        for flag in ("mode", "clips", "clip-min", "clip-max", "brief", "chunk-chars", "accent",
                     "names-terms"):
            self.assertNotIn(flag, options, f"the docs CLI still offers --{flag}")

    def test_a_video_is_still_required_without_serve(self):
        result = run_cli()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("a video file is required", result.stderr)

    def test_docs_mode_writes_the_document(self):
        with tempfile.TemporaryDirectory() as out:
            result = run_cli(SAMPLE, "-o", out, "--provider", "stub", "--whisper", "none",
                             "--doc-type", "quickstart", "--formats", "markdown")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("frames=", result.stdout)
            self.assertTrue(Path(out, "document.md").exists())

    def test_crop_mode_reaches_the_pipeline(self):
        from PIL import Image

        def asset_sizes(destination: Path) -> list[tuple[int, int]]:
            sizes = []
            for path in sorted((destination / "assets").iterdir()):
                with Image.open(path) as image:
                    sizes.append(image.size)
            return sizes

        with tempfile.TemporaryDirectory() as tight, tempfile.TemporaryDirectory() as wide:
            result = run_cli(SAMPLE, "-o", wide, "--provider", "stub", "--whisper", "none",
                             "--crop-mode", "highlight", "--formats", "markdown")
            self.assertEqual(result.returncode, 0, result.stderr)
            with Image.open(next((Path(wide) / "work" / "frames").iterdir())) as source:
                frame = source.size
            highlight = asset_sizes(Path(wide))
            self.assertTrue(highlight, "highlight mode wrote no figures")
            for size in highlight:
                self.assertEqual(size, frame, f"{size} is a tight crop, not the whole frame")

            run_cli(SAMPLE, "-o", tight, "--provider", "stub", "--whisper", "none",
                    "--formats", "markdown")
            cropped = asset_sizes(Path(tight))
            self.assertTrue(cropped, "the default crop mode wrote no figures")
            self.assertTrue(all(w * h < frame[0] * frame[1] for w, h in cropped),
                            "the default crop mode kept whole frames")

    def test_doc_type_choices_are_the_pipeline_ones(self):
        from vidoc_docs.doc import DOC_TYPES

        result = run_cli("--help")
        for doc_type in sorted(DOC_TYPES):
            self.assertIn(doc_type, result.stdout)


if __name__ == "__main__":
    unittest.main()
