"""The caption edit layer: word-level corrections in source time.

Pure Python - no ffmpeg, no model, no network. Run inside the image:
  docker run --rm --entrypoint python vidoc -m unittest tests.test_caption_edits
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

from vidoc import caption_edits, captions
from vidoc_core import transcribe
from vidoc.settings import ClipsSettings
from vidoc_core.transcribe import Segment

FRAME = (1280, 720)


def timed(start, end, words):
    """[(start, end, word), ...] spread over a span in proportion to word length."""
    span = end - start
    total = sum(len(word) for word in words) or 1
    out, elapsed = [], start
    for word in words:
        share = span * len(word) / total
        out.append((round(elapsed, 3), round(elapsed + share, 3), word))
        elapsed += share
    return out


def transcript():
    return [
        Segment(10.0, 16.0, "claude wrote the whisper transcript, then it shipped.",
                timed(10.0, 16.0, "claude wrote the whisper transcript, then it shipped.".split())),
        Segment(16.5, 20.0, "The Claude CLI is the part people mishear.",
                timed(16.5, 20.0, "The Claude CLI is the part people mishear.".split())),
    ]


class MappingTests(unittest.TestCase):
    def setUp(self):
        self.segments = transcript()
        self.lines = caption_edits.grouped_lines(self.segments, 10.0, 20.0, "clean", *FRAME)
        self.assertTrue(self.lines)

    def test_no_edits_is_a_copy_of_the_transcript(self):
        applied = captions.apply_edits(self.segments, [])
        self.assertEqual([segment.text for segment in applied], [segment.text for segment in self.segments])
        self.assertEqual(applied[0].words, self.segments[0].words)

    def test_the_transcript_objects_are_never_mutated(self):
        record = caption_edits.make_record(self.segments, 10.0, 11.1, "Zanzibar")
        captions.apply_edits(self.segments, [record])
        self.assertEqual(self.segments[0].words[0][2], "claude")
        self.assertEqual(self.segments[0].text, "claude wrote the whisper transcript, then it shipped.")

    def test_same_word_count_keeps_the_original_timings(self):
        line = self.lines[0]
        record = caption_edits.make_record(self.segments, line["source_start"], line["source_end"],
                                          "Claude wrote the Whisper transcript,")
        self.assertEqual([word["text"] for word in record["words"]],
                         ["Claude", "wrote", "the", "Whisper", "transcript,"])
        self.assertEqual([(word["start"], word["end"]) for word in record["words"]],
                         [(start, end) for start, end, _ in
                          captions.clip_words(self.segments, line["source_start"], line["source_end"])])

    def test_more_words_are_spread_over_the_line_span(self):
        line = self.lines[0]
        record = caption_edits.make_record(self.segments, line["source_start"], line["source_end"],
                                          "the quick brown fox jumped high")
        self.assertEqual(len(record["words"]), 6)
        self.assertAlmostEqual(record["words"][0]["start"], line["source_start"], places=3)
        self.assertAlmostEqual(record["words"][-1]["end"], line["source_end"], places=3)
        for previous, current in zip(record["words"], record["words"][1:]):
            self.assertAlmostEqual(previous["end"], current["start"], places=3)
        durations = [word["end"] - word["start"] for word in record["words"]]
        longest = max(durations)
        self.assertGreater(longest, min(durations))
        self.assertGreater(longest, 0.5)                       # "jumped" is the longest word
        self.assertTrue(all(duration >= captions.MIN_WORD_SECONDS for duration in durations))

    def test_fewer_words_still_tile_the_line(self):
        line = self.lines[0]
        record = caption_edits.make_record(self.segments, line["source_start"], line["source_end"], "one two three")
        self.assertEqual(len(record["words"]), 3)
        self.assertAlmostEqual(record["words"][0]["start"], line["source_start"], places=3)
        self.assertAlmostEqual(record["words"][-1]["end"], line["source_end"], places=3)

    def test_spreading_words_keeps_the_012_second_floor_when_there_is_room(self):
        spread = captions.spread_words(0.0, 1.2, ["aaaaaaaaaa", "b"])
        self.assertTrue(all(end - start >= captions.MIN_WORD_SECONDS for start, end, _ in spread))
        self.assertAlmostEqual(spread[0][1] - spread[0][0], 0.12 + 0.96 * 10 / 11, places=3)
        self.assertAlmostEqual(spread[-1][1], 1.2, places=3)

    def test_a_line_too_short_for_the_floor_is_tiled_equal_and_exact(self):
        spread = captions.spread_words(10.0, 10.5, ["a", "b", "c", "d", "e", "f"])
        self.assertAlmostEqual(spread[0][0], 10.0, places=3)
        self.assertAlmostEqual(spread[-1][1], 10.5, places=3)
        self.assertAlmostEqual(spread[0][1] - spread[0][0], 0.5 / 6, places=3)

    def test_an_empty_line_hides_the_caption_and_leaves_the_rest_alone(self):
        line = self.lines[1]
        record = caption_edits.make_record(self.segments, line["source_start"], line["source_end"], "")
        self.assertTrue(record["deleted"])
        burned = captions.build_captions(self.segments, 10.0, 20.0, *FRAME, "clean", [record])
        self.assertTrue(all("shipped" not in caption.text() for caption in burned))
        self.assertTrue(any("claude wrote the whisper transcript," in caption.text() for caption in burned))
        untouched = captions.build_captions(self.segments, 10.0, 20.0, *FRAME, "clean")
        self.assertTrue(any("The Claude CLI is the part people mishear." in caption.text()
                            for caption in untouched))

    def test_edits_show_up_in_the_burned_in_ass_and_the_srt(self):
        line = self.lines[0]
        record = caption_edits.make_record(self.segments, line["source_start"], line["source_end"],
                                          "Zanzibar wrote the whisper transcript,")
        caps = captions.build_captions(self.segments, 10.0, 20.0, *FRAME, "clean", [record])
        ass = captions.to_ass(caps, *FRAME, "clean")
        srt = captions.to_srt(caps)
        self.assertIn("Zanzibar", ass)
        self.assertIn("Zanzibar", srt)
        self.assertNotIn("claude", caps[0].text().lower())

    def test_a_line_keeps_beating_in_the_caption_after_a_trim(self):
        record = caption_edits.make_record(self.segments, 10.0, 14.174, "Zanzibar")
        for start, end in ((10.0, 20.0), (10.4, 13.0), (10.0, 11.2), (11.0, 15.5)):
            lines = caption_edits.editor_lines(self.segments, [record], start, end, "clean", *FRAME)
            self.assertTrue(lines, (start, end))
            self.assertIn("Zanzibar", " ".join(line["text"] for line in lines),
                         f"the edit disappeared when the clip became {start}-{end}")

    def test_a_word_straddling_the_trim_start_is_replaced_by_the_line(self):
        """The clip starts inside a word: the line's record must cover that word too."""
        segments = [Segment(0.4, 4.0, "the dashboard in Chrome, then click",
                            [(0.4, 0.7, "the"), (0.7, 1.1, "dashboard"), (1.1, 1.2, "in"),
                             (1.2, 1.5, "Chrome,"), (1.9, 2.2, "then"), (2.2, 2.5, "click")])]
        line = caption_edits.grouped_lines(segments, 0.5, 4.0, "clean", *FRAME)[0]
        self.assertAlmostEqual(line["source_start"], 0.5, places=3)
        record = caption_edits.make_record(segments, line["source_start"], line["source_end"], "Zanzibar")
        lines = caption_edits.editor_lines(segments, [record], 0.5, 4.0, "clean", *FRAME)
        self.assertEqual(lines[0]["text"], "Zanzibar")
        burned = captions.build_captions(segments, 0.5, 4.0, *FRAME, "clean", [record])
        self.assertIn("Zanzibar", burned[0].text())
        self.assertNotIn("dashboard", " ".join(caption.text() for caption in burned))

    def test_line_ids_are_stable_and_unknown_ids_are_refused(self):
        ids = [line["id"] for line in self.lines]
        self.assertEqual(ids, [caption_edits.line_id(index) for index in range(len(ids))])
        self.assertEqual(caption_edits.parse_line_id("l2"), 2)
        with self.assertRaises(ValueError):
            caption_edits.parse_line_id("line-3")
        with self.assertRaises(ValueError):
            caption_edits.save_lines("/tmp/vidoc-no-such-job", self.segments, 10.0, 20.0,
                                     "clean", *FRAME, [{"id": "l99", "text": "nope"}])

    def test_neighbouring_lines_are_not_swallowed_by_a_line_edit(self):
        first, second = self.lines[0], self.lines[1]
        record = caption_edits.make_record(self.segments, first["source_start"], first["source_end"],
                                          "one two three four five six seven")
        lines = caption_edits.editor_lines(self.segments, [record], 10.0, 20.0, "clean", *FRAME)
        self.assertEqual(lines[1]["original"], second["original"])
        self.assertFalse(lines[1]["edited"])
        burned = captions.build_captions(self.segments, 10.0, 20.0, *FRAME, "clean", [record])
        self.assertIn("shipped", " ".join(caption.text() for caption in burned))
        self.assertNotIn("whisper transcript", " ".join(caption.text() for caption in burned))


