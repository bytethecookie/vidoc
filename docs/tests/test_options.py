"""GET /options describes every document type and format."""
from __future__ import annotations

import unittest

from vidoc_docs.doc import DOC_TYPES
from vidoc_docs.routes import FORMAT_FILES, FORMAT_NOTES, docs_router


class OptionTests(unittest.TestCase):
    def test_every_format_is_described(self):
        self.assertEqual({FORMAT_FILES[name] for name in FORMAT_NOTES}, set(FORMAT_FILES.values()))

    def test_options_lists_the_document_types(self):
        endpoint = next(route.endpoint for route in docs_router().routes if route.path == "/options")
        self.assertEqual([item["value"] for item in endpoint()["doc_type"]], list(DOC_TYPES))


if __name__ == "__main__":
    unittest.main()
