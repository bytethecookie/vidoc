"""Caption layout and serialisation tests. Pure Python: no ffmpeg, no network, no model.

Run inside the image:
  docker run --rm --entrypoint python vidoc -m unittest tests.test_captions
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import unittest

from vidoc import captions
from vidoc.clips import load_transcript
from vidoc.cut import FONTS_DIR
from vidoc_core.transcribe import Segment

LANDSCAPE = (1280, 720)
PORTRAIT = (1080, 1920)


def make_segment(start, end, text, words=None):
    return Segment(start, end, text, words)


def timed(start, end, words):
    """[(start, end, word), ...] from a list of words spread over a span."""
    span = end - start
    total = sum(len(word) for word in words) or 1
    out, elapsed = [], start
    for word in words:
        share = span * len(word) / total
        out.append((round(elapsed, 3), round(elapsed + share, 3), word))
        elapsed += share
    return out


class WordTests(unittest.TestCase):
    def test_words_are_used_when_present(self):
        segment = make_segment(10, 13, "one two three", [(10.0, 10.5, "one"), (10.5, 11.5, "two"), (11.5, 13.0, "three")])
        self.assertEqual(captions.segment_words(segment), [(10.0, 10.5, "one"), (10.5, 11.5, "two"), (11.5, 13.0, "three")])

    def test_fallback_spreads_the_duration_by_character_count(self):
        segment = make_segment(10, 20, "aaaa bb")   # 4 chars + 2 chars, spaces ignored
        words = captions.segment_words(segment)
        self.assertEqual([word for _, _, word in words], ["aaaa", "bb"])
        self.assertAlmostEqual(words[0][0], 10.0)
        self.assertAlmostEqual(words[0][1], 16.667, delta=0.01)  # 4/6 of 10s
        self.assertAlmostEqual(words[1][0], 16.667, delta=0.01)
        self.assertAlmostEqual(words[1][1], 20.0, delta=0.01)
        # the pieces tile the segment exactly - no drift, no overlap
        self.assertTrue(all(words[i][1] <= words[i + 1][0] + 1e-6 for i in range(len(words) - 1)))

    def test_empty_text_never_crashes(self):
        self.assertEqual(captions.segment_words(make_segment(5, 6, "")), [])
        self.assertEqual(captions.segment_words(make_segment(5, 6, "   ")), [])
        # a garbage word list falls back to the character-weighted spread
        self.assertEqual(captions.segment_words(make_segment(5, 6, "hi", [[]])), [(5.0, 6.0, "hi")])

    def test_malformed_word_lists_are_ignored_not_fatal(self):
        segment = make_segment(1, 3, "hello there", [("bad", "times", "hello"), None, {"start": 1.0, "end": 2.0, "word": "there"}])
        self.assertEqual(captions.segment_words(segment), [(1.0, 2.0, "there")])

    def test_words_in_range_are_clipped_to_the_range(self):
        segment = make_segment(10, 16, "a b c d", [(10, 11, "a"), (11, 12, "b"), (12, 13, "c"), (13, 14, "d")])
        out = captions.clip_words([segment], 11.5, 12.5)
        self.assertEqual(out, [(11.5, 12.0, "b"), (12.0, 12.5, "c")])
        self.assertEqual(captions.clip_words([segment], 20, 30), [])
        self.assertEqual(captions.clip_words([segment], 12, 12), [])
        # a word that starts before the clip but is spoken inside it still counts
        self.assertEqual(captions.clip_words([segment], 10.5, 11.0), [(10.5, 11.0, "a")])

    def test_times_are_rebased_to_the_clip_start(self):
        segment = make_segment(10, 14, "hello world", timed(10, 14, ["hello", "world"]))
        caps = captions.build_captions([segment], 10, 14, *LANDSCAPE, "clean")
        self.assertEqual(caps[0].start, 0.0)
        caps = captions.build_captions([segment], 11, 14, *LANDSCAPE, "clean")
        self.assertEqual(caps[0].start, 0.0)
        self.assertLessEqual(caps[-1].end, 3.0)


class GroupingTests(unittest.TestCase):
    SEGMENTS = [Segment(0, 12, "One two three four five six seven eight nine ten eleven twelve.",
                        timed(0, 12, "One two three four five six seven eight nine ten eleven twelve".split()))]

    def test_pop_keeps_short_phrases(self):
        caps = captions.build_captions(self.SEGMENTS, 0, 12, *LANDSCAPE, "pop")
        self.assertTrue(caps)
        for caption in caps:
            self.assertLessEqual(len(" ".join(caption.lines).split()), 4)
            self.assertLessEqual(len(caption.lines), 2)

    def test_every_line_fits_the_frame_width(self):
        for style in ("clean", "pop", "box", "minimal"):
            limit = captions.max_chars_per_line(1080, 1920, style)
            for caption in captions.build_captions(self.SEGMENTS, 0, 12, 1080, 1920, style):
                for line in caption.lines:
                    self.assertLessEqual(len(line), limit, f"{style}: line {line!r} is too wide")
                    self.assertLessEqual(len(caption.lines), 2)

    def test_breaks_happen_at_punctuation(self):
        segment = Segment(0, 8, "First sentence ends here. Then a new one starts.", timed(0, 8, "First sentence ends here. Then a new one starts.".split()))
        caps = captions.build_captions([segment], 0, 8, *LANDSCAPE, "clean")
        self.assertTrue(any(line.endswith(".") for line in caps[0].lines))

    def test_minimum_on_screen_time_and_gap_closing(self):
        # seven words crammed into two seconds: phrase boundaries land far closer than
        # 80ms, so the previous caption is extended rather than flickering
        segment = Segment(0, 2.0, "a b c d e f g", timed(0, 2.0, list("abcdefg")))
        caps = captions.build_captions([segment], 0, 2.0, 1280, 720, "pop")
        self.assertTrue(caps)
        for caption in caps:
            self.assertGreaterEqual(caption.end - caption.start, captions.MIN_ON_SCREEN - 1e-6)
        for previous, current in zip(caps, caps[1:]):
            self.assertLessEqual(previous.end, current.start)          # never overlap
            self.assertTrue(current.start - previous.end >= captions.MIN_GAP or
                            current.start == previous.end,
                            f"a {current.start - previous.end:.3f}s gap was left un-closed")

    def test_gaps_shorter_than_80ms_are_closed_by_extending_the_previous_caption(self):
        Caption = captions.Caption
        out = captions.tidy_captions([Caption(0.0, 1.00, ("one",), ((0.0, 1.0, "one",))),
                                      Caption(1.04, 2.00, ("two",), ((1.04, 2.0, "two",)))],
                                     0.0, 2.0, "clean")
        self.assertEqual([c.end for c in out], [1.04, 2.0])
        self.assertEqual(out[1].start, 1.04)

        out = captions.tidy_captions([Caption(0.0, 1.00, ("one",), ((0.0, 1.0, "one",))),
                                      Caption(1.30, 2.00, ("two",), ((1.3, 2.0, "two",)))],
                                     0.0, 2.0, "clean")
        self.assertEqual(out[0].end, 1.0)      # a 300ms gap is left alone

        out = captions.tidy_captions([Caption(0.0, 1.20, ("one",), ((0.0, 1.2, "one",))),
                                      Caption(1.00, 2.00, ("two",), ((1.0, 2.0, "two",)))],
                                     0.0, 2.0, "clean")
        self.assertLessEqual(out[0].end, out[1].start)

    def test_a_one_word_orphan_is_stretched_not_flashed(self):
        # "icon." lasts 0.2s and the next segment starts right after it: the caption is
        # widened to fit between its neighbours instead of flickering for 100ms
        segments = [Segment(1, 4, "then click the gear icon.",
                            [(3.0, 3.1, "then"), (3.1, 3.4, "click"), (3.4, 3.6, "the"),
                             (3.6, 3.9, "gear"), (4.0, 4.2, "icon.")]),
                    Segment(5.0, 7, "the panel opens.", [(5.0, 5.2, "the"), (5.2, 5.7, "panel"),
                                                         (5.7, 6.2, "opens.")])]
        caps = captions.build_captions(segments, 1, 7, 1280, 720, "pop")
        self.assertTrue(caps)
        for caption in caps:
            self.assertGreaterEqual(caption.end - caption.start, captions.MIN_ON_SCREEN - 1e-6)
        for previous, current in zip(caps, caps[1:]):
            self.assertLessEqual(previous.end, current.start)
        text = " ".join(" ".join(caption.lines) for caption in caps)
        self.assertEqual(text, "then click the gear icon. the panel opens.")

    def test_short_captions_are_merged_into_the_previous_one(self):
        segment = Segment(0, 6, "one two three four five.", timed(0, 6, ["one", "two", "three", "four", "five."]))
        caps = captions.build_captions([segment], 0, 6, 320, 240, "clean")
        for caption in caps:
            self.assertGreaterEqual(caption.end - caption.start, captions.MIN_ON_SCREEN - 1e-6)
            self.assertLessEqual(len(caption.lines), 2)
        self.assertEqual(" ".join(" ".join(c.lines) for c in caps), "one two three four five.")

    def test_no_style_produces_captions(self):
        self.assertEqual(captions.build_captions(self.SEGMENTS, 0, 12, *LANDSCAPE, "none"), [])

    def test_unknown_style_is_refused(self):
        with self.assertRaises(ValueError):
            captions.valid_style("karaoke")
        self.assertEqual(captions.valid_style(" POP "), "pop")


class AssTests(unittest.TestCase):
    def test_playres_is_the_output_frame(self):
        for width, height in (LANDSCAPE, PORTRAIT, (540, 960)):
            ass = captions.to_ass(captions.build_captions(GroupingTests.SEGMENTS, 0, 12, width, height, "clean"),
                                  width, height, "clean")
            self.assertIn(f"PlayResX: {width}", ass)
            self.assertIn(f"PlayResY: {height}", ass)

    def test_punctuation_and_unicode_are_escaped(self):
        text = captions.escape_ass("weird {braces} and \\ backslash, caf\u00e9 \u2192 ok\nsecond line")
        self.assertIn("\\{", text)
        self.assertIn("\\}", text)
        self.assertIn("\\\\", text)
        self.assertIn("\\N", text)
        self.assertIn("caf\u00e9", text)
        self.assertNotIn("\n", text)

    def test_ass_is_parseable_for_every_style(self):
        caps = captions.build_captions(GroupingTests.SEGMENTS, 2, 14, 1080, 1920, "pop")
        for style in captions.STYLES:
            if style == "none":
                continue
            ass = captions.to_ass(caps, 1080, 1920, style, "#6366f1")
            lines = [line for line in ass.splitlines() if line.strip()]
            self.assertIn("[Script Info]", lines)
            self.assertIn("ScriptType: v4.00+", lines)
            self.assertIn("[V4+ Styles]", lines)      # libass ignores a bare [Styles] section
            self.assertIn("[Events]", lines)
            style_lines = [line for line in lines if line.startswith("Style:")]
            self.assertEqual(len(style_lines), 1, style)
            self.assertEqual(len(style_lines[0][len("Style:"):].split(",")), 23, style)
            events = [line for line in lines if line.startswith("Dialogue:")]
            self.assertEqual(len(events), len(caps), style)
            for event in events:
                fields = event[len("Dialogue:"):].split(",", 9)
                self.assertEqual(len(fields), 10, style)
                for time in fields[1:3]:
                    self.assertTrue(re.fullmatch(r"\d+:\d{2}:\d{2}\.\d{2}", time.strip()), time)

    def test_ass_times_are_relative_and_ordered(self):
        caps = captions.build_captions(GroupingTests.SEGMENTS, 5, 12, 1280, 720, "clean")
        self.assertEqual(caps[0].start, 0.0)
        self.assertLessEqual(caps[-1].end, 7.0)
        for caption in caps:
            self.assertLess(caption.start, caption.end)

    def test_portrait_and_landscape_safe_zones(self):
        for style in ("clean", "pop", "box", "minimal"):
            alignment, margin = captions.caption_position(1080, 1920, style)
            self.assertEqual(alignment, 2)
            text_height = captions.MAX_LINES[style] * captions.font_size(style, 1080, 1920) * 1.2
            top = 1920 - margin - text_height
            self.assertLessEqual(1920 - margin, 0.78 * 1920 + 1, f"{style} sits inside the reserved bottom band")
            self.assertGreaterEqual(top, 0.10 * 1920, f"{style} creeps into the top band")

            alignment, margin = captions.caption_position(1280, 720, style)
            self.assertGreaterEqual(margin, 0.08 * 720, f"{style}: landscape needs at least an 8% bottom margin")
            if style == "pop":
                self.assertEqual(margin, int(0.30 * 720))
            elif style in ("clean", "box"):
                self.assertEqual(margin, int(round(0.08 * 720)))

    def test_font_sizes_and_margins_scale_with_the_output(self):
        portrait = captions.font_size("clean", 1080, 1920)
        landscape = captions.font_size("clean", 640, 360)
        self.assertGreater(portrait, landscape)
        self.assertEqual(captions.caption_position(1080, 1920, "clean")[1] / 1920,
                         captions.caption_position(540, 960, "clean")[1] / 960)  # same fraction
        self.assertGreater(captions.max_chars_per_line(1920, 1080, "clean"),
                           captions.max_chars_per_line(1080, 1920, "clean"))  # a wider frame fits more words

    def test_accent_colour_is_translated_to_ass_order(self):
        self.assertEqual(captions.ass_hex("#6366f1"), "&H00F16663")
        self.assertEqual(captions.ass_hex("#ffffff"), "&H00FFFFFF")
        self.assertEqual(captions.ass_hex("nonsense"), captions.ass_hex(captions.DEFAULT_ACCENT))
        self.assertEqual(captions.ass_hex("#000000", 0x55), "&H55000000")
        ass = captions.to_ass(captions.build_captions(GroupingTests.SEGMENTS, 0, 12, 1280, 720, "pop"),
                              1280, 720, "pop", "#ff0000")
        self.assertIn("&H0000FF&", ass)
        clean = captions.to_ass(captions.build_captions(GroupingTests.SEGMENTS, 0, 12, 1280, 720, "clean"),
                                1280, 720, "clean", "#ff0000")
        self.assertNotIn("&H0000FF&", clean, "only pop uses the accent")

    def test_pop_lights_one_word_at_a_time(self):
        words = ((1.0, 1.4, "one"), (1.5, 2.0, "two"))
        caption = captions.Caption(1.0, 2.0, ("one two",), words, (words,))
        on, off = "\\1c&H0000FF&", "\\1c&HFFFFFF&"
        self.assertEqual(captions.caption_text(caption, "pop", "#ff0000"),
                         "{" + on + "\\t(500,501," + off + ")}ONE {" + off + "\\t(500,501," + on + ")}TWO")

    def test_the_vendored_font_is_the_one_the_styles_ask_for(self):
        from PIL import ImageFont

        path = os.path.join(FONTS_DIR, "Montserrat-ExtraBold.ttf")
        family, weight = ImageFont.truetype(path, 100).getname()
        self.assertEqual(f"{family} {weight}", captions.FONT)
        self.assertTrue(os.path.exists(os.path.join(FONTS_DIR, "Montserrat-OFL.txt")), "the licence ships with it")

    def test_captions_fit_when_measured_with_the_real_font(self):
        from PIL import ImageFont

        path = os.path.join(FONTS_DIR, "Montserrat-ExtraBold.ttf")
        for width, height in ((1080, 1920), (1080, 1080), (1920, 1080)):
            for style in ("clean", "pop", "box", "minimal"):
                size = captions.font_size(style, width, height)
                font = ImageFont.truetype(path, 1000)
                scale = size / sum(font.getmetrics())      # libass sizes by ascent + descent
                for caption in captions.build_captions(GroupingTests.SEGMENTS, 0, 12, width, height, style):
                    for line in caption.lines:
                        line = line.upper() if style == "pop" else line
                        self.assertLess(font.getlength(line) * scale, width - 40, (style, line))


class SrtTests(unittest.TestCase):
    def test_srt_format(self):
        caps = captions.build_captions(GroupingTests.SEGMENTS, 0, 12, 1280, 720, "clean")
        srt = captions.to_srt(caps)
        blocks = [block for block in srt.strip().split("\n\n") if block]
        self.assertEqual(len(blocks), len(caps))
        for index, block in enumerate(blocks, start=1):
            number, timing, *text = block.split("\n")
            self.assertEqual(int(number), index)
            self.assertTrue(re.fullmatch(r"\d{2}:\d{2}:\d{2}\.\d{3} --> \d{2}:\d{2}:\d{2}\.\d{3}", timing), timing)
            self.assertLessEqual(len(text), 2)
        self.assertIn("One", srt)
        self.assertIn("twelve", srt)

    def test_empty_captions_produce_an_empty_file(self):
        self.assertEqual(captions.to_srt([]), "")


class TranscriptCompatibilityTests(unittest.TestCase):
    def test_old_transcript_without_words_still_loads(self):
        directory = tempfile.mkdtemp()
        path = os.path.join(directory, "transcript.json")
        with open(path, "w") as handle:
            json.dump({"duration": 30.0, "segments": [{"start": 1.0, "end": 4.0, "text": "hello there world"}]}, handle)
        segments, duration = load_transcript(path)
        self.assertEqual(duration, 30.0)
        self.assertEqual(segments[0].words, [])
        caps = captions.build_captions(segments, 1, 4, 1280, 720, "clean")
        self.assertTrue(caps)
        self.assertEqual(" ".join(" ".join(c.lines) for c in caps), "hello there world")

    def test_transcript_with_words_round_trips(self):
        directory = tempfile.mkdtemp()
        path = os.path.join(directory, "transcript.json")
        with open(path, "w") as handle:
            json.dump({"duration": 10.0,
                       "segments": [{"start": 1.0, "end": 3.0, "text": "two words",
                                     "words": [[1.0, 1.5, "two"], [1.5, 3.0, "words"]]}]}, handle)
        segments, _ = load_transcript(path)
        self.assertEqual(captions.segment_words(segments[0]), [(1.0, 1.5, "two"), (1.5, 3.0, "words")])
        self.assertEqual(load_transcript("/nonexistent/file.json"), None)


class PositionLayoutTests(unittest.TestCase):
    r"""caption_layout: alignment family, MarginV and the middle \pos anchor."""

    def test_auto_is_the_old_behaviour_for_every_style(self):
        for style in ("clean", "pop", "box", "minimal"):
            for size in ((1280, 720), (1080, 1920), (640, 360)):
                self.assertEqual(captions.caption_layout(*size, style),
                                 captions.caption_position(*size, style) + (None,), style)
        # auto ignores the offset slider entirely
        self.assertEqual(captions.caption_layout(1080, 1920, "clean", "auto", 40, 1),
                         captions.caption_layout(1080, 1920, "clean"))

    def test_alignment_families(self):
        for position, family in (("top", (7, 8, 9)), ("middle", (4, 5, 6)), ("bottom", (1, 2, 3))):
            alignment = captions.caption_layout(1280, 720, "clean", position)[0]
            self.assertIn(alignment, family, position)
        self.assertEqual(captions.caption_layout(1280, 720, "clean", "top")[0], 8)
        self.assertEqual(captions.caption_layout(1280, 720, "clean", "bottom")[0], 2)
        self.assertEqual(captions.caption_layout(1280, 720, "clean", "middle")[0], 5)

    def test_portrait_presets_stay_in_the_safe_zones(self):
        for style in ("clean", "pop", "box", "minimal"):
            margin_top = captions.caption_layout(1080, 1920, style, "top", 0)[1]
            self.assertGreaterEqual(margin_top, 0.10 * 1920 - 1, f"{style}: top band")
            margin_bottom = captions.caption_layout(1080, 1920, style, "bottom", 0)[1]
            self.assertGreaterEqual(margin_bottom, 0.22 * 1920 - 1, f"{style}: bottom band")
            self.assertEqual(captions.caption_layout(1080, 1920, style, "middle", 0)[2],
                             (540, 960), f"{style}: middle anchors at the centre")
        for style in ("clean", "box", "pop", "minimal"):
            self.assertGreaterEqual(captions.caption_layout(1280, 720, style, "bottom")[1], 0.08 * 720 - 1)

    def test_multi_line_blocks_grow_away_from_the_anchor_edge(self):
        # the anchored edge does not move: adding lines extends the block into the frame
        for lines in (1, 2, 3):
            self.assertEqual(captions.caption_layout(1080, 1920, "clean", "top", 0, lines)[1], 192)
            self.assertEqual(captions.caption_layout(1080, 1920, "clean", "bottom", 0, lines)[1], 422)
        self.assertGreater(captions.block_height(59, 2), captions.block_height(59, 1))
        self.assertGreater(captions.block_height(59, 3), captions.block_height(59, 2))
        self.assertGreaterEqual(captions.block_height(59, 1), 59)
        # the middle stays symmetric whatever the line count
        for lines in (1, 2, 3):
            self.assertEqual(captions.caption_layout(1080, 1920, "clean", "middle", 0, lines)[2][1], 960)

    def test_offsets_nudge_towards_the_middle_and_are_clamped(self):
        # positive = up
        self.assertEqual(captions.caption_layout(1280, 720, "clean", "bottom", 20)[1],
                         int(round(0.08 * 720)) + 144)
        self.assertEqual(captions.caption_layout(1280, 720, "clean", "top", 5)[1],
                         int(round(0.06 * 720)) - 36)
        self.assertEqual(captions.caption_layout(1280, 720, "clean", "middle", 20)[2][1],
                         int(round(720 / 2 - 720 * 0.2)))
        # the slider cannot push text out of the picture
        self.assertEqual(captions.caption_layout(1280, 720, "clean", "top", 40, 1)[1], 0)
        self.assertEqual(captions.caption_layout(1280, 720, "clean", "bottom", -40, 1)[1], 0)
        self.assertLessEqual(captions.caption_layout(1280, 720, "pop", "top", 40, 1)[1]
                             + captions.block_height(captions.font_size("pop", 1280, 720), 1), 720)

    def test_the_block_always_fits_in_the_frame(self):
        for width, height in ((1080, 1920), (1280, 720), (640, 360), (1080, 1080), (1920, 1080)):
            for position in ("auto", "top", "middle", "bottom"):
                for offset in (-40, -20, 0, 20, 40):
                    for lines in (1, 2, 3):
                        for style in ("clean", "pop", "box", "minimal"):
                            align, margin, anchor = captions.caption_layout(width, height, style,
                                                                           position, offset, lines)
                            block = captions.block_height(captions.font_size(style, width, height), lines)
                            if anchor is None:
                                self.assertGreaterEqual(margin, 0, (position, offset, style, lines))
                                self.assertLessEqual(margin + block, height, (position, offset, style, lines))
                            else:
                                self.assertGreaterEqual(anchor[1] - block / 2.0, 0.0, (position, offset, style, lines))
                                self.assertLessEqual(anchor[1] + block / 2.0, height, (position, offset, style, lines))

    def test_position_and_offset_are_validated(self):
        self.assertEqual(captions.valid_position(" TOP "), "top")
        self.assertEqual(captions.valid_position(None), "auto")
        for bad in ("above", "centre", "3:4", "sideways"):
            self.assertRaises(ValueError, captions.valid_position, bad)
        self.assertEqual(captions.valid_position(""), "auto", "no position means the old default")
        self.assertEqual(captions.valid_offset("25"), 25)
        self.assertEqual(captions.valid_offset(1000), 40)
        self.assertEqual(captions.valid_offset(-1000), -40)
        self.assertEqual(captions.valid_offset(None), 0)
        self.assertRaises(ValueError, captions.valid_offset, "up")

    def test_ass_output_carries_the_position(self):
        caps = [captions.Caption(0.5, 2.0, ("first line", "second line"),
                                 [(0.5, 1.0, "first"), (1.0, 2.0, "line")])]
        top = captions.to_ass(caps, 1080, 1920, "clean", position="top", offset=5)
        style_line = next(line for line in top.splitlines() if line.startswith("Style: Caption,"))
        fields = style_line.split(",")
        self.assertEqual(fields[18], "8", "top uses the top alignment family")
        self.assertEqual(int(fields[21]), 192 - int(0.05 * 1920))
        dialogue = next(line for line in top.splitlines() if line.startswith("Dialogue:"))
        self.assertEqual(int(dialogue.split(",")[7]), 96, "the per-caption margin is written per dialogue")
        middle = captions.to_ass(caps, 1080, 1920, "clean", position="middle")
        self.assertIn("{\\pos(540,960)}", middle)
        bottom = captions.to_ass(caps, 1280, 720, "clean", position="bottom")
        self.assertIn("Dialogue: 0,0:00:00.50,0:00:02.00,Caption,,0,0,58,", bottom)
        self.assertRaises(ValueError, captions.to_ass, caps, 1080, 1920, "clean", position="upper-left")

    def test_srt_is_unaffected_by_position(self):
        caps = captions.build_captions(
            [Segment(0.0, 3.0, "hello there friend",
                     [(0.0, 1.0, "hello"), (1.0, 2.0, "there"), (2.0, 3.0, "friend")])],
            0.0, 3.0, 1080, 1920, "clean")
        srt = captions.to_srt(caps)
        self.assertNotIn("pos", srt)
        self.assertNotIn("MarginV", srt)
        self.assertIn("-->", srt)

if __name__ == "__main__":
    unittest.main()
