"""The Clips app serves the shared core routes plus the clip endpoints, and nothing from
the Documentation product. Run: python -m unittest clips.tests.test_routes"""
from __future__ import annotations

import unittest

from vidoc.server import app

CORE = {"/", "/settings", "/history", "/runs/{job_id}", "/auth/status", "/auth/install",
        "/auth/install/{job_id}", "/auth/login", "/auth/login/{session_id}",
        "/source/{job_id}", "/sample.mp4"}
CLIPS = {"/options", "/clips", "/clips/{job_id}", "/clips/{job_id}/refind", "/clips/{job_id}/thumb/{clip_id}",
         "/clips/{job_id}/export", "/clips/{job_id}/export/{export_id}",
         "/clips/{job_id}/export/{export_id}/file/{clip_id}",
         "/clips/{job_id}/export/{export_id}/srt/{clip_id}",
         "/clips/{job_id}/export/{export_id}/zip",
         "/clips/{job_id}/preview", "/clips/{job_id}/caption-preview",
         "/clips/{job_id}/captions", "/clips/{job_id}/captions/replace",
         "/clips/{job_id}/captions/reset", "/clips/{job_id}/crop-box"}
DOCS_ONLY = {"/convert", "/retry/{job_id}", "/assets/{job_id}/{name}", "/download/{job_id}/{fmt}"}


def api_paths() -> set[str]:
    return set(app.openapi()["paths"])


def mount_paths() -> set[str]:
    return {route.path for route in app.routes if type(route).__name__ == "Mount"}


class ClipsRouteTableTests(unittest.TestCase):
    def test_every_core_and_clips_endpoint_is_mounted(self):
        missing = (CORE | CLIPS) - api_paths()
        self.assertEqual(missing, set(), f"endpoints that used to exist are gone: {sorted(missing)}")

    def test_no_documentation_endpoint_is_mounted(self):
        present = api_paths() & DOCS_ONLY
        self.assertEqual(present, set(), f"the clips app serves documentation routes: {sorted(present)}")

    def test_the_route_table_is_exactly_core_plus_clips(self):
        extra = api_paths() - CORE - CLIPS
        self.assertEqual(extra, set(), f"unexpected routes on the clips app: {sorted(extra)}")

    def test_the_run_delete_route_works_for_clip_runs(self):
        methods = app.openapi()["paths"]["/runs/{job_id}"]
        self.assertIn("delete", methods)

    def test_shared_static_assets_are_served(self):
        self.assertEqual(mount_paths(), {"/static/core", "/static"})


if __name__ == "__main__":
    unittest.main()
