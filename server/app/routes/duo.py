"""두 화자 8컷 테스트 (2026-11-10).

The user builds 8 cuts by hand from a reference video. Every cut shows BOTH people (A and B) from the first frame
to the last; each cut has one or two lines, each said by A or B, in the order the user sets. The point of the test:
does only A's mouth move on A's line and only B's on B's?

Nothing new in the making: a duo project is an ordinary follow project (flag `duo`) whose 8 cuts are two-person
cuts (people=2, cast_id = who speaks first, cast_id2 = the other). The existing pipeline draws the two-person still
with the compose workflow (both faces + the place photo) and feeds LTX one track with the first voice and then the
second (video.json's LoadAudio 350 + AudioConcatenate 351 idea; follow_render._two_voice_track). Places are picked
per block -- cuts 1-3, 4-6, 7-8 -- and stored on each cut (bg_id); A and B stay the same people throughout.
"""
import json

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app import db, follow_render as fr, jobs, ollama_client
from app.routes.follow import _ACTIVE_RENDERS, _media

router = APIRouter(prefix="/api/duo", tags=["duo"])

CUTS = 8
BLOCKS = [(0, 3), (3, 6), (6, 8)]  # cuts 1-3, 4-6, 7-8 (0-based ranges)
_DEFAULT_CUT_SEC = 2.0
LABELS = ("A", "B", "C")
MAX_LINES = 6

# The original video (preset 5 "썸사친에 보드게임", its first 10 s = the scene of the experiments): the three people
# in it are A, B, C, and each of its 8 cuts is one line. Who talks with whom there: cuts 1-5 A and B, cuts 6-7 C
# and B (C sighs he should have come with a girl, B answers "let's just go to the coin karaoke"), cut 8 A pleads
# with B again. A new test starts from that flow; the people (photos / voices) are the user's to pick.
ORIGINAL_ID = 5
ORIGINAL_PAIRS = ["AB", "AB", "AB", "AB", "AB", "BC", "BC", "AB"]


def _original() -> dict | None:
    p = db.get_follow_project(ORIGINAL_ID)
    if not p:
        return None
    labels = {m["id"]: m["label"] for m in db.list_follow_cast(ORIGINAL_ID)}
    cuts = [c for c in db.list_follow_cuts(ORIGINAL_ID)][:CUTS]
    return {"video_url": _media(p.get("ref_video_path")), "title": p["title"],
            "cuts": [{"n": c["position"] + 1, "start": c["start_sec"], "end": c["end_sec"],
                      "speaker": labels.get(c["cast_id"]), "line": (c["line"] or "").strip(),
                      "action": (c["action"] or "").strip(),
                      "pair": list(ORIGINAL_PAIRS[i]) if i < len(ORIGINAL_PAIRS) else ["A", "B"]}
                     for i, c in enumerate(cuts)]}


def _require(pid: int) -> dict:
    p = db.get_follow_project(pid)
    if not p or not p.get("duo"):
        raise HTTPException(404, "테스트를 찾을 수 없어요")
    return p


def _cast_by_label(pid: int) -> dict[str, dict]:
    cast = {m["label"]: m for m in db.list_follow_cast(pid)}
    for label in LABELS:  # tests made before A·B·C had only A and B
        if label not in cast:
            cast[label] = db.create_follow_cast(pid, label)
    return cast


def _cut_lines(c: dict) -> list[dict]:
    return [{"speaker": r["speaker"], "text": r["text"]} for r in fr.duo_lines(c)]


