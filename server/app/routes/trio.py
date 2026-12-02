"""세 사람 한 번에 (2026-11-10) -- /api/trio. See app/trio_render.py.

A test is a follow project with duo = 2 (kept out of every other list like the 8컷 tests): cast rows A, B, C
(photo, voice, outfit), the place on the project (background_id), and the lines / scene / picture / seeds in
media/follow/<id>/trio.json. Nothing renders unless the user presses 합성 or 한 번에 생성.
"""
import json
import os
import subprocess
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app import db, jobs, trio_export, trio_precompose, trio_render as tr
from app.config import MEDIA_DIR
from app.routes.follow import _media
from app.routes import duo as duo_routes

router = APIRouter(prefix="/api/trio", tags=["trio"])
_JOBS: dict[int, str] = {}  # test id -> running job (합성 or 생성)


def _require(pid: int) -> dict:
    p = db.get_follow_project(pid)
    if not p or p.get("duo") != 2:
        raise HTTPException(404, "테스트를 찾을 수 없어요")
    return p


def _job(pid: int) -> dict | None:
    jid = _JOBS.get(pid)
    return jobs.get_job(jid) if jid else None


def _running(pid: int) -> bool:
    j = _job(pid)
    return bool(j and j["status"] in ("queued", "running"))


def _original() -> dict | None:
    o = duo_routes._original()
    if not o:
        return None
    return {"video_url": o["video_url"], "title": o["title"],
            "lines": [{"n": c["n"], "start": c["start"], "end": c["end"], "speaker": c["speaker"], "text": c["line"],
                       "to": next((x for x in c["pair"] if x != c["speaker"]), None), "action": c["action"]}
                      for c in o["cuts"]]}


def _detail(p: dict) -> dict:
    cast = tr.cast_by_label(p["id"])
    people = {}
    for label in tr.LABELS:
        m = cast.get(label) or {}
        ch = db.get_character(m["character_id"]) if m.get("character_id") else None
        v = db.get_voice(m["voice_id"]) if m.get("voice_id") else None
        people[label] = {"character_id": m.get("character_id"), "voice_id": m.get("voice_id"),
                         "costume": m.get("costume") or "",
                         "character": ch and {"id": ch["id"], "name": ch["name"], "image_url": _media(ch["image_path"]),
                                              "gender": ch.get("gender")},
                         "voice": v and {"id": v["id"], "name": v["name"], "audio_url": _media(v["reference_audio_path"]),
                                         "gender": v.get("gender")}}
    meta = tr.load_meta(p["id"])
    bg = db.get_background(p["background_id"]) if p.get("background_id") else None
    j = _job(p["id"])
    still = meta.get("still") if meta.get("still") and (MEDIA_DIR / meta["still"]).exists() else None
    segs = []
    for sg in tr.segments(p, meta):
        sb = db.get_background(sg["bg_id"]) if sg["bg_id"] else None
        st = tr.still_for(meta, sg["bg_id"]) if meta.get("still") else None
        segs.append({"label": sg["label"], "bg_id": sg["bg_id"], "bg_name": sb["name"] if sb else None,
                     "still_url": _media(st) if st and (MEDIA_DIR / st).exists() else None})
    return {"id": p["id"], "title": p["title"], "people": people,
            "background": bg and {"id": bg["id"], "name": bg["name"], "image_url": _media(bg["image_path"])},
            "background_id": p.get("background_id"), "scene": meta.get("scene") or "",
            "block_bgs": meta.get("block_bgs") or [None] * (len(tr.BLOCKS) - 1), "segments": segs,
            "lines": meta.get("lines") or [], "still_url": _media(still), "prompt": meta.get("prompt_edit") or "",
            "used_prompt": meta.get("prompt") if p.get("final_video_path") else None,
            "final_url": _media(p.get("final_video_path")), "spans": meta.get("spans") if p.get("final_video_path") else None,
            "clip_sec": meta.get("clip_sec"), "render_sec": p.get("last_render_sec"),
            "fast": bool(p.get("fast_preview")), "running": _running(p["id"]),
            "job_kind": (j or {}).get("kind_label"), "stage": tr.STAGE.get(p["id"]),
            "job_error": j.get("error") if j and j["status"] == "error" else None,
            "original": _original(), "judge": _judge(p), **_record(p, meta),
            "count": _count(p["id"]), "menu_count": _menu_count(),
            "still_source": meta.get("still_source") if still else None, "precompose": _precompose(p, meta, cast)}


