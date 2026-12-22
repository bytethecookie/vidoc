"""Reframing geometry and subject-tracking tests. Pure Python, no ffmpeg, no network."""
from __future__ import annotations

import unittest

import numpy as np

from vidoc import reframe


class GeometryTests(unittest.TestCase):
    SOURCES = [(1280, 720), (1920, 1080), (1080, 1920), (640, 360), (361, 213), (480, 480)]

    def test_every_aspect_has_the_advertised_size(self):
        self.assertEqual(reframe.target_size(1280, 720, "9:16"), (1080, 1920))
        self.assertEqual(reframe.target_size(1280, 720, "1:1"), (1080, 1080))
        self.assertEqual(reframe.target_size(1280, 720, "4:5"), (1080, 1350))
        self.assertEqual(reframe.target_size(1280, 720, "16:9"), (1920, 1080))
        self.assertEqual(reframe.target_size(1280, 720, "original"), (1280, 720))

    def test_outputs_are_always_even_and_positive(self):
        for width, height in self.SOURCES:
            for aspect in reframe.ASPECT_TARGETS:
                out = reframe.target_size(width, height, aspect)
                self.assertEqual(out[0] % 2, 0, f"{width}x{height} -> {aspect}")
                self.assertEqual(out[1] % 2, 0, f"{width}x{height} -> {aspect}")
                self.assertGreater(out[0], 0)
                self.assertGreater(out[1], 0)

    def test_original_aspect_keeps_the_source_size(self):
        for width, height in self.SOURCES:
            self.assertEqual(reframe.target_size(width, height, "original"),
                            reframe.effective_size(width, height, 0))

    def test_crop_window_fits_and_matches_the_ratio(self):
        for width, height in self.SOURCES:
            for aspect in ("9:16", "1:1", "4:5", "16:9"):
                target = reframe.target_size(width, height, aspect)
                crop_w, crop_h = reframe.crop_window(width, height, *target)
                self.assertLessEqual(crop_w, width, f"{width}x{height} -> {aspect}")
                self.assertLessEqual(crop_h, height, f"{width}x{height} -> {aspect}")
                self.assertGreater(abs((crop_w / crop_h) - (target[0] / target[1])), -0.02)
                self.assertLess(abs((crop_w / crop_h) - (target[0] / target[1])), 0.02,
                                f"{width}x{height} -> {aspect}: {crop_w}x{crop_h}")
                # the window is as large as it can be while keeping the target ratio
                self.assertTrue(crop_w == width or crop_h == height,
                                f"{width}x{height} -> {aspect}: {crop_w}x{crop_h} is not maximal")

    def test_landscape_to_portrait_keeps_the_full_height(self):
        self.assertEqual(reframe.crop_window(1280, 720, 1080, 1920), (405, 720))
        self.assertEqual(reframe.crop_window(1280, 720, 1080, 1080), (720, 720))
        self.assertEqual(reframe.crop_window(1080, 1920, 1920, 1080), (1080, 608))

    def test_rotation_swaps_the_axes(self):
        self.assertEqual(reframe.effective_size(1920, 1080, 90), (1080, 1920))
        self.assertEqual(reframe.effective_size(1920, 1080, 270), (1080, 1920))
        self.assertEqual(reframe.effective_size(1920, 1080, 0), (1920, 1080))
        self.assertEqual(reframe.effective_size(1920, 1080, 180), (1920, 1080))
        self.assertEqual(reframe.effective_size(101, 101, 90), (100, 100))

    def test_fit_is_the_default_when_the_target_is_wider_than_the_source(self):
        self.assertEqual(reframe.default_framing((1080, 1920), (1920, 1080), "smart"), "fit")
        self.assertEqual(reframe.default_framing((1280, 720), (1080, 1920), "smart"), "smart")
        self.assertEqual(reframe.default_framing((1080, 1920), (1080, 1350), "smart"), "fit",
                         "4:5 is wider than a 9:16 source, so the whole frame is kept with a fill")
        self.assertEqual(reframe.default_framing((1280, 720), (1080, 1080), "smart"), "smart")
        self.assertEqual(reframe.default_framing((1080, 1920), (1920, 1080), "center"), "center")
        self.assertEqual(reframe.default_framing((1080, 1080), (1080, 1080), "smart"), "smart")
        self.assertRaises(ValueError, reframe.default_framing, (1080, 1920), (1920, 1080), "magic")

    def test_window_position_is_clamped_inside_the_frame(self):
        self.assertEqual(reframe.window_position(0, 0, 202, 720, 1280, 720), (0.0, 0.0))
        self.assertEqual(reframe.window_position(1280, 720, 202, 720, 1280, 720), (1078.0, 0.0))
        self.assertEqual(reframe.window_position(640, 360, 202, 720, 1280, 720), (539.0, 0.0))
        self.assertEqual(reframe.window_position(640, 360, 405, 720, 1280, 720), (437.5, 0.0))

    def test_focus_slider_maps_to_frame_points(self):
        self.assertEqual(reframe.focus_point(0, 0, 1280, 720), (0.0, 0.0))
        self.assertEqual(reframe.focus_point(100, 100, 1280, 720), (1280.0, 720.0))
        self.assertEqual(reframe.focus_point(None, None, 1280, 720), (640.0, 360.0))
        self.assertEqual(reframe.focus_point(150, -20, 1280, 720), (1280.0, 0.0))
        self.assertEqual(reframe.focus_point("abc", 50, 1280, 720), (640.0, 360.0))

    def test_invalid_aspect_and_framing_are_refused(self):
        for bad in ("21:9", "square", "9x16"):
            self.assertRaises(ValueError, reframe.valid_aspect, bad)
        self.assertEqual(reframe.valid_aspect(None), "original")
        self.assertEqual(reframe.valid_aspect(" 9:16 "), "9:16")
        self.assertRaises(ValueError, reframe.valid_framing, "teleport")
        self.assertEqual(reframe.valid_framing(None), "smart")
        self.assertEqual(reframe.valid_framing("Fit"), "fit")