def _detail(p: dict) -> dict:
    cast = _cast_by_label(p["id"])
    by_id = {m["id"]: m for m in cast.values()}
    people = {}
    for label in LABELS:
        m = cast.get(label) or {}
        ch = db.get_character(m["character_id"]) if m.get("character_id") else None
        v = db.get_voice(m["voice_id"]) if m.get("voice_id") else None
        people[label] = {"cast_id": m.get("id"), "character_id": m.get("character_id"), "voice_id": m.get("voice_id"),
                         "costume": m.get("costume") or "",
                         "character": ch and {"id": ch["id"], "name": ch["name"], "image_url": _media(ch["image_path"])},
                         "voice": v and {"id": v["id"], "name": v["name"], "audio_url": _media(v["reference_audio_path"])}}
    cuts = []
    for c in db.list_follow_cuts(p["id"]):
        first = (by_id.get(c["cast_id"]) or {}).get("label") or "A"
        second = (by_id.get(c["cast_id2"]) or {}).get("label") or ("B" if first == "A" else "A")
        lines = _cut_lines(c)
        pair = sorted({first, second})
        try:
            spans = json.loads(c["speech_spans"]) if c.get("speech_spans") and c.get("clip_path") else None
        except ValueError:
            spans = None
        timing = None
        try:
            timing = json.loads(c["timing"]) if c.get("timing") else None
        except ValueError:
            pass
        cuts.append({"id": c["id"], "n": c["position"] + 1, "scene": c.get("scene_ko") or "", "lines": lines,
                     "pair": pair,
                     "bg_id": c.get("bg_id"), "status": c["status"], "error": c.get("error_message"),
                     "clip_url": _media(c["clip_path"]), "clip_sec": c.get("clip_sec"), "spans": spans,
                     "render_sec": c.get("render_sec"), "timing": timing})
    blocks = []
    for i, (a, _) in enumerate(BLOCKS):
        bg_id = cuts[a]["bg_id"] if a < len(cuts) else None
        prev = blocks[-1]["bg_id"] if blocks else None
        bg = db.get_background(bg_id) if bg_id else None
        blocks.append({"start": a + 1, "bg_id": bg_id, "keep": i > 0 and bg_id == prev,
                       "background": bg and {"id": bg["id"], "name": bg["name"], "image_url": _media(bg["image_path"])}})
    stage = fr.RENDER_STAGE.get(p["id"])
    job_id = (_ACTIVE_RENDERS.get(p["id"]) or (None, None))[0]  # (job id, render epoch) on this app
    job = jobs.get_job(job_id) if job_id else None
    return {"id": p["id"], "title": p["title"], "created_at": p["created_at"], "people": people, "cuts": cuts,
            "blocks": blocks, "final_url": _media(p.get("final_video_path")),
            "running": bool(job and job["status"] in ("queued", "running")),
            "job_error": job.get("error") if job and job["status"] == "error" else None,
            "stage": stage and stage.get("text"), "fast": bool(p.get("fast_preview")), "original": _original()}


# ---------------------------------------------------------------- list / create / delete

@router.get("")
def list_tests():
    return [{"id": p["id"], "title": p["title"], "created_at": p["created_at"],
             "final_url": _media(p.get("final_video_path"))}
            for p in db.list_follow_projects(is_template=False) if p.get("duo") == 1]


class Create(BaseModel):
    title: str = ""
    from_original: bool = True  # fill the 8 cuts with the original video's lines, speakers and pairs


@router.post("")
def create_test(payload: Create):
    n = len(list_tests()) + 1
    p = db.create_follow_project(payload.title.strip() or f"두 화자 8컷 테스트 {n}", "", "", 0.0,
                                 CUTS * _DEFAULT_CUT_SEC, "")
    with db.get_conn() as conn:
        conn.execute("UPDATE follow_projects SET duo = 1, is_template = 0, use_still = 1, match_reference = 0 "
                     "WHERE id = ?", (p["id"],))
    cast = {label: db.create_follow_cast(p["id"], label) for label in LABELS}
    orig = (_original() or {}).get("cuts") if payload.from_original else None
    for i in range(CUTS):
        o = orig[i] if orig and i < len(orig) else None
        start, end = (o["start"], o["end"]) if o else (i * _DEFAULT_CUT_SEC, (i + 1) * _DEFAULT_CUT_SEC)
        c = db.create_follow_cut(p["id"], i, start, end)
        fields = {"people": 2, "cast_id": cast["A"]["id"], "cast_id2": cast["B"]["id"], "framing": "medium",
                  "camera": "locked", "status": "pending"}
        if o and o["speaker"] in o["pair"]:
            other = next(x for x in o["pair"] if x != o["speaker"])
            fields.update(cast_id=cast[o["speaker"]]["id"], cast_id2=cast[other]["id"], line=o["line"],
                          duo_lines=json.dumps([{"speaker": o["speaker"], "text": o["line"]}], ensure_ascii=False),
                          scene_ko=o["action"], action=o["action"])
        db.update_follow_cut(c["id"], **fields)
    return _detail(db.get_follow_project(p["id"]))


