"""세 사람 한 번에 (2026-11-10): the whole scene in ONE shot, start to end.

The user's order: pick the three people of the video (A, B, C), give each a voice, pick the place, compose them
into one picture, write every line, and make the video in one LTX run. Nothing new in the parts:
- the picture is the compose workflow (Qwen Image Edit): image1/2/3 = the three faces, then -- when the place is a
  photo -- a second edit puts the same three people into that photo (the workflow takes three images at most);
- the video is video.json with all three voices: LoadAudio 276 (A), 350 (B), and two more nodes -- LoadAudio 352
  (C) and AudioMerge 353 -- with 351 turned from AudioConcatenate into AudioMerge. Each person's track holds only
  that person's lines at their times (silence elsewhere), so merged they are the whole conversation in order.
Lines are kept verbatim (no shortening, no speed-up): the shot is as long as the lines need.
"""
import copy
import hashlib
import json
import random
import re
import shutil
import time
from pathlib import Path
from uuid import uuid4

from app import comfy_client, db, follow_render as fr, ollama_client, scene_render
from app.config import MEDIA_DIR
from app.routes.voice_lines import generate_voice_line

LABELS = ("A", "B", "C")
SIDES = {"A": "on the left", "B": "in the middle", "C": "on the right"}
GAP_SEC = 0.25          # pause between two lines
MAX_SEC = 20.0          # one LTX run
STAGE: dict[int, str] = {}
# 대사 구간마다 배경 (user, 2026-11-10): lines 1~3 / 4~6 / 7~8 each get a place. Blocks with the same place stay ONE
# shot together; where the place changes the video is split there (one LTX run per place) and the parts are joined.
BLOCKS = ((0, 3, "1~3"), (3, 6, "4~6"), (6, 8, "7~8"))


# ---------------------------------------------------------------- the test's own data (lines, scene, seeds)

def meta_path(pid: int) -> Path:
    return fr.project_dir(pid) / "trio.json"


def load_meta(pid: int) -> dict:
    try:
        return json.loads(meta_path(pid).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"lines": [], "scene": "", "still": None, "still_seed": None, "spans": None, "seed": None}


def save_meta(pid: int, meta: dict) -> None:
    meta_path(pid).write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")


def cast_by_label(pid: int) -> dict[str, dict]:
    return {m["label"]: m for m in db.list_follow_cast(pid)}


def _english(text: str) -> str:
    """Korean typed by the user -> English for the prompts, translated as it is (cached)."""
    text = (text or "").strip()
    if not text or not re.search(r"[가-힣]", text):
        return text
    en = db.get_translation(text, "tr_en")
    if not en:
        comfy_client.free_vram()
        en = ollama_client.translate_prompt_text(text, "en").strip()
        db.put_translation(text, "tr_en", en)
    return en


def place_text(project: dict, bg_id: int | None = None) -> str:
    bid = bg_id if bg_id is not None else project.get("background_id")
    bg = db.get_background(bid) if bid else None
    text = (bg or {}).get("description") or (bg or {}).get("name") or project.get("setting") or ""
    return _english(text).rstrip(".") or "a casual indoor place"


def block_bgs(project: dict, meta: dict) -> list[int | None]:
    """The place of each block: block 1 = the test's background, blocks 2 and 3 their own or (None) the one before."""
    out = [project.get("background_id")]
    extra = list(meta.get("block_bgs") or [None, None])
    for k in range(1, len(BLOCKS)):
        b = extra[k - 1] if k - 1 < len(extra) else None
        out.append(b if b else out[-1])
    return out


def segments(project: dict, meta: dict, n_lines: int | None = None) -> list[dict]:
    """Consecutive blocks with the same place merged: one LTX run each. {a, b (line index range), label, bg_id}."""
    n = n_lines if n_lines is not None else len(meta.get("lines") or [])
    bgs = block_bgs(project, meta)
    segs: list[dict] = []
    for (a, b, _), bid in zip(BLOCKS, bgs):
        a, b = min(a, n), min(b, n)
        if a >= b:
            continue
        if segs and segs[-1]["bg_id"] == bid:
            segs[-1]["b"] = b
        else:
            segs.append({"a": a, "b": b, "bg_id": bid})
    if n > (BLOCKS[-1][1]):  # more lines than the blocks cover: they stay with the last place
        if segs:
            segs[-1]["b"] = n
    for sg in segs:
        sg["label"] = f"{sg['a'] + 1}~{sg['b']}" if sg["b"] - sg["a"] > 1 else f"{sg['a'] + 1}"
    return segs


def still_for(meta: dict, bg_id: int | None) -> str | None:
    """The composed picture for one place (the people photo itself when there is no place photo)."""
    stills = meta.get("stills") or {}
    return stills.get(str(bg_id)) or (meta.get("still") if not stills else None)


def _kind(ch: dict | None) -> str:
    return {"male": "man", "female": "woman"}.get((ch or {}).get("gender"), "person")


def line_position(run: dict, i: int) -> dict:
    """Where line i (0-based) sits: the video's first line, the first line of a background part, or later in it
    (user, 2026-11-10: '첫 번째 말할 때는 잘 맞는데 그 이후 사람이 너무 안 맞는다')."""
    parts = run.get("parts") or []
    n = i + 1
    pos, label = n, "1~8"
    for p in parts:
        a, b = (int(x) for x in p["label"].split("~")) if "~" in p["label"] else (int(p["label"]),) * 2
        if a <= n <= b:
            pos, label = n - a + 1, p["label"]
    return {"video_first": n == 1, "part_label": label, "in_part": pos,
            "kind": "영상 첫 대사" if n == 1 else ("구간 첫 대사" if pos == 1 else "그 뒤 대사")}


