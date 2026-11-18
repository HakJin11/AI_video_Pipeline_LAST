"""Precompute the inputs actually used by the booth: published dialogue in each voice and delivery,
each castable actor in each role's wardrobe and every selectable place and angle, including reverse
eyelines. Every generated shot contains one actor. Cached files survive restarts. Viewer work goes first.
"""
import shutil
import threading
import time
import traceback
from functools import lru_cache

from PIL import Image

from app import bg_angles, comfy_client, db, prefetch
from app import follow_render as fr
from app.routes.voice_lines import cached_voice_line

QUIET_SEC = 60.0
START_DELAY_SEC = 30.0
REPASS_SEC = 1800.0
TITLE = "[미리 합성] "  # the scratch run each pass works in (deleted at the end, and at the next start if left over)
FRAMINGS = ("medium", "wide", "closeup")  # the 구도 tab offers all three for every cut
SEED_SALTS = ("", "|retry1", "|retry2")

_state: dict = {"state": "idle"}
_guard = threading.Lock()
_thread: threading.Thread | None = None
_wake = threading.Event()


def status() -> dict:
    return {**_state, "missing": list(_state.get("missing") or [])[-20:]}


def start() -> bool:
    """Start the pass (False: it is already going -- then it just looks again now)."""
    global _thread
    with _guard:
        if _thread and _thread.is_alive():
            _wake.set()
            return False
        _thread = threading.Thread(target=_loop, name="precompose", daemon=True)
        _thread.start()
        return True


def _loop() -> None:
    time.sleep(START_DELAY_SEC)  # let the app finish starting (and resume any interrupted render first)
    with comfy_client.background_mode():
        while True:
            try:
                _pass()
            except Exception as exc:  # noqa: BLE001 - background work must never take the app down
                traceback.print_exc()
                _state.update(state="error", error=str(exc)[:300])
            _wake.wait(REPASS_SEC)
            _wake.clear()


def _busy() -> str | None:
    if db.has_pending_renders():
        return "영상 만드는 중"
    if prefetch._want or prefetch._place_stills:
        return "사용 중인 영상 미리 만드는 중"
    if comfy_client.foreground_busy():
        return "다른 작업 중"
    if time.time() - prefetch._last_activity < QUIET_SEC:
        return "화면 사용 중"
    return None


def _wait_idle() -> None:
    """Before every picture / voice: the viewer's own work always goes first (and two background passes taking turns
    on the card swapped the picture and video models for every job, see comfy_client)."""
    while why := _busy():
        _state["paused"] = why
        time.sleep(3)
    _state["paused"] = None


def _drop_scratch_runs() -> None:
    for p in db.list_follow_projects(is_template=False):
        if (p.get("title") or "").startswith(TITLE):
            shutil.rmtree(fr.FOLLOW_DIR / str(p["id"]), ignore_errors=True)
            db.delete_follow_project(p["id"])


def _pass() -> None:
    _drop_scratch_runs()
    people = db.list_characters()
    voices = db.list_voices()
    places = [b for b in db.list_backgrounds() if b.get("recommended")]
    templates = db.list_follow_projects(is_template=True, published_only=True)
    _state.update(state="running", started=time.time(), finished=None, error=None, done=0, made=0, missing=[],
                  current="", total=0, counts={})
    # 같은 장소 다른 구도 first: the picker shows them right after a place is picked (bg_angles)
    bg_angles.ensure_all(_wait_idle, lambda text: _state.update(current=f"다른 구도 · {text}"))
    for t in templates:
        rid = db.copy_follow_project(t["id"], {}, dialogue_coverage=True)
        try:
            db.update_follow_project(rid, title=TITLE + (t.get("title") or ""))
            _template(t, db.get_follow_project(rid), people, voices, places)
        finally:
            shutil.rmtree(fr.FOLLOW_DIR / str(rid), ignore_errors=True)
            db.delete_follow_project(rid)
    _state.update(state="incomplete" if _state["missing"] else "done", finished=time.time(), current="", paused=None)


def _plans(run, roles, cuts, people, voices, places):
    """Enumerate single-actor inputs in foreground order.
    The preferred cast, main views and scripted deliveries get priority over alternatives."""
    family = db.list_backgrounds()
    views = [(run, "원래 배경")]
    for b in places:
        for view in [b, *bg_angles.variants(b["id"], family)]:
            views.append(({**run, "background_id": view["id"], "setting": view["description"]}, view["name"]))
    cast = {role["id"]: [{**role, "character_id": p["id"], "still_path": None, "name": p["name"]}
                         for p in sorted(people, key=lambda p: p["id"] != role["character_id"])] for role in roles}
    who = { (c["id"], c["character_id"]): fr._who_key(c) for members in cast.values() for c in members }
    def identity(c):
        return who[c["id"], c["character_id"]]
    single = {}
    own = {r["id"]: r.get("character_id") for r in roles}
    actors = sorted((c for members in cast.values() for c in members),
                    key=lambda c: c["character_id"] != own[c["id"]])
    for c in actors:
        for view, name in views:
            for mirror in ([False, True] if view.get("background_id") else [False]):
                facing = {**view, "mirror_actor": True} if mirror else view
                for shot in FRAMINGS:
                    target = fr._shared_still(f"s{identity(c)}_{fr._shot_key(shot, facing)}", facing)
                    single.setdefault(target, (facing, c, None, shot, name))
    pair = {}  # Retained return shape; two-person rendering is disabled.
    default_audio, other_audio = {}, {}
    tones = [t["key"] for t in fr.tone_styles()]
    for c in cuts:
        if not c["cast_id"] or not (c["line"] or "").strip():
            continue
        for v in voices:
            for tone in dict.fromkeys([c["tone"] or "", *tones]):
                key = (c["line"].strip(), v["id"], tone)
                group = default_audio if tone == (c["tone"] or "") else other_audio
                group[key] = (c, v)
    for key in default_audio:
        other_audio.pop(key, None)
    return single, pair, default_audio, other_audio


