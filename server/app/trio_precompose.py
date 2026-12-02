"""세 사람 합성 사진을 미리 만들어 두기 (2026-11-11).

User: "모든 인물 배경 경우의수 다 계산해서 미리 만들어서 저장해놓으셈, 시간 얼마나 걸려도 상관없음" -- they do not want to
wait for ④ 합성 every time. So every picture ④ can need is made ahead of time and kept:

    media/trio_cache/<A id>_<B id>_<C id>/base.png      the three people (A left, B middle, C right), no place yet
                                         /bg<id>.png     the same three people put into background photo <id>
                                         /info.json      photos used, seed, seconds and peak VRAM of every picture

Cases: every ORDERED triple of the people in the set (A, B and C are positions) x every background photo. The set is
the AI-made people (data/trio_precompose.json: include / exclude lists); photos of real people are left out and are
composed on the spot as before. The prompts are the very ones of trio_render (base_graph / place_graph); the people
photo is made with a neutral place because one base serves every background.

One worker thread makes them one at a time and only while nothing else wants the GPU: no job of the app, nothing in
ComfyUI's queue, gemma not loaded, nobody editing in 유튜브 따라하기. It runs in comfy_client.background_mode(), and a
세 사람 job waits for the picture in flight BEFORE its own timer starts (wait_inflight), so the recorded times of the
paper data stay clean.

Every picture is checked before it is kept (the 6th one made, a rainy bus stop, came back with the room of the people
photo unchanged): exactly three faces (YuNet, the detector of the lip-sync measuring), and for a place picture the
background really changed and the three faces still where and as big as in the people photo. A picture that fails
is made again with another seed, three tries; a case that fails three times is listed in trio_cache/failed.json and
left to ④ (composed on the spot when the user picks it).
"""
import hashlib
import itertools
import json
import os
import shutil
import subprocess
import threading
import time
import traceback
from collections import Counter
from pathlib import Path

import httpx

from app import comfy_client, db, jobs
from app.config import COMFYUI_INPUT_DIR, MEDIA_DIR, OLLAMA_URL

CACHE = MEDIA_DIR / "trio_cache"
CONF = MEDIA_DIR.parent / "data" / "trio_precompose.json"
NEUTRAL_PLACE = "a casual indoor place"  # the same words trio_render uses when a test has no place
QUIET_SEC = 10.0  # the GPU must have been free this long before a picture starts
MAX_FAILS = 3  # errors (ComfyUI down, ...) before a case is left alone until the app restarts
TRIES = 3  # seeds tried for one picture before the case is given up (failed.json)
BG_SAME = 10.0  # mean grey-level change of the frame's edges below this = the place was not put in (seen: 3-5 vs 44-95)
FAILED = CACHE / "failed.json"
_LIPPY = MEDIA_DIR.parent / "tools" / "lipenv" / "Scripts" / "python.exe"
_CHECK = MEDIA_DIR.parent / "scripts" / "trio_cache_check.py"
_DEFAULT = {"enabled": True, "include_characters": [1, 2, 3, 4],
            "exclude_characters": [7, 8, 9, 10, 11, 12, 21],
            "note": "exclude = 실제 사람 사진 (7·8·9 실사, 10·11·12·21 숏박스 출연자). zchar_ 로 만든 AI 인물은 자동 포함"}

Triple = tuple[int, int, int]
_lock = threading.RLock()
_mem: dict[Triple, dict] = {}  # triple -> {"base": bool, "bgs": set of background ids} (what is on disk and valid)
_mem_sig: tuple | None = None
_fails: Counter = Counter()
_failed: dict[str, dict] = {}  # cases given up after TRIES seeds (kept in failed.json)
_plain: dict[int, list[int]] = {}  # background id -> [times the plain prompt put it in, times it left the old room]
UNCHANGED = "배경이 안 바뀜"
_inflight = threading.Event()
_thread: threading.Thread | None = None
_state: dict = {"current": None, "waiting": "시작 전", "last_error": None, "made": 0, "recent_sec": [],
                "started_at": None, "last_made_at": None}


# ---------------------------------------------------------------- what is in the set

