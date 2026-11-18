"""Burned-in subtitles drawn by the video model (user 2026-11-18: "자막 있는걸 왜 게속 하는건지 모르겠음").

LTX hears the Korean voice and now and then draws a variety-show subtitle next to the speaker (1833 chapter 2:
"참...", 1576 chapter 2: a garbled caption). The prompts carry no Korean or caption words, and at CFG 1 a negative
prompt cannot stop it. In 160 recent cuts 2 had real subtitles (ouputd/20261118_생성자막_점검).

The check looks for the subtitle style: white strokes (all channels >= 225) touching near-black outline pixels
(all channels < 45, within 2 px), counted in 32x32 blocks that hold at least 12 such pixels. A cut is flagged when a
later frame has CAPTION_GAIN more of those pixels than the first frame (the start picture) in at least CAPTION_BLOCKS
blocks. Signs already in the start picture cancel out. On the 160 cuts the 2 real subtitles scored 56-100 in 3-6
blocks; signs and bright objects coming into view stayed in 1-2 blocks.
PIL only: the app's venv has no numpy.
"""
import subprocess
from pathlib import Path

from PIL import Image, ImageChops, ImageFilter

from app.config import FFMPEG_PATH

CAPTION_GAIN = 50
CAPTION_BLOCKS = 3
_W, _H, _BLOCK, _MIN_IN_BLOCK = 1280, 720, 32, 12
_EVERY = 4  # frames 0, 4, 8, ... of a ~49-frame raw clip


def _frames(path: Path) -> list[Image.Image]:
    raw = subprocess.run([FFMPEG_PATH, "-v", "error", "-i", str(path), "-vf",
                          f"select=not(mod(n\\,{_EVERY})),scale={_W}:{_H}", "-fps_mode", "passthrough",
                          "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                         capture_output=True, timeout=60, check=True).stdout
    size = _W * _H * 3
    return [Image.frombytes("RGB", (_W, _H), raw[i:i + size]) for i in range(0, len(raw) - size + 1, size)]


def _score(img: Image.Image) -> tuple[int, int]:
    """(pixels in text-like blocks, number of such blocks)."""
    r, g, b = img.split()
    white = ImageChops.darker(ImageChops.darker(r, g), b).point(lambda v: 255 if v >= 225 else 0)
    dark = ImageChops.lighter(ImageChops.lighter(r, g), b).point(lambda v: 255 if v < 45 else 0)
    near = dark.filter(ImageFilter.MaxFilter(5))
    hits = ImageChops.multiply(white, near)  # 255 where both
    cells = hits.resize((_W // _BLOCK, _H // _BLOCK), Image.BOX)  # mean of each block
    counts = [round(v * _BLOCK * _BLOCK / 255) for v in cells.getdata()]
    kept = [c for c in counts if c >= _MIN_IN_BLOCK]
    return sum(kept), len(kept)


def burned_caption(path: Path) -> dict | None:
    """Details of a likely subtitle the model drew into this clip, or None."""
    frames = _frames(path)
    if len(frames) < 2:
        return None
    base = _score(frames[0])[0]
    best = None
    for i, img in enumerate(frames[1:], 1):
        pixels, blocks = _score(img)
        if pixels - base >= CAPTION_GAIN and blocks >= CAPTION_BLOCKS and (not best or pixels > best["pixels"]):
            best = {"frame": i * _EVERY, "pixels": pixels, "blocks": blocks, "first": base}
    return best
