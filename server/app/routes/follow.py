"""유튜브 따라하기 API: upload a reference clip -> cuts, cast (face + voice + costume), per-cut
prompt/render, final + side-by-side comparison."""
import asyncio
import json
import re
import shutil
import threading
import time
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel
from typing import Literal

from app import db, follow_render as fr, jobs, render_queue, prefetch, follow_limits
from app.config import MEDIA_DIR

router = APIRouter(prefix="/api/follow", tags=["follow"])

_media = lambda p: f"/media/{p}" if p else None  # noqa: E731


class ProjectPatch(BaseModel):
    title: str | None = None
    source_url: str | None = None
    setting: str | None = None
    background_id: int | None = None
    clear_background: bool = False
    fast_preview: bool | None = None
    use_still: bool | None = None
    published: bool | None = None
    description: str | None = None


class FromUrl(BaseModel):
    url: str
    title: str = ""
    start_sec: float = 0.0
    length_sec: float = 10.0
    cast_count: int = 3


class StartRun(BaseModel):
    length_sec: float | None = None


LENGTH_CHOICES = (10,)



class CastPatch(BaseModel):
    label: str | None = None
    character_id: int | None = None
    voice_id: int | None = None
    costume: str | None = None


class CutPatch(BaseModel):
    background_id: int | None = None
    clear_background: bool = False
    setting: str | None = None
    people: Literal[1] | None = None
    cast_id2: int | None = None
    clear_cast2: bool = False
    framing: str | None = None
    camera: str | None = None
    cast_id: int | None = None
    clear_cast: bool = False
    look: str | None = None
    line: str | None = None
    action: str | None = None
    tone: str | None = None
    motion: str | None = None
    ltx_prompt: str | None = None


class CutLook(BaseModel):
    look: Literal["left", "right"]


def _require(pid: int) -> dict:
    p = db.get_follow_project(pid)
    if not p:
        raise HTTPException(404, "project not found")
    return p


def _require_template(pid: int) -> dict:
    """Only admin presets are editable. A viewer's run keeps the admin's tuned prompts as they are:
    viewers pick a video and generate, they don't rewrite prompts (that is what made copies worse)."""
    p = _require(pid)
    if not p["is_template"]:
        raise HTTPException(403, "선택한 영상은 관리자가 맞춰 둔 프롬프트로만 만들 수 있습니다")
    return p


@db.connection_scope()
def _detail(p: dict) -> dict:
    # a viewer's run shows what the admin tuned as the recommendation for that cut
    rec_by_pos: dict[int, dict] = {}
    if p.get("template_id"):
        # the 질문 cards mark the preset's own action and the role that speaks in the cut (2026-11-02)
        roles = {m["id"]: m["label"] for m in db.list_follow_cast(p["template_id"])}
        for t in db.list_follow_cuts(p["template_id"]):
            rec_by_pos[t["position"]] = {**{k: t[k] for k in ("tone", "framing", "camera", "motion", "look", "line",
                                                              "people", "action")},
                                         "cast_label": roles.get(t["cast_id"])}
    cast = db.list_follow_cast(p["id"])
    cast_by_id = {c["id"]: c for c in cast}
    cuts = []
    pf = prefetch.status(p["id"]) if not p.get("is_template") else None
    ready_cuts_set = set((pf or {}).get("ready_cuts", []))
    ready_urls_map = (pf or {}).get("ready_urls", {})
    now_ts = time.time()

    sequence = db.list_follow_cuts(p["id"])
    for c in sequence:
        # 18~20분(1140초) 타임아웃 검사: rendering 또는 queued 상태가 18~20분 이상 지났으면 오류라 판단하고 초기 상태(대기)로 복구
        if c.get("status") in ("rendering", "queued"):
            start_t = fr.CUT_RENDER_START.get(c["id"])
            if start_t and (now_ts - start_t > 1140):
                db.update_follow_cut(c["id"], status="pending", clip_path=None,
                                     error_message="18~20분 시간 초과로 오류라 판단되어 초기 상태(대기)로 복구되었습니다.")
                c = dict(db.get_follow_cut(c["id"]))
                fr.CUT_RENDER_START.pop(c["id"], None)

        ready_clip_url = None
        if not c.get("clip_path") and c["id"] in ready_cuts_set:
            ready_clip_url = ready_urls_map.get(c["id"])

        member = cast_by_id.get(c["cast_id"])
        character = db.get_character(member["character_id"]) if member and member.get("character_id") else None
        voice = db.get_voice(member["voice_id"]) if member and member.get("voice_id") else None
        parts = fr.cut_prompt_parts(p, c, member, character, sequence=sequence, roles=cast_by_id)
        for part in parts:
            part["text_ko"] = db.get_translation(part["text"], "ko")
        auto = fr.join_prompt(parts)
        prompt = fr.timed_custom_prompt(c["ltx_prompt"].strip(), c) if (c["ltx_prompt"] or "").strip() else auto
        cut_bg_id = c.get("background_id") or p.get("background_id")
        cut_bg = db.get_background(cut_bg_id) if cut_bg_id else None
        cut_setting = c.get("setting") or p["setting"]
        cuts.append({
            **c,
            "background_id": cut_bg_id,
            "background": {
                "id": cut_bg_id,
                "name": cut_bg["name"] if cut_bg else None,
                "image_url": _media(cut_bg["image_path"]) if cut_bg else None,
                "prompt_en": cut_setting,
                "prompt_ko": (cut_bg.get("prompt_ko") if cut_bg else None) or db.get_translation(cut_setting, "ko")
            },
            "duration": round(c["end_sec"] - c["start_sec"], 2),
            "ref_clip_url": _media(c["ref_clip_path"]),
            "ref_thumb_url": _media(c["ref_thumb_path"]),
            "clip_url": _media(c["clip_path"]),
            "ready_clip_url": ready_clip_url,
            "prompt_parts": parts,
            "auto_prompt": auto,
            "prompt": prompt,
            "prompt_ko": db.get_translation(prompt, "ko"),
            "line_en": db.get_translation(c["line"], "en") if c["line"] else None,
            "prompt_edited": bool(c["ltx_prompt"]),
            "line_limit": fr.line_char_limit(c, voice),
            "timing": json.loads(c["timing"]) if c.get("timing") else None,
            "recommended": rec_by_pos.get(c["position"]),
            "queue_pos": render_queue.position(c["id"], "cut") if c["status"] == "queued" else None,
        })
    # the preset's own person + voice for each role is the ⭐ in a viewer's cast pickers
    rec_cast = {t["label"]: {"character_id": t["character_id"], "voice_id": t["voice_id"]}
                for t in db.list_follow_cast(p["template_id"])} if p.get("template_id") else {}
    tmpl_cuts = tmpl_cast = None
    for m in cast:
        m["recommended"] = rec_cast.get(m["label"])
        # who this role is in the original, and the cuts it plays: the viewer matches people to roles from this
        m["cut_positions"] = [c["position"] + 1 for c in cuts if c["cast_id"] == m["id"]]
        ref = fr.role_ref_cut(cuts, m["id"])
        if not ref and p.get("template_id"):  # a role this run's length leaves out: still show who it is
            if tmpl_cuts is None:
                tmpl_cuts = db.list_follow_cuts(p["template_id"])
                tmpl_cast = {t["label"]: t["id"] for t in db.list_follow_cast(p["template_id"])}
            ref = fr.role_ref_cut(tmpl_cuts, tmpl_cast.get(m["label"]))
        face = fr.role_face_path(ref["ref_thumb_path"]) if ref else None
        m["ref_face_url"] = _media(fr.rel(face)) if face and face.exists() else None
        m["ref_frame_url"] = _media(ref["ref_thumb_path"]) if ref else None
        ch = db.get_character(m["character_id"]) if m.get("character_id") else None
        m["character_image_url"] = _media(ch["image_path"]) if ch else None
        m["character_name"] = ch["name"] if ch else None
        m["still_url"] = _media(m["still_path"])
        if not m["still_url"] and ch:
            # made before for this person + outfit + place: show it right away instead of "첫 컷 만들 때 생성"
            m["still_url"] = _media(db.get_follow_still(fr.shared_still_key(m, p)))
    bg = db.get_background(p["background_id"]) if p.get("background_id") else None
    with db.get_conn() as conn:
        survey_done = conn.execute("SELECT 1 FROM follow_survey WHERE run_id=? AND answers NOT IN ('','{}')",
                                   (p["id"],)).fetchone() is not None
    assembly = dict(_ASSEMBLY_STATE.get(p["id"], {}))
    return {
        **p,
        "survey_done": survey_done,
        # the place this run is set in: photo (if any) and the prompt in both languages
        "background": {"image_url": _media(bg["image_path"]) if bg else None, "name": bg["name"] if bg else None,
                       "prompt_en": p["setting"],
                       "prompt_ko": (bg.get("prompt_ko") if bg else None) or db.get_translation(p["setting"], "ko")},
        "ref_video_url": _media(p["ref_video_path"]),
        "final_video_url": _media(p["final_video_path"]),
        "compare_video_url": _media(p["compare_video_path"]),
        "assembly": assembly,
        # every cut has a clip, but one was made again after the video was put together ("이 컷 만들기" puts nothing
        # together): the page puts it together again instead of showing the old video (2026-10-31)
        "final_stale": bool(p.get("final_video_path")) and (
            any(not c.get("clip_path") or c["status"] != "done" for c in cuts) or not _assembled_from(p, cuts)),
        "default_setting": fr.DEFAULT_SETTING,
        "bg_group": fr.bg_group_size(p["id"]),  # a place is picked per this many cuts
        "bg_limit": BG_LIMIT,  # with bg_made: "배경 만들기 남은 횟수"
        # each 말투 carries the exact instruction that goes to Qwen3-TTS, so the page can show it
        "tone_options": [{"key": s["key"], "label": s["label"], "instruct": s.get("instruct", ""),
                          "sample_text": s.get("sample_text", "")} for s in fr.tone_styles()],
        "framing_options": [{"key": k, "label": v[1]} for k, v in fr.FRAMINGS.items()],
        "camera_options": [{"key": k, "label": v[1]} for k, v in fr.CAMERAS.items()],
        "motion_options": [{"key": k, "label": v[1]} for k, v in fr.MOTIONS.items()],
        "locked": not p["is_template"],
        "cast": cast,
        "cuts": cuts,
        # what the GPU is doing for this project right now (shown in the "만드는 중" bar)
        "render_stage": fr.stage_snapshot(p["id"], cuts, assembly),
        # seconds left of that render (pictures, voices, videos and the final check), same numbers as "estimate"
        "eta": fr.render_eta(p, cuts, (pf or {}).get("ready_cuts", []), assembly),
        # what is being made ahead of time, and which cuts are already made with these exact settings
        "prefetch": pf,
        # what "전부 만들기" would take now -- grows with a new place / person, shrinks as things are made ahead
        "estimate": fr.estimate_render(p, (pf or {}).get("ready_cuts", []), cuts),
        "speed_warn": fr.speed_warnings(),
    }


@router.get("/progress")
def progress():
    """What the GPU is doing right now, for the "만드는 중" bar: ComfyUI's own step counter."""
    import httpx

    from app import comfy_client
    out = {"comfyui": False, "running": False, "step": 0, "total": 0, "queue": 0, "url": None}
    url = comfy_client.resolve_url()
    if not url:
        return out
    out["url"] = url
    try:
        r = httpx.get(f"{url}/queue", timeout=3)
        out["comfyui"] = r.status_code == 200
        q = r.json()
        out["running"] = bool(q.get("queue_running"))
        out["queue"] = len(q.get("queue_pending", []))
    except Exception:  # noqa: BLE001
        return out
    return out


@router.get("/jobs/{job_id}")
def job_status(job_id: str):
    job = jobs.get_job(job_id)
    if not job:
        raise HTTPException(404, "job not found")
    return job


@router.get("")
def list_projects(kind: str = "template"):
    return [p for p in db.list_follow_projects(is_template=(kind == "template")) if not p.get("duo")]


def _clean_costume_ko(text: str) -> str:
    """학생들이 이해하기 쉽도록 인물 복장·헤어를 한글로 간단 명료하게 요약"""
    if not text:
        return "단정한 일상복"
    t = text.lower()
    hair = []
    if "bob" in t or "chin-length" in t:
        hair.append("단발머리")
    elif "two-block" in t:
        hair.append("투블럭 컷")
    elif "middle part" in t or "curtain" in t:
        hair.append("가르마 헤어")
    elif "ponytail" in t:
        hair.append("포니테일")
    elif "wavy" in t or "curly" in t:
        hair.append("웨이브 헤어")
    elif "long" in t and "hair" in t:
        hair.append("긴 생머리")
    elif "short" in t and "hair" in t:
        hair.append("숏컷")

    outfit = []
    if "track jacket" in t:
        outfit.append("회색 트레이닝 자켓")
    elif "pinstriped" in t or "shirt jacket" in t:
        outfit.append("스트라이프 셔츠")
    elif "t-shirt" in t or "crew-neck" in t:
        color = "블랙" if "black" in t else ("화이트" if "white" in t else "")
        outfit.append(f"{color} 티셔츠".strip())
    elif "hoodie" in t:
        outfit.append("후드티")
    elif "blazer" in t or "suit" in t:
        outfit.append("단정한 정장 자켓")
    elif "knit" in t or "sweater" in t:
        outfit.append("니트 스웨터")
    elif "cardigan" in t:
        outfit.append("가디건")
    elif "shirt" in t:
        outfit.append("셔츠")
    elif "jacket" in t:
        outfit.append("자켓")

    parts = []
    if hair:
        parts.append("/".join(hair))
    if outfit:
        parts.append(" & ".join(outfit))
    res = " · ".join(parts)
    return res if res else "단정한 일상복"