class TrackerTests(unittest.TestCase):
    def test_a_subject_in_the_deadband_does_not_move_the_window(self):
        samples = [(float(t), [(0.4, 0.4, 0.6, 0.6)], False) for t in range(6)]
        frames = reframe.track_subject(samples, 1000, 1000, 400, 400)
        self.assertTrue(all(x == 300.0 for _, x, _ in frames), frames)

    def test_the_window_chases_a_subject_that_leaves_the_band(self):
        samples = [(float(t), [(0.4 + 0.1 * t, 0.4, 0.5 + 0.1 * t, 0.6)], False) for t in range(6)]
        frames = reframe.track_subject(samples, 1000, 1000, 400, 400)
        xs = [x for _, x, _ in frames]
        self.assertTrue(all(later >= earlier for earlier, later in zip(xs, xs[1:])), frames)
        self.assertGreater(xs[-1], xs[0])
        self.assertLessEqual(xs[-1], 600.0)

    def test_pan_speed_is_capped(self):
        samples = [(0.0, [(0.0, 0.0, 1.0, 1.0)], False), (1.0, [(0.9, 0.0, 1.0, 1.0)], False)]
        frames = reframe.track_subject(samples, 1000, 1000, 400, 400, max_pan=50.0)
        self.assertLessEqual(abs(frames[-1][1] - frames[0][1]), 50.0 + 1e-6)

    def test_a_hard_cut_resets_instead_of_panning(self):
        samples = [(0.0, [(0.1, 0.1, 0.3, 0.3)], False),
                   (0.33, [(0.8, 0.1, 0.95, 0.3)], True)]
        frames = reframe.track_subject(samples, 1000, 1000, 400, 400, max_pan=10.0)
        self.assertGreater(frames[-1][1] - frames[0][1], 10.0, "the cut should be instant")

    def test_no_detection_keeps_the_previous_position(self):
        samples = [(0.0, [(0.1, 0.1, 0.3, 0.3)], False), (1.0, [], False), (2.0, [], False)]
        frames = reframe.track_subject(samples, 1000, 1000, 400, 400)
        self.assertEqual(len({x for _, x, _ in frames}), 1, frames)

    def test_two_faces_that_fit_are_centred_together(self):
        samples = [(0.0, [(0.3, 0.1, 0.5, 0.3), (0.5, 0.1, 0.7, 0.3)], False)]
        frames = reframe.track_subject(samples, 1000, 1000, 600, 600)
        self.assertEqual(frames[0][1], 200.0)

    def test_a_second_face_too_far_away_is_ignored(self):
        samples = [(0.0, [(0.05, 0.1, 0.25, 0.4), (0.8, 0.1, 0.95, 0.4)], False)]
        frames = reframe.track_subject(samples, 1000, 1000, 400, 400)
        self.assertEqual(frames[0][1], 0.0)   # the window centres on the nearer face only

    def test_keyframes_are_bounded(self):
        samples = [(index / 3.0, [(min(0.9, index / 200.0), 0.1, min(0.95, index / 200.0 + 0.05), 0.6)], False)
                   for index in range(300)]
        frames = reframe.track_subject(samples, 1280, 720, 405, 720)
        self.assertLessEqual(len(frames), reframe.MAX_KEYFRAMES, len(frames))

    def test_simplify_and_bound_keyframes(self):
        line = [(float(t), t) for t in range(50)]
        self.assertEqual(len(reframe.simplify(line, 0.5)), 2)
        zigzag = [(float(t), 0 if t % 2 else 10) for t in range(60)]
        self.assertLessEqual(len(reframe.bound_keyframes(zigzag, 10)), 10)
        self.assertEqual(reframe.bound_keyframes([], 5), [])

    def test_position_expression_reproduces_the_path(self):
        frames = [(0.0, 100.0, 10.0), (1.0, 200.0, 10.0), (2.0, 300.0, 50.0)]
        expression = reframe.position_expression(frames, 0)
        self.assertEqual(expression.count("clip("), 2)
        self.assertEqual(reframe.position_expression([(0.0, 5.0, 1.0)], 1), "1.0")
        quoted = reframe.quote_expression(expression)
        self.assertTrue(quoted.startswith("'") and quoted.endswith("'"))
        scope = {"clip": lambda value, low, high: min(max(value, low), high)}
        for time, expected in [(0.0, 100.0), (1.0, 200.0), (2.0, 300.0), (3.0, 300.0), (0.5, 150.0)]:
            value = eval(expression, scope, {"t": time})
            self.assertAlmostEqual(value, expected, places=6)

    def test_filter_graph_for_each_mode(self):
        source, target = (1280, 720), (1080, 1920)
        centre = reframe.build_filter_graph(source, target, "center")
        self.assertIn("crop=405:720", centre)
        self.assertIn("scale=1080:1920", centre)
        self.assertTrue(centre.endswith("[outv]"))

        manual = reframe.build_filter_graph(source, target, "manual", focus=(0, 0))
        self.assertIn("crop=405:720:0.0:0.0", manual)

        smart = reframe.build_filter_graph(source, target, "smart",
                                          keyframes=[(0.0, 0.0, 0.0), (2.0, 875.0, 0.0)])
        self.assertIn("clip((t - 0.0) / 2.0, 0, 1)", smart)

        fit = reframe.build_filter_graph((720, 1280), (1920, 1080), "fit")
        self.assertIn("split=2", fit)
        self.assertIn("boxblur", fit)
        self.assertIn("overlay", fit)

        self.assertIsNone(reframe.build_filter_graph((1280, 720), (1280, 720), "smart"))
        with_captions = reframe.build_filter_graph((1280, 720), (1280, 720), "smart", ass_filter="ass=x.ass")
        self.assertIn("null", with_captions)
        self.assertIn("ass=x.ass", with_captions)