@lru_cache(maxsize=65536)
def _image_ok(path, size, stamp):
    try:
        with Image.open(path) as im:
            if min(im.size) < 128:
                return False
            im.verify()
        return True
    except (OSError, ValueError, SyntaxError):
        return False


def _readable(path):
    try:
        st = path.stat()
        return _image_ok(path, st.st_size, st.st_mtime_ns)
    except OSError:
        return False


def _picture(path, job):
    view, first, second, shot, name = job
    _state["current"] = f"{first['name']} · {second['name'] if second else first['label']} · {name} · {shot}"
    if _readable(path):
        if second or fr._verdict_file(path).exists() and fr._still_alone(path):
            return False
        _wait_idle()
        if fr._still_alone(path):
            return False
    if path.exists():
        _forget(path)
    for salt in SEED_SALTS:
        _wait_idle()
        project = {**view, "seed_salt": salt}
        try:
            if second:
                own = fr.ensure_pair_still(project, first, second, shot)
            else:
                own = fr.ensure_still(project, first, shot)
            if _readable(path) and (second or fr._still_alone(path)):
                return True
            # Only this scratch run's local copy. A rejected local image would otherwise win every retry.
            own.unlink(missing_ok=True)
            if path.exists():
                _forget(path)
        except Exception:
            if salt == SEED_SALTS[-1]:
                raise
    raise ValueError("검사한 합성 사진이 저장되지 않았어요")


def _forget(shared):
    with fr._STILL_FILES:
        for f in (shared, fr._face_file(shared), fr._verdict_file(shared), fr._side_file(shared)):
            f.unlink(missing_ok=True)
        db.delete_follow_still(shared.stem)


def _audio(key, job):
    text, voice_id, tone = key
    cut, voice = job
    _state["current"] = f"목소리 {voice['name']} · {tone or '기본'} · {text}"
    # A custom voice with no designed tone can re-spell its words. Use the same decision as the render,
    # without saving any other voice's pronunciation on the preset or a viewer's cut.
    if not voice.get("design_instruct"):
        _wait_idle()
        text = fr.prepare_line({**cut, "tone": tone, "spoken_line": None}, {"voice_id": voice_id}, remember=False)
    line = cached_voice_line(text, voice_id, tone)
    if not line:
        for attempt in range(3):
            _wait_idle()
            try:
                line = fr.generate_voice_line(text, voice_id, unload_after=False, tone=tone)
                break
            except comfy_client.ComfyError:
                if attempt == 2:
                    raise
    if not cached_voice_line(text, voice_id, tone):
        raise ValueError("음성 파일 검사를 통과하지 못했어요")
    nudge = fr._nudge_tone({"voice_id": voice_id}, tone)
    for tail in (0, fr._GUIDE_TAIL):
        fr.fitted_speech(fr.MEDIA_DIR / line["audio_path"], nudge, cut["end_sec"] - cut["start_sec"], tail)
    return not line["cached"]


def _template(t, run, people, voices, places):
    roles = db.list_follow_cast(run["id"])
    cuts = db.list_follow_cuts(run["id"])
    single, pair, default, other = _plans(run, roles, cuts, people, voices, places)
    groups = (("single_stills", single, _picture),
              ("preset_voices", default, _audio), ("other_tones", other, _audio))
    for kind, items, _ in groups:
        bucket = _state["counts"].setdefault(kind, {"total": 0, "ready": 0, "failed": 0})
        bucket["total"] += len(items)
        _state["total"] += len(items)
    for kind, items, prepare in groups:
        bucket = _state["counts"][kind]
        for key, job in items.items():
            try:
                made = prepare(key, job)
                if kind == "single_stills" and not job[0].get("background_id") and not fr._side_file(key).exists():
                    _wait_idle()
                    fr._still_side(key)
                bucket["ready"] += 1
                _state["made"] += int(made)
            except Exception as exc:
                traceback.print_exc()
                _state["missing"].append(f"{_state['current']} · {str(exc)[:120]}")
                bucket["failed"] += 1
            _state["done"] += 1