def first_speaker_only(run: dict, chk: dict) -> dict:
    """User (2026-11-11): '립싱크가 처음 말하는 사람 말고 하나도 안 맞는 경우가 생김'. From the eye check (speaker's
    mouth 1/0 per line): the person who speaks first in the video vs everyone else.
    pattern = the first person's lines all match and not one line of the other people does."""
    lines, cl = run.get("lines") or [], (chk or {}).get("lines") or []
    if not lines or not cl:
        return {}
    first = lines[0]["speaker"]
    f_n = f_1 = o_n = o_1 = 0
    for ln, lc in zip(lines, cl):
        v = (lc.get("mouth") or {}).get(ln["speaker"])
        if v not in ("0", "1"):
            continue
        if ln["speaker"] == first:
            f_n += 1; f_1 += v == "1"
        else:
            o_n += 1; o_1 += v == "1"
    return {"first": first, "first_ok": f_1, "first_n": f_n, "other_ok": o_1, "other_n": o_n,
            "pattern": bool(f_n and f_1 == f_n and o_n and o_1 == 0)}


_GK = {"male": "남", "female": "여"}


def voice_match(people_ids: dict) -> dict:
    """Each person's photo gender vs the gender of the voice given to them (user, 2026-11-10: '다른 사람 목소리가
    나오네' -- a man given a woman's voice: the voice heard is not that person's)."""
    out = {}
    for lb, pp in (people_ids or {}).items():
        ch = db.get_character(pp.get("character_id")) if pp.get("character_id") else None
        v = db.get_voice(pp.get("voice_id")) if pp.get("voice_id") else None
        cg, vg = (ch or {}).get("gender"), (v or {}).get("gender")
        out[lb] = {"character": (ch or {}).get("name"), "character_gender": _GK.get(cg, "?"),
                   "voice": (v or {}).get("name"), "voice_gender": _GK.get(vg, "?"),
                   "ok": None if not (cg and vg) else cg == vg}
    return out


def _people(pid: int) -> dict[str, tuple[dict, dict]]:
    cast = cast_by_label(pid)
    out = {}
    for label in LABELS:
        m = cast.get(label) or {}
        ch = db.get_character(m["character_id"]) if m.get("character_id") else None
        if not ch:
            raise ValueError(f"{label} 인물 사진을 먼저 골라 주세요")
        out[label] = (m, ch)
    return out


# ---------------------------------------------------------------- ④ 합성: one picture with all three

def base_graph(tiles: dict[str, str], canvas: str, costumes: dict[str, str], place: str, seed: int) -> dict:
    """The people photo. tiles = the face pictures of A, B, C and canvas = the 16:9 grey canvas, all as names of files
    already in ComfyUI's input folder (④ and the pre-making worker of trio_precompose build the very same graph)."""
    g = copy.deepcopy(fr._COMPOSE_TEMPLATE)
    for node, label in (("41", "A"), ("83", "B"), ("195", "C")):
        g[node]["inputs"]["image"] = tiles[label]
    costume = lambda label: costumes.get(label) or "casual clothes"  # noqa: E731
    g["170:151"]["inputs"]["prompt"] = (
        f"Put the person from image1, the person from image2 and the person from image3 together into one candid "
        f"photograph, set in {place}. Medium-wide shot, 16:9 frame, exactly three people standing close together "
        f"side by side in a loose half circle, framed from the waist up at about the same size: the person from "
        f"image1 on the left, the person from image2 in the middle, the person from image3 on the right. They are "
        f"chatting with each other, faces turned three-quarters toward the camera so all three mouths are fully "
        f"visible, nobody covering a face.\n\n"
        f"Keep each face exactly as in its own reference photo -- same face shape, eyes, nose, lips, skin and age -- "
        f"and keep the three faces clearly distinct. Person 1 hair and outfit: {costume('A')}. Person 2 hair and "
        f"outfit: {costume('B')}. Person 3 hair and outfit: {costume('C')}. Match the light of the place on all "
        f"three, shallow depth of field, natural relaxed expressions, no text.")
    g["170:149"]["inputs"]["prompt"] = (fr._STILL_NEGATIVE.replace("second person, ", "").replace("two people, ", "")
                                        + ", fourth person, crowd, duplicate person, cropped face")
    g["170:169"]["inputs"]["seed"] = seed
    g["170:168"]["inputs"]["value"] = True  # 4-step Lightning
    g["900"] = {"class_type": "LoadImage", "inputs": {"image": canvas}}
    g["901"] = {"class_type": "FluxKontextImageScale", "inputs": {"image": ["900", 0]}}
    g["170:156"]["inputs"]["pixels"] = ["901", 0]
    return g


def place_seed(seed: int) -> int:
    return int(hashlib.sha256(f"{seed}bg".encode()).hexdigest()[:12], 16)


