"""End-to-end /clips API test against a live uvicorn server, using the offline stub
provider (no model at all) and samples/demo.mp4. No vendor is contacted.

  python -m unittest clips.tests.test_clips_server
"""
from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.request
import zipfile
from pathlib import Path

JOB_DIR = "/tmp/vidoc-clip-jobs"
HISTORY = "/tmp/vidoc-clip-history.json"
SETTINGS = "/tmp/vidoc-clip-settings.json"
os.environ["VIDOC_JOBS"] = JOB_DIR
os.environ["VIDOC_HISTORY"] = HISTORY
os.environ["VIDOC_CONFIG"] = SETTINGS
os.environ["VIDOC_WHISPER_MODEL"] = "tiny"

import uvicorn  # noqa: E402

from vidoc import routes as clips_routes  # noqa: E402
from vidoc_core import history  # noqa: E402
from vidoc.cut import probe_size, slug  # noqa: E402
from vidoc.server import app  # noqa: E402

BASE = "http://127.0.0.1:8124"
SAMPLE = str(Path(__file__).resolve().parent.parent.parent / "samples" / "demo.mp4")
RUN = {"job": None}


def post(path, body=None, content_type=None, multipart=None):
    if multipart:
        boundary = "----vidocclip"
        parts = []
        for name, value in multipart.items():
            if isinstance(value, tuple):
                filename, data = value
                parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; '
                             f'filename="{filename}"\r\nContent-Type: video/mp4\r\n\r\n'.encode() + data + b"\r\n")
            else:
                parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
        parts.append(b"--" + boundary.encode() + b"--\r\n")
        data = b"".join(parts)
        headers = {"Content-Type": "multipart/form-data; boundary=" + boundary}
    elif body is not None:
        data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
        headers = {"Content-Type": content_type or "application/json"}
    else:
        data, headers = None, {}
    request = urllib.request.Request(BASE + path, data=data, method="POST", headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status, json.loads(response.read() or b"{}")
    except Exception as error:
        raw = getattr(error, "read", lambda: b"")()
        return getattr(error, "code", 0), {"detail": raw.decode()[:200] if raw else str(error)}


def get(path, method="GET"):
    try:
        with urllib.request.urlopen(urllib.request.Request(BASE + path, method=method), timeout=60) as response:
            return response.status, response.read()
    except Exception as error:
        raw = getattr(error, "read", lambda: b"")()
        return getattr(error, "code", 0), raw if raw else str(error).encode()


def wait_for_done(job, timeout=120):
    stages = []
    for _ in range(timeout * 2):
        status, payload = get(f"/clips/{job}")
        state = json.loads(payload)
        stages.append((state.get("stage"), state.get("percent")))
        if state.get("state") != "running":
            state["stages_seen"] = stages
            return state
        time.sleep(0.5)
    raise AssertionError(f"job {job} never finished: {stages[-1] if stages else 'no state'}")


class ClipsServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        shutil.rmtree(JOB_DIR, ignore_errors=True)
        for path in (HISTORY, SETTINGS):
            if os.path.exists(path):
                os.remove(path)
        with open(SETTINGS, "w") as handle:
            json.dump({"provider": "stub", "whisper_model": "tiny"}, handle)
        # patch the module-level paths rather than relying on import-time env vars, so the
        # suite behaves the same whether this module runs alone or after another test module
        history.DEFAULT_HISTORY = HISTORY
        clips_routes.JOB_DIR = JOB_DIR
        cls.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=8124, log_level="error"))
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

    def test_01_clips_run_end_to_end(self):
        with open(SAMPLE, "rb") as handle:
            video = handle.read()
        status, payload = post("/clips", multipart={"file": ("demo.mp4", video),
                                                   "count": "4", "min_len": "15", "max_len": "60"})
        self.assertEqual(status, 200, payload)
        RUN["job"] = payload["job"]
        self.job = RUN["job"]
        self.assertEqual(payload["state"], "running", "the request should return before the work finishes")
        self.assertEqual(payload["params"]["count"], 4)

        state = wait_for_done(self.job)
        self.assertEqual(state["state"], "done", state)
        self.assertEqual(state["stage"], "done")
        self.assertTrue(state["clips"], "no clips found")
        for clip in state["clips"]:
            self.assertTrue({"id", "start", "end", "title", "hook", "score", "reason", "source"} <= set(clip))
            self.assertGreaterEqual(clip["end"] - clip["start"], 15)
            self.assertLessEqual(clip["end"] - clip["start"], 60)
        status, image = get(f"/clips/{self.job}/thumb/{state['clips'][0]['id']}")
        self.assertEqual(status, 200, image)
        self.assertEqual(image[:3], b"\xff\xd8\xff")
        directory = os.path.join(JOB_DIR, self.job, "clips", "thumbs")
        self.assertEqual(len(os.listdir(directory)), len(state["clips"]))
        self.assertTrue(os.path.exists(os.path.join(JOB_DIR, self.job, "work", "transcript.json")))
        self.stages = state["stages_seen"]

    def test_02_refind_reuses_the_transcript(self):
        self.job = RUN["job"]
        with open(os.path.join(JOB_DIR, self.job, "work", "transcript.json")) as handle:
            transcript = json.load(handle)
        status, payload = post(f"/clips/{self.job}/refind", {"count": 2, "min_len": 10, "max_len": 40,
                                                            "brief": "practical tips"}, "text/plain")
        self.assertEqual(status, 200, payload)
        state = wait_for_done(self.job)
        self.assertEqual(state["state"], "done", state)
        self.assertLessEqual(len(state["clips"]), 2)
        for clip in state["clips"]:
            self.assertGreaterEqual(clip["end"] - clip["start"], 10)
            self.assertLessEqual(clip["end"] - clip["start"], 40)
        with open(os.path.join(JOB_DIR, self.job, "work", "transcript.json")) as handle:
            again = json.load(handle)
        self.assertEqual(transcript["segments"], again["segments"], "refind must not re-transcribe")
        self.assertTrue(state["reused_transcript"])

    def test_03_export_cuts_trims_and_zips(self):
        """A real export round trip: search a clip, export two of it (one trimmed by the
        user), download the files and the zip, and check that delete cleans everything."""
        video = "/tmp/vidoc-export-test.mp4"
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                        "-f", "lavfi", "-i", "testsrc=duration=120:s=320x240:r=30", video], check=True)
        status, payload = post("/clips", multipart={"file": ("export-test.mp4", open(video, "rb").read()),
                                                   "count": "4", "min_len": "20", "max_len": "45"})
        self.assertEqual(status, 200, payload)
        job = payload["job"]
        state = wait_for_done(job)
        self.assertEqual(state["state"], "done", state)
        self.assertGreaterEqual(len(state["clips"]), 2, state["warnings"])
        RUN["export_job"] = job

        first, second = state["clips"][0], state["clips"][1]
        trimmed = {"id": second["id"], "start": second["start"] + 2.0, "end": second["end"] - 1.0,
                   "title": "user trimmed"}
        status, payload = post(f"/clips/{job}/export", {"clips": [{"id": first["id"], "start": first["start"],
                                                                   "end": first["end"], "title": first["title"]}, trimmed]})
        self.assertEqual(status, 200, payload)
        export = payload["export"]
        RUN["export"] = export

        final = None
        for _ in range(120):
            status, body = get(f"/clips/{job}/export/{export}")
            final = json.loads(body)
            if final["state"] != "running":
                break
            time.sleep(0.5)
        self.assertEqual(final["state"], "done", final)
        self.assertEqual([item["status"] for item in final["clips"]], ["done", "done"])
        self.assertEqual(final["clips"][0]["file"], f"01-{slug(first['title'])}.mp4")
        self.assertEqual(final["clips"][1]["file"], "02-user-trimmed.mp4")
        directory = os.path.join(JOB_DIR, job, "exports", export)
        names = os.listdir(directory)
        self.assertIn(final["clips"][0]["file"], names)
        self.assertIn(final["clips"][1]["file"], names)
        self.assertIn("state.json", names)
        self.assertFalse(any(".." in name or " " in name for name in names))

        status, mp4 = get(f"/clips/{job}/export/{export}/file/{trimmed['id']}")
        self.assertEqual(status, 200)
        self.assertIn(b"ftyp", mp4[:12], mp4[:12])
        with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as handle:
            handle.write(mp4)
            path = handle.name
        measured = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                   "-of", "default=noprint_wrappers=1:nokey=1", path],
                                  capture_output=True, text=True).stdout.strip()
        os.unlink(path)
        self.assertAlmostEqual(float(measured), trimmed["end"] - trimmed["start"], delta=0.15)

        status, blob = get(f"/clips/{job}/export/{export}/zip")
        self.assertEqual(status, 200)
        with zipfile.ZipFile(io.BytesIO(blob)) as archive:
            names = archive.namelist()
            self.assertEqual(len(names), 2)
            self.assertTrue(all(item.compress_type == zipfile.ZIP_STORED for item in archive.infolist()))
            self.assertTrue(names[0].endswith(".mp4"))

        status, payload = post(f"/clips/{job}/export", {"clips": [{"id": "zzzz", "start": 1, "end": 5}]})
        self.assertEqual(status, 400, payload)
        status, payload = post(f"/clips/{job}/export", {"clips": [{"id": first["id"], "start": 10, "end": 9}]})
        self.assertEqual(status, 400, payload)
        status, payload = post(f"/clips/{job}/export", {"clips": [{"id": first["id"], "start": first["start"],
                                                                   "end": first["end"]}]}, "text/plain")
        self.assertEqual(status, 200, payload)  # the browser sends text/plain when there is no explicit type
        self.assertEqual(get(f"/clips/{job}/export/nope/zip")[0], 404)
        self.assertEqual(get(f"/clips/{job}/export/{export}/file/never-cut")[0], 404)

    def test_03b_captions_preview_export_and_srt(self):
        """Caption styles: preview JPEGs, an export with burned-in captions and an .srt
        sidecar in the zip, plus the error path for an unknown style."""
        from PIL import Image

        job = RUN["job"]
        state = wait_for_done(job)
        clip = state["clips"][0]
        url = f"/clips/{job}/caption-preview?clip={clip['id']}&style=pop&start={clip['start']}&end={clip['end']}"

        started = time.time()
        status, image = get(url)
        self.assertEqual(status, 200, image)
        self.assertEqual(image[:3], b"\xff\xd8\xff", "the preview is a JPEG")
        self.assertLess(time.time() - started, 10, "the caption preview was too slow")
        picture = Image.open(io.BytesIO(image))
        self.assertEqual(picture.format, "JPEG")
        self.assertLessEqual(picture.size[0], 540)
        self.assertGreater(picture.size[1], 0)

        # every style answers, and a repeat request is served from the cache
        status, again = get(url)
        self.assertEqual((status, again), (200, image))
        for style in ("none", "clean", "box", "minimal"):
            status, body = get(f"/clips/{job}/caption-preview?clip={clip['id']}&style={style}")
            self.assertEqual(status, 200, (style, body[:120]))

        status, body = get(f"/clips/{job}/caption-preview?clip={clip['id']}&style=bubblegum")
        self.assertEqual(status, 400)
        self.assertIn("error", body.decode("utf-8", "replace"))
        self.assertIn("bubblegum", body.decode("utf-8", "replace"))
        self.assertEqual(get(f"/clips/{job}/caption-preview?clip=nope&style=clean")[0], 400)
        self.assertEqual(get("/clips/never-existed/caption-preview?clip=c1&style=clean")[0], 404)

        chosen = state["clips"][:2]
        status, payload = post(f"/clips/{job}/export",
                               {"clips": [{"id": item["id"],
                                           "start": item["start"] + (1.0 if index == 0 else 0.0),
                                           "end": item["end"],
                                           "title": item["title"] or f"clip {index}"}
                                          for index, item in enumerate(chosen)],
                               "captions": "clean", "srt": True})
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["captions"], "clean")
        export = payload["export"]
        RUN["caption_export"] = export
        final = None
        for _ in range(120):
            final = json.loads(get(f"/clips/{job}/export/{export}")[1])
            if final["state"] != "running":
                break
            time.sleep(0.5)
        self.assertEqual(final["state"], "done", final)
        self.assertTrue(all(item["captions"] > 0 for item in final["clips"]), final["clips"])
        directory = os.path.join(JOB_DIR, job, "exports", export)
        names = sorted(os.listdir(directory))
        self.assertFalse([name for name in names if name.endswith(".ass")], names)
        self.assertEqual(len([name for name in names if name.endswith(".srt")]), len(chosen), names)

        status, srt_body = get(f"/clips/{job}/export/{export}/srt/{clip['id']}")
        self.assertEqual(status, 200)
        self.assertIn(b"-->", srt_body)
        status, blob = get(f"/clips/{job}/export/{export}/zip")
        with zipfile.ZipFile(io.BytesIO(blob)) as archive:
            entries = archive.namelist()
        self.assertTrue(any(name.endswith(".srt") for name in entries), entries)
        self.assertTrue(any(name.endswith(".mp4") for name in entries), entries)
        self.assertEqual(get(f"/clips/{job}/export/{export}/srt/nope")[0], 404)

    def test_03c_reframing_preview_and_params(self):
        """Aspect/framing on the preview, the crop-box helper, and an export cut to 9:16."""
        from PIL import Image

        job = RUN["job"]
        clip = json.loads(get(f"/clips/{job}")[1])["clips"][0]

        started = time.time()
        status, image = get(f"/clips/{job}/preview?clip={clip['id']}&aspect=9:16&framing=center&captions=clean")
        self.assertEqual(status, 200, image[:120])
        self.assertLess(time.time() - started, 10, "the reframed preview was too slow")
        self.assertEqual(image[:3], b"\xff\xd8\xff")
        width, height = Image.open(io.BytesIO(image)).size
        self.assertLessEqual(width, 540)
        self.assertAlmostEqual(width / height, 9 / 16, delta=0.02, msg=f"preview is {width}x{height}")

        for aspect in ("1:1", "4:5", "16:9", "original"):
            status, body = get(f"/clips/{job}/preview?clip={clip['id']}&aspect={aspect}&framing=fit")
            self.assertEqual(status, 200, (aspect, body[:120]))
            w, h = Image.open(io.BytesIO(body)).size
            expected = {"1:1": 1.0, "4:5": 0.8, "16:9": 16 / 9}.get(aspect)
            if expected:
                self.assertAlmostEqual(w / h, expected, delta=0.02, msg=f"{aspect} preview is {w}x{h}")

        for framing in ("smart", "manual", "center", "fit"):
            status, body = get(f"/clips/{job}/preview?clip={clip['id']}&aspect=9:16&framing={framing}&focus_x=25")
            self.assertEqual(status, 200, (framing, body[:120]))

        status, payload = get(f"/clips/{job}/preview?clip={clip['id']}&aspect=21:9")
        self.assertEqual(status, 400)
        self.assertIn("error", payload.decode())
        status, payload = get(f"/clips/{job}/preview?clip={clip['id']}&framing=croppy")
        self.assertEqual(status, 400)
        self.assertIn("error", payload.decode())

        status, payload = get(f"/clips/{job}/crop-box?clip={clip['id']}&aspect=9:16&framing=manual&focus_x=0")
        self.assertEqual(status, 200, payload)
        box = json.loads(payload)
        self.assertEqual(box["target"], [1080, 1920])
        self.assertEqual(box["box"][:2], [0.0, 0.0])
        self.assertLessEqual(box["box"][2], box["source"][0])
        self.assertLessEqual(box["box"][3], box["source"][1])
        self.assertEqual(get(f"/clips/{job}/crop-box?aspect=9:16")[0], 400)

        status, payload = post(f"/clips/{job}/export",
                               {"clips": [{"id": clip["id"], "start": clip["start"], "end": clip["end"],
                                           "title": clip["title"], "focus_x": 100}],
                                "aspect": "9:16", "framing": "manual", "captions": "clean", "srt": True},
                               "text/plain")
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["aspect"], "9:16")
        self.assertEqual(payload["framing"], "manual")
        export = payload["export"]
        final = None
        for _ in range(120):
            final = json.loads(get(f"/clips/{job}/export/{export}")[1])
            if final["state"] != "running":
                break
            time.sleep(0.5)
        self.assertEqual(final["state"], "done", final)
        path = os.path.join(JOB_DIR, job, "exports", export, final["clips"][0]["file"])
        self.assertEqual(probe_size(path), (1080, 1920))
        self.assertTrue(final["clips"][0]["captions"] > 0)
        self.assertEqual(get(f"/clips/{job}/export/{export}/zip")[0], 200)

    def test_03d_caption_position_and_offset_reach_the_export(self):
        """caption_position / caption_offset on the preview and the export, as JSON and as
        text/plain, with a 400 for anything invalid."""
        from PIL import Image

        job = RUN["job"]
        clip = json.loads(get(f"/clips/{job}")[1])["clips"][0]
        for position in ("auto", "top", "middle", "bottom"):
            status, image = get(f"/clips/{job}/preview?clip={clip['id']}&captions=clean"
                                f"&caption_position={position}&caption_offset={20 if position != 'auto' else 0}")
            self.assertEqual(status, 200, (position, image[:120]))
            self.assertEqual(image[:3], b"\xff\xd8\xff")
            Image.open(io.BytesIO(image)).load()
        status, image = get(f"/clips/{job}/caption-preview?clip={clip['id']}&style=box"
                            f"&caption_position=middle&caption_offset=-15")
        self.assertEqual(status, 200, image[:120])

        for bad in ("sideways", "top-left", "centre"):
            status, body = get(f"/clips/{job}/preview?clip={clip['id']}&captions=clean&caption_position={bad}")
            self.assertEqual(status, 400, bad)
            self.assertIn("error", body.decode())
            self.assertIn(bad, body.decode())
        status, body = get(f"/clips/{job}/preview?clip={clip['id']}&caption_offset=abc")
        self.assertEqual(status, 400, body.decode()[:200])
        self.assertIn("error", body.decode())

        clips = [{"id": item["id"], "start": item["start"], "end": item["end"], "title": item["title"]}
                 for item in json.loads(get(f"/clips/{job}")[1])["clips"][:1]]
        status, payload = post(f"/clips/{job}/export",
                               {"clips": clips, "captions": "clean", "srt": True,
                                "caption_position": "top", "caption_offset": 25}, "text/plain")
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["caption_position"], "top")
        self.assertEqual(payload["caption_offset"], 25)
        export = payload["export"]
        final = None
        for _ in range(120):
            final = json.loads(get(f"/clips/{job}/export/{export}")[1])
            if final["state"] != "running":
                break
            time.sleep(0.5)
        self.assertEqual(final["state"], "done", final)
        self.assertEqual(final["caption_position"], "top")
        self.assertEqual(final["caption_offset"], 25)

        status, body = post(f"/clips/{job}/export",
                            {"clips": clips, "captions": "clean", "caption_position": "wonky"})
        self.assertEqual(status, 400)
        self.assertIn("wonky", str(body))
        # an out-of-range offset is clamped, not rejected
        status, payload = post(f"/clips/{job}/export",
                               {"clips": clips, "captions": "clean", "caption_position": "middle",
                                "caption_offset": 500})
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["caption_offset"], 40, "an out-of-range offset is clamped, not rejected")

    def test_03e_caption_editor_lines_and_saving(self):
        """GET/POST /captions: line ids, both time bases, validation, and the transcript on disk."""
        job = RUN["job"]
        state = wait_for_done(job)
        clip = state["clips"][0]
        transcript_path = os.path.join(JOB_DIR, job, "work", "transcript.json")
        with open(transcript_path, "rb") as handle:
            transcript_before = handle.read()

        status, body = get(f"/clips/{job}/captions?clip={clip['id']}&style=clean")
        self.assertEqual(status, 200, body[:200])
        payload = json.loads(body)
        lines = payload["lines"]
        self.assertTrue(lines, "the demo transcript has words, so there should be caption lines")
        for line in lines:
            self.assertTrue({"id", "start", "end", "source_start", "source_end", "text",
                             "original", "edited", "deleted"} <= set(line), line)
            self.assertGreater(line["end"], line["start"])
            self.assertAlmostEqual(line["source_start"] - line["start"], clip["start"], places=2)
        self.assertFalse(any(line["edited"] for line in lines))

        # a trimmed range gives lines in clip-relative and source time
        trimmed_end = clip["end"] - 2.0
        status, body = get(f"/clips/{job}/captions?clip={clip['id']}&style=pop"
                           f"&start={clip['start']}&end={trimmed_end}")
        self.assertEqual(status, 200, body[:200])
        trimmed = json.loads(body)["lines"]
        self.assertTrue(trimmed)
        self.assertTrue(all(line["end"] <= trimmed_end - clip["start"] + 0.001 for line in trimmed), trimmed)
        self.assertTrue(all(line["source_end"] <= trimmed_end + 0.001 for line in trimmed), trimmed)
        self.assertEqual(get(f"/clips/{job}/captions?clip=zzz")[0], 400)
        self.assertEqual(get(f"/clips/{job}/captions?clip={clip['id']}&style=bubblegum")[0], 400)
        self.assertEqual(get("/clips/never-existed/captions?clip=c1")[0], 404)

        # save a correction, as JSON and as text/plain (the browser sends text/plain)
        first = lines[0]
        words = first["original"].split()
        new_text = "Zanzibar " + " ".join(words[1:]) if len(words) > 1 else "Zanzibar"
        status, saved = post(f"/clips/{job}/captions",
                            {"clip": clip["id"], "style": "clean", "lines": [{"id": first["id"], "text": new_text}]})
        self.assertEqual(status, 200, saved)
        self.assertEqual(saved["lines"][0]["text"], new_text)
        self.assertTrue(saved["lines"][0]["edited"])
        status, saved_plain = post(f"/clips/{job}/captions",
                                   json.dumps({"clip": clip["id"], "style": "clean",
                                              "lines": [{"id": first["id"], "text": "Zanzibar pangane " + " ".join(words[1:])}]}),
                                   "text/plain")
        self.assertEqual(status, 200, saved_plain)
        self.assertIn("pangane", saved_plain["lines"][0]["text"])
        self.assertGreater(saved_plain["version"], saved["version"])

        # a deleted line is hidden but still listed so it can be restored
        status, saved = post(f"/clips/{job}/captions", {"clip": clip["id"], "style": "clean",
                                                         "lines": [{"id": lines[-1]["id"], "text": "",
                                                                "deleted": True}]})
        self.assertEqual(status, 200, saved)
        self.assertTrue(saved["lines"][-1]["deleted"])
        self.assertEqual(saved["lines"][-1]["text"], "")
        self.assertEqual(saved["lines"][-1]["original"], lines[-1]["original"])
        status, restored = post(f"/clips/{job}/captions", {"clip": clip["id"], "style": "clean",
                                                           "lines": [{"id": lines[-1]["id"],
                                                                  "text": lines[-1]["original"]}]}, "text/plain")
        self.assertEqual(status, 200, restored)
        self.assertFalse(restored["lines"][-1]["deleted"])

        # control characters and a 300 character cap
        status, saved = post(f"/clips/{job}/captions", {"clip": clip["id"], "style": "clean",
                                                         "lines": [{"id": first["id"],
                                                                "text": "a\n\x07b   " + "c" * 400}]}, "text/plain")
        self.assertEqual(status, 200, saved)
        self.assertEqual(len(saved["lines"][0]["text"]), 300)
        self.assertNotIn("\n", saved["lines"][0]["text"])
        self.assertNotIn("\x07", saved["lines"][0]["text"])

        for bad in ({"clip": clip["id"], "lines": []}, {"clip": clip["id"], "lines": "nope"},
                    {"clip": clip["id"], "lines": [{"id": "l42", "text": "x"}]},
                    {"clip": "not-a-clip", "lines": [{"id": "l0", "text": "x"}]}):
            status, payload = post(f"/clips/{job}/captions", bad, "text/plain")
            self.assertEqual(status, 400, (bad, payload))
            self.assertIn("error", json.dumps(payload))
        status, payload = post(f"/clips/{job}/captions", "this is not json", "text/plain")
        self.assertEqual(status, 400, payload)
        self.assertIn("error", json.dumps(payload))

        with open(transcript_path, "rb") as handle:
            self.assertEqual(handle.read(), transcript_before, "caption edits must not touch transcript.json")
        RUN["edited_clip"] = clip

    def test_03f_replace_everywhere_and_preview_cache(self):
        job = RUN["job"]
        clip = RUN["edited_clip"]
        status, body = get(f"/clips/{job}/captions?clip={clip['id']}&style=clean")
        lines = json.loads(body)["lines"]
        untouched = next(line for line in lines if not line["edited"])
        find = untouched["original"].split()[0]
        status, preview_before = get(f"/clips/{job}/preview?clip={clip['id']}&captions=clean")
        self.assertEqual(status, 200)
        status, cached_again = get(f"/clips/{job}/preview?clip={clip['id']}&captions=clean")
        self.assertEqual((status, cached_again), (status, preview_before), "the preview should be cached")

        status, result = post(f"/clips/{job}/captions/replace", {"find": "", "replace": "x"})
        self.assertEqual(status, 400, result)
        status, result = post(f"/clips/{job}/captions/replace", {"find": find, "replace": "Zanzibar"}, "text/plain")
        self.assertEqual(status, 200, result)
        self.assertGreater(result["replaced"], 0)
        status, body = get(f"/clips/{job}/captions?clip={clip['id']}&style=clean")
        joined = " ".join(line["text"] for line in json.loads(body)["lines"])
        self.assertIn("Zanzibar", joined)
        self.assertNotIn(find, joined)
        # the whole job, not just one clip: every clip's caption lines changed
        for other in json.loads(get(f"/clips/{job}")[1])["clips"]:
            status, body = get(f"/clips/{job}/captions?clip={other['id']}&style=clean")
            self.assertEqual(status, 200, body[:120])
            self.assertIn("Zanzibar", " ".join(line["text"] for line in json.loads(body)["lines"]))

        status, preview_after = get(f"/clips/{job}/preview?clip={clip['id']}&captions=clean")
        self.assertEqual(status, 200)
        self.assertNotEqual(preview_before, preview_after,
                            "the cached preview JPEG was not refreshed after the edit")
        status, again = get(f"/clips/{job}/preview?clip={clip['id']}&captions=clean")
        self.assertEqual(again, preview_after)
        self.assertEqual(preview_after[:3], b"\xff\xd8\xff")
        status, body = get(f"/clips/{job}/caption-preview?clip={clip['id']}&style=pop")
        self.assertEqual(status, 200, body[:60])
        self.assertNotEqual(body, preview_before)

        # the burned-in captions and the .srt both carry the correction
        status, payload = post(f"/clips/{job}/export", {"clips": [{"id": clip["id"], "start": clip["start"],
                                                                   "end": clip["end"], "title": "edited captions"}],
                                                        "captions": "clean", "srt": True}, "text/plain")
        self.assertEqual(status, 200, payload)
        export = payload["export"]
        final = None
        for _ in range(120):
            final = json.loads(get(f"/clips/{job}/export/{export}")[1])
            if final["state"] != "running":
                break
            time.sleep(0.5)
        self.assertEqual(final["state"], "done", final)
        status, srt = get(f"/clips/{job}/export/{export}/srt/{clip['id']}")
        self.assertEqual(status, 200)
        self.assertIn(b"Zanzibar", srt)
        self.assertNotIn(find.encode(), srt)
        RUN["edited_export"] = export

    def test_03g_caption_reset(self):
        job = RUN["job"]
        clip = RUN["edited_clip"]
        status, result = post(f"/clips/{job}/captions/reset", {"clip": clip["id"]}, "text/plain")
        self.assertEqual(status, 200, result)
        self.assertGreater(result["reset"], 0)
        status, body = get(f"/clips/{job}/captions?clip={clip['id']}&style=clean")
        lines = json.loads(body)["lines"]
        self.assertTrue(all(not line["edited"] for line in lines))
        status, result = post(f"/clips/{job}/captions/replace", {"find": "the", "replace": "those"})
        self.assertEqual(status, 200, result)
        status, result = post(f"/clips/{job}/captions/reset", {})   # whole job
        self.assertEqual(status, 200, result)
        self.assertGreater(result["reset"], 0)
        status, body = get(f"/clips/{job}/captions?clip={clip['id']}&style=clean")
        self.assertTrue(all(not line["edited"] for line in json.loads(body)["lines"]))
        self.assertEqual(get("/clips/never-existed/captions?clip=c1")[0], 404)
        self.assertEqual(post(f"/clips/never-existed/captions/reset", {})[0], 404)

    def test_04_fake_cli_provider_is_used_through_the_api(self):
        """The CLI harness pointed at clips/tests/fake_clips_llm.py: proves the model path, the
        messy-JSON cleaning and the chunking all work through the real endpoint."""
        script = str(Path(__file__).resolve().parent.parent.parent / "clips" / "tests" / "fake_clips_llm.py")
        status, payload = post("/settings", multipart={"provider": "cli", "cli_command": f"python {script}",
                                                       "whisper_model": "tiny", "clip_chunk_chars": "1500"})
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["settings"]["clip_chunk_chars"], 1500)
        self.assertEqual(payload["settings"]["provider"], "cli")
        self.assertEqual(json.loads(get("/settings")[1])["provider"], "cli")
        with open(SAMPLE, "rb") as handle:
            video = handle.read()
        status, payload = post("/clips", multipart={"file": ("demo.mp4", video), "count": "5"})
        self.assertEqual(status, 200, payload)
        state = wait_for_done(payload["job"])
        self.assertEqual(state["state"], "done", state)
        self.assertTrue(state["clips"], state["warnings"])
        self.assertTrue(all(clip["source"] == "llm" for clip in state["clips"]), state)
        self.assertTrue(all(clip["score"] >= 0 for clip in state["clips"]))

    def test_05_history_source_and_delete(self):
        self.job = RUN["job"]
        entries = json.loads(get("/history")[1])
        entry = next((item for item in entries if item.get("job") == self.job), None)
        self.assertIsNotNone(entry, entries)
        self.assertEqual(entry["type"], "clips")
        self.assertEqual(entry["clip_count"], len(json.loads(get(f"/clips/{self.job}")[1])["clips"]))
        status, body = get(f"/source/{self.job}")
        self.assertEqual(status, 200)
        self.assertIn(b"ftyp", body[:12], "the source video is served for playback")

        status, payload = post(f"/clips/{self.job}/refind", "this is not json", "text/plain")
        self.assertEqual(status, 400, payload)
        self.assertEqual(get("/clips/does-not-exist")[0], 404)

        # deleting the export job's run wipes the cut files too
        export = RUN.get("export")
        if export:
            self.assertTrue(os.path.isdir(os.path.join(JOB_DIR, RUN["export_job"], "exports", export)))
        get(f"/runs/{RUN['export_job']}", method="DELETE")
        self.assertFalse(os.path.isdir(os.path.join(JOB_DIR, RUN["export_job"])))

        self.assertEqual(get(f"/runs/{self.job}", method="DELETE")[0], 200)
        self.assertFalse(os.path.isdir(os.path.join(JOB_DIR, self.job)))
        self.assertNotIn(self.job, [item["job"] for item in json.loads(get("/history")[1])])


if __name__ == "__main__":
    unittest.main()
