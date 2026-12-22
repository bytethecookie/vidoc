"""Guard rails for the Documentation app: the shared drawer keeps its fields, the docs
panel keeps its ids, and nothing from the Clips UI leaks in.

Run from the repo root: python -m unittest docs.tests.test_ui_contract"""
import re
from pathlib import Path
from unittest import TestCase

from vidoc_core.settings_base import PROVIDER_LABELS, PROVIDERS
from vidoc_core.web import option_list

REPO = Path(__file__).resolve().parent.parent.parent
CORE_STATIC = REPO / "core" / "vidoc_core" / "static"
STATIC = REPO / "docs" / "vidoc_docs" / "static"
WEB = REPO / "core" / "vidoc_core" / "web.py"
SERVER = REPO / "docs" / "vidoc_docs" / "server.py"

PAGE = (CORE_STATIC / "page.html").read_text()
BASE_CSS = (CORE_STATIC / "base.css").read_text()
SHARED_JS = (CORE_STATIC / "shared.js").read_text()
DOCS_HTML = (STATIC / "docs.html").read_text()
DOCS_FIELDS = (STATIC / "settings.html").read_text()
DOCS_CSS = (STATIC / "docs.css").read_text()
DOCS_JS = (STATIC / "docs.js").read_text()

SHARED_IDS = {
    "api_key", "authCode", "authPanel", "authStatus", "authSubmit", "authUrl", "base_url",
    "checkAuthButton", "cli_command", "closeDrawer", "drawer", "drop", "file", "installButton",
    "modal", "modalBox", "modalClose", "modalMessage", "modalTitle", "model", "ollama_url",
    "provider", "providerHint", "runs", "saveSettings", "settingsButton", "settingsPath",
    "signInButton", "stats", "whisper_model", "sample_fps",
}
DOCS_IDS = {"convertForm", "doc_type", "title", "style", "formats", "padding", "max_frames",
            "crop_mode", "vision"}
CLIPS_ONLY_IDS = {"clipForm", "clipGrid", "clipCount", "clipLength", "brief", "clipNames",
                  "findClips", "refind", "exportBar", "aspectChips", "captionChips",
                  "clip_chunk_chars", "caption_accent", "names_terms", "player", "sourceVideo"}
CLI_PROVIDERS = {"claude", "codex", "gemini", "cli"}

ALL_IDS = SHARED_IDS | DOCS_IDS