@router.get("/{pid}")
def get_test(pid: int):
    return _detail(_require(pid))


@router.delete("/{pid}")
def delete_test(pid: int):
    _require(pid)
    if _running(pid):
        raise HTTPException(409, "만드는 중에는 지울 수 없어요")
    db.delete_follow_project(pid)
    return {"ok": True}


# ---------------------------------------------------------------- people (A / B)

class PersonIn(BaseModel):
    character_id: int | None = None
    voice_id: int | None = None
    costume: str | None = None


def _clear_clips(pid: int, cut_ids: list[int] | None = None) -> None:
    with db.get_conn() as conn:
        sql = ("UPDATE follow_cuts SET clip_path = NULL, clip_sec = NULL, spoken_line = NULL, speech_spans = NULL, "
               "status = 'pending', error_message = NULL WHERE project_id = ?")
        args: list = [pid]
        if cut_ids is not None:
            if not cut_ids:
                return
            sql += f" AND id IN ({','.join('?' * len(cut_ids))})"
            args += cut_ids
        conn.execute(sql, args)
        conn.execute("UPDATE follow_projects SET final_video_path = NULL WHERE id = ?", (pid,))


@router.patch("/{pid}/people/{label}")
def set_person(pid: int, label: str, payload: PersonIn):
    _require(pid)
    if _running(pid):
        raise HTTPException(409, "만드는 중에는 바꿀 수 없어요")
    m = _cast_by_label(pid).get(label)
    if not m:
        raise HTTPException(404, "A · B · C만 있어요")
    fields = payload.model_dump(exclude_none=True)
    if "character_id" in fields and not db.get_character(fields["character_id"]):
        raise HTTPException(404, "인물이 없어요")
    if "voice_id" in fields and not db.get_voice(fields["voice_id"]):
        raise HTTPException(404, "목소리가 없어요")
    changes = {k: v for k, v in fields.items() if v != m.get(k)}
    if changes:
        db.update_follow_cast(m["id"], **changes, still_path=None)
        _clear_clips(pid)
    return _detail(db.get_follow_project(pid))


# ---------------------------------------------------------------- the 8 cuts and the places

class LineIn(BaseModel):
    speaker: str
    text: str


class CutIn(BaseModel):
    scene: str = ""
    pair: list[str] = ["A", "B"]  # the two people on screen in this cut
    lines: list[LineIn] = []


class BlockIn(BaseModel):
    bg_id: int | None = None
    keep: bool = False  # 4컷 / 7컷: keep the place of the block before


class SaveIn(BaseModel):
    title: str | None = None
    cuts: list[CutIn]
    blocks: list[BlockIn]
    fast: bool | None = None