def _precompose(p: dict, meta: dict, cast: dict) -> dict:
    """미리 만들어 둔 합성 사진: how far the pre-making is, and whether this test's own pictures are ready."""
    st = trio_precompose.status()
    tri = tuple((cast.get(lb) or {}).get("character_id") for lb in tr.LABELS)
    places = tr._bg_ids(p, meta)
    in_set = all(c in st["characters"] for c in tri) and len(set(tri)) == 3
    ready = "none"
    if in_set and all(places) and not any((cast.get(lb) or {}).get("costume") for lb in tr.LABELS):
        ready = trio_precompose.ready(tri, places)
    return {**{k: st[k] for k in ("enabled", "total", "done", "bases_done", "triples", "n_characters", "n_backgrounds",
                                  "avg_sec", "left_hours", "current", "waiting", "last_error", "failed")},
            "in_set": in_set, "ready": ready}


def _record(p: dict, meta: dict) -> dict:
    """The current video's run record (times, tries) and the user's own check of it (재실험 기록표 형식)."""
    if not p.get("final_video_path"):
        return {"run": None, "check": None}
    name = Path(p["final_video_path"]).name
    return {"run": (meta.get("runs") or {}).get(name), "check": (meta.get("checks") or {}).get(name)}


class LineCheck(BaseModel):
    mouth: dict[str, str] = {}   # A/B/C -> "1" | "0" | "판독 불가" | ""  (the user's own eyes)
    codes: list[str] = []        # F1..F6 the user ticked
    flags: list[str] = []        # extra things the user saw on this line
    note: str = ""


class CheckIn(BaseModel):
    lines: list[LineCheck] = []
    flags: list[str] = []        # whole video
    verdict: str = ""            # 성공 / 실패 / 평가불가 / "" -- the user decides, never the app
    note: str = ""


