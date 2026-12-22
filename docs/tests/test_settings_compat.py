"""vidoc-docs settings survive the split.

`OLD_SETTINGS` is the exact JSON the pre-split `vidoc.Settings` wrote (git history:
vidoc/settings.py at eb49e03). DocsSettings ignores the clip keys and writes its own file
(VIDOC_DOCS_CONFIG / /data/vidoc-docs-settings.json).
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from dataclasses import asdict

from vidoc_core.settings_base import ENV_MAP, load
from vidoc_docs.settings import DocsSettings

OLD_SETTINGS = {
    "provider": "openai",
    "model": "gpt-4o-mini",
    "api_key": "not-a-real-key",
    "base_url": "https://api.openai.com/v1",
    "ollama_url": "http://localhost:11434",
    "cli_command": "claude -p",
    "doc_type": "runbook",
    "title": "Acme dashboard",
    "style": "terse, numbered steps",
    "whisper_model": "small",
    "whisper_device": "cpu",
    "compute_type": "int8",
    "sample_fps": 1.5,
    "max_frames": 60,
    "padding": 0.2,
    "vision": True,
    "crop_mode": "highlighted-frame",
    "clip_chunk_chars": 8000,
    "caption_accent": "#123456",
    "names_terms": "Acme, Priya",
    "formats": ["markdown", "html", "pdf", "docx"],
}

CLIP_ONLY_KEYS = {"clip_chunk_chars", "caption_accent"}  # names_terms is shared (both transcribe)


class DocsSettingsCompatTests(unittest.TestCase):
    def setUp(self):
        self.saved_env = {variable: os.environ.pop(variable)
                          for variable in ENV_MAP.values() if variable in os.environ}
        self.directory = tempfile.mkdtemp(prefix="vidoc-docs-settings")
        self.path = os.path.join(self.directory, "settings.json")
        with open(self.path, "w") as handle:
            json.dump(OLD_SETTINGS, handle, indent=2)

    def tearDown(self):
        os.environ.update(self.saved_env)
        shutil.rmtree(self.directory, ignore_errors=True)

    def test_docs_settings_keep_every_field_they_own(self):
        settings = load(DocsSettings, self.path)
        for key, value in OLD_SETTINGS.items():
            if key not in CLIP_ONLY_KEYS:
                self.assertEqual(getattr(settings, key), value, f"{key} was lost")

    def test_docs_settings_ignore_the_clip_keys(self):
        settings = load(DocsSettings, self.path)
        for key in CLIP_ONLY_KEYS:
            self.assertFalse(hasattr(settings, key), f"DocsSettings still has {key}")

    def test_the_docs_settings_file_keeps_its_own_keys_only(self):
        self.assertEqual(set(asdict(DocsSettings())), set(OLD_SETTINGS) - CLIP_ONLY_KEYS)

    def test_saving_round_trips_the_docs_fields(self):
        settings = load(DocsSettings, self.path)
        settings.doc_type = "faq"
        target = os.path.join(self.directory, "round-trip.json")
        settings.save(target)
        with open(target) as handle:
            written = json.load(handle)
        expected = {key: value for key, value in OLD_SETTINGS.items() if key not in CLIP_ONLY_KEYS}
        expected["doc_type"] = "faq"
        self.assertEqual(written, expected)

    def test_docs_use_their_own_settings_file_by_default(self):
        self.assertEqual(DocsSettings.CONFIG_ENV, "VIDOC_DOCS_CONFIG")
        self.assertIn("/data/vidoc-docs-settings.json", DocsSettings.CONFIG_FILES)
        os.environ["VIDOC_DOCS_CONFIG"] = self.path
        try:
            settings = load(DocsSettings)
            self.assertEqual((settings.doc_type, settings.max_frames), ("runbook", 60))
            self.assertEqual(settings.path(), self.path)
        finally:
            del os.environ["VIDOC_DOCS_CONFIG"]

    def test_env_variables_fill_in_what_was_never_saved(self):
        os.environ["VIDOC_WHISPER_MODEL"] = "tiny"
        os.environ["VIDOC_STYLE"] = "one line per step"
        try:
            saved = load(DocsSettings, self.path)
            with open(self.path) as handle:
                on_disk = json.load(handle)
            self.assertEqual(saved.whisper_model, on_disk["whisper_model"], "a saved choice wins")
            settings = load(DocsSettings, os.path.join(self.directory, "never-saved.json"))
            self.assertEqual(settings.whisper_model, "tiny")
            self.assertEqual(settings.style, "one line per step")
            self.assertFalse(hasattr(settings, "clip_chunk_chars"))
        finally:
            del os.environ["VIDOC_WHISPER_MODEL"]
            del os.environ["VIDOC_STYLE"]

    def test_a_docs_only_file_loads_with_defaults_for_the_rest(self):
        docs_path = os.path.join(self.directory, "docs-only.json")
        with open(docs_path, "w") as handle:
            json.dump({"provider": "stub", "doc_type": "tutorial", "formats": ["markdown"]}, handle)
        settings = load(DocsSettings, docs_path)
        self.assertEqual((settings.provider, settings.doc_type, settings.formats,
                          settings.padding, settings.crop_mode),
                         ("stub", "tutorial", ["markdown"], 0.10, "crop"))


if __name__ == "__main__":
    unittest.main()