@router.put("/{pid}")
def save_test(pid: int, payload: SaveIn):
    p = _require(pid)
    if _running(pid):
        raise HTTPException(409, "만드는 중에는 고칠 수 없어요")
    if len(payload.cuts) != CUTS or len(payload.blocks) != len(BLOCKS):
        raise HTTPException(400, "컷 8개와 배경 3구간이 필요해요")
    cast = _cast_by_label(pid)
    # the place of each block (4 / 7 may keep the one before)
    block_bg: list[int | None] = []
    for i, b in enumerate(payload.blocks):
        bg = block_bg[-1] if i > 0 and b.keep else b.bg_id
        if bg is not None and not db.get_background(bg):
            raise HTTPException(404, "배경이 없어요")
        block_bg.append(bg)
    changed: list[int] = []
    cuts = db.list_follow_cuts(pid)
    for c, cin in zip(cuts, payload.cuts):
        n = c["position"] + 1
        pair = list(dict.fromkeys(cin.pair))
        if len(pair) != 2 or any(x not in LABELS for x in pair):
            raise HTTPException(400, f"{n}번 컷: 화면에 나올 두 사람을 A·B·C 중에서 골라 주세요")
        lines = [ln for ln in cin.lines if ln.text.strip()]
        if len(lines) > MAX_LINES:
            raise HTTPException(400, f"{n}번 컷: 대사는 컷마다 {MAX_LINES}줄까지예요")
        for ln in lines:
            if ln.speaker not in pair:
                raise HTTPException(400, f"{n}번 컷: '{ln.text.strip()}'를 말하는 {ln.speaker}가 이 컷 화면에 없어요 "
                                         f"(이 컷은 {pair[0]}·{pair[1]})")
        first = lines[0].speaker if lines else pair[0]
        other = pair[1] if first == pair[0] else pair[0]
        bg = next(block_bg[i] for i, (a, z) in enumerate(BLOCKS) if a <= c["position"] < z)
        rows = [{"speaker": ln.speaker, "text": ln.text.strip()} for ln in lines]
        new = {"cast_id": cast[first]["id"], "cast_id2": cast[other]["id"],
               "line": rows[0]["text"] if rows else "", "line2": "\n".join(r["text"] for r in rows[1:]),
               "duo_lines": json.dumps(rows, ensure_ascii=False) if rows else None,
               "bg_id": bg, "scene_ko": cin.scene.strip(), "people": 2}
        if new["scene_ko"] != (c.get("scene_ko") or ""):
            new["action"] = ""  # translated again on 8컷 생성
        diff = {k: v for k, v in new.items() if v != c.get(k)}
        if diff:
            db.update_follow_cut(c["id"], **diff)
            if set(diff) - {"scene_ko"} or "action" in diff:
                changed.append(c["id"])
    _clear_clips(pid, changed)
    fields = {}
    if payload.title is not None and payload.title.strip():
        fields["title"] = payload.title.strip()
    if payload.fast is not None and int(payload.fast) != int(p.get("fast_preview") or 0):
        fields["fast_preview"] = int(payload.fast)
        _clear_clips(pid)
    if fields:
        db.update_follow_project(pid, **fields)
    return _detail(db.get_follow_project(pid))


# ---------------------------------------------------------------- 8컷 생성

def _running(pid: int) -> bool:
    job_id = (_ACTIVE_RENDERS.get(pid) or (None, None))[0]  # (job id, render epoch) on this app
    job = jobs.get_job(job_id) if job_id else None
    return bool(job and job["status"] in ("queued", "running"))


def _check_ready(pid: int) -> None:
    cast = _cast_by_label(pid)
    cuts = db.list_follow_cuts(pid)
    by_id = {m["id"]: m["label"] for m in cast.values()}
    used = sorted({by_id.get(c["cast_id"]) for c in cuts} | {by_id.get(c["cast_id2"]) for c in cuts} - {None})
    for label in used:
        m = cast.get(label) or {}
        if not m.get("character_id"):
            raise HTTPException(400, f"{label} 인물 사진을 먼저 고르거나 올려 주세요")
        if not m.get("voice_id"):
            raise HTTPException(400, f"{label} 목소리를 먼저 고르거나 올려 주세요")
    empty = [c["position"] + 1 for c in cuts if not (c["line"] or "").strip()]
    if empty:
        raise HTTPException(400, f"대사가 없는 컷: {', '.join(map(str, empty))}번")
    if not cuts[0].get("bg_id"):
        raise HTTPException(400, "1~3컷 배경을 골라 주세요")


