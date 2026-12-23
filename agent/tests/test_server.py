"""The queue and the tools, against fake apps and through a real MCP client."""
from __future__ import annotations

import asyncio
import json
import os
import socket
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from starlette.applications import Starlette
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from vidoc_mcp import server
from vidoc_mcp.jobs import Jobs

MP4 = b"\x00\x00\x00\x20ftypisom" + b"\x00" * 4000
CLIP = {"id": "c1", "start": 1.0, "end": 9.0, "title": "One", "hook": "Hi", "reason": "good"}


def described(*values):
    return [{"value": value, "description": value} for value in values]


class Fake:
    """Both apps and a ComfyUI in one server. `running` holds a run back until it is cleared."""
    def __init__(self):
        self.running, self.fail, self.busy, self.calls = False, None, False, []
        self.app = Starlette(routes=[Route("/{path:path}", self.answer, methods=["GET", "POST"])])

    async def answer(self, request):
        path, body = "/" + request.path_params["path"], await request.body()
        if request.method == "POST" or path.endswith("/preview"):
            self.calls.append((path, body, dict(request.query_params)))
        if path == "/options":
            return JSONResponse({
                "captions": described("none", "pop", "neon"), "caption_position": described("auto", "top"),
                "caption_offset": {"min": -40, "max": 40}, "aspect": described("9:16", "original"),
                "framing": described("smart", "manual"), "doc_type": described("quickstart", "faq"),
                "format": described("markdown", "html", "pdf", "docx")})
        if path == "/queue":
            return JSONResponse({"queue_running": [1] if self.busy else []})
        if path == "/history":
            return JSONResponse([{"job": "aaaaaaaa", "title": "From the page", "created": "2001-01-01 00:00"}])
        if path.endswith("/preview"):
            return Response(b"\xff\xd8jpeg", media_type="image/jpeg")
        if request.method == "POST":
            return JSONResponse({"export": "eeeeeeee"} if path.endswith("/export") else {"job": "bbbbbbbb"})
        state = {"state": "running" if self.running else "done", "stage": "x", "percent": 50, "title": "Doc",
                 "clips": [{**CLIP, "file": "one.mp4"}], "outputs": {"pdf": "document.pdf"}}
        return JSONResponse({**state, **self.fail} if self.fail else state)