def place_graph(base: str, bg: str, seed: int, place: str = "") -> dict:
    """The same three people put into a background photo: image1 = the people photo, image2 = the place. place = the
    photo's description in words, added only by the pre-making worker when the plain prompt left the old room in
    (a night bus stop and a park bench came back unchanged 3 of 3 times; with the words, 4 of 4 were right)."""
    g2 = copy.deepcopy(fr._COMPOSE_TEMPLATE)
    g2["41"]["inputs"]["image"] = base
    g2["83"]["inputs"]["image"] = bg
    for enc in ("170:151", "170:149"):
        g2[enc]["inputs"].pop("image3", None)
    g2.pop("195", None)
    g2["170:151"]["inputs"]["prompt"] = (
        "Keep the three people of image1 exactly as they are -- the same faces, hair, clothes, poses, "
        "expressions, positions and size in the frame. Replace only the place behind them with the place "
        "shown in image2: the same room, layout, furniture, colours and light, seen from a natural eye-level "
        "angle, softly out of focus behind the people. Match the light on the three people to that place. "
        "16:9 frame, exactly three people, no text.")
    g2["170:149"]["inputs"]["prompt"] = "fourth person, extra person, changed face, different clothes, " \
                                        "floating cutout, mismatched lighting, blurry face, watermark, text"
    if place:
        g2["170:151"]["inputs"]["prompt"] += (f" The place of image2, which must replace the old background "
                                              f"completely: {place}.")
    g2["170:169"]["inputs"]["seed"] = seed
    g2["170:168"]["inputs"]["value"] = True
    return g2


def _bg_ids(project: dict, meta: dict) -> list:
    """The different places of the test, in order (one picture each)."""
    bg_ids = []
    for sg in segments(project, meta):
        if sg["bg_id"] not in bg_ids:
            bg_ids.append(sg["bg_id"])
    return bg_ids or [project.get("background_id")]


def _cache_key(people: dict, bg_ids: list) -> tuple | None:
    """(triple, places) when the pre-made pictures fit this test: no outfit typed, three different people, every place
    a background photo. Anything else is composed on the spot as before."""
    if any((people[lb][0].get("costume") or "").strip() for lb in LABELS):
        return None
    tri = tuple(people[lb][1]["id"] for lb in LABELS)
    if len(set(tri)) < 3 or not all(b and db.get_background(b) for b in bg_ids):
        return None
    return tri, list(bg_ids)


def _use_cached(pid: int, hit: dict, bg_ids: list, source: str, wait: float, live: dict | None = None) -> str:
    """Put pre-made pictures on the test (as copies: the test keeps its own files). The seconds and peak VRAM recorded
    when they were made go with them; compose_wait_sec is what the user waited now. live = places ④ had to make on
    the spot from the pre-made people photo: {background id: {"still", "sec", "peak_vram_mb"}}."""
    live = live or {}
    pdir = fr.project_dir(pid)
    base = pdir / f"trio_base_{uuid4().hex[:6]}.png"
    shutil.copyfile(hit["base"], base)
    stills = {}
    for bid in bg_ids:
        if bid in live:
            stills[str(bid)] = live[bid]["still"]
            continue
        dst = pdir / f"trio_still_{uuid4().hex[:6]}.png"
        shutil.copyfile(hit["bgs"][bid], dst)
        stills[str(bid)] = fr.rel(dst)
    info = hit["info"]
    recs = [info["base"]] + [live[b] if b in live else info["bgs"][str(b)] for b in bg_ids]
    peaks = [r["peak_vram_mb"] for r in recs if r.get("peak_vram_mb")]
    meta = load_meta(pid)
    meta.update(still=stills[str(bg_ids[0])], stills=stills, still_base=fr.rel(base), still_seed=info["base"]["seed"],
                compose_peak_vram_mb=max(peaks) if peaks else None,
                compose_sec=round(sum(r.get("sec") or 0 for r in recs), 1), compose_wait_sec=wait, still_source=source)
    save_meta(pid, meta)
    return meta["still"]


def apply_cached(pid: int) -> bool:
    """People or place just changed: when every picture this test needs is already made (trio_precompose), put them on
    it at once -- no GPU, nothing to wait for. False = ④ has to make them."""
    from app import trio_precompose as pc
    try:
        people = _people(pid)
    except ValueError:
        return False
    project, meta = db.get_follow_project(pid), load_meta(pid)
    key = _cache_key(people, _bg_ids(project, meta))
    hit = pc.lookup(*key) if key else None
    if not hit or not all(hit["bgs"].values()):
        return False
    _use_cached(pid, hit, key[1], "미리 만든 사진", 0.0)
    return True


def compose(pid: int, new_seed: bool = False) -> str:
    vram = _VramPeak()
    try:
        return _compose(pid, new_seed, vram)
    finally:
        vram.stop()