def conf() -> dict:
    try:
        return {**_DEFAULT, **json.loads(CONF.read_text(encoding="utf-8"))}
    except (OSError, ValueError):
        return dict(_DEFAULT)


def set_enabled(on: bool) -> dict:
    c = conf()
    c["enabled"] = bool(on)
    CONF.write_text(json.dumps(c, ensure_ascii=False, indent=1), encoding="utf-8")
    return status()


def eligible_chars() -> dict[int, dict]:
    c = conf()
    out = {}
    for ch in db.list_characters():
        if ch["id"] in c["exclude_characters"] or not ch.get("image_path"):
            continue
        if (ch["id"] in c["include_characters"] or Path(ch["image_path"]).name.startswith("zchar_")) \
                and (MEDIA_DIR / ch["image_path"]).exists():
            out[ch["id"]] = ch
    return out


def all_bgs() -> dict[int, dict]:
    return {b["id"]: b for b in db.list_backgrounds()
            if b.get("image_path") and (MEDIA_DIR / b["image_path"]).exists()}


# ---------------------------------------------------------------- the files

def tri_dir(tri: Triple) -> Path:
    return CACHE / "_".join(str(x) for x in tri)


def _info(tri: Triple) -> dict:
    try:
        return json.loads((tri_dir(tri) / "info.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_info(tri: Triple, info: dict) -> None:
    tmp = tri_dir(tri) / "info.tmp"
    tmp.write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, tri_dir(tri) / "info.json")


def _faces(tri: Triple) -> dict:
    return {lb: (db.get_character(cid) or {}).get("image_path") for lb, cid in zip("ABC", tri)}


def lookup(tri: Triple, bg_ids: list[int]) -> dict | None:
    """The pre-made pictures of these three people: {'base', 'bgs': {id: Path | None}, 'info'} -- None when their
    people photo is not made yet (or was made from other photos)."""
    with _lock:
        d, info = tri_dir(tri), _info(tri)
        if not (d / "base.png").exists() or not (info.get("base") or {}).get("check") \
                or info.get("faces") != _faces(tri):
            return None
        out = {}
        for bid in bg_ids:
            bg = db.get_background(bid) if bid else None
            rec = (info.get("bgs") or {}).get(str(bid))
            ok = bool(bg and rec and rec.get("check") and rec.get("image") == bg.get("image_path")
                      and (d / f"bg{bid}.png").exists())
            out[bid] = d / f"bg{bid}.png" if ok else None
        return {"base": d / "base.png", "bgs": out, "info": info}


def store_bg(tri: Triple, bid: int, src: Path, seed: int, sec: float, peak: int | None, check: dict,
             tries: int = 1) -> Path:
    """Keep one checked 'people in this place' picture."""
    with _lock:
        d = tri_dir(tri)
        tmp = d / f"bg{bid}.tmp.png"
        shutil.copyfile(src, tmp)
        os.replace(tmp, d / f"bg{bid}.png")
        info = _info(tri)
        info.setdefault("bgs", {})[str(bid)] = {
            "image": (db.get_background(bid) or {}).get("image_path"), "seed": seed, "sec": sec,
            "peak_vram_mb": peak, "made_at": time.strftime("%Y-%m-%d %H:%M:%S"), "check": check, "tries": tries}
        _save_info(tri, info)
        if tri in _mem:
            _mem[tri]["bgs"].add(bid)
        return d / f"bg{bid}.png"


def _store_base(tri: Triple, src: Path, seed: int, sec: float, peak: int | None, check: dict, tries: int) -> None:
    with _lock:
        d = tri_dir(tri)
        for old in d.glob("bg*.png"):  # pictures of an older people photo do not belong to the new one
            old.unlink(missing_ok=True)
        tmp = d / "base.tmp.png"
        shutil.copyfile(src, tmp)
        os.replace(tmp, d / "base.png")
        _save_info(tri, {"faces": _faces(tri), "place": NEUTRAL_PLACE, "bgs": {},
                         "base": {"seed": seed, "sec": sec, "peak_vram_mb": peak,
                                  "made_at": time.strftime("%Y-%m-%d %H:%M:%S"), "check": check, "tries": tries}})
        _mem[tri] = {"base": True, "bgs": set()}


def _input(src: Path, name: str) -> str:
    """A file in ComfyUI's input folder under a FIXED name (copy_to_comfy_input makes a new copy each time: 30,000
    pictures would leave ~80 GB of copies there)."""
    dest = COMFYUI_INPUT_DIR / name
    st = src.stat()
    if not dest.exists() or dest.stat().st_size != st.st_size or dest.stat().st_mtime < st.st_mtime:
        shutil.copyfile(src, dest)
    return name


# ---------------------------------------------------------------- what to make next

def _signature(chars: dict, bgs: dict) -> tuple:
    return (tuple(sorted((i, c["image_path"]) for i, c in chars.items())),
            tuple(sorted((i, b["image_path"]) for i, b in bgs.items())))


def _scan(chars: dict, bgs: dict) -> None:
    """Read what is already on disk (once, and again when a photo of the set changes)."""
    global _mem_sig
    with _lock:
        _mem.clear()
        for tri in itertools.permutations(sorted(chars), 3):
            d = tri_dir(tri)
            if not (d / "base.png").exists():
                continue
            info = _info(tri)
            if not (info.get("base") or {}).get("check") \
                    or info.get("faces") != {lb: chars[c]["image_path"] for lb, c in zip("ABC", tri)}:
                continue  # not made, made from other photos, or made before the pictures were checked
            have = {f.name for f in d.glob("bg*.png")}
            ok = {int(k) for k, rec in (info.get("bgs") or {}).items()
                  if k.isdigit() and int(k) in bgs and rec.get("check") and rec.get("image") == bgs[int(k)]["image_path"]
                  and f"bg{k}.png" in have}
            _mem[tri] = {"base": True, "bgs": ok}
        _mem_sig = _signature(chars, bgs)


def _tests(chars: dict) -> tuple[list[tuple[Triple, list[int]]], Counter, Counter]:
    """The 세 사람 tests as they are set now (their people, their places), and how often each person / place was used."""
    from app import trio_render as tr
    now, used_c, used_b = [], Counter(), Counter()
    for p in db.list_follow_projects(is_template=False):
        if p.get("duo") != 2:
            continue
        meta = tr.load_meta(p["id"])
        for run in (meta.get("runs") or {}).values():
            for pp in (run.get("people") or {}).values():
                used_c[pp.get("character_id")] += 1
            for b in run.get("block_bgs") or []:
                used_b[b] += 1
        cast = tr.cast_by_label(p["id"])
        tri = tuple((cast.get(lb) or {}).get("character_id") for lb in tr.LABELS)
        places = [b for b in dict.fromkeys(tr.block_bgs(p, meta)) if b]
        for b in places:
            used_b[b] += 2
        for c in tri:
            used_c[c] += 2
        if all(c in chars for c in tri) and len(set(tri)) == 3:
            now.append((tri, places))
    return now, used_c, used_b


def _next_task() -> tuple | None:
    """('base', triple) or ('bg', triple, background id). Order: the tests' own people first (their places, then every
    other place), then every people photo, then place by place for one triple after another (most-used people first)."""
    with _lock:
        return _pick()


def _pick() -> tuple | None:
    chars, bgs = eligible_chars(), all_bgs()
    if len(chars) < 3:
        return None
    if _mem_sig != _signature(chars, bgs):
        _scan(chars, bgs)
    now, used_c, used_b = _tests(chars)
    bg_order = sorted(bgs, key=lambda b: (-used_b[b], -int(bgs[b].get("recommended") or 0), b))

    def ok(task: tuple) -> bool:
        return _fails[task] < MAX_FAILS and _task_key(task) not in _failed

    def missing(tri: Triple, order: list[int]) -> tuple | None:
        m = _mem.get(tri)
        if not m:
            return ("base", tri) if ok(("base", tri)) else None
        for b in order:
            if b in bgs and b not in m["bgs"] and ok(("bg", tri, b)):
                return ("bg", tri, b)
        return None

    for tri, places in now:
        t = missing(tri, places + [b for b in bg_order if b not in places])
        if t:
            return t
    triples = sorted(itertools.permutations(sorted(chars), 3), key=lambda t: (-sum(used_c[c] for c in t), t))
    for tri in triples:
        if tri not in _mem and ok(("base", tri)):
            return ("base", tri)
    for tri in triples:
        t = missing(tri, bg_order)
        if t:
            return t
    return None


# ---------------------------------------------------------------- when the GPU is free

def _busy_reason() -> str:
    """Why no picture may start now ('' = the GPU is free for it)."""
    if any(j.get("status") in ("queued", "running") for j in list(jobs._jobs.values())):
        return "앱에서 다른 작업을 하는 중 (영상·합성 등)"
    if comfy_client._comfy_lock.locked() or comfy_client.foreground_busy():
        return "GPU를 다른 작업이 쓰는 중"
    from app import prefetch, render_queue
    if prefetch._user_busy() or prefetch._want:
        return "유튜브 따라하기에서 작업 중"
    if render_queue._pending or render_queue._current:
        return "영상 렌더 대기열이 도는 중"
    with db.get_conn() as conn:
        if conn.execute("SELECT 1 FROM follow_cuts WHERE status IN ('queued', 'rendering') LIMIT 1").fetchone():
            return "컷을 만드는 중"
    url = comfy_client.resolve_url()
    if url is None:
        return "ComfyUI가 꺼져 있음"
    try:
        q = httpx.get(f"{url}/queue", timeout=3).json()
        if q.get("queue_running") or q.get("queue_pending"):
            return "ComfyUI 대기열에 다른 작업이 있음"
        if httpx.get(f"{OLLAMA_URL}/api/ps", timeout=3).json().get("models"):
            return "gemma를 쓰는 중 (5분 쉬면 다시 시작)"
    except (httpx.HTTPError, ValueError):
        return "ComfyUI / Ollama 응답 없음"
    return ""


def wait_inflight(timeout: float = 240.0) -> float:
    """Called by a 세 사람 job before it starts (and before its timer): let the picture in flight finish. The job is
    already listed as queued, so the worker starts no new one. Returns the seconds waited."""
    t0 = time.monotonic()
    while _inflight.is_set() and time.monotonic() - t0 < timeout:
        time.sleep(0.3)
    return round(time.monotonic() - t0, 1)


# ---------------------------------------------------------------- the worker

class _Yield(Exception):
    """Something else wants the GPU: the case is left for later (not a failure)."""


def _task_key(task: tuple) -> str:
    return " ".join([task[0], "_".join(str(x) for x in task[1]), *[str(x) for x in task[2:]]])


def _load_failed() -> None:
    try:
        _failed.update(json.loads(FAILED.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass


def _mark_failed(task: tuple, problems: list[str]) -> None:
    _failed[_task_key(task)] = {"problems": problems, "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    tmp = FAILED.with_suffix(".tmp")
    tmp.write_text(json.dumps(_failed, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, FAILED)


def _boxes(pic: Path) -> list | None:
    """The faces in a picture, left to right ([x, y, w, h, score]); None when the detector could not run."""
    try:
        out = subprocess.run([str(_LIPPY), str(_CHECK), str(pic)], capture_output=True, text=True, timeout=120,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        return json.loads(out.strip().splitlines()[-1])["boxes"]
    except Exception:  # noqa: BLE001
        return None


def _bg_change(base: Path, pic: Path) -> float:
    """How much the edges of the frame (top strip, left and right strips: the place, not the people) differ from the
    people photo -- the smallest of the three means, in grey levels."""
    from PIL import Image, ImageChops, ImageStat
    size = (348, 188)
    df = ImageChops.difference(Image.open(base).convert("RGB").resize(size),
                               Image.open(pic).convert("RGB").resize(size)).convert("L")
    strips = [df.crop((0, 0, 348, 40)), df.crop((0, 0, 30, 188)), df.crop((318, 0, 348, 188))]
    return round(max(ImageStat.Stat(x).mean[0] for x in strips), 1)


def _problem(kind: str, pic: Path, base: Path | None = None, base_boxes: list | None = None) -> tuple[str, dict]:
    """('' when the picture is fine, else what is wrong with it), and the measured values kept in info.json."""
    boxes = _boxes(pic)
    check: dict = {"faces": None if boxes is None else len(boxes), "boxes": boxes}
    if boxes is not None and len(boxes) != 3:
        return f"얼굴이 {len(boxes)}개로 나옴", check
    if kind == "bg":
        check["bg_change"] = _bg_change(base, pic)
        if check["bg_change"] < BG_SAME:
            return UNCHANGED, check
        if boxes and base_boxes and len(base_boxes) == 3:
            from PIL import Image
            width = Image.open(pic).size[0]
            for old, new in zip(base_boxes, boxes):
                moved = abs((old[0] + old[2] / 2) - (new[0] + new[2] / 2)) / width
                grew = new[2] / max(old[2], 1.0)
                if moved > 0.10 or not 0.7 <= grew <= 1.4:
                    return "사람 위치·크기가 사람 사진과 달라짐", check
    return "", check


def _make(task: tuple) -> None:
    from app import follow_render as fr, trio_render as tr
    tri = task[1]
    key = "_".join(str(x) for x in tri)
    tri_dir(tri).mkdir(parents=True, exist_ok=True)
    problems: list[str] = []
    for attempt in range(TRIES):
        if attempt and _busy_reason():
            raise _Yield()
        vram = tr._VramPeak()
        t0 = time.monotonic()
        try:
            if task[0] == "base":
                chars = {lb: db.get_character(cid) for lb, cid in zip(tr.LABELS, tri)}
                seed = int(hashlib.sha256(f"triocache{key}".encode()).hexdigest()[:12], 16) + attempt
                tiles = {}
                for lb, ch in chars.items():
                    tile = fr.face_tile(ch)  # made once per person (its own Qwen pass the first time)
                    tiles[lb] = _input(tile, f"triocache_face_{ch['id']}_{tile.name}")
                g = tr.base_graph(tiles, _input(fr._wide_canvas(), "triocache_canvas.png"), {}, NEUTRAL_PLACE, seed)
                base, base_boxes = None, None
            else:
                bid = task[2]
                bg = db.get_background(bid)
                src = MEDIA_DIR / bg["image_path"]
                rec = _info(tri)["base"]
                seed = tr.place_seed(rec["seed"] + attempt)  # attempt 0 = the seed rule of ④ itself
                base, base_boxes = tri_dir(tri) / "base.png", (rec.get("check") or {}).get("boxes")
                # ④'s own prompt first; the place in words only when that left the old room in -- for this picture,
                # or (learned) for a background photo the plain prompt keeps failing on
                ok_n, bad_n = _plain.get(bid, [0, 0])
                words = (bg.get("description") or "").strip().rstrip(".")
                with_words = bool(words) and not any("가" <= ch <= "힣" for ch in words) and (
                    (problems and UNCHANGED in problems[-1]) or (bad_n >= 2 and bad_n > ok_n))
                g = tr.place_graph(_input(base, f"triocache_base_{key}.png"),
                                   _input(src, f"triocache_bg_{bid}_{src.name}"), seed, words if with_words else "")
            out = comfy_client.run_prompt_and_wait(g, timeout=600, poll_interval=1)
            made = comfy_client.collect_first_file(out, ["images", "image"])
            sec = round(time.monotonic() - t0, 1)
            peak = vram.stop() or None
            why, check = _problem(task[0], made, base, base_boxes)
            if task[0] == "bg":
                check["prompt"] = "배경 설명 글 덧붙임" if with_words else "④와 같은 프롬프트"
                if not with_words and why in ("", UNCHANGED):
                    _plain.setdefault(bid, [0, 0])[1 if why else 0] += 1
            if not why:
                if task[0] == "base":
                    _store_base(tri, made, seed, sec, peak, check, attempt + 1)
                else:
                    store_bg(tri, task[2], made, seed, sec, peak, check, attempt + 1)
            made.unlink(missing_ok=True)  # ComfyUI's own copy in its output folder is not needed
        finally:
            vram.stop()
        _state["made"] += 1
        _state["last_made_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        _state["recent_sec"] = (_state["recent_sec"] + [sec])[-50:]
        if not why:
            return
        problems.append(f"seed {seed}: {why}")
        _state["remade"] = _state.get("remade", 0) + 1
    _mark_failed(task, problems)


def _loop() -> None:
    quiet_since = None
    with comfy_client.background_mode():
        while True:
            task = None
            try:
                if not conf()["enabled"]:
                    _state.update(waiting="멈춤 (사용자가 끔)", current=None)
                    time.sleep(5)
                    continue
                _inflight.set()  # before the check: a job that starts now either is seen here or sees this
                why = _busy_reason()
                if why:
                    _inflight.clear()
                    _state.update(waiting=why, current=None)
                    quiet_since = None
                    time.sleep(3)
                    continue
                quiet_since = quiet_since or time.time()
                if time.time() - quiet_since < QUIET_SEC:
                    _inflight.clear()
                    time.sleep(1)
                    continue
                task = _next_task()
                if not task:
                    _inflight.clear()
                    _state.update(waiting="전부 만들었어요" if not (_fails or _failed) else "남은 것은 실패한 조합뿐",
                                  current=None)
                    time.sleep(60)
                    continue
                _state.update(waiting="", current={"kind": task[0], "people": list(task[1]),
                                                   "bg": task[2] if len(task) > 2 else None})
                _make(task)
            except _Yield:
                quiet_since = None
            except Exception as exc:  # noqa: BLE001 -- background work must never take the app down
                traceback.print_exc()
                if task:
                    _fails[task] += 1
                _state["last_error"] = f"{time.strftime('%H:%M:%S')} {task}: {str(exc)[:200]}"
                _inflight.clear()
                time.sleep(20)
            finally:
                _inflight.clear()
                _state["current"] = None


def start() -> None:
    global _thread
    with _lock:
        if _thread and _thread.is_alive():
            return
        CACHE.mkdir(parents=True, exist_ok=True)
        if not CONF.exists():
            CONF.write_text(json.dumps(_DEFAULT, ensure_ascii=False, indent=1), encoding="utf-8")
        _load_failed()
        _state["started_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        _thread = threading.Thread(target=_loop, daemon=True, name="trio-precompose")
        _thread.start()


def status() -> dict:
    chars, bgs = eligible_chars(), all_bgs()
    n = len(chars)
    triples = n * (n - 1) * (n - 2) if n >= 3 else 0
    with _lock:
        if _mem_sig != _signature(chars, bgs):
            _scan(chars, bgs)
        bases = len(_mem)
        places = sum(len(m["bgs"]) for m in _mem.values())
    total = triples * (1 + len(bgs))
    done = bases + places
    given_up = len(_failed)
    rs = sorted(_state["recent_sec"])  # the middle one of the last 50: a picture ComfyUI still had cached takes 1 s
    avg = round(rs[len(rs) // 2], 1) if len(rs) >= 5 else None
    return {"enabled": conf()["enabled"], "running": bool(_thread and _thread.is_alive()),
            "characters": sorted(chars), "n_characters": n, "n_backgrounds": len(bgs), "triples": triples,
            "total": total, "done": done, "bases_done": bases, "places_done": places,
            "avg_sec": avg, "left_hours": round(max(total - done - given_up, 0) * avg / 3600, 1) if avg else None,
            "remade": _state.get("remade", 0),
            "current": _state["current"], "waiting": _state["waiting"], "last_error": _state["last_error"],
            "made_since_start": _state["made"], "started_at": _state["started_at"],
            "last_made_at": _state["last_made_at"], "failed": given_up,
            "folder": str(CACHE)}


def ready(tri: Triple, bg_ids: list[int]) -> str:
    """'all' / 'part' / 'none' for the page: are this test's pictures already made?"""
    hit = lookup(tri, bg_ids) if bg_ids else None
    if not hit:
        return "none"
    return "all" if all(hit["bgs"].values()) else "part"
