import tempfile
import threading
import unittest
import wave
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from app import follow_render as fr
from app.routes import voice_lines


class BoothCacheTest(unittest.TestCase):
    def test_duplicate_pixels_reuse_check_but_different_picture_at_same_path_is_checked(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            a, b, other = (root / n for n in ("a.png","b.png","other.png"))
            Image.new("RGB",(40,30),"blue").save(a)
            b.write_bytes(a.read_bytes())
            Image.new("RGB",(40,30),"orange").save(other)
            one = {"people":1,"twice":False,"near":False,"broken":False}
            two = {"people":2,"twice":False}
            with (patch.object(fr,"_SHARED_STILLS",root), patch.object(fr,"_foreground_people",side_effect=[one,two]) as vision):
                self.assertTrue(fr._still_alone(a))
                self.assertTrue(fr._still_alone(b))
                fr._copy_still(other,b)
                self.assertFalse(fr._still_alone(b))
                self.assertEqual(vision.call_count,2)

    def test_cutout_uses_its_own_face_instead_of_inherited_crop_position(self):
        with tempfile.TemporaryDirectory() as folder:
            cutout = Path(folder) / "cut_actor.png"
            fr._face_file(cutout).write_text('{"x": 0.9, "y": 0.8}', encoding="utf-8")
            with patch.object(fr, "_measure_face", return_value=(.38, .31)) as measure:
                self.assertEqual(fr._face_center(cutout), (.38, .31))
                measure.assert_called_once_with(cutout)

    def test_broken_audio_is_a_miss_and_a_second_caller_reuses_repair(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            wav = root / "line.wav"
            wav.write_bytes(b"broken")
            row = {"audio_path": wav.name}
            lock = threading.RLock()

            def make(*args):
                with wave.open(str(wav), "wb") as out:
                    out.setparams((1, 2, 24000, 0, "NONE", ""))
                    out.writeframes(b"\x00\x30\x00\xd0" * 12000)
                return {**row, "cached": False}

            with (patch.object(voice_lines, "MEDIA_DIR", root),
                  patch.object(voice_lines.db, "find_voice_line", return_value=row),
                  patch.object(voice_lines.comfy_client, "gpu_turn", return_value=lock),
                  patch.object(voice_lines, "_generate_line", side_effect=make) as generate):
                self.assertIsNone(voice_lines.cached_voice_line("한 번만", 15, "aegyo"))
                with ThreadPoolExecutor(2) as pool:
                    rows = list(pool.map(lambda _: voice_lines.generate_voice_line("한 번만", 15, tone="aegyo"), range(2)))
                self.assertEqual(sorted(r["cached"] for r in rows), [False, True])
                generate.assert_called_once()

    def test_same_room_reuses_light_for_both_directions_and_keeps_plate(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            actor = Image.new("RGBA", (240, 144))
            actor.paste((140, 85, 65, 255), (70, 25, 120, 144))
            cut = root / "actor.png"
            actor.save(cut)
            root_bg = {"id": 1, "image_path": "root.png", "recommended": True}
            angle = {"id": 2, "image_path": "angle.png", "parent_id": 1, "source": "angle"}
            Image.new("RGB", actor.size, "white").save(root / "root.png")
            Image.new("RGB", actor.size, (32, 28, 14)).save(root / "angle.png")

            def relight(src, prompt, dest, seed):
                with Image.open(src) as source:
                    source.point(lambda x: min(255, x + 10)).save(dest)

            with (patch.object(fr, "MEDIA_DIR", root), patch.object(fr, "_SHARED_STILLS", root),
                  patch.object(fr, "_cutout", return_value=cut), patch.object(fr, "_face_center", return_value=(.4, .3)),
                  patch.object(fr, "_still_side", return_value="right"),
                  patch.object(fr.comfy_client, "gpu_turn", return_value=nullcontext()),
                  patch.object(fr.db, "get_background", side_effect={1: root_bg, 2: angle}.get),
                  patch.object(fr, "_qwen_edit1", side_effect=relight) as edit):
                for i, (bid, mirror) in enumerate([(1, False), (2, True), (2, False)]):
                    dest = root / f"take{i}.png"
                    self.assertTrue(fr._composite_still({"background_id": bid, "mirror_actor": mirror}, {}, dest))
                    with Image.open(dest) as made:
                        # the place photo itself (not relit); the photo finish adds a light camera grain
                        want = (255, 255, 255) if bid == 1 else (32, 28, 14)
                        self.assertLessEqual(max(abs(a - b) for a, b in zip(made.getpixel((0, 0)), want)), 6)
                wide = root / "wide.png"
                self.assertTrue(fr._composite_still({"background_id": 2}, {}, wide, wide=True))
                with Image.open(root / "take2.png") as medium, Image.open(wide) as room:
                    plate = (32, 28, 14)
                    self.assertEqual(room.size, medium.size)
                    self.assertLessEqual(max(abs(a - b) for a, b in zip(room.getpixel((0, 0)), plate)), 6)
                    def foreground_pixels(image):
                        return sum(1 for rgb in image.getdata() if max(abs(a-b) for a, b in zip(rgb, plate)) > 20)
                    self.assertLess(foreground_pixels(room), .75 * foreground_pixels(medium))
                edit.assert_called_once()

    def test_fitted_track_is_reused_without_ffmpeg_and_corruption_is_repaired(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "spoken.wav"
            with wave.open(str(source), "wb") as out:
                out.setparams((1, 2, 24000, 0, "NONE", ""))
                out.writeframes(b"\x00\x50\x00\xb0" * 12000)
            with patch.object(fr, "FOLLOW_DIR", root):
                first = fr.fitted_speech(source, "", 1.5, 0)
                with patch.object(fr, "_ff", side_effect=AssertionError("warm track regenerated")):
                    self.assertEqual(first, fr.fitted_speech(source, "", 1.5, 0))
                first[0].write_bytes(b"broken")
                self.assertEqual(first, fr.fitted_speech(source, "", 1.5, 0))
                self.assertNotEqual(first[0], fr.fitted_speech(source, "", 1.5, fr._GUIDE_TAIL)[0])