class SanitiseTests(unittest.TestCase):
    def test_control_characters_and_newlines_are_flattened(self):
        self.assertEqual(caption_edits.sanitise("hello\x00world\nagain\r\n"), "hello world again")
        self.assertEqual(caption_edits.sanitise("   a\t\t  b   "), "a b")

    def test_lines_are_capped_at_three_hundred_characters(self):
        self.assertEqual(len(caption_edits.sanitise("x" * 500)), 300)

    def test_unicode_survives(self):
        self.assertEqual(caption_edits.sanitise("Dr. Okonkwo — café"), "Dr. Okonkwo — café")

    def test_a_saved_line_is_sanitised_before_it_is_stored(self):
        work = tempfile.mkdtemp(prefix="vidoc-sanitise-")
        try:
            segments = transcript()
            line = caption_edits.grouped_lines(segments, 10.0, 20.0, "clean", *FRAME)[0]
            result = caption_edits.save_lines(work, segments, 10.0, 20.0, "clean", *FRAME,
                                             [{"id": line["id"], "text": "  a\x07b\n  c   " + "z" * 400}])
            stored = result["lines"][0]["text"]
            self.assertNotIn("\n", stored)
            self.assertNotIn("\x07", stored)
            self.assertEqual(len(stored), 300)
        finally:
            shutil.rmtree(work, ignore_errors=True)


