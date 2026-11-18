"""A durable, fixed 15-minute budget shared by all cuts and assembly of one attempt."""
import functools
import threading
import time
from contextlib import contextmanager

from app import db

LIMIT_SEC = 15 * 60
MESSAGE = "15분 제한을 넘겨 제작을 중단했어요. 완성된 장면은 저장되어 있습니다. 남은 장면만 다시 만들 수 있어요."
_local = threading.local()
_worker = None


class RenderExpired(TimeoutError):
    pass


def start(pid: int, retry: bool = True) -> None:
    """Only an explicit request after an attempt ends may get another 15 minutes."""
    with db.get_conn() as con:
        p = con.execute("SELECT * FROM follow_projects WHERE id=?", (pid,)).fetchone()
        if not p or p['is_template']:
            return
        busy = con.execute("SELECT 1 FROM follow_cuts WHERE project_id=? AND status IN ('queued','rendering')",
                           (pid,)).fetchone()
        failed = con.execute("SELECT 1 FROM follow_cuts WHERE project_id=? AND status='error'", (pid,)).fetchone()
        deadline = p['render_deadline']
        now = time.time()
        ended = p['total_sec'] is not None or p['render_error'] or failed or (deadline and deadline <= now)
        if deadline is None or (retry and not busy and ended):
            # On recovery, an old request retains its original start time, including downtime.
            began = now if retry else (p['work_started_at'] or now)
            con.execute("UPDATE follow_projects SET render_deadline=?,render_error=NULL,render_attempt=render_attempt+1,"
                        "work_started_at=?,total_sec=NULL WHERE id=?", (began + LIMIT_SEC, began, pid))


def expire(pid: int, attempt: int | None = None) -> bool:
    with db.get_conn() as con:
        p = con.execute("SELECT * FROM follow_projects WHERE id=?", (pid,)).fetchone()
        if (not p or p['render_error'] or p['total_sec'] is not None or not p['render_deadline']
                or p['render_deadline'] > time.time() or (attempt is not None and p['render_attempt'] != attempt)):
            return False
        attempt = p['render_attempt']
        con.execute("UPDATE follow_projects SET render_error=? WHERE id=?", (MESSAGE, pid))
        con.execute("UPDATE follow_cuts SET status='error',error_message=? WHERE project_id=? "
                    "AND status IN ('queued','rendering')", (MESSAGE, pid))
    from app import follow_render as fr, comfy_client, prefetch
    fr.cancel_renders(pid)  # invalidate this attempt's writers; never interrupt all GPU jobs
    prefetch.set_enabled(pid, False)
    comfy_client.stop_run_prompts(pid, attempt)
    return True


def current():
    return getattr(_local, 'run', None)


def check() -> None:
    run = current()
    if not run:
        return
    pid, attempt = run
    p = db.get_follow_project(pid)
    if not p or p.get('render_attempt', 0) != attempt:
        raise RenderExpired("이전 제작 요청이 종료되었습니다")
    if p.get('render_error'):
        raise RenderExpired(p['render_error'])
    if p.get('total_sec') is None and p.get('render_deadline') and time.time() >= p['render_deadline']:
        expire(pid, attempt)
        raise RenderExpired(MESSAGE)


def remaining(default: float) -> float:
    check()
    run = current()
    p = db.get_follow_project(run[0]) if run else None
    if p and p.get('render_deadline') and p.get('total_sec') is None:
        return max(.01, min(default, p['render_deadline'] - time.time()))
    return default


@contextmanager
def budget(pid, attempt=None):
    previous = current()
    p = db.get_follow_project(pid) if pid else None
    if p and p.get('render_deadline'):
        _local.run = (pid, p.get('render_attempt', 0) if attempt is None else attempt)
    try:
        check()
        yield
        check()
    finally:
        _local.run = previous


def bounded(kind='project'):
    def decorate(fn):
        @functools.wraps(fn)
        def wrapped(first, *args, **kw):
            if kind == 'project':
                pid = first
            else:
                cid = (first[0] if first else None) if kind == 'cuts' else first
                cut = db.get_follow_cut(cid) if cid else None
                pid = cut['project_id'] if cut else None
            with budget(pid):
                return fn(first, *args, **kw)
        return wrapped
    return decorate


def sweep() -> None:
    with db.get_conn() as con:
        rows = con.execute("SELECT id,render_attempt FROM follow_projects WHERE render_deadline<=? "
                           "AND total_sec IS NULL AND render_error IS NULL", (time.time(),)).fetchall()
    for pid, attempt in rows:
        expire(pid, attempt)


def start_monitor() -> None:
    global _worker
    if _worker and _worker.is_alive():
        return
    def watch():
        while True:
            try:
                sweep()
            except Exception:
                import logging
                logging.getLogger(__name__).exception('Render deadline monitor failed')
            time.sleep(2)
    _worker = threading.Thread(target=watch, daemon=True, name='render-deadlines')
    _worker.start()