@router.put("/{pid}/check")
def save_check(pid: int, payload: CheckIn):
    p = _require(pid)
    if _running(pid):
        raise HTTPException(409, "만드는 중에는 저장할 수 없어요")
    if not p.get("final_video_path"):
        raise HTTPException(400, "먼저 영상을 만들어 주세요")
    if payload.verdict not in ("", "성공", "실패", "평가불가"):
        raise HTTPException(400, "판정은 성공 · 실패 · 평가불가 중 하나예요")
    meta = tr.load_meta(pid)
    checks = meta.get("checks") or {}
    checks[Path(p["final_video_path"]).name] = {**payload.model_dump(), "saved_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    meta["checks"] = checks
    tr.save_meta(pid, meta)
    trio_export.export_quiet()
    return _detail(db.get_follow_project(pid))


def _v(x) -> str:
    return "" if x is None else str(x)


def _measure_cells(run: dict, i: int) -> list:
    """The objective measurement (scripts/trio_judge.py, fixed rule) of line i, or blanks when not measured."""
    ms = run.get("measure") or {}
    rows = ms.get("lines") or []
    if i >= len(rows):
        return [run.get("version") or "", "", "", "", "측정 안 함", "", ""]
    r = rows[i]
    rule = ms.get("rule") or {}
    return [run.get("version") or "", *[r.get(f"{lb} 입") for lb in tr.LABELS], r.get("코드"),
            " / ".join(_v(r.get(f"{lb} 움직임 중앙값")) for lb in tr.LABELS),
            f"YuNet 입 주변 움직임 T={rule.get('T')} · {rule.get('K')}프레임 연속 · 얼굴 {rule.get('face_min')}"]


def _vm_cells(run: dict, speaker: str) -> list:
    vm = run.get("voice_match") or (tr.voice_match(run["people"]) if run.get("people") else {})
    m = vm.get(speaker) or {}
    if not m:
        return ["기록 없음", ""]
    return [f"{m.get('character')}({m.get('character_gender')}) ← {m.get('voice')}({m.get('voice_gender')})",
            {True: "맞음", False: "안 맞음 (다른 성별 목소리)", None: "?"}[m.get("ok")]]


def _first_cells(run: dict, chk: dict, ln: dict) -> list:
    fs = tr.first_speaker_only(run, chk)
    if not fs:
        return ["", "", "", ""]
    return [f"{'첫 화자' if ln['speaker'] == fs['first'] else '다른 화자'} ({fs['first']}가 처음 말함)",
            f"{fs['first_ok']}/{fs['first_n']}", f"{fs['other_ok']}/{fs['other_n']}", "예" if fs["pattern"] else "아니오"]


def _tl(x: dict, parts: list) -> str:
    return (f"{x['part_label']}번 " if x.get("part_label") and len(parts) > 1 else "") + f"{x['try']}차"


@router.get("/export/records.csv")
def records_csv(scope: str = "current"):
    """기록표: every video made in this menu, one row per line (+ times, tries, the user's check)."""
    import csv
    import io
    from fastapi.responses import Response
    head = ["테스트 ID", "테스트", "영상 번호", "영상 파일", "만든 시각", "생성 방식", "부분(배경별)", "인물 A·B·C (ID 이름)",
            "음성 ID A·B·C", "배경 (1~3/4~6/7~8)", "합성 사진", "길이(s)", "빠른 렌더", "seed", "줄", "화자", "보는 사람", "대사",
            "구간(s)", "말하는 사람 동작", "듣는 사람 동작", "A 입", "B 입", "C 입", "실패 코드", "줄 체크", "줄 비고",
            "영상 전체 체크", "전체 판정", "비고", "생성 시간(s)", "목소리(s)", "음성 트랙(s)", "영상 시도별(s)",
            "ComfyUI 대기(s)", "ComfyUI 실행(s)", "마무리(s)", "재생성 횟수", "재생성 사유", "시도 파일",
            "peak VRAM 영상 생성(MB)", "peak VRAM 시도별(MB)", "peak VRAM 합성(MB)", "체크 저장 시각",
            "화자 목소리-인물 성별", "목소리 맞음", "버전", "측정 A 입", "측정 B 입", "측정 C 입", "측정 코드",
            "측정 A/B/C 움직임 중앙값", "측정 기준", "대사 위치", "구간 안 순서",
            "합성 사진 출처", "합성 기다린 시간(s)", "합성 만든 시간(s)",
            "이 줄 화자 (첫 화자 / 다른 화자)", "첫 화자 대사 맞음 (영상)", "다른 화자 대사 맞음 (영상)",
            "처음 말한 사람만 맞고 나머지 0 (자동)"]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(head)
    for t in sorted(db.list_follow_projects(), key=lambda x: x["id"]):
        if t.get("duo") != 2:
            continue
        meta = tr.load_meta(t["id"])
        for no, (name, run) in enumerate(sorted(((k, v) for k, v in (meta.get("runs") or {}).items()
                                                 if (scope == "all") or ((scope == "current") == trio_export.in_count(v))),
                                                key=lambda kv: kv[1].get("made_at") or ""), 1):
            chk = (meta.get("checks") or {}).get(name) or {}
            spans = run.get("spans") or (meta.get("spans") if t.get("final_video_path", "").endswith(name) else None) or []
            tries = run.get("tries") or []
            parts = run.get("parts") or []
            ppl = run.get("people") or {}
            names = []
            for lb in tr.LABELS:
                cid = (ppl.get(lb) or {}).get("character_id")
                ch = db.get_character(cid) if cid else None
                names.append(f"{lb}:{cid or ''} {ch['name'] if ch else ''}".strip())
            bgs = run.get("block_bgs") or [run.get("background_id")]
            bgn = []
            for b in bgs:
                bg = db.get_background(b) if b else None
                bgn.append(f"{b} {bg['name']}" if bg else "")
            method = (f"배경별 {len(parts)}번 나눠 생성 후 이어 붙임" if len(parts) > 1 else "한 번에 생성 (LTX 1회)")
            lead = [no, name, run.get("made_at"), method,
                    " + ".join(f"{x['label']}번 {x['clip_sec']}s" for x in parts) if len(parts) > 1 else "",
                    " / ".join(names), " / ".join(_v((ppl.get(lb) or {}).get("voice_id")) for lb in tr.LABELS),
                    " / ".join(bgn), " / ".join(sorted({Path(x["still"]).name for x in parts})) if parts
                    else Path(run.get("still") or "").name]
            common = [
                chk.get("verdict", ""), chk.get("note", ""), run.get("total_sec"), run.get("voice_sec"), run.get("tracks_sec"),
                " / ".join(f"{_tl(x, parts)} {_v(x.get('sec'))}" for x in tries),
                " / ".join(f"{_tl(x, parts)} {_v(x.get('wait_sec'))}" for x in tries),
                " / ".join(f"{_tl(x, parts)} {_v(x.get('run_sec'))}" for x in tries),
                run.get("post_sec"), run.get("retries", 0),
                " / ".join(x.get("retry_reason", "") for x in tries if x.get("retry_reason")),
                " / ".join(Path(x["file"]).name for x in tries if x.get("file")),
                run.get("peak_vram_mb") or "기록 없음 (기능 전 영상)",
                " / ".join(f"{_tl(x, parts)} {_v(x.get('peak_vram_mb'))}" for x in tries) if run.get("peak_vram_mb") else "",
                run.get("compose_peak_vram_mb") or ("기록 없음 (기능 전 합성)" if not run.get("peak_vram_mb") else ""),
                chk.get("saved_at", "")]
            for i, ln in enumerate(run.get("lines") or []):
                lc = (chk.get("lines") or [])[i] if i < len(chk.get("lines") or []) else {}
                sp = spans[i] if i < len(spans) else {}
                w.writerow([t["id"], t["title"], *lead, run.get("clip_sec"), "예" if run.get("fast") else "",
                            run.get("seed"), i + 1, ln["speaker"], ln.get("to") or "", ln["text"],
                            f"{sp.get('start', '')}-{sp.get('end', '')}" if sp else "", ln.get("action", ""),
                            "; ".join(f"{k}: {v}" for k, v in (ln.get("react") or {}).items() if v),
                            *[(lc.get("mouth") or {}).get(lb, "") for lb in tr.LABELS],
                            ",".join(lc.get("codes") or []), ", ".join(lc.get("flags") or []), lc.get("note", ""),
                            ", ".join(chk.get("flags") or []), *common, *_vm_cells(run, ln["speaker"]),
                            *_measure_cells(run, i),
                            tr.line_position(run, i)["kind"],
                            f"{tr.line_position(run, i)['part_label']}번 구간 {tr.line_position(run, i)['in_part']}번째",
                            run.get("still_source") or "바로 합성",
                            _v(run.get("compose_wait_sec") if run.get("still_source") else run.get("compose_sec")),
                            _v(run.get("compose_sec")), *_first_cells(run, chk, ln)])
    data = "\ufeff" + buf.getvalue()  # BOM so Excel reads the Korean
    return Response(data.encode("utf-8"), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": "attachment; filename*=UTF-8''trio_records.csv"})


_ROOT = MEDIA_DIR.parent
_LIPPY = _ROOT / "tools" / "lipenv" / "Scripts" / "python.exe"


def _judge(p: dict) -> dict | None:
    """The lip check of the CURRENT video (scripts/trio_judge.py, same rule as the Case 01-32 experiment), or None."""
    f = MEDIA_DIR / "follow" / str(p["id"]) / "trio_judge.json"
    if not p.get("final_video_path") or not f.exists():
        return None
    try:
        j = json.loads(f.read_text(encoding="utf-8"))
    except ValueError:
        return None
    if j.get("video") != Path(p["final_video_path"]).name:
        return None
    return {"ok": j["성공"], "total": j["줄 수"],
            "lines": [{"verdict": r["판정"], "code": r["코드"],
                       "moved": {lb: r[f"{lb} 입"] for lb in tr.LABELS}} for r in j["lines"]]}


@router.post("/{pid}/judge")
def judge(pid: int):
    """📏 립싱크 측정: per line, whose mouth moved (YuNet mouth-area motion, fixed rule T=0.102 / 3 frames)."""
    p = _require(pid)
    if _running(pid):
        raise HTTPException(409, "만드는 중이에요")
    if not p.get("final_video_path"):
        raise HTTPException(400, "먼저 영상을 만들어 주세요")
    r = subprocess.run([str(_LIPPY), str(_ROOT / "scripts" / "trio_judge.py"), str(pid), p["final_video_path"]],
                       cwd=str(_ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600,
                       env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    if r.returncode != 0:
        raise HTTPException(500, "측정 실패: " + (r.stderr or r.stdout)[-300:])
    return _detail(db.get_follow_project(pid))


@router.get("/precompose/status")
def precompose_status():
    """미리 만들기 진행 상황 (세 사람 x 배경 전부)."""
    return trio_precompose.status()


class PrecomposeIn(BaseModel):
    enabled: bool


@router.post("/precompose/enable")
def precompose_enable(payload: PrecomposeIn):
    return trio_precompose.set_enabled(payload.enabled)


@router.get("")
def list_tests():
    return [{"id": p["id"], "title": p["title"], "final_url": _media(p.get("final_video_path")), **_count(p["id"])}
            for p in db.list_follow_projects(is_template=False) if p.get("duo") == 2]


_VIDEO_RE = __import__("re").compile(r"^trio_[0-9a-f]{6}\.mp4$")


def _count(pid: int) -> dict:
    """How many videos this test has made (finished files, oldest first) and how many LTX runs that took (a hard-cut
    retry is a second run). A video made before runs were recorded counts as 1 run."""
    d = MEDIA_DIR / "follow" / str(pid)
    files = sorted((f for f in d.glob("trio_*.mp4") if _VIDEO_RE.match(f.name)), key=lambda f: f.stat().st_mtime)         if d.exists() else []
    runs = tr.load_meta(pid).get("runs") or {}
    # counted since the reset ("카운트 1로", 2026-11-10); a file without a run record is from before
    files = [f for f in files if f.name in runs and trio_export.in_count(runs[f.name])]
    tries = sum(len((runs.get(f.name) or {}).get("tries") or [None]) for f in files)
    return {"videos": len(files), "tries": tries, "order": [f.name for f in files], "since": trio_export.get_since()}


def _menu_count() -> dict:
    tests = [p for p in db.list_follow_projects(is_template=False) if p.get("duo") == 2]
    cs = [_count(p["id"]) for p in tests]
    return {"tests": len(tests), "videos": sum(c["videos"] for c in cs), "tries": sum(c["tries"] for c in cs)}


class Create(BaseModel):
    title: str = ""


@router.post("")
def create_test(payload: Create):
    n = len(list_tests()) + 1
    p = db.create_follow_project(payload.title.strip() or f"세 사람 한 번에 {n}", "", "", 0.0, 10.0, "")
    with db.get_conn() as conn:
        conn.execute("UPDATE follow_projects SET duo = 2, is_template = 0, use_still = 1, match_reference = 0, "
                     "fast_preview = 0 WHERE id = ?", (p["id"],))
    for label in tr.LABELS:
        db.create_follow_cast(p["id"], label)
    o = _original()
    meta = tr.load_meta(p["id"])
    # the original's lines (fixed) and, as a starting point for each movement, the original performer's gesture
    meta["lines"] = [{"speaker": ln["speaker"], "to": ln["to"], "text": ln["text"], "action": ln["action"]}
                     for ln in (o or {}).get("lines", [])]
    tr.save_meta(p["id"], meta)
    return _detail(db.get_follow_project(p["id"]))


@router.post("/{pid}/reset")
def reset_lines(pid: int):
    """🔄 처음부터 다시 쓰기: every line's look-at / movement back to the original, listeners back to 가만히 듣기, the
    prompt back to automatic -- people, voices, place and picture stay, and every video made so far stays in the record."""
    _require(pid)
    if _running(pid):
        raise HTTPException(409, "만드는 중에는 바꿀 수 없어요")
    o = _original()
    meta = tr.load_meta(pid)
    meta["lines"] = [{"speaker": ln["speaker"], "to": ln["to"], "text": ln["text"], "action": ln["action"]}
                     for ln in (o or {}).get("lines", [])]
    meta["prompt_edit"] = None
    meta["spans"] = None
    tr.save_meta(pid, meta)
    _drop(pid, still=False)
    return _detail(db.get_follow_project(pid))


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


def _apply_cached(pid: int) -> None:
    """People or place changed: if the pictures for the new choice are already made, they go on at once (no ④ wait)."""
    try:
        tr.apply_cached(pid)
    except Exception:  # noqa: BLE001 -- only a shortcut; ④ still makes them
        pass


def _drop(pid: int, still: bool) -> None:
    """A change makes the finished video stale (and the picture too, when people / place change)."""
    meta = tr.load_meta(pid)
    if still:
        # people or place changed: a prompt written for the old ones must not be reused (video bb4646, 2026-11-10: the
        # old 'library, man-woman-man' prompt with a new cafe still -> LTX cut to a library at 4 s, people swapped)
        meta.update(still=None, still_seed=None, stills=None, prompt_edit=None)
    meta.update(spans=None)
    tr.save_meta(pid, meta)
    with db.get_conn() as conn:
        conn.execute("UPDATE follow_projects SET final_video_path = NULL WHERE id = ?", (pid,))


class PersonIn(BaseModel):
    character_id: int | None = None
    voice_id: int | None = None
    costume: str | None = None


@router.patch("/{pid}/people/{label}")
def set_person(pid: int, label: str, payload: PersonIn):
    _require(pid)
    if _running(pid):
        raise HTTPException(409, "만드는 중에는 바꿀 수 없어요")
    m = tr.cast_by_label(pid).get(label)
    if not m:
        raise HTTPException(404, "A · B · C만 있어요")
    fields = payload.model_dump(exclude_none=True)
    if "character_id" in fields and not db.get_character(fields["character_id"]):
        raise HTTPException(404, "인물이 없어요")
    if "voice_id" in fields and not db.get_voice(fields["voice_id"]):
        raise HTTPException(404, "목소리가 없어요")
    changes = {k: v for k, v in fields.items() if v != m.get(k)}
    if changes:
        db.update_follow_cast(m["id"], **changes)
        _drop(pid, still=bool(set(changes) & {"character_id", "costume"}))
        if set(changes) & {"character_id", "costume"}:
            _apply_cached(pid)
    return _detail(db.get_follow_project(pid))


class LineIn(BaseModel):
    speaker: str
    text: str
    to: str | None = None
    action: str = ""  # how the speaker moves on this line (Korean is fine)
    react: dict[str, str] = {}  # what each of the other two does while listening (label -> text)


class SaveIn(BaseModel):
    title: str | None = None
    background_id: int | None = None
    scene: str | None = None
    lines: list[LineIn] | None = None
    fast: bool | None = None
    prompt: str | None = None  # ⑥ the final prompt as the user left it ("" = assembled automatically)
    block_bgs: list[int | None] | None = None  # places of lines 4~6 and 7~8 (None / 0 = same as the block before)


@router.put("/{pid}")
def save_test(pid: int, payload: SaveIn):
    p = _require(pid)
    if _running(pid):
        raise HTTPException(409, "만드는 중에는 고칠 수 없어요")
    fields = {}
    place_changed = False
    if payload.title is not None and payload.title.strip():
        fields["title"] = payload.title.strip()
    if payload.background_id is not None and payload.background_id != p.get("background_id"):
        if payload.background_id and not db.get_background(payload.background_id):
            raise HTTPException(404, "배경이 없어요")
        fields["background_id"] = payload.background_id or None
        _drop(pid, still=True)
        place_changed = True
    if payload.block_bgs is not None:
        want = [(b or None) for b in payload.block_bgs[:len(tr.BLOCKS) - 1]]
        want += [None] * (len(tr.BLOCKS) - 1 - len(want))
        for b in want:
            if b and not db.get_background(b):
                raise HTTPException(404, "배경이 없어요")
        meta0 = tr.load_meta(pid)
        if want != (meta0.get("block_bgs") or [None] * (len(tr.BLOCKS) - 1)):
            meta0["block_bgs"] = want
            tr.save_meta(pid, meta0)
            _drop(pid, still=True)  # another place -> the pictures and the prompt are made again
            place_changed = True
    if payload.fast is not None and int(payload.fast) != int(p.get("fast_preview") or 0):
        fields["fast_preview"] = int(payload.fast)
        _drop(pid, still=False)
    if fields:
        db.update_follow_project(pid, **fields)
    if place_changed:
        _apply_cached(pid)
    meta = tr.load_meta(pid)
    if payload.lines is not None:
        # the lines are the original's (speaker, words, order) and cannot be changed (user, 2026-11-10); only who the
        # speaker looks at and how they move are taken from the page
        old = meta.get("lines") or []
        if len(payload.lines) != len(old):
            raise HTTPException(400, "대사는 원본 그대로라 줄을 더하거나 뺄 수 없어요")
        rows = []
        for o, ln in zip(old, payload.lines):
            to = ln.to if ln.to in tr.LABELS and ln.to != o["speaker"] else None
            row = {"speaker": o["speaker"], "to": to, "text": o["text"], "action": ln.action.strip()}
            react = {k: v.strip() for k, v in (ln.react or {}).items()
                     if k in tr.LABELS and k != o["speaker"] and (v or "").strip()}
            if react:
                row["react"] = react
            rows.append(row)
        if rows != meta.get("lines"):
            meta["lines"] = rows
            meta["spans"] = None
            meta["prompt_edit"] = None  # built again from the new lines
            tr.save_meta(pid, meta)
            _drop(pid, still=False)
    if payload.scene is not None and payload.scene.strip() != (meta.get("scene") or ""):
        meta = tr.load_meta(pid)
        meta["scene"] = payload.scene.strip()
        meta["prompt_edit"] = None
        tr.save_meta(pid, meta)
        _drop(pid, still=False)
    if payload.prompt is not None:
        meta = tr.load_meta(pid)
        if (payload.prompt.strip() or None) != meta.get("prompt_edit"):
            meta["prompt_edit"] = payload.prompt.strip() or None
            tr.save_meta(pid, meta)
            _drop(pid, still=False)
    return _detail(db.get_follow_project(pid))


@router.post("/{pid}/prompt")
def make_prompt(pid: int):
    """⑥ 프롬프트 만들기: every step put together (Korean scene / movements translated as they are)."""
    _require(pid)
    if _running(pid):
        raise HTTPException(409, "만드는 중이에요")
    try:
        text = tr.build_prompt(pid)
    except ValueError as e:
        raise HTTPException(400, str(e))
    meta = tr.load_meta(pid)
    meta["prompt_edit"] = text
    tr.save_meta(pid, meta)
    return _detail(db.get_follow_project(pid))


def _start(pid: int, fn, *args) -> dict:
    if _running(pid):
        return {"already_running": True}

    def run():
        try:
            return fn(*args)
        finally:
            tr.STAGE.pop(pid, None)
    _JOBS[pid] = jobs.start_job(run)
    return {"started": True}


class ComposeIn(BaseModel):
    new: bool = False  # 다시 합성: another seed


@router.post("/{pid}/compose")
def compose(pid: int, payload: ComposeIn):
    _require(pid)
    cast = tr.cast_by_label(pid)
    for label in tr.LABELS:
        if not (cast.get(label) or {}).get("character_id"):
            raise HTTPException(400, f"{label} 인물 사진을 먼저 골라 주세요")
    _drop(pid, still=False)
    return _start(pid, tr.compose, pid, payload.new)


@router.post("/{pid}/generate")
def generate(pid: int):
    _require(pid)
    meta = tr.load_meta(pid)
    if not meta.get("still") or not (MEDIA_DIR / meta["still"]).exists():
        raise HTTPException(400, "먼저 ④ 세 사람 합성을 해 주세요")
    try:
        lines = tr.plan_lines(pid)
    except ValueError as e:
        raise HTTPException(400, str(e))
    cast = tr.cast_by_label(pid)
    for lb in sorted({ln["speaker"] for ln in lines}):
        if not (cast.get(lb) or {}).get("voice_id"):
            raise HTTPException(400, f"{lb} 목소리를 먼저 골라 주세요")
    with db.get_conn() as conn:
        conn.execute("UPDATE follow_projects SET final_video_path = NULL WHERE id = ?", (pid,))
    def gen_and_save(pid: int):
        # a pre-made picture in flight finishes first, BEFORE the video's own timer starts (this job is already
        # listed, so the worker starts no new one): the recorded times stay those of the video alone
        tr.STAGE[pid] = "미리 만들던 합성 사진 한 장이 끝나길 기다리는 중 (길어야 30초)"
        trio_precompose.wait_inflight()
        out = tr.generate(pid)
        try:  # 논문용 립싱크 측정 (같은 기준, 영상마다 자동) -- data only, no verdict on the page
            tr.STAGE[pid] = "립싱크 측정 중 (기록용)"
            trio_export.measure(pid, Path(out["final"]).name)
        except Exception:  # noqa: BLE001
            pass
        trio_export.export_quiet()  # PPT 형식 기록 폴더도 바로 갱신
        return out
    return _start(pid, gen_and_save, pid)


@router.post("/export")
def export_records():
    """📁 PPT 형식으로 전부 저장 (Downloads\세사람_한번에_기록)."""
    out = trio_export.export_all()
    return {"folder": str(out), "files": sorted(str(f.relative_to(out)) for f in out.rglob("*") if f.is_file())}
