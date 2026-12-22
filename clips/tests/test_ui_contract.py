"""Guard rails for the Clips app: the shared drawer may not lose a field, the clip panel
may not lose an element id, and the documentation UI must not be reachable here.

Run from the repo root: python -m unittest clips.tests.test_ui_contract"""
import re
from pathlib import Path
from unittest import TestCase

from vidoc_core.web import option_list
from vidoc_core.settings_base import PROVIDER_LABELS, PROVIDERS

REPO = Path(__file__).resolve().parent.parent.parent
CORE_STATIC = REPO / "core" / "vidoc_core" / "static"
STATIC = REPO / "clips" / "vidoc" / "static"
WEB = REPO / "core" / "vidoc_core" / "web.py"
SERVER = REPO / "clips" / "vidoc" / "server.py"

PAGE = (CORE_STATIC / "page.html").read_text()
DRAWER_CSS = (CORE_STATIC / "base.css").read_text()
CLIPS_HTML = (STATIC / "clips.html").read_text()
CLIPS_FIELDS = (STATIC / "settings.html").read_text()
CLIPS_CSS = (STATIC / "clips.css").read_text()
CLIPS_JS = (STATIC / "clips.js").read_text()
SHARED_JS = (CORE_STATIC / "shared.js").read_text()

SHARED_IDS = {
    "api_key", "authCode", "authPanel", "authStatus", "authSubmit", "authUrl", "base_url",
    "checkAuthButton", "cli_command", "closeDrawer", "drawer", "drop", "file", "installButton",
    "modal", "modalBox", "modalClose", "modalMessage", "modalTitle", "model", "ollama_url",
    "provider", "providerHint", "runs", "saveSettings", "settingsButton", "settingsPath",
    "signInButton", "stats", "whisper_model",
}
CLIPS_IDS = {
    "clipForm", "clipCount", "countMinus", "countPlus", "clipLength", "clipAdvanced", "clipMin",
    "clipMax", "brief", "clipNames", "findClips", "refind", "progress", "notice", "player",
    "sourceVideo", "loopClip", "stopPlayer", "clipGrid", "fixWord", "fixFind", "fixReplace",
    "fixApply", "fixResult", "kept", "exportBar", "exportSummary", "exportButton",
    "exportProgress", "zipLink", "aspectChips", "framingChips", "framingHint", "captionChips",
    "captionPosition", "offsetControl", "offsetValue", "captionOffset", "srtToggle", "captionHint",
    "stageFrame", "stageImage", "stagePlay", "liveCaption", "searchToggle", "lookToggle", "lookPanel",
    "clip_chunk_chars", "caption_accent", "names_terms",
}
DOCS_ONLY_IDS = {"convertForm", "doc_type", "title", "style", "formats", "padding", "max_frames",
                 "crop_mode", "vision"}
CLI_PROVIDERS = {"claude", "codex", "gemini", "cli"}

ALL_IDS = SHARED_IDS | CLIPS_IDS


