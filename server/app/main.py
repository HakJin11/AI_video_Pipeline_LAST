from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.config import FRONTEND_DIR, MEDIA_DIR, ensure_dirs
from app import comfy_refresh, jobs, render_queue
from app.db import init_db, recover_stale_renders
from app.routes import (
    backgrounds,
    characters,
    composites,
    dialogues,
    duo,
    duo10,
    trio,
    follow,
    health,
    library_import,
    stories,
    translate,
    videos,
    voice_lines,
    voices,
)

ensure_dirs()
init_db()

app = FastAPI(title="AI Video Pipeline")


def _another_copy_serving() -> bool:
    """Port 8010 already answers: this process is a second copy. uvicorn runs startup BEFORE it binds the port, so a
    second copy would mark the running app's renders interrupted and drop its waiting ComfyUI jobs, then fail to bind
    and exit (2026-10-25: the watchdog had started four copies)."""
    import socket
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", 8010)) == 0


@app.on_event("startup")
def _start_render_worker() -> None:
    # Side effects that belong to the ONE server process only: fix statuses left behind by the
    # previous run, then start the render queue. Importing this module elsewhere must not do this.
    if _another_copy_serving():
        return
    jobs.bind_loop()
    from app import comfy_client
    comfy_client.drop_stale_jobs()  # jobs the previous run left waiting in ComfyUI: the resumed renders queue anew
    interrupted = recover_stale_renders()
    from app import follow_limits
    for pid in interrupted:
        follow_limits.start(pid, retry=False)
    follow_limits.sweep()
    follow_limits.start_monitor()
    render_queue.start({"scene": stories._render_queued_scene, "cut": follow.render_queued_cut,
                        "cut_batch": follow.render_queued_cuts, "cut_stream": follow.render_queued_cuts})
    follow.resume_interrupted(interrupted)
    comfy_refresh.start()  # restarts a ComfyUI that has gone slow, while nothing is being made
    from app import follow_render
    follow_render.ensure_motion_library()  # the tested 행동 lines (keeps their test results)
    from app import precompose
    precompose.start()  # every person in every place + every voice, made ahead while nothing else runs
    from app import trio_precompose
    trio_precompose.start()  # 세 사람 합성 사진을 GPU가 쉴 때 미리 만들어 둠 (data/trio_precompose.json 으로 끔)

app.include_router(characters.router)
app.include_router(backgrounds.router)
app.include_router(composites.router)
app.include_router(dialogues.router)
app.include_router(voices.router)
app.include_router(voice_lines.router)
app.include_router(videos.router)
app.include_router(stories.router)
app.include_router(follow.router)
app.include_router(duo.router)
app.include_router(duo10.router)
app.include_router(trio.router)
app.include_router(translate.router)
app.include_router(library_import.router)
app.include_router(health.router)

@app.middleware("http")
async def _revalidate_frontend(request, call_next):
    # the page itself must be re-checked on every load: browsers kept a cached index.html for hours
    # and ran yesterday's follow.js after an update (the ?v= cache-bust lives inside index.html).
    # Unchanged files still come back as a cheap 304.
    response = await call_next(request)
    path = request.url.path
    if not path.startswith(("/api/", "/media/")):
        response.headers["Cache-Control"] = "no-cache"
    return response

app.mount("/media", StaticFiles(directory=MEDIA_DIR), name="media")
app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")
