"""The /convert job reports its stages in the background, so no request blocks.

  python -m unittest docs.tests.test_convert_stages
"""
from __future__ import annotations

import json
import os
import shutil
import threading
import time
import unittest
import urllib.request
from pathlib import Path

JOB_DIR = "/tmp/vidoc-docs-jobs"
HISTORY = "/tmp/vidoc-docs-stage-history.json"
os.environ["VIDOC_JOBS"] = JOB_DIR
os.environ["VIDOC_DOCS_HISTORY"] = HISTORY
os.environ["VIDOC_CONFIG"] = "/tmp/vidoc-docs-stage-settings.json"
os.environ["VIDOC_PROVIDER"] = "stub"
os.environ["VIDOC_WHISPER_MODEL"] = "none"

import uvicorn  # noqa: E402
from vidoc_docs.server import app  # noqa: E402

BASE = "http://127.0.0.1:8127"
SAMPLE = str(Path(__file__).resolve().parent.parent.parent / "samples" / "demo.mp4")
STAGES = ["keyframes", "transcript", "regions", "writing", "cropping", "rendering"]


def post(path, multipart):
    boundary = "----vidocstage"
    parts = []
    for name, value in multipart.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="video"; filename="demo.mp4"\r\nContent-Type: video/mp4\r\n\r\n'.encode())
    parts.append(open(SAMPLE, "rb").read())
    parts.append(f"\r\n--{boundary}--\r\n".encode())
    body = b"".join(parts)
    handle = urllib.request.Request(BASE + path, data=body, method="POST",
                                    headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(handle, timeout=60) as response:
        return json.loads(response.read() or b"{}")


class ConvertStageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        shutil.rmtree(JOB_DIR, ignore_errors=True)
        if os.path.exists(HISTORY):
            os.remove(HISTORY)
        cls.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=8127, log_level="error"))
        cls.thread = threading.Thread(target=cls.server.run, daemon=True)
        cls.thread.start()
        for _ in range(200):
            if cls.server.started:
                break
            time.sleep(0.05)

    @classmethod
    def tearDownClass(cls):
        cls.server.should_exit = True
        cls.thread.join(timeout=10)
        shutil.rmtree(JOB_DIR, ignore_errors=True)

    def test_convert_answers_at_once_and_reports_the_stages(self):
        started = time.time()
        answer = post("/convert", {"doc_type": "quickstart", "title": "Stage test"})
        self.assertLess(time.time() - started, 10, "POST /convert blocked on the pipeline")
        self.assertEqual(answer["state"], "running", answer)
        job = answer["job"]

        seen = []
        final = None
        for _ in range(200):
            state = json.loads(urllib.request.urlopen(BASE + f"/convert/{job}", timeout=20).read())
            if state.get("stage") and state["stage"] not in seen:
                seen.append(state["stage"])
            if state["state"] != "running":
                final = state
                break
            time.sleep(0.5)

        self.assertEqual(final["state"], "done", final)
        self.assertEqual(final["stages_seen"], STAGES + ["done"], f"the pipeline never reported every stage: {final['stages_seen']}")
        self.assertGreater(final["percent"], 0)
        self.assertGreater(final["steps"], 0)
        self.assertGreater(final["crops"], 0)
        self.assertTrue(final["outputs"].get("markdown"))

        # the stage state is on disk, so the UI can reopen an old run
        state_file = os.path.join(JOB_DIR, job, "work", "run_state.json")
        self.assertTrue(os.path.exists(state_file))
        with open(state_file) as handle:
            saved = json.load(handle)
        self.assertEqual(saved["state"], "done")

        history = json.loads(urllib.request.urlopen(BASE + "/history", timeout=20).read())
        self.assertEqual(history[0]["job"], job)
        self.assertEqual(history[0]["type"], "document")

        # every advertised download really exists and is not empty
        for fmt, magic in (("markdown", b"#"), ("html", b"<!doctype"), ("pdf", b"%PDF"), ("docx", b"PK")):
            body = urllib.request.urlopen(BASE + f"/download/{job}/{fmt}", timeout=20).read()
            self.assertGreater(len(body), 200, f"{fmt} download is empty")
            self.assertTrue(body[:len(magic)] == magic, f"{fmt} has the wrong magic bytes")

    def test_unknown_job_reports_404(self):
        try:
            urllib.request.urlopen(BASE + "/convert/never", timeout=10)
            self.fail("a job that never existed answered")
        except urllib.error.HTTPError as error:
            self.assertEqual(error.code, 404)

    def test_sync_flag_keeps_the_old_one_shot_behaviour(self):
        answer = post("/convert", {"doc_type": "quickstart", "title": "Sync test", "sync": "1"})
        self.assertNotIn("state", answer)
        self.assertIn("steps", answer)
        self.assertTrue(os.path.exists(os.path.join(JOB_DIR, answer["job"], "document.md")))


if __name__ == "__main__":
    import urllib.error

    unittest.main()