class ClipsUIContractTests(TestCase):
    def test_hidden_attribute_is_authoritative(self):
        self.assertIn("[hidden]{ display: none !important; }", DRAWER_CSS)

    def test_ids_and_names_are_only_added_to(self):
        ids = set(re.findall(r'id="([^"]+)"', PAGE + CLIPS_HTML + CLIPS_FIELDS))
        self.assertTrue(ALL_IDS <= ids, f"ids that disappeared: {sorted(ALL_IDS - ids)}")
        names = set(re.findall(r'name="([^"]+)"', PAGE + CLIPS_HTML + CLIPS_FIELDS))
        self.assertTrue({"provider", "video", "viewport"} <= names)

    def test_no_duplicate_ids(self):
        ids = re.findall(r'id="([^"]+)"', PAGE + CLIPS_HTML + CLIPS_FIELDS)
        duplicates = {i for i in ids if ids.count(i) > 1}
        self.assertEqual(duplicates, set(), f"duplicate ids: {duplicates}")

    def test_the_documentation_panel_is_not_in_the_clips_page(self):
        ids = set(re.findall(r'id="([^"]+)"', PAGE + CLIPS_HTML + CLIPS_FIELDS))
        self.assertEqual(ids & DOCS_ONLY_IDS, set(), "the clips UI still carries docs elements")
        self.assertNotIn("tabDocs", PAGE + CLIPS_HTML + CLIPS_FIELDS)

    def test_cli_group_is_gated_to_cli_providers(self):
        group = re.findall(r'data-providers="([^"]+)"', PAGE[:PAGE.index('id="cli_command"')])[-1]
        self.assertEqual(set(group.split()), CLI_PROVIDERS)

    def test_sign_in_code_panel_starts_hidden(self):
        self.assertIn('<div id="authPanel" hidden>', PAGE)
        self.assertIn('<div class="modal" id="modal" hidden>', PAGE)

    def test_provider_labels_keep_values(self):
        self.assertEqual(sorted(PROVIDER_LABELS), sorted(PROVIDERS))
        self.assertEqual(PROVIDER_LABELS["stub"], "Offline preview (no AI)")
        rendered = option_list(PROVIDERS, "stub", PROVIDER_LABELS)
        for provider in PROVIDERS:
            self.assertIn(f'<option value="{provider}"', rendered)
        self.assertIn("Offline preview (no AI)", rendered)

    def test_drawer_does_not_paint_when_closed(self):
        self.assertIn(".drawer:not(.open){ visibility: hidden; }", DRAWER_CSS)
        self.assertIn('.drawer.open{ box-shadow: var(--shadow-lg);', DRAWER_CSS)

    def test_cli_endpoints_and_markup_wiring(self):
        web = WEB.read_text()
        server = SERVER.read_text()
        self.assertIn('@router.get("/auth/install/{job_id}")', web)
        self.assertIn('def auth(provider: str = ""):', web)
        self.assertIn('/auth/status?provider=', SHARED_JS)
        self.assertIn('<p class="inline-error" id="authError" hidden></p>', PAGE)
        self.assertIn('<button type="button" id="signInButton" disabled>', PAGE)
        self.assertIn(".inline-error{", DRAWER_CSS)
        self.assertIn('id="updateButton"', PAGE)
        self.assertIn('id="modalActions"', PAGE)
        self.assertIn("offerReconnect", SHARED_JS)
        self.assertIn("application/json", SHARED_JS)
        self.assertIn("function postJSON(", SHARED_JS)
        self.assertIn("function getJSON(", SHARED_JS)
        self.assertIn("clips_router()", server)

    def test_dropped_files_come_from_the_drag_and_the_cli_defaults_match_the_server(self):
        from vidoc_core.settings_base import CLI_COMMANDS

        self.assertIn("event.dataTransfer.files", SHARED_JS)
        self.assertNotIn("e.target.files", SHARED_JS)
        for command in CLI_COMMANDS.values():
            self.assertIn(f"'{command}'", SHARED_JS)

    def test_compose_builds_from_the_repo_root(self):
        self.assertIn("context: ..\n", (REPO / "clips" / "docker-compose.yml").read_text())

    def test_retry_is_a_docs_only_endpoint(self):
        self.assertNotIn("/retry/", PAGE + CLIPS_HTML + CLIPS_FIELDS + CLIPS_JS + SHARED_JS)

    def test_clip_post_endpoints_send_json_content_type(self):
        for match in re.finditer(r"postJSON\(([^\n]*)", CLIPS_JS):
            self.assertIn("postJSON", match.group(0))
        for match in re.finditer(r"fetch\([^\n]*JSON\.stringify[^\n]*\)", SHARED_JS):
            self.assertIn("application/json", match.group(0),
                          f"POST without a JSON content type: {match.group(0)}")

    def test_the_rendered_page_has_no_unfilled_placeholders(self):
        from vidoc.server import index

        html = index()
        self.assertNotIn("__", html, "the page shell was not fully filled in")
        self.assertIn("ready-to-post clips", html)
        self.assertIn('id="clipForm"', html)
        self.assertIn("/static/core/shared.js", html)

    def test_cli_volume_is_persistent_and_first_on_path(self):
        compose = (REPO / "clips" / "docker-compose.yml").read_text()
        self.assertIn("vidoc-cli:/opt/cli", compose)
        self.assertIn("vidoc-cli:", compose)
        dockerfile = (REPO / "clips" / "Dockerfile").read_text()
        self.assertIn("setup_22.x", dockerfile)
        self.assertIn("ENV PATH=/opt/cli/bin", dockerfile)
        self.assertNotIn("tesseract", dockerfile)
        self.assertNotIn("python-docx", dockerfile)
        readme = (REPO / "clips" / "README.md").read_text()
        self.assertIn("Do not bind-mount a host folder into `/opt/cli`", readme)


if __name__ == "__main__":
    import unittest

    unittest.main()
