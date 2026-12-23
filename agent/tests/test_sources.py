"""Links, paths and uploads: what is accepted, what is translated, what is refused."""
from __future__ import annotations

import http.server
import os
import socket
import tempfile
import threading
import time
import unittest
from unittest import mock

from vidoc_mcp import sources

MP4 = b"\x00\x00\x00\x20ftypisom" + b"\x00" * 4000
SECRET = b"<html>router admin password hunter2</html>"
WINDOWS, BACKSLASH, WSL, LINUX = "C:/Users/Sam/Videos", "C:\\Users\\Sam\\Videos", "/mnt/c/Users/Sam/Videos", "/home/sam/Videos"


class Case(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.mount = os.path.join(self.temp.name, "videos")
        os.makedirs(os.path.join(self.mount, "Trips"))
        for name in ("demo.mp4", "Trips/Day One.MOV"):
            with open(os.path.join(self.mount, name), "wb") as handle:
                handle.write(MP4)
        with open(os.path.join(self.temp.name, "secret.mp4"), "wb") as handle:
            handle.write(MP4)
        self.env(VIDOC_MCP_DATA=os.path.join(self.temp.name, "data"), VIDOC_FOLDER_MOUNT=self.mount, VIDOC_FOLDER="")

    def env(self, **values):
        patch = mock.patch.dict(os.environ, values)
        patch.start()
        self.addCleanup(patch.stop)

    def left_over(self):
        root = os.path.join(self.temp.name, "data", "files")
        return os.listdir(root) if os.path.isdir(root) else []


class PathTests(Case):
    def test_paths_inside_the_shared_folder(self):
        for folder, path, expected in (
                (BACKSLASH, r"C:\Users\Sam\Videos\demo.mp4", "demo.mp4"),
                (WINDOWS, r"c:\users\SAM\videos\Demo.mp4", "Demo.mp4"),
                (WINDOWS + "/", "C:/Users/Sam/Videos/Trips/Day One.MOV", "Trips/Day One.MOV"),
                (WINDOWS, "/mnt/c/Users/Sam/Videos/demo.mp4", "demo.mp4"),
                (WSL, r"C:\Users\Sam\Videos\demo.mp4", "demo.mp4"),
                (LINUX, "/home/sam/Videos/demo.mp4", "demo.mp4"),
                (LINUX, "/home/sam/Videos/Trips/../demo.mp4", "demo.mp4"),
                ("D:/", r"D:\demo.mp4", "demo.mp4")):
            with self.subTest(folder=folder, path=path):
                self.env(VIDOC_FOLDER=folder)
                self.assertEqual(sources.inside_folder(path), expected)
                self.assertEqual(sources.check(path)["kind"], "path")

    def test_paths_outside_it_ask_for_an_upload(self):
        for folder, path in ((WINDOWS, r"C:\Users\Sam\VideosOld\a.mp4"), (WINDOWS, r"D:\Users\Sam\Videos\a.mp4"),
                             (WINDOWS, r"C:\Users\Sam\Videos\..\a.mp4"), (WINDOWS, "/home/sam/Videos/a.mp4"),
                             (LINUX, "/home/Sam/Videos/a.mp4"), (LINUX, "/home/sam/Videos/../a.mp4"), ("", "/home/sam/a.mp4")):
            with self.subTest(folder=folder, path=path):
                self.env(VIDOC_FOLDER=folder)
                with self.assertRaises(sources.NeedsUpload):
                    sources.check(path)

    def test_nothing_outside_the_mount_is_ever_opened(self):
        self.env(VIDOC_FOLDER=LINUX)
        os.symlink(os.path.join(self.temp.name, "secret.mp4"), os.path.join(self.mount, "link.mp4"))
        for path in ("../secret.mp4", "Trips/../../secret.mp4", "link.mp4", LINUX + "/link.mp4"):
            with self.subTest(path=path), self.assertRaisesRegex(sources.SourceError, "outside"):
                sources.check(path)
        with self.assertRaises(sources.SourceError):
            sources.list_folder("..")

    def test_relative_names_case_and_file_links(self):
        self.env(VIDOC_FOLDER=WINDOWS)
        for path in ("demo.mp4", r"trips\day one.mov", "file:///C:/Users/Sam/Videos/Trips/Day%20One.MOV"):
            with self.subTest(path=path):
                self.assertTrue(os.path.isfile(sources.check(path)["path"]))
        with self.assertRaisesRegex(sources.SourceError, "no such file"):
            sources.check("missing.mp4")

    def test_something_else_named_mp4_is_refused(self):
        self.env(VIDOC_FOLDER=LINUX)
        with open(os.path.join(self.mount, "fake.mp4"), "wb") as handle:
            handle.write(SECRET)
        with self.assertRaisesRegex(sources.SourceError, "not a video"):
            sources.check("fake.mp4")

    def test_upload_commands_can_be_pasted(self):
        for path, command in (
                ("/home/sam/it's here.mp4", "curl -g -T '/home/sam/it'\"'\"'s here.mp4' 'http://localhost:8002/upload?name=it%27s%20here.mp4'"),
                ("/a/$(reboot).mp4", "curl -g -T '/a/$(reboot).mp4' 'http://localhost:8002/upload?name=%24%28reboot%29.mp4'"),
                ("~/My Videos/a.mp4", "curl -g -T ~/'My Videos/a.mp4' 'http://localhost:8002/upload?name=a.mp4'"),
                (r"C:\My Videos\a.mp4", 'curl.exe -g -T "C:\\My Videos\\a.mp4" "http://localhost:8002/upload?name=a.mp4"'),
                (r"C:\$x\a.mp4", "curl.exe -g -T 'C:\\$x\\a.mp4' \"http://localhost:8002/upload?name=a.mp4\"")):
            with self.subTest(path=path):
                self.assertEqual(sources.upload_command(path), command)

    def test_the_listing_uses_the_users_own_paths(self):
        os.utime(os.path.join(self.mount, "demo.mp4"), (1, 1))
        for folder, first in ((BACKSLASH, BACKSLASH + r"\Trips\Day One.MOV"), (LINUX, LINUX + "/Trips/Day One.MOV")):
            self.env(VIDOC_FOLDER=folder)
            listed = sources.list_folder()
            self.assertEqual(listed[0]["path"], first)
            self.assertEqual(len(listed), 2)
            self.assertEqual(sources.check(first)["kind"], "path")


class Files(http.server.BaseHTTPRequestHandler):
    seen: list = []

    def do_GET(self):
        Files.seen.append((self.path, dict(self.headers)))
        path = self.path.split("?")[0]
        if path.startswith("/hop"):
            left = int(path[4:])
            self.send_response(302)
            self.send_header("Location", f"/hop{left - 1}" if left else "/a.mp4")
            self.end_headers()
        elif path == "/to-link-local":
            self.send_response(302)
            self.send_header("Location", "http://169.254.169.254/latest/meta-data")
            self.end_headers()
        elif path == "/login":
            self.send_response(403)
            self.end_headers()
            self.wfile.write(SECRET)
        elif path == "/a.mp4" and self.headers.get("If-None-Match") == '"v1"':
            self.send_response(304)
            self.end_headers()
        else:
            body = SECRET if path == "/page" else MP4
            self.send_response(200)
            if path == "/a.mp4":
                self.send_header("ETag", '"v1"')
            self.end_headers()
            self.wfile.write(body)

    def log_message(self, *args):
        pass


class LinkTests(Case):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("0.0.0.0", 0), Files)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        # the machine's own network address: a loopback one would be sent to host.docker.internal
        cls.base = f"http://{socket.gethostbyname(socket.gethostname())}:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        super().setUp()
        Files.seen.clear()

    def test_a_link_is_fetched_once_and_then_revalidated(self):
        path, name = sources.download(self.base + "/a.mp4")
        self.assertEqual((name, os.path.getsize(path)), ("a.mp4", len(MP4)))
        self.assertEqual(sources.download(self.base + "/a.mp4"), (path, name))
        self.assertEqual(Files.seen[1][1]["If-None-Match"], '"v1"')

    def test_without_a_validator_it_is_fetched_again(self):
        for _ in range(2):
            self.assertEqual(sources.download(self.base + "/files/123/download?sig=x")[1], "download.mp4")
        self.assertNotIn("If-None-Match", Files.seen[1][1])

    def test_redirects_are_followed_only_so_far(self):
        self.assertEqual(sources.download(self.base + "/hop3")[1], "hop3.mp4")
        with self.assertRaisesRegex(sources.SourceError, "too many"):
            sources.download(self.base + "/hop9")

    def test_other_pages_never_leak(self):
        for path in ("/page", "/login", "/to-link-local"):
            with self.subTest(path=path), self.assertRaises(sources.SourceError) as caught:
                sources.download(self.base + path)
            self.assertNotIn("hunter2", str(caught.exception))
        self.assertEqual(self.left_over(), [])

    def test_the_size_limit_stops_the_download(self):
        self.env(VIDOC_MAX_GB="0.000001")
        with self.assertRaisesRegex(sources.SourceError, "larger"):
            sources.download(self.base + "/a.mp4")
        self.assertEqual(self.left_over(), [])

    def test_addresses(self):
        for url in ("ftp://example.com/a.mp4", "http://169.254.169.254/a.mp4", "http://[fe80::1]/a.mp4",
                    "http://[::ffff:169.254.169.254]/a.mp4", "http://0.0.0.0/a.mp4", "http://x:notaport/a.mp4"):
            with self.subTest(url=url), self.assertRaises(sources.SourceError):
                sources.check(url)
        with mock.patch.object(sources.socket, "getaddrinfo", return_value=[(0, 0, 0, "", ("192.168.1.9", 80))]):
            for host in ("localhost", "127.0.0.1", "127.8.8.8", "[::1]"):
                self.assertEqual(sources.check_url(f"http://{host}:9000/a.mp4?x=1"),
                                 "http://host.docker.internal:9000/a.mp4?x=1")
            self.assertEqual(sources.check_url("https://nas.lan/a.mp4"), "https://nas.lan/a.mp4")


