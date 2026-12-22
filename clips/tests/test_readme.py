"""The Clips README and licence notes must be accurate and self-contained.

  python -m unittest clips.tests.test_readme
"""
from __future__ import annotations

import re
from pathlib import Path
from unittest import TestCase

REPO = Path(__file__).resolve().parent.parent.parent
PRODUCT = REPO / "clips"
ROOT_README = (REPO / "README.md").read_text()
README = (PRODUCT / "README.md").read_text()
THIRD_PARTY = (PRODUCT / "THIRD_PARTY.md").read_text()
COMPOSE = (PRODUCT / "docker-compose.yml").read_text()

PRIVATE_IP = re.compile(r"\b(?:10|172|192)\.\d+\.\d+\.\d+\b")
ABSOLUTE_HOME = re.compile(r"/home/[a-z0-9_-]+")
FORBIDDEN_WORDS = ["integration/", "CombinedSettings", "--mode", "vidoc/server.py", "vidoc-cache"]


class ClipsReadmeTests(TestCase):
    def test_relative_links_resolve(self):
        for text, base in ((README, PRODUCT), (THIRD_PARTY, PRODUCT), (ROOT_README, REPO)):
            for label, target in re.findall(r"\[([^\]]+)\]\((?!crop:)([^)#]+)", text):
                if target.startswith(("http://", "https://")):
                    continue
                first = target.lstrip("./").split("/")[0]
                if first in ("clips", "docs") and not (REPO / first).is_dir():
                    continue  # a slim image only carries its own product's folder
                self.assertTrue((base / target).resolve().exists(),
                                f"{base.name} links to {target!r} which does not exist")
    def test_no_leftovers_from_the_combined_app(self):
        for text, name in ((README, "clips/README.md"), (THIRD_PARTY, "clips/THIRD_PARTY.md")):
            for word in FORBIDDEN_WORDS:
                self.assertNotIn(word, text, f"{name} still mentions {word}")

    def test_no_machine_specific_addresses(self):
        combined = README + THIRD_PARTY + COMPOSE
        self.assertIsNone(PRIVATE_IP.search(combined), "a LAN address appears in the docs")
        self.assertIsNone(ABSOLUTE_HOME.search(combined), "an absolute home path appears in the docs")

    def test_quickstart_sections_exist(self):
        for heading in ("Quickstart", "The UI", "Flags", "Settings and environment", "Troubleshooting",
                        "Tests", "Licence"):
            self.assertIn(heading, README, f"clips/README.md is missing a {heading!r} section")
        self.assertIn("8000", README)
        self.assertIn("clips/Dockerfile", README)
        self.assertIn("run_tests.sh clips", README)

    def test_clips_only_claims_are_true(self):
        # the docs-only things must not be advertised to clip users
        for phrase in ("Tesseract", "reportlab", "python-docx", "doc_type"):
            self.assertTrue(phrase not in README or "not in this image" in README or "belong to vidoc-docs" in README,
                            f"clips/README.md mentions {phrase} without qualifying it")
        self.assertIn("YuNet", README)

    def test_the_sibling_product_is_linked(self):
        self.assertIn("docs/README.md", README)


if __name__ == "__main__":
    TestCase.maxDiff = None
    import unittest

    unittest.main()