def _compose(pid: int, new_seed: bool, vram: "_VramPeak") -> str:
    from app import trio_precompose as pc
    project = db.get_follow_project(pid)
    meta = load_meta(pid)
    people = _people(pid)
    pdir = fr.project_dir(pid)
    bg_ids = _bg_ids(project, meta)

    # the pre-made pictures first (user, 2026-11-11: "사진 합성하는 것도 내가 하나하나 기다려야 함?" -> every case is made
    # ahead of time). 다시 합성 (new_seed) always makes a new one on the spot.
    key = None if new_seed else _cache_key(people, bg_ids)
    hit = pc.lookup(*key) if key else None
    if hit:
        t_compose = time.monotonic()
        missing = [b for b in bg_ids if not hit["bgs"][b]]
        live = {}
        if missing:  # the people photo is there, some places are not made yet: only those are made now
            pc.wait_inflight()  # the worker's picture in flight ends first (it starts no new one during a job)
            comfy_client.free_vram()
            seed2 = place_seed(hit["info"]["base"]["seed"])
            for n, bid in enumerate(missing, 1):
                bg = db.get_background(bid)
                STAGE[pid] = f"배경 사진에 넣는 중 ({n}/{len(missing)}) — {bg['name']}"
                t1 = time.monotonic()
                vram.take()
                # checked like the worker's pictures (video 23d2ce, 2026-11-11: the bus-stop picture made here came
                # back with the old room, LTX started indoors and cut to the bus stop): 3 faces, the place really
                # changed, people where they were -- else again with the place in words and another seed
                base_boxes = ((hit["info"].get("base") or {}).get("check") or {}).get("boxes")
                words = (bg.get("description") or "").strip().rstrip(".")
                problems = []
                for attempt in range(3):
                    out = comfy_client.run_prompt_and_wait(
                        place_graph(comfy_client.copy_to_comfy_input(hit["base"]),
                                    comfy_client.copy_to_comfy_input(MEDIA_DIR / bg["image_path"]),
                                    place_seed(hit["info"]["base"]["seed"] + attempt) if attempt else seed2,
                                    words if attempt else ""),
                        timeout=600, poll_interval=2)
                    dst = pdir / f"trio_still_{uuid4().hex[:6]}.png"
                    comfy_client.save_output_to(out, dst, media_keys=["images", "image"])
                    why, _ = pc._problem("bg", dst, hit["base"], base_boxes)
                    if not why:
                        break
                    problems.append(why)
                    STAGE[pid] = f"배경 사진에 넣는 중 ({n}/{len(missing)}) — {bg['name']} · 다시 ({why})"
                if problems and why:
                    raise ValueError(f"{bg['name']} 배경에 넣은 사진이 세 번 다 잘못 나왔어요 ({', '.join(problems)}) — "
                                     f"다시 합성을 눌러 주세요")
                live[bid] = {"still": fr.rel(dst), "sec": round(time.monotonic() - t1, 1),
                             "peak_vram_mb": vram.take() or None, "remade": len(problems)}
        still = _use_cached(pid, hit, bg_ids,
                            "미리 만든 사진" + (f" + 없던 배경 {len(missing)}장은 바로 합성" if missing else ""),
                            round(time.monotonic() - t_compose, 1), live)
        STAGE.pop(pid, None)
        return still

    place = place_text(project)
    seed = random.randint(0, 2**48 - 1) if new_seed or not meta.get("still_seed") else meta["still_seed"]
    t_compose = time.monotonic()
    pc.wait_inflight()  # the worker's picture in flight ends first (it starts no new one during a job)
    comfy_client.free_vram()

    steps = 1 + sum(1 for b in bg_ids if b)
    STAGE[pid] = f"세 사람 합성 중 (1/{steps})" if steps > 1 else "세 사람 합성 중"
    tiles = {label: comfy_client.copy_to_comfy_input(fr.face_tile(people[label][1])) for label in LABELS}
    g = base_graph(tiles, comfy_client.copy_to_comfy_input(fr._wide_canvas()),
                   {label: people[label][0].get("costume") or "" for label in LABELS}, place, seed)
    base = pdir / f"trio_base_{uuid4().hex[:6]}.png"
    out = comfy_client.run_prompt_and_wait(g, timeout=600, poll_interval=2)
    comfy_client.save_output_to(out, base, media_keys=["images", "image"])

    stills: dict[str, str] = {}
    done = 1
    for bid in bg_ids:
        bg = db.get_background(bid) if bid else None
        if not bg:
            stills[str(bid)] = fr.rel(base)
            continue
        done += 1
        STAGE[pid] = f"배경 사진에 넣는 중 ({done}/{steps}) — {bg['name']}"
        g2 = place_graph(comfy_client.copy_to_comfy_input(base),
                         comfy_client.copy_to_comfy_input(MEDIA_DIR / bg["image_path"]), place_seed(seed))
        still = pdir / f"trio_still_{uuid4().hex[:6]}.png"
        out = comfy_client.run_prompt_and_wait(g2, timeout=600, poll_interval=2)
        comfy_client.save_output_to(out, still, media_keys=["images", "image"])
        stills[str(bid)] = fr.rel(still)
    meta = load_meta(pid)
    sec = round(time.monotonic() - t_compose, 1)
    meta.update(still=stills[str(bg_ids[0])], stills=stills, still_base=fr.rel(base), still_seed=seed,
                compose_peak_vram_mb=vram.stop() or None, compose_sec=sec, compose_wait_sec=sec,
                still_source="바로 합성")
    save_meta(pid, meta)
    STAGE.pop(pid, None)
    return meta["still"]


# ---------------------------------------------------------------- ⑥ 한 번에 생성

_MOUTH_WORDS = re.compile(r"laugh|smil|grin|sigh|plead|teeth|mouth|lips? |giggl|shout|cheer|talk|speak|say|"
                          r"exclaim|gasp|chuckl|smirk|breath", re.I)


def _listener_safe(text: str) -> str:
    """A listener's movement without anything that opens the mouth (video 0953f4, 2026-11-10: the motion-library
    sentences say 'laughing with the shoulders bouncing', 'with a bright, friendly smile', 'pleading' -- the
    listeners laughed and grinned with open mouths while someone else spoke). Clauses naming the mouth are dropped;
    the body / hands part stays."""
    text = (text or "").strip().rstrip(".")
    if not text:
        return ""
    text = re.sub(r"\s*\bas if (saying|to say|asking|telling)\b[^,;]*", "", text, flags=re.I)
    clauses = [c.strip() for c in re.split(r"[;,:]| while | then | and lets | with a ", text) if c.strip()]
    keep = []
    for c in clauses:
        if _MOUTH_WORDS.search(c + " "):
            continue
        c = re.sub(r"\s+with an?(\s+\w+)?$", "", c).strip()
        if len(c.split()) >= 3:  # leftovers like "bright" or "big" alone say nothing
            keep.append(c)
    return ", ".join(keep) if keep else ""


