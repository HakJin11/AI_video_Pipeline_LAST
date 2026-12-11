"""유튜브 따라하기: re-create a short reference clip cut by cut.

The reference video (the user's own local file) is trimmed to a short window (10s to start),
split at its real camera cuts (ffmpeg scene detection), and long shots are split again. A wide
dialogue shot can hold both assigned actors. Singles look out of frame toward their partner:

  cast member (character photo + costume) -> one still per cast member (Qwen edit, cached)
  cut line -> that cast member's voice (TTS) -> fitted to the cut's length
  prompt (built from labelled parts the UI explains) -> LTX clip -> trimmed to the cut's length

Each speaking cut uses one actor's voice track. Local direction and visual checks keep the
eyelines, speaker and reaction tied to that turn in the original exchange.
"""
import copy
import hashlib
import json
import math
import random
import re
import shutil
import subprocess
import threading
import time
import wave
from concurrent.futures import ProcessPoolExecutor
from contextlib import ExitStack
from collections import deque
from statistics import median
from pathlib import Path
from uuid import uuid4

from PIL import Image, ImageChops, ImageFilter

from app import comfy_client, db, follow_direction, ollama_client, follow_limits, render_workers
from app.config import COMFYUI_PYTHON, FFMPEG_PATH, FFPROBE_PATH, MEDIA_DIR, WORKFLOWS_DIR
from app.routes.voice_lines import cached_voice_line, generate_voice_line
from app.scene_render import _speed_tuning as _scene_speed, run_ltx_batch
from app import dialogue_finish
from app import caption_check

FOLLOW_DIR = MEDIA_DIR / "follow"
_COMPOSE_TEMPLATE = json.loads((WORKFLOWS_DIR / "compose.json").read_text(encoding="utf-8"))

MIN_CUT_SEC = 1.0
MAX_CUT_SEC = 2.0
_SCENE_THRESHOLD = 0.30
# sketch dialogue is fast, but 1.45x sped-up speech sounded machine-made (user, 2026-09-22). Lines are
# no longer shortened to fit either (user 2026-09-23: "대사를 다 쳐내는" -- "야 보드게임 뭐 이런 거
# 재밌나?" became "보드게임 재밌나?"): the whole line is said, sped up 1.08x at most, and a line that
# still does not fit makes its cut (and the video) longer.
_MAX_SPEEDUP = 1.08
_HARD_SPEEDUP = _MAX_SPEEDUP
_DEFAULT_CPS = 7.3

DEFAULT_SETTING = (
    "a cozy Korean board-game cafe at night: dark brown brick walls with light mortar lines, warm "
    "amber ceiling lights, a colorful board-game poster on the wall, shelves of game boxes and other "
    "customers softly blurred in the background"
)


def project_dir(pid: int) -> Path:
    d = FOLLOW_DIR / str(pid)
    d.mkdir(parents=True, exist_ok=True)
    return d


def rel(p: Path) -> str:
    return str(p.relative_to(MEDIA_DIR)).replace("\\", "/")


