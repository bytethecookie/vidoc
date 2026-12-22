"""The vidoc-docs README and licence notes must be accurate and self-contained.

  python -m unittest docs.tests.test_readme
"""
from __future__ import annotations

import re
from pathlib import Path
from unittest import TestCase

REPO = Path(__file__).resolve().parent.parent.parent
PRODUCT = REPO / "docs"
ROOT_README = (REPO / "README.md").read_text()
README = (PRODUCT / "README.md").read_text()
THIRD_PARTY = (PRODUCT / "THIRD_PARTY.md").read_text()
COMPOSE = (PRODUCT / "docker-compose.yml").read_text()

PRIVATE_IP = re.compile(r"\b(?:10|172|192)\.\d+\.\d+\.\d+\b")
ABSOLUTE_HOME = re.compile(r"/home/[a-z0-9_-]+")
FORBIDDEN_WORDS = ["integration/", "CombinedSettings", "--mode", "vidoc_docs/server.py --mode"]


class DocsReadmeTests(TestCase):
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
        for text, name in ((README, "docs/README.md"), (THIRD_PARTY, "docs/THIRD_PARTY.md")):
            for word in FORBIDDEN_WORDS:
                self.assertNotIn(word, text, f"{name} still mentions {word}")

    def test_no_machine_specific_addresses(self):
        combined = README + THIRD_PARTY + COMPOSE
        self.assertIsNone(PRIVATE_IP.search(combined), "a LAN address appears in the docs")
        self.assertIsNone(ABSOLUTE_HOME.search(combined), "an absolute home path appears in the docs")

    def test_quickstart_sections_exist(self):
        for heading in ("Quickstart", "The UI", "How it works", "Document types", "Flags",
                        "Settings and environment", "Troubleshooting", "Tests", "Licence"):
            self.assertIn(heading, README, f"docs/README.md is missing a {heading!r} section")
        self.assertIn("8001", README)
        self.assertIn("docs/Dockerfile", README)
        self.assertIn("run_tests.sh docs", README)
        self.assertIn("VIDOC_DOCS_CONFIG", README)
        self.assertIn("vidoc-docs-history.json", README)

    def test_every_document_type_is_documented(self):
        from vidoc_docs.doc import DOC_TYPES

        for doc_type in DOC_TYPES:
            self.assertIn(doc_type, README, f"{doc_type} is not described in the README")

    def test_clips_only_claims_are_absent(self):
        for phrase in ("YuNet", "caption_accent", "clip_chunk_chars", "reframe.py"):
            self.assertNotIn(phrase, README, f"the docs README talks about {phrase}, which is a Clips feature")

    def test_the_sibling_product_is_linked(self):
        self.assertIn("clips/README.md", README)


if __name__ == "__main__":
    import unittest

    unittest.main()