def _prompt(project: dict, people: dict, lines: list[dict], dur: float, scene: str,
            bg_id: int | None = None) -> str:
    place = place_text(project, bg_id)
    kinds = {lb: _kind(people[lb][1]) for lb in LABELS}
    ref = {lb: f"the {kinds[lb]} {SIDES[lb]}" for lb in LABELS}
    turns = []
    for k, ln in enumerate(lines):
        others = [ref[x] for x in LABELS if x != ln["speaker"]]
        quiet = f"{others[0]} and {others[1]} listen with their mouths closed"
        react = ln.get("react") or {}
        if any((react.get(x) or "").strip() for x in LABELS if x != ln["speaker"]):
            parts = []  # what each listener does on this line (user-set), mouth always closed for the lip sync
            for x in LABELS:
                if x == ln["speaker"]:
                    continue
                r = _listener_safe(_english(react.get(x) or ""))
                parts.append(f"{ref[x]} {r[:1].lower()}{r[1:]}, lips pressed together the whole time" if r
                             else f"{ref[x]} listens with the mouth closed")
            quiet = " and ".join(parts)
        to = ln.get("to")
        look = f", looking at {ref[to]}" if to in ref and to != ln["speaker"] else ""
        act = _english(ln.get("action") or "").strip().rstrip(".")
        act = f", {act[:1].lower()}{act[1:]}" if act else ""  # the movement the user wrote for this line
        if k == 0:
            turns.append(f"First {ref[ln['speaker']]} says one short line{look}{act}, lips moving in exact time "
                         f"with the voice, while {quiet}.")
        else:
            again = " again" if any(p["speaker"] == ln["speaker"] for p in lines[:k]) else ""
            turns.append(f"Then {ref[ln['speaker']]} speaks{again}{look}{act}, lips moving in exact time with the "
                         f"voice, while {quiet}.")
    note = f" {scene[:1].upper()}{scene[1:].rstrip('.')}." if scene else ""
    who = (f"{fr._who(people['A'][1])} on the left, {fr._who(people['B'][1])} in the middle and "
           f"{fr._who(people['C'][1])} on the right")
    paragraph = (
        f"A {dur:.1f}-second medium-wide shot from a candid drama scene filmed on a cinema camera, showing three "
        f"people standing together in {place}: {who}. All three stay in the frame from the first frame to the "
        f"last, standing on the same spot and moving only their heads, faces and hands.{note} {' '.join(turns)} "
        f"Everyone keeps the face turned enough that the mouth stays clearly visible. The camera keeps all three of "
        f"them in the frame.")
    n = len(lines)
    seq = ", then ".join(ref[ln["speaker"]] for ln in lines)
    return "\n".join([
        paragraph,
        f"scene: {place}, shallow depth of field",
        "characters: " + "; ".join(f"{ref[lb]}: {people[lb][0].get('costume') or 'casual everyday clothes'}"
                                   for lb in LABELS),
        "action: each speaker's mouth opens and closes clearly with every syllable; the listeners keep their "
        "mouths closed; small natural head turns toward whoever is speaking; the movement is smooth and continuous "
        "from start to end, no sudden jumps",
        f"audio: {n} short lines spoken one after the other by three different voices, in this order: {seq}; each "
        f"person's lips follow only their own voice and stay closed while someone else speaks",
        "camera: locked off on a tripod, completely still, no zoom, no pan, no cut, medium-wide shot, all three "
        "people in the frame for the whole shot",
    ])


def _graph(still: Path, tracks: dict[str, Path], prompt: str, render_len: float, seed: int, fast: bool) -> dict:
    g = copy.deepcopy(scene_render._VIDEO_TEMPLATE)
    g["269"]["inputs"]["image"] = comfy_client.copy_to_comfy_input(still)
    # three voices, one LoadAudio each, merged (they never overlap: each track is silent outside its own lines)
    g["276"]["inputs"]["audio"] = comfy_client.copy_to_comfy_input(tracks["A"])
    g["350"]["inputs"]["audio"] = comfy_client.copy_to_comfy_input(tracks["B"])
    g["351"] = {"class_type": "AudioMerge", "inputs": {"audio1": ["276", 0], "audio2": ["350", 0], "merge_method": "add"}}
    g["352"] = {"class_type": "LoadAudio", "inputs": {"audio": comfy_client.copy_to_comfy_input(tracks["C"])}}
    g["353"] = {"class_type": "AudioMerge", "inputs": {"audio1": ["351", 0], "audio2": ["352", 0], "merge_method": "add"}}
    g["340:332"]["inputs"]["audio"] = ["353", 0]
    g["340:319"]["inputs"]["value"] = prompt
    g["340:331"]["inputs"]["value"] = render_len
    g["340:349"]["inputs"]["value"] = False  # the prompt is complete; no LTX rewrite
    g["340:325"]["inputs"]["strength"] = scene_render._SOURCE_STRENGTH
    g["340:285"]["inputs"]["noise_seed"] = seed
    g["340:286"]["inputs"]["noise_seed"] = (seed + 1) % 2**48
    g["341"]["inputs"]["filename_prefix"] = f"follow/trio_{uuid4().hex[:8]}"
    if fast:
        g["340:316"]["inputs"]["samples"] = ["340:309", 0]
        g["340:303"]["inputs"]["samples"] = ["340:309", 1]
        g["340:308"]["inputs"]["sigmas"] = "1.0, 0.975, 0.909375, 0.725, 0.421875, 0.0"
        g["340:330"]["inputs"]["value"] = 1024
        g["340:324"]["inputs"]["value"] = 576
    else:
        tun = scene_render._speed_tuning()
        if tun.get("ltx_stage1_steps") == 5:
            g["340:308"]["inputs"]["sigmas"] = "1.0, 0.975, 0.909375, 0.725, 0.421875, 0.0"
        if tun.get("ltx_sigmas1"):
            g["340:308"]["inputs"]["sigmas"] = tun["ltx_sigmas1"]
        if tun.get("ltx_sigmas2"):
            g["340:289"]["inputs"]["sigmas"] = tun["ltx_sigmas2"]
    return g


