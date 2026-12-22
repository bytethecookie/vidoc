"""Regression tests for the bug that broke the CLI sign-in flow: a browser
`fetch(url, {method: 'POST', body: JSON.stringify(...)})` sends Content-Type:
text/plain, and FastAPI endpoints declared as `payload: dict` answered 422, so the
UI polled /auth/install/undefined and printed "Install failed: undefined".

The FastAPI app is started in-process with uvicorn (no httpx/TestClient needed) and
POSTed at with both content types."""
import json
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch

import uvicorn

from vidoc_core import auth
from vidoc.server import app

BASE = "http://127.0.0.1:8123"
POSTS = [("/auth/install", {"provider": "stub"}),
         ("/auth/login", {"provider": "stub"}),
         ("/auth/login/does-not-exist", {"code": "1234"})]


def request(path, body=None, content_type=None, method="GET"):
    data = None
    headers = {}
    if body is not None:
        data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
        headers["Content-Type"] = content_type or "application/json"
    handle = urllib.request.Request(BASE + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(handle, timeout=20) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        try:
            payload = json.loads(error.read() or b"{}")
        except Exception:
            payload = {"detail": error.read().decode()[:200]}
        return error.code, payload


class PostEndpointTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=8123, log_level="error"))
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

    def setUp(self):
        auth.JOBS.clear()
        auth.SESSIONS.clear()
        auth.LATEST_CACHE.clear()

    def test_install_accepts_text_plain_and_json(self):
        with patch.object(auth, "install_command", lambda provider, version=None: "sleep 0.3; echo ok"), \
             patch.object(auth, "installed", lambda provider: True):
            for content_type in ("application/json", "text/plain"):
                status, payload = request("/auth/install", {"provider": "claude"}, content_type, "POST")
                self.assertEqual(status, 200, f"{content_type} -> {status} {payload}")
                self.assertIn("job", payload, f"{content_type} did not return a job id: {payload}")
                job = payload["job"]
                final = None
                for _ in range(60):
                    _, final = request(f"/auth/install/{job}")
                    if final.get("state") != "running":
                        break
                    time.sleep(0.1)
                self.assertEqual(final["state"], "done", final)

    def test_every_json_post_endpoint_accepts_text_plain(self):
        for path, body in POSTS:
            status, payload = request(path, body, "text/plain", "POST")
            self.assertEqual(status, 200, f"{path} with text/plain -> {status} {payload}")
            self.assertNotIn("detail", payload, f"{path} still rejected the body: {payload}")

    def test_malformed_or_empty_body(self):
        status, payload = request("/auth/install", "this is not json", "text/plain", "POST")
        self.assertEqual(status, 400)
        self.assertEqual(payload, {"error": "the request body must be a JSON object"})
        status, payload = request("/auth/login", "", "text/plain", "POST")
        self.assertEqual(status, 200, payload)  # empty body is fine, provider falls back to saved settings

    def test_refind_needs_a_json_body_and_reports_a_missing_job(self):
        status, payload = request("/clips/nope/refind", None, None, "POST")
        self.assertEqual(status, 404, payload)
        status, payload = request("/clips/nope/refind", {"count": 3}, "text/plain", "POST")
        self.assertEqual(status, 404, payload)

    def test_status_reports_the_provider_from_the_query(self):
        status, payload = request("/auth/status?provider=stub")
        self.assertEqual((status, payload["state"]), (200, "not_cli"))


if __name__ == "__main__":
    unittest.main()