class InjectionTests(unittest.TestCase):
    """Everything the user types ends up inside an ASS file, so it must be escaped."""

    def test_override_braces_are_rendered_literally(self):
        segments = [Segment(1.0, 4.0, "plain words here", timed(1.0, 4.0, ["plain", "words", "here"]))]
        record = caption_edits.make_record(segments, 1.0, 2.4, r"{\an8}{\fscx300}")
        caps = captions.build_captions(segments, 1.0, 4.0, *FRAME, "clean", [record])
        ass = captions.to_ass(caps, *FRAME, "clean")
        dialogue = [line for line in ass.splitlines() if line.startswith("Dialogue:")][-1]
        self.assertIn(r"\{\\an8\}\{\\fscx300\}", dialogue)
        self.assertNotIn("{\\an8}", dialogue)
        self.assertNotIn("{\\fscx", dialogue)
        pop = captions.to_ass(captions.build_captions(segments, 1.0, 4.0, *FRAME, "pop", [record]),
                              *FRAME, "pop")
        self.assertIn(r"\{\\FSCX300\}", pop)
        self.assertNotIn("{\\fscx", pop)

    def test_a_fake_srt_block_stays_one_line_of_text(self):
        segments = [Segment(1.0, 4.0, "one two three four five", timed(1.0, 4.0, "one two three four five".split()))]
        record = caption_edits.make_record(segments, 1.0, 2.6, "evil\n1\n00:00:00.000 --> 00:00:01.000 hack")
        self.assertNotIn("\n", " ".join(word["text"] for word in record["words"]))
        caps = captions.build_captions(segments, 1.0, 4.0, *FRAME, "clean", [record])
        srt = captions.to_srt(caps)
        blocks = [block for block in srt.strip().split("\n\n") if block]
        self.assertEqual(len(blocks), len(caps), "the injected text became its own subtitle")
        for block in blocks:
            self.assertTrue(block.splitlines()[0].isdigit())
        self.assertIn("evil 1 00:00:00.000 --> 00:00:01.000 hack", srt)

    def test_escape_ass_is_what_we_claim(self):
        self.assertEqual(captions.escape_ass(r"{\an8}"), r"\{\\an8\}")
        self.assertEqual(captions.escape_ass("a\nb"), "a\\Nb")