class DetectorTests(unittest.TestCase):
    def test_motion_centroid_finds_a_moving_block(self):
        previous = np.zeros((60, 100, 3), dtype=np.uint8)
        current = np.zeros((60, 100, 3), dtype=np.uint8)
        current[:, 40:60] = 250
        self.assertEqual(reframe.motion_centroid(current, previous), [(0.4, 0.0, 0.6, 1.0)])

    def test_no_change_no_box(self):
        frame = np.full((60, 100, 3), 7, dtype=np.uint8)
        self.assertEqual(reframe.motion_centroid(frame, frame), [])
        self.assertEqual(reframe.saliency_centroid(frame), [])

    def test_saliency_centroid_seeds_the_tracker(self):
        frame = np.full((100, 200, 3), 20, dtype=np.uint8)
        frame[20:40, 150:190] = 240
        box = reframe.saliency_centroid(frame)[0]
        self.assertAlmostEqual(box[0], 0.75, places=2)
        self.assertAlmostEqual(box[2], 0.95, places=2)

    def test_track_samples_with_a_fake_detector(self):
        frames = [(index / 3.0, np.zeros((720, 1280, 3), dtype=np.uint8)) for index in range(6)]
        boxes = [(0.0, 0.2, 0.1, 0.6)]
        keyframes = reframe.track_samples(frames, (1280, 720), (1080, 1920),
                                         detector=lambda frame: boxes)
        self.assertTrue(keyframes)
        self.assertLessEqual(len(keyframes), reframe.MAX_KEYFRAMES)
        self.assertTrue(all(x == 0.0 for _, x, _ in keyframes), keyframes)

    def test_faces_from_a_frame_without_cascades_returns_nothing(self):
        self.assertEqual(reframe.detect_faces(np.zeros((60, 60, 3), dtype=np.uint8)), [])


if __name__ == "__main__":
    unittest.main()
