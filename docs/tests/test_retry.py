"""Auth-expiry classification and stage caching for retries. The CLIs here are
fixture strings / stub commands, never the real Claude, Codex or Gemini."""
import os
import tempfile
import unittest
from unittest.mock import patch
from PIL import Image

from vidoc_core import providers
from vidoc_docs import pipeline
from vidoc_core.frame_extractor import Frame
from vidoc_core.providers import AuthExpired, CLIProvider, availability, looks_like_auth_failure
from vidoc_docs.regions import Region
from vidoc_docs.settings import DocsSettings
from vidoc_core.transcribe import Segment

# patterns we expect from a dead subscription session (UNVERIFIED against the real CLIs)
AUTH_FAILURES = [
    "401 Unauthorized: please log in to continue",
    "Error: token expired, run claude auth login",
    "Please log in with `claude login` first",
    "anthropic: 403 forbidden - session expired",
    "not logged in; run 'codex login'",
]

PLAIN_FAILURES = [
    "claude -p failed: model 'gpt-4o' not found",
    "ffmpeg exited with code 1 while decoding audio",
    "Traceback: OSError: no such file 'prompt.txt'",
    "npm ERR! ECONNRESET while fetching a package",
    "opencv: unexpected array shape (720, 1280, 4)",
]


class FakeProc:
    def __init__(self, stdout="", stderr="", returncode=0):
        self.stdout, self.stderr, self.returncode = stdout, stderr, returncode


class AuthExpiredTests(unittest.TestCase):
    def _generate(self, stdout, stderr, returncode):
        provider = CLIProvider("claude -p")
        with patch.object(providers.subprocess, "run",
                         lambda *args, **kwargs: FakeProc(stdout, stderr, returncode)):
            return provider.generate("{}")

    def test_auth_failures_raise_authexpired(self):
        for text in AUTH_FAILURES:
            with self.assertRaises(AuthExpired) as caught:
                self._generate("", text, 1)
            self.assertEqual(caught.exception.kind, "auth")
            self.assertTrue(looks_like_auth_failure(text))

    def test_ordinary_failures_are_not_auth(self):
        for text in PLAIN_FAILURES:
            with self.assertRaises(RuntimeError) as caught:
                self._generate("", text, 1)
            self.assertFalse(isinstance(caught.exception, AuthExpired), f"misclassified: {text}")
            self.assertFalse(looks_like_auth_failure(text))

    def test_empty_output_with_a_login_hint_is_auth(self):
        with self.assertRaises(AuthExpired):
            self._generate("", "please log in to continue", 0)

    def test_normal_output_is_returned(self):
        self.assertEqual(self._generate("# Guide\n\n- one step", "", 0), "# Guide\n\n- one step")

    def test_missing_cli_points_at_the_install_volume(self):
        settings = DocsSettings(provider="claude", cli_command="definitely-not-installed-cli")
        with patch("vidoc_core.providers.shutil.which", lambda name: None), \
             patch("vidoc_core.providers.os.path.exists", lambda path: False):
            message = availability(settings)
        self.assertIn("/opt/cli", message)
        self.assertIn("Install CLI in container", message)


class StageCacheTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp(prefix="vidoc-stage")
        self.frames = []
        for index in (1, 2):
            path = os.path.join(self.directory, f"F{index}.png")
            Image.new("RGB", (160, 100), (240, 240, 240)).save(path)
            self.frames.append(Frame(index, index * 2.0, path, 160, 100))
        self.segments = [Segment(0.0, 4.0, "click the gear icon")]
        self.regions = [Region("F1R1", 1, (10, 10, 60, 40), "gear menu", "ocr")]

    def tearDown(self):
        import shutil
        shutil.rmtree(self.directory, ignore_errors=True)

    def test_resume_reuses_keyframes_transcript_and_ocr(self):
        calls = {"frames": 0, "transcribe": 0, "regions": 0}

        def extract_frames(*args, **kwargs):
            calls["frames"] += 1
            return self.frames

        def transcribe(*args, **kwargs):
            calls["transcribe"] += 1
            return self.segments

        def detect_regions(*args, **kwargs):
            calls["regions"] += 1
            return self.regions

        out_dir = os.path.join(self.directory, "out")
        settings = DocsSettings(provider="stub", whisper_model="none")
        video = os.path.join(self.directory, "input.mp4")
        with patch.object(pipeline, "extract_frames", extract_frames), \
             patch.object(pipeline, "transcribe", transcribe), \
             patch.object(pipeline, "detect_regions", detect_regions):
            first = pipeline.run(video, out_dir, settings)
            second = pipeline.run(video, out_dir, settings, resume=True)

        self.assertEqual(calls, {"frames": 1, "transcribe": 1, "regions": 1})
        self.assertFalse(first["resumed"])
        self.assertTrue(second["resumed"])
        self.assertEqual(second["stages_reused"], ["keyframes", "transcript", "ocr"])
        self.assertEqual((first["steps"], first["crops"]), (second["steps"], second["crops"]))
        self.assertTrue(os.path.exists(os.path.join(out_dir, "work", "stage.json")))

    def test_resume_falls_back_when_the_cached_frames_are_gone(self):
        out_dir = os.path.join(self.directory, "out")
        work = os.path.join(out_dir, "work")
        os.makedirs(work, exist_ok=True)
        pipeline._save_stage(work, self.frames, self.segments, self.regions)
        for frame in self.frames:
            os.remove(frame.path)
        self.assertIsNone(pipeline._load_stage(os.path.join(out_dir, "work")))
        self.assertEqual(pipeline._load_stage("no-such-dir"), None)


if __name__ == "__main__":
    unittest.main()
