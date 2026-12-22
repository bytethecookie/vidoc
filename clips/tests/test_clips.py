"""Clips finder tests. Every model used here is a fake: either an in-process stub
class or clips/tests/fake_clips_llm.py run through the CLI harness. No vendor is called."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from vidoc import clips
from vidoc.settings import ClipsSettings
from vidoc_core.transcribe import Segment


def make_segments(script):
    """script: [(start, end, text), ...]"""
    return [Segment(start, end, text) for start, end, text in script]


# a 120s talking head: sentences of ~4s, pauses at 32s and 76s
TALK = make_segments([
    (0.0, 4.0, "Here is how to set the timer before you start."),
    (4.0, 8.0, "The timer matters because the bake fails if you rush it."),
    (8.0, 12.0, "Nobody tells you that the oven needs ten minutes to warm."),
    (12.0, 16.0, "So put the pan in cold and wait."),
    (16.0, 20.0, "Then turn the heat down after the first minute."),
    (20.0, 24.0, "That single change saves the whole dish."),
    (24.0, 28.0, "I learned it the hard way three times."),
    (32.0, 36.0, "Now the second trick is the salt."),
    (36.0, 40.0, "Salt at the end, never at the beginning."),
    (40.0, 44.0, "It keeps the moisture exactly where you want it."),
    (44.0, 48.0, "Try it once and you will never go back."),
    (48.0, 52.0, "The same idea works for roasts and for soup."),
    (52.0, 56.0, "That is the whole method, honestly."),
    (76.0, 80.0, "Finally, clean the pan while it is still warm."),
    (80.0, 84.0, "A cold pan sticks and wastes your evening."),
    (84.0, 88.0, "Ten seconds now saves twenty later."),
    (88.0, 92.0, "That is the last tip for today."),
    (92.0, 96.0, "Thanks for watching, see you next week."),
])

LONG = [Segment(i * 4.0, i * 4.0 + 4.0, "Sentence number %d explains a step in the process in plain words." % i)
        for i in range(60)]  # ~2700 chars


class FakeProvider:
    """Programmable stand-in for a model: a list of replies, one per call."""
    name = "fake"

    def __init__(self, replies):
        self.replies = list(replies)
        self.prompts = []

    def generate(self, prompt, images=None):
        self.prompts.append(prompt)
        if self.replies:
            return self.replies.pop(0)
        return "[]"


class ClipsUnitTests(unittest.TestCase):
    # --- chunking ---
    def test_small_transcript_is_one_chunk(self):
        self.assertEqual(len(clips.chunk_transcript(TALK, 6000)), 1)

    def test_chunks_break_on_segment_boundaries_with_overlap(self):
        chunks = clips.chunk_transcript(LONG, 1500)
        self.assertGreater(len(chunks), 1)
        chars = [sum(len(s.text) + 1 for s in chunk) for chunk in chunks]
        self.assertTrue(all(c <= 1600 for c in chars), chars)
        # every chunk except the last starts before the previous one ended (overlap)
        for previous, current in zip(chunks, chunks[1:]):
            self.assertTrue(current[0].start <= previous[-1].start)
            self.assertGreater(len(current), 1)
        # the last chunk starts inside the previous chunk
        self.assertGreater(chunks[-1][0].start, 0)

    def test_chunk_limit_is_never_below_the_minimum(self):
        self.assertEqual(clips.chunk_chars(ClipsSettings(clip_chunk_chars=100)), 1500)
        self.assertEqual(clips.chunk_chars(ClipsSettings(clip_chunk_chars=4000)), 4000)

    def test_prompt_shows_mm_ss_prefixes_and_the_rules(self):
        prompt = clips.build_prompt(TALK[:3], clips.normalize_params({}), 120)
        self.assertIn("[00:00] Here is how to set the timer", prompt)
        for phrase in ("self-contained", "beginning of a thought", "natural finish",
                       "middle of a sentence", "strong hook in the first sentence"):
            self.assertIn(phrase, prompt)

    # --- JSON extraction ---
    def test_extract_json_from_fence_prose_and_truncation(self):
        good = [{"start": 10, "end": 40, "title": "a", "hook": "b", "score": 80, "reason": "c"}]
        self.assertEqual(clips.extract_json("Here you go:\n```json\n%s\n```" % json.dumps(good)), good)
        self.assertEqual(clips.extract_json("Sure! " + json.dumps(good) + " Hope that helps."), good)
        self.assertEqual(clips.extract_json('{"clips": %s}' % json.dumps(good)), {"clips": good})
        broken = '[{"start": 10, "end": 40, "title": "a"}, {"start": 50, "end": 80, "score": 70'
        items = clips.extract_json(broken)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["end"], 40)
        self.assertIsNone(clips.extract_json("no json here at all"))

    def test_coerce_clips_accepts_mm_ss_and_drops_nonsense(self):
        items = clips.coerce_clips([
            {"start": "1:30", "end": "2:00", "title": "x"},
            {"start": 10, "end": 10, "title": "zero length"},
            {"start": None, "end": 5},
            {"begin": 5.0, "stop": 30.0},
        ])
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["start"], 90.0)
        self.assertEqual(items[1]["start"], 5.0)
        self.assertEqual(items[0]["score"], 50)

    # --- retry once ---
    def test_retry_once_then_succeeds(self):
        provider = FakeProvider(["I cannot answer that.", json.dumps(
            [{"start": 4, "end": 32, "title": "timer", "hook": "Here is how", "score": 88, "reason": "clean start"}])])
        with patch.object(clips, "make_provider", lambda settings: provider):
            found, warnings = clips.find_clips(TALK, 120, ClipsSettings(), {"count": 3})
        self.assertEqual(len(provider.prompts), 2)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].source, "llm")
        self.assertIn("did not return usable JSON", " ".join(warnings))

    def test_garbage_everywhere_falls_back_to_heuristic(self):
        provider = FakeProvider(["garbage one", "garbage two"])
        with patch.object(clips, "make_provider", lambda settings: provider):
            found, warnings = clips.find_clips(TALK, 120, ClipsSettings(), {"count": 4})
        self.assertTrue(found)
        self.assertTrue(all(clip.source == "heuristic" for clip in found))
        self.assertTrue(any("did not return usable JSON" in warning for warning in warnings))

    def test_provider_error_propagates_instead_of_crashing_silently(self):
        from vidoc_core.providers import AuthExpired
        class Angry:
            name = "fake"
            def generate(self, prompt, images=None):
                raise AuthExpired("claude is not signed in any more")
        with patch.object(clips, "make_provider", lambda settings: Angry()):
            with self.assertRaises(AuthExpired):
                clips.find_clips(TALK, 120, ClipsSettings(), {"count": 2})

    def test_cli_harness_is_used_through_VIDOC_CLI_script(self):
        script = os.path.join(os.path.dirname(__file__), "fake_clips_llm.py")
        settings = ClipsSettings(provider="cli", cli_command=f"{sys.executable} {script}")
        with patch.object(clips, "chunk_chars", lambda settings: 1500):
            found, warnings = clips.find_clips(LONG, 240, settings, {"count": 3, "min_len": 20, "max_len": 60})
        self.assertTrue(found, warnings)
        self.assertTrue(all(clip.source == "llm" for clip in found))
        self.assertTrue(all(clip.end - clip.start <= 60 for clip in found))

    # --- clamping, snapping, length, overlap ---
    def test_snap_clamp_and_length_rules(self):
        params = clips.normalize_params({"min_len": 20, "max_len": 60})
        self.assertEqual(clips.snap_pair(-5, 200, TALK, 120, params), (0.0, 56.0))  # clamped, then snapped to boundaries
        self.assertEqual(clips.snap_pair(3.4, 20.4, TALK, 120, params), (4.0, 24.0))  # snapped, then extended to min length
        self.assertEqual(clips.snap_pair(200, 300, TALK, 120, params), (76.0, 96.0))  # past the end -> last real window
        # too short gets extended to the next segment end
        self.assertEqual(clips.snap_pair(30.0, 33.0, TALK, 120, params), (32.0, 52.0))
        # nothing long enough exists -> dropped
        short = [Segment(0.0, 2.0, "one"), Segment(8.0, 9.0, "two")]
        self.assertIsNone(clips.snap_pair(8.0, 9.0, short, 10, clips.normalize_params({"min_len": 20})))
        # no transcript: clamp only
        self.assertEqual(clips.snap_pair(10, 12, [], 60, clips.normalize_params({"min_len": 20, "max_len": 30})),
                         (10.0, 30.0))

    def test_overlap_dedupe_keeps_the_higher_score(self):
        a = clips.Clip(id="a", start=10, end=50, title="a", hook="", score=90, reason="", source="llm")
        b = clips.Clip(id="b", start=30, end=60, title="b", hook="", score=50, reason="", source="llm")
        kept = clips.dedupe([a, b], 5)
        self.assertEqual([clip.id for clip in kept], ["a"])
        # an overlap under half of the shorter clip survives
        c = clips.Clip(id="c", start=55, end=90, title="c", hook="", score=60, reason="", source="llm")
        self.assertEqual([clip.id for clip in clips.dedupe([a, b, c], 5)], ["a", "c"])

    def test_global_rank_returns_top_count_sorted_by_start(self):
        payload = json.dumps([
            {"start": 0, "end": 30, "title": "first", "score": 70},
            {"start": 60, "end": 90, "title": "second", "score": 95},
            {"start": 30, "end": 60, "title": "third", "score": 80},
            {"start": 90, "end": 119, "title": "fourth", "score": 40},
        ])
        provider = FakeProvider([payload, payload])  # two chunks see the same candidates
        with patch.object(clips, "make_provider", lambda settings: provider), \
             patch.object(clips, "chunk_transcript", lambda segments, limit, overlap=0.15: [TALK, TALK]):
            found, warnings = clips.find_clips(TALK, 120, ClipsSettings(clip_chunk_chars=6000), {"count": 2})
        self.assertEqual(warnings, [])
        # the highest scores win, and the answer comes back in start order
        self.assertEqual([(clip.title, clip.score) for clip in found], [("third", 80), ("second", 95)])
        self.assertEqual([clip.start for clip in found], [32.0, 52.0])
        self.assertTrue(all(clip.source == "llm" for clip in found))

    def test_normalize_params_bounds(self):
        self.assertEqual(clips.normalize_params({"count": 40})["count"], 15)
        self.assertEqual(clips.normalize_params({"count": 0})["count"], 1)
        self.assertEqual(clips.normalize_params({"count": "nonsense"})["count"], 5)
        self.assertEqual(clips.normalize_params({"min_len": 90, "max_len": 30})["min_len"], 30)
        self.assertEqual(clips.normalize_params(None)["max_len"], 90.0)

    # --- heuristic ---
    def test_heuristic_finds_pause_bounded_windows(self):
        params = clips.normalize_params({"count": 5, "min_len": 20, "max_len": 60})
        found = clips.heuristic_clips(TALK, 120, params)
        self.assertTrue(found)
        for clip in found:
            self.assertGreaterEqual(clip["end"] - clip["start"], 20)
            self.assertLessEqual(clip["end"] - clip["start"], 60)
            self.assertTrue(clip["title"])
            self.assertTrue(clip["hook"])
        starts = [clip["start"] for clip in found]
        self.assertEqual(starts, sorted(starts))
        self.assertEqual(len(found), 5)
        # every window ends on a sentence boundary, never mid-sentence
        self.assertTrue(all(clip["end"] % 4 == 0 for clip in found), found)

    def test_sentence_spans_split_merged_segments(self):
        spans = clips.sentence_spans([Segment(0.0, 10.0, "First idea here. Second one is longer here!")])
        self.assertEqual(len(spans), 2)
        self.assertEqual(spans[0][0], 0.0)
        self.assertAlmostEqual(spans[0][1], 3.75, 2)  # 3 of 8 words of a 10s segment
        self.assertEqual(spans[1][1], 10.0)
        self.assertTrue(spans[1][2].endswith("!"))

    def test_titles_stop_at_the_end_of_a_sentence(self):
        self.assertEqual(clips.clip_title("Set the timer before you start. And then wait."),
                         "Set the timer before you start")
        long = ("a really long run of words that keeps going and going, then another clause "
                "that is also quite long and never ends")
        title = clips.clip_title(long)
        self.assertLessEqual(len(title), 71)
        self.assertTrue(title.endswith("…"), title)
        params = clips.normalize_params({"count": 5, "min_len": 20, "max_len": 60})
        for clip in clips.heuristic_clips(TALK, 120, params):
            self.assertNotIn(".", clip["title"], clip["title"])   # never a mid-phrase cut
            self.assertTrue(clip["hook"].endswith((".", "!", "?")), clip["hook"])

    def test_brief_biases_the_heuristic(self):
        params = clips.normalize_params({"count": 3, "min_len": 20, "max_len": 60})
        plain = clips.heuristic_clips(TALK, 120, params)
        with_brief = clips.heuristic_clips(TALK, 120, dict(params, brief="salt and timer"))
        self.assertTrue(any("salt" in clip["title"].lower() or "timer" in clip["title"].lower() for clip in with_brief))
        self.assertNotEqual([clip["score"] for clip in plain], [clip["score"] for clip in with_brief])

    def test_short_video_relaxes_the_minimum_length(self):
        with tempfile.TemporaryDirectory() as work:
            video = os.path.join(work, "short.mp4")
            subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                            "-f", "lavfi", "-i", "testsrc=duration=15:s=320x240:r=30", video], check=True)
            os.makedirs(os.path.join(work, "work"), exist_ok=True)
            with open(os.path.join(work, "work", "transcript.json"), "w") as handle:
                json.dump({"duration": 15.0, "segments": [
                    {"start": 0.0, "end": 5.0, "text": "One thing worth saying."},
                    {"start": 5.0, "end": 10.0, "text": "Another thing that follows it."},
                    {"start": 10.0, "end": 14.5, "text": "And a last one."}]}, handle)
            result = clips.run_clips(video, work, ClipsSettings(), {"count": 3, "min_len": 30, "max_len": 90})
            self.assertTrue(result["clips"], result["warnings"])
            self.assertTrue(any("minimum clip length was lowered" in warning for warning in result["warnings"]),
                          result["warnings"])

    def test_no_speech_returns_a_result_not_an_exception(self):
        with tempfile.TemporaryDirectory() as work:
            video = os.path.join(work, "blank.mp4")
            subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                            "-f", "lavfi", "-i", "color=black:duration=12:s=320x240:r=10", video], check=True)
            result = clips.run_clips(video, work, ClipsSettings(whisper_model="none"), {"count": 3, "min_len": 10, "max_len": 30})
            self.assertEqual(result["clips"], [])
            self.assertTrue(result["no_speech"], result["warnings"])
            self.assertTrue(any("no speech" in warning for warning in result["warnings"]))

    def test_scene_change_fallback_when_there_is_no_audio(self):
        with tempfile.TemporaryDirectory() as work:
            video = os.path.join(work, "scenes.mp4")
            subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                            "-f", "lavfi", "-i", "testsrc=duration=60:s=320x240:r=30", video], check=True)
            result = clips.run_clips(video, work, ClipsSettings(whisper_model="none", sample_fps=2),
                                     {"count": 3, "min_len": 20, "max_len": 60})
            self.assertTrue(result["clips"], result["warnings"])
            self.assertEqual(result["clips"][0]["source"], "heuristic")
            self.assertTrue(os.path.exists(os.path.join(work, "clips", "thumbs", result["clips"][0]["id"] + ".jpg")))

    # --- transcript cache + thumbnails ---
    def test_run_clips_caches_the_transcript_and_writes_thumbnails(self):
        provider = FakeProvider([json.dumps([
            {"start": 2, "end": 40, "title": "the timer", "hook": "Here is how to set the timer", "score": 91, "reason": "ends on a pause"},
            {"start": 33, "end": 56, "title": "salt", "hook": "Now the second trick", "score": 78, "reason": "clean tip"},
            {"start": 38, "end": 50, "title": "overlapping", "hook": "dropped", "score": 30, "reason": "overlaps salt"},
        ])])
        with tempfile.TemporaryDirectory() as work:
            video = os.path.join(work, "input.mp4")
            subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                            "-f", "lavfi", "-i", "testsrc=duration=120:s=320x240:r=30", video], check=True)
            os.makedirs(os.path.join(work, "work"), exist_ok=True)
            with open(os.path.join(work, "work", "transcript.json"), "w") as handle:
                json.dump({"duration": 120.0,
                           "segments": [{"start": s.start, "end": s.end, "text": s.text} for s in TALK]}, handle)
            stages = []
            with patch.object(clips, "make_provider", lambda settings: provider):
                first = clips.run_clips(video, work, ClipsSettings(), {"count": 2},
                                        progress_cb=lambda stage, percent: stages.append(stage))
            self.assertEqual(first["duration"], 120.0)
            self.assertEqual(len(first["clips"]), 2)
            self.assertTrue(all(clip["source"] == "llm" for clip in first["clips"]))
            for clip in first["clips"]:
                thumb = os.path.join(work, clip["thumb"])
                self.assertTrue(os.path.exists(thumb), clip["thumb"])
                width = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                                        "-show_entries", "stream=width", "-of", "csv=p=0", thumb],
                                       capture_output=True, text=True).stdout.strip()
                self.assertEqual(width, "480")
            second = clips.run_clips(video, work, ClipsSettings(whisper_model="none"), {"count": 1},
                                     progress_cb=lambda stage, percent: stages.append(stage))
            self.assertTrue(second["reused_transcript"])
            self.assertEqual(second["params"]["count"], 1)
            self.assertEqual(len(second["clips"]), 1)
            self.assertEqual(stages[:4], ["transcribing", "finding_moments", "preparing_previews", "done"])


if __name__ == "__main__":
    unittest.main()