class StoreTests(Case):
    def upload(self, data=MP4, name="a.mp4"):
        incoming = sources.Incoming("0123456789ab")
        incoming.write(data)
        return incoming.finish(name)

    def test_names_are_made_safe(self):
        for name, expected in (("../../etc/x.mp4", "x.mp4"), (r"C:\a\b.MOV", "b.MOV"), ("", "video.mp4"),
                               ("a;b\n.mp4", "a_b_.mp4"), ("page.html", "page.html.mp4"), ("Été 1.mp4", "Été 1.mp4")):
            self.assertEqual(sources.clean_name(name, MP4), expected)

    def test_uploads_expire_unless_a_job_needs_them(self):
        self.upload()
        plan = sources.check("upload:0123456789ab")
        self.assertEqual(sources.fetch(plan)[1], "a.mp4")
        old = time.time() - sources.KEEP_SECONDS - 60
        os.utime(sources._entry("0123456789ab"), (old, old))
        sources.purge({"0123456789ab"})
        self.assertEqual(len(self.left_over()), 1)
        sources.purge(set())
        for gone in ("upload:0123456789ab", "upload:../../x"):
            with self.assertRaisesRegex(sources.SourceError, "gone"):
                sources.check(gone)


if __name__ == "__main__":
    unittest.main()