def _ff(args: list[str], *, timeout: float | None = None) -> subprocess.CompletedProcess:
    if follow_limits.current():
        timeout = follow_limits.remaining(timeout or 180)
    result = subprocess.run([FFMPEG_PATH, "-y", "-hide_banner", *args], check=True, capture_output=True, timeout=timeout,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    follow_limits.check()
    return result


def probe_duration(path: Path) -> float:
    out = subprocess.run(
        [FFPROBE_PATH, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    return float(out or 0)


# ---------------------------------------------------------------- cutting the reference

def trim_reference(src: Path, dest: Path, start: float, length: float) -> float:
    """Re-encode [start, start+length] of the source at 24fps so cut times are frame-exact."""
    _ff(["-ss", f"{start:.3f}", "-i", str(src), "-t", f"{length:.3f}",
         "-vf", "fps=24,scale=-2:720", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
         "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(dest)])
    return probe_duration(dest)


def detect_shot_changes(video: Path) -> list[float]:
    proc = subprocess.run(
        [FFMPEG_PATH, "-hide_banner", "-i", str(video), "-vf",
         f"select='gt(scene,{_SCENE_THRESHOLD})',showinfo", "-an", "-f", "null", "-"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    return sorted({round(float(m), 3) for m in re.findall(r"pts_time:([0-9.]+)", proc.stderr)})


def plan_cuts(shot_changes: list[float], total: float) -> list[tuple[float, float]]:
    """Shots from the real camera cuts, then every shot longer than 2s split evenly into 1-2s cuts.
    A shot shorter than 1s is merged into its neighbour (1-2s per generated clip)."""
    bounds = [0.0] + [t for t in shot_changes if 0.0 < t < total] + [total]
    shots: list[list[float]] = []
    for a, b in zip(bounds, bounds[1:]):
        if shots and (b - a) < MIN_CUT_SEC:
            shots[-1][1] = b
        else:
            shots.append([a, b])
    if len(shots) > 1 and shots[0][1] - shots[0][0] < MIN_CUT_SEC:
        shots[1][0] = shots[0][0]
        shots.pop(0)
    cuts: list[tuple[float, float]] = []
    for a, b in shots:
        n = max(1, math.ceil((b - a) / MAX_CUT_SEC - 1e-6))
        step = (b - a) / n
        for i in range(n):
            cuts.append((round(a + i * step, 3), round(a + (i + 1) * step, 3)))
    return cuts


def ref_for_length(project: dict, seconds: float) -> str:
    """A copy of the preset's reference trimmed to `seconds`, cached next to it. A 10s run pointed at
    the 30s preset file, so the page played 30 seconds of original next to a 10-second remake."""
    ref = MEDIA_DIR / project["ref_video_path"]
    if seconds >= project["length_sec"] - 0.05:
        return project["ref_video_path"]
    dest = ref.with_name(f"ref_{int(round(seconds))}s.mp4")
    if not dest.exists():
        _ff(["-t", f"{seconds:.3f}", "-i", str(ref), "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
             "-c:a", "aac", "-movflags", "+faststart", str(dest)])
    return rel(dest)


def detect_people_and_shot(thumb: Path) -> tuple[int, str]:
    """Ask the local vision model (gemma) how many people the original cut shows and how tight the
    shot is. One person -> a single portrait still; two or more -> both in one frame."""
    import base64

    import httpx

    from app.config import OLLAMA_MODEL, OLLAMA_URL
    try:
        img = base64.b64encode(thumb.read_bytes()).decode()
        r = ollama_client.gemma_post(f"{OLLAMA_URL}/api/generate", timeout=120, json={
            "model": OLLAMA_MODEL, "stream": False, "think": False, "format": "json", "keep_alive": "2m",
            "prompt": "Look at this frame from a video. Count only people clearly in the foreground "
                      "(ignore blurred background extras). Answer JSON only: "
                      '{"people": <number>, "shot": "closeup"|"medium"|"wide"}',
            "images": [img]})
        data = json.loads(r.json().get("response", "{}"))
        people = max(1, min(int(data.get("people", 1)), 4))
        shot = data.get("shot") if data.get("shot") in FRAMINGS else "medium"
        return people, shot
    except Exception:  # noqa: BLE001 - detection is a convenience
        return 1, "medium"


def detect_camera(clip: Path) -> str:
    """Which of CAMERAS the original cut uses, from frame-to-frame global shift.

    The board-game original turned out to be locked off on a tripod while our prompts said
    "handheld with a slight sway" -- the opposite of the source."""
    try:
        work = FOLLOW_DIR / "_motion"
        work.mkdir(parents=True, exist_ok=True)
        for f in work.glob("*.png"):
            f.unlink()
        _ff(["-i", str(clip), "-vf", "fps=6,scale=96:54", str(work / "m%03d.png")])
        frames = [list(Image.open(f).convert("L").getdata()) for f in sorted(work.glob("*.png"))]
    except Exception:  # noqa: BLE001 - detection is a convenience, never fail an import over it
        return "locked"
    if len(frames) < 2:
        return "locked"
    w, h, r = 96, 54, 5
    dx_total = dy_total = wobble = 0
    for a, b in zip(frames, frames[1:]):
        best = (0, 0, 1e18)
        for dy in range(-r, r + 1):
            for dx in range(-r, r + 1):
                tot = cnt = 0
                for y in range(r, h - r, 2):
                    ay, by = y * w, (y + dy) * w
                    for x in range(r, w - r, 2):
                        tot += abs(a[ay + x] - b[by + x + dx])
                        cnt += 1
                if tot / cnt < best[2]:
                    best = (dx, dy, tot / cnt)
        dx_total += best[0]
        dy_total += best[1]
        wobble += abs(best[0]) + abs(best[1])
    wobble /= max(1, len(frames) - 1)
    if abs(dx_total) >= 4 and abs(dx_total) >= abs(dy_total):
        return "pan_right" if dx_total < 0 else "pan_left"
    if wobble >= 1.2:
        return "handheld"
    return "locked"


def extract_ref_cut(ref: Path, start: float, end: float, clip_dest: Path, thumb_dest: Path) -> None:
    _ff(["-ss", f"{start:.3f}", "-i", str(ref), "-t", f"{end - start:.3f}",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-c:a", "aac", "-movflags", "+faststart",
         str(clip_dest)])
    _ff(["-ss", f"{(start + end) / 2:.3f}", "-i", str(ref), "-frames:v", "1", "-vf", "scale=360:-2",
         str(thumb_dest)])


# ---------------------------------------------------------------- prompts (shown + explained in the UI)

_HAIR_WORDS = re.compile(r"\b(hair|haircut|hairstyle|bangs|bob|ponytail|braids?|two-block|buzz|perm|curls?|"
                         r"middle part|side part|shaved)\b", re.I)


def _preset_character(cast: dict) -> int | None:
    """The person the preset's admin tuned this role's outfit for (None: the run is a preset itself). Found by the
    outfit first: a person new to a run gets a role of their own in the outfit of the role they took over, under the
    next free letter, and in a 10 s run that letter is a preset role the run left out -- run 1067's "D" wore role A's
    bob outfit, read as 규범's own role D, and 규범 came out with the bob (2026-11-04)."""
    p = db.get_follow_project(cast["project_id"]) if cast.get("project_id") else None
    if not p or p.get("is_template") or not p.get("template_id"):
        return None
    roles = db.list_follow_cast(p["template_id"])
    worn = [m for m in roles if (m.get("costume") or "").strip() == (cast.get("costume") or "").strip()]
    t = (next((m for m in worn if m.get("label") == cast.get("label")), None) or (worn[0] if worn else None)
         or next((m for m in roles if m.get("label") == cast.get("label")), None))
    return t.get("character_id") if t else None


def costume_for(cast: dict | None) -> tuple[str, bool]:
    """The outfit the stills and prompts use, and whether the person keeps their OWN hair.

    A preset's role costume was written for its own actor (role A: "a chin-length dark brown bob ..."). With
    somebody else cast in the role, that hair went onto them: a short-haired man came out with a long bob in every
    cut (runs 274/276, 2026-10-19), or Qwen drew the bob as a second woman beside him and that two-person picture was
    cached and reused (run 276 cuts 4/8). With another person in the role only the clothes are kept."""
    costume = ((cast or {}).get("costume") or "").strip()
    if not cast or not costume or _preset_character(cast) in (None, cast.get("character_id")):
        return costume, False
    parts = [s.strip() for s in costume.split(";") if s.strip()]
    if len(parts) == 1:
        parts = [s.strip() for s in costume.split(",") if s.strip()]
        return ", ".join(s for s in parts if not _HAIR_WORDS.search(s)), True
    return "; ".join(s for s in parts if not _HAIR_WORDS.search(s)), True


def _who(character: dict | None, keep_hair: bool = False) -> str:
    if not character:
        return "a young Korean person"
    g = character.get("gender")
    base = "a young Korean man" if g == "male" else "a young Korean woman" if g == "female" else "a young Korean person"
    # the library description often names clothes ("wearing a black blazer"); the costume part decides
    # clothes here, so keep only the face/hair part or the two would contradict each other
    desc = re.split(r",?\s+(?:wearing|dressed in|who wears)\b", (character.get("description") or "").strip())[0]
    # hair is part of the costume now ("a chin-length bob"), so drop the photo's own hair words,
    # otherwise the prompt asks for long black hair AND a bob in the same breath -- unless the person keeps their own
    # hair (costume_for: someone other than the preset's actor in the role)
    keep = [seg for seg in desc.split(",") if keep_hair or not re.search(r"hair|bangs|ponytail|braid", seg, re.I)]
    desc = ", ".join(seg.strip() for seg in keep).strip(" ,.")
    return desc if desc.lower().startswith(("a ", "an ")) else f"{base}, {desc}" if desc else base


def _who_no_hair(who: str) -> str:
    """"with a short black buzz cut and round wire-rimmed glasses" slipped past _who's hair words, and the video
    prompt's character line asked for a buzz cut AND the role's curtain bangs (run 1028, 2026-11-03). Only the video
    line: the still prompts keep _who as it was, so the pictures made ahead of time stay valid."""
    def items(m: re.Match) -> str:
        rest = [x for x in re.split(r"\s+and\s+", m.group(1)) if not _HAIR_WORDS.search(x)]
        return f" with {' and '.join(rest)}" if rest else ""
    return re.sub(r"\s+with\s+([^,;]+)", items, who).strip(" ,.") if _HAIR_WORDS.search(who) else who


def who_sentence(character: dict | None) -> str:
    return f"The person is {_who(character)}."


def _pron(character: dict | None) -> str:
    g = (character or {}).get("gender")
    return "he" if g == "male" else "she" if g == "female" else "the person"


# (x0, y0) of a 64% crop of the background photo, per role. With one photo for everybody every cut had the
# identical backdrop (run 127, 2026-09-30: "the camera framing never changes"); real coverage shows a different
# part of the room behind each person, and the same part every time that person is on screen.
_BG_VIEWS = {"A": (0.00, 0.12), "B": (0.36, 0.12), "C": (0.18, 0.20), "D": (0.08, 0.06), "E": (0.28, 0.24)}


# how much of the background photo a shot shows: a closer shot sees a smaller piece of the room. With 64% for
# every shot the person was drawn small and far away in the "chest up" cuts (runs 132/133, 2026-09-30).
_BG_CROP = {"wide": 0.64, "medium": 0.46, "closeup": 0.36}


def _bg_view(bg: dict, cast: dict, framing: str = "medium") -> Path:
    fx, fy = _BG_VIEWS.get(cast.get("label") or "", (0.18, 0.18))
    size = _BG_CROP.get(framing, 0.46)
    # the role's corner of the photo, scaled so the smaller crops still differ from role to role
    x0, y0 = fx / 0.36 * (1 - size), min(fy / 0.36, 1.0) * (1 - size) * 0.7
    dest = FOLLOW_DIR / "faces" / f"bgview_{bg['id']}_{int(x0 * 100)}_{int(y0 * 100)}_{int(size * 100)}.png"
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(MEDIA_DIR / bg["image_path"]) as im:
            im = im.convert("RGB")
            w, h = im.size
            cw, ch = int(w * size), int(h * size)
            box = (int(x0 * w), int(y0 * h), int(x0 * w) + cw, int(y0 * h) + ch)
            im.crop(box).resize((w, h), Image.LANCZOS).save(dest)
    return dest


def _bg_sentence(image: str | None, single: bool = False) -> str:
    """A background PHOTO is passed to Qwen as `image`; without saying so it was only a loose hint."""
    if not image:
        return ""
    if single:
        return (f"Behind the person is the place shown in {image} -- the same room, furniture, colours and light, "
                f"softly out of focus. The person stands close to the camera and is as large in the frame as "
                f"the shot size says; the place is only the backdrop. ")
    return (f"The place is exactly the one shown in {image}: the same room, layout, furniture, colours and "
            f"light, seen from a natural eye-level angle, with the people standing in front of it. ")


_HEADWEAR = re.compile(r"\b(cap|hat|beanie|hood|helmet|headband|visor)\b", re.I)


def still_prompt(character: dict | None, costume: str, setting: str, framing: str = "medium",
                 bg_image: str | None = None, face_in_image3: bool = True, own_hair: bool = False) -> str:
    shot = FRAMINGS.get(framing, FRAMINGS["medium"])[2]
    # The outfit comes right after the framing. It used to come last, after "take ONLY the face ... not its
    # hat", and Qwen dropped headwear: role E's backwards cap never appeared (2026-09-30, 30s test cut 21);
    # with this order the cap, hair colour and tee all show (checked on E, close-up and medium).
    look = (f"The person keeps exactly their own hairstyle, hair length and hair colour from image1. The outfit is "
            f"exactly this, clearly visible: {costume or 'casual everyday clothes'}. " if own_hair else
            f"The person's {'hair, headwear' if _HEADWEAR.search(costume or '') else 'hair'} and outfit are exactly "
            f"this, clearly visible: {costume or 'casual everyday clothes'}. ")
    if _wears_glasses(character):
        look += "The same prescription glasses as image1 sit on the nose, clear lenses and thin rims around both eyes. "
    return (
        f"Photograph the person from image1 as a candid still from a drama scene, set in {setting or DEFAULT_SETTING}. "
        f"{shot.capitalize()}, 16:9 frame, the person slightly left of center. " + _bg_sentence(bg_image, True) +
        look +
        # The look of run 86 (2026-09-22, the user's reference on 2026-09-30): head a little to the side, eyes on
        # the friend, NOT on the camera. The "face toward the camera, ~15 degrees" wording that replaced it made
        # every cut a frontal ID-photo. 25 degrees is said so the whole mouth still shows (at ~45 the lips hid).
        # 2026-10-01: "eyes look off-camera ... not into the lens" still gave camera-staring pictures for some
        # faces (은서: 3 of 3, 2 of 2); naming where the pupils sit gave 4 of 4 off-camera. But "at someone standing
        # outside the frame on the right" made Qwen draw that someone: a stranger's back / shoulder at the edge
        # (4 of 6 stills, one a full second man) that LTX turned into a face (run 143 cut 6). "past the right edge
        # of the picture" + "the right side shows only the room": 0 of 6 with anyone near, but some faces came out
        # straight-on (은서 close-up, 성준) and LTX then talked into the lens (run 146). "whole head turned well
        # ... clear three-quarter view, never straight-on" + "listening to someone out of the picture": 은서
        # three-quarter 3 of 4 (was 1 of 4), nobody drawn at the edge; _draw_checked redraws the rest.
        f"The chest angles toward screen-right and one shoulder is nearer the camera. The head is turned just "
        f"enough to see both eyes and the whole mouth. Both pupils focus on a point at eye height beyond the "
        f"right edge. Leave space in front of the face in that direction. The shoulders rest at slightly different heights. "
        # in a knees-up wide still "listening to someone" put that someone in the picture -- a second copy of the
        # speaker facing her (run 148 cut 1); there is room for nobody else only in the closer shots
        + ("A candid moment, about to speak, the lips slightly parted. " if framing == "wide" else
           "A candid moment in a conversation, listening to someone out of the picture and about to answer, the "
           "lips slightly parted. ")
        + "Only this person appears in the picture. The space beside them shows the setting.\n\n"
        + ("Preserve the exact facial identity, facial structure, and skin tone from image1 and image3 (the exact same person). "
           "It must be the IDENTICAL real person from image1, instantly recognizable, with the exact same face shape, "
           "cheeks, jawline, eye shape, nose bridge, lips, and skin texture -- not a different person, not slimmer, "
           "not younger, not smoother: keep" if bg_image and face_in_image3 else
           "Preserve the exact facial identity, facial structure, and skin tone from image1. It must be the IDENTICAL "
           "real person as image1, instantly recognizable: keep")
        + f" the exact face shape, jawline, eye shape and eyelids, eyebrows, "
        f"nose, lips, skin texture and age. Do not beautify, slim, smooth, alter or change the face in any way. "
        + ("From image1 take the face and the hair; its pose, hands, clothes and anything held are not used -- the "
           "clothes are the ones described above. " if own_hair else
           "From image1 take only the face itself; its pose, hands, hair, clothes and anything held are not used "
           "-- hair, headwear and clothes are the ones described above. ")
        # 2026-11-04 (user: "인위적이 조금 사라지는게 더 중요 ... 실사화"): "shallow depth of field ... warm indoor
        # lighting" drew a studio portrait in front of a showroom. This wording, with the snapshot places
        # (openai_images.background_prompt) and the unretouched library portraits, gave ordinary photos in the test
        # (PC bang and convenience store, 지수 and 학진, also after the cut-out was pasted into another place).
        + "An unretouched photo, not a studio portrait: real skin with pores and small blemishes, the mixed light of "
        "the place falling naturally on the face and clothes, a little sensor noise. The background is a little out "
        "of focus, natural relaxed expression, mouth empty, hands down and out of frame, realistic proportions, no "
        "subtitles or text anywhere."
    )


_STILL_NEGATIVE = (
    "looking at camera, eye contact with viewer, direct gaze into lens, frontal pose, second person, "
    "two people, studio lighting, id photo, passport photo, stiff pose, floating cutout, mismatched "
    "lighting, extra limbs, distorted face, blurry, watermark, subtitle, caption, logo, text"
)

_LOOK = {"right": "right", "left": "left"}

# The 말투 library lives in the DB (table voice_styles): label, the Qwen3-TTS instruction, the line its
# sample says, the face wording for the video prompt and the Korean re-spelling hint. These are the
# built-in defaults, used only if the table is empty.
def tone_styles() -> list[dict]:
    rows = db.list_voice_styles()
    return rows or [{"key": k, "label": v[1], "face": v[4], "respell": v[0], "instruct": "", "sample_text": ""}
                    for k, v in TONES.items()]


def tone_style(key: str) -> dict:
    return db.get_voice_style(key or "") or {"key": key or "", "label": "", "face": "", "respell": "",
                                             "instruct": "", "sample_text": ""}


TONES = {
    "": ("", "평범하게", 1.0, 1.0, ""),
    "excited": ("신나서 들뜬 말투로, 빠르고 높게", "신남", 1.08, 1.03, "with a bright, excited energy"),
    "annoyed": ("짜증 섞인 말투로, 끝을 늘어뜨리며", "짜증", 0.97, 0.98, "in an annoyed, fed-up way"),
    "tired": ("지치고 귀찮은 말투로, 느리고 낮게", "지침", 0.93, 0.97, "in a tired, reluctant way"),
    "surprised": ("깜짝 놀란 말투로, 높고 급하게", "놀람", 1.1, 1.05, "in a surprised, startled way"),
    "aegyo": ("애교 섞인 말투로, 콧소리를 내며 늘어뜨리며", "애교", 0.98, 1.04, "in a playful, wheedling way"),
    "flat": ("담담하고 무심한 말투로", "무심", 1.0, 0.99, "in a flat, deadpan way"),
}

# Shot size, matched to the original cut. The still is framed to match, so a wide original does
# not come back as a close-up.
FRAMINGS = {
    "closeup": ("A tight close-up, the face filling much of the frame.",
                "얼굴 클로즈업", "head-and-shoulders close-up, the face filling much of the frame"),
    "medium": ("A medium close-up from the chest up.",
               "가슴 위 (미디엄)", "medium close-up from the chest up"),
    # Knees-up, not head-to-toe. A full-body establishing shot matched the original's framing but its
    # tiny faces cost the lip-sync (LTX walked the speaker up to the camera, or the clip had to be made
    # silent and dubbed); lip-sync comes first (user, 2026-09-22). See FULL_BODY_WIDE.
    # Worded as what the still shows. "Wide shot ... plenty of the room" made LTX cut to a wider angle at
    # the end of a knees-up clip (run 78, cut 2).
    "wide": ("A medium-wide shot showing the surroundings.",
             "넓게 (주변 공간)",
             "medium-wide shot with room around the subject"),
}

# True = wide cuts are full-body establishing shots (zoomed-out still, silent LTX pass + dubbed voice,
# end frame pinned). Off: they are knees-up two-shots rendered with the voice, so the lips sync.
FULL_BODY_WIDE = False


def _pin_end_wide(framing: str) -> bool:
    return FULL_BODY_WIDE and framing == "wide"


def _wide_room_shot(framing: str, project: dict | None) -> bool:
    return bool(framing == "wide" and project and project.get("background_id")
                and _derive_shots(project) and _still_mode() == "composite")


def _shot_key(framing: str, project: dict | None = None) -> str:
    """File-name part for a cached still; the knees-up wide still must not reuse a full-body one."""
    if _wide_room_shot(framing, project):
        return "roomwide1"
    return "wideknee" if framing == "wide" and not FULL_BODY_WIDE else framing


# What the camera itself does during the cut. Detected from the original clip, editable after.
CAMERAS = {
    "locked": ("Camera: locked off on a tripod, completely still, no zoom, no pan, no cut.", "고정 (삼각대)"),
    "handheld": ("Camera: handheld with a very slight natural sway, no zoom, no pan, no cut.", "핸드헬드 (살짝 흔들림)"),
    "push_in": ("Camera: slowly pushing in toward the person, a gentle continuous move, no cut.", "천천히 다가가기"),
    "pan_left": ("Camera: panning slowly to the left, following the person, no cut.", "왼쪽으로 팬"),
    "pan_right": ("Camera: panning slowly to the right, following the person, no cut.", "오른쪽으로 팬"),
}

# what the camera/body does; the user picks one per cut
MOTIONS = {
    "": ("", "고정"),
    "lean": ("The upper body inclines a few degrees toward the conversation, with the head carried at the same "
             "height and the face remaining about the same size in frame.", "몸 기울이기"),
    # 2026-09-30: the stills already look at the friend (run 86 look), so "turns toward the friend" turned the
    # head to full profile or away (131 cut 5) and hid the mouth; "step" walked off in 7 of 9
    # 2026-10-02: with the stills now turned ~35 degrees to the friend, any head TURN (toward the friend, or
    # "back toward the camera and then toward the friend") ended on the back of the head (runs 148, 150 cut 4,
    # same seed); a tilt kept the face three-quarters to the end (run 152), as did no motion (153)
    "turn": ("The person tilts the head slightly and settles back, holding the same off-camera eyeline.", "고개 갸웃하기"),
    "step": ("The person gently rocks the shoulders, feet planted, with the face angled as in the first frame.", "몸 흔들기"),
    "zoom": ("The handheld camera drifts slowly closer, a gentle push-in.", "카메라 천천히 다가가기"),
    "shake": ("The handheld camera sways and wobbles a little more than usual.", "카메라 흔들림"),
}


# the action already says where the person looks ("looks up at the shelves", "glances at the counter"):
# then that wins over the default "eyes on the friend" (user 2026-10-01: look where the situation says,
# not just at the camera)
_GAZE = re.compile(r"\b(look|looks|looking|glance|glances|glancing|gaze|gazes|stare|stares|staring|watch|watches|"
                   r"eyes? (?:on|at|toward|towards|to|down|up|off)|peeks?)\b", re.I)

# A held mouth shape in the action ("holds her mouth slightly agape in shock", "parts his lips") fights the voice:
# LTX kept the mouth hanging open after the line ended (run 147 cut 4, runs 120-125 cuts 4-5). On speaking cuts
# the voice decides the mouth, so those phrases are dropped and the rest of the gesture kept.
_MOUTH_HOLD = re.compile(
    r"(,\s*|\s+and\s+)?\b(?:holds? (?:their|his|her) mouth slightly (?:agape|open)|opens? (?:their|his|her) mouth "
    r"slightly|(?:with )?(?:the |their |his |her )?mouth slightly (?:agape|open)|parts? (?:their |his |her )?lips"
    r"(?: slightly)?|lips part)\b(\s+and\s+)?", re.I)


# The friend is off-screen. Actions that name "the friend on the right" or touch the friend made LTX bring a second
# person into the frame (30 s run 185 cut 3: a stranger's face at the edge) or turn the speaker around to reach
# them (cut 14 "nudges her friend's shoulder"); "looks toward the friend on the left" on a still that already faces
# the friend turned her further, to the back of the head (cuts 5, 18). 2026-10-06.
_TOUCH_FRIEND = re.compile(r"\b(nudg|tap|pat|pok|grab|touch|hug|punch|push|shov|elbow|slap|hit)\w*\s+(her|his|their|the)\s+"
                           r"friend'?s?(\s+(on the\s+)?(shoulder|arm|back|hand|side)s?)?", re.I)
_FRIEND_SIDE = re.compile(r"\b(the|her|his|their)\s+friend\s+(on|to)\s+the\s+(left|right)\b", re.I)
# "looks away" / "turns away" ended with the back of the head to the camera (30 s run 194 cut 19, 2026-10-06)
_LOOK_AWAY = re.compile(r"\b(look|turn|glanc)\w*\s+away(\s+from\s+(the|her|his|their)\s+\w+)?\b", re.I)
_LOOK_AT_FRIEND = re.compile(r"\b(and\s+|then\s+|while\s+|as\s+(she|he|they)\s+)?(look|glanc|turn|gaz|star)\w*\s+(\w+\s+){0,3}(at|toward|towards|to)\s+"
                             r"(the|her|his|their)\s+friend(\s+just\s+off-screen(\s+to\s+the\s+(left|right))?)?", re.I)


_NOT_VERBS = {"eyes", "eyebrows", "brows", "shoulders", "hands", "arms", "lips", "cheeks", "palms", "fingers", "thumbs",
              "elbows", "wrists", "fists", "this", "his", "its", "as", "is", "was", "always", "towards"}


def _starts_with_verb(text: str) -> bool:
    """"leans a little forward", "frantically waves ..." -- not "with a frown", "an eager smile", "eyebrows raised"."""
    words = re.findall(r"[a-z'-]+", text.lower())[:2]
    if not words:
        return False
    w = words[1] if words[0].endswith("ly") and len(words) > 1 else words[0]
    return w.endswith("s") and w not in _NOT_VERBS


def _tidy_action(action: str, verb: str = "talks") -> str:
    action = _TOUCH_FRIEND.sub("gestures playfully toward the friend", action)
    action = _FRIEND_SIDE.sub("the friend", action)
    action = _LOOK_AWAY.sub("glances aside for a moment", action)
    # the still already faces the friend: "looks toward the friend" only turned the head further away
    lead = _LOOK_AT_FRIEND.match(action)
    out = _LOOK_AT_FRIEND.sub("", action)
    out = re.sub(r"^(and|then|while)\s+", "", re.sub(r"\s{2,}", " ", re.sub(r"\s+,", ",", out)).strip(" ,"))
    # When that was the action's verb the rest had none: "she with pleading eyes and a small cute pout" and "he with a
    # slight annoyed frown" went to LTX (run 1028 cuts 6, 8, 2026-11-03). It gets one back; "looks up" stays (she looks
    # up at the taller friend in the original).
    if lead and out and not _starts_with_verb(out):
        up = re.search(r"\bup\b", lead.group(0))
        out = f"{'looks up' if up else verb} {out}"
    return out or action


_HANDS = re.compile(r"\b(hands?|arms?|palms?|fingers?|fists?|thumbs?|wrists?|elbows?|claps?|clapping|waves?|waving|"
                    r"points?|pointing|gestures?|gesturing|beckons?|salutes?|covers?|reach\w*|scratch\w*)\b", re.I)

# The library's hand gestures (MOTION_LIBRARY) said with the face, head and shoulders, for a close-up. Cutting the hand
# parts out of the sentence gave "she jabbing it forward twice with a teasing grin" and "scratches the back of the head
# and with a shy and embarrassed smile" (run 1028 cuts 1-2, 2026-11-03).
_CLOSEUP_SAY = {
    "wave": "smiles brightly at the friend and gives two quick little nods, the shoulders lifting a little",
    "clap": "breaks into a delighted grin, the shoulders bouncing up and down and the head bobbing along",
    "shrug": "raises both shoulders up toward the ears with the eyebrows lifted, then lets the shoulders drop again",
    "fold_arms": "lets the shoulders sink with a slow sigh and tilts the head a little, unimpressed",
    "point": "juts the chin forward toward the friend twice with a teasing grin",
    "wave_off": "shakes the head quickly side to side as if saying no, eyebrows raised",
    "hands_up": "pulls the head back a little in disbelief, eyes wide and eyebrows raised, then relaxes",
    "fist": "nods sharply twice with an excited, determined grin",
    "thumbs": "gives one firm nod toward the friend with a big, proud smile",
    "one_finger": "tilts the head with the eyebrows raised and a coaxing smile, as if asking for just one more",
    "scratch": "ducks the head a little with a shy, embarrassed smile, the face staying up in a three-quarter view the "
               "whole time",
}

# clause breaks: commas, "then", "while", and "and" before a verb ("... at chest level and leans forward")
_CLAUSE = re.compile(r"(,\s*(?:and\s+|then\s+)?|\s+(?:then|while)\s+|\s+and\s+(?=(?:then\s+)?[a-z]+s\b))", re.I)


def closeup_action(action: str, pron: str = "they") -> str:
    """A face close-up has no room for hands: "waves her hands broadly" put a hand right over the mouth for the whole
    line (run 200 cut 8, 2026-10-07) although the paragraph said the hands stay below the frame -- LTX follows the
    action line. Keep the parts about the face, head and body; drop the hand / arm ones (but keep their expression),
    and keep the sentence whole: a verb first, the descriptions after it."""
    if not action or not _HANDS.search(action):
        return action
    lib = next((m[0] for m in MOTION_LIBRARY if m[2] == action.strip()), None)
    if lib in _CLOSEUP_SAY:
        return _CLOSEUP_SAY[lib]
    bits = _CLAUSE.split(action)
    pieces: list[list[str]] = []  # [separator before it, text]
    for k in range(0, len(bits), 2):
        sep, text = (bits[k - 1] if k else ""), bits[k].strip()
        if not text:
            continue
        # ", bright smile" goes on with "an eager"; "while speaking" with the move it goes with
        if pieces and (sep.strip() == "while" or (sep.startswith(",") and len(text.split()) <= 3
                       and not _starts_with_verb(text) and not re.match(r"(a|an|the|with|his|her|their)\b", text, re.I))):
            pieces[-1][1] += sep + text
        else:
            pieces.append([sep, text])
    poss = {"she": "her", "he": "his"}.get(pron, "their")
    out, face, kept, dropped = "", "", False, False
    for sep, text in pieces:
        # "jabbing it forward twice" lost what "it" was when the piece before it went
        if _HANDS.search(text) or (dropped and re.search(r"\b(it|them)\b", text, re.I)):
            # "presses palms together with a cute facial expression" -> the expression stays
            m = re.search(r"\b(?:a|an)\s+(?:[\w-]+,?\s+){0,3}?(?:expression|look|smile|grin|face|frown|pout)\b", text)
            face = face or (f"with {m.group(0)}" if m else "")
            kept, dropped = False, True
            continue
        dropped = False
        if not out:
            out = text if _starts_with_verb(text) else f"lifts {poss} chin and nods expressively, {text}"
        else:
            out += sep if kept else (" and " if _starts_with_verb(text) else ", ")
            out += text
        kept = True
    if not out:
        out = f"lifts {poss} chin and nods expressively"
    if face and not re.search(r"smile|grin|frown|pout|expression", out, re.I):
        head, _, rest = out.partition(", ")
        out = f"{head} {face}" + (f", {rest}" if rest else "")
    return out


# A laugh takes the mouth: "bursts out laughing" (웃음 터짐) on a cut with a line gave a laughing mouth that never
# formed the words (run 1023 cuts 5 and 8, 2026-11-03: "립싱크 안맞는 경우 다시 생김"). On speaking cuts the laugh is
# said as a grin the words come through; the head and shoulders still move.
_LAUGH = ((re.compile(r"\bbursts? out laughing\b", re.I), "speaks with an amused half-smile"),
          (re.compile(r"\bthe eyes squeeze almost shut\b", re.I), "the eyes crinkle"),
          (re.compile(r"\blaughing\b", re.I), "grinning"),
          (re.compile(r"\blaughs\b", re.I), "grins"),
          (re.compile(r"\blaugh\b", re.I), "grin"))


def _talking_laugh(action: str) -> str:
    if re.search(r"\bbursts? out laughing\b", action, re.I):
        return "speaks with a small amused smile carried by the eyes and cheeks, the jaw free to form the words"
    for pat, repl in _LAUGH:
        action = pat.sub(repl, action)
    return action


def _drop_mouth_hold(action: str) -> str:
    def repl(m: re.Match) -> str:
        return " and " if (m.group(1) or "").strip() == "and" and m.group(2) else ""
    out = _MOUTH_HOLD.sub(repl, action)
    return re.sub(r"\s{2,}", " ", out).strip(" ,")


def prompt_parts(cut: dict, cast: dict | None, character: dict | None, setting: str,
                 photo_frame: bool = False, hold: bool = False, alone: bool = False) -> list[dict]:
    """The prompt in LTX-2.3's own shape -- a describing paragraph, then scene / character / action /
    audio / camera lines. Each part carries the Korean label and note the page explains it with."""
    side = _LOOK.get(cut.get("look"), "right")
    pron = _pron(character)
    subject = pron.capitalize()
    costume, own_hair = costume_for(cast)
    costume = costume or "casual everyday clothes"
    line = (cut.get("line") or "").strip()
    action = (cut.get("action") or "").strip()
    picked = any(m[2] == action for m in MOTION_LIBRARY) if action else False
    # the gesture was described from the ORIGINAL performer ("widens his eyes" on a woman's cut)
    if pron == "she":
        action = re.sub(r"\bhimself\b", "herself", re.sub(r"\b(his|him)\b", "her", action))
    elif pron == "he":
        action = re.sub(r"\bherself\b", "himself", action)
    action = _tidy_action(action, "talks" if line else "reacts")
    dur = round(cut["end_sec"] - cut["start_sec"], 1)
    framing = cut.get("framing") or "medium"
    if framing == "closeup" and not photo_frame:
        action = closeup_action(action, pron)
    if line:
        action = _talking_laugh(_drop_mouth_hold(action))
    shot_phrase = FRAMINGS.get(framing, FRAMINGS["medium"])[2]
    two = (cut.get("people") or 1) >= 2 and bool(cut.get("cast_id2"))
    if two and framing == "wide":
        shot_phrase = "wide master shot with floor and room on either side of the actors, maintaining their scale in frame"
    tone_key = cut.get("tone") or ""
    # A gesture the viewer picked from the library brings its own face; the preset's tone was written for the
    # original gesture, and "a teasing grin ... tired, reluctant way" / "a big, amused grin ... flat, deadpan way"
    # asked for two faces at once (run 1028 cuts 2-3, 2026-11-03)
    tone_phrase = "" if picked else tone_style(tone_key).get("face") or ""
    motion_key = cut.get("motion") or ""
    motion_phrase = MOTIONS.get(motion_key, MOTIONS[""])[0]
    # a place cleaned up by ✨ is one sentence ending in a period ("A rooftop terrace ..., night atmosphere."): it
    # went into the prompt as "is alone in A rooftop ... atmosphere., speaking" (run 194)
    place = (setting or DEFAULT_SETTING).strip().rstrip(".")
    cam = CAMERAS.get(cut.get("camera") or "locked", CAMERAS["locked"])
    if motion_key in ("zoom", "shake"):
        # These legacy choices describe the camera, not a second movement of the actor.
        base_camera = "" if (cut.get("camera") or "locked") == "locked" else cam[0] + " "
        cam = (base_camera + motion_phrase, cam[1])
        motion_phrase = ""
    if photo_frame:
        # "원본 사진으로 바로": the first frame is the bare photo (plain backdrop). Describing the cafe
        # and a wide shot made LTX hard-cut from the photo to a cafe scene halfway through the clip.
        place = "the same place as in the first frame, its background unchanged"
        shot_phrase = "shot that keeps exactly the framing of the first frame"
        framing, two = "medium", False

    # 2026-11-04 (user: "립싱크 조금더 신경 써주는 프롬포트로"): the language, and the lips AND jaw shaping each
    # syllable, said here, on the action line and on the audio line (was: "lips moving in exact time with the voice")
    speaks = (
        f"{subject} starts speaking with the recorded voice. The lips and jaw form each syllable at its natural "
        f"pace. The mouth relaxes during pauses and comes to rest at the end of the line"
        if line else
        f"{subject} says nothing and reacts with the face only, mouth closed"
    )
    if two:
        obj = {"he": "him", "she": "her"}.get(pron, "them")
        # Both people are already in the first frame. "a friend just off-screen" contradicted that, and in
        # a wide two-shot (run 72, cut 1) LTX walked a second, larger copy of the speaker into the
        # foreground to have a face for the voice.
        # Written as what happens, not what must not: LTX ignores "nobody walks in" (CFG 1), and in runs
        # 83/84 the two-person cuts ended with one of them walking off or the camera pushing onto one face.
        # Who speaks is told by who they are, not by left/right: the shared two-person still is mirrored
        # for cuts that look the other way.
        cast2 = db.get_follow_cast(cut["cast_id2"]) if cut.get("cast_id2") else None
        ch2 = db.get_character(cast2["character_id"]) if cast2 and cast2.get("character_id") else None
        kind = lambda ch: {"male": "man", "female": "woman"}.get((ch or {}).get("gender"), "person")  # noqa: E731
        speaker_side = "left" if side == "right" else "right"
        pair_identity = (f"The {kind(character)} on screen-{speaker_side} wears {costume}. "
                         f"The {kind(ch2)} on screen-{side} wears {costume_for(cast2)[0] or 'casual clothes'}. "
                         "Each retains the face, hair, skin texture and proportions of the first frame.")
        paragraph = (
            f"A {dur}-second {shot_phrase} from a candid drama scene filmed on a cinema camera, showing two "
            f"people standing face to face in {place.split(':')[0]}: {_who(character)} and {_who(ch2)}. Both of "
            f"them stay in the frame from the first frame to the last, standing on the same spot and moving "
            f"only their heads, faces and hands. The speaker stands on screen-{speaker_side} "
            f"and meets the listener's eyes toward screen-{side}. {speaks}. "
            f"The actor opposite holds that gaze and listens with relaxed, closed lips. Their faces are seen "
            f"obliquely across the space between them. The camera holds both actors."
        )
        if line and (cut.get("line2") or "").strip():
            # 두 화자 8컷: both voices are on the track, this person's first, then the other's (재실험 방식 I wording)
            first = {"male": "man", "female": "woman"}.get((character or {}).get("gender"), "first person")
            other = {"male": "man", "female": "woman"}.get((ch2 or {}).get("gender"), "second person")
            if first == other:
                first, other = "first person", "second person"
            scene_note = f" {action[:1].upper()}{action[1:].rstrip('.')}." if action else ""
            shot_phrase = shot_phrase.replace("medium close-up", "medium two-shot")  # 재실험 방식 I wording
            # who says each line, in order: the cut's first speaker (cast_id) or the other one on screen (A→B→A)
            lead_label = (cast or {}).get("label")
            order = [first if r.get("speaker") == lead_label else other for r in duo_lines(cut)] or [first, other]
            turns = []
            for k, who in enumerate(order):
                quiet = other if who == first else first
                if k == 0:
                    turns.append(f"First the {who} speaks one short line, lips moving in exact time with the voice, "
                                 f"while the {quiet} listens with the mouth closed.")
                elif who == order[k - 1]:
                    turns.append(f"Then the {who} goes on with one more short line, lips moving in exact time with "
                                 f"the voice, while the {quiet} still listens with the mouth closed.")
                else:
                    verb = "answers" if order.index(who) == k else "speaks again"
                    turns.append(f"Then the {who} {verb} with one short line, lips moving in exact time with the "
                                 f"voice, while the {quiet} listens with the mouth closed.")
            paragraph = (
                f"A {dur}-second {shot_phrase} from a candid drama scene filmed on a cinema camera, showing two "
                f"people standing face to face in {place.split(':')[0]}: {_who(character)} and {_who(ch2)}. Both "
                f"of them stay in the frame from the first frame to the last, standing on the same spot and moving "
                f"only their heads, faces and hands.{scene_note} {' '.join(turns)} Both keep the face turned "
                f"enough that the mouth stays clearly visible. The camera keeps both of them in the frame.")
            n_word = {2: "two", 3: "three", 4: "four", 5: "five", 6: "six"}.get(len(order), str(len(order)))
            two_voices = (f"audio: {n_word} lines spoken one after the other by two voices, first the "
                          f"{', then the '.join(order)}; each person's lips follow only their own voice and stay "
                          f"closed while the other one speaks")
        else:
            two_voices = ""
    else:
        two_voices = ""
        obj = {"he": "him", "she": "her"}.get(pron, "them")
        # The wording of the user's favourite video ("24_캐스팅그대로", run 87, 2026-09-22), chosen as the
        # recommendation on 2026-09-29. (Run 93 on 09-23 once walked a second copy of the speaker in with
        # "a friend just off-screen" and this had been reworded; the 24 wording rendered 39 of 39 single
        # cuts cleanly in the 20/30s tests of 2026-09-29.) Face mostly toward the camera, eyes on the
        # friend beside it: "keeps looking off-camera" turned heads to profile and the lips hid (09-22).
        if alone and not photo_frame:
            # a place the viewer chose / a wide single: "talking with a friend standing just off-screen" made
            # LTX walk that friend through the frame (runs 132/133 cut 5, 2026-09-30) -- nobody is mentioned
            spot = re.sub(r"^(A|An|The)\b", lambda m: m.group(1).lower(), place.split(':')[0].split(",")[0].strip())
            spot = spot if spot.lower().startswith(("inside ", "in ", "at ", "on ")) else f"in {spot}"
            # Describe the eyeline without casting another person. In 1093 a listener entered from
            # the edge when the prompt explicitly described the off-screen conversation partner.
            where = f"{subject} is the only person in view {spot} throughout this shot"
            eyes = f"the eyes settle just past the {side} edge of the picture at eye level"
            if action and _GAZE.search(action):
                eyes = f"after the brief glance the eyes settle just past the {side} edge of the picture"
        else:
            where = (f"{subject} is the sole person in {place.split(':')[0]}, speaking toward someone off-camera on the "
                     f"{side} side of the frame" if line else
                     f"{subject} is the sole person in {place.split(':')[0]}, facing toward the {side} side of the frame")
            # 2026-10-31 (user: "카메라를 계속 응시하는게 너무 어색함"): "toward the conversation partner beside the lens"
            # read as the lens -- 14 of 32 single cuts of four runs looked straight into the camera
            eyes = (f"the eyes look off-camera toward the {side} edge of the frame, at the person they talk to, and "
                    f"never into the camera lens")
            if action and _GAZE.search(action):
                eyes = (f"where the eyes go follows the action below, and between lines they come back to the {side} "
                        f"edge of the frame, never into the camera lens")
        # the gesture said in the paragraph too, not only on the action line (test flag, 2026-10-06: gestures were
        # small in the gym run 189 with guide 0.5)
        # A silent cut said "While talking" too (run 194 cut 23). In a close-up, arm gestures filled the frame and
        # covered or blurred the face (run 194 cuts 9, 17, 21): there the gesture is carried by the head, face and
        # shoulders, the hands kept below the frame.
        lead = "While talking" if line else f"As {pron} reacts"
        how = ("shown with the head, face and shoulders while the hands stay low, below the bottom of the frame, so "
               "the face is never covered or blurred" if framing == "closeup" else "a clear, visible movement")
        # "While talking, she talks through a big grin" -- an action that already says talks/reacts stands alone
        if re.match(r"(talks|reacts)\b", action):
            lead_in = f" {subject} "
        else:
            lead_in = f" {lead}, {pron} "
        gesture = (f"{lead_in}{action.rstrip('.')}, {how}."
                   if action and _tuning().get("action_in_paragraph") else "")
        paragraph = (
            f"A {dur}-second {shot_phrase} from a candid drama scene filmed on a cinema camera. {where}. {speaks}."
            f"{gesture} "
            f"{subject} keeps the head turned toward the {side} side of the frame in a natural three-quarter view, so "
            f"the whole mouth stays clearly visible; {eyes}. A small breath shifts the fabric at the shoulders."
            # Plain single cuts keep run 86 / video 24's wording exactly. Where a cut is held in place (wide single,
            # "몸 흔들기", a place the viewer chose, photo mode -- see _end_guide) one more sentence says so:
            # without it the friend walked into 6 of 9 wide shots (2026-09-30). Said as what happens; LTX
            # ignores "nobody enters".
            + ((" " + (
                ((f"From the first frame to the last {pron} stays standing on the same spot, "
                  f"{'talking' if line else 'reacting'} with the head, face and shoulders, which move freely and "
                  f"expressively, the face always sharp and fully in view; "
                  if framing == "closeup" else
                  f"From the first frame to the last {pron} stays standing on the same spot, "
                  f"{'talking' if line else 'reacting'} with the whole "
                  f"upper body -- head, shoulders, arms and hands move freely and expressively; ")
                 if _tuning().get("hold_relaxed") else
                 f"From the first frame to the last {pron} stays standing on the same spot, moving only the head, "
                 f"face and hands; ")
                + (f"{pron} is alone in front of the same plain, empty studio backdrop as in the first frame, "
                   f"filling the frame exactly as in the first frame."
                   if photo_frame else "the rest of the frame holds the same location seen at the beginning."
                   if alone else
                   f"{pron} is the only person near the camera, and everyone else stays small and far away in the "
                   f"background, never beside {obj}."))) if (hold or photo_frame) else "")
        )

    parts = [
        ("paragraph", "장면 설명", "LTX는 먼저 짧은 문단으로 전체 그림을 받습니다. 누가·어디서·무엇을 하는지 한 번에 적습니다.",
         paragraph),
        ("scene", "scene (장소)", "장소를 한 줄로. 모든 컷에 같은 문장을 써야 배경이 이어집니다.",
         f"scene: {place}. The layout, light direction and exposure hold across the cut. As a cheek turns, "
         "the same ambient light rolls over its natural skin texture and catches individual strands of hair."),
        ("character", "character (인물)", "얼굴은 넣어 주는 사진이 정하고, 여기에는 머리·옷차림을 적습니다.",
         # "원본 사진으로 바로": the photo decides the look. Describing the role's outfit here made LTX hard-cut
         # to a different person who matched it (4 of 8 cuts, 2026-09-30).
         "character: the exact same person as in the first frame, with exactly the same face, hair and clothes"
         if photo_frame else "character: " + pair_identity if two else
         f"character: the same face, proportions, skin tone and hair as in the first frame, "
         f"{_who(character, keep_hair=True) if own_hair else _who_no_hair(_who(character))}; wearing {costume}"),
        ("action", "action (행동)", "몸짓·표정·말투를 한 줄로. 한 컷에는 움직임 하나만 넣어야 자연스럽습니다.",
         "action: " + ", ".join(x for x in [
             ("lips and jaw clearly shaping every syllable in time with the voice, the mouth opening on the vowels "
              "and the lips pressing together on the closed sounds") if line and not _pin_end_wide(framing) else ("mouth gently closed, subtle natural facial reaction only" if not line else ""),
             (action.rstrip(".") + (" while staying on the same spot" if two else "")) if action
             else "one small natural movement only",
             tone_phrase.replace("with a ", "").replace("in a ", "").replace("in an ", "").strip() if tone_phrase else "",
             motion_phrase.rstrip(".").replace("The person ", "").replace("The handheld camera ", "camera ") if motion_phrase else "",
             "hands stay away from the face",
             # 2026-09-23 two-person shots: smooth movement and gestures close to the original (not in the
             # single-person 24 wording, which is the recommendation since 2026-09-29)
             "the movement is smooth and continuous from start to end, no sudden jumps" if two else "",
         ] if x)),
        ("audio", "audio (소리·립싱크)", "입 모양은 함께 넣는 음성 파일이 맞춥니다. 대사 글자를 프롬프트에 적으면 AI가 자막으로 그려 버립니다.",
         two_voices if two and two_voices else  # 두 화자 8컷: both voices are on the track
         ("audio: the speaker follows the timing of the supplied voice, including its pauses"
          + (f". Only the mouth on screen-{speaker_side} shapes the syllables. The actor on screen-{side} listens"
             if two else ""))
         if line else "audio: a quiet reaction shot, lips at rest throughout"),
        ("camera", "camera (카메라)", "원본 컷의 카메라 움직임을 재서 같은 값을 적습니다.",
         "camera: " + cam[0].replace("Camera: ", "").rstrip(".") + f", {shot_phrase}"
         + (", both people in the frame for the whole shot" if two else "")),
    ]
    return [{"key": k, "label": lab, "note": note, "text": text} for k, lab, note, text in parts]


def join_prompt(parts: list[dict]) -> str:
    """Paragraph first, then the labelled lines -- the structure LTX-2.3's own examples use.

    With Korean speech in the audio, the word "Korean" (and even "no subtitles" -- CFG 1 cannot
    negate) made LTX burn in subtitle-like text, so both stay out of the prompt.
    """
    by_key = {p["key"]: p["text"] for p in parts}
    head = by_key.pop("paragraph", "")
    if "performance" in by_key:
        head += " " + by_key.pop("performance")
    body = "\n".join(by_key[k] for k in ("scene", "character", "action", "audio", "camera") if k in by_key)
    extra = "\n".join(v for k, v in by_key.items() if k not in ("scene", "character", "action", "audio", "camera"))
    out = head + "\n\n" + body + ("\n" + extra if extra else "")
    return out.replace("Korean ", "")



# ---------------------------------------------------------------- rendering

def line_char_limit(cut: dict, voice: dict | None) -> int:
    cps = (voice or {}).get("observed_chars_per_sec") or _DEFAULT_CPS
    return max(2, int((cut["end_sec"] - cut["start_sec"]) * _MAX_SPEEDUP * cps * 0.9))


def _wide_canvas() -> Path:
    path = FOLLOW_DIR / "canvas_16x9.png"
    if not path.exists():
        FOLLOW_DIR.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (1344, 756), (128, 128, 128)).save(path)
    return path


_FACE_CLEAN_PROMPT = (
    "Close-up passport-style headshot of the SAME person from image1: exactly the same face, face shape, eyes, "
    "eyebrows, nose, lips, skin and age, facing the camera with a neutral relaxed expression and a closed empty "
    "mouth. Plain light-grey background, plain grey t-shirt, soft even light. Nothing near the face: no hands, "
    "no objects, no hat."
)


def face_reference(character: dict) -> Path:
    """A clean headshot of the character, made once per photo and cached.

    Library photos are whole snapshots -- an orange t-shirt, a V-sign, a tattoo, a cigarette in the mouth --
    and the costume still copied all of it (B kept his orange shirt, C kept the cigarette, E kept the V-sign
    and lost the cap). Crop to the head, then one Qwen pass that keeps the face and strips everything else."""
    faces = FOLLOW_DIR / "faces"
    faces.mkdir(parents=True, exist_ok=True)
    stem = Path(character["image_path"]).stem
    dest = faces / f"char{character['id']}_{stem}.png"
    if dest.exists():
        return dest
    im = Image.open(MEDIA_DIR / character["image_path"]).convert("RGB")
    w, h = im.size
    side = int(min(w, h * 0.6))
    left, top = (w - side) // 2, int(h * 0.02)
    crop = faces / f"crop_{dest.name}"
    im.crop((left, top, left + side, top + side)).save(crop)

    graph = copy.deepcopy(_COMPOSE_TEMPLATE)
    img = comfy_client.copy_to_comfy_input(crop)
    for node in ("41", "83", "195"):
        graph[node]["inputs"]["image"] = img
    graph["170:151"]["inputs"]["prompt"] = _FACE_CLEAN_PROMPT
    graph["170:149"]["inputs"]["prompt"] = _STILL_NEGATIVE
    graph["170:169"]["inputs"]["seed"] = int(hashlib.sha256(
        graph["170:151"]["inputs"]["prompt"].encode("utf-8")).hexdigest()[:12], 16)
    graph["170:168"]["inputs"]["value"] = True
    outputs = comfy_client.run_prompt_and_wait(graph, timeout=600, poll_interval=2)
    comfy_client.save_output_to(outputs, dest, media_keys=["images", "image"])
    crop.unlink(missing_ok=True)
    return dest


def face_tile(character: dict) -> Path:
    """The clean headshot cut down to the face: no t-shirt, no shoulders, little hair below the chin.

    The headshot itself is made in a plain grey t-shirt, and on 2026-09-22 that grey shirt came back in
    the stills instead of the costume's black one (and a long-haired headshot beat a "bob haircut"
    costume). What the still should copy is the face only, so that is all it is shown."""
    photo = MEDIA_DIR / character["image_path"]
    measured = photo.with_suffix(".facebox.json")
    if measured.is_file():
        # The catalog portraits have a measured face. Take those actual pixels into the
        # costume shot; a second passport-style generation can smooth the skin and reshape the jaw.
        dest = FOLLOW_DIR / "faces" / f"char{character['id']}_{photo.stem}_native.png"
        if dest.exists():
            return dest
        x, y, w, h = json.loads(measured.read_text(encoding="utf-8"))
        with Image.open(photo) as source:
            box = (max(0, round(x - .12*w)), max(0, round(y - .28*h)),
                   min(source.width, round(x + 1.12*w)), min(source.height, round(y + 1.07*h)))
            image = source.convert("RGB").crop(box)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(f"{dest.stem}_{uuid4().hex}.png")
        try:
            image.save(tmp)
            tmp.replace(dest)
        finally:
            tmp.unlink(missing_ok=True)
        return dest
    head = face_reference(character)
    dest = head.with_name(f"{head.stem}_tile.png")
    if not dest.exists():
        im = Image.open(head).convert("RGB")
        w, h = im.size
        im.crop((int(w * 0.16), int(h * 0.02), int(w * 0.84), int(h * 0.76))).save(dest)
    return dest


def _zoom_prompt(setting: str, people: int) -> str:
    who = ("the same two people -- same faces, same hair, same clothes --" if people >= 2 else
           "the same single person -- same face, same hair, same clothes --")
    only = ("" if people >= 2 else
            " There is only this one person in the foreground; do not add a copy of them anywhere.")
    return (
        f"Zoom the camera far out. Show the same scene from much farther back across the room: {who} now small "
        f"in the middle distance and seen head to toe, legs and shoes visible, standing on the floor.{only} Most "
        f"of the 16:9 frame is now the room around them -- {setting or DEFAULT_SETTING}. Same lighting, same "
        f"poses and gaze directions, nobody looks at the camera, no text.")


# one person: first a few steps back to waist-up, then the far zoom. Straight from a chest-up still the
# far zoom failed 3 of 3 tries (it either changed nothing or added a small copy of the person).
_STEP_BACK_PROMPT = (
    "Pull the camera back a few steps: show the same single person -- same face, hair and clothes -- from the "
    "waist up in the middle of the frame, with more of the room visible around them. Only this one person in "
    "the foreground, no copies. Same lighting, same gaze direction, not looking at the camera, no text.")


def _still_graph(graph: dict) -> dict:
    """data/render_tuning.json "still_ref_mp" (e.g. 0.5): the three reference pictures of a picture job go in at that
    size instead of 1 MP each (read on every job, no restart). Test 2026-10-16 (run 246, same person, place, prompt
    and seed): ~29 s per picture job at 1 MP, 18.6 s at 0.5 MP, 12.3 s at 0.3 MP; to the eye the face at 0.5 was the
    same, at 0.3 a little less like the photo (media/_speedtest). Off (1 MP) unless set."""
    mp = float(_tuning().get("still_ref_mp") or 1.0)
    enc = graph.get("170:151", {}).get("inputs", {})
    if mp >= 1.0 or "vae" not in enc:
        return graph
    g = copy.deepcopy(graph)
    for e in ("170:151", "170:149"):
        g[e]["inputs"].pop("vae", None)  # the encoder then only shows the pictures to the text model (384 px)
    for i, key in enumerate(("image1", "image2", "image3")):
        g[f"ref{i}s"] = {"class_type": "ImageScaleToTotalPixels", "inputs": {
            "image": enc[key], "upscale_method": "area", "megapixels": mp, "resolution_steps": 8}}
        g[f"ref{i}e"] = {"class_type": "VAEEncode", "inputs": {"pixels": [f"ref{i}s", 0], "vae": ["170:146", 0]}}
    for e, method, tag in (("170:151", "170:148", "p"), ("170:149", "170:147", "n")):
        prev = [e, 0]
        for i in range(3):  # same order as the encoder's own reference latents: Picture 1, 2, 3
            g[f"ref{i}{tag}"] = {"class_type": "ReferenceLatent", "inputs": {"conditioning": prev, "latent": [f"ref{i}e", 0]}}
            prev = [f"ref{i}{tag}", 0]
        g[method]["inputs"]["conditioning"] = prev
    return g


def _qwen_edit(src: Path, prompt: str, dest: Path, seed: int | None = None) -> Path:
    """One Qwen edit of a finished 16:9 still (the still is image1, 2 and 3)."""
    name = comfy_client.copy_to_comfy_input(src)
    graph = copy.deepcopy(_COMPOSE_TEMPLATE)
    for node in ("41", "83", "195"):
        graph[node]["inputs"]["image"] = name
    graph["170:151"]["inputs"]["prompt"] = prompt
    graph["170:149"]["inputs"]["prompt"] = _STILL_NEGATIVE
    graph["170:169"]["inputs"]["seed"] = seed if seed is not None else int(hashlib.sha256(
        graph["170:151"]["inputs"]["prompt"].encode("utf-8")).hexdigest()[:12], 16)
    graph["170:168"]["inputs"]["value"] = True
    graph["900"] = {"class_type": "LoadImage", "inputs": {"image": comfy_client.copy_to_comfy_input(_wide_canvas())}}
    graph["901"] = {"class_type": "FluxKontextImageScale", "inputs": {"image": ["900", 0]}}
    graph["170:156"]["inputs"]["pixels"] = ["901", 0]
    outputs = comfy_client.run_prompt_and_wait(_still_graph(graph), timeout=600, poll_interval=2)
    comfy_client.save_output_to(outputs, dest, media_keys=["images", "image"])
    return dest


def _foreground_people(img: Path, free: bool = True) -> dict | None:
    """_foreground_people_once, asked a second time on an empty card when gemma gave no answer. Ollama answers 500
    ("error loading model") when it cannot load next to a model still on the card -- 31 of 65 calls on 2026-10-19 --
    and an unanswered check counts as a pass: that let two-person pictures through."""
    seen = _foreground_people_once(img, free)
    if seen is None:
        with comfy_client.gpu_turn():
            comfy_client.free_vram(force=True)
            seen = _foreground_people_once(img, False)
        comfy_client.trace("check", 0.0, "gemma asked again: " + ("answered" if seen else "NO ANSWER"))
    return seen


def _foreground_people_once(img: Path, free: bool = True) -> dict | None:
    """What gemma sees in a still: {"people": close to the camera, "twice": same person twice, "eyes": both
    eyes of the main person visible (False = side profile / turned away)}; None when it gave no answer.
    People count read correctly on 6 of 6 test stills, the profile on 1 of 1 (2026-09-30)."""
    import base64

    import httpx

    from app.config import OLLAMA_MODEL, OLLAMA_URL
    try:
        # Qwen (19 GB) is still resident after the still job: loading gemma on top of it, then LTX, ran the PC
        # out of memory and took ComfyUI down (2026-09-30 22:31). Free ComfyUI first, as every other gemma
        # call during a render does.
        if free:
            comfy_client.free_vram()
        r = ollama_client.gemma_post(f"{OLLAMA_URL}/api/generate", timeout=240, json={
            "model": OLLAMA_MODEL, "stream": False, "think": False, "format": "json",
            # hand the card straight back to ComfyUI -- unless more pictures are checked right after (a batch)
            "keep_alive": 0 if free else "1m",
            "options": ollama_client._gpu_options({"temperature": 0}),
            "prompt": "Look at this photo. Answer JSON only: {\"foreground_people\": <number of people standing "
                      "close to the camera; ignore small blurred people far in the background>, "
                      "\"same_person_twice\": true|false, \"both_eyes_visible\": true|false (for the main "
                      "person: can you see BOTH of their eyes? false if the head is in side profile or turned "
                      "away), \"looking_into_camera\": true|false (true if the main person's eyes look straight "
                      "into the camera lens at the viewer; false if they look to the side, past the camera, or at "
                      "someone or something else), \"other_person_near\": true|false (true if ANY part of a "
                      "second person -- a shoulder, an arm, a back, the back or side of a head, a body seen from "
                      "behind -- is visible close to the camera or cut off by the left or right edge of the "
                      "photo, or a second person stands large in the middle distance; false if the only other "
                      "people are small and far away in the background), \"image_broken\": true|false (true if "
                      "the picture is corrupted or glitched: scrambled rectangular pixel blocks, stripes, heavy "
                      "digital noise or a face broken into pieces; false for a normal clean photo, even if the "
                      "background is blurred), \"head_turn\": \"frontal\"|\"three-quarter\"|\"profile\" (main "
                      "person; frontal = the face points straight at the camera, both cheeks equally visible; "
                      "three-quarter = clearly turned to one side, one cheek more visible; profile = side view), "
                      # asked here too, so a close-up cut from this still needs no gemma of its own (_face_center
                      # loaded gemma again between two video jobs, 2026-10-16)
                      "\"face_center_x\": <horizontal position of the CENTER of the main person's face, as a percent "
                      "of the image width from the LEFT edge, 0-100>, \"face_center_y\": <vertical position, percent "
                      "of the image height from the TOP, 0-100>}",
            "images": [base64.b64encode(img.read_bytes()).decode()]})
        data = json.loads(r.json().get("response", "{}"))
        try:
            face = (min(0.9, max(0.1, float(data["face_center_x"]) / 100)),
                    min(0.8, max(0.1, float(data["face_center_y"]) / 100)))
        except (KeyError, TypeError, ValueError):
            face = None
        return {"people": int(data.get("foreground_people")), "twice": bool(data.get("same_person_twice")),
                "eyes": bool(data.get("both_eyes_visible", True)),
                "camera": bool(data.get("looking_into_camera", False)),
                "near": bool(data.get("other_person_near", False)),
                "broken": bool(data.get("image_broken", False)),
                "turn": str(data.get("head_turn", "three-quarter")), "face": face}
    except Exception:  # noqa: BLE001 - no answer: keep the picture rather than fail the cut
        return None


def _face_file(img: Path) -> Path:
    return img.with_name(f"{img.stem}.face.json")


def _keep_face(img: Path, seen: dict | None) -> None:
    """Remember where the face is in a finished still (read by _face_center)."""
    if seen and seen.get("face"):
        try:
            _face_file(img).write_text(json.dumps({"x": seen["face"][0], "y": seen["face"][1]}), encoding="utf-8")
        except OSError:
            pass


def _measure_face(img: Path):
    try:
        result = subprocess.run([str(COMFYUI_PYTHON), "-I", str(Path(__file__).with_name("gaze_worker.py")),
                                 "--center", str(img)], capture_output=True, text=True, check=True, timeout=30,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        center = json.loads(result.stdout)
        if center and all(0 < value < 1 for value in center):
            target = _face_file(img)
            tmp = target.with_name(f"{target.name}.{uuid4().hex}.tmp")
            try:
                tmp.write_text(json.dumps({"x": center[0], "y": center[1], "measured": True}), encoding="utf-8")
                tmp.replace(target)
            finally:
                tmp.unlink(missing_ok=True)
            return tuple(center)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None


def _copy_still(src: Path, dest: Path) -> None:
    """Copy a still with its face position, check result and facing side, if known."""
    files = [(side(src), side(dest)) for side in (_face_file, _verdict_file, _side_file)]
    # A regenerated picture may reuse an old filename. Its unknown gaze/face count
    # must not inherit the previous image's approval. Preserve metadata for exact copies.
    if any(not source.exists() and target.exists() for source, target in files):
        if not dest.is_file() or src.read_bytes() != dest.read_bytes():
            for source, target in files:
                if not source.exists():
                    target.unlink(missing_ok=True)
    for source, target in files + [(src, dest)]:
        if source != src and not source.is_file():
            continue
        temp = target.with_name(f"{target.name}.{uuid4().hex}.tmp")
        try:
            shutil.copyfile(source, temp)
            temp.replace(target)
        finally:
            temp.unlink(missing_ok=True)


# What gemma saw in a single-person still, kept next to it (2026-10-22, test S17): a still showing role B twice reached
# LTX through a path that never looked at it (a wide shot derived from an unchecked medium picture, then shared), and
# every later run with that person and place reused it. Every single-person still is now checked once before LTX.
def _verdict_file(img: Path) -> Path:
    return img.with_name(f"{img.stem}.seen.json")


def _keep_verdict(img: Path, seen: dict | None) -> None:
    if seen:
        try:
            _verdict_file(img).write_text(json.dumps({"alone": seen["people"] == 1 and not seen["twice"],
                                                      "people": seen["people"], "twice": seen["twice"]}), encoding="utf-8")
        except OSError:
            pass


def _still_alone(img: Path) -> bool | None:
    """Exactly one person, once? From the kept check result; gemma once for a still never checked. None = unknown."""
    try:
        return bool(json.loads(_verdict_file(img).read_text(encoding="utf-8"))["alone"])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    # Project copies and shared PNGs often have identical pixels but only the
    # first file retained the verdict. Only consult byte-matched positive checks.
    evidence = None
    try:
        digest = hashlib.sha256(img.read_bytes()).hexdigest()
        evidence = _SHARED_STILLS / "_single_checks_v1" / (digest + ".json")
        result = json.loads(evidence.read_text(encoding="utf-8"))
        if result == {"sha256": digest, "single": True}:
            _keep_verdict(img, {"people": 1, "twice": False})
            return True
    except (OSError, ValueError, TypeError):
        pass
    try:
        seen = _foreground_people(img)
    except Exception:  # noqa: BLE001
        seen = None
    _keep_verdict(img, seen)
    if (evidence is not None and seen and seen["people"] == 1 and not seen["twice"]
            and not seen.get("near") and not seen.get("broken")):
        try:
            if hashlib.sha256(img.read_bytes()).hexdigest() == digest:
                evidence.parent.mkdir(parents=True, exist_ok=True)
                tmp = evidence.with_name(f"{evidence.name}.{uuid4().hex}.tmp")
                try:
                    tmp.write_text(json.dumps({"sha256": digest, "single": True}), encoding="utf-8")
                    tmp.replace(evidence)
                finally:
                    tmp.unlink(missing_ok=True)
        except OSError:
            pass
    return (seen["people"] == 1 and not seen["twice"]) if seen else None


_STILL_TRIES = 4
_STILL_FULL_SCORE = 5


# finished still files are put in place / copied to the shared cache under this lock (two threads can make the
# same still at once: the ahead-of-time pass and a render)
_STILL_FILES = threading.RLock()


def _still_score(seen: dict | None, people: int) -> int:
    """How good a still is, 0-5 (-1 = broken picture), from what gemma saw in it."""
    if seen is None:
        return _STILL_FULL_SCORE  # could not be checked: as good as a pass
    # the 4-step Qwen sometimes returns a picture scrambled into pixel blocks (edge test 2026-10-01, 1 of 18);
    # gemma called it broken and 5 clean stills fine
    if seen["broken"]:
        return -1
    # 2026-10-01: Qwen often drew the speaker staring into the lens (user: "not just looking at the camera --
    # look where the situation says"); gemma judged 6 of 6 stills the way a person would. A stranger's back or
    # shoulder at the frame edge (single stills) became a face in the video (run 143 cut 6), so it counts as a
    # wrong people count. A straight-on single still made LTX talk into the lens for the whole cut (run 146 cuts
    # 6, 8) even when the eyes in the still looked aside.
    single = people == 1
    alone_ok = not single or not seen["near"]
    return ((2 if seen["people"] == people and not seen["twice"] and alone_ok else 0)
            + (1 if not single or seen["eyes"] else 0) + (0 if seen["camera"] else 1)
            + (1 if not single or seen["turn"] == "three-quarter" else 0))


# Drawn into a background PHOTO, Qwen kept the reference's straight-on face: karaoke run 154 had 4 of 6 stills
# looking into the lens after all 4 tries. Editing the finished still -- head and eyes only -- turns it away with
# the place and face kept. The angle matters: "25-35 degrees" made close-ups side profiles (0 of 6 usable), "only
# the eyes" kept them staring (0 of 6); "slightly, about 15 degrees ... almost from the front" gave 4 of 6 perfect
# and 5 of 6 three-quarter (karaoke/store close-ups + a medium, 2026-10-02).
_GAZE_FIX_PROMPT = (
    "Keep this exact photo: the same person with exactly the same face and identity, the same hair, clothes, "
    "place, framing and light. Change only the head and the eyes: the head turns slightly, about 15 degrees, "
    "toward the RIGHT side of the frame, so the face is still seen almost from the front with both eyes, the nose "
    "and the whole mouth clearly visible; the eyes look to the right, past the right edge of the picture, clearly "
    "away from the camera. Nobody else is added.")
_GAZE_FIX_TRIES = 2

# A single still with a stranger standing beside the person: in the rainy cafe of 20 s run 197 (2026-10-06) Qwen drew
# a second young man next to the speaker in all 3 drawings, the "least bad" one was used, and the cut showed two
# people looking into the lens. Removing the extra person from the best drawing is one picture job, and a new
# drawing in that place only drew another.
_ALONE_PROMPT = (
    "Keep this exact photo, but with only one person in it: {who}, the person who is largest and nearest to the "
    "camera. Remove every other person completely and fill the space where they were with the same background, so "
    "it looks as if nobody else was ever there. Keep that person's face, identity, hair, clothes, pose, position, "
    "the place, the framing and the light exactly the same. Nobody else is added.")


def _draw_checked(graph: dict, dest: Path, people: int) -> dict | None:
    """Run the still graph up to _STILL_TRIES times and keep the best picture: the right number of people,
    nobody twice, and (single shots) both eyes showing. Qwen sometimes draws the speaker twice, a stray figure
    behind them, or a full side profile (runs 133, 2026-09-30); wording alone did not stop it, so every new
    still is looked at. Stills are cached per person + place, so this is paid once."""
    seed = graph["170:169"]["inputs"]["seed"]
    best = None  # (score, path, seen)
    # the card is emptied at the video -> picture switch by comfy_client._run_locked (cudaErrorMemoryAllocation,
    # 2026-10-01): freeing here, before this thread had its turn, took the video model from a running render

    def consider(path: Path, seen: dict | None) -> int:
        nonlocal best
        score = _still_score(seen, people)
        if best is None or score > best[0]:
            if best:
                best[1].unlink(missing_ok=True)
            best = (score, path, seen)
        else:
            path.unlink(missing_ok=True)
        return score

    def check_all(paths: list[Path]) -> bool:
        """gemma looks at a batch; True as soon as one is perfect (the rest are dropped unchecked). The whole batch
        in one turn on the card, gemma loaded once (gemma_turn frees ComfyUI the first time)."""
        with comfy_client.gpu_turn():
            for i, p in enumerate(paths):
                if consider(p, _foreground_people(p, free=False)) >= _STILL_FULL_SCORE:
                    for rest in paths[i + 1:]:
                        rest.unlink(missing_ok=True)
                    return True
        return False

    # Drawn two at a time, then both checked: every gemma check pushes the 20 GB Qwen model off the card and the
    # next drawing loads it again (each Qwen job took ~45 s, most of it loading; 16 jobs for the 6 stills of a
    # new place = 16 minutes, 2026-10-02). Pairs halve the reloads.
    def gaze_only(b) -> bool:
        """Right person, right count, nobody else -- only the face points the wrong way."""
        s_ = b[2]
        return bool(people == 1 and s_ and b[0] >= 0 and s_["people"] == 1 and not s_["twice"] and not s_["near"]
                    and (s_["camera"] or s_["turn"] != "three-quarter"))

    # A still that is right except for where the face points gets its head and eyes turned (an edit of the same
    # picture) before any new drawing. In a place from a background photo nearly every drawing faced the lens and
    # every still took all 6 jobs (분식집 run, 2026-10-03: 5 min each); now 1 drawing + 2 edits when that happens.
    attempt, done, fix_round = 0, False, 0
    # The same still can be made by the ahead-of-time pass and by a render at once (run 169, 2026-10-03: both used
    # the same temp names and one renamed the other's file away -> "file not found"). Own names per call, and
    # whoever finishes second just finds the still there.
    tag = uuid4().hex[:6]
    for size in (1, 2, 1):
        if attempt >= _STILL_TRIES or done:
            break
        if dest.exists():  # made meanwhile by the other one
            if best:
                best[1].unlink(missing_ok=True)
            return
        batch = []
        for _ in range(size):
            graph["170:169"]["inputs"]["seed"] = (seed + attempt * 7919) % 2 ** 48
            outputs = comfy_client.run_prompt_and_wait(_still_graph(graph), timeout=600, poll_interval=2)
            tmp = dest.with_name(f"{dest.stem}_try{attempt}_{tag}.png")
            comfy_client.save_output_to(outputs, tmp, media_keys=["images", "image"])
            batch.append(tmp)
            attempt += 1
        done = check_all(batch)
        if not done and fix_round < 2 and gaze_only(best):
            # one edit, checked; a second only if needed (the 15-degree edit was right 4 of 6 times on its own)
            for k in range(_GAZE_FIX_TRIES):
                src = best[1]  # the best so far (the drawing, or a first edit that already improved it)
                fixed = dest.with_name(f"{dest.stem}_gaze{fix_round}{k}_{tag}.png")
                _qwen_edit(src, _GAZE_FIX_PROMPT, fixed, seed=(seed + 104729 * (k + 1 + 2 * fix_round)) % 2 ** 48)
                done = check_all([fixed])
                if done or not gaze_only(best):
                    break
            fix_round += 1
    if best[0] < 0:
        best[1].unlink(missing_ok=True)
        raise RuntimeError("인물 사진이 깨져서 나왔어요 (4번 다시 그려도 같음). 잠시 뒤 다시 만들어 주세요")
    with _STILL_FILES:
        if dest.exists():  # the other one finished first: keep that picture
            best[1].unlink(missing_ok=True)
            return None
        best[1].replace(dest)
        _keep_face(dest, best[2])
    return best[2]


user_busy = lambda: False  # noqa: E731 -- set by app/prefetch.py: the viewer used ✨ in the last few seconds


def _draw_many(items: list[dict], progress=None, note=None, cancelled=None) -> None:
    """Several new stills at once, model by model: every first drawing with the picture model loaded once, then all
    checked with gemma loaded once, then the head-and-eyes fixes together, and so on. One still at a time swapped the
    20 GB picture model out for gemma and back for every picture -- 45 s per drawing instead of ~27 s, and 12 min for
    the 6 stills of a new place (2026-10-06). Each item: graph, dest, people, finish(). Same rules as
    _draw_checked; a still that ends up broken is left undrawn (its cut draws it again on its own)."""
    def gaze_only(it) -> bool:
        b = it["best"]
        if not b or b[0] < 0 or it["people"] != 1:
            return False
        s_ = b[2]
        return bool(s_ and s_["people"] == 1 and not s_["twice"] and not s_["near"]
                    and (s_["camera"] or s_["turn"] != "three-quarter"))

    def extra_person(it) -> bool:
        b = it["best"]
        s_ = b[2] if b else None
        return bool(s_ and b[0] >= 0 and it["people"] == 1 and (s_["people"] > 1 or s_["twice"] or s_["near"]))

    def consider(it, path: Path, seen) -> None:
        score = _still_score(seen, it["people"])
        if it["best"] is None or score > it["best"][0]:
            if it["best"]:
                it["best"][1].unlink(missing_ok=True)
            it["best"] = (score, path, seen)
        else:
            path.unlink(missing_ok=True)
        it["done"] = it["best"][0] >= _STILL_FULL_SCORE

    def check(made: list) -> None:
        if not made:
            return
        # the picture model out once, gemma in once -- and all checks of the round in ONE turn on the card: one turn
        # each let a render's video jobs in between, and the video model and gemma swapped for every check (run 242)
        with comfy_client.gpu_turn():
            for it, path in made:
                consider(it, path, _foreground_people(path, free=False))

    for it in items:
        it.update(best=None, done=False, tries=0, fixes=0, alone=0, tag=uuid4().hex[:6],
                  seed0=it["graph"]["170:169"]["inputs"]["seed"])
    # Each round: every picture job of the round with the picture model loaded once (new drawings for wrong
    # pictures AND head-and-eyes fixes together), then all checks with gemma loaded once. Drawings and fixes used to
    # be separate rounds -> 6 picture jobs + 4 model swaps for 3 people in a new place (8 min, 2026-10-06). At most
    # 3 rounds; a picture that is only off in where it looks is kept after 2 fixes instead of drawing again.
    # the viewer is pressing ✨ right now: each clean-up made the 20 GB picture model leave the card and come back
    # (+15-20 s per picture; beach run 191: pictures 5 min instead of 2, clean-ups 118 s instead of 15). Let the
    # clean-ups go first while they keep coming, then draw. Checked before EVERY picture job: checking only at the
    # start of a round still let 5 pictures of one round and 4 clean-ups take turns (30 s run 194: 229 s of ✨).
    waited = [0.0]

    def let_user_go() -> None:
        # also wait while something else holds the GPU: a picture job queued behind a ✨ clean-up went in the moment
        # it ended, and the viewer's next ✨ then waited for that whole picture
        t0 = time.time()
        while (user_busy() or comfy_client._comfy_lock.locked()) and waited[0] + time.time() - t0 < 240:
            time.sleep(1)
        waited[0] += time.time() - t0

    stop = False  # the run moved on (another place / person picked): leave the rest undrawn
    # 4 rounds (was 3) and 2 "remove the other person" edits (was 1): a single still with a second person in it was kept
    # as "the best there was" and LTX then showed two people for the whole cut (run 276 cuts 4/8, 2026-10-19). Only a
    # still that is still wrong pays for the extra round.
    for _round in range(4):
        if cancelled and cancelled():
            stop = True
            break
        work = []
        for it in items:
            if it["done"] or it["dest"].exists():
                continue
            if it["best"] is not None and gaze_only(it):
                if it["fixes"] < 2:
                    work.append(("fix", it))
            elif it["best"] is not None and extra_person(it) and it["alone"] < 2:
                work.append(("alone", it))
            elif it["tries"] < _STILL_TRIES:
                work.append(("draw", it))
        if not work:
            break
        made = []
        for k, (kind, it) in enumerate(work):
            let_user_go()
            if cancelled and cancelled():
                stop = True
                break
            if note:  # what this picture job is, for the "만드는 중" bar (5 min of "준비 중" looked stuck)
                done_n = sum(1 for x in items if x["done"])
                what = {"draw": "그리는 중", "fix": "시선 다듬는 중", "alone": "옆 사람 지우는 중"}[kind]
                note(f"인물 사진 그리는 중 ({done_n}/{len(items)}장 완성) · {_round + 1}번째 {what} {k + 1}/{len(work)}")
            if kind == "draw":
                g = it["graph"]
                g["170:169"]["inputs"]["seed"] = (it["seed0"] + it["tries"] * 7919) % 2 ** 48
                outputs = comfy_client.run_prompt_and_wait(_still_graph(g), timeout=600, poll_interval=2)
                tmp = it["dest"].with_name(f"{it['dest'].stem}_try{it['tries']}_{it['tag']}.png")
                comfy_client.save_output_to(outputs, tmp, media_keys=["images", "image"])
                it["tries"] += 1
            elif kind == "alone":
                tmp = it["dest"].with_name(f"{it['dest'].stem}_alone_{it['tag']}.png")
                _qwen_edit(it["best"][1], _ALONE_PROMPT.format(who=it.get("who") or "the main person"), tmp,
                           seed=(it["seed0"] + 15485863) % 2 ** 48)
                it["alone"] += 1
            else:
                tmp = it["dest"].with_name(f"{it['dest'].stem}_gaze{it['fixes']}_{it['tag']}.png")
                _qwen_edit(it["best"][1], _GAZE_FIX_PROMPT, tmp,
                           seed=(it["seed0"] + 104729 * (it["fixes"] + 1)) % 2 ** 48)
                it["fixes"] += 1
            made.append((it, tmp))
        if stop:
            for _it, tmp in made:
                tmp.unlink(missing_ok=True)
            break
        check(made)
        if progress:
            progress(sum(1 for it in items if it["done"]), len(items))
    for it in items:
        b = it["best"]
        if not b:
            continue
        if b[0] < 0 or (stop and not it["done"]):  # stopped early: keep only pictures that passed the checks
            b[1].unlink(missing_ok=True)
            continue
        with _STILL_FILES:
            if it["dest"].exists():
                b[1].unlink(missing_ok=True)
            else:
                b[1].replace(it["dest"])
                _keep_face(it["dest"], b[2])
                _keep_verdict(it["dest"], b[2])
        it["finish"](b[2])


def _shows_full_body(img: Path) -> bool:
    """Did the zoom-out work? Asked concretely -- are the feet visible, is anyone duplicated. Asking gemma
    for the shot size answered "medium" for every picture, wide ones included; these two questions sorted
    all 8 test stills correctly on 2026-09-22."""
    import base64

    import httpx

    from app.config import OLLAMA_MODEL, OLLAMA_URL
    try:
        r = ollama_client.gemma_post(f"{OLLAMA_URL}/api/generate", timeout=180, json={
            "model": OLLAMA_MODEL, "stream": False, "think": False, "format": "json",
            "keep_alive": 0,  # hand the card straight back to ComfyUI
            "options": ollama_client._gpu_options({}),
            "prompt": "Look at this photo. Answer JSON only: "
                      '{"feet_visible": true|false (can you see the shoes/feet of the main person or people '
                      'standing on the floor?), "duplicate": true|false (does the same person appear twice?)}',
            "images": [base64.b64encode(img.read_bytes()).decode()]})
        data = json.loads(r.json().get("response", "{}"))
        return bool(data.get("feet_visible")) and not data.get("duplicate")
    except Exception:  # noqa: BLE001 - no answer: keep the picture rather than fail the cut
        return True


def _zoom_out(base: Path, dest: Path, setting: str, people: int) -> None:
    """A wide shot made by pulling the camera back from a closer still.

    Drawing a wide shot straight from face photos never worked: Qwen keeps the people as large as in
    their reference photos, so "wide establishing shot" came back chest-up (cuts 1-2 of run 66). Editing
    the finished still with "zoom the camera far out" does give head-to-toe people in the room -- a
    two-shot in one step, one person in two steps (see _STEP_BACK_PROMPT), not every time. Each try is
    checked; if none passes, the closer still is used (a tighter shot beats a duplicated person)."""
    tmp = dest.with_name(f"_try_{dest.name}")
    step = dest.with_name(f"_step_{dest.name}")
    for _ in range(3 if people >= 2 else 2):
        src = _qwen_edit(base, _STEP_BACK_PROMPT, step) if people < 2 else base
        _qwen_edit(src, _zoom_prompt(setting, people), tmp)
        if _shows_full_body(tmp):
            tmp.replace(dest)
            step.unlink(missing_ok=True)
            return
    tmp.unlink(missing_ok=True)
    step.unlink(missing_ok=True)
    dest.write_bytes(base.read_bytes())


def _who_key(cast: dict) -> str:
    """Which person in which outfit a cached still shows. The close-up / wide / two-person stills were
    cached by role id only, so after a role was recast (or someone uploaded their own photo) those
    cuts kept showing the previous person (found 2026-09-22)."""
    look, own_hair = costume_for(cast)  # the outfit actually drawn (own hair: a new key, old pictures are not reused)
    # the person's photo too: the library portraits were redrawn as unretouched photos (2026-11-04) and a still made
    # from the old photo must not stand in for the new one
    ch = db.get_character(cast["character_id"]) if cast.get("character_id") else None
    photo = Path((ch or {}).get("image_path") or "").stem
    costume = hashlib.md5((look + ("|own-hair" if own_hair else "") + (f"|{photo}" if photo else ""))
                          .encode("utf-8")).hexdigest()[:6]
    return f"c{cast.get('character_id') or 0}{costume}"


_SHARED_STILLS = FOLLOW_DIR / "_stills"
# bump when a still prompt changes, so old shared stills are not reused. 2026-09-22b: face almost frontal --
# a head turned 45 degrees (run 86, role C) kept its mouth in profile and the lips barely moved in the video
# 2026-11-04-real1: unretouched-photo wording (still_prompt), with the redrawn places and portraits
_STILL_VERSION = "2026-11-04-dialogue3"
_BG_STILL_VERSION = "2026-11-05-location5"
_PLATE_EDGE_VERSION = "ambient-edge1"


def shared_still_key(cast: dict, project: dict, framing: str = "medium") -> str:
    return _shared_still(f"s{_who_key(cast)}_{_shot_key(framing, project)}", project).stem


def _remember_still(shared: Path) -> None:
    db.put_follow_still(shared.stem, rel(shared))


def _shared_still(key: str, project: dict) -> Path:
    """Where a still is kept for every run that has the same person, outfit, place and shot size.

    Stills were made per run: every viewer run of the preset spent ~2 minutes re-drawing the same
    two-person / close-up stills of the same default cast (2026-09-22, fast 10s run: 127s of 533s)."""
    _SHARED_STILLS.mkdir(parents=True, exist_ok=True)
    return _SHARED_STILLS / f"{key}_{_place_key(project)}.png"


def _place_key(project: dict) -> str:
    """Short hash of the place (setting text + background photo + still version). Per-run still files carry it
    too: they were named by person only, so after the place changed the wide / close-up / two-person cuts kept
    the old place's still (2026-09-30: subway run showed the cafe in cuts 1, 2 and 8)."""
    place = f"{project.get('setting') or ''}|{project.get('background_id') or 0}|{_STILL_VERSION}"
    if project.get("background_id"):
        place += f"|{_BG_STILL_VERSION}"  # only places from a photo changed: the cafe's stills stay valid
        if _still_mode() == "composite":
            place += f"|{_PLATE_EDGE_VERSION}"
            if _photo_finish_on():
                place += f"|{_PHOTO_FINISH_VERSION}"
        if project.get("mirror_actor"):
            place += "|mirror-actor"
    return hashlib.md5(place.encode('utf-8')).hexdigest()[:8]


def _derive_shots(project: dict) -> bool:
    """Always derive closeup and wide from the single medium still per person so the character's face,
    outfit, and lighting remain 100% consistent across every cut and framing, without redrawing stills."""
    return bool(project.get("use_still", 1)) and not project.get("match_reference")


def ensure_still(project: dict, cast: dict, framing: str = "medium", plan: list | None = None) -> Path:
    """One still per cast member and shot size, looking toward screen-right. Cuts that look left use
    a mirrored copy. The medium one is cached on the cast row (that is the card thumbnail); the other
    shot sizes are cached next to it by file name."""
    # Every shot size is cached by person + outfit + shot + place/still-version. The medium one used to be
    # trusted from cast.still_path alone: a run copied the preset's path and kept the preset's OLD picture
    # after the still wording changed (run 131 medium cuts, 2026-09-30).
    dest = _still_dest(project, cast, framing)
    if dest.exists():
        if framing == "medium" and cast.get("still_path") != rel(dest):
            db.update_follow_cast(cast["id"], still_path=rel(dest))
        return dest
    shared = _shared_still(f"s{_who_key(cast)}_{_shot_key(framing, project)}", project)
    if plan is None and not shared.exists():
        # A background worker must not own a still lock while yielding the GPU to a render
        # which needs the same still. Acquire the reentrant GPU turn first, then recheck the files.
        with comfy_client.gpu_turn("still"):
            return _ensure_still(project, cast, framing, None, dest)
    return _ensure_still(project, cast, framing, plan, dest)


_LOCKS_GUARD = threading.Lock()


# ---------------------------------------------------------------- 합성 모드 (still_mode "composite", 2026-10-16)
# The user: "draw the people once and put them into each place". Measured on run 242's people and places: a normal
# drawing ~30 s + a head/eye fix ~30 s + checks per person per place; the person cut out once (an edit that puts them
# on a green screen, keyed out) and then pasted into the place with ONE light-matching edit of one reference picture:
# 14 s per place. Drawing two pictures in one job was no help (25.6 s for one, 71.2 s for two). The first place of a
# person is still drawn and checked as before; every later place reuses that person (same face, outfit and pose).
_CUTOUT_VERSION = "dialogue3"  # cut the current costumed actor, not a pose from an older set
_SCREEN_PROMPT = (
    "Keep this exact photo of the same person: exactly the same face, identity, hair, clothes, pose, framing and "
    "size. Replace the whole background behind the person with a flat, even, pure {color} studio backdrop "
    "({hex}), no shadows on it, nothing else in the picture: remove every other person or part of one (an arm, a "
    "hand, a shoulder at the edge), and every table, chair, cup or other object.")
_BLEND_PROMPT = (
    "Keep this exact photo: the same person with exactly the same face, identity, hair, clothes, pose, position and "
    "size, and the same place. Make the person look naturally photographed in this place: match the light "
    "direction, color temperature, brightness and shadows of the room on the person and blend the edges. Nobody "
    "else is added.")
_GREENISH = re.compile(r"green|olive|khaki|mint|teal|lime|emerald|초록|녹색|연두|카키|민트", re.I)


def _still_mode() -> str:
    return str(_tuning().get("still_mode") or "draw")


def _qwen_edit1(src: Path, prompt: str, dest: Path, seed: int) -> Path:
    """A Qwen edit with the picture as the ONLY reference (half the time of _qwen_edit's three copies)."""
    graph = copy.deepcopy(_COMPOSE_TEMPLATE)
    graph["41"]["inputs"]["image"] = comfy_client.copy_to_comfy_input(src)
    for enc in ("170:151", "170:149"):
        graph[enc]["inputs"].pop("image2", None)
        graph[enc]["inputs"].pop("image3", None)
    graph["170:151"]["inputs"]["prompt"] = prompt
    graph["170:149"]["inputs"]["prompt"] = _STILL_NEGATIVE
    graph["170:169"]["inputs"]["seed"] = seed
    graph["170:168"]["inputs"]["value"] = True
    graph["900"] = {"class_type": "LoadImage", "inputs": {"image": comfy_client.copy_to_comfy_input(_wide_canvas())}}
    graph["901"] = {"class_type": "FluxKontextImageScale", "inputs": {"image": ["900", 0]}}
    graph["170:156"]["inputs"]["pixels"] = ["901", 0]
    outputs = comfy_client.run_prompt_and_wait(graph, timeout=600, poll_interval=2)
    comfy_client.save_output_to(outputs, dest, media_keys=["images", "image"])
    return dest


def _key_out(screen: Path, color: str) -> Image.Image | None:
    """The person from a green / blue screen picture, as RGBA; None when the keying does not look like one person."""
    from PIL import ImageChops, ImageMath
    r, g, b = Image.open(screen).convert("RGB").split()
    key, o1, o2 = (g, r, b) if color == "green" else (b, r, g)
    others = ImageChops.lighter(o1, o2)
    alpha = ImageMath.lambda_eval(lambda a: a["convert"](255 - (a["k"] - a["o"] - 40) * 4, "L"), k=key, o=others)
    alpha = alpha.filter(ImageFilter.MinFilter(3)).filter(ImageFilter.GaussianBlur(1.2))
    # a dull screen (Qwen drew grey-green, not #00FF00) keyed only part-way: the backdrop stayed ~20 % opaque and tinted
    # every place it was pasted into (14 of 36 cut-outs, 2026-10-31). Whatever the backdrop's level is goes to clear.
    w, h = alpha.size
    haze = sorted(alpha.crop((0, 0, w, max(1, h // 20))).getdata())[w * max(1, h // 20) // 2]  # median of the top band
    if haze > 8:
        floor = min(200, haze * 2)
        alpha = alpha.point(lambda v: 0 if v <= floor else min(255, (v - floor) * 255 // (255 - floor)))
    cover = sum(i * n for i, n in enumerate(alpha.histogram())) / (255 * alpha.width * alpha.height)
    if not 0.03 < cover < 0.8:
        return None  # the screen was not drawn (or the person vanished): draw this place normally
    key = ImageChops.darker(key, others.point(lambda v: min(255, v + 10)))  # no green / blue fringe on the edges
    bands = {"r": r, "g": g, "b": b}
    bands["g" if color == "green" else "b"] = key
    out = Image.merge("RGB", (bands["r"], bands["g"], bands["b"])).convert("RGBA")
    out.putalpha(alpha)
    return out


def _wears_glasses(character: dict | None) -> bool:
    return bool(re.search(r"\bglasses\b|안경", (character or {}).get("description") or "", re.I))


def _cutout_sources(cast: dict, project: dict):
    """The stills to cut this person out of, best first: the preset's own place (drawn and checked there), then the
    newest others -- each only if gemma sees exactly this one person in it. Test run 249: the newest still of role B
    was a picture with a stranger next to him, and every place made from it showed both."""
    who = _who_key(cast)
    found = sorted(_SHARED_STILLS.glob(f"s{who}_{_shot_key('medium')}_*.png"),
                   key=lambda p: p.stat().st_mtime, reverse=True)
    t = db.get_follow_project(project["template_id"]) if project.get("template_id") else None
    home = _shared_still(f"s{who}_{_shot_key('medium')}",
                         {**project, "background_id": None, "setting": (t or {}).get("setting") or DEFAULT_SETTING})
    if home in found:
        found.remove(home)
        found.insert(0, home)
    for src in found[:4]:
        with comfy_client.gpu_turn():  # not held while the caller makes the cut-out
            seen = _foreground_people(src, free=False)
        if seen and seen["people"] == 1 and not (seen["twice"] or seen["near"] or seen["broken"]):
            if seen.get("face") and not _face_file(src).exists():
                _keep_face(src, seen)
            yield src


def _cutout_alone(person: Image.Image, dest: Path) -> bool:
    """The cut-out on plain grey shows this one person and nobody else. One default actor (c41a8348) was cut out with
    the table and the arm of the person beside her: every place she was pasted into failed the stranger check ("near")
    and all 7 of her ⭐ places were drawn instead -- each a made-up room (2026-10-31)."""
    probe = dest.with_name(f"{dest.stem}_probe_{uuid4().hex[:6]}.png")
    canvas = Image.new("RGBA", person.size, (128, 128, 128, 255))
    canvas.alpha_composite(person)
    canvas.convert("RGB").save(probe)
    try:
        with comfy_client.gpu_turn():
            seen = _foreground_people(probe, free=False)
    finally:
        probe.unlink(missing_ok=True)
    return bool(seen and seen["people"] == 1 and not (seen["twice"] or seen["near"] or seen["broken"]))


def _cutout(cast: dict, project: dict) -> Path | None:
    """This person in this outfit, cut out once (from a medium still already drawn of them) and kept. A cut-out that
    is not this one person alone is not kept: the next still of them is tried (three at most)."""
    who = _who_key(cast)
    dest = _SHARED_STILLS / f"cut_{who}_{_CUTOUT_VERSION}.png"
    if dest.exists():
        return dest
    with comfy_client.gpu_turn("cutout"):
        if dest.exists():
            return dest
        template = db.get_follow_project(project["template_id"]) if project.get("template_id") else None
        ensure_still({**project, "background_id": None, "setting": (template or {}).get("setting") or DEFAULT_SETTING},
                     cast, "medium")
        return _make_cutout(cast, project, dest)


def _make_cutout(cast: dict, project: dict, dest: Path) -> Path | None:
    """See _cutout. The first still (the preset's own place: the outfit as the admin set it) gets a second seed before
    a later one is used -- a later still may be a drawing of another place with the jacket's colour shifted."""
    who = _who_key(cast)
    color = "blue" if _GREENISH.search(costume_for(cast)[0]) else "green"
    prompt = _SCREEN_PROMPT.format(color=color, hex="#00FF00" if color == "green" else "#0000FF")
    if _wears_glasses(db.get_character(cast["character_id"])):
        prompt += " Keep the prescription glasses, including both clear lenses and the thin frames."
    base = int(hashlib.sha256((who + (project.get("seed_salt") or "")).encode()).hexdigest()[:12], 16)
    tries = 0
    for n, src in enumerate(_cutout_sources(cast, project)):
        for k in range(2 if n == 0 else 1):
            if tries == 3:
                return None
            tries += 1
            screen = dest.with_name(f"{dest.stem}_screen.png")
            _qwen_edit1(src, prompt, screen, seed=(base + 7919 * k) % 2 ** 48)
            person = _key_out(screen, color)
            screen.unlink(missing_ok=True)
            if person is None or not _cutout_alone(person, dest):
                comfy_client.trace("still", 0.0, f"cut-out of {who} from {src.name} (seed {k}) not kept")
                continue
            candidate = dest.with_name(f"{dest.stem}_{uuid4().hex}.png")
            try:
                person.save(candidate)
                if _measure_face(candidate):
                    _copy_still(candidate, dest)
                    return dest
            finally:
                candidate.unlink(missing_ok=True)
                _face_file(candidate).unlink(missing_ok=True)
    return None  # no clean still of this person yet: this place is drawn normally (and checked)


def _cutout_ready(cast: dict) -> bool:
    """A cut-out of this person exists or can be made from a still already drawn."""
    who = _who_key(cast)
    return ((_SHARED_STILLS / f"cut_{who}_{_CUTOUT_VERSION}.png").exists()
            or any(_SHARED_STILLS.glob(f"s{who}_{_shot_key('medium')}_*.png")))


def _location_actor(project: dict, cast: dict, bg: dict) -> tuple[Path, Path]:
    """Relight the checked actor once in this room. Every camera angle and conversation uses that same face."""
    cut = _cutout(cast, project)
    if not cut:
        raise ValueError("인물 한 명만 있는 합성용 사진을 확보하지 못했어요.")
    root = (db.get_background(bg["parent_id"]) if bg.get("parent_id") else None) or bg
    key = hashlib.sha256(f"{cut.name}|{root['image_path']}|{_BG_STILL_VERSION}".encode()).hexdigest()[:24]
    dest = _SHARED_STILLS / f"lit_{key}.png"
    if dest.exists():
        return cut, dest
    with comfy_client.gpu_turn("relight"):
        if dest.exists():
            return cut, dest
        with Image.open(cut) as source, Image.open(MEDIA_DIR / root["image_path"]) as plate:
            actor = source.convert("RGBA")
            room = plate.convert("RGB").resize(actor.size, Image.LANCZOS)
        alpha = actor.getchannel("A")
        base = Image.composite(actor.convert("RGB"), room, alpha)
        temp = dest.with_name(f"{dest.stem}_{uuid4().hex}.png")
        edit = temp.with_suffix(".edit.png")
        try:
            base.save(temp)
            _qwen_edit1(temp, _BLEND_PROMPT, edit, int(key[:12], 16))
            with Image.open(edit) as result:
                # Transfer only broad changes in lighting. A generated eyelid, mouth or hairline must
                # never be painted over the actor. Limit the transfer at high-contrast silhouette edges.
                blur = ImageFilter.GaussianBlur(max(8, actor.width // 48))
                delta = ImageChops.subtract(result.convert("RGB").resize(actor.size).filter(blur),
                                            base.filter(blur), offset=128)
                delta = delta.point(lambda x: 128 + max(-32, min(32, round((x - 128) * .8))))
                lit = ImageChops.add(actor.convert("RGB"), delta, offset=-128)
            lit.putalpha(alpha)
            lit.save(temp)
            temp.replace(dest)
        finally:
            temp.unlink(missing_ok=True)
            edit.unlink(missing_ok=True)
    return cut, dest


# 사진처럼 마무리 (2026-12-06, user: "인물들이 조금 실사화가 덜 된 느낌" -> test C chosen). The pasted person was
# softer than the far background (sharpness face 74-133 vs place 197-684) and had a green / dark rim. Now: the rim
# takes the colour from inside the person, the place's light wraps a little round the edges, the colour moves 35 %
# toward the place, the place's camera grain is added, and the place behind goes soft like a phone portrait (more at
# the top / far). Test: ouputd/20261206_인물실사감_시험 (video: face 39->55, background 834->6). CPU only, about 1 s.
# "photo_finish": false in data/render_tuning.json brings back the old pictures (they keep their own cache names).
_PHOTO_FINISH_VERSION = "photo-c1"


def _photo_finish_on() -> bool:
    return bool(_tuning().get("photo_finish", True))


def _blur_rgb(im: Image.Image, sigma: float) -> Image.Image:
    return im.filter(ImageFilter.GaussianBlur(sigma))


def _fill_edges(fg: Image.Image, solid: Image.Image) -> Image.Image:
    """The colour of the solid inside of the person pushed out over the soft edge (pull-push), so the edge pixels
    carry hair / skin colour instead of what the keyed screen left there (the green rim of role B)."""
    from PIL import ImageMath
    m = solid
    for s in (2, 5, 12):
        den = m.filter(ImageFilter.GaussianBlur(s))
        num = ImageChops.multiply(fg, Image.merge("RGB", (m, m, m))).filter(ImageFilter.GaussianBlur(s))
        guess = Image.merge("RGB", [ImageMath.lambda_eval(
            lambda e: e["convert"](e["min"](e["float"](e["n"]) * 255 / e["max"](e["d"], 1), 255), "L"), n=n, d=den)
            for n in num.split()])
        reach = den.point(lambda v: 255 if v > 5 else 0)
        take = ImageChops.subtract(reach, m)  # reached by the blur and not yet filled
        fg = Image.composite(guess, fg, take)
        m = ImageChops.lighter(m, reach)
    return fg


def _noise_sigma(gray: Image.Image, mask: Image.Image) -> float:
    """Camera grain of a picture region: MAD of the 3x3-median residual (robust to edges)."""
    res = ImageChops.subtract(gray, gray.filter(ImageFilter.MedianFilter(3)), 1, 128)
    hist = res.histogram(mask)
    n = sum(hist)
    if not n:
        return 0.0

    def median(h):
        acc = 0
        for v, c in enumerate(h):
            acc += c
            if acc * 2 >= n:
                return v
        return 0
    mid = median(hist)
    dev = [0] * 256
    for v, c in enumerate(hist):
        dev[abs(v - mid)] += c
    return 1.4826 * median(dev)


def _add_grain(im: Image.Image, sigma: float) -> Image.Image:
    if sigma < .05:
        return im
    noise = Image.effect_noise(im.size, sigma)
    return ImageChops.add(im, Image.merge("RGB", (noise, noise, noise)), 1, -128)


def _photo_finish(layer: Image.Image, place: Image.Image) -> Image.Image:
    """The person layer (RGBA, frame size) put into the place like one photo. See _PHOTO_FINISH_VERSION."""
    w, h = place.size
    a = layer.getchannel("A")
    fg = layer.convert("RGB")
    solid = a.point(lambda v: 255 if v > 234 else 0)
    if not solid.getbbox():
        place.paste(fg, (0, 0), a)
        return place
    # a hair tighter edge, its colour from inside the person
    a2 = ImageChops.darker(a, a.filter(ImageFilter.MinFilter(3)).filter(ImageFilter.GaussianBlur(.8)))
    fg = _fill_edges(fg, solid)
    # colour 35 % toward the place's (chroma only, brightness kept: dark clothes came out grey with it)
    from PIL import ImageStat
    yp, yf = place.convert("YCbCr"), fg.convert("YCbCr")
    mp, mf = ImageStat.Stat(yp).mean, ImageStat.Stat(yf, solid).mean
    bands = list(yf.split())
    for i in (1, 2):
        k = round((mp[i] - mf[i]) * .35)
        bands[i] = bands[i].point(lambda v, k=k: max(0, min(255, v + k)))
    col = Image.merge("YCbCr", bands).convert("RGB")
    # the place behind out of focus: strong at the top (far), less toward the bottom (ground nearer the camera)
    s = w / 280
    far, near = _blur_rgb(place, s), _blur_rgb(place, s * .55)
    ramp = Image.new("L", (1, h))
    ramp.putdata([max(0, min(255, round((y / h - .55) / .45 * 255))) for y in range(h)])
    bg = Image.composite(near, far, ramp.resize((w, h)))
    # the place's light reaches round the edges of the person (light wrap)
    from PIL import ImageMath
    wrap = ImageMath.lambda_eval(
        lambda e: e["convert"](e["min"](e["float"](e["a"]) * (255 - e["b"]) * .7 / 255, 76), "L"),
        a=a2, b=a2.filter(ImageFilter.GaussianBlur(2.5)))
    col = Image.composite(_blur_rgb(bg, 8), col, wrap)
    col = col.filter(ImageFilter.UnsharpMask(radius=1.2, percent=45, threshold=0))
    # the same camera grain as the place
    small = a.point(lambda v: 255 if v > 2 else 0).resize((max(1, w // 4), max(1, h // 4)), Image.BOX)
    far_mask = small.point(lambda v: 255 if v else 0).filter(ImageFilter.MaxFilter(11)).resize((w, h))
    far_mask = far_mask.point(lambda v: 0 if v else 255)
    sp = _noise_sigma(place.convert("L"), far_mask if far_mask.getbbox() else None)
    sf = _noise_sigma(col.convert("L"), solid)
    col = _add_grain(col, max(0.0, sp * sp - sf * sf) ** .5)
    out = Image.composite(col, bg, a2)
    return _add_grain(out, 1.2)  # one light grain over the whole frame


def _composite_still(project: dict, cast: dict, dest: Path, *, wide: bool = False) -> bool:
    bg = db.get_background(project["background_id"]) if project.get("background_id") else None
    if not bg:
        return False
    cut, layer = _location_actor(project, cast, bg)
    with Image.open(layer) as src:
        person = src.convert("RGBA")
    face_x, face_y = _face_center(cut)
    side = _still_side(cut)
    facing = side or "right"
    if project.get("mirror_actor"):
        person = person.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        face_x = 1 - face_x
        facing = "left" if facing == "right" else "right"
    bounds = person.getchannel("A").getbbox()
    shift = round(person.width * ((.38 if facing == "right" else .62) - face_x))
    if bounds and (shift > 0 and bounds[0] > 0 or shift < 0 and bounds[2] < person.width):
        shift = max(-bounds[0], min(person.width - bounds[2], shift))
        placed = Image.new("RGBA", person.size)
        placed.alpha_composite(person, (shift, 0))
        person = placed
        face_x += shift / person.width
    with Image.open(MEDIA_DIR / bg["image_path"]) as source:
        place = source.convert("RGB").resize(person.size, Image.LANCZOS)
    x, y = 0, 0
    if wide:
        # Show more of the same plate. Anchor the bottom and any cropped shoulder at the frame edge.
        w, h = place.size
        bounds = person.getchannel("A").getbbox()
        size = max(1, round(w * .80)), max(1, round(h * .80))
        x = round((w - size[0]) * face_x)
        if bounds and bounds[0] == 0:
            x = 0
        elif bounds and bounds[2] == w:
            x = w - size[0]
        y = h - size[1]
        person = person.resize(size, Image.LANCZOS)
        face_x, face_y = (x + face_x * size[0]) / w, (y + face_y * size[1]) / h
    if _photo_finish_on():
        layer = Image.new("RGBA", place.size)
        layer.alpha_composite(person, (x, y))
        place = _photo_finish(layer, place)
    else:
        # Local reflected light on the *inside* of the silhouette. Do not feather alpha out
        # onto the plate or grade the whole face; the room relight already deals with skin.
        alpha = person.getchannel("A")
        inner = ImageChops.subtract(alpha, alpha.filter(ImageFilter.MinFilter(5)))
        local_light = place.crop((x, y, x + person.width, y + person.height)).filter(ImageFilter.GaussianBlur(5))
        person = Image.composite(local_light, person.convert("RGB"), inner.point(lambda v: round(v * .15)))
        place.paste(person, (x, y), alpha)
    with _STILL_FILES:
        place.save(dest)
        _keep_face(dest, {"face": [face_x, face_y]})
        # Only one checked cutout was pasted over the catalog's empty plate. For a custom
        # unverified plate, let the detector check the finished photo.
        if bg.get("recommended") or bg.get("source") == "angle":
            _keep_verdict(dest, {"people": 1, "twice": False})
        if side:
            _side_file(dest).write_text(json.dumps({"version": 2, "side": facing}), encoding="utf-8")
    return True


def gaze_preview(project,cut,cast,want):
    """A CPU-only composition using the selected costumed actor and the cut's actual plate."""
    import io
    from PIL import ImageOps
    p=_cut_project(project,cut)
    framing=cut.get("framing") or "medium"
    bg=db.get_background(p["background_id"]) if p.get("background_id") else None
    actor=_SHARED_STILLS/f"cut_{_who_key(cast)}_{_CUTOUT_VERSION}.png"
    def side(path):
        try: return json.loads(_side_file(path).read_text(encoding="utf-8")).get("side")
        except (OSError,ValueError): return None
    def output(img):
        b=io.BytesIO();img.convert("RGB").resize((640,360),Image.LANCZOS).save(b,format="JPEG",quality=86);return b.getvalue()
    if not bg:
        # Original-location mode actually mirrors its single-actor still in _prepare_cut.
        for src in (_still_dest(p,cast,framing),_shared_still(f"s{_who_key(cast)}_{_shot_key(framing,p)}",p),
                    _shared_still(f"s{_who_key(cast)}_medium",p)):
            if src.is_file() and side(src):
                with Image.open(src) as im: return output(ImageOps.mirror(im) if side(src)!=want else im)
        return None
    if not actor.is_file() or not side(actor): return None
    # Use the same cached, relit layer as the render when available, without starting the relight model.
    root=(db.get_background(bg["parent_id"]) if bg.get("parent_id") else None) or bg
    light=hashlib.sha256(f"{actor.name}|{root['image_path']}|{_BG_STILL_VERSION}".encode()).hexdigest()[:24]
    layer=_SHARED_STILLS/f"lit_{light}.png"
    with Image.open(layer if layer.is_file() else actor) as im: person=im.convert("RGBA").resize((640,360),Image.LANCZOS)
    with Image.open(MEDIA_DIR/bg["image_path"]) as im: plate=im.convert("RGB").resize(person.size,Image.LANCZOS)
    try:
        anchor=json.loads(_face_file(actor).read_text(encoding="utf-8"));fx,fy=anchor['x'],anchor['y']
    except (OSError,ValueError,KeyError): fx,fy=.5,.35
    if side(actor)!=want: person=ImageOps.mirror(person);fx=1-fx
    w,h=plate.size
    scale=.80 if framing=="wide" else 1.
    person=person.resize((round(w*scale),round(h*scale)),Image.LANCZOS)
    x=round(w*(.38 if want=="right" else .62)-person.width*fx);y=h-person.height
    if _photo_finish_on():  # the same soft place / edge finish as the render's still
        layer=Image.new("RGBA",plate.size);layer.paste(person,(x,y))  # clipped at the frame, alpha kept
        plate=_photo_finish(layer,plate)
    else: plate.paste(person,(x,y),person.getchannel("A"))
    fx=(x+person.width*fx)/w
    if framing=="closeup":
        cw,ch=int(w*.66),int(h*.66);x=max(0,min(w-cw,int(w*fx)-cw//2));y=max(0,min(h-ch,int(h*fy-ch*.42)))
        plate=plate.crop((x,y,x+cw,y+ch))
    return output(plate)


def _frame_single(medium: Path, dest: Path, framing: str) -> None:
    if framing != "closeup":
        _copy_still(medium, dest)
        return
    with Image.open(medium) as source:
        im = source.convert("RGB")
    w, h = im.size
    cw, ch = int(w * .66), int(h * .66)
    fx, fy = _face_center(medium)
    x0 = max(0, min(w - cw, int(w * fx) - cw // 2))
    y0 = max(0, min(h - ch, int(h * fy - ch * .42)))
    im.crop((x0, y0, x0 + cw, y0 + ch)).resize((w, h), Image.LANCZOS).save(dest, compress_level=2)
    _keep_face(dest, {"face": [(fx * w - x0) / cw, (fy * h - y0) / ch]})
    for sidecar in (_side_file, _verdict_file):
        if sidecar(medium).exists():
            shutil.copyfile(sidecar(medium), sidecar(dest))


def _ensure_still(project: dict, cast: dict, framing: str, plan: list | None, dest: Path) -> Path:
    if dest.exists():
        return dest
    character = db.get_character(cast["character_id"]) if cast.get("character_id") else None
    if not character:
        raise ValueError(f"'{cast['label']}' 인물 사진을 먼저 고르세요")
    shared = _shared_still(f"s{_who_key(cast)}_{_shot_key(framing, project)}", project)
    if shared.exists():
        _copy_still(shared, dest)
        if framing == "medium":
            db.update_follow_cast(cast["id"], still_path=rel(dest))
        return dest
    if framing != "medium" and _derive_shots(project) and plan is not None:
        return dest  # prewarm_stills derives it after the medium pictures are drawn
    if framing != "medium" and _derive_shots(project):
        # 2026-10-06 (user: "why is it drawing person pictures again, 1 cut took 10 min"): in a place the viewer picked,
        # every person was drawn 2-3 times (wide, medium, close-up), 1-4 min each. Now only the medium picture is
        # drawn; the close-up is cut from it and wide cuts use it as it is. Twins came almost only from wide drawings.
        medium = ensure_still(project, cast, "medium")
        alone = _still_alone(medium)
        if _wide_room_shot(framing, project):
            if not _composite_still(project, cast, dest, wide=True):
                raise ValueError("넓은 구도에 사용할 장소 사진을 찾을 수 없어요.")
        else:
            with _STILL_FILES:
                _frame_single(medium, dest, framing)
        with _STILL_FILES:
            if alone is not False:  # a wrong medium picture is never shared through its derived shots (test S17)
                _copy_still(dest, shared)
        if alone is not False:
            _remember_still(shared)
        return dest
    if framing == "medium" and _still_mode() == "composite" and project.get("background_id"):
        if plan is not None and not _cutout_ready(cast) and any(it.get("who_key") == _who_key(cast) for it in plan):
            # this person's first place is in the same pass: put them into this place after it is drawn
            plan.append({"later": lambda: ensure_still(project, cast, framing)})
            return dest
        if _composite_still(project, cast, dest):
            with _STILL_FILES:
                _copy_still(dest, shared)
            _remember_still(shared)
            db.update_follow_cast(cast["id"], still_path=rel(dest))
            return dest

        raise ValueError("이 인물의 합성용 사진을 준비하지 못했어요. 같은 장소로 다시 만들어 주세요.")

    graph = copy.deepcopy(_COMPOSE_TEMPLATE)
    char_img = comfy_client.copy_to_comfy_input(face_tile(character))
    bg = db.get_background(project["background_id"]) if project.get("background_id") else None
    bg_img = comfy_client.copy_to_comfy_input(_bg_view(bg, cast, framing)) if bg else char_img
    graph["41"]["inputs"]["image"] = char_img
    graph["83"]["inputs"]["image"] = bg_img
    # with a background photo the face used to be in image1 only (photo in 2 and 3): faces came out slimmer, younger and
    # smoother (beach run 174, 2026-10-05). The face in image3 too kept acne, face width and jaw in 4 of 4 tests.
    # ...but in a WIDE (knee-up) still the second face reference drew the person twice (run 184 cut 1: 4 of 4; test
    # 2026-10-06: 2 of 3 with the face, 0 of 3 with the place in image3) -- wide keeps the place there.
    wide_bg = bool(bg) and framing == "wide"
    graph["195"]["inputs"]["image"] = bg_img if wide_bg else char_img
    look, own_hair = costume_for(cast)
    graph["170:151"]["inputs"]["prompt"] = still_prompt(character, look, project.get("setting", ""), framing,
                                                       "image2" if bg else None, face_in_image3=not wide_bg,
                                                       own_hair=own_hair)
    graph["170:149"]["inputs"]["prompt"] = _STILL_NEGATIVE
    # seed_salt: app/precompose.py tries other seeds when every try of a person in a place failed the checks (the
    # seeds are fixed per person, so drawing again gave the same pictures -- 예린 as role C in the cafe, 2026-10-22)
    char_seed_key = (f"still_char_{character.get('id')}_{Path(character.get('image_path') or '').stem}"
                     f"{project.get('seed_salt') or ''}")
    graph["170:169"]["inputs"]["seed"] = int(hashlib.sha256(char_seed_key.encode("utf-8")).hexdigest()[:12], 16)
    graph["170:168"]["inputs"]["value"] = True  # 4-step Lightning
    # The sampled latent normally takes image1's shape, so a portrait face photo gave a portrait still
    # and LTX's 16:9 center crop cut the head off. Sample on a blank 16:9 canvas instead (denoise is 1,
    # only its size matters); the face photo is still the identity reference.
    graph["900"] = {"class_type": "LoadImage", "inputs": {"image": comfy_client.copy_to_comfy_input(_wide_canvas())}}
    graph["901"] = {"class_type": "FluxKontextImageScale", "inputs": {"image": ["900", 0]}}
    graph["170:156"]["inputs"]["pixels"] = ["901", 0]
    def finish(best_seen: dict | None = None) -> None:
        _keep_verdict(dest, best_seen)  # the gate before LTX (_source_frame) reads it instead of asking gemma again
        if framing == "medium":
            _measure_face(dest)
        if framing == "wide" and best_seen and (best_seen["people"] != 1 or best_seen["twice"] or best_seen["near"]):
            # no wide picture with just this one person after every try: a closer shot beats a twin (run 184 cut 1)
            medium = ensure_still(project, cast, "medium")
            with _STILL_FILES:
                _copy_still(medium, dest)
        wrong = (framing != "wide" and best_seen is not None
                 and (best_seen["people"] != 1 or best_seen["twice"] or best_seen["near"]))
        if not wrong:
            # a picture that still shows somebody else is used for this run only, never shared: run 276's two-person
            # picture of role A in the cafe was shared and came back in every later run with that person
            with _STILL_FILES:
                _copy_still(dest, shared)
            _remember_still(shared)
        if framing == "medium":
            db.update_follow_cast(cast["id"], still_path=rel(dest))

    if plan is not None and not _pin_end_wide(framing):
        plan.append({"graph": graph, "dest": dest, "people": 1, "finish": finish,  # drawn by _draw_many
                     "who": _who(character), "who_key": _who_key(cast) if framing == "medium" else None})
        return dest
    if _pin_end_wide(framing):
        outputs = comfy_client.run_prompt_and_wait(_still_graph(graph), timeout=600, poll_interval=2)
        base = dest.with_name(f"{dest.stem}_base.png")
        comfy_client.save_output_to(outputs, base, media_keys=["images", "image"])
        _zoom_out(base, dest, project.get("setting", ""), people=1)
        finish()
    else:
        finish(_draw_checked(graph, dest, people=1))
    return dest


def photo_as_frame(character: dict) -> Path:
    """The character photo itself, padded to 16:9, as LTX's first frame.

    Skips the Qwen still entirely ("LTX로 바로"): no cafe background, no costume, no gaze setup --
    the video starts from the photo as it is. Faster the first time, less faithful to the scene."""
    faces = FOLLOW_DIR / "faces"
    faces.mkdir(parents=True, exist_ok=True)
    dest = faces / f"frame{character['id']}_{Path(character['image_path']).stem}_crop.png"
    if dest.exists():
        return dest
    im = Image.open(MEDIA_DIR / character["image_path"]).convert("RGB")
    w, h = im.size
    # Cropped to 16:9 around the head and shoulders. It used to be padded with a blurred, stretched copy
    # of the photo; LTX drew people into those blurry side margins (2 of 8 cuts, 2026-09-30). The crop is
    # centred at 42% of the height: the mouth stays in frame for all 11 library photos.
    if w / h < 16 / 9:
        th = round(w * 9 / 16)
        y0 = int(min(max(0, 0.42 * h - th / 2), h - th))
        im = im.crop((0, y0, w, y0 + th))
    else:
        tw = round(h * 16 / 9)
        x0 = (w - tw) // 2
        im = im.crop((x0, 0, x0 + tw, h))
    im.save(dest)
    return dest


def _pair_look(n: int, cast: dict) -> str:
    look, own_hair = costume_for(cast)
    glasses = " Keep their prescription eyeglasses." if _wears_glasses(db.get_character(cast["character_id"])) else ""
    if own_hair:
        return f"Person {n} keeps their own hair from their photo; outfit: {look or 'casual clothes'}." + glasses
    return f"Person {n} hair and outfit: {look or 'casual clothes'}." + glasses


def _pair_key(left: dict, right: dict, framing: str) -> str:
    return _pair_shot_key(_who_key(left), _who_key(right), framing)


def _pair_shot_key(left: str, right: str, framing: str) -> str:
    return f"dialogue3_{left}_{right}_{_shot_key(framing)}"


def _pair_reference(project: dict, cast: dict, character: dict) -> Path:
    if not project.get("template_id"):
        return face_tile(character)
    # The portrait's library hair can differ from the role's haircut. Use the very actor and wardrobe
    # seen in the reverse single, with enough of the shoulders and neckline to identify that costume.
    medium = ensure_still({**project, "background_id": None}, cast, "medium")
    dest = medium.with_name(f"{medium.stem}_wardrobe.png")
    if not dest.exists():
        with Image.open(medium) as src:
            fx, _ = _face_center(medium)
            width = min(src.width, round(src.height * .95))
            x = max(0, min(src.width - width, round(src.width * fx - width / 2)))
            actor = src.crop((x, 0, x + width, src.height))
        tmp = dest.with_name(f"{dest.stem}_{uuid4().hex}.png")
        try:
            actor.save(tmp)
            tmp.replace(dest)
        finally:
            tmp.unlink(missing_ok=True)
    return dest


def _reference_wide(cut: dict, base: Path, sequence: list[dict]) -> Path:
    # A reverse line in the same continuous master shot needs the same floor, actor positions and lens.
    master = cut
    for previous in reversed([c for c in sequence if c["position"] < cut["position"]]):
        if (previous["people"] != 2 or previous["framing"] != "wide" or
                {previous["cast_id"], previous["cast_id2"]} != {cut["cast_id"], cut["cast_id2"]} or
                previous["background_id"] != cut["background_id"] or previous["camera"] != cut["camera"]):
            break
        master = previous
    ref = MEDIA_DIR / (master.get("ref_clip_path") or "")
    if not ref.is_file():
        return base
    key = hashlib.sha256(f"master1|{_file_digest(ref)}|{_file_digest(base)}".encode()).hexdigest()[:24]
    dest = _SHARED_STILLS / f"master_{key}.png"
    if dest.exists():
        return dest
    with comfy_client.gpu_turn("coverage"):
        if dest.exists():
            return dest
        tmp = dest.with_name(f"{dest.stem}_{uuid4().hex}.png")
        try:
            keep = False
            try:
                refs = follow_direction.frames(ref, 0, master["end_sec"] - master["start_sec"])
                instruction = follow_direction.wide_layout(refs[0], base) if refs else ""
                if instruction:
                    _qwen_edit1(base, "将镜头向后拉远。 " + instruction + " Keep the two foreground actors in this photograph "
                                "on their respective sides, in the same wardrobe and eyeline. Show their hands, hips and legs "
                                "in proportion, with more of this same room around them.", tmp, int(key[:12], 16))
                    keep = follow_direction.better_wide(refs[0], base, tmp)
            except Exception as exc:
                # The existing two-shot is already checked. Both sides of the exchange must use the same decision.
                comfy_client.trace("coverage", 0, f"cut {cut['id']}: optional wider frame failed ({type(exc).__name__})")
            if not keep:
                shutil.copyfile(base, tmp)
            tmp.replace(dest)
            comfy_client.trace("coverage", 0, f"cut {cut['id']}: {'widened to match original' if keep else 'kept master'}")
        finally:
            tmp.unlink(missing_ok=True)
    return dest


def _pair_on_location(project: dict, left: dict, right: dict, framing: str, dest: Path) -> None:
    """Seat the two known actors on one unmirrored plate. Only their pixels receive the light edit."""
    bg = db.get_background(project["background_id"])
    with Image.open(MEDIA_DIR / bg["image_path"]) as src:
        room = src.convert("RGB").resize((1344, 756), Image.LANCZOS)
    w, h = room.size
    actors = Image.new("RGBA", room.size)
    for member, fx, want in ((left, .28, "right"), (right, .72, "left")):
        cutout, layer = _location_actor(project, member, bg)
        with Image.open(layer) as src:
            person = src.convert("RGBA")
        face_x, _ = _face_center(cutout)
        if (_still_side(cutout) or "right") != want:
            person = person.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
            face_x = 1 - face_x
        height = round(h * (.86 if framing == "wide" else 1.07))
        person = person.resize((round(person.width * height / person.height), height), Image.LANCZOS)
        actors.alpha_composite(person, (round(w * fx - person.width * face_x), h - height))
    tmp = dest.with_name(f"{dest.stem}_{uuid4().hex}.png")
    try:
        room.paste(actors, mask=actors.getchannel("A"))
        room.save(tmp)
        tmp.replace(dest)
    finally:
        tmp.unlink(missing_ok=True)


def ensure_pair_still(project: dict, cast_a: dict, cast_b: dict, framing: str = "medium",
                      plan: list | None = None, look: str = "right", *,
                      fixed_sides_dir: Path | None = None) -> Path:
    """One still holding BOTH people, for cuts whose original frame shows two. Cached per pair.
    fixed_sides_dir (두 화자 10초 테스트): drawn into that folder with both faces turned toward the camera, cast_a on
    screen left and cast_b on screen right, and kept apart from the pair stills of the 따라하기 runs."""
    pdir = fixed_sides_dir if fixed_sides_dir is not None else project_dir(project["id"])
    if look == "left":
        cast_a, cast_b = cast_b, cast_a
    key = _pair_key(cast_a, cast_b, framing)
    if fixed_sides_dir is not None:
        key = "left_right_v1_" + key
    dest = pdir / f"still_{key}_{_place_key(project)}.png"
    if dest.exists() or (plan and any(it.get("dest") == dest for it in plan)):
        return dest
    ch_a = db.get_character(cast_a["character_id"]) if cast_a.get("character_id") else None
    ch_b = db.get_character(cast_b["character_id"]) if cast_b.get("character_id") else None
    if not (ch_a and ch_b):
        raise ValueError("두 사람 모두 인물 사진이 필요합니다")
    shared = _shared_still(key, project)
    if shared.exists():
        _copy_still(shared, dest)
        return dest

    def finish(best_seen: dict | None = None) -> None:
        seen = best_seen or _foreground_people(dest)
        if not seen or seen["people"] != 2 or seen["twice"] or seen.get("broken"):
            dest.unlink(missing_ok=True)
            raise ValueError("서로 다른 두 배우가 한 장면에 나오는지 확인하지 못했어요.")
        _keep_verdict(dest, seen)
        with _STILL_FILES:
            _copy_still(dest, shared)
        _remember_still(shared)

    if project.get("background_id") and _still_mode() == "composite" and fixed_sides_dir is None:
        _pair_on_location(project, cast_a, cast_b, framing, dest)
        finish({"people": 2, "twice": False})
        return dest

    graph = copy.deepcopy(_COMPOSE_TEMPLATE)
    graph["41"]["inputs"]["image"] = comfy_client.copy_to_comfy_input(_pair_reference(project, cast_a, ch_a))
    graph["83"]["inputs"]["image"] = comfy_client.copy_to_comfy_input(_pair_reference(project, cast_b, ch_b))
    bg = db.get_background(project["background_id"]) if project.get("background_id") else None
    graph["195"]["inputs"]["image"] = comfy_client.copy_to_comfy_input(
        MEDIA_DIR / bg["image_path"]) if bg else graph["83"]["inputs"]["image"]
    shot = FRAMINGS.get(framing, FRAMINGS["medium"])[2]
    graph["170:151"]["inputs"]["prompt"] = (
        f"Put the person from image1 and the person from image2 together into one candid photograph, "
        f"set in {project.get('setting') or DEFAULT_SETTING}. {shot.capitalize()}, 16:9 frame, the two "
        # run 86's wording (the user's reference): a real two-shot, the pair turned to each other
        f"standing a conversational distance apart. Image1 is the actor on the LEFT, looking RIGHT at image2's eyes. "
        f"Image2 is the actor on the RIGHT looking LEFT at image1's eyes. Their shoulders angle toward one another, "
        f"both mouths visible obliquely. The camera observes across their conversation axis. " + _bg_sentence("image3" if bg else None)
        + "\n\n"
        f"Match the exact hair length at the jaw and collar, jacket fabric, neckline and shoulder seams in each "
        f"actor's own reference. Keep each face exactly as in its own reference photo -- same face shape, eyes, nose, "
        f"lips, skin and age -- and keep the two faces clearly distinct. "
        + " ".join(_pair_look(n, c) for n, c in ((1, cast_a), (2, cast_b)))
        + " Same practical light and soft contact shadows on both people, unretouched skin, slight asymmetry of posture, "
        "the place identifiable behind them. A photographed moment between lines.")
    if fixed_sides_dir is not None:
        graph["170:151"]["inputs"]["prompt"] += (
            " Exactly two people in the entire image. The person from image1 stays on screen left and "
            "the person from image2 on screen right. Frame both from the chest up at equal size, both "
            "faces turned slightly toward camera so both mouths are fully visible and unobstructed.")
    graph["170:149"]["inputs"]["prompt"] = _STILL_NEGATIVE.replace("second person, ", "").replace("two people, ", "")
    graph["170:169"]["inputs"]["seed"] = int(hashlib.sha256(
        (graph["170:151"]["inputs"]["prompt"] + (project.get("seed_salt") or "")).encode("utf-8")).hexdigest()[:12], 16)
    graph["170:168"]["inputs"]["value"] = True
    graph["900"] = {"class_type": "LoadImage", "inputs": {"image": comfy_client.copy_to_comfy_input(_wide_canvas())}}
    graph["901"] = {"class_type": "FluxKontextImageScale", "inputs": {"image": ["900", 0]}}
    graph["170:156"]["inputs"]["pixels"] = ["901", 0]
    if plan is not None and not _pin_end_wide(framing):
        plan.append({"graph": graph, "dest": dest, "people": 2, "finish": finish})  # drawn by _draw_many
        return dest
    seen = None
    if _pin_end_wide(framing):
        outputs = comfy_client.run_prompt_and_wait(_still_graph(graph), timeout=600, poll_interval=2)
        base = dest.with_name(f"{dest.stem}_base.png")
        comfy_client.save_output_to(outputs, base, media_keys=["images", "image"])
        _zoom_out(base, dest, project.get("setting", ""), people=2)
    else:
        seen = _draw_checked(graph, dest, people=2)
    finish(seen)
    return dest


def _clean_gesture(text: str) -> str:
    """Keep the real acting, drop the invented part: "...leans forward while holding the microphone" ->
    "...leans forward". The vision model adds props that are not in the cafe and sometimes says the person
    looks into the lens, and whatever stays in the text gets drawn."""
    parts = []
    for part in text.split(","):
        kept = [seg.strip() for seg in re.split(r"\s+while\s+", part) if seg.strip() and not _GESTURE_JUNK.search(seg)]
        if kept:
            parts.append(" while ".join(kept))
    return ", ".join(parts).strip(" ,")


def _side_file(img: Path) -> Path:
    return img.with_name(f"{img.stem}.side.json")


_RUN_STILL = re.compile(r"^still_cast\d+_(?P<who>c\w+?)_(?P<shot>medium|wideknee|wide|closeup)_(?P<place>[0-9a-f]{8})$")


def _still_side(still: Path) -> str | None:
    """The side of the picture the person faces ("left" / "right"); None when straight on or unknown. gemma once per
    picture, kept in <still>.side.json (and next to the shared copy, so other runs need no gemma). Asked of every
    shot size: a wide picture can be its own drawing, facing the other way from the medium one (test run 862)."""
    src = still
    try:
        cached = json.loads(_side_file(src).read_text(encoding="utf-8"))
        if isinstance(cached, dict) and cached.get("version") == 2:
            return cached["side"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    # Screen coordinates avoid the speaker's anatomical left being mistaken for the viewer's left.
    try:
        result = subprocess.run([str(COMFYUI_PYTHON), "-I", str(Path(__file__).with_name("gaze_worker.py")), str(src)],
                                capture_output=True, text=True, timeout=10,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        head = result.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        head = ""
    data = {"head": head} if head in ("left", "right") else _eye_direction(src)
    if not isinstance(data, dict) or not data:
        return None
    side = data.get("head") if data.get("head") in ("left", "right") else (
        data.get("eyes") if data.get("eyes") in ("left", "right") else None)
    text = json.dumps({"version": 2, "side": side, **data})
    _side_file(src).write_text(text, encoding="utf-8")
    m = _RUN_STILL.match(src.stem)
    shared = _SHARED_STILLS / f"s{m['who']}_{m['shot']}_{m['place']}.png" if m else None
    if shared and shared.exists() and shared.stat().st_size == src.stat().st_size:
        _side_file(shared).write_text(text, encoding="utf-8")
    return side


def _eye_direction(src: Path) -> dict | None:
    import base64
    from app.config import OLLAMA_MODEL, OLLAMA_URL
    try:
        with comfy_client.gpu_turn():
            comfy_client.free_vram()
            r = ollama_client.gemma_post(f"{OLLAMA_URL}/api/generate", timeout=240, json={
                "model": OLLAMA_MODEL, "stream": False, "think": False, "format": "json", "keep_alive": "1m",
                "options": ollama_client._gpu_options({"temperature": 0}),
                "prompt": "Look at the main person in this photo. Answer JSON only: {\"head\": \"frontal\"|\"left\"|\"right\" "
                          "(the side of the PICTURE, as the viewer sees it, that the face is turned toward; frontal if it "
                          "points straight at the camera), \"eyes\": \"camera\"|\"left\"|\"right\"|\"down\"|\"up\" (where the "
                          "eyes look: camera if straight into the lens, otherwise the side of the PICTURE)}",
                "images": [base64.b64encode(src.read_bytes()).decode()]})
        return json.loads(r.json().get("response", "{}"))
    except Exception:  # noqa: BLE001 -- unknown: the old rule (the still was drawn facing right)
        return None


def _still_for_look(still: Path, look: str, single: bool = True) -> Path:
    """The still turned to the side the person should look to ("left" / "right" of the picture). The stills were
    taken to face right and mirrored for "left", but a person's pictures all face the way their cut-out does, and 6
    of 16 faced left: those people looked the wrong way in every cut (user, 2026-10-31: "왼쪽을 보라고 하면 왼쪽을 봐야").
    One person: mirrored only when it faces the other way. Two people: the old rule (who stands where)."""
    want = "left" if look == "left" else "right"
    side = (_still_side(still) if single else None) or "right"
    if side == want:
        return still
    flipped = still.with_name(still.stem + "_left.png")
    if not flipped.exists():
        Image.open(still).transpose(Image.FLIP_LEFT_RIGHT).save(flipped)
    return flipped


_TRIM_MARGIN_DB = 22.0  # measured: 20-22 dB keeps the words, 23+ lets the 김학진 noise floor back in


def _peak_db(src: Path) -> float:
    proc = subprocess.run([FFMPEG_PATH, "-hide_banner", "-i", str(src), "-af", "volumedetect", "-f", "null", "-"],
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    m = re.search(r"max_volume:\s*(-?[\d.]+) dB", proc.stderr)
    return float(m.group(1)) if m else 0.0


_VOICE_PEAK_DB = -3.0


def _level_gain(src: Path) -> float:
    """dB to bring a take's peak to the same level as every other take. The voices came out anywhere from
    -37 to -17 dB average (run 86: A -30, C -18), so the finished video jumped in loudness at each cut."""
    return max(-12.0, min(18.0, _VOICE_PEAK_DB - _peak_db(src)))


def _levels(src: Path) -> tuple[float, float]:
    """(pause level, loudest 20 ms) of a take in dB. The pause level is the 15th percentile of 20 ms
    loudness -- what the take sounds like between words (TTS: about -70 dB; the phone-recorded voice
    김학진: about -42 dB). Pure Python: the app's venv has no numpy."""
    import array
    import math

    raw = subprocess.run([FFMPEG_PATH, "-v", "error", "-i", str(src), "-ac", "1", "-ar", "24000", "-f", "s16le", "-"],
                         capture_output=True).stdout
    pcm = array.array("h", raw[: len(raw) // 2 * 2])
    levels = []
    for i in range(0, len(pcm) - 480, 480):
        chunk = pcm[i:i + 480]
        rms = math.sqrt(sum(x * x for x in chunk) / 480) / 32768
        levels.append(20 * math.log10(rms + 1e-6))
    if not levels:
        return -90.0, 0.0
    levels.sort()
    return levels[int(len(levels) * 0.15)], levels[-1]


def _tighten(src: Path) -> Path:
    """Trim only the outside silence; keep pauses and breaths inside the spoken sentence.

    Repeated stop_periods=-1 shortened the delivery in the middle of words/phrases. Locate the
    outside edges in PCM, retaining whole windows plus padding. Keep quiet consonants and the final release, and use PCM
    instead of another MP3 generation before the actual fitted track.
    """
    dst = src.with_name(f"_edges7_{src.stem}.wav")
    if not dst.exists():
        import array

        tmp = dst.with_name(f"{dst.stem}_{uuid4().hex}.wav")
        try:
            _ff(["-i", str(src), "-ar", "24000", "-ac", "1", "-c:a", "pcm_s16le", str(tmp)])
            with wave.open(str(tmp), "rb") as wav:
                pcm = wav.readframes(wav.getnframes())
            samples = array.array("h", pcm)
            window = 240  # 10 ms; only whole edge windows are removed
            levels = []
            for start in range(0, len(samples), window):
                chunk = samples[start:start + window]
                rms = math.sqrt(sum(x * x for x in chunk) / len(chunk)) / 32768
                levels.append(20 * math.log10(rms + 1e-6))
            if levels:
                ranked = sorted(levels)
                floor, peak = ranked[int(len(ranked) * .15)], ranked[-1]
                threshold = min(peak - 35, max(floor + 10, -65))
                voiced = [i for i, level in enumerate(levels) if level > threshold]
                if voiced:
                    first = max(0, voiced[0] - 6) * window
                    # A breathy final consonant can follow a pause below the main speech threshold.
                    # Play it safe at the outside edge: keep even a quiet sustained 20 ms release.
                    end = voiced[-1]
                    quiet = min(threshold, max(-74.0, floor + 8))
                    for i in range(end + 1, len(levels)):
                        if min(levels[i - 1], levels[i]) > quiet:
                            end = i
                    last = min(len(samples), (end + 1 + 12) * window)
                    pcm = pcm[first * 2:last * 2]
            with wave.open(str(tmp), "wb") as wav:
                wav.setparams((1, 2, 24000, 0, "NONE", ""))
                wav.writeframes(pcm)
            tmp.replace(dst)
        finally:
            tmp.unlink(missing_ok=True)
    return dst


def _nudge_tone(cast: dict, tone_key: str) -> str:
    """The tempo nudge is only for voices without tone clips; with one, the delivery is already in the take."""
    return "" if tone_key and db.get_voice_tone(cast["voice_id"], tone_key) else tone_key


def _shape_audio(src: Path, tone_key: str) -> Path:
    """Gentle tempo/pitch shaping for the tone. Qwen3-TTS cannot be told a mood, so the delivery is
    nudged afterwards: excited a touch faster and higher, tired slower and lower."""
    if tone_key not in TONES:
        return src
    _, _, tempo, pitch, _ = TONES[tone_key]
    pitch = 1.0  # resampling the pitch made the voices sound processed; the tone lives in the wording now
    if abs(tempo - 1.0) < 0.01 and abs(pitch - 1.0) < 0.01:
        return src
    dst = src.with_name(f"_tone3_{tone_key}_{src.stem}.wav")
    if not dst.exists():
        rate = int(24000 * pitch)
        tmp = dst.with_name(f"{dst.stem}_{uuid4().hex}.wav")
        try:
            _ff(["-i", str(src), "-af", f"asetrate={rate},aresample=24000,apad=pad_len=1920,atempo={1 / pitch * tempo:.4f}",
                 "-c:a", "pcm_s16le", str(tmp)])
            tmp.replace(dst)
        finally:
            tmp.unlink(missing_ok=True)
    return dst


_LEAD_SEC = 0.04  # the line starts 40ms into the kept clip
# LTX's first frames are the still itself -- every cut opened on a frozen picture and then started to
# move, which made the cut-to-cut editing feel stiff (user, 2026-09-22). These frames are rendered and
# then cut off; the voice track is shifted by the same amount so the lips stay in sync.
_HEAD_SEC = 0.125
# LTX's decoded audio -- and the lips, which follow the same latent timeline -- come out this much EARLIER
# than the track fed in (measured 57-67ms on 8 of 8 clips, 2026-09-30). Without it the 40ms lead was eaten
# and the first syllable started at, or before, the head trim.
_LTX_AUDIO_SHIFT = 0.066
# 2026-09-30: measured on 78 clips, the mouth moved ~40ms AFTER LTX's decoded audio (in real speech the mouth
# leads). The lips follow the track that was fed in; LTX's own decoded audio is the early one. So the clip now
# carries the clean track that was fed in (see _encode_cut) and no shift is added to it.
# Which of the two the lips follow could not be settled (mouth-motion lag measured +40ms against the decoded
# audio on 78 frontal clips, but +85ms against the clean track on 10 three-quarter clips -- the measure is too
# noisy). The clean track is therefore laid half the difference (33ms) early: at most 33ms off either way,
# below what people notice, instead of a possible 66ms of sound-before-lips.
_AUDIO_ADVANCE = _LTX_AUDIO_SHIFT / 2
_TRACK_DELAY_MS = int(round((_HEAD_SEC + _LEAD_SEC + _AUDIO_ADVANCE) * 1000))
# A last-frame guide pulls the final latent (8 frames, 1/3 s) toward the closed-mouth still -- the mouth shut
# while the voice was still going. Guided cuts are rendered one latent longer and that tail is cut off.
_GUIDE_TAIL = 1 / 3


def _guide_tail(project: dict, cut: dict) -> float:
    return _GUIDE_TAIL if _end_guide(project, cut) else 0.0
_TAIL_SEC = 0.10  # preserve the final consonant/release before the next speaker


def _fit_voice(d: float, target: float) -> tuple[float, float]:
    """(atempo factor, clip length) for a d-second take in a target-second cut.

    The take used to be sped up to fill the cut exactly; the 40ms lead then pushed its last 40ms past
    the trim, so every tight cut lost the end of its last syllable (found 2026-09-22, "…어렵네")."""
    room = max(0.3, target - _LEAD_SEC - _TAIL_SEC)
    factor = min(_HARD_SPEEDUP, d / room) if d > room else 1.0
    return factor, max(target, d / factor + _LEAD_SEC + _TAIL_SEC)


def _render_len(sec: float) -> float:
    """LTX wants 8k+1 frames at 24fps, i.e. a whole number of thirds of a second."""
    return max(1.0, math.ceil(sec * 3 - 1e-6) / 3)


def _line_needs_gemma(cut: dict, cast: dict) -> bool:
    """prepare_line will ask gemma to re-spell this line (same conditions as there)."""
    tone_key = cut.get("tone") or ""
    if cut.get("spoken_line") or not (cut.get("line") or "").strip() or not tone_key:
        return False
    voice = db.get_voice(cast["voice_id"]) if cast.get("voice_id") else None
    if voice and (db.get_voice_tone(voice["id"], tone_key) or voice.get("design_instruct")):
        return False
    return bool(tone_style(tone_key).get("respell"))


def prepare_line(cut: dict, cast: dict, *, remember: bool = True) -> str:
    """Decide the text the TTS will speak, and remember it on the cut.

    This used to happen during the render: synthesize, notice it is too long, shorten, synthesize
    again -- two TTS passes per cut (~20s wasted). The voice's measured pace tells us up front how
    many characters fit, so the line is shortened before anything is synthesized."""
    if cut.get("spoken_line"):
        return cut["spoken_line"]
    line = (cut.get("line") or "").strip()
    if not line:
        return ""
    if _is_duo(cut):  # 두 화자 8컷 테스트: the user's own line, never shortened or re-spelled
        if remember:
            db.update_follow_cut(cut["id"], spoken_line=line)
        return line
    voice = db.get_voice(cast["voice_id"]) if cast.get("voice_id") else None
    limit = line_char_limit(cut, voice)  # the whole line is said even when longer (the cut grows)
    spoken = line
    tone_key = cut.get("tone") or ""
    style = tone_style(tone_key)
    if tone_key and voice and (db.get_voice_tone(voice["id"], tone_key) or voice.get("design_instruct")):
        pass  # the tone comes from that voice's tone clip; re-spelled words ("아이~" -> odd sounds) not needed
    elif tone_key and style.get("respell"):
        try:
            styled = ollama_client.restyle_line(line, style["respell"])
        except Exception:  # noqa: BLE001 - any gemma failure: plain spelling
            styled = line
        # drawn-out vowels take time to say: a tone must not push the cut past its length
        spoken = styled if len(styled) <= limit else line
    if remember:
        db.update_follow_cut(cut["id"], spoken_line=spoken)
    return spoken


# What a project's render is doing right now, for the "만드는 중" bar on the page:
# {"text": "...", "started": epoch seconds of the whole run}. Lives in this process only.
RENDER_STAGE: dict[int, dict] = {}


# The DB status stays "rendering" until inspection succeeds. Track the work left within that status.
_CUT_PHASES = {}
# Wall time on this host, including model loading on the first inspection of each pass.
_PHASE_DEFAULTS = {"first_inspect": 10.8, "inspect": 2.1, "save": .35, "pose": 32., "assembly_per_sec": .14}
_PHASE_TIMES = {key: deque(maxlen=16) for key in _PHASE_DEFAULTS}
_PHASE_LOCK = threading.Lock()


def _record_phase(phase, elapsed):
    with _PHASE_LOCK:
        _PHASE_TIMES[phase].append(elapsed)


def _phase_rates():
    with _PHASE_LOCK:
        return {k: median(v) if v else _PHASE_DEFAULTS[k] for k, v in _PHASE_TIMES.items()}


def _assembled_seconds(cuts):
    return max(1., sum(c.get("clip_sec") or (c.get("end_sec", 0) - c.get("start_sec", 0)) for c in cuts))


def _cut_phase(cid, phase, device="host", duration=None):
    if not comfy_client.is_background():
        _CUT_PHASES[cid] = (phase, time.monotonic(), device, duration)


def stage_snapshot(pid, cuts, assembly):
    active = [c for c in cuts if c["status"] in ("queued", "rendering")]
    if not active:
        return {"text": "완성된 장면들을 하나로 합치는 중"} if assembly.get("status") in ("queued", "running") else None
    state = dict(RENDER_STAGE.get(pid) or {})
    if "영상 생성 중" in state.get("text", ""):
        # The most recent set_stage call may belong to the card that finished first.
        numbers = [str(c["position"] + 1) for c in active
                   if _CUT_PHASES.get(c["id"], (None,))[0] in ("generate", "retry_generate")]
        if numbers:
            text = " · ".join(numbers) + "번 컷 영상 생성 중"
            if "재시도" in state["text"] and len(numbers) == 1 and state["text"].startswith(numbers[0] + "번"):
                return state
            state["text"] = text
    return state or None


def set_stage(pid: int, text: str) -> None:
    st = RENDER_STAGE.setdefault(pid, {"started": time.time()})
    # when this step began: the "남은 시간" subtracts what this step already took. A detail after " · " (which picture
    # job of the round) is not a new step -- restarting the clock there made the time left jump back up.
    if _step_key(st.get("text") or "") != _step_key(text):
        st["at"] = time.time()
    st["text"] = text


def _step_key(text: str) -> str:
    """Which step a stage text belongs to. Every picture-drawing text with the same number of finished pictures is one
    step ("인물 사진 3장 그리는 중 (...)" -> "인물 사진 그리는 중 (0/3장 완성) · 1번째 그리는 중 2/3")."""
    if text.startswith("인물 사진"):
        m = re.search(r"\((\d+)/", text)
        return f"stills {m.group(1) if m else 0}"
    return text.split(" · ")[0]


_PREWARM_LOCKS: dict[int, threading.Lock] = {}

# ---------------------------------------------------------------- 검증된 동작 (2026-10-07)
# The user: "motion should come out well, keep the prompts saved". Each line is a fixed English action (no gemma
# rewording, so the same chip gives the same result every time), written the way that moved people in the
# 2026-10-05/06 tests: one concrete hand/arm/shoulder move at chest height + the face, the hands below the chin.
# scripts/test_motions.py renders each on one cut with one seed and stores the result (db.motion_library).
# Verified motion library from 동작_프롬프트_18개.md (tested on Cut 3 with seed baseline 0.37)
MOTION_LIBRARY = [
    ("wave", "손 흔들기",
     "lifts the right hand up to shoulder height with the palm open toward the friend, waves it side to side three times with a bright, friendly smile, then lowers it back to the chest; the hand never rises above the shoulder",
     "hands", False),
    ("clap", "박수",
     "brings both hands together in front of the chest and claps them quickly two or three times, laughing with the shoulders bouncing, then lets the hands drop to waist height",
     "hands", False),
    ("shrug", "어깨 으쓱",
     "raises both shoulders up toward the ears with the elbows bent and both palms turned up at waist height, eyebrows lifted, then lets the shoulders drop again",
     "hands", False),
    ("fold_arms", "팔짱 끼기",
     "crosses both arms firmly over the chest, the forearms resting on each other, lets the shoulders sink with a slow sigh and tilts the head a little, unimpressed",
     "hands", False),
    ("point", "손가락으로 가리키기",
     "raises the right arm to chest height and points the index finger straight toward the friend, jabbing it forward twice with a teasing grin, then pulls the hand back",
     "hands", False),
    ("wave_off", "손사래",
     "lifts one hand to chest height with the palm facing out and flaps it quickly side to side in front of the chest as if saying no, shaking the head slightly at the same time, then drops the hand",
     "hands", False),
    ("hands_up", "양손 번쩍",
     "throws both hands up to the sides of the shoulders with the palms open and the fingers spread, eyes wide and eyebrows raised in disbelief, holds them there for a moment, then lowers them",
     "hands", False),
    ("fist", "주먹 불끈",
     "clenches the right hand into a fist and pumps it down twice at chest height with an excited, determined grin, the elbow bending sharply each time",
     "hands", False),
    ("thumbs", "엄지 척",
     "raises the right hand to chest height with a clenched fist and the thumb pointing straight up, pushes it toward the friend once with a big, proud smile, then lowers it",
     "hands", False),
    ("one_finger", "손가락 하나 들기",
     "holds the right index finger straight up at chest height and wags it gently as if saying 'just one more', eyebrows raised and a coaxing smile",
     "hands", False),
    ("scratch", "머리 긁적",
     "reaches the right hand up behind the head and scratches the back of the head, the elbow pointing out to the side, with a shy, embarrassed smile, the face staying up in a three-quarter view the whole time",
     "hands", False),
    ("laugh", "웃음 터짐",
     "bursts out laughing: the eyes squeeze almost shut, the head tips back a little and the shoulders shake up and down, then the face comes back toward the friend still smiling",
     "face", True),
    ("lean_in", "앞으로 쑥",
     "leans the whole upper body far forward toward the camera side, the head and shoulders coming clearly closer and getting bigger in the frame, the eyes opening wide with curiosity, then stays leaning in",
     "body", True),
    ("surprised", "깜짝 놀람",
     "jumps back in surprise: the head and shoulders jerk clearly backward, the eyes go very wide and the eyebrows shoot up, one hand flies up to chest height, then the body settles back",
     "face", True),
]


# One visible beat fits the short reference cuts. The same cue feeds both render devices.
_DIRECTED_GESTURES = {
    "wave": "gives a small open-handed wave at shoulder height",
    "clap": "moves both hands briskly inward from opposite sides of the chest for a single clap, then opens them apart again",
    "shrug": "lifts both shoulders in a shrug with palms turned up, then lets the shoulders settle",
    "fold_arms": "folds the arms across the chest and holds them there",
    "point": "briefly points an index finger toward the off-screen partner at chest height",
    "wave_off": "makes a small dismissive side-to-side sweep with one open palm",
    "hands_up": "raises both open hands to shoulder height in disbelief",
    "fist": "gives a short downward fist pump at chest height",
    "thumbs": "raises a thumb at chest height for the off-screen partner",
    "one_finger": "holds one index finger upright at chest height",
    "scratch": "briefly scratches the back of the head with one hand, keeping the mouth visible",
    "laugh": "breaks into an amused grin that lifts the cheeks and crinkles the eyes",
    "lean_in": "inclines the upper body toward the off-screen partner, keeping the face in frame",
    "surprised": "draws back slightly in surprise as the eyes widen",
}


def ensure_motion_library() -> None:
    valid_keys = {m[0] for m in MOTION_LIBRARY}
    with db.get_conn() as conn:
        all_keys = [r[0] for r in conn.execute("SELECT key FROM motion_library").fetchall()]
        for k in all_keys:
            if k not in valid_keys:
                conn.execute("DELETE FROM motion_library WHERE key = ?", (k,))
    for i, (key, label, en, kind, closeup_ok) in enumerate(MOTION_LIBRARY):
        db.put_motion(key, label, en, kind, closeup_ok, i)


# A place is picked per group of BG_GROUP cuts (cuts 1-3, 4-6, 7-8), not per cut. 2026-10-16 (user): a new place on
# every cut meant one new background picture + one new people picture per cut, the picture models swapping on the
# card each time -- a 10 s run (8 places) took 20-40 min. Three cuts per place keeps the scene changing.
BG_GROUP = 3
# ...and at most this many places in a run: a 30 s run (23 cuts) in groups of 3 had 8 new places and took 20.9 min
# (scenario test 2026-10-18), each place costing a background picture + its people. Longer runs get bigger groups.
MAX_PLACES = 6


def bg_group_size(pid: int) -> int:
    n = len(db.list_follow_cuts(pid))
    return max(BG_GROUP, -(-n // MAX_PLACES))


def bg_group_cuts(cut: dict) -> list[dict]:
    """The cuts that share this cut's place (itself included)."""
    cuts = db.list_follow_cuts(cut["project_id"])
    size = max(BG_GROUP, -(-len(cuts) // MAX_PLACES))
    g = cut["position"] // size
    return [c for c in cuts if c["position"] // size == g]


def _cut_project(project: dict, cut: dict) -> dict:
    """The project as one cut sees it: a cut with its own background / place text overrides the run's."""
    p_eff = dict(project)
    if cut.get("background_id") is not None:
        p_eff["background_id"] = cut["background_id"]
    if cut.get("setting"):
        p_eff["setting"] = cut["setting"]
    return p_eff


def _people_place_sig(pid: int) -> tuple:
    """What the stills of a run depend on: its place and who plays each role in which outfit."""
    p = db.get_follow_project(pid) or {}
    return (p.get("setting"), p.get("background_id"), p.get("use_still"), p.get("match_reference"),
            tuple((m["id"], m.get("character_id"), m.get("costume")) for m in db.list_follow_cast(pid)),
            tuple((c["id"], c["cast_id"], c["cast_id2"] if (c["people"] or 1) >= 2 else None,
                   c["people"], c["framing"], c["setting"], c["background_id"])
                  for c in db.list_follow_cuts(pid)))


def prewarm_stills(pid: int, only: list[int] | None = None, quiet: bool = False, progress=None) -> dict:
    """One pass per run at a time: the pictures started right after a new place (see routes/follow.py) and a
    render pressed meanwhile would otherwise both draw them; the second just waits and finds them made."""
    with _LOCKS_GUARD:
        lock = _PREWARM_LOCKS.setdefault(pid, threading.Lock())
    if comfy_client.is_background():
        # the ahead-of-time pass waits for every render before each picture job: holding this lock meanwhile made a
        # render that wanted it wait for the pass, and the pass for the render -- forever. It goes without the lock; a
        # picture the render drew meanwhile is simply found made (_draw_many skips stills that exist).
        return _prewarm_stills(pid, only, quiet, progress)
    mine = [c for c in db.list_follow_cuts(pid)
            if c["cast_id"] and (c["id"] in only if only is not None else not c["clip_path"])]
    if not _stills_needed(db.get_follow_project(pid), mine):
        # every picture these cuts need is made: do not wait for a pass drawing ANOTHER place's people (2026-10-16
        # test run 244: cuts 2 and 3 of place 1 waited ~4 min behind the pictures of place 2)
        return {"stills": 0}
    if not quiet and lock.locked():
        # the pictures started when the place was picked are still being drawn: say so instead of "준비 중"
        # (2026-10-07: a render pressed meanwhile showed "준비 중" for minutes)
        try:
            n = _stills_needed(db.get_follow_project(pid), [c for c in db.list_follow_cuts(pid)
                                                           if c["cast_id"] and not c["clip_path"]])
        except Exception:  # noqa: BLE001 - only a label
            n = 0
        set_stage(pid, f"인물 사진 {n}장 그리는 중 (배경을 고를 때 시작한 그림)" if n else "인물 사진 마무리 중")
    with lock:
        return _prewarm_stills(pid, only, quiet, progress)


def _prewarm_stills(pid: int, only: list[int] | None = None, quiet: bool = False, progress=None) -> dict:
    """Every still the cuts need, before any video: drawing a still between two video jobs swapped the 20 GB
    picture model and the video model in and out of memory for every cut (2026-10-05, user's beach run: 1-5 min of
    "still" per 1.3 s cut on top of 2 min of video)."""
    project = db.get_follow_project(pid)

    def place(c: dict) -> str:
        return _place_key(_cut_project(project, c))

    # 2026-10-16: the key had no place in it. With a different background on every cut (run 235: 8 places) it
    # planned 3 of the 8 pictures; the rest were drawn one at a time later, 2 of them between video jobs (the
    # picture model and the video model swapping on the card each time) -- ~6 extra minutes.
    seen, need = set(), []
    for c in db.list_follow_cuts(pid):
        if (c.get("people") or 1) != 1:
            continue  # Legacy two-person rows must not start speculative image work. (두 화자 8컷 draws on 8컷 생성.)
        if not c["cast_id"] or (only is not None and c["id"] not in only) or (only is None and c["clip_path"]):
            continue
        k = (c["cast_id"], c.get("cast_id2") if (c.get("people") or 1) >= 2 else None, c.get("framing") or "medium",
             place(c))
        if k not in seen:
            seen.add(k)
            need.append(c)
    derived = []
    if _derive_shots(project):
        singles = [c for c in need if not ((c.get("people") or 1) >= 2 and c.get("cast_id2"))]
        derived = [c for c in singles if (c.get("framing") or "medium") != "medium"]
        have = {(c["cast_id"], place(c)) for c in singles if (c.get("framing") or "medium") == "medium"}
        need = [c for c in need if c not in derived]
        for c in derived:
            if (c["cast_id"], place(c)) not in have:
                have.add((c["cast_id"], place(c)))
                need.append({**c, "framing": "medium"})
    plan: list[dict] = []
    sig0 = _people_place_sig(pid)
    for c in need:
        cast = db.get_follow_cast(c["cast_id"])
        character = db.get_character(cast["character_id"]) if cast and cast.get("character_id") else None
        if not (cast and character):
            continue
        p_eff = dict(project)
        if c.get("background_id") is not None:
            p_eff["background_id"] = c["background_id"]
        if c.get("setting"):
            p_eff["setting"] = c["setting"]
        if project.get("match_reference") or not project.get("use_still", 1):
            _source_frame(p_eff, c, cast, character)
        elif (c.get("people") or 1) >= 2 and c.get("cast_id2") and db.get_follow_cast(c["cast_id2"]):
            ensure_pair_still(p_eff, cast, db.get_follow_cast(c["cast_id2"]), c.get("framing") or "medium",
                              plan=plan, look=c.get("look") or "right")
        else:
            ensure_still(p_eff, cast, c.get("framing") or "medium", plan=plan)
    later = [it["later"] for it in plan if "later" in it]  # composite mode: after the person's first place is drawn
    plan = [it for it in plan if "later" not in it]
    if plan:
        # a quiet pass (started when the place was picked) still reports once a render of this run is waiting on it
        loud = lambda: not quiet or pid in RENDER_STAGE  # noqa: E731
        if loud():
            set_stage(pid, f"인물 사진 {len(plan)}장 그리는 중 (한꺼번에)")
        if progress:
            progress(0, len(plan))  # the "미리 만들기" box shows "인물 사진 0/N" right away, not only after a round

        def prog(i, n):
            if loud():
                set_stage(pid, f"인물 사진 그리는 중 ({i}/{n}장 완성)")
            if progress:
                progress(i, n)
        # 2026-10-07: picking place A and then place B kept drawing A's people (~5 min) before B's could start
        _draw_many(plan, prog, note=lambda t: loud() and set_stage(pid, t),
                   cancelled=lambda: _people_place_sig(pid) != sig0)
    if _people_place_sig(pid) != sig0:
        return {"stills": len(plan), "cancelled": True}  # the place / people changed meanwhile: the new pass draws
    for fn in later:
        fn()
    for c in derived:  # close-up / wide from the medium pictures just drawn (no drawing)
        cast = db.get_follow_cast(c["cast_id"])
        if cast and cast.get("character_id"):
            p_eff = dict(project)
            if c.get("background_id") is not None:
                p_eff["background_id"] = c["background_id"]
            if c.get("setting"):
                p_eff["setting"] = c["setting"]
            ensure_still(p_eff, cast, c.get("framing") or "medium")
    # which way each person faces in each picture, now (gemma) rather than between two video jobs (_still_for_look)
    if not project.get("match_reference") and project.get("use_still", 1):
        for c in need + derived:
            if (c.get("people") or 1) >= 2 and c.get("cast_id2"):
                continue
            cast = db.get_follow_cast(c["cast_id"])
            still = _still_dest(_cut_project(project, c), cast, c.get("framing") or "medium") if cast else None
            if still and still.exists():
                _still_side(still)
    return {"stills": len(plan)}


def prewarm_voices(pid: int, only: list[int] | None = None, quiet: bool = False, progress=None) -> dict:
    """Synthesize every line of a project (or just the cuts in `only`) in one sweep, keeping the TTS
    model loaded.

    Rendering cut by cut reloaded that model for each cut (~20s each) and swapped it against the
    video model constantly. Doing the voices first means the video model then stays put too."""
    cuts = [c for c in db.list_follow_cuts(pid) if only is None or c["id"] in only]
    todo = []
    for c in cuts:
        if (only is not None or not c["clip_path"]) and c["cast_id"] and (c["line"] or "").strip():
            cast = db.get_follow_cast(c["cast_id"])
            if cast and cast.get("voice_id"):
                todo.append((c, cast))
    # Two passes. Interleaving "shorten/re-spell with gemma" and "synthesize with the TTS" swapped
    # both models on and off the GPU for every line -- the 30s run spent 17 minutes before its first
    # clip. Text first with gemma loaded, then every voice with the TTS model loaded.
    lines = []
    # only when gemma will really re-spell a line: this freed the card for every cut made one by one, and the video
    # model then loaded again for that cut (+10-14 s) although its voice has tone clips and needs no gemma
    if any(_line_needs_gemma(db.get_follow_cut(c["id"]), cast) for c, cast in todo):
        comfy_client.free_vram()  # gemma on the card: seconds per line instead of 30s+ on the CPU
    for i, (c, cast) in enumerate(todo):
        if not quiet:
            set_stage(pid, f"대사 다듬는 중 ({i + 1}/{len(todo)})")
        spoken = prepare_line(db.get_follow_cut(c["id"]), cast)
        if spoken:
            lines.append((spoken, cast["voice_id"], c.get("tone") or ""))
    lines = [item for item in dict.fromkeys(lines) if not cached_voice_line(*item)]
    if lines:
        comfy_client.free_gpu_from_ollama()
    for i, (spoken, voice_id, tone) in enumerate(lines):
        if not quiet:
            set_stage(pid, f"목소리 만드는 중 ({i + 1}/{len(lines)})")
        if progress:
            progress(i, len(lines))
        generate_voice_line(spoken, voice_id, unload_after=(i == len(lines) - 1), tone=tone)
    return {"voices": len(lines)}


_TRACK_LOCKS = [threading.Lock() for _ in range(32)]


def fitted_speech(audio: Path, tone: str, target: float, tail: float) -> tuple[Path, float, float]:
    """Cache the exact WAV supplied to LTX, including the lead-in, speed and guide tail."""
    stamp = audio.stat()
    signature = ("sample-timed-speech-v8", audio.name, stamp.st_size, stamp.st_mtime_ns, tone, round(target, 6), tail,
                 _HEAD_SEC, _AUDIO_ADVANCE, _TRACK_DELAY_MS, _LEAD_SEC, _HARD_SPEEDUP, _TAIL_SEC)
    key = hashlib.sha256(repr(signature).encode()).hexdigest()[:32]
    folder = FOLLOW_DIR / "_tracks"
    folder.mkdir(exist_ok=True)
    dest = folder / f"{key}.wav"
    info = dest.with_suffix(".json")
    with _TRACK_LOCKS[hash(audio) % len(_TRACK_LOCKS)]:
        try:
            length, render = json.loads(info.read_text(encoding="utf-8"))
            with wave.open(str(dest), "rb") as wav:
                frames = wav.getnframes()
                if (wav.getframerate() == 24000 and wav.getnchannels() == 1 and wav.getsampwidth() == 2
                        and abs(frames / 24000 - render) < .002 and dest.stat().st_size >= frames * 2 + 44):
                    return dest, length, render
        except (OSError, ValueError, TypeError, EOFError, wave.Error):
            pass
        src = _tighten(_shape_audio(audio, tone))
        rate = 24000
        with wave.open(str(src), "rb") as wav:
            factor, _ = _fit_voice(wav.getnframes() / rate, target)
        tmp = dest.with_name(f"{key}_{uuid4().hex}.wav")
        meta = tmp.with_suffix(".json")
        try:
            # Do not time-limit atempo: its output need not contain exactly input/factor samples.
            # Feed a short silent tail through its final overlap window to protect a soft release.
            filters = f"volume={_level_gain(src):.1f}dB"
            if factor > 1:
                filters += f",apad=pad_len=1920,atempo={factor:.6f}"
            _ff(["-i", str(src), "-af", filters, "-c:a", "pcm_s16le", "-ar", str(rate), "-ac", "1", str(tmp)])
            with wave.open(str(tmp), "rb") as wav:
                pcm = wav.readframes(wav.getnframes())
            if factor > 1:
                # Remove at most the added flush silence; never discard a nonzero PCM sample.
                zeros = min((len(pcm) - len(pcm.rstrip(b"\x00"))) // 2, round(1920 / factor))
                if zeros:
                    pcm = pcm[:-2 * zeros]
            if not pcm:
                raise ValueError("대사 음성에 저장할 샘플이 없습니다.")
            delay = round(rate * _TRACK_DELAY_MS / 1000)
            audible_end = delay + len(pcm) // 2 - round(rate * (_HEAD_SEC + _AUDIO_ADVANCE))
            # Count whole 24-fps frames; even a quiet final consonant gets the full release interval.
            # Preserve the reference rhythm, but don't sit on dead air in a quick exchange.
            # Tighten at most three frames, keep five frames of release when trimming, and
            # keep the old minimum for already snug cuts. Never cut inside the recording.
            end_sample = audible_end - (len(pcm) - len(pcm.rstrip(b"\x00"))) // 2
            protected_frames = math.ceil((end_sample + math.ceil(rate * _TAIL_SEC)) * 24 / rate)
            ref_frames = math.ceil(target * 24 - 1e-8)
            release_frames = math.ceil(end_sample * 24 / rate) + 5
            length = max(protected_frames, min(ref_frames, max(ref_frames - 3, release_frames))) / 24
            render = _render_len(length + _HEAD_SEC + _AUDIO_ADVANCE + tail)
            with wave.open(str(tmp), "wb") as wav:
                wav.setparams((1, 2, rate, 0, "NONE", ""))
                wav.writeframes(b"\x00\x00" * delay + pcm +
                                b"\x00\x00" * (round(render * rate) - delay - len(pcm) // 2))
            meta.write_text(json.dumps([length, render]), encoding="utf-8")
            tmp.replace(dest)
            meta.replace(info)
        finally:
            tmp.unlink(missing_ok=True)
            meta.unlink(missing_ok=True)
    return dest, length, render


def _is_duo(cut: dict) -> bool:
    p = db.get_follow_project(cut["project_id"]) if cut.get("project_id") else None
    return bool(p and p.get("duo"))


def cut_place(project: dict, cut: dict) -> dict:
    """The project as this cut sees it: a cut with its own place (두 화자 8컷: 1-3 / 4-6 / 7-8) uses that background
    photo and its description, so its two-person still is drawn there (stills are cached per person + place)."""
    if not cut.get("bg_id"):
        return project
    bg = db.get_background(cut["bg_id"])
    if not bg:
        return project
    place = bg.get("description") or bg.get("name") or ""
    if re.search(r"[가-힣]", place):  # typed in Korean on upload: the English made on 8컷 생성
        place = db.get_translation(place, "tr_en") or place
    return {**project, "background_id": bg["id"], "setting": place}


_DUO_GAP_SEC = 0.25  # pause between the first speaker's line and the answer


def duo_lines(cut: dict) -> list[dict]:
    """All lines of a two-person duo cut in speaking order, [{"speaker": label, "text": ...}] (A→B→A ...).
    Older cuts kept only line (cast_id) + line2 (cast_id2)."""
    try:
        rows = json.loads(cut.get("duo_lines") or "null")
    except ValueError:
        rows = None
    if isinstance(rows, list) and rows:
        return [r for r in rows if (r.get("text") or "").strip()]
    out = []
    first = db.get_follow_cast(cut["cast_id"]) if cut.get("cast_id") else None
    other = db.get_follow_cast(cut["cast_id2"]) if cut.get("cast_id2") else None
    if (cut.get("line") or "").strip():
        out.append({"speaker": (first or {}).get("label") or "A", "text": cut["line"].strip()})
    if (cut.get("line2") or "").strip():
        out.append({"speaker": (other or {}).get("label") or "B", "text": cut["line2"].strip()})
    return out


def _second_speaker(cut: dict) -> list[dict] | None:
    """The lines after the first one in a two-person cut, each with the person who says it (either of the two on
    screen), or None when the cut has one line."""
    if (cut.get("people") or 1) < 2 or not cut.get("cast_id2") or not (cut.get("line2") or "").strip():
        return None
    rows = duo_lines(cut)[1:]
    if not rows:
        return None
    by_label = {m["label"]: m for m in db.list_follow_cast(cut["project_id"])}
    pair = {cut.get("cast_id"), cut.get("cast_id2")}
    out = []
    for r in rows:
        m = by_label.get(r.get("speaker"))
        if not m or m["id"] not in pair:
            raise ValueError(f"대사 '{r.get('text')}'를 말할 사람이 이 컷 화면에 없어요")
        if not m.get("voice_id"):
            raise ValueError(f"'{m['label']}' 목소리를 먼저 고르세요")
        out.append({"cast": m, "line": r["text"].strip()})
    return out


def _two_voice_track(project: dict, cut: dict, src: Path, d: float, later: list[dict], target: float,
                     track: Path) -> tuple[float, float]:
    """Every voice of the cut on the one track LTX hears, one after the other in the order the user set (A→B→A
    ...) -- what video.json's LoadAudio 350 + AudioConcatenate 351 do -- with a short pause between. No take is
    sped up: the cut grows to fit them all. The speech intervals are kept on the cut for the page."""
    takes = [(src, d)]
    for i, r in enumerate(later):
        vl = generate_voice_line(r["line"], r["cast"]["voice_id"], unload_after=(i == len(later) - 1))
        s2 = _tighten(MEDIA_DIR / vl["audio_path"])
        takes.append((s2, comfy_client.audio_duration_seconds(s2)))
    starts, t = [], _LEAD_SEC
    for _, dur in takes:
        starts.append(t)
        t += dur + _DUO_GAP_SEC
    clip_len = max(target, t - _DUO_GAP_SEC + _TAIL_SEC)
    render_len = _render_len(clip_len + _HEAD_SEC + _AUDIO_ADVANCE + _guide_tail(project, cut))
    args, chains = [], []
    for k, ((f, _), st) in enumerate(zip(takes, starts)):
        ms = _TRACK_DELAY_MS + int(round((st - _LEAD_SEC) * 1000))
        args += ["-i", str(f)]
        chains.append(f"[{k}:a]volume={_level_gain(f):.1f}dB,adelay={ms}|{ms}[a{k}]")
    mix = "".join(f"[a{k}]" for k in range(len(takes)))
    _ff(args + ["-filter_complex",
                ";".join(chains) + f";{mix}amix=inputs={len(takes)}:normalize=0:duration=longest,apad[o]",
                "-map", "[o]", "-t", f"{render_len:.3f}", "-ar", "24000", "-ac", "1", str(track)])
    first_cast = db.get_follow_cast(cut["cast_id"]) or {}
    who = [(first_cast.get("label"), (cut.get("line") or "").strip())] + [(r["cast"].get("label"), r["line"])
                                                                         for r in later]
    spans = [{"who": w, "line": ln, "start": round(st, 3), "end": round(st + dur, 3)}
             for (w, ln), st, (_, dur) in zip(who, starts, takes)]
    db.update_follow_cut(cut["id"], speech_spans=json.dumps(spans, ensure_ascii=False))
    return clip_len, render_len


def _prepare_cut(cut_id: int) -> dict | None:
    """Everything a cut needs before the GPU video pass: still, voice track, prompt, length."""
    cut = db.get_follow_cut(cut_id)
    if (cut.get("people") or 1) != 1 and not _is_duo(cut):  # 두 화자 8컷 테스트만 두 사람이 한 화면에 나옴
        raise ValueError("한 화면에는 한 명만 나올 수 있어요. 이 컷을 한 명 구도로 바꿔 주세요.")
    project = cut_place(db.get_follow_project(cut["project_id"]), cut)
    cast = db.get_follow_cast(cut["cast_id"]) if cut.get("cast_id") else None
    if not cast:
        raise ValueError("이 컷에 나올 인물을 고르세요")
    character = db.get_character(cast["character_id"]) if cast.get("character_id") else None
    t0 = time.monotonic()
    still = _source_frame(project, cut, cast, character)
    stage = {"still": round(time.monotonic() - t0, 1)}

    pdir = project_dir(project["id"])
    target = cut["end_sec"] - cut["start_sec"]
    clip_len = target
    t_voice = time.monotonic()
    track = pdir / f"track_{cut_id}_{uuid4().hex[:8]}.wav"
    line = (cut.get("line") or "").strip()
    tone_key = cut.get("tone") or ""
    if line:
        if not cast.get("voice_id"):
            raise ValueError(f"'{cast['label']}' 목소리를 먼저 고르세요")
        spoken = prepare_line(cut, cast)
        # prepare_line may shorten the line to fit; re-read it so the later "edited mid-render"
        # check compares against what we actually rendered, not the pre-shortened text
        cut = db.get_follow_cut(cut_id) or cut
        line = cut["line"]
        second = _second_speaker(cut)  # 두 화자 8컷: the other lines of a two-person cut, else None
        vl = generate_voice_line(spoken, cast["voice_id"], unload_after=not second, tone=tone_key)
        if second:
            src = _tighten(_shape_audio(MEDIA_DIR / vl["audio_path"], _nudge_tone(cast, tone_key)))
            d = comfy_client.audio_duration_seconds(src)
            clip_len, render_len = _two_voice_track(project, cut, src, d, second, target, track)
            cut = {**cut, "end_sec": cut["start_sec"] + clip_len}  # the prompt says the real length (both lines)
        else:
            ready, clip_len, render_len = fitted_speech(MEDIA_DIR / vl["audio_path"], _nudge_tone(cast, tone_key),
                                                       target, _guide_tail(project, cut))
            shutil.copyfile(ready, track)  # render cleanup owns this disposable copy
    else:
        render_len = _render_len(clip_len + _HEAD_SEC + _AUDIO_ADVANCE + _guide_tail(project, cut))
        _ff(["-f", "lavfi", "-i", "anullsrc=channel_layout=mono:sample_rate=24000",
             "-t", f"{render_len:.3f}", str(track)])
    stage["voice"] = round(time.monotonic() - t_voice, 1)

    prompt_text = (cut.get("ltx_prompt") or "").strip()
    directed = False
    neighbours = None
    if not prompt_text:
        t_direction = time.monotonic()
        if project.get("template_id") and not comfy_client.is_background():
            set_stage(project["id"], f"{cut['position'] + 1}번 컷 · 원본 연기와 앞뒤 대사를 읽는 중")
        sequence = db.list_follow_cuts(project["id"])
        parts = cut_prompt_parts(project, cut, cast, character, generate=True, sequence=sequence,
                                 fitted_seconds=clip_len)
        directed = any(part["key"] == "performance" for part in parts)
        if directed:
            neighbours = follow_direction.dialogue_continuity(cut, sequence)
        prompt_text = join_prompt(parts)
        stage["direction"] = round(time.monotonic() - t_direction, 1)
    else:
        prompt_text = timed_custom_prompt(prompt_text, cut)
    single = not ((cut.get("people") or 1) >= 2 and cut.get("cast_id2"))
    if not project.get("match_reference"):
        effective = _cut_project(project, cut)
        want = cut.get("look") or "right"
        if single and effective.get("background_id") and effective.get("use_still", 1) and _still_mode() == "composite":
            if (_still_side(still) or "right") != want:
                still = ensure_still({**effective, "mirror_actor": True}, cast, cut.get("framing") or "medium")
        elif single:
            still = _still_for_look(still, want, single=single)
        elif (directed and effective.get("use_still", 1) and cut.get("framing") == "wide"
              and not effective.get("background_id") and not _new_place(effective)):
            still = _reference_wide(cut, still, sequence)
    job = {
        "cut": cut, "project": project, "stage": stage, "clip_len": clip_len,
        "source_image": still,
        "track": _silence_like(track, render_len) if _pin_end(project, cut) else track,
        "voice": track,  # the clean track: it becomes the clip's sound (see _encode_cut)
        "prompt": prompt_text, "directed": directed, "neighbours": neighbours,
        "two_shot": not single and bool(project.get("use_still", 1) or project.get("match_reference")),
        "duration_sec": render_len, "seed": cut["render_seed"],
        "dest": pdir / f"raw_{cut_id}_{uuid4().hex[:8]}.mp4",
        "pin_end": _end_guide(project, cut),
        "fast": bool(project.get("fast_preview", 1)),
    }
    if directed:
        try:
            if (single and project.get("use_still", 1) and not project.get("match_reference")
                    and cut.get("framing") == "medium"
                    and any(m[0] == "clap" and m[2] == cut.get("action") for m in MOTION_LIBRARY)):
                pose_started = time.monotonic()
                job["source_image"] = _clap_start(still, cut)
                stage["still"] += round(time.monotonic() - pose_started, 1)
            job["source_image"] = _dialogue_eyes(job, generate=False)
        except Exception:
            _drop_job_files(job)
            raise
    return job


def _locked_plate(project,cut,cast,bg,still):
    src=MEDIA_DIR/bg["image_path"]
    with Image.open(still) as im: w,h=im.size
    box=(0,0,w,h)
    if cut.get("framing")=="closeup":
        # Invert the identical 66% crop from _frame_single using the medium frame's face anchor.
        # A warm close-up can be copied into a run without copying its medium frame.
        # Read the exact shared crop anchor; never run gaze/vision on a missing file.
        options=(project,{**project,"mirror_actor":True})
        selected=next((p for p in options if _still_dest(p,cast,"closeup")==still),None)
        if selected is None: return None
        base=_still_dest(selected,cast,"medium")
        if not _face_file(base).is_file():
            base=_shared_still(f"s{_who_key(cast)}_medium",selected)
        try:
            xy=json.loads(_face_file(base).read_text(encoding="utf-8"))
            fx,fy=xy["x"],xy["y"]
        except (OSError,ValueError,KeyError): return None
        cw,ch=int(w*.66),int(h*.66)
        x=max(0,min(w-cw,int(w*fx)-cw//2));y=max(0,min(h-ch,int(h*fy-ch*.42)))
        box=(x,y,x+cw,y+ch)
    key=hashlib.sha256(repr((_file_digest(src),w,h,box)).encode()).hexdigest()[:24]
    dest=_SHARED_STILLS/f"plate_{key}.png"
    if not dest.is_file():
        tmp=dest.with_name(f"{dest.stem}_{uuid4().hex}.png")
        try:
            with Image.open(src) as im: im.convert("RGB").resize((w,h),Image.LANCZOS).crop(box).resize((w,h),Image.LANCZOS).save(tmp)
            tmp.replace(dest)
        finally: tmp.unlink(missing_ok=True)
    return dest


# How strongly each kind of cut is pulled back to its first frame at the end (LTXVAddGuide on the last
# latent; 0 = free). Read from data/render_tuning.json on every cut so tests can change it without a restart.
# Video 24 (the user's reference, 2026-10-01: "motion free, as the prompt says") had no guide at all. A/B on
# the 24 recipe (runs 139-141): free -> the speaker of cut 6 turned his back; the "alone" wording did not help;
# a LIGHT guide (0.3) kept him facing the camera while heads, looks (cut 5 looking up at the shelves) and
# gestures still moved. Wide singles (the friend walked in, runs 136/137) and "몸 흔들기" (walked off 7 of 9)
# need 0.6. Photo mode needs 0.8 (studio backdrop filled with people).
# 2026-10-06: with the whole upper body moving (hold_relaxed) and bigger gestures, 0.3 let the speaker spin round to
# the back of the head (30 s run 185 cuts 5, 18: 2 of 2); 0.5 kept them facing but damped the gestures (gym run 189).
# With the gesture also said in the paragraph (action_in_paragraph), 0.4 / wide 0.5 gave the clearest gestures with
# nobody turning away (4 of 4 cuts).
_TUNING_DEFAULTS = {"guide_single": 0.15, "guide_wide": 0.35, "guide_step": 0.5, "guide_new_place": 0.0,
                    "guide_photo": 0.8, "alone_single": False, "hold_relaxed": True,
                    "action_in_paragraph": True, "still_ref_mp": 1.0,
                    # composite (2026-10-16): 3 new places, 8 cuts in 8.1 min vs 14.1 min drawing every picture, faces and
                    # outfits steadier; "draw" in data/render_tuning.json brings back a full drawing per place
                    "still_mode": "composite"}


def _tuning() -> dict:
    path = MEDIA_DIR.parent / "data" / "render_tuning.json"
    try:
        return {**_TUNING_DEFAULTS, **json.loads(path.read_text(encoding="utf-8"))}
    except (OSError, ValueError):
        return dict(_TUNING_DEFAULTS)


def _new_place(project: dict) -> bool:
    """The run was moved to a place of the viewer's choosing (not the preset's own)."""
    if not project.get("template_id"):
        return False
    t = db.get_follow_project(project["template_id"])
    return bool(t) and (project.get("setting"), project.get("background_id")) != (t.get("setting"), t.get("background_id"))


def _end_guide(project: dict, cut: dict) -> bool | float:
    """Strength of the last-frame guide for this cut (False = none). See _TUNING_DEFAULTS."""
    cut = _steady_camera(cut)
    t = _tuning()
    if _photo_end_guide(project):
        return t["guide_photo"] or False
    if _pin_end(project, cut):
        return True
    if not project.get("use_still", 1) or project.get("match_reference"):
        return False
    if (cut.get("people") or 1) >= 2 and cut.get("cast_id2"):
        if (project.get("template_id") and not cut.get("ltx_prompt") and cut.get("framing") == "wide"
                and (cut.get("camera") or "locked") == "locked" and cut.get("motion") not in ("zoom", "shake")):
            return .48  # keep the room in the shot while the recorded dialogue still drives lips
        return False
    vals = [t["guide_single"]]
    if ((cut.get("framing") or "medium") == "closeup" and (cut.get("camera") or "locked") in ("locked", "handheld")
            and cut.get("motion") not in ("zoom", "shake")):
        vals.append(.3)
    if (cut.get("framing") or "medium") == "wide":
        vals.append(t["guide_wide"])
    if cut.get("motion") == "step":
        vals.append(t["guide_step"])
    if _new_place(project):
        vals.append(t["guide_new_place"])
    strength = max(vals)
    return strength if strength > 0 else False


_SPEAKING_CUE = ("The visible speaker follows the supplied voice: lips round or spread with the vowels, briefly "
                 "meet on lip-closed sounds and open again with the next voiced beat. The jaw moves naturally; "
                 "the eyes and cheeks carry the emotion during speech. ")

_SPEECH_END_CUE = ("Stay on the speaker in one continuous shot. Keep the mouth visible as it shapes the final "
                   "syllable; hold the same view for a beat after the voice ends.")
_REACTION_CUE = "Hold one continuous reaction in the chosen framing, breathing quietly with relaxed lips."
_JAW_LOCK = re.compile(r"\b(?:a |the |their |her |his )?(?:tense|tight|clenched|locked) jaw\b", re.I)
_CAM_MOVE = re.compile(r"\b(?:camera|lens|shot)\s+(?:(?:slowly|suddenly|gently|quickly|steadily)\s+)*"
                       r"(?:moves?|push(?:es)?|pulls?|zooms?|pans?|whips?|orbits?|tracks?|shakes?|sways?|drifts?|cuts?)\b"
                       r"|\b(?:whip[- ]pan|crash[- ]zoom|smash[- ]cut|cut(?:s)? to (?:a |the |another )?(?:reverse|close|wide|listener|next)|"
                       r"(?:push|zoom)[- ]in (?:on|toward)|handheld camera)\b", re.I)
_DIALOGUE_CAMERA = {
    "locked":"Fixed tripod framing. Background landmarks keep their screen positions. The actor is free to perform the chosen gesture within this frame; the neck, shoulders and clothing follow the movement",
    "handheld":"Steady handheld framing with minimal sway. Keep the speaker centered in the same area",
    "push_in":"One small continuous push toward the speaker, keeping the entire mouth in frame",
    "pan_left":"Panning slowly to the left a small distance, keeping the speaker's entire face inside the frame",
    "pan_right":"Panning slowly to the right a small distance, keeping the speaker's entire face inside the frame",
}


# 사람은 서 있고 배경만 흐른다 (user 2026-11-18: "사람이 멈춰있고 배경만 움직이는게 있으면 존나 이상하잖아"): a pan on a
# one-person shot kept the face where it was and slid only the background (1828 chapter 3: ~2/3 of the frame width,
# the person 4 px). Six runs 1714-1828: 5 of 24 pan shots slid like this and the other 19 hardly moved; 0 of 24
# locked / handheld / push-in shots slid. The user chose a light handheld for these shots instead.
_SLIDING_PANS = ("pan_left", "pan_right")


def _steady_camera(cut: dict) -> dict:
    """The cut as it is filmed: a one-person shot that asked for a pan is shot handheld."""
    single = (cut.get("people") or 1) < 2 or not cut.get("cast_id2")
    return {**cut, "camera": "handheld"} if single and cut.get("camera") in _SLIDING_PANS else cut


def _camera_line(cut: dict) -> str:
    cut = _steady_camera(cut)
    mode = cut.get("camera") or "locked"
    framing = FRAMINGS.get(cut.get("framing"), FRAMINGS["medium"])[2]
    return f"camera: {_DIALOGUE_CAMERA.get(mode, _DIALOGUE_CAMERA['locked'])}. {framing}."


def _speech_beats(line: str) -> str:
    """Describe visible articulation from the written line; the supplied recording owns the clock."""
    words = re.findall(r"[가-힣]+", line)
    if not words:
        return ""
    cues = ["Follow the recorded rhythm from the first audible syllable, keeping the chosen gesture continuous between words."]
    if (ord(words[0][0]) - 0xac00) // 588 in (6, 7, 8, 17):  # ㅁ ㅂ ㅃ ㅍ
        cues.append("Bring the lips together just before the first sound, then release into its vowel.")
    if len(words) > 1 and (ord(words[0][-1]) - 0xac00) % 28 in (16, 17):  # ㅁ ㅂ
        cues.append("At the end of the first word the lips meet briefly, then release into the next word without adding a pause.")
    cues.append("Let the last audible vowel or consonant finish with the recording before relaxing the mouth.")
    return " ".join(cues)


def _without_camera_cues(text: str) -> str:
    # Remove camera commands, not actor gestures/eyelines that happen to mention the camera.
    # Commas and semicolons often separate a camera command from the requested acting.
    return " ".join(phrase for phrase in re.split(r"(?<=[.!?;,])\s+|\n+", text) if not _CAM_MOVE.search(phrase)).strip()


def _free_speaking_jaw(text: str) -> str:
    # Preserve the chosen emotion and gesture. A locked jaw in the acting notes competed with the audio.
    text = re.sub(r"\s+and (?:a |the |their |her |his )?(?:tense|tight|clenched|locked) jaw\b",
                  "", text, flags=re.I)
    return _JAW_LOCK.sub("tension around the eyes", text)


def timed_custom_prompt(text: str, cut: dict) -> str:
    # The editable preview may be saved again or used after adding/removing a line.
    cut = _steady_camera(cut)
    cue = _SPEECH_END_CUE if (cut.get("line") or "").strip() else _REACTION_CUE
    other = _REACTION_CUE if cue == _SPEECH_END_CUE else _SPEECH_END_CUE
    text = text.replace(other, "").rstrip()
    if (cut.get("line") or "").strip() and cut.get("camera") in _DIALOGUE_CAMERA:
        text = text.replace(cue, "").rstrip()
        body = [s for s in text.splitlines() if not s.lstrip().lower().startswith("camera:")]
        text = "\n".join(_without_camera_cues(s) for s in body).strip()
        text = (text + "\n" + _camera_line(cut)).strip()
    # Refresh our own directions if a saved preview is reused with different dialogue.
    text = re.sub(r"(?m)^speech timing: [^\n]*\n?", "", text).rstrip()
    beats = _speech_beats(cut.get("line") or "")
    if beats:
        text = text.replace(cue, "").rstrip() + f"\nspeech timing: {beats}"
    if cue in text:
        return text
    return f"{text}\n{cue}"


# A single-person close-up on a chosen place starts from a ~66% crop of the medium composite, so the lawn,
# picnic mat etc. of the place description are not in its first frame. LTX then left the first frame for a
# new spot that matched the description (1783 cuts 2-3 and earlier runs on the same pictures: 7 of 8 takes jumped).
# A/B on 2026-11-18, same picture, voice and seed on the main GPU: full description jumped (2: 26.1, 3: 55.8
# side-strip change), this sentence kept the background (0.6, 0.7). ouputd/20261118_클로즈업_배경튐_시험
_CLOSEUP_SCENE = ("scene: The same spot as the first frame: the background behind the speaker stays the place "
                  "already visible there for the whole shot, with no change of location and no new objects or "
                  "people appearing.")


# Medium shots too (user 2026-11-18, "Yes, apply it"): 1837 chapters 4-5 (medium, background 410) grew the place
# description's convenience-store bags and cans that the start picture does not show. Same picture, voice and seed
# on the main GPU: full description jump 14.2 / 24.8 and the background slid 36 / 19 px; this sentence 1.7 / 1.9 and
# no slide, head turns and the laugh kept. Both new takes ended facing the camera (one seed; watch for it).
# ouputd/20261118_미디엄_장면줄_시험. Wide shots are not covered (untested).
_FIRST_FRAME_SCENE_FRAMINGS = ("closeup", "medium")


def _closeup_plate(project: dict, p_eff: dict, cut: dict, single: bool) -> bool:
    """A one-person close-up or medium shot whose first frame is a photo of the chosen place."""
    return (single and (cut.get("framing") or "medium") in _FIRST_FRAME_SCENE_FRAMINGS
            and bool(p_eff.get("background_id")) and bool(project.get("use_still", 1))
            and not project.get("match_reference"))


def cut_prompt_parts(project: dict, cut: dict, cast: dict | None, character: dict | None, *,
                     generate: bool = False, sequence=None, roles=None, fitted_seconds: float | None = None) -> list[dict]:
    """The automatic prompt of a cut, with the flags that depend on the project (place, guide)."""
    cut = _steady_camera(cut)
    p_eff = dict(project)
    if cut.get("background_id") is not None:
        p_eff["background_id"] = cut["background_id"]
    if cut.get("setting"):
        p_eff["setting"] = cut["setting"]
    guided = bool(_end_guide(p_eff, cut))
    single = (cut.get("people") or 1) < 2 or not cut.get("cast_id2")
    parts = prompt_parts(cut, cast, character, p_eff.get("setting", ""),
                        photo_frame=not project.get("use_still", 1), hold=guided,
                        alone=_new_place(p_eff) or (guided and (cut.get("framing") or "medium") == "wide")
                        or (single and bool(_tuning().get("alone_single"))))
    if project.get("template_id") and not project.get("is_template") and not cut.get("ltx_prompt"):
        if sequence is None:
            sequence = db.list_follow_cuts(project["id"])
        if roles is None:
            roles = {m["id"]: m for m in db.list_follow_cast(project["id"])}
        shown = cut if project.get("use_still", 1) or project.get("match_reference") else {**cut, "people": 1}
        # The director supplies continuity and expression. A selected library gesture must survive
        # paraphrasing (the director turned chapter 8's clap into only a shoulder bounce).
        move = next((m[0] for m in MOTION_LIBRARY if m[2] == cut.get("action")), None)
        gesture = _DIRECTED_GESTURES.get(move, "")
        if gesture and cut.get("framing") == "closeup":
            gesture = _CLOSEUP_SAY.get(move, gesture)
        body = MOTIONS.get(cut.get("motion"), ("",))[0] if cut.get("motion") in ("lean", "step", "turn") else ""
        notes = follow_direction.performance(shown, sequence, roles, parts, generate, gesture=gesture, body=body)
        if notes:
            # The director has already combined the selected action and body movement.
            # Repeating both raw choreographies made one-second shots bob, bow and grin twice.
            parts = [part for part in parts if part["key"] != "action"]
            side = cut.get("look") or "right"
            speaking = bool((cut.get("line") or "").strip())
            if (shown.get("people") or 1) < 2 or not shown.get("cast_id2"):
                staging = (f"The single actor keeps the established three-quarter angle and focuses at eye height "
                           f"just beyond the {side} edge. The face stays readable in the selected framing.")
                if cut.get("look_pinned"):
                    # The director's "head settles back into a neutral position" undid the
                    # selected side on a smiling close-up. Keep the tilt/acting and only
                    # clarify where the head returns; a hand or shoulder can still relax.
                    notes = re.sub(r"(\b(?:the|her|his|their) head\b[^.!?;]{0,75}?\b(?:to|into)\s+)"
                                   r"(?:a|the|its|her|his|their)\s+neutral (?:position|pose)\b",
                                   lambda m: m[1] + f"its starting angle toward screen-{side}", notes, flags=re.I)
                if re.search(r"\bhead\b", notes, re.I) and re.search(r"\bshak(?:e|es|ing)\b", notes, re.I):
                    notes = re.sub(r"\b(?:a|the) neutral position\b",
                                   f"the starting three-quarter pose toward screen-{side}", notes, flags=re.I)
                    notes += (f" The small shake stays on the screen-{side} side of center and settles "
                              f"looking toward the same partner at the {side} edge.")
            else:
                speaker_side = "left" if side == "right" else "right"
                staging = (f"The actor on screen-{speaker_side} {'speaks' if speaking else 'reacts'} toward the actor on screen-{side}. "
                           "Both keep their established positions. The listener follows the speaker with a "
                           "quiet expression and relaxed closed lips.")
            mouth = _SPEAKING_CUE if speaking else "This silent reaction has relaxed lips at rest. "
            # A voice may need a longer cut than the filmed reference, e.g. “한 번만”.
            # Before fitting a newly selected voice, the UI cannot promise a duration.
            seconds = fitted_seconds if speaking else cut["end_sec"] - cut["start_sec"]
            if speaking and seconds is None and cut.get("status") == "done":
                seconds = cut.get("clip_sec")
            duration_cue = f"{seconds:.2f}-second " if seconds is not None and seconds > 0 else ""
            intro = (f"A {duration_cue}candid live-action conversation shot, "
                     f"continuing from the supplied first frame. {staging} "
                     + mouth + "The face and body carry one thought through the shot, with natural residual movement.")
            parts[0] = {**parts[0], "text": intro}
            parts.append({"key": "performance", "label": "원본 연기 · 대화 호흡",
                          "note": "원본 프레임과 앞뒤 대사를 보고 Ollama가 작성한 컷 연출입니다.", "text": notes})
    # Apply the final wording after looking up the director's original notes: cached acting choices stay
    # usable without another model call. The same rules apply to the undirected and preview paths.
    speaking = bool((cut.get("line") or "").strip())
    for part in parts:
        k = part["key"]
        if speaking and single and k in ("paragraph", "action", "performance"):
            part["text"] = _free_speaking_jaw(part["text"])
            if _CAM_MOVE.search(part["text"]):
                part["text"] = _without_camera_cues(part["text"])
        if speaking and single and k == "camera":
            part["text"] = _camera_line(cut)
        if k == "audio":
            if speaking and not single and (cut.get("line2") or "").strip():
                pass  # 두 화자 8컷: several lines by two voices -- the beats of the first line alone would mislead
            elif speaking:
                part["text"] += ". " + _SPEECH_END_CUE
                beats = _speech_beats(cut["line"])
                if beats:
                    part["text"] += "\nspeech timing: " + beats
            else:
                part["text"] = "audio: " + _REACTION_CUE
        if k == "scene":
            place = part["text"].split(" The layout, light direction")[0] + " Keep the location in the first frame."
            if _closeup_plate(project, p_eff, cut, single):
                place = _CLOSEUP_SCENE
            part["text"] = place + (
                " Ambient color reflects subtly on hair and clothing; "
                "skin texture, shadows and focus falloff belong to the same photographed scene.")
        if speaking and k == "paragraph" and not any(p["key"] == "performance" for p in parts):
            seconds = fitted_seconds or (cut.get("clip_sec") if cut.get("status") == "done" else None)
            part["text"] = re.sub(r"^A [\d.]+-second ", f"A {seconds:.2f}-second " if seconds else "A ", part["text"])
    return parts


def _new_place_guide(project: dict, cut: dict) -> bool:
    """A run moved to a place of the viewer's choosing: in an open, empty place LTX walked the "friend just
    off-screen" into 4 of 5 medium cuts (subway / store runs, 2026-09-30). The preset's own place keeps the
    24-video look (no guide) -- only a changed place gets it."""
    if not project.get("template_id") or not project.get("use_still", 1) or (cut.get("people") or 1) >= 2:
        return False
    t = db.get_follow_project(project["template_id"])
    return bool(t) and (project.get("setting"), project.get("background_id")) != (t.get("setting"), t.get("background_id"))


def _wide_end_guide(project: dict, cut: dict) -> bool:
    """One person, knees-up wide shot. With lots of room around them LTX walked people in or off in 7 of
    9 test cuts (2026-09-30) whatever the prompt said; the end keyframe holds the framing."""
    return (bool(project.get("use_still", 1)) and not project.get("match_reference") and
            (cut.get("framing") or "medium") == "wide" and (cut.get("people") or 1) < 2 and not _pin_end(project, cut))


def _photo_end_guide(project: dict) -> bool:
    """"원본 사진으로 바로": the plain library photo is also the LAST-frame guide (voice kept). From a
    studio portrait LTX otherwise cut to a different person in a different room mid-clip, even with the
    prompt saying "same person, same place" (3 of 8 cuts, 2026-09-30)."""
    return not project.get("use_still", 1) and not project.get("match_reference")


def _pin_end(project: dict, cut: dict) -> bool:
    """Wide shots: LTX gets silence and the still as the last frame too; the line is laid on afterwards.

    With the voice in, LTX walked the tiny speaker up to the camera to show the lips (3 of 4 test
    renders). The end keyframe alone was not enough (voice + pin 0.6: a second copy walked in; pin 1.0
    froze the picture); silence + pin 0.6 kept both people in place and moving, 2 of 2. A face that small
    shows no lip-sync anyway."""
    return (not project.get("match_reference") and
            _pin_end_wide(cut.get("framing") or "medium") and bool(project.get("use_still", 1)))


def _silence_like(track: Path, seconds: float) -> Path:
    silent = track.with_name(f"silent_{track.name}")
    _ff(["-f", "lavfi", "-i", "anullsrc=channel_layout=mono:sample_rate=24000", "-t", f"{seconds:.3f}", str(silent)])
    return silent


# Every clip is brought to one loudness with a single fixed gain (no compressor): LTX returned the voice ~3 dB
# louder than it was fed, so clips peaked at up to +2.3 dBFS (crackle; the 10s run 118 had 134 clipped
# samples) and cut-to-cut loudness jumped by 6 LU (-19.3 .. -12.9 LUFS). The ceiling wins over the target.
_CLIP_LUFS = -16.0
_CLIP_CEILING_DB = -1.5


def _clip_gain(src: Path, start: float, length: float, headroom: float = 0.0) -> float | None:
    """dB to apply to [start, start+length] of src's audio, or None when it is silent."""
    out = subprocess.run([FFMPEG_PATH, "-hide_banner", "-ss", f"{start:.3f}", "-t", f"{length:.3f}", "-i", str(src),
                          "-vn", "-af", "ebur128=peak=sample", "-f", "null", "-"], capture_output=True,
                         encoding="utf-8", errors="replace").stderr
    lufs = re.findall(r"I:\s+(-?[\d.]+) LUFS", out)
    peak = re.findall(r"Peak:\s+(-?[\d.]+|-inf) dBFS", out)
    if not lufs or not peak or peak[-1] == "-inf" or float(lufs[-1]) < -60:
        return None
    return round(min(_CLIP_LUFS - float(lufs[-1]), _CLIP_CEILING_DB + headroom - float(peak[-1])), 2)


def _encode_cut(raw: Path, clip_len: float, dest: Path, voice: Path | None = None, *, picture_head: float = _HEAD_SEC) -> None:
    """Cut the LTX output to the cut's length, dropping the frozen first frames (_HEAD_SEC). The sound is
    the clean track that was fed to LTX (`voice`, mono), not LTX's own decoded copy of it (slightly degraded,
    ~66ms early); see _AUDIO_ADVANCE for where it is cut."""
    head = ["-ss", f"{picture_head:.6f}"]
    if voice:
        start = _HEAD_SEC + _AUDIO_ADVANCE
        # mono -> stereo at -3 dB per side keeps the loudness; the peak ceiling is met after that step
        gain = _clip_gain(voice, start, clip_len, headroom=3.0)
        af = (f"aformat=sample_fmts=flt,volume={gain or 0:.2f}dB:precision=float,"
              f"pan=stereo|c0=0.7071*c0|c1=0.7071*c0")
        audio_in = ["-ss", f"{start:.3f}", "-i", str(voice), "-map", "0:v", "-map", "1:a"]
    else:
        gain = _clip_gain(raw, _HEAD_SEC, clip_len)
        af = f"volume={gain or 0:.2f}dB"
        audio_in = []
    result = _ff([*head, "-i", str(raw), *audio_in, "-t", f"{clip_len:.6f}", "-af", af, "-vf", "fps=24",
                  "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-c:a", "aac", "-ar", "48000", "-ac", "2",
                  "-progress", "pipe:1", "-movflags", "+faststart", str(dest)])
    # A short video stream plus a complete audio stream is a valid MP4. Detect it in this same encode:
    # otherwise assembly legitimately cuts to the next speaker based on the shortened picture.
    frames = re.findall(rb"(?m)^frame=(\d+)\s*$", result.stdout)
    if not frames or int(frames[-1]) < math.floor(clip_len * 24 + 1e-8):
        dest.unlink(missing_ok=True)
        raise ValueError("생성된 화면이 컷 편집점보다 짧아 대사를 보존할 수 없습니다.")


# ---------------------------------------------------------------- finished-clip cache
# The same cut with the same still, voice track, prompt, seed, length, guide and quality comes out the same, so a
# clip made once (in another run, or ahead of time by app/prefetch.py) is reused at once (2026-10-02, user: "the
# making time should not be felt"). Bump the version when the LTX graph, encoding or audio timing changes.
_CLIP_CACHE_VERSION = "2026-11-14-native-performance-spoken-picture-1"
_CLIP_CACHE_DIR = FOLLOW_DIR / "_clips"
_digests: dict[tuple[str, float, int], str] = {}


def _file_digest(p: Path) -> str:
    st = p.stat()
    k = (str(p), st.st_mtime, st.st_size)
    if k not in _digests:
        _digests[k] = hashlib.md5(p.read_bytes()).hexdigest()
    return _digests[k]


_VIDEO_GRAPH_DIGEST = hashlib.md5((WORKFLOWS_DIR / "video.json").read_bytes()).hexdigest()[:12]


def clip_cache_key(job: dict, *, legacy_checked=False) -> str:
    h = hashlib.sha256() if legacy_checked else hashlib.sha256(b"first-take-v1\0")
    h.update(str(_picture_head(job)).encode())
    if legacy_checked and job.get("directed"):
        if job.get("two_shot"):
            h.update(b"dialogue-eye-mouth-scale-v2\0")
        h.update(b"dialogue-ending-eyeline-v4-speaking-mouth\0")
        if not job.get("two_shot") and (job["cut"].get("line") or "").strip() and job.get("voice"):
            h.update(b"voiced-mouth-window-v3-two-halves\0")
    for part in (_CLIP_CACHE_VERSION, _VIDEO_GRAPH_DIGEST, job["prompt"], f"{job['duration_sec']:.3f}",
                 f"{job['clip_len']:.3f}", repr(job["pin_end"]), str(job["seed"]), str(job.get("fast")),
                 f"{_HEAD_SEC}|{_AUDIO_ADVANCE}|{_CLIP_LUFS}|{_CLIP_CEILING_DB}",
                 repr(sorted((k, v) for k, v in _scene_speed().items() if k.startswith("ltx_"))),
                 _file_digest(Path(job["source_image"])), _file_digest(Path(job["track"])),
                 _file_digest(Path(job["voice"]))):
        h.update(str(part).encode("utf-8"))
        h.update(b"|")
    return h.hexdigest()[:32]


# keys of clips being made ahead of time right now (app/prefetch.py): a render of the same cut waits for that
# clip instead of making it a second time
_MAKING: set[str] = set()
_making_cv = threading.Condition()


def making(key: str, on: bool) -> None:
    with _making_cv:
        (_MAKING.add if on else _MAKING.discard)(key)
        _making_cv.notify_all()


def wait_if_making(key: str, limit: float = 900.0) -> None:
    deadline = time.monotonic() + limit
    with _making_cv:
        while key in _MAKING and time.monotonic() < deadline:
            follow_limits.check()
            _making_cv.wait(follow_limits.remaining(2))


def cached_clip(key: str) -> dict | None:
    row = db.get_clip_cache(key)
    if row and render_workers.complete_mp4(MEDIA_DIR / row["path"]):
        return row
    if row:
        db.delete_clip_cache(key)
    return None


def cached_clip_for_job(key: str, job: dict) -> dict | None:
    hit = cached_clip(key)
    if hit:
        return hit
    # Reuse previously completed assets for identical inputs without a new render or
    # visual check. New, unreviewed clips never enter the old checked namespace.
    return cached_clip(clip_cache_key(job, legacy_checked=True))


def _store_clip(key: str, clip: Path, clip_sec: float) -> None:
    _CLIP_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    dest = _CLIP_CACHE_DIR / f"{key}.mp4"
    shutil.copy(clip, dest)
    db.put_clip_cache(key, rel(dest), round(clip_sec, 2))


def _drop_job_files(job: dict) -> None:
    for k in ("dest", "track", "voice"):
        if job.get(k):
            Path(job[k]).unlink(missing_ok=True)


def _finish_from_cache(job: dict, hit: dict, started: float) -> dict:
    """The cut's clip already exists: copy it in, no GPU at all."""
    follow_limits.check()
    cut, project = job["cut"], job["project"]
    if _changed_during_render(job):
        _drop_job_files(job)
        return _remake(cut["id"])
    dest = project_dir(project["id"]) / f"cut{cut['position']:02d}_{cut['id']}_{uuid4().hex[:8]}.mp4"
    shutil.copy(MEDIA_DIR / hit["path"], dest)
    _drop_job_files(job)
    stage = dict(job["stage"])
    stage["video"] = 0.0
    total = round(time.monotonic() - started, 1)
    stage["other"] = round(max(0.0, total - sum(stage.values())), 1)
    stage["cached"] = True
    _log_prompt(job, rel(dest), cached=True)
    follow_limits.check()
    return db.update_follow_cut(cut["id"], clip_path=rel(dest), clip_sec=hit["clip_sec"], render_sec=total,
                                timing=json.dumps(stage), status="done", error_message=None)


def _log_prompt(job: dict, clip_rel: str, cached: bool) -> None:
    """Keep the prompt that made this clip (see db.prompt_history). Never fails the cut."""
    try:
        cut, project = job["cut"], job["project"]
        db.add_prompt_history(project["id"], cut["id"], cut["position"], project.get("template_id") or project["id"],
                              job["prompt"], cut.get("action") or "", cut.get("motion") or "",
                              cut.get("framing") or "", job.get("seed"), clip_rel, cached)
    except Exception:  # noqa: BLE001
        pass


_SIG_FIELDS = ("line", "cast_id", "cast_id2", "people", "look", "action", "tone", "motion", "framing", "camera",
               "ltx_prompt", "background_id", "setting", "line2", "bg_id", "duo_lines")


_HARD_CUT_SCORE = 0.18


def _has_hard_cut(clip: Path, *, kept_seconds: float | None = None) -> bool:
    """LTX now and then jumps to another shot inside a clip (school classroom run 168 cut 5, 2026-10-03: the last
    frames showed another angle with other people). ffmpeg's scene score was 0.46 there and at most 0.04 in ~60
    normal clips with head turns, looks and gestures. The first frames (the still easing in) are not counted.
    2026-10-19: 0.45 let three jumps through (0.439 close-up to a disco ball, 0.307 close-up to a wide rooftop with
    strangers, 0.244 the person gone); the highest of 146 good clips was 0.097 (a wave with a camera drift)."""
    out = subprocess.run([FFMPEG_PATH, "-hide_banner", "-i", str(clip), "-vf", "select='gte(scene,0)',metadata=print",
                          "-an", "-f", "null", "-"], capture_output=True, text=True, errors="replace").stderr
    scores = [float(x) for x in re.findall(r"scene_score=([0-9.]+)", out)]
    if kept_seconds is not None and kept_seconds > 0:
        # Raw LTX has extra tail frames. Match the native 24fps encoder's time origin and
        # retain even the frame at the end boundary for rounding. Do not trim scores when
        # timestamps are missing/nonstandard, nor when checking an already encoded clip.
        times = [float(t) for t in re.findall(r"\bpts_time:(-?\d+(?:\.\d+)?)\s", out)]
        if len(times) == len(scores) and all(abs(t - i / 24) < .0001 for i, t in enumerate(times)):
            end = float(f"{_HEAD_SEC:.3f}") + float(f"{kept_seconds:.3f}")
            scores = [s for s, t in zip(scores, times) if t <= end + .0001]
    return max(scores[4:] or [0.0]) > _HARD_CUT_SCORE


# A jump inside those first frames is not seen above, and _encode_cut drops them (_HEAD_SEC): the clip then starts in
# another scene and has no cut in it at all (run 343 cut 1, 2026-10-31: the 분식집 still became a made-up kitchen with
# a door frame by frame 3, and the cache handed that clip back on every remake). SSIM of the still against the first
# frame the viewer sees was 0.14 there; the lowest of 126 good clips was 0.56.
_START_SSIM = 0.35


def _start_similarity(clip: Path, still: Path, at: float = 0.0) -> float:
    """SSIM of the still a clip was made from against the clip's frame at `at` seconds (1.0 = the same picture). Both
    are cropped to 16:9 from the middle, as the video graph crops the still; 1.0 when it cannot be measured."""
    fit = "scale=256:144:force_original_aspect_ratio=increase,crop=256:144,format=gray"
    out = subprocess.run(
        [FFMPEG_PATH, "-hide_banner", "-i", str(still), "-ss", f"{at:.3f}", "-i", str(clip), "-lavfi",
         f"[0:v]{fit}[a];[1:v]trim=end_frame=1,{fit},setpts=PTS-STARTPTS[b];[a][b]ssim", "-f", "null", "-"],
        capture_output=True, text=True, errors="replace").stderr
    m = re.search(r"All:([0-9.]+)", out)
    return float(m.group(1)) if m else 1.0


def _left_the_still(clip: Path, still: Path | str | None, at: float = 0.0) -> bool:
    """The clip does not start on the picture it was made from (False when either file is missing)."""
    if not still or not Path(still).exists() or not clip.exists():
        return False
    return _start_similarity(clip, Path(still), at) < _START_SSIM


def _jumped(job: dict) -> bool:
    """The raw LTX clip of a job cut to another shot, or its first kept frame is not the job's still."""
    if _has_hard_cut(job["dest"], kept_seconds=job.get("clip_len")):
        comfy_client.trace("check", 0.0, f"remake {job['dest'].name}: hard cut")
        return True
    if _left_the_still(job["dest"], job.get("source_image"), _HEAD_SEC):
        comfy_client.trace("check", 0.0, f"remake {job['dest'].name}: first frame unlike its still")
        return True
    return False


_RETRY_GUIDE = 0.6


def _face_center(img: Path) -> tuple[float, float]:
    """Where the main person's face is in a still, as fractions of width / height (gemma; kept next to the file).
    (0.45, 0.3) when it cannot tell."""
    import base64

    import httpx

    from app.config import OLLAMA_MODEL, OLLAMA_URL
    side = img.with_name(f"{img.stem}.face.json")
    try:
        d = json.loads(side.read_text(encoding="utf-8"))
        if img.name.startswith("cut_") and not d.get("measured"):
            measured = _measure_face(img)
            if measured:
                return measured
        return float(d["x"]), float(d["y"])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    measured = _measure_face(img)
    if measured:
        return measured
    try:
        comfy_client.free_vram()  # never gemma on top of a resident picture / video model (2026-09-30 crash)
        r = ollama_client.gemma_post(f"{OLLAMA_URL}/api/generate", timeout=240, json={
            "model": OLLAMA_MODEL, "stream": False, "think": False, "format": "json", "keep_alive": "1m",
            "options": ollama_client._gpu_options({"temperature": 0}),
            "prompt": "Look at this photo. Answer JSON only: {\"face_center_x\": <horizontal position of the CENTER of "
                      "the main person's face, as a percent of the image width from the LEFT edge, 0-100>, "
                      "\"face_center_y\": <vertical position, percent of the image height from the TOP, 0-100>}",
            "images": [base64.b64encode(img.read_bytes()).decode()]})
        data = json.loads(r.json().get("response", ""))
        x = min(0.9, max(0.1, float(data["face_center_x"]) / 100))
        y = min(0.8, max(0.1, float(data["face_center_y"]) / 100))
    except Exception:  # noqa: BLE001 -- a crop around the usual spot beats no close-up
        return 0.45, 0.3
    try:
        side.write_text(json.dumps({"x": x, "y": y}), encoding="utf-8")
    except OSError:
        pass
    return x, y


_ROLE_FACE_SIDE = {"closeup": 0.8, "medium": 0.55, "wide": 0.34}  # crop side, as a share of the frame height


def role_ref_cut(cuts: list[dict], cast_id: int) -> dict | None:
    """The original cut that shows this role biggest (close-up, then medium, then wide; alone in the frame)."""
    mine = [c for c in cuts if c.get("cast_id") == cast_id and c.get("ref_thumb_path")]
    rank = {"closeup": 0, "medium": 1, "wide": 2}
    mine.sort(key=lambda c: ((c.get("people") or 1) > 1, rank.get(c.get("framing"), 3), c["position"]))
    return mine[0] if mine else None


def role_face_path(thumb_rel: str) -> Path:
    t = MEDIA_DIR / thumb_rel
    return t.with_name(f"{t.stem}.face.jpg")


def make_role_face(cut: dict) -> Path | None:
    """The original person's face cut out of the cut's frame, so a viewer sees who each role is before picking
    someone for it (2026-10-20). gemma finds the face once; the crop is kept next to the frame."""
    dest = role_face_path(cut["ref_thumb_path"])
    if dest.exists():
        return dest
    src = MEDIA_DIR / cut["ref_thumb_path"]
    if not src.exists():
        return None
    x, y = _face_center(src)
    if not src.with_name(f"{src.stem}.face.json").exists():
        return None  # gemma could not tell: no guessed crop that might show the wrong spot
    img = Image.open(src).convert("RGB")
    w, h = img.size
    side = min(w, h, int(h * _ROLE_FACE_SIDE.get(cut.get("framing"), 0.42)))
    left = min(max(0, int(x * w) - side // 2), w - side)
    top = min(max(0, int(y * h) - side // 2), h - side)
    img.crop((left, top, left + side, top + side)).resize((320, 320), Image.LANCZOS).save(dest, quality=88)
    return dest


def make_role_faces(pid: int) -> None:
    """A face crop for every role of a project that has a cut (cached; quick when already made)."""
    cuts = db.list_follow_cuts(pid)
    for m in db.list_follow_cast(pid):
        cut = role_ref_cut(cuts, m["id"])
        if cut:
            try:
                make_role_face(cut)
            except Exception:  # noqa: BLE001 -- the full frame is shown instead
                pass


def _turned_away(clip: Path) -> bool:
    """gemma on the last frame: the speaker ended with the back or side of the head to the camera, someone else
    came in, or the picture is a smear. With the light 0.4 end guide this happened in 3 of 23 cuts of the 30 s
    rooftop run 194 (back of the head x2, a camera swing x1); the same cuts at 0.6 all ended facing the camera,
    with smaller gestures. The check flagged all 5 bad clips of that test and 2 of 16 good ones (2026-10-06).
    The caller frees ComfyUI once before a row of checks."""
    # "both eyes not visible" alone also flagged 6 of 16 good cuts of the rainy cafe run 197 -- the stills turn the
    # head ~35 degrees on purpose. A full profile / back of the head, an extra person or a smear is what was wrong in
    # every bad clip; the camera swing (run 194 cut 9) showed as a last frame unlike the first (SSIM 0.47-0.50,
    # good clips 0.80+).
    def why(reason: str) -> bool:  # data/gpu_trace.log says which check sent a cut back (2026-10-22: Q4 remade 7)
        comfy_client.trace("check", 0.0, f"remake {clip.name}: {reason}")
        return True

    if _has_hard_cut(clip):
        return why("hard cut")
    if _end_similarity(clip) < 0.25:
        return why("last frame unlike the first")
    # the middle frame too (2026-10-19): a second person walking in and out, or a jump to another shot, was missed when
    # only the last frame was looked at
    for name, args in (("mid", ["-ss", f"{probe_duration(clip) * 0.5:.2f}"]), ("end", ["-sseof", "-0.08"])):
        frame = clip.with_name(f"{clip.stem}_{name}.png")
        try:
            _ff([*args, "-i", str(clip), "-frames:v", "1", str(frame)])
            seen = _foreground_people(frame, free=False)
        except Exception:  # noqa: BLE001 -- a failed check never fails the cut
            seen = None
        finally:
            frame.unlink(missing_ok=True)
        if seen and (seen["broken"] or seen["people"] > 1 or seen["twice"]
                     or (name == "end" and not seen["eyes"] and seen["turn"] == "profile")):
            return why(f"{name} frame: people {seen['people']}, twice {seen['twice']}, broken {seen['broken']}, "
                       f"turn {seen['turn']}, eyes {seen['eyes']}")
    # more people at the end than at the start: the camera pulled back or swung to show the rest of the room
    # (2026-10-22, test S08 cut 1: a close shot of A at a cafe window became, over ~20 frames, a wide view with two
    # seated customers -- no hard cut (scene score <= 0.09), SSIM 0.33, and the "people near the camera" count above
    # stayed 1). Counting everyone in the first and last frame caught it (1 -> 3); 0 of 29 good clips changed.
    try:
        first, last = _people_seen(clip, last=False), _people_seen(clip, last=True)
        # two or more more: the pull-backs went 1 -> 3 and 1 -> 6; +1 was a raised hand or a blur counted as a person
        # in 2 of 93 good clips (2026-10-22). One extra person close by is caught by the middle / last frame look above.
        if first is not None and last is not None and last >= first + 2:
            return why(f"people {first} -> {last}")
    except Exception:  # noqa: BLE001 -- a failed check never fails the cut
        pass
    return False


def _people_seen(clip: Path, last: bool) -> int | None:
    """Everyone gemma can make out in the clip's first or last frame (people further back too; not tiny far figures)."""
    import base64
    from app.config import OLLAMA_MODEL, OLLAMA_URL
    frame = clip.with_name(f"{clip.stem}_{'last' if last else 'first'}_n.png")
    try:
        _ff([*(["-sseof", "-0.08"] if last else []), "-i", str(clip), "-frames:v", "1", "-vf", "scale=640:-2", str(frame)])
        r = ollama_client.gemma_post(f"{OLLAMA_URL}/api/generate", timeout=240, json={
            "model": OLLAMA_MODEL, "stream": False, "think": False, "format": "json", "keep_alive": "2m",
            "options": ollama_client._gpu_options({"temperature": 0}),
            "prompt": "How many people can you see in this image? Count every person whose face or body you can make out, "
                      "also people sitting or standing further back in the room; ignore only tiny blurred figures far in "
                      "the distance. Answer JSON only: {\"people\": <number>}",
            "images": [base64.b64encode(frame.read_bytes()).decode()]})
        n = json.loads(r.json().get("response", "")).get("people")
        return int(n) if isinstance(n, (int, float)) else None
    except Exception:  # noqa: BLE001
        return None
    finally:
        frame.unlink(missing_ok=True)


def _end_similarity(clip: Path) -> float:
    """SSIM of the clip's last frame against its first (1.0 = same picture); 1.0 when it cannot be measured."""
    out = subprocess.run(
        [FFMPEG_PATH, "-hide_banner", "-i", str(clip), "-sseof", "-0.1", "-i", str(clip), "-lavfi",
         "[0:v]trim=end_frame=1,scale=256:144,setpts=PTS-STARTPTS[a];"
         "[1:v]trim=end_frame=1,scale=256:144,setpts=PTS-STARTPTS[b];[a][b]ssim", "-f", "null", "-"],
        capture_output=True, text=True, errors="replace").stderr
    m = re.search(r"All:([0-9.]+)", out)
    return float(m.group(1)) if m else 1.0


def _clap_start(src: Path, cut: dict) -> Path:
    """In a chest-up shot the hidden hands often never enter before the end of the line."""
    instruction = ("Edit only the hands and forearms. Show the moment BEFORE a clap. Put the left open hand in "
                   "front of the left shoulder and the right open hand in front of the right shoulder. The two "
                   "vertical palms face each other across a wide empty gap at least as wide as the actor's face. "
                   "The middle of the shirt is clearly visible BETWEEN the separated hands. Both wrists and "
                   "fingertips are visible below chin level. Keep the same face, gaze, head angle, clothing, "
                   "framing, room and lighting.")
    key = hashlib.sha256((_file_digest(src) + instruction).encode()).hexdigest()[:20]
    dest = _SHARED_STILLS / f"clap_{key}.png"
    if dest.exists():
        return dest
    _SHARED_STILLS.mkdir(parents=True, exist_ok=True)
    with comfy_client.gpu_turn("clap-pose"):
        if dest.exists():
            return dest
        started = time.monotonic()
        if not comfy_client.is_background() and cut["id"] in _CUT_PHASES:
            _cut_phase(cut["id"], "pose")
            set_stage(cut["project_id"], f"{cut['position'] + 1}번 컷 · 박수 시작 자세 준비 중")
        tmp = dest.with_name(f"{dest.stem}_{uuid4().hex}.png")
        try:
            for i in range(2):
                # The first proposal is reproducible. An explicit retry after two rejected
                # poses can sample a fresh alternative instead of always failing the same way.
                seed = int(key[:12], 16) if i == 0 else random.randrange(2**48)
                _qwen_edit1(src, instruction, tmp, seed=seed)
                if follow_direction.clap_pose_ok(src, tmp):
                    tmp.replace(dest)
                    _record_phase("pose", time.monotonic() - started)
                    return dest
        finally:
            tmp.unlink(missing_ok=True)
    raise ValueError("인물과 배경을 유지하면서 두 손이 보이는 박수 자세를 만들지 못했어요. 이 컷을 다시 만들어 주세요.")


def _dialogue_eyes(job: dict, generate: bool) -> Path:
    src = Path(job.setdefault('eyeline_source', job["source_image"]))
    cut = job["cut"]
    pair = job["two_shot"]
    side = cut.get("look") or "right"
    target = ("The two actors meet one another's eyes across the frame." if pair else
              f"The only actor turns slightly toward screen-{side}; both pupils fix on a point past the {side} edge "
              "at eye height. The bridge of the nose points in the same direction; the entire mouth is visible.")
    instruction = ("Edit just the actors' eyelines and the small head turn required for them. " + target +
                   " Preserve each identity, age, skin pores, clothing, position, expression, room and light exactly.")
    base = _file_digest(src) + instruction
    old_key = hashlib.sha256(base.encode()).hexdigest()[:20]
    old = project_dir(cut['project_id']) / f'dialogue_eyes_{old_key}.png'
    def candidate(n):
        key = hashlib.sha256((base + f"|gaze-retry2|{cut.get('render_seed')}|{n}").encode()).hexdigest()[:20]
        return project_dir(cut['project_id']) / f'dialogue_eyes_{key}.png', key
    if not generate:
        for dest in [old, candidate(1)[0], candidate(2)[0]]:
            if dest.is_file() and dest.with_suffix('.eyeline-ok').is_file():
                return dest
        return src
    dest, key = candidate(job.get('eye_pass', 1))
    instruction += (f" The head is turned 35 degrees toward the {side} edge of the image. "
                    f"The nose points screen-{side} and both pupils look beyond that same edge. "
                    "Keep the mouth fully visible for speech, with a relaxed face and level head.")
    if not dest.exists():
        tmp = dest.with_name(f"{dest.stem}_{uuid4().hex}.png")
        try:
            _qwen_edit1(src, instruction, tmp, seed=int(key[:12], 16))
            tmp.replace(dest)
        finally:
            tmp.unlink(missing_ok=True)
    return dest


def _extra_people(job: dict) -> dict | None:
    """A one-person cut where a second face shows in 2+ sampled frames and was not in the first frame (passers-by:
    1846 chapter 7, 2026-11-19). YuNet runs in ComfyUI's Python (app/gaze_worker.py --extra-people)."""
    cut = job["cut"]
    if (cut.get("people") or 1) >= 2 and cut.get("cast_id2"):
        return None
    result = subprocess.run([str(COMFYUI_PYTHON), "-I", str(Path(__file__).with_name("gaze_worker.py")),
                             "--extra-people", str(job["dest"])], capture_output=True, text=True, check=True,
                            timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    seen = json.loads(result.stdout)
    return seen if seen["first_faces"] < 2 and len(seen["frames"]) >= 2 else None


def _remake_for_caption(job: dict) -> bool:
    """True when the clip just made has a subtitle the model drew (app/caption_check.py) or a passer-by in a
    one-person shot (_extra_people), and the job has not been remade for one yet: it then gets a new seed for one
    more try. What the second take shows is kept, and a failing check never stops the render."""
    if job.get("caption_remade"):
        return False
    found, why = None, ""
    for why, check in (("caption", caption_check.burned_caption), ("people", None)):
        try:
            found = check(job["dest"]) if check else _extra_people(job)
        except Exception as exc:  # noqa: BLE001 - the check is only a safety net
            comfy_client.trace(f"{why}-check", 0, f"cut {job['cut']['id']} check failed: {exc}")
            found = None
        if found:
            break
    if not found:
        return False
    job["caption_remade"] = True
    old, job["seed"] = job.get("seed"), random.randint(0, 2**48 - 1)
    comfy_client.trace(f"{why}-retry", 0, f"cut {job['cut']['id']} seed {old} -> {job['seed']} {found}")
    return True


def run_ltx_once(jobs_: list[dict], fast: bool, on_ready=None, refill=None) -> None:
    """Generate each cut once. A failed LAN transfer can still fall back to the host."""
    # A save callback updates batch counters and may be called from either device.
    save_lock = threading.Lock()
    def render(job, worker=None):
        follow_limits.check()
        cut = job["cut"]
        device = str(worker.http.base_url).rstrip("/") if worker else "host"
        if not comfy_client.is_background():
            _cut_phase(cut["id"], "generate", device, job.get("duration_sec"))
            set_stage(cut["project_id"], f"{cut['position'] + 1}번 컷 · 영상 생성 중")
        started = time.monotonic()
        try:
            run_ltx_batch([job], fast=fast, **({"worker": worker} if worker else {}))
            if not render_workers.complete_mp4(job["dest"]):
                raise ValueError("생성된 영상 파일이 없거나 손상됐어요")
            if _remake_for_caption(job):
                if not comfy_client.is_background():
                    set_stage(cut["project_id"], f"{cut['position'] + 1}번 컷 · 다시 만드는 중")
                run_ltx_batch([job], fast=fast, **({"worker": worker} if worker else {}))
                if not render_workers.complete_mp4(job["dest"]):
                    raise ValueError("생성된 영상 파일이 없거나 손상됐어요")
        except follow_limits.RenderExpired:
            raise
        except Exception as exc:
            if worker is not None:
                _cut_phase(cut["id"], "ready")
                raise
            job["quality_error"] = friendly_error(exc)
        finally:
            _shot_phase(job, "render", time.monotonic() - started)
        if not job.get("quality_error"):
            _cut_phase(cut["id"], "generated")
            comfy_client.trace("shot-pass", time.monotonic() - started, f"cuts {[cut['id']]}, attempt 1")
        if on_ready:
            with save_lock: on_ready(job)

    render_workers.distribute(jobs_, render, render, **({"refill": refill} if refill else {}))


def run_ltx_checked(jobs_: list[dict], fast: bool, on_checked=None, refill=None) -> None:
    """Offline regression/diagnostic path only: inspect and retry failed shots.

    Each ComfyUI request still renders one clip (same VRAM and sampling settings).
    The host groups vision checks except for at-risk dialogue and time spent waiting
    for a LAN worker. No clip is published until its existing checks pass.
    """
    pending = jobs_
    attempts = {}
    stream_checks = bool(refill and not comfy_client.is_background() and render_workers.addresses())
    for attempt in range(3):
        follow_limits.check()
        first_host_retry = attempt > 0
        completed = deque()
        ready = deque()
        inspected = set()
        first_check = True

        def render(job, worker=None):
            nonlocal first_host_retry, first_check
            follow_limits.check()
            cid = job["cut"]["id"]
            previous = attempts.get(cid, 0)
            if not comfy_client.is_background():
                c = job['cut']
                suffix = f" · 재시도 {previous + 1}/3" if previous else ''
                device = str(worker.http.base_url).rstrip('/') if worker else 'host'
                phase = "retry_generate" if worker is None and (first_host_retry or previous and attempt == 0) else "generate"
                if worker is None:
                    first_host_retry = False
                _cut_phase(c['id'], phase, device, job.get('duration_sec'))
                set_stage(c['project_id'], f"{c['position'] + 1}번 컷 · 영상 생성 중{suffix}")
            started = time.monotonic()
            try:
                if worker is None:
                    run_ltx_batch([job], fast=fast)
                    first_check = True
                else:
                    run_ltx_batch([job], fast=fast, worker=worker)
                attempts[cid] = previous + 1
                _cut_phase(cid, 'generated')
            except follow_limits.RenderExpired:
                raise
            except Exception as exc:
                if worker is not None:
                    _cut_phase(job['cut']['id'], 'ready')
                    raise  # the dispatcher returns this cut to the host
                job['quality_error'] = friendly_error(exc)
            finally:
                _shot_phase(job, 'render', time.monotonic() - started)
                comfy_client.trace('shot-pass', time.monotonic() - started,
                                   f"cuts {[job['cut']['id']]}, attempt {previous + 1}")
            if stream_checks and attempt == 0 and not job.get("quality_error"):
                completed.append(job)

        def inspect(job):
            nonlocal first_check
            follow_limits.check()
            if job.get('quality_error'):
                return None
            if not job["dest"].exists():
                job['quality_error'] = '생성된 영상 파일을 찾을 수 없어요'
                return None
            started = time.monotonic()
            problem = ""
            check_phase = "first_inspect" if first_check else "inspect"
            _cut_phase(job["cut"]["id"], check_phase)
            first_check = False
            try:
                jumped = _jumped(job)
                if job.get("directed") and not jumped:
                    if not comfy_client.is_background():
                        set_stage(job["project"]["id"], f"{job['cut']['position'] + 1}번 컷 · 시선과 대화 장면 확인 중")
                    problem = follow_direction.gaze_problem(job, _HEAD_SEC, _AUDIO_ADVANCE)
                    if not comfy_client.is_background():
                        _record_phase(check_phase, time.monotonic() - started)
            except follow_limits.RenderExpired:
                raise
            except Exception as exc:
                job["quality_error"] = f"대화 장면 검사 실패: {exc}"
                return None
            finally:
                _shot_phase(job, 'check', time.monotonic() - started)
            if not jumped and not problem:
                if job.get("eyes_corrected") and job.get("clear_eyeline"):
                    Path(job["source_image"]).with_suffix(".eyeline-ok").touch()
                if on_checked:
                    on_checked(job)
                return None
            comfy_client.trace('shot-reject', 0,
                               f"cut {job['cut']['id']}, attempt {attempts[job['cut']['id']]}: {problem or '원본 구도에서 장면이 튐'}")
            if attempts[job['cut']['id']] >= 3:
                job["quality_error"] = f"장면을 다시 만들어 주세요 ({problem or '원본 구도에서 장면이 튐'})."
                return None
            job['retry_reason'] = problem or '원본 구도에서 장면이 튐'
            _cut_phase(job['cut']['id'], 'repair_wait' if problem in _EYE_REPAIRS else 'retry_ready')
            return problem

        def correct(job, problem):
            started = time.monotonic()
            try:
                _cut_phase(job['cut']['id'], 'repair' if problem in _EYE_REPAIRS else 'retry_ready')
                if not comfy_client.is_background():
                    set_stage(job['project']['id'], f"{job['cut']['position'] + 1}번 컷 · 검사 결과에 따라 장면 보정 중")
                _repair_dialogue_shot(job, problem, attempts[job['cut']['id']] - 1)
                _cut_phase(job['cut']['id'], 'retry_ready')
                return True
            except follow_limits.RenderExpired:
                raise
            except Exception as exc:
                job['quality_error'] = f'대화 장면을 보정하지 못했어요: {exc}'
            finally:
                _shot_phase(job, 'correct', time.monotonic() - started)

        def inspect_ready(idle):
            # Only the host calls Ollama. Inspect short or densely spoken lines early, and
            # use host idle time for the remaining checks while the LAN card is sampling.
            while completed:
                ready.append(completed.popleft())
            # A repaired clip still gets the full check before saving. With more LTX work
            # ready, keep the sampler loaded and verify this second take in the next vision pass.
            job = next((j for j in ready if attempts[j["cut"]["id"]] == 1 and
                        render_workers.needs_early_speech_check(j)), None)
            if job is None:
                if not idle or not ready:
                    return False
                job = ready[0]
            ready.remove(job)
            cid = job["cut"]["id"]
            problem = inspect(job)
            if problem is not None and correct(job, problem):
                render(job)
            else:
                inspected.add(cid)
            return True

        if refill and attempt == 0:
            options = {}
            if stream_checks:
                rates = _phase_rates()
                def check_backlog():
                    count = len(completed) + len(ready)
                    if not count:
                        return 0.
                    first = rates["first_inspect"] if first_check else rates["inspect"]
                    return first + (count - 1) * rates["inspect"]
                options = {"inspect_ready": inspect_ready, "check_backlog": check_backlog}
            render_workers.distribute(pending, render, render, refill=refill, **options)
        else:
            render_workers.distribute(pending, render, render)
        repairs = []
        for job in pending:
            if job["cut"]["id"] in inspected:
                continue
            problem = inspect(job)
            if problem is not None:
                repairs.append((job, problem))
        # Group any remaining GPU edits after the vision pass.
        again = [job for job, problem in repairs if correct(job, problem)]
        if not again:
            return
        pending = again


def _shot_phase(job: dict, phase: str, elapsed: float) -> None:
    times = job.setdefault('phase_seconds', {})
    times[phase] = times.get(phase, 0.) + elapsed
    comfy_client.trace('shot-' + phase, elapsed, f"cut {job['cut']['id']}")


_EYE_REPAIRS = {"카메라를 계속 바라봄", "대화 상대의 반대쪽을 바라봄", "대화 상대의 반대쪽으로 고개를 돌림"}


def _repair_dialogue_shot(job: dict, problem: str, attempt: int) -> None:
    cut = job['cut']
    if (job.get('retry_reason') == '원본 구도에서 장면이 튐' and job.get('directed') and
            not job.get('two_shot') and not cut.get('ltx_prompt') and
            cut.get('camera') == 'push_in' and cut.get('framing') == 'closeup'):
        # The 1493/5 retries kept the same "face filling" cue through three visible jump cuts.
        # Replace just the generated camera line. Preserve user-authored text and the selected move.
        original = 'camera: ' + CAMERAS['push_in'][0].removeprefix('Camera: ').rstrip('.') + ', ' + FRAMINGS['closeup'][2]
        revised = ("camera: head-and-shoulders from the supplied viewpoint; a slight, steady push-in "
                   "keeps the whole head and the same background landmarks visible")
        job['prompt'] = '\n'.join(revised if part == original else part for part in job['prompt'].split('\n'))
    if problem in _EYE_REPAIRS:
        if not comfy_client.is_background():
            c = job['cut']
            set_stage(c['project_id'], f"{c['position'] + 1}번 컷 · 대화 상대를 향하도록 시선을 보정하는 중")
        job["eye_pass"] = attempt + 1
        side = job['cut'].get('look') or 'right'
        wrong_end = problem == "대화 상대의 반대쪽으로 고개를 돌림" and not job.get('two_shot')
        # 1285/6: both corrected first frames already faced left. Repair the motion that turned away.
        still = Path(job["source_image"])
        if not (wrong_end and still.is_file() and _still_side(still) == side):
            job["source_image"] = _dialogue_eyes(job, generate=True)
            job["eyes_corrected"] = True
        if wrong_end:
            cue = (f" The nose stays angled toward screen-{side} through the final frame. The expression "
                   "changes through the brows and cheeks while the lips articulate the supplied recording.")
            if cue not in job["prompt"]:
                job["prompt"] += cue
        if not job.get("two_shot"):
            # A strong repeated still froze the lips through a spoken 1.4s cut.
            if (job['cut'].get('line') or '').strip():
                job['pin_end'] = False if job.get('mouth_retry') else min(float(job.get('pin_end') or .15), .15)
            else:
                job["pin_end"] = max(float(job.get("pin_end") or 0), .4)
    if problem == "고정 카메라가 배우에게 크게 다가감":
        job["pin_end"] = .68
    if problem == "얼굴 클로즈업에서 고개가 크게 꺾임":
        job["pin_end"] = .4
    if problem == "대화 중 얼굴이 화면 밖으로 벗어남":
        job["pin_end"] = max(float(job.get("pin_end") or 0), .45)
        job["prompt"] += (" The actor's feet remain planted, with the face fully inside the picture through "
                          "the final frame. The head keeps its height and the same conversational eyeline; "
                          "the small gesture settles in place.")
    if problem == "목소리가 나오는데 입이 움직이지 않음":
        job["pin_end"] = False
        job['mouth_retry'] = True
        # The audio guide already contains the exact dialogue. On 1508/8 the generator
        # painted the quoted retry dialogue onto the backdrop. Give it an acting cue only.
        cue = ("The visible actor speaks in time with the supplied recording. The lips separate for the vowels "
               "and meet briefly for consonants; the jaw moves until the voice stops. ")
        if job.get('directed') and not job.get('two_shot') and not cut.get('ltx_prompt'):
            # 1523/6 kept the same clenched-jaw direction through all three actual failures.
            # Keep the frustrated brow and gesture. Only rewrite the automatic acting text,
            # never the user's prompt or the scene, character, audio and camera sections.
            first, sep, rest = job["prompt"].partition("\n")
            first = re.sub(r"(\bfurrowed brow) and a tense jaw\b", r"\1", first, flags=re.I)
            if _SPEAKING_CUE in first:
                first = first.replace(_SPEAKING_CUE, cue, 1)
            job["prompt"] = first + sep + rest
        if cue not in job["prompt"]:
            job["prompt"] = cue + job["prompt"]
    job["seed"] = (int(job["seed"] or 0) + 7919) % 2 ** 48
    job["stage"]["recut"] = True


def cut_signature(cut: dict) -> tuple:
    """What the user can change on a cut; a clip made with other values is stale."""
    # cast_id2 is stored as dialogue context even on single shots. Swapping that unseen
    # listener must not throw away this actor's finished clip (1125 chapter 1).
    return tuple(None if k == 'cast_id2' and (cut.get('people') or 1) < 2 else cut.get(k) for k in _SIG_FIELDS)


def _changed_during_render(job: dict) -> bool:
    cut = job["cut"]
    now = db.get_follow_cut(cut["id"])
    if not now or cut_signature(now) != cut_signature(cut):
        if now:
            changed = [k for k, old, new in zip(_SIG_FIELDS, cut_signature(cut), cut_signature(now)) if old != new]
            comfy_client.trace('stale-cut', 0, f"cut {cut['id']}: changed {','.join(changed)}")
        return True
    changed = job.get("neighbours") is not None and job["neighbours"] != follow_direction.dialogue_continuity(
        cut, db.list_follow_cuts(cut["project_id"]))
    if changed:
        comfy_client.trace('stale-cut', 0, f"cut {cut['id']}: adjacent words or speaker continuity changed")
    return changed


def _remake(cut_id: int) -> dict:
    """The cut changed while its clip was being made: that clip is stale, so queue the cut again.
    It used to drop back to "아직 안 만듦" silently, which looked like the button had done nothing."""
    from app import render_queue
    row = db.update_follow_cut(cut_id, status="pending", clip_path=None, render_sec=None)
    render_queue.enqueue(cut_id, "cut")
    return row


_EDIT_CPU = ProcessPoolExecutor(max_workers=1)


def _encode_job(job, dest):
    # A fixed camera does not mean a fixed body. Keep every pixel of the performance together.
    return _encode_cut(job["dest"],job["clip_len"],dest,job.get("voice"), picture_head=_picture_head(job))


def _picture_head(job):
    cut = job.get("cut") or {}
    if job.get("voice") and (cut.get("line") or "").strip() and (cut.get("people") or 1) == 1:
        return 1/24  # retain two extra raw frames; keep both ends of the clean recording in place
    return _HEAD_SEC


def _finish_cut(job: dict, started: float) -> dict:
    """Trim the rendered clip to its exact length and store it on the cut."""
    follow_limits.check()
    if job.get("quality_error"):
        _drop_job_files(job)
        raise ValueError(job["quality_error"])
    cut, project = job["cut"], job["project"]
    cut_id = cut["id"]
    pdir = project_dir(project["id"])
    dest = pdir / f"cut{cut['position']:02d}_{cut_id}_{uuid4().hex[:8]}.mp4"
    _encode_job(job, dest)
    if job.get("cache_key"):
        _store_clip(job["cache_key"], dest, job["clip_len"])
    job["dest"].unlink(missing_ok=True)
    job["track"].unlink(missing_ok=True)
    if job.get("voice"):
        job["voice"].unlink(missing_ok=True)
    if _changed_during_render(job):
        dest.unlink(missing_ok=True)  # edited while it rendered
        return _remake(cut_id)
    total = round(time.monotonic() - started, 1)
    stage = dict(job["stage"])
    stage["other"] = round(max(0.0, total - sum(v for v in stage.values() if not isinstance(v, bool))), 1)
    _log_prompt(job, rel(dest), cached=False)
    follow_limits.check()
    return db.update_follow_cut(cut_id, clip_path=rel(dest), clip_sec=round(job["clip_len"], 2),
                                render_sec=total, timing=json.dumps(stage),
                                status="done", error_message=None)


CUT_RENDER_START: dict[int, float] = {}


# Cancel (routes/follow.py /cancel) bumps the run's number here. A render job started before it stops at its next cut
# and does not write over the cuts any more. Test 2026-10-18 (S11): after 취소, the old job went on making cuts 3-8,
# marked cut 2 as failed when its interrupted job came back, and "전부 만들기" pressed again was ignored as already running.
RENDER_EPOCH: dict[int, int] = {}


def cancel_renders(pid: int) -> None:
    RENDER_EPOCH[pid] = RENDER_EPOCH.get(pid, 0) + 1


def render_epoch(pid: int) -> int:
    return RENDER_EPOCH.get(pid, 0)


def render_cut_batch(cut_ids: list[int], batch_size: int = 1,
                     epoch: int | None = None, take_more=None) -> dict:
    """Render a project's cuts, voices already made. One cut per GPU job: measured
    2026-09-23 on the same 8-cut HQ run, one at a time took 644s (first cut after 148s) and 4 per job
    651s (first cut after 346s) -- no faster, and nothing to watch for six minutes.
    batch_size groups preparation, not GPU sampling or model settings.
    The batch keeps the card from its first cut to its last (comfy_client.render_session)."""
    with comfy_client.render_session():
        try:
            return _render_cut_batch(cut_ids, batch_size, epoch, take_more)
        finally:
            for cid in cut_ids:
                _CUT_PHASES.pop(cid, None)


def _render_cut_batch(cut_ids: list[int], batch_size: int, epoch: int | None, take_more=None) -> dict:
    done = 0
    first = db.get_follow_cut(cut_ids[0]) if cut_ids else None
    run_id = first["project_id"] if first else 0
    ep = render_epoch(run_id) if epoch is None else epoch
    live = lambda: render_epoch(run_id) == ep  # noqa: E731 -- False once the run was cancelled after this job began
    for start in range(0, len(cut_ids), batch_size):
        if not live():
            return {"cancelled": True, "done": done}
        if start:
            comfy_client.let_urgent_through()  # a background picture / ✨ the user is waiting on goes now
        # a cut cancelled (or already made) since it was queued is left alone
        chunk = [i for i in cut_ids[start:start + batch_size]
                 if (c := db.get_follow_cut(i)) and c["status"] in ("queued", "rendering")]
        if not chunk:
            continue
        first_c = db.get_follow_cut(chunk[0])
        pid = first_c["project_id"] if first_c else None
        if pid and over_deadline(pid):  # see begin_work
            stop_for_timeout(pid, cut_ids)
            return {"error": "예상 시간을 크게 넘겨 종료되었습니다", "done": done}

        started = time.monotonic()

        def prepare(ids):
            nonlocal done
            for cid in ids:
                CUT_RENDER_START[cid] = time.time()
                _cut_phase(cid, "prepare")
                db.update_follow_cut(cid, status="rendering", error_message=None)
                c0 = db.get_follow_cut(cid)
                if c0:
                    set_stage(c0["project_id"], f"{c0['position'] + 1}번 컷 인물 사진·목소리 준비 중")
                try:
                    job = _prepare_cut(cid)
                    job["cache_key"] = clip_cache_key(job)
                    # only wait for a clip the ahead-of-time pass is making ON the card right now: one that is still
                    # waiting for its turn waits for this batch, and both waiting on each other hung for 15 min
                    if job["cache_key"] in _MAKING and comfy_client.lock_owner() not in (None, threading.get_ident()):
                        set_stage(c0["project_id"], f"{c0['position'] + 1}번 컷: 미리 만들던 영상이 곧 끝나요")
                        wait_if_making(job["cache_key"])
                    hit = cached_clip_for_job(job["cache_key"], job)
                    if hit:
                        CUT_RENDER_START.pop(cid, None)
                        _finish_from_cache(job, hit, started)
                        done += 1
                        continue
                    _cut_phase(cid, 'ready')
                    yield job
                except Exception as exc:  # noqa: BLE001
                    CUT_RENDER_START.pop(cid, None)
                    if live():  # after a cancel the cut belongs to the next job
                        db.update_follow_cut(cid, status="error", clip_path=None, clip_sec=None, error_message=friendly_error(exc))

        def refill():
            if not live():
                return []
            follow_limits.check()
            claimed = take_more(pid)
            cut_ids.extend(claimed)
            return prepare([cid for cid in claimed if (row := db.get_follow_cut(cid)) and row["status"] == "queued"])

        jobs_ = list(prepare(chunk))
        if take_more and not jobs_:
            jobs_.extend(refill())
        if not jobs_:
            continue
        def finish_ready(job):
            nonlocal done
            cid = job['cut']['id']
            if not live():
                _drop_job_files(job)
                job['finished'] = True
                return
            CUT_RENDER_START.pop(cid, None)
            job['stage']['video'] = round(sum(job.get('phase_seconds', {}).values()), 1)
            job['own_start'] = time.monotonic() - sum(v for v in job['stage'].values() if not isinstance(v, bool))
            try:
                save_started = time.monotonic()
                _cut_phase(cid, "save")
                _finish_cut(job, job['own_start'])
                if not comfy_client.is_background():
                    _record_phase("save", time.monotonic() - save_started)
                done += 1
            except follow_limits.RenderExpired:
                raise
            except Exception as exc:
                if live():
                    db.update_follow_cut(cid, status='error', clip_path=None, clip_sec=None, error_message=friendly_error(exc))
            job['finished'] = True
        try:
            nums = [j["cut"]["position"] + 1 for j in jobs_]
            set_stage(jobs_[0]["project"]["id"],
                      f"{len(nums)}컷 영상 생성 중" if len(nums) > 1
                      else f"영상 만드는 중 ({nums[0]}번 컷)")
            run_ltx_once(jobs_, fast=bool(jobs_[0]["project"].get("fast_preview", 1)), on_ready=finish_ready,
                            **({"refill": refill} if take_more else {}))
        except Exception as exc:  # noqa: BLE001
            for job in jobs_:
                if job.get('finished'):
                    continue  # preserve clips already inspected and saved before a later failure
                cid = job["cut"]["id"]
                CUT_RENDER_START.pop(cid, None)
                if live():  # a job interrupted by 취소 comes back as an error: not this cut's fault
                    db.update_follow_cut(cid, status="error", clip_path=None, clip_sec=None, error_message=friendly_error(exc))
            continue
        for job in jobs_:
            if not job.get('finished'):
                finish_ready(job)
    return {"rendered": done}


def _reference_still(project: dict, cut: dict, cast: dict, character: dict | None) -> Path:
    """Use the actual reference layout rather than inventing a new portrait from a face photo."""
    if not character or not cut.get("ref_clip_path"):
        raise ValueError("원본 구도 재현에는 컷 원본과 인물 사진이 필요합니다")
    clip = MEDIA_DIR / cut["ref_clip_path"]
    second = db.get_follow_cast(cut["cast_id2"]) if cut.get("cast_id2") and cut.get("people", 1) >= 2 else None
    ch2 = db.get_character(second["character_id"]) if second and second.get("character_id") else None
    prompt = (
        "Edit image 1, a film still. Keep its camera angle, shot size, perspective, room layout, "
        "subject positions, body poses, gaze directions and background people. Replace only the main "
        f"speaker ({_who(character)}) with the identity in image 2, wearing {cast.get('costume') or 'the same clothes'}. "
        "Keep the original size of each person in the frame. Keep the whole room visible in wide shots. "
        "Remove the overlaid subtitles and caption boxes. Preserve natural photographic lighting."
    )
    if ch2:
        prompt += (f" Replace the main conversation partner ({_who(ch2)}) with the identity in image 3, "
                   f"wearing {second.get('costume') or 'the same clothes'}. Keep both main people in their original positions.")
    else:
        prompt += " Image 3 repeats the speaker identity reference."
    digest = hashlib.sha256(b"reference-layout-v1" + clip.read_bytes() + prompt.encode("utf-8"))
    for ch in (character, ch2):
        if ch:
            digest.update((MEDIA_DIR / ch["image_path"]).read_bytes())
    key = digest.hexdigest()
    _SHARED_STILLS.mkdir(parents=True, exist_ok=True)
    dest = _SHARED_STILLS / f"reference_{key}.png"
    if dest.exists():
        return dest
    frame = _SHARED_STILLS / f"reference_{key}_source.png"
    _ff(["-i", str(clip), "-frames:v", "1", str(frame)])
    graph = copy.deepcopy(_COMPOSE_TEMPLATE)
    graph["41"]["inputs"]["image"] = comfy_client.copy_to_comfy_input(frame)
    graph["83"]["inputs"]["image"] = comfy_client.copy_to_comfy_input(face_tile(character))
    graph["195"]["inputs"]["image"] = comfy_client.copy_to_comfy_input(face_tile(ch2 or character))
    graph["170:151"]["inputs"]["prompt"] = prompt
    graph["170:149"]["inputs"]["prompt"] = "distorted face, duplicated main subject, changed camera angle, changed composition"
    graph["170:169"]["inputs"]["seed"] = int(key[:12], 16)
    graph["170:168"]["inputs"]["value"] = True
    outputs = comfy_client.run_prompt_and_wait(graph, timeout=600, poll_interval=2)
    comfy_client.save_output_to(outputs, dest, media_keys=["images", "image"])
    _remember_still(dest)
    return dest


def _source_frame(project: dict, cut: dict, cast: dict, character: dict | None) -> Path:
    """The single speaker's first frame; their conversation partner stays off-screen.
    (두 화자 8컷 테스트 runs are the one exception: both people are in the frame.)"""
    if (cut.get("people") or 1) != 1 and not project.get("duo"):
        raise ValueError("한 화면에는 한 명만 나올 수 있어요")
    if project.get("match_reference"):
        return _reference_still(project, cut, cast, character)
    framing = cut.get("framing") or "medium"
    if not project.get("use_still", 1):
        return photo_as_frame(character)
    p_eff = dict(project)
    if cut.get("background_id") is not None:
        p_eff["background_id"] = cut["background_id"]
    if cut.get("setting"):
        p_eff["setting"] = cut["setting"]
    if (cut.get("people") or 1) >= 2 and cut.get("cast_id2"):
        other = db.get_follow_cast(cut["cast_id2"])
        if other:
            return ensure_pair_still(p_eff, cast, other, framing, look=cut.get("look") or "right")
    still = ensure_still(p_eff, cast, framing)
    if _still_alone(still) is False:
        # this person shows up twice (or with somebody else) in the picture LTX would start from: throw it away --
        # here, in the shared cache, and the medium picture a wide / close-up was made from -- and draw it again
        comfy_client.trace("still", 0.0, f"dropped before LTX (not alone): {still.name}")
        _drop_still(p_eff, cast, framing)
        still = ensure_still(p_eff, cast, framing)
    return still


def _still_dest(project: dict, cast: dict, framing: str) -> Path:
    return project_dir(project["id"]) / (f"still_cast{cast['id']}_{_who_key(cast)}_{_shot_key(framing, project)}"
                                         f"_{_place_key(project)}.png")


def _drop_still(project: dict, cast: dict, framing: str) -> None:
    for fr_ in {framing, "medium"}:
        shared = _shared_still(f"s{_who_key(cast)}_{_shot_key(fr_, project)}", project)
        for p in (_still_dest(project, cast, fr_), shared):
            for f in (p, _face_file(p), _verdict_file(p)):
                f.unlink(missing_ok=True)
        db.delete_follow_still(shared.stem)


def friendly_error(exc: Exception) -> str:
    """Say what actually went wrong. A bare WinError 10061 just reads as noise."""
    text = str(exc)
    if "10061" in text or "Connection refused" in text or "ConnectError" in text:
        return "영상 프로그램(ComfyUI)이 꺼져 있습니다. ComfyUI를 켠 뒤 다시 만들어 주세요."
    if "out of memory" in text.lower() or "OutOfMemory" in text:
        return ("그래픽카드 메모리가 부족했습니다. 잠시 후 다시 만들거나, 고화질 대신 빠른 렌더로 만들어 주세요.")
    if "timed out" in text.lower():
        return "ComfyUI가 너무 오래 응답하지 않아 이 컷을 멈췄습니다. 잠시 후 다시 만들어 주세요."
    # ComfyUI's own answers used to reach the cut card as a page of JSON (runs 212, 241; 2026-10-31)
    if "value_not_in_list" in text or "prompt_outputs_failed_validation" in text:
        files = sorted(set(re.findall(r"'([^'/\\]+\.(?:safetensors|gguf|ckpt|pt))' not in", text)))
        return ("ComfyUI에 필요한 모델 파일이 없습니다" + (f" ({', '.join(files)})" if files else "")
                + ". 모델을 넣고 ComfyUI를 다시 켠 뒤 다시 만들어 주세요.")
    if "execution_interrupted" in text:
        return "만드는 도중에 멈췄습니다 (취소되었거나 ComfyUI가 다시 시작됨). 다시 만들어 주세요."
    if text.startswith("ComfyUI job ") and "{'status_str'" in text:
        return "ComfyUI에서 이 컷을 만들다 오류가 났습니다. 다시 만들어 주세요."
    return text


def render_cut(cut_id: int) -> dict:
    """One cut on its own ("이 컷 만들기"): the same steps as a whole run, so it uses the clip cache too."""
    cut = db.get_follow_cut(cut_id)
    try:  # the people of this cut's whole place group in one go (see place_group_ids)
        prewarm_stills(cut["project_id"], only=place_group_ids([cut]))
    except Exception:  # noqa: BLE001 - only a speed-up; _prepare_cut draws its own still
        pass
    with comfy_client.render_session():
        try:
            prewarm_voices(cut["project_id"], only=[cut_id])
        except Exception:  # noqa: BLE001 - only a speed-up; _prepare_cut makes the voice itself
            pass
        render_cut_batch([cut_id])
    return db.get_follow_cut(cut_id)


def place_group_ids(cuts: list[dict]) -> list[int]:
    """These cuts plus the unmade cuts that share their place (BG_GROUP). Cut by cut ("만들고 다음 컷"), each cut drew
    only its own person, so the picture model came back for the next cut of the same place, between two video jobs."""
    ids = {c["id"] for c in cuts}
    for c in cuts:
        ids.update(x["id"] for x in bg_group_cuts(c) if x["cast_id"] and not x["clip_path"])
    return sorted(ids)


def cut_ready_clip(cut_id: int) -> str | None:
    """If this cut already has a pre-made or cached clip ready, return its media-relative path."""
    try:
        c = db.get_follow_cut(cut_id)
        if not c:
            return None
        job = _prepare_cut(cut_id)
        if not job:
            return None
        key = clip_cache_key(job)
        hit = cached_clip_for_job(key, job)
        if hit and (MEDIA_DIR / hit["path"]).exists():
            return rel(MEDIA_DIR / hit["path"])
    except Exception:
        return None
    return None


# ---------------------------------------------------------------- assembly

# 0 = hard cuts. A 3-frame dissolve (held last frame + fade) read as a stutter at every cut ("편집이
# 어색함", 2026-09-22); the original sketch cuts hard, and the frozen first frames are gone now instead.
_XFADE_SEC = 0.0
_AFADE_SEC = 0.012  # per-clip audio fade in/out: no click where two clips meet


def _picture_len(clip: Path) -> float:
    """Seconds of picture in a clip (its frames at 24 fps); the file length when the frames cannot be counted."""
    out = subprocess.run([FFPROBE_PATH, "-v", "error", "-select_streams", "v:0", "-count_packets", "-show_entries",
                          "stream=nb_read_packets", "-of", "csv=p=0", str(clip)], capture_output=True, text=True).stdout
    try:
        return int(out.strip().split(",")[0]) / 24
    except ValueError:
        return probe_duration(clip)


def compare_cuts(ref: Path, final: Path, cuts: list[dict], durs: list[float], compare: Path) -> None:
    """Match the reference shot boundaries to the actual frames of the finished, narrated cuts."""
    n = len(cuts)
    source = "[0:v]fps=24,scale=-2:540,setsar=1,format=yuv420p"
    labels = "".join(f"[s{i}]" for i in range(n))
    chains = [source + (f",split={n}" if n > 1 else "") + labels]
    for i, (cut, seconds) in enumerate(zip(cuts, durs)):
        first = max(0, round(cut["start_sec"] * 24))
        end = max(first + 1, round(cut["end_sec"] * 24))
        frames = max(1, round(seconds * 24))
        chains.append(f"[s{i}]trim=start_frame={first}:end_frame={end},settb=1/24000,"
                      f"setpts=(PTS-STARTPTS)*{frames}/{end-first},fps=24,"
                      f"tpad=stop_mode=clone:stop={frames},trim=end_frame={frames},setpts=PTS-STARTPTS[l{i}]")
    chains.append("".join(f"[l{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=0,settb=1/24,setpts=N[l]")
    chains += ["[1:v]scale=-2:540,setsar=1,fps=24,format=yuv420p[r]", "[l][r]hstack=shortest=1[v]"]
    _ff(["-i", str(ref), "-i", str(final), "-filter_complex", ";".join(chains),
         "-map", "[v]", "-map", "1:a", "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
         "-c:a", "copy", "-movflags", "+faststart", str(compare)], timeout=180)


def _continues_picture(left, right):
    return bool(left.get("cast_id") and all(c.get("line") and (c.get("people") or 1)==1 and
                (c.get("camera") or "locked")=="locked" for c in (left,right))
                and all(left.get(k)==right.get(k) for k in ("cast_id","background_id","setting","framing","look")))


def assemble(project: dict, cuts: list[dict]) -> tuple[str, str]:
    with ExitStack() as cleanup:
        return _assemble(project,cuts,cleanup)


def _assemble(project,cuts,cleanup):
    """Join the finished clips, keeping their voice timing, then align the reference to each cut."""
    started = time.monotonic()
    pdir = project_dir(project["id"])
    clips = [MEDIA_DIR / c["clip_path"] for c in cuts]
    # each clip takes exactly its PICTURE's length, and its sound is padded with silence to that length: a clip's
    # picture is whole frames (1.334 s -> 33 frames = 1.375 s) while its sound is not, and joining both at the file
    # length left every such sound short -- the next cut's voice started early, 83 ms ahead of the lips by cut 6
    # (user: "립싱크 약간 오류", 2026-10-28)
    durs = [_picture_len(c) for c in clips]
    w, h = 1280, 720
    n = len(clips)
    x = _XFADE_SEC if _XFADE_SEC and n > 1 and min(durs) > 3 * _XFADE_SEC else 0.0
    inputs: list[str] = []
    chains = []
    for i, (c, d) in enumerate(zip(clips, durs)):
        inputs += ["-i", str(c)]
        frames = max(1, round(d * 24))
        samples = frames * 2000  # 48000 / 24 exactly; decimal durations accumulated at the joins
        fade = round(_AFADE_SEC * 48000)
        hold = f",tpad=stop_mode=clone:stop_duration={x:.3f}" if x and i < n - 1 else ""
        chains.append(f"[{i}:v]scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,"
                      f"setsar=1,fps=24,format=yuv420p,trim=end_frame={frames},setpts=PTS-STARTPTS{hold}[v{i}]")
        chains.append(f"[{i}:a]aresample=48000,aformat=channel_layouts=stereo,apad=whole_len={samples},"
                      f"atrim=end_sample={samples},asetpts=PTS-STARTPTS,"
                      f"afade=t=in:ss=0:ns={fade},afade=t=out:ss={max(0, samples-fade)}:ns={fade}[a{i}]")
    if x:
        prev, offset = "v0", 0.0
        for i in range(1, n):
            offset += durs[i - 1]
            out = "v" if i == n - 1 else f"x{i}"
            chains.append(f"[{prev}][v{i}]xfade=transition=fade:duration={x:.3f}:offset={offset:.3f}[{out}]")
            prev = out
    else:
        # Replace the two silent release frames, never overlap/truncate the next line or move its onset.
        # Camera/actor changes keep the original hard cut. The archive still contains all individual cuts.
        for i in range(n-1):
            if not _continues_picture(cuts[i],cuts[i+1]) or min(durs[i:i+2])<.25: continue
            bridge=pdir/f"join_{uuid4().hex}.mp4"
            cleanup.callback(bridge.unlink,missing_ok=True)
            joined=_EDIT_CPU.submit(dialogue_finish.bridge,clips[i],clips[i+1],bridge,str(FFMPEG_PATH)).result(timeout=follow_limits.remaining(45))
            if not joined: continue
            stream=len(inputs)//2
            inputs.extend(["-i",str(bridge)])
            tag=f"[v{i}]"
            chains[2*i]=chains[2*i].removesuffix(tag)+f",trim=end_frame={round(durs[i]*24)-2}[pre{i}]"
            chains.append(f"[{stream}:v]scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=24,format=yuv420p,setpts=PTS-STARTPTS[bridge{i}]")
            chains.append(f"[pre{i}][bridge{i}]concat=n=2:v=1:a=0{tag}")
        chains.append("".join(f"[v{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=0[v]")
    chains.append("".join(f"[a{i}]" for i in range(n)) + f"concat=n={n}:v=0:a=1[araw]")
    chains.append("[araw]aresample=48000,adeclick[a]")
    final = pdir / f"final_{uuid4().hex[:8]}.mp4"
    _ff([*inputs, "-filter_complex", ";".join(chains), "-map", "[v]", "-map", "[a]",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-c:a", "aac", "-movflags", "+faststart", str(final)], timeout=180)

    if not project.get("ref_video_path"):
        return rel(final), ""
    ref = MEDIA_DIR / project["ref_video_path"]
    compare = pdir / f"compare_{uuid4().hex[:8]}.mp4"
    compare_cuts(ref, final, cuts, durs, compare)
    _record_phase("assembly_per_sec", (time.monotonic() - started) / max(1., sum(durs)))
    return rel(final), rel(compare)


# ---------------------------------------------------------------- admin: import from a video page

def download_section(url: str, start: float, length: float, dest_dir: Path) -> Path:
    """Fetch only [start, start+length+1s] of a video page with yt-dlp (720p max) into dest_dir.
    The file name carries the page title after '__' so the project can be named after it."""
    try:
        import yt_dlp
        from yt_dlp.utils import download_range_func
    except ImportError as exc:
        raise RuntimeError("yt-dlp가 설치되어 있지 않습니다 (pip install yt-dlp)") from exc
    # yt-dlp's partial-download check looks for ffmpeg on PATH only, not at ffmpeg_location
    import os
    ff_dir = str(Path(FFMPEG_PATH).parent)
    if ff_dir.lower() not in os.environ.get("PATH", "").lower():
        os.environ["PATH"] = ff_dir + os.pathsep + os.environ.get("PATH", "")
    opts = {
        "format": "bv*[height<=720][ext=mp4]+ba[ext=m4a]/b[height<=720][ext=mp4]/b[height<=720]/b",
        "merge_output_format": "mp4",
        "outtmpl": str(dest_dir / "source__%(title).60B.%(ext)s"),
        "download_ranges": download_range_func(None, [(start, start + length + 1)]),
        "force_keyframes_at_cuts": True,
        "ffmpeg_location": str(Path(FFMPEG_PATH).parent),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.extract_info(url, download=True)
    files = sorted(dest_dir.glob("source__*.mp4")) or sorted(dest_dir.glob("source__*"))
    if not files:
        raise RuntimeError("다운로드된 파일을 찾지 못했습니다")
    return files[0]



# ---------------------------------------------------------------- read the original cut's acting

_EMOTION_TO_TONE = {
    "excited": "excited", "happy": "excited", "joyful": "excited", "eager": "excited",
    "annoyed": "annoyed", "irritated": "annoyed", "disgusted": "annoyed", "frustrated": "annoyed", "angry": "annoyed",
    "tired": "tired", "bored": "tired", "reluctant": "tired", "sleepy": "tired",
    "surprised": "surprised", "shocked": "surprised", "startled": "surprised",
    "playful": "aegyo", "pleading": "aegyo", "whiny": "aegyo", "cute": "aegyo",
    "neutral": "flat", "calm": "flat", "deadpan": "flat", "indifferent": "flat",
    "skeptical": "annoyed", "sulky": "tired",
}


# the vision model sometimes invents props (a "small black microphone" in a board-game cafe) or says the
# person looks at the camera; those clauses would be drawn, so they are dropped
_GESTURE_JUNK = re.compile(
    r"\b(microphone|mic|headset|guitar)\b|looking (directly )?at the camera|into the camera", re.I)


def describe_original_cut(clip: Path, line: str = "") -> dict | None:
    """Let the vision model watch two frames of the ORIGINAL cut and say how it is acted: which side
    the speaker looks toward, the emotion, and one concrete movement. This is what gets copied into
    the remake so each cut is acted like the source, not like a generic template."""
    import base64

    import httpx

    from app.config import OLLAMA_MODEL, OLLAMA_URL
    work = FOLLOW_DIR / "_describe"
    work.mkdir(parents=True, exist_ok=True)
    for f in work.glob("*.jpg"):
        f.unlink()
    try:
        dur = probe_duration(clip)
        for i, frac in enumerate((0.15, 0.5, 0.85)):
            _ff(["-ss", f"{dur * frac:.3f}", "-i", str(clip), "-frames:v", "1", "-vf", "scale=640:-2",
                 str(work / f"d{i}.jpg")])
        imgs = [base64.b64encode(f.read_bytes()).decode() for f in sorted(work.glob("*.jpg"))]
        said = f'While this shot plays, the person says (Korean): "{line}". ' if line else "The person does not speak here. "
        prompt = (
            "These are three frames (start, middle, end) of one short shot from a Korean comedy sketch. Comedians act "
            "big, so read the face carefully and do not answer neutral unless the face is truly blank. "
            + said +
            "Describe the MAIN person in the foreground. Answer JSON only:\n"
            '{"look": "left"|"right"|"camera"  (which side of the FRAME their eyes point toward),\n'
            ' "emotion": one of excited, annoyed, skeptical, disgusted, tired, sulky, surprised, pleading, playful, deadpan,\n'
            ' "gesture": "what the hands, arms, head or upper body do, one short English phrase, e.g. '
            "'waves one hand toward the shelves' or 'leans back and folds his arms'; empty string if they are still\",\n"
            ' "action": "one English sentence naming the facial expression AND the one clearest movement, e.g. '
            "'raises one eyebrow and tilts his chin up, unconvinced' -- concrete, no names\"}"
        )
        r = ollama_client.gemma_post(f"{OLLAMA_URL}/api/generate", timeout=180, json={
            "model": OLLAMA_MODEL, "stream": False, "think": False, "format": "json", "keep_alive": "2m",
            "prompt": prompt, "images": imgs})
        data = json.loads(r.json().get("response", "{}"))
    except Exception:  # noqa: BLE001
        return None
    look = data.get("look") if data.get("look") in ("left", "right") else None
    emotion = str(data.get("emotion", "")).lower().strip()
    action = str(data.get("action", "")).strip().rstrip(".")
    gesture = _clean_gesture(str(data.get("gesture", "")).strip().rstrip("."))
    action = _clean_gesture(action)
    # the user asked for gestures close to the original: keep the hands/arms/body move in the action line
    if gesture and gesture.lower() not in action.lower() and len(gesture) > 4:
        action = f"{action}, {gesture}" if action else gesture
    return {
        "look": look,
        "tone": _EMOTION_TO_TONE.get(emotion, ""),
        "emotion": emotion,
        "action": action,
    }


# ---------------------------------------------------------------- 예상 시간 (2026-10-05)
# The user: show how long making will take, and let it visibly grow (a new place: every still drawn again) or
# shrink (made ahead of time) while choosing. Per-piece times measured on this PC on 2026-10-03/05.
# 2026-10-07: the same numbers also drive the "남은 시간" of a running render. Before, the page counted 90 s per
# waiting cut and nothing else: pictures, voices and the final check were missing, so a 30 s run said 25.8 min and
# took 29.6, and when the final check re-made 2 cuts the bar went 23/23 -> 21/23 with the time jumping back up.
EST_STILL_SEC = 45  # one new still, drawn and checked together with the others (~40-50s)
EST_CLIP_SEC = {True: 35, False: 45}  # one cut's video, fast / high quality (32-36s actual measured on this PC)
EST_START_SEC = 20  # loading the models once
EST_VOICE_SEC = 5  # one line: gemma tidy-up + Qwen3-TTS take + Whisper check (cached lines are instant)
EST_CHECK_SEC = 20  # the final turned-away check: model swap ...
EST_CHECK_PER_CUT = 3.5  # ... + gemma looking at each new cut's middle / last frame and counting people (2026-10-22)
EST_REMAKE_SHARE = 0.07  # cuts the check makes again: 0-1 of 8, 0-2 of 16, 2-3 of 23 (2026-10-06/07)


def _still_ready(project: dict, cut: dict) -> bool:
    if project.get("match_reference") or not project.get("use_still", 1):
        return True  # no Qwen still for these
    cast = db.get_follow_cast(cut["cast_id"]) if cut.get("cast_id") else None
    if not cast:
        return True
    p_eff = dict(project)
    if cut.get("background_id") is not None:
        p_eff["background_id"] = cut["background_id"]
    if cut.get("setting"):
        p_eff["setting"] = cut["setting"]
    framing = cut.get("framing") or "medium"
    if _derive_shots(p_eff) and not ((cut.get("people") or 1) >= 2 and cut.get("cast_id2")):
        framing = "medium"
    if (cut.get("people") or 1) >= 2 and cut.get("cast_id2"):
        other = db.get_follow_cast(cut["cast_id2"])
        if other:
            left, right = (other, cast) if cut.get("look") == "left" else (cast, other)
            return _shared_still(_pair_key(left, right, framing), p_eff).exists()
    return _shared_still(f"s{_who_key(cast)}_{_shot_key(framing, p_eff)}", p_eff).exists()


def _stills_needed(project: dict, cuts: list[dict]) -> int:
    seen, stills = set(), 0
    for c in cuts:
        if not c.get("cast_id"):
            continue
        p_eff = dict(project)
        if c.get("background_id") is not None:
            p_eff["background_id"] = c["background_id"]
        if c.get("setting"):
            p_eff["setting"] = c["setting"]
        two = (c.get("people") or 1) >= 2 and c.get("cast_id2")
        k = (c["cast_id"], c.get("cast_id2") if two else None,
             "medium" if _derive_shots(p_eff) and not two else (c.get("framing") or "medium"),
             p_eff.get("background_id"), p_eff.get("setting"))
        if k not in seen:
            seen.add(k)
            stills += 0 if _still_ready(project, c) else 1
    return stills


def _direction_sec(project: dict, cuts: list[dict]) -> float:
    if not project.get("template_id") or project.get("is_template"):
        return 0.0
    return 8.0 * sum(1 for c in cuts if (c.get("ref_clip_path") or c.get("ref_thumb_path")) and not c.get("ltx_prompt"))


def _remaining(project, cuts, ready_ids=(), assembly_sec=0.):
    now = time.monotonic()
    rates = _phase_rates()
    fast = bool(project.get("fast_preview", 1))
    todo = [c for c in cuts if c.get("cast_id") and not c.get("clip_path")]
    ready = {cid for cid in ready_ids if cid not in _CUT_PHASES}
    waiting, running, preparation = [], [], []
    save_sec = 0.
    pose_seconds = 0.
    generated = 0
    for c in todo:
        if c["id"] in ready:
            continue
        phase, since, device, duration = _CUT_PHASES.get(c["id"], ("queued", now, "host", None))
        elapsed = max(0., now - since)
        if duration is None:
            duration = _render_len(c["end_sec"] - c["start_sec"] + _HEAD_SEC + _AUDIO_ADVANCE)
        cost = (2 + duration) / 4
        if phase in ("queued", "prepare"):
            preparation.append(c)
        if phase == "generate":
            running.append((device, cost, elapsed))
        elif phase in ("generated", "save"):
            generated += 1
        else:
            waiting.append(cost)
        if phase == "pose":
            pose_seconds += max(1., rates["pose"] - elapsed)
        save_sec += max(0., rates["save"] - elapsed) if phase == "save" else rates["save"]
    since = (RENDER_STAGE.get(project.get("id")) or {}).get("started")
    video, clip_rate, overrun = render_workers.generation_eta(fast, waiting, running, since=since)
    stills = _stills_needed(project, preparation)
    voices = direction = 0
    for c in preparation:
        cast = db.get_follow_cast(c["cast_id"])
        line = c.get("spoken_line") or c.get("line")
        if line and cast and cast.get("voice_id") and not cached_voice_line(line, cast["voice_id"], c.get("tone") or ""):
            voices += 1
        if (project.get("template_id") and not c.get("ltx_prompt") and
                (c.get("ref_clip_path") or c.get("ref_thumb_path")) and
                not any(part["key"] == "performance" for part in c.get("prompt_parts", []))):
            direction += 1
    ready_count = sum(c["id"] in ready for c in todo)
    before_video = bool(preparation) and not (running or generated)
    sec = (video + save_sec +
           pose_seconds + stills * EST_STILL_SEC + voices * EST_VOICE_SEC +
           direction * 8 + ready_count * 2 + (12 if before_video else 0) + assembly_sec)
    phase = "render"
    if overrun and not waiting:
        phase = "render_overrun"
    elif todo and not (waiting or running or ready_count):
        phase = "save"
    return {"sec": round(sec), "clip_sec": round(clip_rate), "stills": stills, "clips": len(todo) - ready_count,
            "ready": ready_count, "todo": len(todo), "fast": fast, "check": 0,
            "generated": generated, "inspecting": 0, "phase": phase}


def estimate_render(project: dict, ready_cut_ids: list[int], cuts=None) -> dict:
    cuts = db.list_follow_cuts(project["id"]) if cuts is None else cuts
    assembly = _assembly_estimate(cuts) if any(not c.get("clip_path") for c in cuts) else 0.
    return _remaining(project, cuts, ready_cut_ids, assembly)


# One fixed 15-minute deadline, persisted at the first render request, covers queueing through assembly.
# Only an explicit retry after an attempt ends starts a fresh budget (follow_limits).


def work_budget(project: dict, cut_ids: list[int]) -> float:
    """Normal seconds for these cuts: every still the run still lacks (a pass drawing them is waited on), plus
    their voices, directions and videos."""
    cuts = [c for c in (db.get_follow_cut(i) for i in cut_ids) if c and c.get("cast_id")]
    todo = [c for c in db.list_follow_cuts(project["id"]) if c["cast_id"] and not c["clip_path"]]
    fast = bool(project.get("fast_preview", 1))
    voices = sum(1 for c in cuts if (c.get("line") or "").strip())
    return (_stills_needed(project, todo) * EST_STILL_SEC + voices * EST_VOICE_SEC
            + len(cuts) * EST_CLIP_SEC[fast] + EST_START_SEC
            + _direction_sec(project, cuts))


def mark_work_started(pid: int, retry: bool = True) -> None:
    """The viewer's first 만들기 on this run: the run's time counts from here (shown on the page and in 내 영상 보기),
    plus bg_sec, the time spent drawing new places before it. It used to start when a place was picked, so run 303
    (2026-10-20) showed 45 min: 33 of them were the viewer looking around before pressing 만들기 (making took ~13)."""
    follow_limits.start(pid, retry=retry)
    p = db.get_follow_project(pid)
    if p and not p.get("is_template") and not p.get("work_started_at"):
        db.update_follow_project(pid, work_started_at=time.time())
    elif p and not p.get("is_template") and (p.get("total_sec") or _stale_clock(p)):
        # made again after it was finished: a new clock. Run 343 (finished 10-22, remade with new places 10-30)
        # showed "11725분" -- the time since its first 만들기 eight days before.
        db.update_follow_project(pid, work_started_at=time.time(), total_sec=None, bg_sec=0)


STALE_CLOCK_SEC = 3 * 3600


def _stale_clock(p: dict) -> bool:
    """A run left unfinished long ago and nothing of it is being made now: its clock is not this sitting's (2026-10-31:
    runs 291, 301, 393 were never finished; another 만들기 on them would have shown days as the time taken)."""
    if time.time() - (p.get("work_started_at") or time.time()) < STALE_CLOCK_SEC:
        return False
    return not any(c["status"] in ("queued", "rendering") for c in db.list_follow_cuts(p["id"]))


def mark_finished(pid: int) -> None:
    """The finished video is there: keep how long the whole run took (the first time it was finished)."""
    p = db.get_follow_project(pid)
    if p and p.get("work_started_at") and not p.get("total_sec"):
        db.update_follow_project(pid, total_sec=round(time.time() - p["work_started_at"] + (p.get("bg_sec") or 0), 1))


def begin_work(pid: int, cut_ids: list[int]) -> None:
    """Show this worker's stage with the original request's fixed deadline."""
    project = db.get_follow_project(pid)
    if not project:
        return
    normal = work_budget(project, cut_ids)
    now = time.time()
    st = RENDER_STAGE.setdefault(pid, {"started": now, "text": "준비 중"})
    st["deadline"] = project.get('render_deadline') or (st['started'] + follow_limits.LIMIT_SEC)
    st["normal"] = round(normal)


def extend_deadline(pid: int, sec: float) -> None:
    """The 15-minute limit includes background work and never slides forward."""
    return


def over_deadline(pid: int) -> bool:
    p = db.get_follow_project(pid)
    return bool(p and (p.get('render_error') or (p.get('render_deadline') and time.time() >= p['render_deadline'])))


def timeout_message(pid: int) -> str:
    st = RENDER_STAGE.get(pid) or {}
    used = (time.time() - st["started"]) / 60 if st.get("started") else 0
    normal = (st.get("normal") or 0) / 60
    return (f"시간 초과 오류: 보통 약 {normal:.0f}분이면 끝나는 작업이 {used:.0f}분이 지나도 끝나지 않아 "
            "비정상 지연으로 판단하고 안전하게 종료했습니다.")


def stop_for_timeout(pid: int, cut_ids: list[int]) -> None:
    follow_limits.expire(pid)
    set_stage(pid, "15분 제한으로 제작 중단")


def _stage_left(text: str, label: str) -> int | None:
    """"목소리 만드는 중 (3/8)" -> 5 left; None when the stage is something else."""
    if not (text or "").startswith(label):
        return None
    m = re.search(r"\((\d+)/(\d+)", text)
    return max(0, int(m.group(2)) - int(m.group(1))) if m else None


def _was_cached(cut: dict) -> bool:
    t = cut.get("timing")
    if isinstance(t, str):
        try:
            t = json.loads(t)
        except ValueError:
            t = None
    return bool(t and t.get("cached"))


def _assembly_estimate(cuts):
    return max(1., _phase_rates()["assembly_per_sec"] * _assembled_seconds(cuts))


def render_eta(project: dict, cuts: list[dict], ready_ids=(), assembly=None) -> dict | None:
    active = [c for c in cuts if c["status"] in ("queued", "rendering")]
    if not active:
        if assembly and assembly.get("status") in ("queued", "running") and cuts and all(
                c["status"] == "done" and c.get("clip_path") for c in cuts):
            eta = _remaining(project, [])
            elapsed = max(0., time.time() - assembly["started"]) if assembly.get("started") else 0.
            eta.update(phase="assemble", sec=max(0, round(_assembly_estimate(cuts) - elapsed)),
                       checking=False, remaking=[])
            return eta
        return None
    will_assemble = all(c["status"] in ("queued", "rendering", "done") for c in cuts)
    assembly_sec = _assembly_estimate(cuts) if will_assemble else 0.
    remaking = [c for c in active if c.get("clip_path")]
    work = [{**c, "clip_path": None} if c.get("clip_path") else c for c in active]
    eta = _remaining(project, work, ready_ids, assembly_sec)
    eta["sec"] = max(2, eta["sec"])
    eta["checking"] = False
    eta["remaking"] = [c["position"] + 1 for c in remaking]
    return eta


_SPEED_CACHE: dict = {"at": -float("inf"), "warn": [], "busy": False}
_SPEED_LOCK = threading.Lock()


def _free_ram_gb() -> float | None:
    import ctypes

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
    try:
        st = MEMORYSTATUSEX()
        st.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st))
        return st.ullAvailPhys / 2 ** 30
    except Exception:  # noqa: BLE001
        return None


_OWN_PROCS = {"python.exe", "llama-server.exe", "ollama.exe", "ollama app.exe", "memory compression", "system",
              "comfy desktop.exe", "registry", "ffmpeg.exe", "ffprobe.exe"}


def _other_programs_gb() -> list[tuple[str, float]]:
    """Memory held by programs that are not this app / ComfyUI / Ollama, biggest first (by program name)."""
    import csv
    import io
    try:
        out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, encoding="mbcs",
                             errors="replace", timeout=5).stdout
    except Exception:  # noqa: BLE001 - only a hint on the page
        return []
    by: dict[str, float] = {}
    for row in csv.reader(io.StringIO(out)):
        if len(row) < 5 or row[0].lower() in _OWN_PROCS:
            continue
        try:
            kb = float(re.sub(r"[^0-9]", "", row[4]) or 0)
        except ValueError:
            continue
        name = re.sub(r"\.exe$", "", row[0], flags=re.I)
        by[name] = by.get(name, 0.0) + kb / 2 ** 20
    return sorted(by.items(), key=lambda x: -x[1])


def speed_warnings() -> list[str]:
    """Return the last probe immediately so offline Comfy ports cannot delay a booth answer or progress poll."""
    with _SPEED_LOCK:
        if not _SPEED_CACHE["busy"] and time.monotonic() - _SPEED_CACHE["at"] >= 20:
            _SPEED_CACHE["busy"] = True
            threading.Thread(target=_refresh_speed_warnings, name="speed-warnings", daemon=True).start()
        return _SPEED_CACHE["warn"]


def _refresh_speed_warnings() -> None:
    try:
        warn = _collect_speed_warnings()
        with _SPEED_LOCK:
            _SPEED_CACHE["warn"] = warn
    finally:
        with _SPEED_LOCK:
            _SPEED_CACHE.update(at=time.monotonic(), busy=False)


def _collect_speed_warnings() -> list[str]:
    """Why making is slower than it should be right now (2026-10-05: a second ComfyUI from Comfy Desktop and other
    programs left ~2 GB of the 32 GB RAM free; the 24 GB video model then streams from disk -- cuts took 115-130 s
    instead of ~85 s). Checked at most every 20 s."""
    import httpx

    from app.config import COMFYUI_PORTS
    warn = []
    ours = comfy_client.base_url()
    others = []
    for port in COMFYUI_PORTS:
        url = f"http://127.0.0.1:{port}"
        if url == ours:
            continue
        try:
            if httpx.get(f"{url}/queue", timeout=1).status_code == 200:
                others.append(port)
        except httpx.HTTPError:
            pass
    if others:
        warn.append("ComfyUI가 하나 더 켜져 있어요 (Comfy Desktop 창). 메모리를 나눠 써서 영상이 느려져요 — 앱으로 만들 땐 "
                    "Comfy Desktop 창을 닫아 주세요")
    from app import comfy_refresh
    step = comfy_refresh._last_stage1_step_sec()
    if step is not None and step > comfy_refresh.SLOW_STEP_SEC:
        warn.append(f"ComfyUI가 느려진 상태예요 (영상 계산 한 걸음 {step:.1f}초, 정상 약 1.5초). 오래 켜 두면 이렇게 돼요 — "
                    "만드는 게 없을 때 자동으로 새로 켜요")
    free = _free_ram_gb()
    if free is not None and free < 2:
        # Most of the 32 GB is normally ComfyUI's own models (+ gemma right after a ✨ clean-up): telling the viewer to
        # close Chrome then was wrong (2026-10-07: 0.8 GB free, other programs used ~3 GB). Warn only when other
        # programs really hold a lot, and name them.
        others = _other_programs_gb()
        if others and sum(gb for _, gb in others[:3]) >= 3:  # Windows itself spreads ~3-6 GB over many small ones
            names = ", ".join(f"{n} {gb:.1f}GB" for n, gb in others[:3])
            warn.append(f"컴퓨터 메모리가 {free:.1f}GB밖에 안 남았어요. 다른 프로그램이 많이 쓰고 있어요 ({names}) — "
                        "닫으면 컷당 30초 이상 빨라져요")
    return warn