class DocsUIContractTests(TestCase):
    def test_hidden_attribute_is_authoritative(self):
        self.assertIn("[hidden]{ display: none !important; }", BASE_CSS)

    def test_ids_and_names_are_only_added_to(self):
        page = PAGE + DOCS_HTML + DOCS_FIELDS
        ids = set(re.findall(r'id="([^"]+)"', page))
        self.assertTrue(ALL_IDS <= ids, f"ids that disappeared: {sorted(ALL_IDS - ids)}")
        names = set(re.findall(r'name="([^"]+)"', page))
        self.assertTrue({"doc_type", "provider", "style", "title", "video", "viewport"} <= names)

    def test_no_duplicate_ids(self):
        ids = re.findall(r'id="([^"]+)"', PAGE + DOCS_HTML + DOCS_FIELDS)
        duplicates = {i for i in ids if ids.count(i) > 1}
        self.assertEqual(duplicates, set(), f"duplicate ids: {duplicates}")

    def test_the_clips_panel_is_not_in_the_docs_page(self):
        page = PAGE + DOCS_HTML + DOCS_FIELDS + DOCS_JS
        ids = set(re.findall(r'id="([^"]+)"', page))
        self.assertEqual(ids & CLIPS_ONLY_IDS, set(), "the docs UI still carries clip elements")
        self.assertNotIn("/clips/", page)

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
        self.assertIn(".drawer:not(.open){ visibility: hidden; }", BASE_CSS)
        self.assertIn('.drawer.open{ box-shadow: var(--shadow-lg);', BASE_CSS)

    def test_cli_endpoints_and_markup_wiring(self):
        web = WEB.read_text()
        self.assertIn('@router.get("/auth/install/{job_id}")', web)
        self.assertIn('def auth(provider: str = ""):', web)
        self.assertIn('/auth/status?provider=', SHARED_JS)
        self.assertIn('<p class="inline-error" id="authError" hidden></p>', PAGE)
        self.assertIn('<button type="button" id="signInButton" disabled>', PAGE)
        self.assertIn(".inline-error{", BASE_CSS)
        self.assertIn('id="updateButton"', PAGE)
        self.assertIn('id="modalActions"', PAGE)
        self.assertIn("offerReconnect", SHARED_JS)
        self.assertIn("application/json", SHARED_JS)
        self.assertIn("function postJSON(", SHARED_JS)
        self.assertIn("function getJSON(", SHARED_JS)
        self.assertIn("/retry/", DOCS_JS)
        self.assertIn("docs_router(", SERVER.read_text())

    def test_convert_posts_with_a_multipart_form(self):
        self.assertIn("fetch('/convert',{method:'POST',body})", DOCS_JS.replace(' ', '').replace('"', "'"))
        self.assertIn("<form id=\"convertForm\" enctype=\"multipart/form-data\">", DOCS_HTML)

    def test_doc_viewer_is_styled(self):
        self.assertIn(".doc h1{", DOCS_CSS)
        self.assertIn("figure img{", DOCS_CSS)
        self.assertIn(".type-card{", DOCS_CSS)
        self.assertIn(".format-chip[aria-pressed=\"true\"]{", DOCS_CSS)
        self.assertIn("--accent: #0f766e;", DOCS_CSS)
        self.assertIn("prefers-reduced-motion", DOCS_CSS)
        self.assertIn("@media (max-width: 480px)", DOCS_CSS)

    def test_document_type_is_a_set_of_cards(self):
        from vidoc_docs.doc import DOC_TYPES
        from vidoc_docs.server import type_cards_html

        cards = type_cards_html("quickstart")
        self.assertEqual(cards.count('class="type-card"'), len(DOC_TYPES))
        self.assertEqual(cards.count("<svg"), len(DOC_TYPES))
        for doc_type, description in DOC_TYPES.items():
            self.assertIn(f'data-doc-type="{doc_type}"', cards)
            self.assertIn(description, cards)
        self.assertIn('aria-pressed="true"', cards)
        self.assertNotIn("True", cards)  # the attribute must be lower-case

    def test_the_rendered_page_has_no_unfilled_placeholders(self):
        from vidoc_docs.server import index

        html = index()
        self.assertNotIn("__", html, "the page shell was not fully filled in")
        self.assertIn("vidoc docs", html)
        self.assertIn('data-doc-type="quickstart"', html)
        self.assertIn("/static/core/shared.js", html)

    def test_the_preview_is_sandboxed_and_progress_is_reported(self):
        self.assertIn('<iframe id="docPreview" sandbox=""', DOCS_HTML)
        self.assertNotIn("allow-scripts", DOCS_HTML)
        for stage in ("keyframes", "transcript", "regions", "writing", "cropping", "rendering"):
            self.assertIn(f'data-stage="{stage}"', DOCS_HTML)
        self.assertIn("/convert/", DOCS_JS)
        self.assertIn("copyMarkdown", DOCS_JS)

    def test_cli_volume_is_persistent_and_first_on_path(self):
        compose = (REPO / "docs" / "docker-compose.yml").read_text()
        self.assertIn("vidoc-docs-cli:/opt/cli", compose)
        self.assertIn("vidoc-docs-cli:", compose)
        dockerfile = (REPO / "docs" / "Dockerfile").read_text()
        self.assertIn("setup_22.x", dockerfile)
        self.assertIn("tesseract-ocr", dockerfile)
        self.assertIn("ENV PATH=/opt/cli/bin", dockerfile)
        readme = (REPO / "docs" / "README.md").read_text()
        self.assertIn("Do not bind-mount a host folder into `/opt/cli`", readme)


if __name__ == "__main__":
    import unittest

    unittest.main()
