"""The settings file format survived the split.

`OLD_SETTINGS` is the exact JSON the single pre-split `vidoc.Settings` wrote (git
history: vidoc/settings.py at eb49e03). ClipsSettings loads it without choking on the
documentation keys, keeps its own values, and writes back every key it owns.
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from dataclasses import asdict

from vidoc.settings import ClipsSettings
from vidoc_core.settings_base import ENV_MAP, load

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

# keys that belong to the other product and are simply ignored by ClipsSettings
OTHER_PRODUCT_KEYS = {"doc_type", "title", "style", "max_frames", "padding", "vision",
                      "crop_mode", "formats"}


class ClipsSettingsCompatTests(unittest.TestCase):
    def setUp(self):
        # other modules in the suite put VIDOC_* variables in the environment; a settings
        # file is only meaningful here when nothing overrides it
        self.saved_env = {variable: os.environ.pop(variable)
                          for variable in ENV_MAP.values() if variable in os.environ}
        self.directory = tempfile.mkdtemp(prefix="vidoc-clips-settings")
        self.path = os.path.join(self.directory, "settings.json")
        with open(self.path, "w") as handle:
            json.dump(OLD_SETTINGS, handle, indent=2)

    def tearDown(self):
        os.environ.update(self.saved_env)
        shutil.rmtree(self.directory, ignore_errors=True)

    def test_clips_settings_keep_every_field_they_own(self):
        settings = load(ClipsSettings, self.path)
        for key, value in OLD_SETTINGS.items():
            if key not in OTHER_PRODUCT_KEYS:
                self.assertEqual(getattr(settings, key), value, f"{key} was lost")

    def test_clips_settings_ignore_the_documentation_keys(self):
        settings = load(ClipsSettings, self.path)
        for key in OTHER_PRODUCT_KEYS:
            self.assertFalse(hasattr(settings, key), f"ClipsSettings still has {key}")

    def test_the_clips_settings_file_keeps_its_own_keys_only(self):
        self.assertEqual(set(asdict(ClipsSettings())),
                         set(OLD_SETTINGS) - OTHER_PRODUCT_KEYS)

    def test_saving_round_trips_the_clips_fields(self):
        settings = load(ClipsSettings, self.path)
        settings.provider = "stub"
        target = os.path.join(self.directory, "round-trip.json")
        settings.save(target)
        with open(target) as handle:
            written = json.load(handle)
        expected = {key: value for key, value in OLD_SETTINGS.items() if key not in OTHER_PRODUCT_KEYS}
        expected["provider"] = "stub"
        self.assertEqual(written, expected)

    def test_vidoc_config_environment_variable_selects_the_clips_file(self):
        os.environ["VIDOC_CONFIG"] = self.path
        try:
            settings = load(ClipsSettings)
            self.assertEqual((settings.provider, settings.clip_chunk_chars), ("openai", 8000))
            self.assertEqual(settings.path(), self.path)
        finally:
            del os.environ["VIDOC_CONFIG"]

    def test_env_variables_fill_in_what_was_never_saved(self):
        os.environ["VIDOC_WHISPER_MODEL"] = "tiny"
        os.environ["VIDOC_CLIP_CHUNK_CHARS"] = "3000"
        try:
            saved = load(ClipsSettings, self.path)
            with open(self.path) as handle:
                on_disk = json.load(handle)
            self.assertEqual(saved.whisper_model, on_disk["whisper_model"], "a saved choice wins")
            settings = load(ClipsSettings, os.path.join(self.directory, "never-saved.json"))
            self.assertEqual(settings.whisper_model, "tiny")
            self.assertEqual(settings.clip_chunk_chars, "3000")  # env values stay strings, as before
            self.assertFalse(hasattr(settings, "max_frames"))
        finally:
            del os.environ["VIDOC_WHISPER_MODEL"]
            del os.environ["VIDOC_CLIP_CHUNK_CHARS"]

    def test_a_clips_only_file_loads_with_defaults_for_the_rest(self):
        clips_path = os.path.join(self.directory, "clips-only.json")
        with open(clips_path, "w") as handle:
            json.dump({"provider": "stub", "clip_chunk_chars": 4000, "caption_accent": "#000000"}, handle)
        settings = load(ClipsSettings, clips_path)
        self.assertEqual((settings.provider, settings.clip_chunk_chars, settings.caption_accent,
                          settings.whisper_model, settings.sample_fps),
                         ("stub", 4000, "#000000", "base", 2.0))


if __name__ == "__main__":
    unittest.main()
