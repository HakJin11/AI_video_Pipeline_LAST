"""Draw fictional people for the character library with Z-Image-Turbo on this PC (2026-10-12).

Not real people: every face is generated from a text description. Each gets one of the designed (AI-made)
voices. usage: python scripts/make_characters.py   (prints the new character ids)

2026-11-04 (user: "인물도 싹다 실사화"): the Z-Image portrait is a smooth, doll-like AI face; one full Qwen-Image-Edit
pass (40 steps, ~3 min) turns it into an unretouched photo of the same person (real skin, pores, stray hairs). The
library people on this PC were redone the same way; the 4-step pass barely changed the skin.
"""
import copy
import hashlib
import sys
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app import comfy_client, db  # noqa: E402
from app import follow_render as fr  # noqa: E402
from app.config import CHARACTERS_DIR  # noqa: E402
from app.local_images import _graph  # noqa: E402

REAL_PORTRAIT = (
    "Turn this into an unretouched, real photograph of the same person: exactly the same face, identity, face shape, "
    "eyes, nose, lips, hairstyle, hair colour, clothes, pose and expression, and the same plain light-grey studio "
    "backdrop. Real skin with visible pores, fine texture, a few tiny blemishes and a slightly uneven natural skin "
    "tone, real hair strands with a few flyaways, natural eyes, soft even natural light. It looks like an ordinary "
    "person photographed with a real camera -- not airbrushed, not retouched, no beauty filter, not a 3D render, not "
    "a doll.")
# "window, room": asked for daylight from a window, Qwen put a window behind the person; "hair colour": black hair
# came back brown. Never name glasses in the prompt: "glasses if any" put glasses on 6 of 8 people without them.
REAL_NEG = ("airbrushed, retouched, beauty filter, smooth plastic skin, waxy skin, doll, 3d render, cgi, illustration, "
            "anime, cartoon, perfect symmetry, glossy, over-sharpened, different person, window, room, different hair "
            "colour, dyed hair")


def realistic(src: Path, dest: Path, look: str = "") -> Path:
    """The same person as an unretouched photo (full 40-step edit, the portrait as the only reference)."""
    g = copy.deepcopy(fr._COMPOSE_TEMPLATE)
    g["41"]["inputs"]["image"] = comfy_client.copy_to_comfy_input(src)
    for enc in ("170:151", "170:149"):
        g[enc]["inputs"].pop("image2", None)
        g[enc]["inputs"].pop("image3", None)
    g["170:151"]["inputs"]["prompt"] = REAL_PORTRAIT
    g["170:149"]["inputs"]["prompt"] = REAL_NEG + ("" if "glasses" in look else ", glasses, eyeglasses")
    g["170:169"]["inputs"]["seed"] = 1234
    g["170:168"]["inputs"]["value"] = False  # False = the full 40-step sampler (True is the 4-step Lightning one)
    out = comfy_client.run_prompt_and_wait(g, timeout=900, poll_interval=2)
    comfy_client.save_output_to(out, dest, media_keys=["images", "image"])
    return dest

# (name, gender, look for the picture and for the prompts, designed voice name)
PEOPLE = [
    ("지수", "female", "a young Korean woman in her early twenties with long straight black hair and see-through bangs, "
                       "wearing a light blue oxford shirt", "지아"),
    ("예린", "female", "a young Korean woman in her mid twenties with shoulder-length wavy light-brown hair, "
                       "wearing a cream knit sweater", "서연"),
    ("소윤", "female", "a young Korean woman in her late twenties with a short chin-length dark-brown bob, "
                       "wearing a mustard yellow cardigan over a white t-shirt", "하은"),
    ("도현", "male", "a young Korean man in his early twenties with short wavy dark-brown hair parted in the middle, "
                     "wearing a navy hoodie", "민재"),
    ("태민", "male", "a young Korean man in his mid twenties with a short black buzz cut and round wire-rimmed glasses, "
                     "wearing a grey crew-neck sweatshirt", "현우"),
    ("건우", "male", "a Korean man in his late twenties with short black hair swept back and light stubble, "
                     "wearing a black denim jacket over a white t-shirt", "도윤"),
]


def portrait_prompt(look: str) -> str:
    return (f"A realistic head-and-shoulders portrait photograph of {look}. A fictional person. Facing the camera "
            "straight on, relaxed natural expression with the mouth closed, both eyes and ears visible, hair not "
            "covering the face. Soft even studio lighting, plain light-grey background, sharp focus on the face, "
            "natural skin texture, shot on a 50mm lens. No text, no watermark, no other people.")


def main():
    voices = {v["name"]: v["id"] for v in db.list_voices()}
    have = {c["name"] for c in db.list_characters()}
    CHARACTERS_DIR.mkdir(parents=True, exist_ok=True)
    for name, gender, look, voice in PEOPLE:
        if name in have:
            print("already there:", name)
            continue
        prompt = portrait_prompt(look)
        seed = int(hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:12], 16)
        g = _graph(prompt, seed, 896, 1152)
        g["10"]["inputs"]["filename_prefix"] = "character/zimage"
        out = comfy_client.run_prompt_and_wait(g, timeout=600, poll_interval=2)
        drawn = CHARACTERS_DIR / f"zchar_{uuid4().hex}.png"
        comfy_client.save_output_to(out, drawn, media_keys=["images"])
        dest = realistic(drawn, CHARACTERS_DIR / f"real_{uuid4().hex}.png", look)
        c = db.create_character(name, look, gender, f"characters/{dest.name}", voices.get(voice))
        print("made", c["id"], name, dest.name, "voice", voice)


if __name__ == "__main__":
    main()