def _clean_bg_summary_ko(p: dict, cuts: list[dict]) -> dict:
    """학생들이 이해하기 쉽도록 배경 정보를 한글로 간단 명료하게 정리"""
    # 1. 컷별 개별 배경이 지정되었는지 확인
    cut_bg_ids = [c["background_id"] for c in cuts if c.get("background_id")]
    if cut_bg_ids:
        unique_bgs = []
        seen = set()
        for bid in cut_bg_ids:
            if bid not in seen:
                seen.add(bid)
                b_row = db.get_background(bid)
                if b_row:
                    unique_bgs.append(b_row)
        if len(unique_bgs) == 1:
            bg = unique_bgs[0]
            return {
                "name": bg["name"],
                "image_url": _media(bg.get("image_path")),
                "prompt_ko": bg.get("prompt_ko") or f"{bg['name']} (선택된 배경)",
            }
        elif len(unique_bgs) > 1:
            names = [b["name"] for b in unique_bgs[:3]]
            thumb = _media(unique_bgs[0].get("image_path"))
            return {
                "name": f"컷별 맞춤 배경 ({', '.join(names)} 등 {len(unique_bgs)}곳)",
                "image_url": thumb,
                "prompt_ko": f"컷마다 {len(unique_bgs)}개의 다양한 장소를 적용하여 다채롭게 연출했습니다.",
            }

    # 2. 프로젝트 단일 background_id 가 있는 경우
    if p.get("background_id"):
        bg = db.get_background(p["background_id"])
        if bg:
            return {
                "name": bg["name"],
                "image_url": _media(bg.get("image_path")),
                "prompt_ko": bg.get("prompt_ko") or f"{bg['name']} (선택된 배경)",
            }

    # 3. setting 텍스트 기반인 경우
    setting = (p.get("setting") or "").lower()
    ref_thumb = cuts[0].get("ref_thumb_path") if cuts and cuts[0].get("ref_thumb_path") else None
    thumb_url = _media(ref_thumb) if ref_thumb else None

    if "board-game" in setting or "board game" in setting or "cafe" in setting:
        return {
            "name": "보드게임 카페",
            "image_url": thumb_url,
            "prompt_ko": "따뜻한 조명과 보드게임 상자들이 가득한 아늑한 카페 공간",
        }
    if "convenience" in setting:
        return {
            "name": "비 오는 편의점",
            "image_url": thumb_url,
            "prompt_ko": "밝은 형광등 불빛과 진열대가 있는 편의점 내부",
        }
    if "classroom" in setting or "school" in setting:
        return {
            "name": "대학교 강의실",
            "image_url": thumb_url,
            "prompt_ko": "책상과 칠판이 있는 밝고 차분한 대학교 강의실",
        }
    if "pc" in setting or "gaming" in setting:
        return {
            "name": "밝은 PC방",
            "image_url": thumb_url,
            "prompt_ko": "화려한 LED 조명과 게이밍 모니터가 있는 PC방",
        }
    if "subway" in setting or "train" in setting:
        return {
            "name": "지하철 전동차",
            "image_url": thumb_url,
            "prompt_ko": "창밖 풍경이 스쳐 지나가는 지하철 전동차 내부",
        }

    # 기본값
    name = p.get("setting", "").split(":")[0].strip() if p.get("setting") else "기본 배경"
    if len(name) > 20 or not any(ord(ch) >= 0xAC00 and ord(ch) <= 0xD7A3 for ch in name):
        name = "스튜디오 / 카페"
    return {
        "name": name,
        "image_url": thumb_url,
        "prompt_ko": "자연스러운 조명과 편안한 분위기의 일상 공간",
    }


@router.get("/history")
def history(limit: int = 30):
    """이전에 만들었던 완성 영상 목록 (영상 + 사용된 배경 + 사용된 인물)"""
    out = []
    projects = db.list_follow_projects()
    for p in projects:
        final_path = p.get("final_video_path")
        if not final_path:
            continue
        full_final = MEDIA_DIR / final_path
        if not full_final.exists():
            continue

        cuts = db.list_follow_cuts(p["id"])
        bg_summary = _clean_bg_summary_ko(p, cuts)

        cast_list = []
        for m in db.list_follow_cast(p["id"]):
            ch = db.get_character(m["character_id"]) if m.get("character_id") else None
            raw_costume = m.get("costume") or ""
            cast_list.append({
                "id": m["id"],
                "label": m.get("label") or "인물",
                "character_name": ch["name"] if ch else "지정 인물",
                "character_image_url": _media(ch["image_path"]) if ch else None,
                "still_url": _media(m.get("still_path")),
                "costume": _clean_costume_ko(raw_costume),
                "costume_raw": raw_costume,
            })

        out.append({
            "id": p["id"],
            "title": p.get("title") or f"완성 영상 #{p['id']}",
            "created_at": p.get("created_at") or "",
            "length_sec": p.get("length_sec") or 10,
            "total_sec": p.get("total_sec"),  # first place / 만들기 to the finished video
            "final_video_url": _media(final_path),
            "compare_video_url": _media(p.get("compare_video_path")),
            "background": bg_summary,
            "cast": cast_list,
        })
        if len(out) >= limit:
            break
    return out


@router.get("/survey/summary")  # before "/{pid}/..."
def survey_summary():
    """How many runs each school / grade made, and how each survey question was answered (counts)."""
    rows = db.list_follow_survey()
    school: dict[str, int] = {}
    grade: dict[str, int] = {}
    questions: dict[str, dict[str, int]] = {}
    for r in rows:
        if r["school"]:
            school[r["school"]] = school.get(r["school"], 0) + 1
            key = f"{r['school']} {r['grade']}".strip()
            grade[key] = grade.get(key, 0) + 1
        try:
            answers = json.loads(r["answers"] or "{}")
        except ValueError:
            answers = {}
        for q, a in answers.items():
            questions.setdefault(q, {})
            questions[q][a] = questions[q].get(a, 0) + 1
    # names and emails stay in the DB (follow_survey): only how many people wrote something is reported here
    return {"runs": len(rows), "answered": sum(1 for r in rows if r["answers"] not in ("", "{}")),
            "first_visits": sum(r.get("attendance") == "first" for r in rows),
            "return_visits": sum(r.get("attendance") == "repeat" for r in rows),
            "wrote_contact": sum(1 for r in rows if r.get("name") or r.get("email")),
            "school": school, "grade": grade, "questions": questions}


