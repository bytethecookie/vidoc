import unittest
from PIL import Image

from vidoc_docs.crops import resolve_crop
from vidoc_docs.doc import _similar, group_frames_by_transcript
from vidoc_docs.grid import cell_range_to_box
from vidoc_core.frame_extractor import Frame
from vidoc_core.transcribe import Segment
from vidoc_docs.render import parse_blocks


class FakeFrame:
    def __init__(self, path, width, height):
        self.path, self.width, self.height = path, width, height
        self.index = 0
        self.time = 0.0


class UnitTests(unittest.TestCase):
    def test_similarity(self):
        self.assertTrue(_similar((0, 0, 100, 100), (10, 10, 110, 110)))
        self.assertFalse(_similar((0, 0, 100, 100), (500, 500, 600, 600)))

    def test_grid_cells(self):
        self.assertEqual(cell_range_to_box("B2:D5", 1000, 1000), (100, 100, 400, 500))

    def test_crop_padding_never_returns_whole_frame(self):
        path = "/tmp/vidoc-unit-crop.png"
        Image.new("RGB", (1280, 720), (246, 248, 250)).save(path)
        box = resolve_crop(FakeFrame(path, 1280, 720), (600, 300, 620, 310), "/tmp", "unit")
        crop = Image.open(box)
        self.assertTrue(crop.size[0] < 1280 and crop.size[1] < 720)
        self.assertTrue(crop.size[0] >= 140 and crop.size[1] >= 120)

    def test_silent_frames_are_merged_not_added(self):
        frames = [FakeFrame("", 100, 100) for _ in range(4)]
        for index, frame in enumerate(frames):
            frame.index, frame.time = index, index * 2.0
        segments = [Segment(0.0, 3.0, "click the gear icon")]
        groups = group_frames_by_transcript(frames, segments)
        self.assertEqual(len(groups), 1)

    def test_block_parsing(self):
        blocks = parse_blocks("# Title\n![alt](assets/x.png)\n- one\n- two\n")
        self.assertEqual(blocks[0], ("heading", (1, "Title")))
        self.assertEqual(blocks[1][0], "image")
        self.assertEqual([b[0] for b in blocks][2:], ["bullet", "bullet"])


if __name__ == "__main__":
    unittest.main()
