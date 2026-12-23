"""The Documentation app serves the shared core routes plus the docs endpoints, and
nothing from the Clips product. Run: python -m unittest docs.tests.test_routes"""
from __future__ import annotations

import unittest

from vidoc_docs.server import app

CORE = {"/", "/settings", "/history", "/runs/{job_id}", "/auth/status", "/auth/install",
        "/auth/install/{job_id}", "/auth/login", "/auth/login/{session_id}",
        "/source/{job_id}", "/sample.mp4"}
DOCS = {"/options", "/convert", "/convert/{job_id}", "/retry/{job_id}", "/assets/{job_id}/{name}",
        "/download/{job_id}/{fmt}", "/runs/{job_id}/preview"}
CLIPS_ONLY = {"/clips", "/clips/{job_id}", "/clips/{job_id}/refind", "/clips/{job_id}/export",
              "/clips/{job_id}/preview", "/clips/{job_id}/captions", "/clips/{job_id}/crop-box",
              "/clips/{job_id}/thumb/{clip_id}", "/clips/{job_id}/caption-preview"}


def api_paths() -> set[str]:
    return set(app.openapi()["paths"])


def mount_paths() -> set[str]:
    return {route.path for route in app.routes if type(route).__name__ == "Mount"}


class DocsRouteTableTests(unittest.TestCase):
    def test_every_core_and_docs_endpoint_is_mounted(self):
        missing = (CORE | DOCS) - api_paths()
        self.assertEqual(missing, set(), f"endpoints that used to exist are gone: {sorted(missing)}")

    def test_no_clips_endpoint_is_mounted(self):
        present = {path for path in api_paths() if path.startswith("/clips")}
        self.assertEqual(present, set(), f"the docs app serves clip routes: {sorted(present)}")

    def test_the_route_table_is_exactly_core_plus_docs(self):
        extra = api_paths() - CORE - DOCS
        self.assertEqual(extra, set(), f"unexpected routes on the docs app: {sorted(extra)}")

    def test_closing_a_document_is_a_two_word_job(self):
        path = app.openapi()["paths"]["/runs/{job_id}"]
        self.assertIn("delete", path)
        self.assertIn("get", path)

    def test_shared_static_assets_are_served(self):
        self.assertEqual(mount_paths(), {"/static/core", "/static"})


if __name__ == "__main__":
    unittest.main()