@router.get("/catalog")
def catalog():
    """영상 선택하기: published admin presets."""
    out = []
    for p in db.list_follow_projects(is_template=True, published_only=True):
        cuts = db.list_follow_cuts(p["id"])
        cast = db.list_follow_cast(p["id"])
        portraits = [db.get_character(m["character_id"]) for m in cast[:3] if m.get("character_id")]
        out.append({
            "id": p["id"], "title": p["title"], "description": p["description"], "length_sec": p["length_sec"],
            "cut_count": len(cuts), "cast_count": len(cast),
            "portraits": [_media(ch["image_path"]) for ch in portraits if ch and ch.get("image_path")],
            "thumb_url": _media(cuts[len(cuts) // 2]["ref_thumb_path"]) if cuts else None,
            "ref_video_url": _media(p["ref_video_path"]),
            # a choice is offered only if the preset's cuts actually reach that far
            "length_options": [n for n in LENGTH_CHOICES if p["length_sec"] >= n - 0.5] or [round(p["length_sec"])],
        })
    return out


@router.post("/catalog/{tid}/start")
async def start_from_catalog(tid: int, payload: StartRun | None = None):
    t = _require(tid)
    max_sec = payload.length_sec if payload and payload.length_sec else None
    if max_sec and max_sec > t["length_sec"] + 0.5:
        raise HTTPException(400, f"이 영상은 {round(t['length_sec'])}초까지만 준비되어 있습니다")
    if not (t["is_template"] and t["published"]):
        raise HTTPException(404, "선택할 수 없는 영상입니다")
    # only prompts the admin wrote by hand are frozen; the others are rebuilt from the run's own choices,
    # otherwise a viewer's 샷 크기/시선/말투/움직임/행동 changed nothing in the prompt (2026-09-30)
    frozen = {c["id"]: c["prompt"] for c in _detail(t)["cuts"] if c["prompt_edited"]}
    run = db.get_follow_project(db.copy_follow_project(tid, frozen, max_sec, dialogue_coverage=True, viewer_visit=True))
    if max_sec:
        db.update_follow_project(run["id"], ref_video_path=fr.ref_for_length(t, run["length_sec"]))
    # fill the Korean/English explanations in the background (instant when already cached), so a
    # new run never shows an untranslated prompt
    jobs.start_job(_fill_translations, run["id"])
    jobs.start_job(fr.make_role_faces, tid)  # the original faces for the role picker; made once per preset
    _ensure_place(run["id"])
    _remember_looks(run["id"])
    _chain_looks(run["id"])
    prefetch.request(run["id"])  # start making its stills, voices and clips while the viewer looks around
    return _detail(db.get_follow_project(run["id"]))


@router.get("/precompose")  # before "/{pid}" too
def precompose_status():
    """미리 합성: how many of the people pictures / voices for every person, place and voice are made (app/precompose.py)."""
    from app import precompose
    return precompose.status()


@router.post("/precompose")
def precompose_start():
    from app import precompose
    return {"started": precompose.start(), **precompose.status()}


@router.get("/motions")  # before "/{pid}", which would take "motions" as a run id
def motions():
    """The 행동 lines with their test result (✅ = moved clearly, mouth in view, face kept toward the camera)."""
    return [{**m, "sample_url": _media(m["sample_path"])} for m in db.list_motions()]


@router.get("/{pid}")
def get_project(pid: int):
    return _detail(_require(pid))


@router.post("/{pid}/save-preset")
def save_preset(pid: int):
    """Snapshot the current cast, effective prompts, seeds and shot choices for future runs."""
    p = _require(pid)
    detail = _detail(p)
    if not detail["cuts"]:
        raise HTTPException(400, "저장할 컷이 없습니다")
    if any(c["status"] in ("queued", "rendering") for c in detail["cuts"]):
        raise HTTPException(409, "생성이 끝난 뒤 기준으로 저장해 주세요")
    new_id = db.copy_follow_project(pid, {c["id"]: c["prompt"] for c in detail["cuts"]})
    db.update_follow_project(new_id, is_template=1, published=1,
                             title=p["title"] + " · 저장한 기준",
                             description="저장한 캐스팅·구도·프롬프트·시드로 다시 만들기")
    return {"id": new_id, "title": db.get_follow_project(new_id)["title"]}


@router.post("")
def create_project(video: UploadFile = File(...), title: str = Form(""), source_url: str = Form(""),
                   start_sec: float = Form(0.0), length_sec: float = Form(10.0), cast_count: int = Form(3)):
    length_sec = max(2.0, min(length_sec, 10.0))
    project = db.create_follow_project(title or (video.filename or "따라하기"), source_url, "", start_sec,
                                       length_sec, fr.DEFAULT_SETTING)
    pdir = fr.project_dir(project["id"])
    src = pdir / f"source{Path(video.filename or '').suffix or '.mp4'}"
    with src.open("wb") as f:
        shutil.copyfileobj(video.file, f)
    return _build_project(project, src, start_sec, length_sec, cast_count)


@router.post("/from-url")
def create_from_url(payload: FromUrl):
    """Admin: fetch just [start, start+length] of a video page (yt-dlp) and cut it like an upload."""
    length = max(2.0, min(payload.length_sec, 10.0))
    project = db.create_follow_project(payload.title or payload.url, payload.url, "", payload.start_sec,
                                       length, fr.DEFAULT_SETTING)
    pdir = fr.project_dir(project["id"])
    try:
        src = fr.download_section(payload.url, payload.start_sec, length, pdir)
        if not payload.title:
            db.update_follow_project(project["id"], title=src.stem.split("__", 1)[-1] or payload.url)
    except Exception as exc:  # noqa: BLE001
        db.delete_follow_project(project["id"])
        shutil.rmtree(pdir, ignore_errors=True)
        raise HTTPException(400, f"영상 가져오기 실패: {exc}") from exc
    # the downloaded file already starts at start_sec
    return _build_project(db.get_follow_project(project["id"]), src, 0.0, length, payload.cast_count)


def _build_project(project: dict, src: Path, start_sec: float, length_sec: float, cast_count: int) -> dict:
    pdir = fr.project_dir(project["id"])
    try:
        ref = pdir / "ref.mp4"
        total = fr.trim_reference(src, ref, start_sec, length_sec)
        if total < 0.5:
            raise ValueError("시작 시간이 영상 길이보다 뒤에 있습니다")
        with db.get_conn() as conn:
            conn.execute("UPDATE follow_projects SET ref_video_path = ?, length_sec = ? WHERE id = ?",
                         (fr.rel(ref), round(total, 2), project["id"]))
        for i in range(max(1, min(cast_count, 4))):
            db.create_follow_cast(project["id"], "ABCD"[i])
        for i, (a, b) in enumerate(fr.plan_cuts(fr.detect_shot_changes(ref), total)):
            cut = db.create_follow_cut(project["id"], i, a, b)
            clip, thumb = pdir / f"ref_cut{i:02d}.mp4", pdir / f"ref_cut{i:02d}.jpg"
            fr.extract_ref_cut(ref, a, b, clip, thumb)
            people, shot = fr.detect_people_and_shot(thumb)
            db.update_follow_cut(cut["id"], ref_clip_path=fr.rel(clip), ref_thumb_path=fr.rel(thumb),
                                 camera=fr.detect_camera(clip), people=people, framing=shot)
    except Exception as exc:  # noqa: BLE001
        db.delete_follow_project(project["id"])
        shutil.rmtree(pdir, ignore_errors=True)
        raise HTTPException(400, f"영상 처리 실패: {exc}") from exc
    finally:
        src.unlink(missing_ok=True)
    return _detail(db.get_follow_project(project["id"]))


@router.patch("/{pid}")
def patch_project(pid: int, payload: ProjectPatch):
    p = _require(pid)
    fields = payload.model_dump(exclude_none=True, exclude={"clear_background"})
    if not p["is_template"]:
        fields = {k: v for k, v in fields.items() if k in ("fast_preview", "use_still", "background_id", "setting")}
    for flag in ("fast_preview", "use_still"):
        if flag in fields:
            fields[flag] = 1 if fields[flag] else 0
    if "published" in fields:
        fields["published"] = 1 if fields["published"] else 0
    if payload.clear_background:
        fields["background_id"] = None
    look_changed = any(k in fields and fields[k] != p[k] for k in ("setting", "background_id"))
    with db.get_conn() as conn:
        for k, v in fields.items():
            if k in ("title", "source_url", "setting", "background_id", "fast_preview", "use_still",
                     "published", "description"):
                conn.execute(f"UPDATE follow_projects SET {k} = ? WHERE id = ?", (v, pid))
        if look_changed:  # every still/clip was made in the old place
            conn.execute("UPDATE follow_cast SET still_path = NULL WHERE project_id = ?", (pid,))
    prefetch.request(pid)
    return _detail(db.get_follow_project(pid))


@router.delete("/{pid}")
def delete_project(pid: int):
    _require(pid)
    prefetch.set_enabled(pid, False)
    db.delete_follow_project(pid)
    shutil.rmtree(fr.FOLLOW_DIR / str(pid), ignore_errors=True)
    return {"ok": True}


class Profile(BaseModel):
    school: str
    grade: str = ""
    # 2026-11-04 (user: "이메일이랑 이름 학교 까지 나이도 넣을수 있게 ... 설문조사에서"): typed on the screen keyboard, may be empty
    name: str = ""
    email: str = ""
    school_name: str = ""
    age: str = ""


class Survey(BaseModel):
    answers: dict[str, str]
    profile: Profile | None = None
    attendance: Literal["first", "repeat", "unknown"] | None = None


class Attendance(BaseModel):
    attendance: Literal["first", "repeat", "unknown"]


@router.post("/{pid}/attendance")
def record_attendance(pid: int, payload: Attendance):
    if _require(pid)["is_template"]:
        raise HTTPException(400, "체험 영상에서만 참여를 기록할 수 있어요")
    db.save_follow_survey(pid, attendance=payload.attendance)
    return {"ok": True}


def _profile_fields(payload: Profile) -> dict:
    return {"school": payload.school.strip()[:20], "grade": payload.grade.strip()[:20],
            "name": payload.name.strip()[:30], "email": payload.email.strip()[:80],
            "school_name": payload.school_name.strip()[:40], "age": "".join(ch for ch in payload.age if ch.isdigit())[:3]}


@router.post("/{pid}/profile")
def save_profile(pid: int, payload: Profile):
    """School and grade from tiles, and name / email / school name / age typed on the screen keyboard -- the end of the
    survey since 2026-11-04 (before that, school and grade before the run started)."""
    _require(pid)
    db.save_follow_survey(pid, **_profile_fields(payload))
    return {"ok": True}


@router.post("/{pid}/survey")
def save_survey(pid: int, payload: Survey):
    """Save the end-of-visit survey and its optional profile together."""
    _require(pid)
    answers = {q.strip()[:120]: a.strip()[:60] for q, a in list(payload.answers.items())[:12]}
    db.save_follow_survey(pid, answers=json.dumps(answers, ensure_ascii=False),
                          **({"attendance": payload.attendance} if payload.attendance else {}),
                          **(_profile_fields(payload.profile) if payload.profile else {}))
    return {"ok": True}


@router.post("/{pid}/cast")
def add_cast(pid: int):
    _require_template(pid)
    n = len(db.list_follow_cast(pid))
    db.create_follow_cast(pid, "ABCDEFGH"[min(n, 7)])
    return _detail(db.get_follow_project(pid))


@router.patch("/{pid}/cast/{cast_id}")
def patch_cast(pid: int, cast_id: int, payload: CastPatch):
    """Admin: everything. Viewer run: only WHO plays the role (face + voice) -- hair, outfit, place and
    prompts stay as the admin tuned them."""
    p = _require(pid)
    m = db.get_follow_cast(cast_id)
    if not m or m["project_id"] != pid:
        raise HTTPException(404, "cast not found")
    fields = payload.model_dump(exclude_none=True)
    if not p["is_template"]:
        fields = {k: v for k, v in fields.items() if k in ("character_id", "voice_id")}
    if fields.get("character_id") and not db.get_character(fields["character_id"]):
        raise HTTPException(404, "character not found")
    if fields.get("voice_id") and not db.get_voice(fields["voice_id"]):
        raise HTTPException(404, "voice not found")
    changes = {k: v for k, v in fields.items() if v != m.get(k)}
    if any(k in changes for k in ("character_id", "costume")):
        changes["still_path"] = None
    if "character_id" in changes and m.get("character_id"):
        # a hand-written prompt names the old person; point it at the new one
        old_who = fr.who_sentence(db.get_character(m["character_id"]))
        new_who = fr.who_sentence(db.get_character(changes["character_id"]))
        for c in db.list_follow_cuts(pid):
            if c["cast_id"] == cast_id and c["ltx_prompt"] and old_who in c["ltx_prompt"]:
                db.update_follow_cut(c["id"], ltx_prompt=c["ltx_prompt"].replace(old_who, new_who))
    if changes:
        db.update_follow_cast(cast_id, **changes)
        if any(k in changes for k in ("character_id", "voice_id", "costume")):
            # clips of this role show the old person / voice
            with db.get_conn() as conn:
                conn.execute(
                    "UPDATE follow_cuts SET clip_path = NULL, clip_sec = NULL, spoken_line = NULL, render_sec = NULL, "
                    "status = CASE WHEN status IN ('queued','rendering') THEN status ELSE 'pending' END "
                    "WHERE project_id = ? AND cast_id = ?", (pid, cast_id))
        prefetch.request(pid)
    return _detail(db.get_follow_project(pid))


def _make_still(pid: int, cast_id: int) -> dict:
    fr.ensure_still(db.get_follow_project(pid), db.get_follow_cast(cast_id))
    return {"ok": True}


@router.post("/{pid}/cast/{cast_id}/still")
async def remake_still(pid: int, cast_id: int):
    """Queue-free still preview: lets people check face + costume before spending clip renders."""
    _require_template(pid)
    m = db.get_follow_cast(cast_id)
    if not m or m["project_id"] != pid:
        raise HTTPException(404, "cast not found")
    db.update_follow_cast(cast_id, still_path=None)
    return {"job_id": jobs.start_job(_make_still, pid, cast_id)}


@router.delete("/{pid}/cast/{cast_id}")
def delete_cast(pid: int, cast_id: int):
    _require_template(pid)
    db.delete_follow_cast(cast_id)
    return _detail(db.get_follow_project(pid))


@router.patch("/{pid}/cuts/{cut_id}")
def patch_cut(pid: int, cut_id: int, payload: CutPatch):
    return _patch_cut(pid, cut_id, payload)


@router.patch("/{pid}/cuts/{cut_id}/look")
def set_cut_look(pid: int, cut_id: int, payload: CutLook):
    """Save the viewer's screen direction for just this shot."""
    return _patch_cut(pid, cut_id, CutPatch(look=payload.look), pin_look=True)


@router.get("/{pid}/cuts/{cut_id}/gaze-preview")
def preview_gaze(pid: int,cut_id: int,side: Literal["left","right"]):
    p=_require(pid);cut=db.get_follow_cut(cut_id)
    if not cut or cut["project_id"]!=pid: raise HTTPException(404,"컷을 찾을 수 없어요.")
    cast=db.get_follow_cast(cut["cast_id"]) if cut.get("cast_id") else None
    picture=fr.gaze_preview(p,cut,cast,side) if cast else None
    if picture is None: raise HTTPException(404,"이 배우의 구도 사진이 아직 준비되지 않았어요.")
    return Response(picture,media_type="image/jpeg",headers={"Cache-Control":"private, no-cache"})


def _patch_cut(pid: int, cut_id: int, payload: CutPatch, *, pin_look: bool = False):
    p = _require(pid)
    c = db.get_follow_cut(cut_id)
    if not c or c["project_id"] != pid:
        raise HTTPException(404, "cut not found")
    fields = payload.model_dump(exclude_none=True, exclude={"clear_cast", "clear_cast2", "clear_background"})
    if not p["is_template"]:
        fields = {k: v for k, v in fields.items()
                  if k in ("look", "line", "action", "tone", "motion", "framing", "camera", "ltx_prompt",
                           "people", "cast_id2", "background_id", "setting")}
    if payload.clear_background:
        fields["background_id"] = None
        fields["setting"] = None
    if fields.get("framing") is not None and fields["framing"] not in fr.FRAMINGS:
        raise HTTPException(400, "모르는 구도입니다")
    fields["people"] = 1
    if fields.get("camera") is not None and fields["camera"] not in fr.CAMERAS:
        raise HTTPException(400, "모르는 카메라 움직임입니다")
    if not p["is_template"] and fields.get("camera") in fr._SLIDING_PANS:
        fields["camera"] = "handheld"  # a viewer's one-person shot is never panned (fr._steady_camera)
    if fields.get("tone") is not None and fields["tone"] not in {s["key"] for s in fr.tone_styles()}:
        raise HTTPException(400, "모르는 말투입니다")
    if fields.get("motion") is not None and fields["motion"] not in fr.MOTIONS:
        raise HTTPException(400, "모르는 움직임입니다")
    if payload.clear_cast2:
        fields["cast_id2"] = None
    if payload.clear_cast:
        fields["cast_id"] = None
    if "look" in fields and fields["look"] not in ("left", "right"):
        raise HTTPException(400, "look must be left or right")
    if "ltx_prompt" in fields and not fields["ltx_prompt"].strip():
        fields["ltx_prompt"] = None  # empty box = go back to the automatic prompt
    changes = {k: v for k, v in fields.items() if v != c.get(k)}
    if "look" in fields and not p["is_template"]:
        prev = next((x for x in db.list_follow_cuts(pid) if x["position"] == c["position"] - 1), None)
        if _follows_prev(prev, c):
            # 이 챕터의 시선은 앞 챕터로 정해진다. 화면에 오류를 띄우지 않고 요청만 무시한다 (2026-11-19 사용자:
            # "사용자한테 저 화면을 안 띄우면 되잖아 자동으로 그렇게 알아들으면"). An old page may still ask.
            fields.pop("look")
            changes.pop("look", None)
            pin_look = False
    looked = "look" in changes and not p["is_template"] and not pin_look
    if (p.get("template_id") and c.get("ltx_prompt") and "ltx_prompt" not in fields
            and changes.keys() & {"look", "framing", "action", "camera", "motion"}):
        # A copied preset prompt would silently override the viewer's new direction in the renderer.
        source = next((t for t in db.list_follow_cuts(p["template_id"]) if t["position"] == c["position"]), None)
        if source and source["ltx_prompt"] == c["ltx_prompt"]:
            changes["ltx_prompt"] = None
    if "ltx_prompt" in fields and fields["ltx_prompt"] is None and c.get("ltx_prompt"):
        changes["ltx_prompt"] = None
    # a place changes for the cut's whole group of fr.BG_GROUP cuts
    place = {k: fields[k] for k in ("background_id", "setting") if k in fields}
    todo = {cut_id: changes}
    if place:
        for other in fr.bg_group_cuts(c):
            if other["id"] != cut_id:
                diff = {k: v for k, v in place.items() if v != other.get(k)}
                if diff:
                    todo[other["id"]] = diff
    todo = {cid: ch for cid, ch in todo.items() if ch}
    if todo or (pin_look and not c["look_pinned"]):
        with db.get_conn() as conn:
            if pin_look:
                conn.execute("UPDATE follow_cuts SET look_pinned = 1 WHERE id = ?", (cut_id,))
            for cid, ch in todo.items():
                for k, v in ch.items():
                    conn.execute(f"UPDATE follow_cuts SET {k} = ? WHERE id = ?", (v, cid))
                conn.execute(
                    "UPDATE follow_cuts SET clip_path = NULL, clip_sec = NULL, "
                    "status = CASE WHEN status IN ('queued','rendering') THEN status ELSE 'pending' END, "
                    "error_message = NULL WHERE id = ?", (cid,))
                # the spoken text depends on the line, its tone and who says it -- not on a look, a shot or a place
                if any(k in ch for k in ("line", "tone", "cast_id")):
                    conn.execute("UPDATE follow_cuts SET spoken_line = NULL WHERE id = ?", (cid,))
    if looked:
        _remember_looks(pid, keep=cut_id)
    if todo and not p["is_template"]:
        _chain_looks(pid)
    if todo:
        prefetch.request(pid)
    return _detail(db.get_follow_project(pid))


def _remember_looks(pid: int, keep: int | None = None) -> None:
    """같은 인물은 같은 쪽을 본다 (user 2026-11-03: "인물들을 기억 ... 같은 인물이면 같은 곳을 바라봐야"): in a viewer's
    run a person looks the way they looked in their first cut, and every later cut of theirs not made yet follows.
    A cut that is made or being made keeps its look, and so does `keep` (the gaze the viewer just picked); a later
    cut then follows that one.
    대화하는 것처럼 (user 2026-11-04: "카메라는 웬만하면 쳐다보지 않으면서 인물과 인물이 대화 하는 형식"): in a run of a
    preset each speaker of the original looks the way they looked when they first spoke there, so the people talking
    face each other -- viewers who picked the same side for everyone got a run where nobody talked to anybody (1028:
    all left; 1023 and 1067: "빨리빨리" and "아 진짜..." both the same way). The first cut's look, or `keep`'s, says
    whether the whole talk is mirrored. A look the viewer just changed turns every other cut, made ones too."""
    p = db.get_follow_project(pid)
    side = _speakers(p) if p else {}
    with db.get_conn() as conn:
        # An explicit single-shot choice neither inherits nor sets the axis for other shots.
        rows = conn.execute("SELECT id, position, cast_id, look, status, clip_path FROM follow_cuts WHERE project_id = ? "
                            "AND (look_pinned = 0 OR id = ?) ORDER BY position", (pid, keep)).fetchall()
        if side and rows:
            first: dict[str, str] = {}
            partners = {}
            for t in conn.execute("SELECT c.position,c.look,c.framing,c.people,m.label AS listener FROM follow_cuts c "
                                  "LEFT JOIN follow_cast m ON m.id=c.cast_id2 WHERE c.project_id=? ORDER BY c.position",
                                  (p["template_id"],)):
                first.setdefault(side.get(t["position"]), t["look"] or "right")
                a, b = side.get(t["position"]), t["listener"]
                if a and b and a != b and (t["framing"] == "wide" or t["people"] >= 2):
                    partners.setdefault(a, []).append(b)
                    partners.setdefault(b, []).append(a)
            # Give each connected exchange a stable axis even if two original wide shots carried
            # the same default look. Mirroring a viewer's choice below flips the entire exchange.
            assigned = set()
            for start in list(first):
                if start in assigned:
                    continue
                pending = [start]
                assigned.add(start)
                while pending:
                    a = pending.pop()
                    for b in partners.get(a, ()):
                        if b not in assigned:
                            first[b] = "left" if first[a] == "right" else "right"
                            assigned.add(b)
                            pending.append(b)
            base = lambda r: first.get(side.get(r["position"]), "right")  # noqa: E731
            lead = next((r for r in rows if r["id"] == keep), rows[0])
            flip = (lead["look"] or "right") != base(lead)
            for r in rows:
                want = {"left": "right", "right": "left"}.get(base(r), base(r)) if flip else base(r)
                if r["id"] == lead["id"] or (r["look"] or "right") == want:
                    continue
                if keep is None and (r["clip_path"] or r["status"] in ("queued", "rendering")):
                    continue
                conn.execute("UPDATE follow_cuts SET look = ?, clip_path = NULL, clip_sec = NULL, "
                             "status = CASE WHEN status IN ('queued','rendering') THEN status ELSE 'pending' END "
                             "WHERE id = ? AND look_pinned = 0", (want, r["id"]))
            return
        seen: dict[int, str] = {}
        for r in rows:
            if not r["cast_id"]:
                continue
            look = r["look"] or "right"
            fixed = r["id"] == keep or r["clip_path"] or r["status"] in ("queued", "rendering")
            if not fixed and seen.get(r["cast_id"], look) != look:
                look = seen[r["cast_id"]]
                conn.execute("UPDATE follow_cuts SET look = ?, status = CASE WHEN status = 'done' THEN 'pending' "
                             "ELSE status END WHERE id = ? AND look_pinned = 0", (look, r["id"]))
            seen[r["cast_id"]] = look


def _same_person_as_prev(prev: dict | None, cut: dict) -> bool:
    """이어지는 같은 인물 (user 2026-11-18: "한 인물이 한쪽을 쳐다보면 다음 컷에도 그 인물이면 쳐다보는 쪽 못 고치게"): a
    one-person shot straight after a one-person shot of the same person. 1783 chapters 2-3 had the same man looking
    left, then right, because each chapter's gaze was its own choice."""
    return bool(prev and cut.get("cast_id") and prev.get("cast_id") == cut["cast_id"]
                and (prev.get("people") or 1) < 2 and (cut.get("people") or 1) < 2)


def _follows_prev(prev: dict | None, cut: dict) -> bool:
    """A one-person shot straight after a one-person shot: its gaze comes from that shot."""
    return bool(prev and cut.get("cast_id") and prev.get("cast_id")
                and (prev.get("people") or 1) < 2 and (cut.get("people") or 1) < 2)


def _chained_look(prev: dict, cut: dict) -> str:
    """대화처럼 마주 본다 (user 2026-11-19: "사용자가 왼쪽 고르면 그다음 인물 나올때는 무조건 오른쪽"): the same person
    keeps the previous shot's side, another person looks the other way. 1833 ch7->8 and 1783 ch5->6 had two
    different people both looking left, which read as nobody talking to anybody."""
    side = prev.get("look") or "right"
    return side if _same_person_as_prev(prev, cut) else ("left" if side == "right" else "right")


def _chain_looks(pid: int) -> None:
    """In a viewer's run, every one-person shot after a one-person shot takes its gaze from that shot
    (_chained_look), so only the first shot's gaze is a choice. A shot whose gaze changes this way loses its clip and
    is made again (one being made is made again when it finishes)."""
    p = db.get_follow_project(pid) or {}
    preset = {t["position"]: t.get("ltx_prompt") for t in db.list_follow_cuts(p["template_id"])} \
        if p.get("template_id") else {}
    with db.get_conn() as conn:
        rows = [dict(r) for r in conn.execute("SELECT id, position, cast_id, people, look, ltx_prompt FROM follow_cuts "
                                              "WHERE project_id = ? ORDER BY position", (pid,))]
        for prev, r in zip([None] + rows, rows):
            if _follows_prev(prev, r) and (r["look"] or "right") != _chained_look(prev, r):
                r["look"] = _chained_look(prev, r)
                if r["ltx_prompt"] and r["ltx_prompt"] == preset.get(r["position"]):
                    # a copied preset prompt would keep the preset's direction in the renderer (as in _patch_cut)
                    conn.execute("UPDATE follow_cuts SET ltx_prompt = NULL WHERE id = ?", (r["id"],))
                conn.execute("UPDATE follow_cuts SET look = ?, clip_path = NULL, clip_sec = NULL, "
                             "status = CASE WHEN status IN ('queued','rendering') THEN status ELSE 'pending' END, "
                             "error_message = NULL WHERE id = ?", (r["look"], r["id"]))


def _speakers(p: dict) -> dict[int, str]:
    """Who speaks each cut in the original: the preset's role at that position (a viewer's run copies the preset's cuts
    by position). Empty for a preset itself or a project made from scratch."""
    if p.get("is_template") or not p.get("template_id"):
        return {}
    roles = {m["id"]: m["label"] for m in db.list_follow_cast(p["template_id"])}
    return {t["position"]: roles.get(t["cast_id"]) for t in db.list_follow_cuts(p["template_id"])}


def _other_side_people(cut: dict, side: dict[int, str], cuts: list[dict], cast: list[dict]) -> set[int]:
    """한 사람은 한 역할만 (user 2026-11-03): the people in cuts that a different role of the original plays. One person
    on both sides of the talk would look the same way on both sides (_remember_looks), so the viewer can't pick them."""
    mine = side.get(cut["position"])
    who = {m["id"]: m.get("character_id") for m in cast}
    taken = {who.get(x["cast_id"]) for x in cuts
             if mine and x["id"] != cut["id"] and side.get(x["position"]) not in (None, mine)}
    taken.update(who.get(x["cast_id2"]) for x in cuts if mine and side.get(x["position"]) == mine and x["people"] >= 2)
    return taken - {None}


class CutPerson(BaseModel):
    character_id: int


def _voice_for(ch: dict, cast: list[dict], base: dict | None) -> int | None:
    """A voice for a person joining a run: their own, else one of their gender that no role of the run uses yet."""
    if ch.get("voice_id"):
        return ch["voice_id"]
    used = {m.get("voice_id") for m in cast}
    same = [v for v in db.list_voices() if v.get("gender") == ch.get("gender")]
    pick = [v for v in same if v["id"] not in used] or same
    return pick[0]["id"] if pick else (base or {}).get("voice_id")


@router.post("/{pid}/cuts/{cut_id}/person")
def set_cut_person(pid: int, cut_id: int, payload: CutPerson):
    """"이번 영상에는 누가 나오게 할까요?" (2026-11-02): any person, a viewer's run too (patch_cut keeps cast_id for the
    admin). Someone already in the run keeps their role -- outfit and voice; a new person gets a role of their own in the
    outfit of the role this cut had, so the pictures made ahead of time (every person in every role's outfit and place,
    app/precompose.py) are used at once.
    말하는 사람을 기억한다 (user 2026-11-04: "똑같은 사람이 말하는데 왜 똑같은 사람으로 안나옴"): in a viewer's run the
    person goes into every cut the original gives to this cut's speaker, so one speaker stays one person with one voice.
    A cut of theirs already made is made again; one being made is made again when it finishes (cut_signature)."""
    p = _require(pid)
    c = db.get_follow_cut(cut_id)
    if not c or c["project_id"] != pid:
        raise HTTPException(404, "컷을 찾을 수 없습니다")
    ch = db.get_character(payload.character_id)
    if not ch:
        raise HTTPException(404, "인물을 찾을 수 없습니다")
    cast = db.list_follow_cast(pid)
    cuts = db.list_follow_cuts(pid)
    side = _speakers(p)
    now = next((m.get("character_id") for m in cast if m["id"] == c["cast_id"]), None)
    if not p["is_template"] and ch["id"] != now and ch["id"] in _other_side_people(c, side, cuts, cast):
        raise HTTPException(409, "이 사람은 다른 역할로 이미 나와요. 다른 사람을 골라 주세요")
    base = next((m for m in cast if m["id"] == c["cast_id"]), None)
    wardrobe = (base or {}).get("costume") or ""
    role = next((m for m in cast if m.get("character_id") == ch["id"]
                 and (m.get("costume") or "") == wardrobe), None)
    if not role:
        labels = {m["label"] for m in cast}
        label = next((x for x in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if x not in labels), None)
        if label is None:
            label = next(f"R{n}" for n in range(1, len(labels) + 2) if f"R{n}" not in labels)
        role = db.create_follow_cast(pid, label)
        role = db.update_follow_cast(role["id"], character_id=ch["id"], voice_id=_voice_for(ch, cast, base),
                                     costume=wardrobe)
    mine = side.get(c["position"])
    todo = [x["id"] for x in cuts if (x["id"] == cut_id or (mine and side.get(x["position"]) == mine))
            and x["cast_id"] != role["id"]]
    if todo:
        listeners = []
        if mine:
            template_roles = {m["id"]: m["label"] for m in db.list_follow_cast(p["template_id"])}
            listener_positions = {t["position"] for t in db.list_follow_cuts(p["template_id"])
                                  if template_roles.get(t["cast_id2"]) == mine}
            listeners = [x for x in cuts if x["position"] in listener_positions
                         and x["cast_id2"] and x["cast_id2"] != role["id"]]
        with db.get_conn() as conn:
            for x in todo:
                conn.execute("UPDATE follow_cuts SET cast_id = ?, spoken_line = NULL, clip_path = NULL, clip_sec = NULL, "
                             "status = CASE WHEN status IN ('queued','rendering') THEN status ELSE 'pending' END, "
                             "error_message = NULL WHERE id = ?", (role["id"], x))
            for x in listeners:
                if x["people"] < 2:
                    conn.execute("UPDATE follow_cuts SET cast_id2=? WHERE id=?", (role["id"], x["id"]))
                    continue
                conn.execute("UPDATE follow_cuts SET cast_id2=?, clip_path=NULL, clip_sec=NULL, "
                             "status=CASE WHEN status IN ('queued','rendering') THEN status ELSE 'pending' END, "
                             "error_message=NULL WHERE id=?", (role["id"], x["id"]))
        if not p["is_template"]:
            _remember_looks(pid)
            _chain_looks(pid)
        prefetch.request(pid)
    return _detail(db.get_follow_project(pid))


@router.post("/{pid}/cuts/{cut_id}/render")
def render_cut(pid: int, cut_id: int):
    _require(pid)
    c = db.get_follow_cut(cut_id)
    if not c or c["project_id"] != pid:
        raise HTTPException(404, "cut not found")
    if not c["cast_id"]:
        raise HTTPException(400, "이 컷에 나올 인물을 먼저 고르세요")
    fr.mark_work_started(pid)
    if c['status'] == 'error':
        db.update_follow_cut(cut_id, render_seed=int(uuid4().hex[:12], 16))
    return {"state": render_queue.enqueue(cut_id, "cut")}


@router.post("/{pid}/cuts/{cut_id}/adopt-ready")
def adopt_ready_clip(pid: int, cut_id: int):
    """Adopt the pre-made/cached clip directly as this cut's finished video (0s)."""
    p = _require(pid)
    c = db.get_follow_cut(cut_id)
    if not c or c["project_id"] != pid:
        raise HTTPException(404, "컷을 찾을 수 없습니다")
    clip_rel = fr.cut_ready_clip(cut_id)
    if not clip_rel:
        pf = prefetch.status(pid)
        c_url = (pf.get("ready_urls") or {}).get(cut_id)
        if c_url and c_url.startswith("/media/"):
            clip_rel = c_url[len("/media/"):]
    if not clip_rel or not (fr.MEDIA_DIR / clip_rel).exists():
        raise HTTPException(400, "미리 만들어 둔 영상이 없습니다")
    dest = fr.project_dir(pid) / f"cut{c['position']:02d}_{cut_id}_{uuid4().hex[:8]}.mp4"
    shutil.copy(fr.MEDIA_DIR / clip_rel, dest)
    sec = fr.probe_duration(dest)
    db.update_follow_cut(cut_id, clip_path=fr.rel(dest), clip_sec=round(sec, 2),
                         render_sec=0.1, status="done", error_message=None)
    request_assembly(pid)
    return _detail(db.get_follow_project(pid))


# One "전부 만들기" per project at a time. Clicking it again (or from a second tab) used to start
# another job, and every extra job piled more prompts into ComfyUI until the waits timed out.
_ACTIVE_RENDERS: dict[int, tuple[str, int]] = {}  # run -> (job id, its fr.RENDER_EPOCH)


@follow_limits.bounded()
def _render_all_job(pid: int, todo: list[int], epoch: int | None = None) -> dict:
    """Voices first (one TTS load for the whole project), then the clips a few per GPU job.
    The cuts were already marked 대기 when the button was pressed."""
    import time
    epoch = fr.render_epoch(pid) if epoch is None else epoch
    started = time.monotonic()
    fr.RENDER_STAGE[pid] = {"started": time.time(), "text": "준비 중"}
    fr.begin_work(pid, todo)
    try:
        try:  # all pictures first, then all voices, then all videos: each model is loaded once
            fr.prewarm_stills(pid, only=todo)
        except Exception:  # noqa: BLE001 - only a speed-up; each cut makes its own still if this failed
            pass
        if fr.render_epoch(pid) != epoch:
            return {"cancelled": True}
        from app import comfy_client
        with comfy_client.render_session():  # voices and videos without other work in between
            try:
                result = fr.prewarm_voices(pid)
            except Exception:  # noqa: BLE001 - only a speed-up; each cut makes its own voice if this failed
                result = {"voices": 0}
            todo = [cid for cid in todo if (c := db.get_follow_cut(cid)) and not c["clip_path"]]
            # Generate pending clips consecutively, then inspect them with one Ollama
            # residency. A ComfyUI job still contains only one clip; no VRAM increase.
            out = {**result, **fr.render_cut_batch(todo, batch_size=min(8, max(1, len(todo))), epoch=epoch), "queued": len(todo)}
    except Exception as exc:
        # anything left at 대기/만드는 중 would sit there forever (seen 2026-09-22 when gemma dropped out)
        if fr.render_epoch(pid) == epoch:  # after a 취소 these cuts belong to the next job
            for cid in todo:
                c = db.get_follow_cut(cid)
                if c and c["status"] in ("queued", "rendering"):
                    db.update_follow_cut(cid, status="error", error_message=fr.friendly_error(exc))
        raise
    if fr.render_epoch(pid) != epoch:
        return out  # cancelled meanwhile: the next job reports and puts the video together
    db.update_follow_project(pid, last_render_sec=round(time.monotonic() - started, 1))
    fr.RENDER_STAGE.pop(pid, None)

    request_assembly(pid)

    jobs.start_job(_fill_translations, pid)  # the lesson notes, now that the GPU is free
    return out


def start_render_all(pid: int, retry: bool = True) -> dict:
    cuts = db.list_follow_cuts(pid)
    p = db.get_follow_project(pid)
    if (p and cuts and all(c['status'] == 'done' and c.get('clip_path') for c in cuts)
            and _assembled_from(p, cuts)):
        # An old page may request render-all again after completion. Keep its original
        # duration and avoid scheduling a no-op render/translation/assembly round.
        return {'queued': [], 'already_complete': True}
    fr.mark_work_started(pid, retry=retry)
    if fr.over_deadline(pid):
        follow_limits.expire(pid)
        return {"queued": [], "error": follow_limits.MESSAGE}
    running, ran_epoch = _ACTIVE_RENDERS.get(pid) or (None, None)
    if running and ran_epoch == fr.render_epoch(pid):  # a job from before a 취소 is stopping: start anew
        job = jobs.get_job(running)
        if job and job["status"] in ("queued", "running"):
            return {"job_id": running, "already_running": True,
                    "queued": [c["id"] for c in cuts if not c["clip_path"]]}
    # show 대기 on every waiting cut right away -- the voice pass takes a minute before any video
    # starts, and a page that still said "아직 안 만든 컷" looked like the button did nothing
    todo = [c["id"] for c in cuts if not c["clip_path"] and c["status"] not in ("queued", "rendering")]
    epoch = fr.render_epoch(pid)
    for cid in todo:  # before the job starts: it only makes cuts that are waiting
        if db.get_follow_cut(cid)['status'] == 'error':
            db.update_follow_cut(cid, render_seed=int(uuid4().hex[:12], 16))
        db.update_follow_cut(cid, status="queued", error_message=None)
    job_id = jobs.start_job(_render_all_job, pid, todo, epoch)
    _ACTIVE_RENDERS[pid] = (job_id, epoch)
    return {"job_id": job_id, "queued": [c["id"] for c in cuts if not c["clip_path"]]}


def resume_interrupted(pids: list[int]) -> None:
    """After a restart (watchdog, crash, update) carry on with the renders that were cut off, instead of
    leaving the viewer's run half made -- on 2026-09-22 a user's run stopped after 1 of 8 cuts when the
    server was restarted. Waits for ComfyUI first; the watchdog may still be starting it."""
    import threading
    import time

    from app import comfy_client

    def go():
        for _ in range(36):
            if comfy_client.resolve_url(force=True):
                break
            time.sleep(5)
        for pid in pids:
            p = db.get_follow_project(pid)
            if p and not p.get("duo") and all(c["cast_id"] for c in db.list_follow_cuts(pid)):  # 두 화자: on 8컷 생성 only
                start_render_all(pid, retry=False)
    if pids:
        threading.Thread(target=go, daemon=True, name="resume-renders").start()


class PrefetchSwitch(BaseModel):
    on: bool | None = None  # None = the page was opened: carry on where it stopped (e.g. after a restart)


@router.post("/{pid}/prefetch")
def prefetch_switch(pid: int, payload: PrefetchSwitch):
    p = _require(pid)
    if p["is_template"]:
        return {"prefetch": None}
    if payload.on is None:
        prefetch.resume(pid)
    else:
        prefetch.set_enabled(pid, payload.on)
    return {"prefetch": prefetch.status(pid)}


@router.post("/{pid}/prefetch/hold")
def prefetch_hold(pid: int):
    """The viewer started typing in a box that ✨ cleans up: keep the GPU free for that for a little while."""
    _require(pid)
    prefetch.touch()
    prefetch.hold()
    return {"ok": True}


@router.post("/{pid}/render-all")
async def render_all(pid: int):
    _require(pid)
    cuts = db.list_follow_cuts(pid)
    missing = [c["position"] + 1 for c in cuts if not c["cast_id"]]
    if missing:
        raise HTTPException(400, f"인물이 안 정해진 컷: {', '.join(map(str, missing))}")
    return start_render_all(pid)


# The render job puts the video together when its last cut is done, and the page asks for it too when it sees every
# cut done: both ran two seconds apart and every finished run kept a second final and compare video (run 855,
# 2026-10-31). The second call now waits for the first and finds the video already made from these clips.
_ASSEMBLE_LOCKS: dict[int, threading.Lock] = {}
_ASSEMBLY_STATE: dict[int, dict] = {}
_ASSEMBLY_START_LOCK = threading.Lock()


def request_assembly(pid: int, *, retry: bool = False) -> str | None:
    """All completion paths use one idempotent job, including chapter-by-chapter rendering."""
    p = db.get_follow_project(pid)
    if p and p.get('render_error'):
        return None
    cuts = db.list_follow_cuts(pid)
    if not cuts or any(not c.get("clip_path") or c["status"] != "done" for c in cuts):
        return None
    signature = tuple(c["clip_path"] for c in cuts)
    with _ASSEMBLY_START_LOCK:
        state = _ASSEMBLY_STATE.get(pid, {})
        if state.get("status") in ("queued", "running"):
            return state.get("job_id")
        if state.get("status") == "done" and state.get("inputs") == signature:
            p = db.get_follow_project(pid)
            if p and _assembled_from(p, cuts):
                return state.get("job_id")
        if state.get("status") == "error" and state.get("inputs") == signature and not retry:
            return None
        _ASSEMBLY_STATE[pid] = {"status": "queued", "error": None, "inputs": signature,
                                "started": time.time()}
        job_id = jobs.start_job(_run_assemble, pid)
        _ASSEMBLY_STATE[pid]["job_id"] = job_id
        return job_id


def _assembled_from(p: dict, cuts: list[dict]) -> bool:
    """The run's finished and comparison videos are there and newer than every cut clip they are made of."""
    videos = [MEDIA_DIR / v for v in (p.get("final_video_path"), p.get("compare_video_path")) if v]
    clips = [MEDIA_DIR / c["clip_path"] for c in cuts if c.get("clip_path")]
    if len(videos) < 2 or not cuts or len(clips) < len(cuts) or not all(f.exists() for f in videos + clips):
        return False
    newest = max(c.stat().st_mtime for c in clips)
    return all(v.stat().st_mtime >= newest for v in videos)


@follow_limits.bounded()
def _run_assemble(pid: int) -> dict:
    state = _ASSEMBLY_STATE.setdefault(pid, {})
    state.update(status="running", error=None)
    try:
        with _ASSEMBLE_LOCKS.setdefault(pid, threading.Lock()):
            p = db.get_follow_project(pid)
            cuts = db.list_follow_cuts(pid)
            if not p or not cuts or any(c["status"] != "done" or not c.get("clip_path") for c in cuts):
                raise ValueError("장면 제작이 끝나면 다시 합칠 수 있어요")
            if not _assembled_from(p, cuts):
                final, compare = fr.assemble(p, cuts)
                current = db.list_follow_cuts(pid)
                if ([(c["id"], c["clip_path"], c["status"]) for c in current] !=
                        [(c["id"], c["clip_path"], c["status"]) for c in cuts]):
                    raise ValueError("합치는 동안 장면이 바뀌었어요. 새 장면으로 다시 합쳐 주세요")
                follow_limits.check()
                db.update_follow_project(pid, final_video_path=final, compare_video_path=compare)
        fr.mark_finished(pid)
        state.update(status="done", error=None, finished=time.time())
        return {"ok": True}
    except Exception as exc:
        state.update(status="error", error=f"영상 합치기 실패: {fr.friendly_error(exc)}", finished=time.time())
        raise


@router.post("/{pid}/assemble")
async def assemble(pid: int):
    _require(pid)
    missing = [c["position"] + 1 for c in db.list_follow_cuts(pid)
               if not c["clip_path"] or c["status"] != "done"]
    if missing:
        raise HTTPException(400, f"아직 안 만든 컷: {', '.join(map(str, missing))}")
    if _require(pid).get('render_error'):
        fr.mark_work_started(pid)
    return {"job_id": request_assembly(pid, retry=True)}


def _rescan_job(pid: int) -> dict:
    """Re-read every original cut: how many people, how tight the shot, how the camera moves."""
    changed = 0
    for c in db.list_follow_cuts(pid):
        if not c["ref_thumb_path"]:
            continue
        people, shot = fr.detect_people_and_shot(MEDIA_DIR / c["ref_thumb_path"])
        camera = fr.detect_camera(MEDIA_DIR / c["ref_clip_path"]) if c["ref_clip_path"] else "locked"
        if (people, shot, camera) != (c["people"], c["framing"], c["camera"]):
            db.update_follow_cut(c["id"], people=people, framing=shot, camera=camera)
            changed += 1
    return {"updated": changed}


def _mimic_job(pid: int) -> dict:
    """Watch every original cut and copy its acting (gaze side, emotion -> tone, one movement)."""
    changed = []
    for c in db.list_follow_cuts(pid):
        if not c["ref_clip_path"]:
            continue
        info = fr.describe_original_cut(MEDIA_DIR / c["ref_clip_path"], c["line"] or "")
        if not info:
            continue
        fields = {"action": info["action"]} if info["action"] else {}
        if info["look"]:
            fields["look"] = info["look"]
        # the vision model's emotion word is unreliable (it tends to answer one word for every
        # cut); the admin's tone choice stays. Its concrete action and gaze side are what we copy.
        if fields:
            db.update_follow_cut(c["id"], **fields)
            changed.append({"cut": c["position"] + 1, **info})
    return {"updated": len(changed), "cuts": changed}


@router.post("/{pid}/mimic")
async def mimic(pid: int):
    """관리자: 원본 연기 따라하기 -- read each original cut's acting into the cut settings."""
    _require_template(pid)
    return {"job_id": jobs.start_job(_mimic_job, pid)}


@router.post("/{pid}/rescan")
async def rescan(pid: int):
    _require_template(pid)
    return {"job_id": jobs.start_job(_rescan_job, pid)}


_lesson_translator = ThreadPoolExecutor(max_workers=1, thread_name_prefix="lesson-translation")


def _missing_translations(pid: int) -> list[tuple[str, str]]:
    todo: list[tuple[str, str]] = []
    project = db.get_follow_project(pid)
    if not project:
        return todo
    for c in _detail(project)["cuts"]:
        if c["line"] and not c["line_en"]:
            todo.append((c["line"], "en"))
        if not c["prompt_ko"]:
            todo.append((c["prompt"], "ko"))
        todo += [(part["text"], "ko") for part in c["prompt_parts"] if not part["text_ko"]]
    return list(dict.fromkeys(todo))


def _translate_if_idle(src: str, lang: str) -> bool | None:
    from app import comfy_client, ollama_client
    if db.get_translation(src, lang):
        return False
    if (time.time() - prefetch._last_activity < 90 or comfy_client.lesson_render_gap() or comfy_client._comfy_lock.locked()
            or comfy_client.foreground_busy() or db.has_pending_renders()):
        return None
    db.put_translation(src, lang, ollama_client.translate(src, lang))
    return True


async def _fill_translations(pid: int) -> dict:
    """Yield while the GPU is busy. Waiting lesson notes must leave job threads free for user actions."""
    loop = asyncio.get_running_loop()
    done = 0
    for src, lang in await asyncio.to_thread(_missing_translations, pid):
        started = time.monotonic()
        while True:
            translated = await loop.run_in_executor(_lesson_translator, _translate_if_idle, src, lang)
            if translated is not None:
                done += int(translated)
                break
            if time.monotonic() - started > 3600:
                return {"translated": done, "deferred": True}
            await asyncio.sleep(5)
    return {"translated": done}


@router.post("/{pid}/translate")
async def translate(pid: int):
    """Korean line -> English and English prompt -> Korean, cached by text so presets and every
    viewer run copied from them share the same translations."""
    _require(pid)
    return {"job_id": jobs.start_job(_fill_translations, pid)}




@follow_limits.bounded('cuts')
def render_queued_cuts(cut_ids: list[int], take_more=None) -> None:
    import time
    cuts = [c for c in (db.get_follow_cut(i) for i in cut_ids) if c]
    if not cuts:
        return
    pid = cuts[0]["project_id"]
    ids = [c["id"] for c in cuts]
    fr.RENDER_STAGE.setdefault(pid, {"started": time.time(), "text": "준비 중"})
    fr.begin_work(pid, ids)  # retain the deadline set when this attempt was requested
    try:
        try:  # the people of the whole place group of these cuts in one go (fr.place_group_ids)
            fr.prewarm_stills(pid, only=ids if take_more else fr.place_group_ids(cuts))
        except Exception:  # noqa: BLE001 - only a speed-up
            pass
        if fr.over_deadline(pid):
            fr.stop_for_timeout(pid, ids)
            return
        from app import comfy_client
        with comfy_client.render_session():  # voices and videos without other work in between
            try:
                fr.prewarm_voices(pid, only=ids)
            except Exception:  # noqa: BLE001 - only a speed-up
                pass
            if fr.over_deadline(pid):
                fr.stop_for_timeout(pid, ids)
                return
            options = {"take_more": take_more} if take_more else {}
            fr.render_cut_batch(ids, batch_size=min(8, len(ids)), **options)
    except Exception as exc:
        for cid in ids:
            row = db.get_follow_cut(cid)
            if row and row["status"] in ("queued", "rendering") and not row.get("clip_path"):
                db.update_follow_cut(cid, status="error", error_message=fr.friendly_error(exc))
        raise
    finally:
        if not any(x["status"] in ("queued", "rendering") for x in db.list_follow_cuts(pid)):
            fr.RENDER_STAGE.pop(pid, None)
            request_assembly(pid)


@follow_limits.bounded('cut')
def render_queued_cut(cut_id: int) -> None:
    import time
    c = db.get_follow_cut(cut_id)
    if not c:
        return
    pid = c["project_id"]
    fr.RENDER_STAGE.setdefault(pid, {"started": time.time(), "text": "준비 중"})
    fr.begin_work(pid, [cut_id])
    try:
        fr.render_cut(cut_id)
    finally:
        if not any(x["status"] in ("queued", "rendering") for x in db.list_follow_cuts(pid)):
            fr.RENDER_STAGE.pop(pid, None)
            request_assembly(pid)


class CancelIn(BaseModel):
    reason: str = "시간 초과"


@router.post("/{pid}/cancel")
def cancel_render(pid: int, payload: CancelIn = CancelIn()):
    """Cancel all active rendering cuts, interrupt ComfyUI, and set cuts to error state."""
    from app import comfy_client
    _require(pid)
    fr.cancel_renders(pid)  # the job making this run stops at its next cut (fr.RENDER_EPOCH)
    comfy_client.interrupt_all()
    cuts = db.list_follow_cuts(pid)
    msg = (f"{fr.timeout_message(pid)} ({payload.reason})" if "시간" in payload.reason
           else f"취소했습니다 ({payload.reason}). 다시 만들려면 만들기를 눌러 주세요.")
    for c in cuts:
        if c["status"] in ("queued", "rendering"):
            db.update_follow_cut(c["id"], status="error", error_message=msg)
    fr.RENDER_STAGE.pop(pid, None)
    return _detail(db.get_follow_project(pid))



# ---------------------------------------------------------------- 배경: 예시 · 직접 쓰기 · ChatGPT로 만들기
# (2026-09-30, user) viewers set the place themselves: pick an example photo, write the place in Korean or
# English, or have ChatGPT's image model draw it; the people are then put into that place by the still step.

BG_TIPS = [
    {"ko": "장소 이름부터: '한강 공원 벤치', '편의점 계산대 앞'처럼 어디인지 먼저 적어요.",
     "en": "Start with the place: 'a bench in a Han River park', 'in front of a convenience-store counter'."},
    {"ko": "눈에 보이는 것 3~5개: 가구·소품·벽 색깔을 쉼표로 이어 적으면 그대로 그려져요.",
     "en": "3-5 things you can see: furniture, props, wall colours, separated by commas."},
    {"ko": "빛과 시간대: '저녁 노을빛', '형광등 아래', '비 오는 오후'처럼 조명을 적으면 분위기가 살아요.",
     "en": "Light and time of day: 'warm sunset light', 'under fluorescent lights', 'a rainy afternoon'."},
    {"ko": "사람은 쓰지 마세요: 인물은 다음 단계에서 넣어요. 글자·간판도 영상에 깨져 나와서 빼는 게 좋아요.",
     "en": "Leave people out (they are added next). Avoid readable signs or text; they come out garbled."},
]
BG_WRITING_EXAMPLES = [
    {
        "tag": "편의점",
        "ko": "비 오는 저녁 편의점 안. 계산대와 컵라면 진열대, 창밖에 젖은 거리 불빛, 형광등 조명",
        "en": "inside a convenience store on a rainy evening: the counter, shelves of cup noodles, wet street lights through the window, fluorescent lighting",
    },
    {
        "tag": "한강 공원",
        "ko": "한강 공원 잔디밭. 멀리 다리와 강, 돗자리와 편의점 봉지, 따뜻한 노을빛",
        "en": "a lawn in a Han River park: a bridge and the river in the distance, a picnic mat and convenience-store bags, warm sunset light",
    },
    {
        "tag": "대학교 강의실",
        "ko": "대학교 강의실. 계단식 책상, 앞쪽 큰 칠판과 스크린, 창으로 들어오는 오후 햇빛",
        "en": "a university lecture hall: tiered desks, a large blackboard and projector screen at the front, afternoon sunlight through the windows",
    },
    {
        "tag": "포장마차",
        "ko": "늦은 밤 비 오는 포장마차 안. 주황색 천막과 플라스틱 테이블, 어묵 솥에서 피어오르는 김, 은은한 주황 조명",
        "en": "inside a traditional Korean pojangmacha tent on a rainy night: orange tarpaulin, red plastic tables, steam rising from fish cake broth, warm orange light bulbs",
    },
    {
        "tag": "코인노래방",
        "ko": "작고 아늑한 코인노래방 방 안. 화려한 미러볼과 네온 조명, 벽의 큰 모니터와 마이크 2개, 탬버린",
        "en": "inside a cozy coin karaoke room: a spinning mirror ball casting colorful neon lights, a large lyric monitor on the wall, two microphones, a tambourine",
    },
    {
        "tag": "감성 카페",
        "ko": "원목 인테리어의 조용한 감성 카페. 넓은 통창 밖의 가로수, 창가 테이블과 라탄 의자, 따뜻한 펜던트 조명",
        "en": "a quiet aesthetic cafe with natural wood interior: large floor-to-ceiling windows showing street trees, window table with rattan chairs, warm pendant lamps",
    },
    {
        "tag": "엘리베이터",
        "ko": "현대적인 빌딩 엘리베이터 내부. 광택 나는 스테인리스 벽과 거울, 층수 버튼 패널, 천장 백색 다운라이트",
        "en": "inside a modern building elevator: polished stainless steel walls and mirror, glowing floor button panel, ceiling white downlights",
    },
    {
        "tag": "루프탑 야경",
        "ko": "도심 빌딩 숲 야경이 한눈에 보이는 건물 옥상. 철제 난간, 바닥의 스트링 조명과 나무 벤치, 반짝이는 도시 불빛",
        "en": "a rooftop terrace overlooking city skyscraper night view: metal railing, string fairy lights along wooden deck, a bench, sparkling city lights under dark sky",
    },
    {
        "tag": "심야 지하철",
        "ko": "늦은 밤 한산한 지하철 객차 안. 줄지어 있는 플라스틱 좌석들과 손잡이, 차창 밖 어두운 터널 불빛, 선명한 실내 조명",
        "en": "inside a quiet subway train late at night: rows of stainless steel and plastic seats, hanging hand straps, dark tunnel lights through windows, bright overhead lights",
    },
    {
        "tag": "골목 선술집",
        "ko": "어두운 원목 톤의 아늑한 골목 선술집. 바 테이블과 나무 의자, 은은한 간접 조명, 선반에 진열된 술병들과 작은 소품들",
        "en": "a cozy dim-lit izakaya alley pub: wooden bar counter and bar stools, warm indirect ambient lighting, shelves of bottles and small ceramics",
    },
    {
        "tag": "스터디카페",
        "ko": "조용한 스터디카페 안. 칸막이 1인 책상과 초록색 스탠드 조명, 책꽂이의 두꺼운 책들, 편안한 패브릭 의자",
        "en": "inside a quiet study cafe: partitioned single study desk with a soft green desk lamp, shelves of study books, comfortable fabric chair, muted warm interior",
    },
    {
        "tag": "PC방",
        "ko": "어둑하고 활기찬 PC방 안. 화려한 RGB 게이밍 키보드와 본체 불빛, 듀얼 커브드 모니터, 푹신한 게이밍 의자",
        "en": "inside a bustling PC bang internet cafe: glowing RGB keyboard and computer tower lights in a dim room, dual curved monitors, plush gaming chair",
    },
    {
        "tag": "캠핑장 모닥불",
        "ko": "밤의 캠핑장 텐트 앞마당. 타오르는 모닥불과 장작 연기, 캠핑 의자 두 개, 나무에 걸린 감성 가스 랜턴 불빛",
        "en": "in front of a camping tent at night: crackling campfire with wood smoke, two foldable camp chairs, a glowing warm gas lantern hanging from a tree branch",
    },
    {
        "tag": "회사 회의실",
        "ko": "유리벽으로 둘러싸인 깔끔한 회사 회의실. 긴 대형 회의 테이블과 롤링 의자들, 벽면의 화이트보드와 대형 모니터 화면",
        "en": "a clean corporate conference room with glass walls: long boardroom table with rolling office chairs, a whiteboard on the wall, large presentation TV display",
    },
    {
        "tag": "비 오는 버스정류장",
        "ko": "비 오는 늦은 밤 도로변 버스 정류장. 비를 막아주는 투명 유리 쉘터, 젖은 아스팔트에 반사되는 가로등과 자동차 불빛",
        "en": "a roadside bus stop shelter on a rainy night: transparent glass booth, wet asphalt reflecting streetlights and car headlights, dripping raindrops",
    },
    {
        "tag": "만화카페",
        "ko": "아늑한 복층 구조의 만화카페 굴방. 폭신한 매트와 쿠션, 은은한 무드등, 벽면을 가득 채운 만화책 책장들",
        "en": "a cozy bunk-style nook in a comic book cafe: soft floor mattress with pillows, warm mini mood lamp, bookshelves filled with comic books on wooden wall",
    },
    {
        "tag": "공원 산책로",
        "ko": "봄날 맑은 오후의 동네 공원 산책로. 흩날리는 벚꽃 나무 길, 나무 벤치, 잔디밭 사이로 비치는 따사로운 햇살",
        "en": "a neighborhood park walking path in spring afternoon: blooming cherry blossom trees with falling petals, a wooden park bench, warm sunlight filtering through branches",
    },
    {
        "tag": "패스트푸드점",
        "ko": "도심 패스트푸드점 창가 좌석. 빨간색과 노란색 의자, 아크릴 테이블, 통유리창으로 바쁘게 지나가는 거리 사람들",
        "en": "window seating area of a fast food restaurant in daytime: colorful red and yellow booth chairs, glossy table, large glass window overlooking busy street pedestrians",
    },
]


class OpenAISettings(BaseModel):
    api_key: str | None = None
    model: str | None = None


BG_LIMIT = 8  # places a viewer may draw per video (2026-10-20, user: "8개 맥스")


class BgText(BaseModel):
    text: str
    engine: str = "local"  # "local" = Z-Image-Turbo on this PC (free); "openai" = paid API (needs a key)
    en: str | None = None  # already cleaned up on the page (✨): use as it is
    name: str | None = None
    refine: bool = True  # tidy a rough description with gemma before drawing
    cut_id: int | None = None


class BgUse(BaseModel):
    background_id: int | None = None
    original: bool = False  # back to the preset's own place
    cut_id: int | None = None
    same_space: bool = False  # studio: pick a location once and use its coverage for every group


def _has_korean(text: str) -> bool:
    import re
    return bool(re.search(r"[가-힣]", text or ""))


def _both_languages(text: str) -> tuple[str, str]:
    """(korean, english) for a place description written in either language."""
    from app import ollama_client
    text = text.strip()
    if _has_korean(text):
        return text, ollama_client.translate_prompt_text(text, "en")
    return ollama_client.translate_prompt_text(text, "ko"), text


def _apply_background(pid: int, setting: str, background_id: int | None, cut_id: int | None = None,
                      same_space: bool = False) -> bool:
    """Update background per cut or for the project without wiping existing rendered clips."""
    # a cut already made shows the OLD place: it is made again (2026-10-19, run 276: cuts 4-6 kept the board-game cafe
    # after their place was changed to a bar, and the finished video jumped between places). One being made right now
    # is remade when it finishes (its signature includes the place).
    stale = ("UPDATE follow_cuts SET clip_path = NULL, clip_sec = NULL, render_sec = NULL, status = 'pending', "
             "error_message = NULL WHERE id = ? AND clip_path IS NOT NULL AND status NOT IN ('queued', 'rendering') "
             "AND (IFNULL(background_id, -1) != IFNULL(?, -1) OR IFNULL(setting, '') != IFNULL(?, ''))")
    with db.get_conn() as conn:
        if cut_id:  # the whole group of BG_GROUP cuts gets the place (fr.BG_GROUP)
            conn.execute("BEGIN IMMEDIATE")
            cuts = conn.execute("SELECT id,position,cast_id,background_id,setting FROM follow_cuts WHERE project_id=? "
                                "ORDER BY position", (pid,)).fetchall()
            picked = next((c for c in cuts if c["id"] == cut_id), None)
            if picked is None:
                raise HTTPException(404, "이 영상의 챕터를 찾을 수 없어요")
            size = max(fr.BG_GROUP, -(-len(cuts) // fr.MAX_PLACES))
            group = picked["position"] // size
            first_id = cuts[0]["background_id"]
            family = {}
            camera_positions = []
            if same_space:
                root = first_id if group else background_id
                photo = conn.execute("SELECT parent_id FROM backgrounds WHERE id=?", (root,)).fetchone()
                if photo and photo["parent_id"]:
                    root = photo["parent_id"]
                for b in conn.execute("SELECT id,angle,description FROM backgrounds WHERE id=? OR parent_id=? ORDER BY "
                                      "CASE angle WHEN '' THEN 0 WHEN 'right30' THEN 1 WHEN 'left30' THEN 2 "
                                      "WHEN 'closer' THEN 3 WHEN 'panright' THEN 4 ELSE 5 END, id", (root, root)):
                    family[b["id"]] = b["description"]
                    if b["id"] == root or b["angle"] in ("left30", "right30"):
                        camera_positions.append(b["id"])
                if group and background_id not in family and (first_id or background_id):
                    raise HTTPException(409, "처음 고른 장소 안에서 구도를 골라 주세요")
            turns = [bid for bid in family if bid != background_id] or [background_id]
            prior_views = {c["position"] // size: c["background_id"] for c in cuts if c["position"] % size == 0}
            group_speakers = {}
            changed = False
            for c in cuts:
                n = c["position"] // size
                bid, scene = background_id, setting
                if n != group:
                    if not same_space or group:
                        continue
                    # Keep an intentional angle when the viewer confirms the same location again.
                    bid = (prior_views[n] if first_id == background_id and prior_views.get(n) in family
                           else turns[(n - 1) % len(turns)])
                    scene = family.get(bid, setting)
                if same_space and len(camera_positions) > 1 and c["cast_id"] is not None:
                    # The selected plate frames the group's first speaker. Keep a distinct
                    # camera position for each reply, including repeated cuts of that person.
                    speakers = group_speakers.setdefault(n, {})
                    coverage = [bid, *(view for view in camera_positions if view != bid)]
                    if c["cast_id"] not in speakers:
                        speakers[c["cast_id"]] = coverage[len(speakers) % len(coverage)]
                    bid = speakers[c["cast_id"]]
                    scene = family.get(bid, scene)
                if (c["background_id"], c["setting"]) == (bid, scene):
                    continue
                changed = True
                conn.execute(stale, (c["id"], bid, scene))
                conn.execute("UPDATE follow_cuts SET setting = ?, background_id = ? WHERE id = ?",
                             (scene, bid, c["id"]))
            if not changed:
                return False
        else:
            old = conn.execute("SELECT setting, background_id FROM follow_projects WHERE id = ?", (pid,)).fetchone()
            if old and (old["setting"], old["background_id"]) != (setting, background_id):
                for (cid,) in conn.execute("SELECT id FROM follow_cuts WHERE project_id = ? AND background_id IS NULL",
                                           (pid,)).fetchall():
                    conn.execute(stale, (cid, background_id, setting))
            conn.execute("UPDATE follow_projects SET setting = ?, background_id = ? WHERE id = ?",
                         (setting, background_id, pid))
            conn.execute("UPDATE follow_cuts SET setting = ?, background_id = ? WHERE project_id = ? AND background_id IS NULL",
                         (setting, background_id, pid))
        # the finished video showed the old places: it is put together again once the cuts are made again
        conn.execute("UPDATE follow_projects SET final_video_path = NULL, compare_video_path = NULL WHERE id = ? AND "
                     "EXISTS (SELECT 1 FROM follow_cuts WHERE project_id = ? AND clip_path IS NULL)", (pid, pid))
    # not "the viewer is typing": the people for this place were held back 20 s with the card idle (test runs 244-246);
    # typing in a box still holds them (prefetch.hold from the page)
    prefetch.request(pid, busy=False)
    return True


def _require_idle(pid: int) -> dict:
    p = _require(pid)
    return p


@router.get("/settings/openai")
def openai_settings():
    from app import openai_images
    return openai_images.status()


@router.put("/settings/openai")
def save_openai_settings(payload: OpenAISettings):
    from app import openai_images
    return openai_images.save_settings(payload.api_key, payload.model)


@router.get("/backgrounds/examples")
def background_examples(run_id: int | None = None):
    """Saved places with their photo and the prompt in Korean and English, plus how to write one."""
    from app import bg_angles, openai_images
    every = db.list_backgrounds()
    rows = [b for b in every if not b.get("parent_id") and (b.get("is_example") or b.get("source") in ("gpt", "local"))]
    rows.sort(key=lambda b: (-(b.get("recommended") or 0), -b["id"]))  # ⭐ first
    # the same place made twice (e.g. "비 오는 밤 편의점" x2 from tests) is listed once, the newest picture
    seen: set = set()
    rows = [b for b in rows if not ((k := (b["name"] or "").strip()) in seen or seen.add(k))]
    # A resumed run may still use the previous edition of a recommended place.
    used = {c["background_id"] for c in db.list_follow_cuts(run_id)} if run_id else set()
    used.update(b["parent_id"] for b in every if b["id"] in used and b.get("parent_id"))
    present = {b["id"] for b in rows}
    rows.extend(b for b in every if b["id"] in used and not b.get("parent_id") and b["id"] not in present)
    # 같은 장소 다른 구도 (bg_angles): shown in the next group's picker once one of them is picked
    angles = {b["id"]: [{"id": v["id"], "name": v["name"], "label": bg_angles.LABELS.get(v["angle"], v["angle"]),
                         "image_url": _media(v["image_path"])} for v in bg_angles.variants(b["id"], every)]
              for b in rows if b.get("recommended") or b["id"] in used}
    return {
        "examples": [{"id": b["id"], "name": b["name"], "image_url": _media(b["image_path"]),
                      "prompt_ko": b.get("prompt_ko") or "", "prompt_en": b["description"],
                      "source": b.get("source") or "upload", "recommended": bool(b.get("recommended")),
                      "angles": angles.get(b["id"], [])}
                     for b in rows],
        "tips": BG_TIPS, "writing_examples": BG_WRITING_EXAMPLES,
        "openai": openai_images.status(),
    }


DEFAULT_PLACE = "한강 공원"  # the user's preferred place (2026-11-16); else the first recommended one


def _default_place() -> dict | None:
    """원본 배경 대신 쓰는 기본 장소 (user 2026-11-19: "원본 배경은 없어도 될듯 ... 원본 그걸로 하는건 너무 그런거같아서")."""
    rows = [b for b in db.list_backgrounds() if b.get("recommended") and not b.get("parent_id")]
    rows.sort(key=lambda b: (b.get("name") != DEFAULT_PLACE, -b["id"]))
    return rows[0] if rows else None


def _ensure_place(pid: int) -> None:
    """A viewer's run never uses the original footage's background: with no place picked, the default one goes in for
    every group (same space, the usual camera turns)."""
    cuts = db.list_follow_cuts(pid)
    b = _default_place()
    if cuts and b and not cuts[0].get("background_id"):
        _apply_background(pid, b["description"], b["id"], cuts[0]["id"], same_space=True)


@router.post("/{pid}/background/use")
def use_background(pid: int, payload: BgUse):
    p = _require(pid)  # picking a saved place is instant: the run's clock starts at the first 만들기 (mark_work_started)
    if payload.same_space and not payload.cut_id:
        raise HTTPException(422, "장소를 고를 챕터가 필요해요")
    if payload.original and not p["is_template"] and _default_place():
        # an old page may still offer 원래 장소: a viewer gets the default place instead
        payload = BgUse(**{**payload.model_dump(), "original": False, "background_id": _default_place()["id"]})
    if payload.original:
        t = db.get_follow_project(p["template_id"]) if p.get("template_id") else None
        _apply_background(pid, (t or p)["setting"], (t or {}).get("background_id"), payload.cut_id, payload.same_space)
    else:
        b = db.get_background(payload.background_id) if payload.background_id else None
        if not b:
            raise HTTPException(404, "배경을 찾을 수 없습니다")
        changed = _apply_background(pid, b["description"], b["id"], payload.cut_id, payload.same_space)
        # In the studio a first pick updates the whole run. Its idle prefetch already warms those
        # shots. A second foreground pass would make the first requested chapter wait for all of them.
        if changed and not payload.same_space:
            jobs.start_job(_stills_for_place, pid)
    return _detail(db.get_follow_project(pid))


def _write_background(pid: int, text: str) -> dict:
    """A written place now always gets its picture drawn (free, Z-Image): with words only, every cut's still
    re-imagined the place differently, and with no photo the face went into all three image slots of the still
    step -- the store run showed the same person twice in both wide cuts (2026-09-30)."""
    return _generate_background(pid, text, "local")


def _generate_background(pid: int, text: str, engine: str = "local", en: str | None = None, name: str | None = None,
                         refine: bool = True, cut_id: int | None = None) -> dict:
    t0 = time.time()
    try:
        return _generate_background_timed(pid, text, engine, en, name, refine, cut_id, t0)
    finally:
        # drawing a new place is part of making the video (fr.mark_finished adds bg_sec); once 만들기 was pressed
        # the run's clock is already running, so it is not counted twice
        p = db.get_follow_project(pid)
        if p and not p["is_template"] and not p.get("work_started_at"):
            db.update_follow_project(pid, bg_sec=round((p.get("bg_sec") or 0) + time.time() - t0, 1))


def _generate_background_timed(pid: int, text: str, engine: str, en: str | None, name: str | None, refine: bool,
                               cut_id: int | None, t0: float) -> dict:
    from app import comfy_client, ollama_client
    with comfy_client.foreground(), _off_the_clock(pid, t0):  # the viewer is waiting: things made ahead step aside
        refined = None
        if en:
            ko = text.strip()
        elif refine:
            try:  # a rough "비오는 편의점 밤" becomes a full empty-place description (✨, 2026-10-02)
                refined = ollama_client.refine_background(text)
                ko, en, name = refined["ko"], refined["en"], refined["name"]
            except Exception:  # noqa: BLE001 - plain translation then
                ko, en = _both_languages(text)
        else:
            ko, en = _both_languages(text)
        return _draw_background(pid, ko, en, engine, name, refined, cut_id=cut_id)


def _draw_background(pid: int, ko: str, en: str, engine: str, name: str | None, refined: dict | None,
                     cut_id: int | None = None) -> dict:
    from app import local_images, openai_images
    if engine == "openai":
        path, source = openai_images.generate_background(en), "gpt"
    else:
        path, source = local_images.generate_background(en), "local"
    name = name or (ko if len(ko) <= 16 else ko[:15] + "…")
    b = db.create_background(name, en, fr.rel(path), ko, source)
    p = db.get_follow_project(pid)
    if p and not p["is_template"]:  # counts toward the run's BG_LIMIT ("배경 만들기 남은 횟수")
        db.update_follow_project(pid, bg_made=(p.get("bg_made") or 0) + 1)
    _apply_background(pid, en, b["id"], cut_id=cut_id)
    # also for a single cut's place: its people are drawn while the viewer writes the next place
    jobs.start_job(_stills_for_place, pid)
    return {"background_id": b["id"], "image_url": _media(b["image_path"]), "prompt_ko": ko, "prompt_en": en,
            "refined": bool(refined)}


@contextmanager
def _off_the_clock(pid: int, t0: float):
    """Work the viewer adds while their run is being made holds the GPU from it: the run's time limit moves on
    by as long as this took (fr.begin_work)."""
    try:
        yield
    finally:
        fr.extend_deadline(pid, time.time() - t0)


def _stills_for_place(pid: int) -> dict:
    from app import comfy_client
    # the "미리 만들기" box shows these pictures as its first step instead of "⏸ 지금 하시는 작업이 먼저예요"
    prefetch.place_stills(pid, True)
    t0 = time.time()
    try:
        # not hurried: drawn before the next render batch or after it, never between its cuts (comfy_client)
        with comfy_client.foreground(hurry=False), _off_the_clock(pid, t0):
            return fr.prewarm_stills(pid, quiet=True, progress=lambda i, n: prefetch.place_stills(pid, True, (i, n)))
    finally:
        prefetch.place_stills(pid, False)


@router.post("/{pid}/background/write")
async def write_background(pid: int, payload: BgText):
    """Kept for old pages: same as generate (the place is always drawn as a picture now)."""
    _require(pid)
    if not payload.text.strip():
        raise HTTPException(400, "배경을 적어 주세요")
    return {"job_id": jobs.start_job(_generate_background, pid, payload.text, "local", None, None, True, payload.cut_id)}


@router.post("/{pid}/background/generate")
async def generate_background(pid: int, payload: BgText):
    """The place is drawn from the text and becomes this run's background photo. Default: Z-Image-Turbo on
    this PC (free). The paid OpenAI image API stays available with engine="openai" (not on the page)."""
    from app import openai_images
    p = _require(pid)
    if not payload.text.strip():
        raise HTTPException(400, "만들 배경을 적어 주세요")
    if not p["is_template"] and (p.get("bg_made") or 0) >= BG_LIMIT:
        raise HTTPException(400, f"이 영상에서는 배경을 {BG_LIMIT}번까지 만들 수 있어요 — 추천 배경이나 저장된 배경을 골라 주세요")
    if payload.engine == "openai" and not openai_images.api_key():
        raise HTTPException(400, "OpenAI API 키가 없습니다.")
    return {"job_id": jobs.start_job(_generate_background, pid, payload.text, payload.engine, payload.en,
                                     payload.name, payload.refine, payload.cut_id)}


def _refine_prompt(p: dict, cut: dict, cast: dict | None, character: dict | None, text: str) -> dict:
    """gemma gives the changed parts; the prompt is rebuilt here (see ollama_client.refine_shot)."""
    import re
    from app import ollama_client
    current = cut.get("ltx_prompt") or fr.join_prompt(fr.cut_prompt_parts(p, cut, cast, character))
    cam_now = next((l[len("camera:"):].strip() for l in current.splitlines() if l.startswith("camera:")), "")
    r = ollama_client.refine_shot(text, cut.get("action") or "", cam_now,
                                  (p.get("setting") or fr.DEFAULT_SETTING).split(":")[0], fr._pron(character))
    if cut.get("ltx_prompt"):  # a hand-written prompt: change its action line in place
        lines = current.splitlines()
        if r["action"]:
            act = fr.closeup_action(r["action"], fr._pron(character)) if (cut.get("framing") or "") == "closeup"                 else r["action"]
            lines = [f"action: {act}, hands stay away from the face" if l.startswith("action:") else l
                     for l in lines]
        out = "\n".join(lines)
    else:  # the automatic prompt, rebuilt with the new action (gaze wording follows it)
        out = fr.join_prompt(fr.cut_prompt_parts(p, {**cut, "action": r["action"] or cut.get("action")}, cast, character))
    shot = fr.FRAMINGS.get(cut.get("framing") or "medium", fr.FRAMINGS["medium"])[2]
    lines = out.splitlines()
    if r["camera"]:
        lines = [f"camera: {r['camera']}, no cut, {shot}" if l.startswith("camera:") else l for l in lines]
    if r["scene_extra"]:
        lines = [f"{l}, {r['scene_extra']}" if l.startswith("scene:") else l for l in lines]
    out = re.sub(r"\bKorean\s+", "", "\n".join(lines))
    warn = None
    if r["adds_person"] and not (cut.get("people") or 1) >= 2:
        warn = ("두 사람이 같이 나오게 하려면 컷 설정의 '화면 속 인원: 2명'을 고르세요 — 프롬프트만 바꾸면 첫 장면에 없던 "
                "친구가 걸어 들어오는 영상이 되기 쉬워요")
    elif r["looks_into_camera"]:
        warn = "카메라를 보고 말하게 바꿨어요 — 원하신 게 아니면 '친구를 보며'라고 다시 적어 주세요"
    return {"prompt": out, "ko": r["ko"], "warn": warn, "action": r["action"], "sec": r["sec"], "gpu": r["gpu"]}


class RefineIn(BaseModel):
    kind: str  # "background" | "action" | "prompt"
    text: str
    cut_id: int | None = None


def _pick_actions(cuts: list[dict]) -> dict:
    """gemma picks one TESTED motion (db.motion_library, verified) per cut; the cut gets its full, detailed line.
    Falls back to gemma's own short lines only if no motion has been verified yet."""
    from app import ollama_client
    lib = [m for m in db.list_motions() if m["verified"]]
    tones = {t["key"]: t.get("label", "") for t in fr.tone_styles()}
    info = []
    for c in cuts:
        cast = db.get_follow_cast(c["cast_id"])
        ch = db.get_character(cast["character_id"]) if cast and cast.get("character_id") else None
        info.append({"n": c["position"] + 1, "who": fr._who(ch), "pron": fr._pron(ch), "line": c.get("line") or "",
                     "tone": tones.get(c.get("tone") or "", ""), "side": c.get("look") or "right",
                     "closeup": (c.get("framing") or "medium") == "closeup"})
    if not lib:
        return ollama_client.suggest_actions_all(info)
    r = ollama_client.pick_motions(info, lib)
    by_key = {m["key"]: m for m in lib}
    face_ok = [m for m in lib if m["closeup_ok"]]
    actions = {}
    for c in info:
        m = by_key.get(r["picks"].get(c["n"]))
        if m and c["closeup"] and not m["closeup_ok"]:
            m = face_ok[0] if face_ok else None  # a hand move would be outside a face close-up
        if m:
            actions[c["n"]] = {"en": m["action_en"], "ko": m["label"], "key": m["key"]}
    return {"actions": actions, "sec": r["sec"], "gpu": r["gpu"]}


@router.post("/{pid}/suggest-all")
def suggest_all(pid: int):
    """🎬 모든 컷 행동 AI로 정하기: every cut's action in one gemma call, saved to the cuts (hand-written prompts and
    cuts being made are left alone)."""
    from app import comfy_client, ollama_client
    p = _require(pid)
    prefetch.touch()
    cuts = [c for c in db.list_follow_cuts(pid) if c["cast_id"] and not c["ltx_prompt"]
            and c["status"] not in ("queued", "rendering")]
    if not cuts:
        raise HTTPException(400, "정할 컷이 없어요")
    try:
        with comfy_client.foreground():
            r = _pick_actions(cuts)
    except ollama_client.OllamaError as exc:
        raise HTTPException(502, f"AI가 행동을 정하지 못했어요. 다시 눌러 주세요. ({exc})") from exc
    finally:
        prefetch.touch()
    done = 0
    for c in cuts:
        a = r["actions"].get(c["position"] + 1)
        if a and a["en"] != c.get("action"):
            with db.get_conn() as conn:
                conn.execute("UPDATE follow_cuts SET action = ?, clip_path = NULL, clip_sec = NULL, status = 'pending', "
                             "error_message = NULL WHERE id = ?", (a["en"], c["id"]))
            done += 1
    prefetch.request(pid)
    return {"updated": done, "sec": r["sec"], "actions": {str(k): v for k, v in r["actions"].items()},
            "project": _detail(db.get_follow_project(pid))}


@router.post("/{pid}/refine")
def refine(pid: int, payload: RefineIn):
    """✨ AI로 정리하기: a roughly written place / action / prompt, tidied by gemma into what works (2026-10-02).
    Nothing is saved here -- the page shows the result and the viewer keeps or edits it."""
    from app import comfy_client, ollama_client
    p = _require(pid)
    text = payload.text.strip()
    if not text and payload.kind != "suggest":
        raise HTTPException(400, "정리할 내용을 먼저 적어 주세요")
    if len(text) > 1500:
        raise HTTPException(400, "1500자 이하로 적어 주세요")
    cut = db.get_follow_cut(payload.cut_id) if payload.cut_id else None
    if payload.kind in ("action", "prompt", "suggest") and (not cut or cut["project_id"] != pid):
        raise HTTPException(404, "cut not found")
    if payload.kind == "action" and not re.search(r"[\uac00-\ud7a3]", text):
        # 이미 영문으로 입력된 행동은 GPU 락 대기 및 모델 로딩 없이 0초 만에 바로 정리 반환
        en = text.strip().rstrip(".")
        en = re.sub(r"^(she|he|they|the (man|woman|person))\s+", "", en, flags=re.I)
        warn = None
        if ollama_client._WALK.search(en):
            warn = "걸어 나가거나 뒤돌면 얼굴이 사라지고 다른 사람이 들어오는 장면이 되기 쉬워요 (1~2초 컷은 제자리 동작이 잘 나와요)"
        elif re.search(r"\b(camera|lens|viewer)\b", en, re.I):
            warn = "카메라를 보게 했어요 — 원하신 게 아니면 '친구를 본다'로 바꿔 주세요"
        return {"en": en, "ko": en, "warn": warn, "sec": 0.0, "gpu": False}
    prefetch.touch()
    try:
        with comfy_client.foreground():
            if payload.kind == "background":
                return ollama_client.refine_background(text)
            cast = db.get_follow_cast(cut["cast_id"]) if cut.get("cast_id") else None
            character = db.get_character(cast["character_id"]) if cast and cast.get("character_id") else None
            if payload.kind == "suggest" and any(m["verified"] for m in db.list_motions()):
                r = _pick_actions([cut])
                a = r["actions"].get(cut["position"] + 1)
                if not a:
                    raise ollama_client.RefineError("no pick")
                return {**a, "sec": r["sec"], "gpu": r["gpu"]}
            if payload.kind == "suggest":
                cuts = db.list_follow_cuts(pid)
                i = next(k for k, x in enumerate(cuts) if x["id"] == cut["id"])
                tone = next((t.get("label") for t in fr.tone_styles() if t["key"] == (cut.get("tone") or "")), "")
                return ollama_client.suggest_action(
                    cut.get("line") or "", tone, fr._who(character), fr._pron(character),
                    (p.get("setting") or fr.DEFAULT_SETTING).split(":")[0], cut.get("look") or "right",
                    cuts[i - 1]["line"] if i > 0 else "", cuts[i + 1]["line"] if i + 1 < len(cuts) else "")
            if payload.kind == "action":
                return ollama_client.refine_action(
                    text, fr._who(character), fr._pron(character), cut.get("spoken_line") or cut.get("line") or "",
                    (p.get("setting") or fr.DEFAULT_SETTING).split(":")[0], cut.get("look") or "right")
            if payload.kind == "prompt":
                return _refine_prompt(p, cut, cast, character, text)
    except ollama_client.OllamaError as exc:
        raise HTTPException(502, f"AI 정리가 실패했어요. 다시 눌러 주세요. ({exc})") from exc
    finally:
        # counted from the END too: the next ✨ usually follows within seconds, and a person picture slipped in
        # between and made it wait a whole picture (~45 s; 20 s run 197, 2026-10-06)
        prefetch.touch()
    raise HTTPException(400, "kind must be background, action or prompt")


# ---------------------------------------------------------------- 검증된 동작 · 프롬프트 기록 (2026-10-07)
@router.get("/{pid}/cuts/{cut_id}/prompts")
def cut_prompts(pid: int, cut_id: int):
    """Every prompt used for this cut of this preset (any run), with the clip it made."""
    p = _require(pid)
    c = db.get_follow_cut(cut_id)
    if not c or c["project_id"] != pid:
        raise HTTPException(404, "cut not found")
    rows = db.list_prompt_history(p.get("template_id") or p["id"], c["position"])
    return [{**r, "clip_url": _media(r["clip_path"]) if r.get("clip_path") and (MEDIA_DIR / r["clip_path"]).exists()
             else None, "current": r["prompt"] == (c.get("ltx_prompt") or "")} for r in rows]


class Star(BaseModel):
    starred: bool = True


@router.post("/prompts/{hid}/star")
def star_prompt(hid: int, payload: Star):
    r = db.star_prompt_history(hid, payload.starred)
    if not r:
        raise HTTPException(404, "기록을 찾을 수 없어요")
    return r


class UsePrompt(BaseModel):
    history_id: int


@router.post("/{pid}/cuts/{cut_id}/use-prompt")
def use_prompt(pid: int, cut_id: int, payload: UsePrompt):
    """Put an earlier prompt (and its seed, so it comes out the same way) back on this cut."""
    p = _require(pid)
    c = db.get_follow_cut(cut_id)
    h = db.get_prompt_history(payload.history_id)
    if not c or c["project_id"] != pid or not h:
        raise HTTPException(404, "not found")
    if c["status"] in ("queued", "rendering"):
        raise HTTPException(400, "만드는 중인 컷은 바꿀 수 없어요")
    with db.get_conn() as conn:
        conn.execute("UPDATE follow_cuts SET ltx_prompt = ?, render_seed = COALESCE(?, render_seed), clip_path = NULL, "
                     "clip_sec = NULL, status = 'pending', error_message = NULL WHERE id = ?",
                     (h["prompt"], h["seed"], cut_id))
    prefetch.request(pid)
    return _detail(db.get_follow_project(pid))

