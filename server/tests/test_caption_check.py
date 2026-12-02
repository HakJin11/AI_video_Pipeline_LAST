import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

from app import caption_check, follow_render as fr


def _frame(caption: bool) -> Image.Image:
    img = Image.new("RGB", (caption_check._W, caption_check._H), (120, 125, 130))
    d = ImageDraw.Draw(img)
    d.rectangle([700, 100, 1000, 600], fill=(30, 30, 30))  # a dark t-shirt: dark, but no white strokes
    if caption:  # white strokes with a black outline, like 1833 chapter 2's "참..."
        for x in range(300, 520, 40):
            d.rectangle([x - 3, 397, x + 25, 431], fill=(10, 10, 10))
            d.rectangle([x, 400, x + 22, 428], fill=(250, 250, 250))
            d.rectangle([x + 6, 406, x + 16, 422], fill=(10, 10, 10))
    return img


class CaptionCheckTest(unittest.TestCase):
    def test_outlined_white_text_is_found_and_a_plain_frame_is_not(self):
        self.assertEqual(caption_check._score(_frame(False)), (0, 0))
        pixels, blocks = caption_check._score(_frame(True))
        self.assertGreaterEqual(pixels, caption_check.CAPTION_GAIN)
        self.assertGreaterEqual(blocks, caption_check.CAPTION_BLOCKS)

    def test_text_already_in_the_start_picture_is_not_flagged(self):
        with patch.object(caption_check, "_frames", return_value=[_frame(True), _frame(True), _frame(True)]):
            self.assertIsNone(caption_check.burned_caption(Path("x.mp4")))
        with patch.object(caption_check, "_frames", return_value=[_frame(False), _frame(True), _frame(False)]):
            found = caption_check.burned_caption(Path("x.mp4"))
        self.assertEqual(found["frame"], caption_check._EVERY)

    def test_a_flagged_cut_is_remade_once_with_a_new_seed(self):
        quiet = patch.object(fr.comfy_client, "trace")  # keep data/gpu_trace.log free of test lines
        quiet.start()
        self.addCleanup(quiet.stop)
        nobody = patch.object(fr, "_extra_people", return_value=None)
        nobody.start()
        self.addCleanup(nobody.stop)
        job = {"cut": {"id": 7}, "seed": 123, "dest": Path("raw.mp4")}
        with patch.object(caption_check, "burned_caption", return_value={"pixels": 80}):
            self.assertTrue(fr._remake_for_caption(job))
            self.assertNotEqual(job["seed"], 123)
            self.assertFalse(fr._remake_for_caption(job))  # only one remake
        job = {"cut": {"id": 8}, "seed": 5, "dest": Path("raw.mp4")}
        with patch.object(caption_check, "burned_caption", side_effect=OSError("ffmpeg")):
            self.assertFalse(fr._remake_for_caption(job))  # a broken check never stops the render
        self.assertEqual(job["seed"], 5)

    def test_a_passer_by_in_a_one_person_cut_is_remade_once(self):
        quiet = patch.object(fr.comfy_client, "trace")
        quiet.start()
        self.addCleanup(quiet.stop)
        job = {"cut": {"id": 9, "people": 1}, "seed": 1, "dest": Path("raw.mp4")}
        with (patch.object(caption_check, "burned_caption", return_value=None),
              patch.object(fr, "_extra_people", return_value={"first_faces": 1, "frames": [20, 24]})):
            self.assertTrue(fr._remake_for_caption(job))
            self.assertFalse(fr._remake_for_caption(job))
        seen = {"first_faces": 1, "frames": [20, 24]}
        run = type("R", (), {"stdout": __import__("json").dumps(seen)})()
        with patch.object(fr.subprocess, "run", return_value=run):
            self.assertEqual(fr._extra_people({"cut": {"people": 1}, "dest": Path("x.mp4")}), seen)
            self.assertIsNone(fr._extra_people({"cut": {"people": 2, "cast_id2": 3}, "dest": Path("x.mp4")}))
        for already in ({"first_faces": 2, "frames": [0, 4, 8]}, {"first_faces": 1, "frames": [12]}):
            run = type("R", (), {"stdout": __import__("json").dumps(already)})()
            with patch.object(fr.subprocess, "run", return_value=run):  # face in the start picture / one frame only
                self.assertIsNone(fr._extra_people({"cut": {"people": 1}, "dest": Path("x.mp4")}))
