from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app import db, duo10_render as engine, jobs

router = APIRouter(prefix="/api/duo10", tags=["duo10"])


class Edit(BaseModel):
    revision: int
    plan: engine.Plan


def _row(conn):
    return conn.execute("SELECT * FROM duo10_draft WHERE id=1").fetchone()


def _status(row):
    job = jobs.get_job(row["job_id"]) if row and row["job_id"] else None
    interrupted = row and row["job_id"] and not job and not row["final_path"]
    return {"running": bool(job and job["status"] in ("queued", "running")),
            "stage": row["stage"] if row else "",
            "error": job.get("error") if job else ("작업이 중단됐어요. 다시 생성할 수 있어요." if interrupted else None),
            "final_url": f"/media/{row['final_path']}" if row and row["final_path"] else None}


@router.get("/status")
def status():
    with db.get_conn() as conn:
        row = _row(conn)
        return {**_status(row), "revision": row["revision"] if row else 0}


@router.get("")
def editor():
    try:
        project, path = engine.reference()
        with db.get_conn() as conn:
            row = _row(conn)
        plan = engine.Plan.model_validate_json(row["plan_json"]) if row else engine.initial_plan()
    except (ValueError, OSError) as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"source": {"title": project["title"], "url": f"/media/{path}", "fps": engine.FPS,
                       "frames": engine.FRAMES}, "plan": plan, "revision": row["revision"] if row else 0,
            **_status(row)}


def _save(conn, edit):
    conn.execute("BEGIN IMMEDIATE")
    row = _row(conn)
    if _status(row)["running"]:
        raise HTTPException(409, "이미 생성 중이에요.")
    revision = row["revision"] if row else 0
    if edit.revision != revision:
        raise HTTPException(409, "다른 창에서 수정했어요. 새로고침해서 확인해 주세요.")
    try:
        engine.validate(edit.plan)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    data = edit.plan.model_dump_json()
    if row and data == row["plan_json"]:
        return revision
    conn.execute("INSERT OR REPLACE INTO duo10_draft (id,revision,plan_json) VALUES (1,?,?)",
                 (revision + 1, data))
    return revision + 1


@router.put("")
def save(edit: Edit):
    with db.get_conn() as conn:
        revision = _save(conn, edit)
    return {"revision": revision}


def _generate(plan):
    def progress(stage):
        with db.get_conn() as conn:
            conn.execute("UPDATE duo10_draft SET stage=? WHERE id=1", (stage,))

    try:
        result = engine.render(plan, progress)
    except Exception as exc:
        raise RuntimeError(engine.fr.friendly_error(exc)) from exc
    with db.get_conn() as conn:
        conn.execute("UPDATE duo10_draft SET final_path=?, stage='완성' WHERE id=1", (result,))
    return result


@router.post("/generate")
async def generate(edit: Edit):
    # Save the exact plan visible on click and reserve the worker in one transaction.
    with db.get_conn() as conn:
        revision = _save(conn, edit)
        job_id = jobs.start_job(_generate, edit.plan)
        conn.execute("UPDATE duo10_draft SET job_id=?, stage='준비 중', final_path=NULL WHERE id=1", (job_id,))
    return {"revision": revision, "job_id": job_id}