def serve(app):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    running = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    threading.Thread(target=running.run, daemon=True).start()
    while not running.started:
        time.sleep(0.02)
    return f"http://127.0.0.1:{port}", running


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.fake = Fake()
        cls.apps, cls.apps_server = serve(cls.fake.app)
        cls.env = mock.patch.dict(os.environ, {
            "VIDOC_CLIPS_URL": cls.apps, "VIDOC_DOCS_URL": cls.apps, "VIDOC_MCP_DATA": cls.temp.name,
            "VIDOC_WAIT_FOR_COMFYUI": cls.apps, "VIDOC_PUBLIC_CLIPS_URL": "http://pc:8000",
            "VIDOC_PUBLIC_DOCS_URL": "http://pc:8001", "VIDOC_FOLDER": "", "VIDOC_ALLOWED_HOSTS": "aibox"})
        cls.env.start()
        Jobs.poll_seconds = Jobs.wait_seconds = 0.05
        cls.base, cls.mcp_server = serve(server.build_app())

    @classmethod
    def tearDownClass(cls):
        cls.mcp_server.should_exit = cls.apps_server.should_exit = True
        time.sleep(0.3)
        cls.env.stop()
        cls.temp.cleanup()

    def setUp(self):
        self.fake.running, self.fake.fail, self.fake.busy = False, None, False
        self.fake.calls.clear()

    def call(self, tool, **arguments):
        async def go():
            async with streamablehttp_client(self.base + "/mcp") as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    return await session.call_tool(tool, arguments)
        return asyncio.run(go())

    def ok(self, tool, **arguments):
        result = self.call(tool, **arguments)
        self.assertFalse(result.isError, result.content)
        return json.loads(result.content[0].text)

    def error(self, tool, **arguments):
        result = self.call(tool, **arguments)
        self.assertTrue(result.isError, result.content)
        self.assertNotIn("Traceback", result.content[0].text)
        return result.content[0].text

    def http(self, method, path, data=None, **headers):
        request = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(request) as answer:
                return answer.status, answer.read().decode()
        except urllib.error.HTTPError as error:
            return error.code, error.read().decode()

    def upload(self):
        status, body = self.http("PUT", "/upload?name=my%20talk.mp4", MP4)
        self.assertEqual(status, 200, body)
        return json.loads(body)["source"]

    def search(self):
        job = self.ok("find_clips", source=self.upload(), brief="pricing")["job_id"]
        self.assertEqual(self.ok("job_status", job_id=job, wait_seconds=10)["state"], "done")
        return job

    def test_search_preview_export(self):
        job = self.search()
        path, body, _ = self.fake.calls[0]
        self.assertEqual(path, "/clips")
        self.assertIn(b'filename="my talk.mp4"', body)
        self.assertIn(b"pricing", body)
        clip = self.ok("job_status", job_id=job)["clips"][0]
        self.assertEqual((clip["seconds"], clip["thumbnail"]), (8.0, "http://pc:8000/clips/bbbbbbbb/thumb/c1"))

        picture = self.call("preview_captions", job_id=job, clip_id="c1", accent="#ff0000").content[0]
        self.assertEqual((picture.type, picture.mimeType), ("image", "image/jpeg"))
        self.assertEqual(self.fake.calls[-1][2]["accent"], "#ff0000")

        export = self.ok("export_clips", job_id=job, clips=[{"id": "c1", "end": 7}], captions="neon", accent="#ff0000")
        done = self.ok("job_status", job_id=export["job_id"], wait_seconds=10)
        sent = json.loads(self.fake.calls[-1][1])
        self.assertEqual((sent["captions"], sent["accent"], sent["clips"][0]["start"], sent["clips"][0]["end"]),
                         ("neon", "#ff0000", 1.0, 7))
        self.assertEqual(done["files"][0]["url"], "http://pc:8000/clips/bbbbbbbb/export/eeeeeeee/file/c1")
        self.assertNotIn(self.apps, json.dumps(done))

    def test_document(self):
        job = self.ok("make_document", source=self.upload(), doc_type="faq")["job_id"]
        done = self.ok("job_status", job_id=job, wait_seconds=10)
        self.assertEqual(done["files"], {"pdf": "http://pc:8001/download/bbbbbbbb/pdf"})
        self.assertEqual(self.fake.calls[0][1].count(b'name="formats"'), 2)

    def test_mistakes_are_explained(self):
        job = self.search()
        for expected, tool, arguments in (
                ("captions must be one of: none, pop, neon", "export_clips", {"job_id": job, "captions": "fancy"}),
                ("accent must be", "export_clips", {"job_id": job, "accent": "red"}),
                ("between -40 and 40", "export_clips", {"job_id": job, "caption_offset": 90}),
                ("needs focus_x", "export_clips", {"job_id": job, "framing": "manual"}),
                ("no such clip: c9", "export_clips", {"job_id": job, "clips": ["c9"]}),
                ("end after it starts", "export_clips", {"job_id": job, "clips": [{"id": "c1", "end": 0.5}]}),
                ("list_jobs", "job_status", {"job_id": "nope"}),
                ("doc_type must be one of", "make_document", {"source": "x", "doc_type": "poem"}),
                ("formats must be one of", "make_document", {"source": "x", "formats": ["exe"]}),
                ("full path", "find_clips", {"source": "talk.mp4"}),
                ("max_seconds larger", "find_clips", {"source": "x", "min_seconds": 50, "max_seconds": 20})):
            with self.subTest(expected=expected):
                self.assertIn(expected, self.error(tool, **arguments))

    def test_a_local_path_gets_an_upload_command(self):
        answer = self.ok("find_clips", source=r"C:\Users\Sam\talk.mp4")
        self.assertTrue(answer["needs_upload"])
        self.assertTrue(answer["command"].startswith("curl.exe "))
        self.assertIn("VIDOC_FOLDER", self.ok("list_videos")["message"])

    def test_one_job_at_a_time_and_waits_for_comfyui(self):
        self.fake.busy = True
        first = self.ok("find_clips", source=self.upload())["job_id"]
        time.sleep(0.3)
        waiting = self.ok("job_status", job_id=first)
        self.assertEqual((waiting["state"], waiting["message"]), ("queued", "waiting for ComfyUI to finish rendering"))
        self.fake.running, self.fake.busy = True, False
        second = self.ok("find_clips", source=self.upload())["job_id"]
        time.sleep(0.5)
        states = [self.ok("job_status", job_id=job)["state"] for job in (first, second)]
        self.assertEqual(states, ["running", "queued"])
        self.assertEqual(len(self.fake.calls), 1)
        self.fake.running = False
        self.assertEqual(self.ok("job_status", job_id=second, wait_seconds=10)["state"], "done")

    def test_failures_say_what_to_do(self):
        self.fake.fail = {"state": "failed", "kind": "auth", "error": "401"}
        job = self.ok("find_clips", source=self.upload())["job_id"]
        self.assertIn("open http://pc:8000 and sign in", self.ok("job_status", job_id=job, wait_seconds=10)["message"])
        with mock.patch.dict(os.environ, {"VIDOC_STALL_MINUTES": "0.002"}):
            self.fake.fail, self.fake.running = None, True
            job = self.ok("find_clips", source=self.upload())["job_id"]
            self.assertIn("given up", self.ok("job_status", job_id=job, wait_seconds=10)["message"])

    def test_runs_from_the_page(self):
        listed = self.ok("list_jobs", limit=200)["jobs"]
        self.search()
        self.assertIn("my talk.mp4", [item["title"] for item in self.ok("list_jobs")["jobs"]])
        self.assertIn("clips-aaaaaaaa", [item["job_id"] for item in listed])
        self.assertEqual(self.ok("job_status", job_id="clips-aaaaaaaa")["clips"][0]["id"], "c1")
        job = self.ok("export_clips", job_id="clips-aaaaaaaa")["job_id"]
        self.assertEqual(self.ok("job_status", job_id=job, wait_seconds=10)["state"], "done")

    def test_a_restart_carries_on(self):
        base = {"created": "", "message": "", "stage": "", "percent": 0, "params": {}, "source": None}
        saved = [{**base, "id": "job-1", "kind": "search", "state": "running", "run": "", "export": ""},
                 {**base, "id": "job-2", "kind": "search", "state": "running", "run": "bbbbbbbb", "export": ""},
                 {**base, "id": "job-3", "kind": "export", "state": "running", "run": "bbbbbbbb", "export": ""}]
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {"VIDOC_MCP_DATA": folder}):
            with open(os.path.join(folder, "jobs.json"), "w") as handle:
                json.dump(saved, handle)
            again = Jobs()
            self.assertEqual([job["state"] for job in again.jobs], ["queued", "running", "queued"])
            again.run_one(again.find("job-2"))
            self.assertEqual((again.find("job-2")["state"], self.fake.calls), ("done", []))
            self.assertEqual(Jobs().find("job-2")["state"], "done")

    def test_only_expected_addresses_get_in(self):
        self.assertEqual(self.http("GET", "/health")[0], 200)
        self.assertEqual(self.http("GET", "/health", Host="aibox:8012")[0], 200)
        for headers in ({"Host": "evil.example"}, {"Origin": "https://evil.example"}, {"Origin": "null"}):
            for method, path in (("PUT", "/upload?name=a.mp4"), ("POST", "/mcp")):
                self.assertEqual(self.http(method, path, MP4, **headers)[0], 403)

    def test_an_upload_must_be_a_video(self):
        status, body = self.http("PUT", "/upload?name=a.mp4", b"hello, this is not a video")
        self.assertEqual(status, 400)
        self.assertIn("not a video", body)

    def test_the_eight_tools(self):
        tools = asyncio.run(server.mcp.list_tools())
        self.assertEqual({tool.name for tool in tools}, {
            "list_options", "list_videos", "find_clips", "export_clips", "preview_captions", "make_document",
            "job_status", "list_jobs"})
        self.assertTrue(all(tool.description for tool in tools))


if __name__ == "__main__":
    unittest.main()
