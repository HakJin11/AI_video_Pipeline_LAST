"""사진처럼 마무리 (follow_render._photo_finish, 2026-12-06): the person stays crisp, the place behind goes soft, and
switching it off in render_tuning.json brings back the old still names (their cached pictures)."""
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFilter, ImageStat

from app import follow_render as fr


def _sharp(im, box):
    edges = im.convert("L").crop(box).filter(ImageFilter.FIND_EDGES)
    return ImageStat.Stat(edges).var[0]


def _scene():
    w, h = 640, 360
    place = Image.new("RGB", (w, h), (180, 190, 200))
    d = ImageDraw.Draw(place)
    for x in range(0, w, 8):  # fine detail everywhere in the place
        d.line([(x, 0), (x, h)], fill=(40, 60, 80), width=2)
    layer = Image.new("RGBA", (w, h))
    p = Image.new("RGBA", (200, 260), (200, 150, 120, 255))
    pd = ImageDraw.Draw(p)
    for y in range(0, 260, 6):  # detail on the person
        pd.line([(0, y), (200, y)], fill=(90, 60, 50, 255), width=2)
    layer.alpha_composite(p, (220, 100))
    return layer, place


class PhotoFinishTest(unittest.TestCase):
    def test_person_crisp_place_soft(self):
        layer, place = _scene()
        out = fr._photo_finish(layer, place.copy())
        self.assertEqual((out.size, out.mode), (place.size, "RGB"))
        far, body = (20, 10, 180, 80), (250, 150, 390, 330)
        self.assertLess(_sharp(out, far), _sharp(place, far) * .3)
        self.assertGreater(_sharp(out, body), _sharp(out, far) * 2)

    def test_empty_layer_is_the_place(self):
        _, place = _scene()
        out = fr._photo_finish(Image.new("RGBA", place.size), place.copy())
        self.assertEqual(out.tobytes(), place.tobytes())

    def test_switch_changes_still_names(self):
        project = {"setting": "x", "background_id": 405}
        with patch.object(fr, "_tuning", lambda: {**fr._TUNING_DEFAULTS}):
            on = fr._place_key(project)
        with patch.object(fr, "_tuning", lambda: {**fr._TUNING_DEFAULTS, "photo_finish": False}):
            off = fr._place_key(project)
        self.assertNotEqual(on, off)


if __name__ == "__main__":
    unittest.main()
