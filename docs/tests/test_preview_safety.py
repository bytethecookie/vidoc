"""The inline document preview must not execute markup that a model produced.

Two layers: markdown_to_html escapes text and quotes attribute values, and the preview
endpoint is served with a CSP that forbids script; the UI puts it in a sandboxed iframe.

  python -m unittest docs.tests.test_preview_safety
"""
from __future__ import annotations

import json
import os
import shutil
import threading
import urllib.error
import time
import unittest
import urllib.request

JOB_DIR = "/tmp/vidoc-docs-jobs"
os.environ["VIDOC_JOBS"] = JOB_DIR
os.environ["VIDOC_DOCS_HISTORY"] = "/tmp/vidoc-docs-preview-history.json"
os.environ["VIDOC_DOCS_CONFIG"] = "/tmp/vidoc-docs-preview-settings.json"

import uvicorn  # noqa: E402
from vidoc_docs.render import markdown_to_html, parse_blocks, safe_source  # noqa: E402
from vidoc_docs.server import app  # noqa: E402

BASE = "http://127.0.0.1:8126"

MARKDOWN = """# Sample runbook

<script>alert('pwned')</script>
<img src=x onerror="alert(1)">
![inject](" onerror="alert(2))
![legit](javascript:alert(3))
- click the gear
"""


class PreviewSafetyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        shutil.rmtree(JOB_DIR, ignore_errors=True)
        cls.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=8126, log_level="error"))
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

    def _preview(self, job_id: str):
        handle = urllib.request.Request(BASE + f"/runs/{job_id}/preview")
        with urllib.request.urlopen(handle, timeout=20) as response:
            return response.headers, response.read().decode()

    def test_markup_in_the_markdown_is_escaped_before_it_reaches_the_browser(self):
        body = markdown_to_html(parse_blocks(MARKDOWN), "Title", "meta")
        self.assertIn("&lt;script&gt;alert(&#x27;pwned&#x27;)&lt;/script&gt;", body)
        self.assertNotIn("<script", body)
        self.assertNotIn("<img src=x", body)

    def test_image_sources_are_quoted_and_dangerous_schemes_are_dropped(self):
        self.assertEqual(safe_source('a" onerror="alert(1)'), "a&quot; onerror=&quot;alert(1)")
        self.assertEqual(safe_source("javascript:alert(1)"), "")
        self.assertEqual(safe_source("assets/F0.png"), "assets/F0.png")
        self.assertEqual(safe_source("data:image/png;base64,AAAA"), "data:image/png;base64,AAAA")

    def test_the_preview_response_carries_a_csp_that_forbids_script(self):
        job = "safetyjob"
        work = os.path.join(JOB_DIR, job)
        os.makedirs(work, exist_ok=True)
        with open(os.path.join(work, "document.md"), "w") as handle:
            handle.write(MARKDOWN)
        headers, body = self._preview(job)
        self.assertIn("script-src 'none'", headers.get("content-security-policy", ""))
        self.assertEqual(headers.get("x-content-type-options"), "nosniff")
        self.assertNotIn("<script", body)
        # the injected attribute never left the src attribute: it is quoted as text
        self.assertIn('<img src="&quot; onerror=&quot;alert(2)"', body)
        self.assertNotIn('<img src="javascript:', body)

    def test_a_missing_document_is_404(self):
        try:
            urllib.request.urlopen(BASE + "/runs/does-not-exist/preview", timeout=10)
            self.fail("the preview endpoint answered for a run that does not exist")
        except urllib.error.HTTPError as error:
            self.assertEqual(error.code, 404)


if __name__ == "__main__":
    unittest.main()