class ReplaceTests(unittest.TestCase):
    def setUp(self):
        self.segments = transcript()

    def test_whole_word_case_insensitive_and_capitalisation_is_kept(self):
        records = []
        count = caption_edits.replace_everywhere(self.segments, records, "claude", "kubernetes")
        self.assertEqual(count, 2)
        texts = sorted(word["text"] for record in records for word in record["words"])
        self.assertEqual(texts, ["Kubernetes", "kubernetes"])
        caps = captions.build_captions(self.segments, 10.0, 20.0, *FRAME, "clean", records)
        joined = " ".join(caption.text() for caption in caps).lower()
        self.assertIn("kubernetes", joined)
        self.assertNotIn("claude", joined)

    def test_only_whole_words_match(self):
        records = []
        segments = [Segment(0.0, 3.0, "Claude Claudes claude's claude",
                            timed(0.0, 3.0, ["Claude", "Claudes", "claude's", "claude"]))]
        count = caption_edits.replace_everywhere(segments, records, "claude", "Zanzibar")
        self.assertEqual(count, 2)
        texts = sorted(word["text"] for record in records for word in record["words"])
        self.assertEqual(texts, ["Zanzibar", "Zanzibar"])
        burned = captions.build_captions(segments, 0.0, 3.0, *FRAME, "clean", records)
        self.assertIn("Claudes", burned[0].text())

    def test_punctuation_stays_with_the_word(self):
        records = []
        segments = [Segment(0.0, 3.0, "said “clade” loudly", timed(0.0, 3.0, ["said", "“clade”", "loudly"]))]
        caption_edits.replace_everywhere(segments, records, "clade", "Claude")
        self.assertEqual(records[0]["words"][0]["text"], "“Claude”")

    def test_replace_after_a_line_edit_updates_that_line(self):
        line = caption_edits.grouped_lines(self.segments, 10.0, 20.0, "clean", *FRAME)[0]
        records = [caption_edits.make_record(self.segments, line["source_start"], line["source_end"],
                                            "the whisper model,")]
        count = caption_edits.replace_everywhere(self.segments, records, "whisper", "Whisper")
        self.assertGreaterEqual(count, 1)
        caps = captions.build_captions(self.segments, 10.0, 20.0, *FRAME, "clean", records)
        self.assertIn("the Whisper model,", caps[0].text())

    def test_empty_replacement_deletes_the_word(self):
        records = []
        count = caption_edits.replace_everywhere(self.segments, records, "shipped", "")
        self.assertEqual(count, 1)
        self.assertTrue(records[0]["deleted"])
        caps = captions.build_captions(self.segments, 14.174, 16.0, *FRAME, "clean", records)
        self.assertTrue(all("shipped" not in caption.text() for caption in caps))

    def test_bad_find_is_rejected(self):
        with self.assertRaises(ValueError):
            caption_edits.replace_everywhere(self.segments, [], "   ", "x")