def _translate_scenes(pid: int) -> None:
    """The user's Korean scene note goes into the prompt in English, translated as it is (not reworded). A place
    described in Korean on upload too (follow_render.cut_place reads that translation)."""
    import re
    for bg_id in {c.get("bg_id") for c in db.list_follow_cuts(pid) if c.get("bg_id")}:
        desc = ((db.get_background(bg_id) or {}).get("description") or "").strip()
        if re.search(r"[가-힣]", desc) and not db.get_translation(desc, "tr_en"):
            fr.set_stage(pid, "배경 설명 영어로 옮기는 중")
            db.put_translation(desc, "tr_en", ollama_client.translate_prompt_text(desc, "en").strip())
    todo = [c for c in db.list_follow_cuts(pid) if (c.get("scene_ko") or "").strip() and not (c["action"] or "").strip()]
    for i, c in enumerate(todo):
        fr.set_stage(pid, f"장면 설명 영어로 옮기는 중 ({i + 1}/{len(todo)})")
        text = c["scene_ko"].strip()
        if not re.search(r"[가-힣]", text):
            db.update_follow_cut(c["id"], action=text)
            continue
        en = db.get_translation(text, "tr_en")
        if not en:
            en = ollama_client.translate_prompt_text(text, "en")
            db.put_translation(text, "tr_en", en)
        db.update_follow_cut(c["id"], action=en.strip())


def _generate_job(pid: int, todo: list[int]) -> dict:
    import time
    started = time.monotonic()
    fr.RENDER_STAGE[pid] = {"started": time.time(), "text": "준비 중"}
    try:
        _translate_scenes(pid)
        try:  # all voices first (one TTS load), then the stills and videos cut by cut
            fr.prewarm_voices(pid)
        except Exception:  # noqa: BLE001 - only a speed-up; each cut makes its own voices
            pass
        todo = [cid for cid in todo if (c := db.get_follow_cut(cid)) and not c["clip_path"]]
        out = fr.render_cut_batch(todo)  # (this app checks clips inside the batch; there is no end_check to skip)
        cuts = db.list_follow_cuts(pid)
        if all(c["clip_path"] and c["status"] == "done" for c in cuts):
            fr.set_stage(pid, "8컷 이어 붙이는 중")
            final, _ = fr.assemble(db.get_follow_project(pid), cuts)
            db.update_follow_project(pid, final_video_path=final)
            out["final"] = final
    except Exception as exc:
        for cid in todo:
            c = db.get_follow_cut(cid)
            if c and c["status"] in ("queued", "rendering"):
                db.update_follow_cut(cid, status="error", error_message=fr.friendly_error(exc))
        raise
    finally:
        fr.RENDER_STAGE.pop(pid, None)
    db.update_follow_project(pid, last_render_sec=round(time.monotonic() - started, 1))
    return out


@router.post("/{pid}/generate")
async def generate(pid: int):
    _require(pid)
    if _running(pid):
        return {"already_running": True}
    _check_ready(pid)
    cuts = db.list_follow_cuts(pid)
    todo = [c["id"] for c in cuts if not c["clip_path"]]
    with db.get_conn() as conn:
        conn.execute("UPDATE follow_projects SET final_video_path = NULL WHERE id = ?", (pid,))
    for cid in todo:  # before the job starts: the batch only makes cuts that are waiting
        db.update_follow_cut(cid, status="queued", error_message=None)
    job_id = jobs.start_job(_generate_job, pid, todo)
    _ACTIVE_RENDERS[pid] = (job_id, fr.render_epoch(pid))
    return {"job_id": job_id, "queued": len(todo)}


@router.post("/{pid}/cuts/{n}/remake")
def remake_cut(pid: int, n: int):
    """Throw away one cut's clip (a new seed) so the next 8컷 생성 makes it again."""
    _require(pid)
    if _running(pid):
        raise HTTPException(409, "만드는 중이에요")
    c = next((c for c in db.list_follow_cuts(pid) if c["position"] == n - 1), None)
    if not c:
        raise HTTPException(404, "컷이 없어요")
    with db.get_conn() as conn:
        conn.execute("UPDATE follow_cuts SET render_seed = (random() & 281474976710655) WHERE id = ?", (c["id"],))
    _clear_clips(pid, [c["id"]])
    return _detail(db.get_follow_project(pid))