def _comfy_times(prefix: str) -> dict:
    """How long ComfyUI itself spent on the job that saves under `prefix` (from its history): the queue wait (another
    job ahead of it, e.g. from another menu) and the run. Empty if the history is gone."""
    try:
        import httpx
        h = httpx.get(comfy_client.resolve_url() + "/history?max_items=30", timeout=10).json()
    except Exception:  # noqa: BLE001 -- the record just goes without it
        return {}
    for cid, v in h.items():
        try:
            g = v["prompt"][2]
            if not any(x.get("inputs", {}).get("filename_prefix") == prefix for x in g.values()):
                continue
            created = (v["prompt"][3] or {}).get("create_time")
            ts = {m[0]: m[1].get("timestamp") for m in v["status"]["messages"]}
            start, end = ts.get("execution_start"), ts.get("execution_success") or ts.get("execution_error")
            return {"comfy_id": cid,
                    "wait_sec": round((start - created) / 1000, 1) if start and created else None,
                    "run_sec": round((end - start) / 1000, 1) if start and end else None}
        except (KeyError, IndexError, TypeError):
            continue
    return {}


def estimate_sec(lines: list[dict]) -> float:
    """Before the voices exist: about 0.17 s per Korean syllable (+0.3 s per line) -- replaced by the real length
    when the video is made."""
    talk = sum(0.3 + 0.17 * len(re.sub(r"\s", "", ln["text"])) for ln in lines)
    return round(fr._LEAD_SEC + talk + GAP_SEC * (len(lines) - 1) + fr._TAIL_SEC, 1)


_PART_RE = re.compile(r"^=== (\S+)번 대사[^\n]*===[ \t]*$", re.M)


def _part_head(sg: dict) -> str:
    bg = db.get_background(sg["bg_id"]) if sg.get("bg_id") else None
    return f"=== {sg['label']}번 대사 · 배경: {bg['name'] if bg else '없음'} ==="


def split_prompt(text: str, segs: list[dict]) -> list[str] | None:
    """The user's ⑥ text back into one prompt per place (None when it does not match the places any more)."""
    text = (text or "").strip()
    if not text:
        return None
    if len(segs) == 1:
        return [_PART_RE.sub("", text).strip()]
    heads = list(_PART_RE.finditer(text))
    if [h.group(1) for h in heads] != [sg["label"] for sg in segs]:
        return None
    return [text[h.end():(heads[i + 1].start() if i + 1 < len(heads) else len(text))].strip()
            for i, h in enumerate(heads)]


def build_prompt(pid: int, dur: float | None = None) -> str:
    """⑥ the whole prompt, assembled from every step (people, place, scene, each line with its movement). With more
    than one place: one prompt per place, each under a '=== 1~3번 대사 · 배경: … ===' line."""
    lines = plan_lines(pid)
    meta = load_meta(pid)
    project = db.get_follow_project(pid)
    people = _people(pid)
    scene = _english(meta.get("scene") or "")
    segs = segments(project, meta, len(lines))
    if len(segs) == 1:
        return _prompt(project, people, lines, dur or estimate_sec(lines), scene, segs[0]["bg_id"])
    return "\n\n".join(_part_head(sg) + "\n" + _prompt(project, people, lines[sg["a"]:sg["b"]],
                                                          estimate_sec(lines[sg["a"]:sg["b"]]), scene, sg["bg_id"])
                       for sg in segs)


def _with_length(prompt: str, dur: float) -> str:
    return re.sub(r"^A [\d.]+-second", f"A {dur:.1f}-second", prompt, count=1)


def plan_lines(pid: int) -> list[dict]:
    lines = [ln for ln in load_meta(pid).get("lines") or [] if (ln.get("text") or "").strip()]
    if not lines:
        raise ValueError("대사를 한 줄 이상 넣어 주세요")
    for ln in lines:
        if ln.get("speaker") not in LABELS:
            raise ValueError("화자는 A·B·C 중 하나예요")
    return lines


class _VramPeak:
    """Highest GPU memory in use (nvidia-smi, every second) while a video is made -- PPT 선택 항목 peak VRAM (MB)."""
    def __init__(self):
        import threading
        self.peak, self.window, self._stop = 0, 0, threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True)
        self._t.start()

    def _run(self):
        import subprocess
        while not self._stop.is_set():
            try:
                out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                                     capture_output=True, text=True, timeout=5).stdout
                used = max(int(x) for x in out.split() if x.strip().isdigit())
                self.peak, self.window = max(self.peak, used), max(self.window, used)
            except Exception:  # noqa: BLE001
                pass
            self._stop.wait(1.0)

    def take(self) -> int:
        """Peak since the last take (one LTX try, one compose step)."""
        w, self.window = self.window, 0
        return w

    def stop(self) -> int:
        self._stop.set()
        return self.peak


def generate(pid: int) -> dict:
    vram = _VramPeak()
    try:
        return _generate(pid, vram)
    finally:
        vram.stop()


