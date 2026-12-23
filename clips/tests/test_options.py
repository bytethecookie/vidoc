"""The described options and the per-export accent colour."""
from __future__ import annotations

import os
import tempfile
import unittest
from unittest import mock

from vidoc import options
from vidoc.captions import POSITIONS, STYLES
from vidoc.reframe import ASPECT_TARGETS, FRAMINGS
from vidoc.routes import valid_accent


class OptionTests(unittest.TestCase):
    def test_every_choice_is_described_and_nothing_else_is(self):
        for values, notes in ((STYLES, options.CAPTIONS), (POSITIONS, options.CAPTION_POSITIONS),
                              (ASPECT_TARGETS, options.ASPECTS), (FRAMINGS, options.FRAMING)):
            self.assertEqual(set(values), set(notes))
            self.assertTrue(all(notes.values()))

    def test_accent_falls_back_to_the_saved_colour(self):
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.dict(os.environ, {"VIDOC_CONFIG": os.path.join(folder, "none.json")}):
            self.assertEqual(valid_accent(""), "#ffd43b")
            self.assertEqual(valid_accent(None), "#ffd43b")

    def test_accent_is_normalised_or_refused(self):
        self.assertEqual(valid_accent("FF0000"), "#ff0000")
        self.assertEqual(valid_accent("#00Ff00"), "#00ff00")
        for bad in ("red", "#fff", "#ff00001", "#ff0000}{\\pos"):
            with self.assertRaises(ValueError):
                valid_accent(bad)


if __name__ == "__main__":
    unittest.main()
