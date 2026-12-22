"""`python -m vidoc.cli` is Clips-only now: the mode switch and the documentation flags
are gone, all clip flags remain. Run offline (stub provider, no Whisper)."""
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
    return subprocess.run([sys.executable, "-m", "vidoc.cli", *args],
                          capture_output=True, text=True, timeout=300)


class ClipsCliTests(unittest.TestCase):
    def test_help_keeps_every_clips_flag(self):
        result = run_cli("--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        for flag in ("--serve", "--port", "-o", "--out", "--settings", "--provider", "--model",
                    "--api-key", "--base-url", "--ollama-url", "--cli", "--clips", "--clip-min",
                    "--clip-max", "--brief", "--whisper", "--fps", "--names-terms",
                    "--chunk-chars", "--accent"):
            self.assertIn(flag, result.stdout, f"{flag} disappeared from the clips CLI")
        self.assertIn("Find, cut, caption and reframe", result.stdout)

    def test_the_documentation_flags_are_gone(self):
        options = set(re.findall(r"--([a-z][a-z-]*)", run_cli("--help").stdout))
        for flag in ("mode", "doc-type", "title", "style", "max-frames", "vision", "formats",
                     "padding"):
            self.assertNotIn(flag, options, f"the clips CLI still offers --{flag}")
        self.assertIn("model", options)  # the flag --mode would have collided with this one

    def test_a_video_is_still_required_without_serve(self):
        result = run_cli()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("a video file is required", result.stderr)

    def test_clips_mode_finds_clips_and_writes_thumbs(self):
        with tempfile.TemporaryDirectory() as out:
            result = run_cli(SAMPLE, "-o", out, "--clips", "3", "--clip-min", "5",
                             "--clip-max", "30", "--provider", "stub", "--whisper", "none")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("clips=", result.stdout)
            self.assertTrue(Path(out, "clips", "thumbs").exists())

    def test_docs_mode_is_not_available_from_this_cli(self):
        with tempfile.TemporaryDirectory() as out:
            result = run_cli(SAMPLE, "-o", out, "--doc-type", "runbook")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("unrecognized arguments", result.stderr)


if __name__ == "__main__":
    unittest.main()