def _generate(pid: int, vram: "_VramPeak") -> dict:
    started = time.monotonic()
    project = db.get_follow_project(pid)
    meta = load_meta(pid)
    people = _people(pid)
    lines = plan_lines(pid)
    segs = segments(project, meta, len(lines))
    for sg in segs:
        st = still_for(meta, sg["bg_id"])
        if not st or not (MEDIA_DIR / st).exists():
            raise ValueError(f"{sg['label']}번 대사 배경의 합성 사진이 없어요 — ④ 합성을 먼저 해 주세요")
        sg["still"] = st
    for lb in {ln["speaker"] for ln in lines}:
        if not people[lb][0].get("voice_id"):
            raise ValueError(f"{lb} 목소리를 먼저 골라 주세요")
    pdir = fr.project_dir(pid)
    scene = _english(meta.get("scene") or "")
    for sg in segs:
        place_text(project, sg["bg_id"])  # translated now, before the TTS and video models take the card
    for ln in lines:
        _english(ln.get("action") or "")
        for r in (ln.get("react") or {}).values():
            _english(r or "")
    comfy_client.free_gpu_from_ollama()

    # every step's time is recorded (재실험 기록표 형식: 생성 시작부터 최종 파일 저장까지, 시도별 시간, 재생성 사유)
    t_prep = round(time.monotonic() - started, 1)
    t0 = time.monotonic()
    # voices, verbatim, in order; one TTS load for all
    takes = []
    for i, ln in enumerate(lines):
        STAGE[pid] = f"목소리 만드는 중 ({i + 1}/{len(lines)})"
        vl = generate_voice_line(ln["text"].strip(), people[ln["speaker"]][0]["voice_id"],
                                 unload_after=(i == len(lines) - 1))
        src = fr._tighten(MEDIA_DIR / vl["audio_path"])
        takes.append((ln, src, comfy_client.audio_duration_seconds(src)))
    t_voice = round(time.monotonic() - t0, 1)  # noqa
    tag = uuid4().hex[:6]
    edited = split_prompt(meta.get("prompt_edit") or "", segs)  # the user's own ⑥ text, one per place
    fast = bool(project.get("fast_preview"))
    # a NEW seed every time (user, 2026-11-10: never hand back the saved video again) -- each press is a new video;
    # the seed used is recorded in runs[...] so any video can still be traced
    first_seed = random.randint(0, 2**48 - 1)
    tries, parts, spans, prompts, part_recs = [], [], [], [], []
    t_tracks = 0.0
    offset = 0.0
    for k, sg in enumerate(segs):
        seg_takes = takes[sg["a"]:sg["b"]]
        seg_lines = lines[sg["a"]:sg["b"]]
        name = f"{sg['label']}번 대사" if len(segs) > 1 else ""
        starts, t = [], fr._LEAD_SEC
        for _, _, d in seg_takes:
            starts.append(t)
            t += d + GAP_SEC
        clip_len = t - GAP_SEC + fr._TAIL_SEC
        if clip_len > MAX_SEC:
            raise ValueError(f"{name or '대사'}를 다 이으면 {clip_len:.1f}초예요. 한 번에 뽑기는 {MAX_SEC:.0f}초까지예요")
        render_len = fr._render_len(clip_len + fr._HEAD_SEC + fr._AUDIO_ADVANCE)

        # one track per person (only their lines, at their times) + the whole conversation for the finished part
        t0 = time.monotonic()
        STAGE[pid] = "음성 트랙 만드는 중" + (f" ({name})" if name else "")
        ptag = f"{tag}_p{k + 1}" if len(segs) > 1 else tag

        def track(items: list[tuple[Path, float]], dest: Path) -> Path:
            if not items:
                fr._ff(["-f", "lavfi", "-i", "anullsrc=channel_layout=mono:sample_rate=24000",
                        "-t", f"{render_len:.3f}", str(dest)])
                return dest
            args, chains = [], []
            for j, (f, st) in enumerate(items):
                ms = fr._TRACK_DELAY_MS + int(round((st - fr._LEAD_SEC) * 1000))
                args += ["-i", str(f)]
                chains.append(f"[{j}:a]volume={fr._level_gain(f):.1f}dB,adelay={ms}|{ms}[a{j}]")
            mix = "".join(f"[a{j}]" for j in range(len(items)))
            fr._ff(args + ["-filter_complex",
                           ";".join(chains) + f";{mix}amix=inputs={len(items)}:normalize=0:duration=longest,apad[o]",
                           "-map", "[o]", "-t", f"{render_len:.3f}", "-ar", "24000", "-ac", "1", str(dest)])
            return dest

        tracks = {lb: track([(src, st) for (ln, src, _), st in zip(seg_takes, starts) if ln["speaker"] == lb],
                            pdir / f"trio_{ptag}_{lb}.wav") for lb in LABELS}
        whole = track([(src, st) for (_, src, _), st in zip(seg_takes, starts)], pdir / f"trio_{ptag}_all.wav")
        spans += [{"who": ln["speaker"], "line": ln["text"].strip(), "start": round(offset + st, 3),
                   "end": round(offset + st + d, 3), "part": k + 1}
                  for (ln, _, d), st in zip(seg_takes, starts)]
        t_tracks += time.monotonic() - t0

        prompt = _with_length(edited[k], clip_len) if edited else \
            _prompt(project, people, seg_lines, clip_len, scene, sg["bg_id"])
        prompts.append((_part_head(sg) + "\n" if len(segs) > 1 else "") + prompt)
        seed = (first_seed + 104729 * k) % 2**48
        raw = pdir / f"trio_raw_{ptag}.mp4"
        for attempt in range(2):
            STAGE[pid] = (f"영상 만드는 중 — {name} ({k + 1}/{len(segs)}, {clip_len:.1f}초" if name else
                          f"영상 한 번에 만드는 중 ({clip_len:.1f}초") + \
                (" · 빠른 렌더" if fast else "") + ")" + (" · 장면이 끊겨서 한 번 더" if attempt else "")
            comfy_client.free_vram()
            vram.take()  # this try's own peak from here
            t0 = time.monotonic()
            graph = _graph(MEDIA_DIR / sg["still"], tracks, prompt, render_len, seed, fast)
            budget = 600 + render_len * (60 if fast else 240)
            out = comfy_client.run_prompt_and_wait(graph, timeout=min(3600, budget), poll_interval=2)
            comfy_client.save_output_to(out, raw, media_keys=["video", "videos", "gifs", "images"])
            cut = fr._has_hard_cut(raw)
            rec = {"try": attempt + 1, "part": k + 1, "part_label": sg["label"], "seed": seed, "peak_vram_mb": vram.take() or None,
                   "sec": round(time.monotonic() - t0, 1), "hard_cut": bool(cut),
                   **_comfy_times(graph["341"]["inputs"]["filename_prefix"])}
            tries.append(rec)
            if attempt or not cut:
                break
            # 최초 결과도 보관 (재시도 파일은 _try01, _try02 …): same sound as the final file
            t1 = time.monotonic()
            keep = pdir / f"trio_{ptag}_try{attempt + 1:02d}.mp4"
            try:
                fr._encode_cut(raw, clip_len, keep, whole)
                rec["file"] = fr.rel(keep)
            except Exception:  # noqa: BLE001 -- keeping the first try must never stop the real one
                pass
            rec["keep_sec"] = round(time.monotonic() - t1, 1)
            rec["retry_reason"] = "장면이 끊김 (자동 감지, 자동 재생성)"
            seed = (seed + 7919) % 2**48

        t0 = time.monotonic()
        part = pdir / (f"trio_{ptag}.mp4" if len(segs) > 1 else f"trio_{tag}.mp4")
        fr._encode_cut(raw, clip_len, part, whole)
        tries[-1]["file"] = fr.rel(part)
        raw.unlink(missing_ok=True)
        for f in tracks.values():
            f.unlink(missing_ok=True)
        parts.append(part)
        part_recs.append({"part": k + 1, "label": sg["label"], "bg_id": sg["bg_id"], "still": sg["still"],
                          "clip_sec": round(clip_len, 2), "start": round(offset, 3), "file": fr.rel(part),
                          "encode_sec": round(time.monotonic() - t0, 1)})
        offset += fr.probe_duration(part)

    STAGE[pid] = "마무리 중" + (" — 이어 붙이는 중" if len(parts) > 1 else "")
    t0 = time.monotonic()
    final = pdir / f"trio_{tag}.mp4"
    if len(parts) > 1:  # 배경마다 만든 부분을 차례로 이어 붙임
        args = []
        for f in parts:
            args += ["-i", str(f)]
        fr._ff(args + ["-filter_complex", "".join(f"[{j}:v][{j}:a]" for j in range(len(parts)))
                       + f"concat=n={len(parts)}:v=1:a=1[v][a]", "-map", "[v]", "-map", "[a]", "-c:v", "libx264",
                       "-preset", "veryfast", "-crf", "18", "-c:a", "aac", "-ar", "48000", "-ac", "2",
                       "-movflags", "+faststart", str(final)])
    prompt = "\n\n".join(prompts)
    (pdir / f"trio_{tag}_prompt.txt").write_text(prompt, encoding="utf-8")
    t_post = round(time.monotonic() - t0 + sum(r["encode_sec"] for r in part_recs), 1)
    clip_total = round(fr.probe_duration(final), 2)
    total = round(time.monotonic() - started, 1)
    meta = load_meta(pid)
    meta.update(spans=spans, seed=first_seed, prompt=prompt, clip_sec=clip_total)
    runs = meta.get("runs") or {}
    runs[final.name] = {
        "video": fr.rel(final), "made_at": time.strftime("%Y-%m-%d %H:%M:%S"), "clip_sec": clip_total,
        "fast": fast, "seed": first_seed, "first_seed": first_seed, "prompt_file": fr.rel(pdir / f"trio_{tag}_prompt.txt"),
        "total_sec": total, "prep_sec": t_prep, "voice_sec": t_voice, "tracks_sec": round(t_tracks, 1), "post_sec": t_post,
        "tries": tries, "retries": len(tries) - len(segs), "spans": spans, "parts": part_recs,
        "one_shot": len(segs) == 1, "peak_vram_mb": vram.stop() or None,
        "compose_peak_vram_mb": meta.get("compose_peak_vram_mb"), "compose_sec": meta.get("compose_sec"),
        "compose_wait_sec": meta.get("compose_wait_sec"), "still_source": meta.get("still_source"),
        "lines": [{"speaker": ln["speaker"], "to": ln.get("to"), "text": ln["text"], "action": ln.get("action") or "",
                   "react": ln.get("react") or {}} for ln in lines],
        "still": meta.get("still"), "background_id": project.get("background_id"),
        "block_bgs": block_bgs(project, meta),
        "people": {lb: {"character_id": people[lb][0].get("character_id"), "voice_id": people[lb][0].get("voice_id")}
                   for lb in LABELS}}
    runs[final.name]["voice_match"] = voice_match(runs[final.name]["people"])
    from app import trio_export
    runs[final.name]["version"] = trio_export.get_version()
    meta["runs"] = runs
    save_meta(pid, meta)
    db.update_follow_project(pid, final_video_path=fr.rel(final), last_render_sec=total)
    STAGE.pop(pid, None)
    return {"final": fr.rel(final), "sec": clip_total}