class ResetAndFileTests(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="vidoc-edits-")
        os.makedirs(os.path.join(self.work, "work"), exist_ok=True)
        self.segments = transcript()
        with open(os.path.join(self.work, "work", "transcript.json"), "w") as handle:
            json.dump({"duration": 20.0,
                       "segments": [{"start": segment.start, "end": segment.end,
                                     "text": segment.text, "words": segment.words}
                                    for segment in self.segments]}, handle)
        self.transcript_path = os.path.join(self.work, "work", "transcript.json")
        self.lines = caption_edits.grouped_lines(self.segments, 10.0, 20.0, "clean", *FRAME)

    def tearDown(self):
        shutil.rmtree(self.work, ignore_errors=True)

    def test_transcript_on_disk_is_never_touched(self):
        with open(self.transcript_path, "rb") as handle:
            before = handle.read()
        result = caption_edits.save_lines(self.work, self.segments, 10.0, 20.0, "clean", *FRAME,
                                         [{"id": self.lines[0]["id"], "text": "Zanzibar wrote the whisper transcript,"}])
        with open(self.transcript_path, "rb") as handle:
            after = handle.read()
        self.assertEqual(after, before)
        self.assertTrue(os.path.exists(caption_edits.edits_path(self.work)))
        self.assertEqual(result["lines"][0]["text"], "Zanzibar wrote the whisper transcript,")
        self.assertTrue(result["lines"][0]["edited"])
        self.assertFalse(result["lines"][1]["edited"])

    def test_version_increments_on_every_save(self):
        first = caption_edits.save_lines(self.work, self.segments, 10.0, 20.0, "clean", *FRAME,
                                        [{"id": self.lines[0]["id"], "text": "one two three four five"}])
        second = caption_edits.save_lines(self.work, self.segments, 10.0, 20.0, "clean", *FRAME,
                                         [{"id": self.lines[0]["id"], "text": "two three four five six"}])
        self.assertEqual(second["version"], first["version"] + 1)
        self.assertEqual(len(caption_edits.load_edits(self.work)["records"]), 1)

    def test_reset_drops_the_edits(self):
        caption_edits.save_lines(self.work, self.segments, 10.0, 20.0, "clean", *FRAME,
                                 [{"id": self.lines[0]["id"], "text": "Zanzibar"}])
        records, dropped = caption_edits.reset_records(caption_edits.load_edits(self.work)["records"], 12.0, 16.0)
        self.assertEqual(dropped, 1)
        self.assertEqual(records, [])
        lines = caption_edits.editor_lines(self.segments, records, 10.0, 20.0, "clean", *FRAME)
        self.assertEqual(lines[0]["text"], lines[0]["original"])
        self.assertFalse(lines[0]["edited"])

    def test_reset_for_one_clip_leaves_other_clips_alone(self):
        caption_edits.save_lines(self.work, self.segments, 10.0, 16.0, "clean", *FRAME,
                                 [{"id": "l0", "text": "Zanzibar the whisper transcript,"}])
        caption_edits.save_lines(self.work, self.segments, 16.5, 20.0, "clean", *FRAME,
                                 [{"id": "l0", "text": "the Claude CLI"}])
        kept, dropped = caption_edits.reset_records(caption_edits.load_edits(self.work)["records"], 10.0, 16.0)
        self.assertEqual(dropped, 1)
        self.assertEqual(len(kept), 1)
        lines = caption_edits.editor_lines(self.segments, kept, 16.5, 20.0, "clean", *FRAME)
        self.assertEqual(lines[0]["text"], "the Claude CLI")

    def test_a_replacement_line_is_written_back_with_the_edits(self):
        """A refind reuses the transcript, so the same records apply to the new clip ranges."""
        caption_edits.save_lines(self.work, self.segments, 10.0, 20.0, "clean", *FRAME,
                                 [{"id": "l0", "text": "Zanzibar wrote the whisper transcript,"}])
        records = caption_edits.load_edits(self.work)["records"]
        lines = caption_edits.editor_lines(self.segments, records, 11.0, 14.0, "pop", 1080, 1920)
        self.assertTrue(lines)
        self.assertIn("wrote", " ".join(line["text"] for line in lines))

    def test_a_line_id_from_a_different_style_range_is_refused(self):
        with self.assertRaises(ValueError):
            caption_edits.save_lines(self.work, self.segments, 16.5, 20.0, "clean", *FRAME,
                                     [{"id": "l5", "text": "nope"}])


class InitialPromptTests(unittest.TestCase):
    """Whisper's initial_prompt gets the Names & terms list - for a new transcription only."""

    def test_initial_prompt_is_passed_to_the_model(self):
        captured = {}

        class FakeModel:
            def __init__(self, name, device="cpu", compute_type="int8"):
                captured["model"] = name

            def transcribe(self, audio, **kwargs):
                captured["kwargs"] = kwargs
                return iter([]), {}

        with patch("faster_whisper.WhisperModel", FakeModel):
            transcribe.transcribe("/tmp/definitely-not-a-video.mp4",
                                  ClipsSettings(whisper_model="tiny", names_terms="Anthropic, Kubernetes"))
        self.assertEqual(captured["kwargs"].get("initial_prompt"), "Anthropic, Kubernetes")
        self.assertTrue(captured["kwargs"].get("word_timestamps"))

    def test_blank_terms_mean_no_prompt(self):
        captured = {}

        class FakeModel:
            def __init__(self, *args, **kwargs):
                pass

            def transcribe(self, audio, **kwargs):
                captured["kwargs"] = kwargs
                return iter([]), {}

        with patch("faster_whisper.WhisperModel", FakeModel):
            transcribe.transcribe("/tmp/definitely-not-a-video.mp4", ClipsSettings(whisper_model="tiny"))
        self.assertIsNone(captured["kwargs"].get("initial_prompt"))


if __name__ == "__main__":
    unittest.main()
