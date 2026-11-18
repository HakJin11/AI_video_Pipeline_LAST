import copy
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path

import httpx
from app import follow_limits

from app.config import (
    COMFYUI_INPUT_DIR,
    COMFYUI_OUTPUT_DIR,
    COMFYUI_PORTS,
    COMFYUI_URL,
    FFPROBE_PATH,
    OLLAMA_URL,
)

# Every HTTP read is bounded. An infinite read used to bypass the outer job deadline entirely.
# History read timeouts retry polling the same prompt, without submitting a duplicate job.
_client = httpx.Client(base_url=COMFYUI_URL, timeout=httpx.Timeout(10.0))
_url_lock = threading.Lock()


def base_url() -> str:
    """The URL ComfyUI is actually answering on, re-probed whenever it stops answering."""
    return str(_client.base_url).rstrip("/")


def resolve_url(force: bool = False) -> str | None:
    """Probe the candidate ports and point the client at whichever one answers.

    Comfy Desktop picks the next free port if 8188 is in use, so a restart can silently move it
    and every render then fails with "connection refused" against the old port."""
    with _url_lock:
        current = base_url()
        if not force:
            try:
                if httpx.get(f"{current}/queue", timeout=2).status_code == 200:
                    return current
            except httpx.HTTPError:
                pass
        for port in COMFYUI_PORTS:
            url = f"http://127.0.0.1:{port}"
            try:
                if httpx.get(f"{url}/queue", timeout=2).status_code == 200:
                    if url != current:
                        _client.base_url = url
                    return url
            except httpx.HTTPError:
                continue
        return None

# ComfyUI has one GPU and processes its queue serially, but our FastAPI routes can call in from
# multiple threads at once (e.g. the two per-character TTS calls fired together). Submitting two
# prompts back-to-back without waiting risks interleaving with in-node state like
# unload_models, degrading whichever job wasn't first. Serialize every submit+wait cycle through
# this app so ComfyUI only ever works on one of our jobs at a time.
_comfy_lock = threading.Lock()

# Foreground first (2026-10-02, "the user should not feel the making time"): the page now makes stills, voices
# and clips ahead of time in a background thread (app/prefetch.py). That work runs in background mode and
# never takes the GPU while the user is waiting for something -- a cut render, a background picture, a gemma
# prompt clean-up. The job already running is never interrupted (interrupting LTX wedged ComfyUI before).
_prio = threading.Condition()
_fg_waiting = 0  # foreground callers queued for _comfy_lock right now
_fg_hold = 0  # foreground activities in progress that may need the GPU next (see foreground())
_local = threading.local()

# Whose turn it is on the card (2026-10-16, user: "8 backgrounds / even 2, a 10 s video takes 20-40 min"). The
# ComfyUI job log of run 242 showed the render's LTX jobs taking turns with the people pictures drawn for a new place
# and their gemma checks, one job each: every switch unloaded the 24 GB video model (LTX 30 s in a row, 40-44 s after
# an unload -- measured) and gemma was loaded anew for each check. Now a render batch keeps the card from its first
# cut to its last (render_session); only what the user is waiting on right now -- a background picture, a ✨
# clean-up (urgent) -- goes in between two cuts. Everything else waits for the batch.
_session_owner: int | None = None  # thread holding the card for a whole render batch
_session_waiting = 0  # render batches waiting to start: other non-urgent work gives way to them
_last_interactive_render_end: float | None = None
_urgent_waiting = 0  # urgent callers queued for the card right now
_owner: int | None = None  # thread holding _comfy_lock


def is_background() -> bool:
    return bool(getattr(_local, "background", False))


def is_urgent() -> bool:
    return getattr(_local, "urgent", 0) > 0


def lock_owner() -> int | None:
    return _owner


class background_mode:
    """`with background_mode():` -- every ComfyUI job of this thread waits for foreground work."""

    def __enter__(self):
        _local.background = True

    def __exit__(self, *exc):
        _local.background = False


class foreground:
    """`with foreground():` -- the user is waiting on this; background work starts no new GPU job meanwhile.
    hurry=False: work the user started but is not watching (the people pictures for a new place) -- it waits for a
    render batch instead of going between its cuts."""

    def __init__(self, hurry: bool = True):
        self._hurry = int(hurry)

    def __enter__(self):
        global _fg_hold
        with _prio:
            _fg_hold += 1
        _local.urgent = getattr(_local, "urgent", 0) + self._hurry

    def __exit__(self, *exc):
        global _fg_hold
        _local.urgent -= self._hurry
        with _prio:
            _fg_hold -= 1
            _prio.notify_all()


def _acquire(session: bool = False) -> None:
    """Take the card for this thread (re-entrant: a thread already holding it just goes on). A render batch waiting to
    start goes before other non-urgent work: the lock is not fair, and in test run 245 the pictures of the next place,
    one job after another, kept a waiting batch off the card for minutes."""
    global _fg_waiting, _urgent_waiting, _owner
    follow_limits.check()
    if getattr(_local, "depth", 0) > 0:
        _local.depth += 1
        return
    if is_background():
        while True:
            wait_for_foreground()
            while not _comfy_lock.acquire(timeout=1):
                follow_limits.check()
            if not foreground_busy():
                break
            _comfy_lock.release()  # someone came in between: let them go first
            time.sleep(0.5)
    else:
        hurry = is_urgent()
        with _prio:
            _fg_waiting += 1
            _urgent_waiting += hurry
            _prio.notify_all()
        try:
            me = threading.get_ident()

            def blocked() -> bool:  # a render batch has the card, or is waiting for it
                return _session_owner not in (None, me) or (not session and _session_waiting > 0)
            while True:
                if not hurry:
                    with _prio:
                        while blocked():
                            follow_limits.check()
                            _prio.wait(1.0)
                follow_limits.check()
                while not _comfy_lock.acquire(timeout=1):
                    follow_limits.check()
                if hurry or not blocked():
                    break
                _comfy_lock.release()  # got in while the batch let an urgent job through: not our turn
                time.sleep(0.2)
        finally:
            with _prio:
                _fg_waiting -= 1
                _urgent_waiting -= hurry
                _prio.notify_all()
    _owner = threading.get_ident()
    _local.depth = 1


def _release() -> None:
    global _owner
    _local.depth -= 1
    if _local.depth == 0:
        _owner = None
        _comfy_lock.release()


class gpu_turn:
    """`with gpu_turn():` -- take the GPU between two ComfyUI jobs for something else (gemma for a clean-up the user
    waits on). Running gemma on the CPU next to LTX instead made both crawl: LTX steps 6 s -> 16-23 s, a cut ran
    past its time budget and failed (2026-10-05, run 176). Several gemma calls inside one gpu_turn share it (the
    checks of a round of pictures: one by one they each took a turn between two LTX jobs)."""

    def __init__(self, kind: str = "gemma"):
        self._kind = kind

    def __enter__(self):
        self._t = time.time()
        self._outer = getattr(_local, "depth", 0) == 0
        _acquire()

    def __exit__(self, *exc):
        try:
            if self._outer:
                trace(self._kind, time.time() - self._t)
        finally:
            _release()


class render_session:
    """`with render_session():` -- a render batch keeps the card from its first cut to its last (see _session_owner)."""

    def __enter__(self):
        global _session_owner, _session_waiting
        with _prio:
            _session_waiting += 1
        try:
            _acquire(session=True)
        finally:
            with _prio:
                _session_waiting -= 1
                _prio.notify_all()
        with _prio:
            self._outer = _session_owner != threading.get_ident()
            _session_owner = threading.get_ident()

    def __exit__(self, *exc):
        global _session_owner, _last_interactive_render_end
        try:
            with _prio:
                if self._outer:
                    if not is_background():
                        _last_interactive_render_end = time.monotonic()
                    _session_owner = None
                _prio.notify_all()
        finally:
            _release()


def lesson_render_gap(quiet_seconds: float = 15.0) -> bool:
    """A render is queued, running, or just ended. Only optional lesson translations yield here."""
    with _prio:
        return (_session_owner is not None or _session_waiting > 0 or
                (_last_interactive_render_end is not None and
                 time.monotonic() - _last_interactive_render_end < quiet_seconds))


def let_urgent_through(limit: float = 300.0) -> None:
    """Between two cuts of a render batch: what the user is waiting on right now goes first, then the batch goes on.
    Ahead-of-time work (people pictures for a place, prefetch) keeps waiting for the batch."""
    global _owner
    if _urgent_waiting <= 0 or getattr(_local, "depth", 0) != 1:
        return
    _owner = None
    _comfy_lock.release()
    try:
        t0 = time.time()
        with _prio:
            while _urgent_waiting > 0 and time.time() - t0 < limit:
                _prio.wait(0.5)
    finally:
        _comfy_lock.acquire()
        _owner = threading.get_ident()


_TRACE = Path(__file__).resolve().parent.parent / "data" / "gpu_trace.log"


def _caller() -> str:
    import traceback
    names = [f.name for f in traceback.extract_stack()[:-3]
             if "app" in Path(f.filename).parts and Path(f.filename).name not in ("comfy_client.py", "ollama_client.py")]
    return ">".join(names[-4:])


def trace(kind: str, sec: float, note: str = "") -> None:
    """One line per use of the card in data/gpu_trace.log: what, how long, which thread and code path. Finding which
    switches made run 242 slow took the ComfyUI and Ollama logs side by side; this says it directly."""
    try:
        with open(_TRACE, "a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%m-%d %H:%M:%S')} {kind:6} {sec:6.1f}s "
                     f"{threading.current_thread().name[:18]:18} {_caller()} {note}\n")
    except Exception:  # noqa: BLE001 - only a log; it runs before the card is handed back and must never fail
        pass


def _graph_kind(graph: dict) -> str:
    types = " ".join(str(n.get("class_type", "")) for n in graph.values() if isinstance(n, dict))
    if "LTXV" in types:
        return "ltx"
    if "TTS" in types:
        return "tts"
    if "QwenImageEdit" in types or "TextEncodeQwenImage" in types:
        return "qwen"
    if "EmptySD3LatentImage" in types:
        return "zimage"
    return "comfy"


# set by app/prefetch.py: True while a render the user asked for is queued or running. Background jobs wait for the
# whole render, not only for its single GPU jobs -- between two of them the ahead-of-time pass slipped in and drew
# the same stills a second time (20 s run, 2026-10-06).
background_should_wait = None


def foreground_busy() -> bool:
    if _fg_waiting > 0 or _fg_hold > 0:
        return True
    if is_background() and background_should_wait is not None:
        try:
            return bool(background_should_wait())
        except Exception:  # noqa: BLE001
            return False
    return False


def wait_for_foreground(poll: float = 1.0) -> None:
    """Background threads: block until no foreground work is waiting or in progress."""
    with _prio:
        while foreground_busy():
            follow_limits.check()
            _prio.wait(poll)


class ComfyError(RuntimeError):
    pass


class ComfyWorkerDead(ComfyError):
    """ComfyUI's job thread crashed: the server still answers, but no job will ever run again."""


def _worker_crash_since(since: float = 0.0) -> str | None:
    """The error that killed ComfyUI's prompt worker after `since` (epoch seconds), if any. The log
    buffer only holds the running ComfyUI's lines and a dead worker never comes back, so any crash
    in it (since=0) means no job will run until ComfyUI restarts.

    2026-09-30 (and 09-21): under RAM pressure ComfyUI's memory manager raised "HostBuffer.truncate
    failed" inside the prompt_worker thread. The thread died, /queue kept showing the job as running,
    and every render waited out its whole budget (15 min) for nothing."""
    try:
        entries = _client.get("/internal/logs/raw", timeout=5).json().get("entries", [])
    except (httpx.HTTPError, ValueError):
        return None
    since_iso = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(since))
    text = "".join(e.get("m", "") for e in entries if e.get("t", "") >= since_iso)
    if "(prompt_worker)" not in text or "Exception in thread" not in text:
        return None
    last = [l.strip() for l in text.splitlines() if l.strip()]
    return next((l for l in reversed(last) if "Error" in l), "prompt_worker crashed")


def restart_comfy(wait: float = 240.0) -> bool:
    """Restart ComfyUI through its Manager (Comfy Desktop brings the backend back by itself, ~20s)."""
    try:
        _client.post("/v2/manager/reboot", timeout=10)
    except httpx.HTTPError:
        pass  # the connection drops when it goes down: expected
    deadline = time.time() + wait
    time.sleep(5)
    while time.time() < deadline:
        url = resolve_url(force=True)
        if url:
            try:
                q = httpx.get(f"{url}/queue", timeout=3).json()
                if not q.get("queue_running"):
                    return True
            except (httpx.HTTPError, ValueError):
                pass
        time.sleep(3)
    # 2026-10-01 23:19: after a CUDA out-of-memory the reboot never came back -- the old process kept port 8188
    # open and answered nothing, and the watchdog only starts a backend when none is running. Kill it; the
    # watchdog starts a fresh one (~4 min).
    _kill_comfy_backend()
    return _wait_for_comfy()


def _kill_comfy_backend() -> None:
    """Stop the ComfyUI backend process(es) -- python main.py with a --port, never the app's uvicorn (both run on
    the same python build, so matching by path would kill the app too)."""
    script = ("Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*' -and "
              "$_.CommandLine -like '*ComfyUI*main.py*' -and $_.CommandLine -notlike '*uvicorn*' } | "
              "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }")
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        pass


def audio_duration_seconds(path: Path) -> float:
    result = subprocess.run(
        [FFPROBE_PATH, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        capture_output=True,
        text=True,
        check=True,
    )
    return float(result.stdout.strip())


def copy_to_comfy_input(src_path: Path) -> str:
    """Copy a local file into ComfyUI's input folder under a unique name, return that filename."""
    unique_name = f"{uuid.uuid4().hex}{src_path.suffix.lower()}"
    dest = COMFYUI_INPUT_DIR / unique_name
    shutil.copyfile(src_path, dest)
    return unique_name


# Our jobs carry this prefix in their client id, so a fresh start of the app can tell which waiting jobs in ComfyUI's
# queue a previous run of the app left behind (drop_stale_jobs).
_CLIENT_PREFIX = "aivp-"


def drop_stale_jobs() -> int:
    """At app start: delete the jobs a previous run of this app queued and never waited for. When the app restarted
    in the middle of a render (final test 2026-10-25), those jobs still ran, one after another, and the resumed render
    queued its own behind them: ~38 video jobs for one 8-cut run, 4 cuts over their time limit. The job ComfyUI is
    running right now is left to finish (interrupting LTX can wedge ComfyUI)."""
    try:
        q = _client.get("/queue", timeout=5).json()
    except Exception:  # noqa: BLE001 - ComfyUI not up yet: nothing of ours is waiting there either
        return 0
    ids = [item[1] for item in q.get("queue_pending") or []
           if len(item) > 3 and str((item[3] or {}).get("client_id") or "").startswith(_CLIENT_PREFIX)]
    if ids:
        try:
            _client.post("/queue", json={"delete": ids}, timeout=5)
        except Exception:  # noqa: BLE001
            return 0
    return len(ids)


_run_prompts: dict[tuple[int, int], set[str]] = {}
_prompts_lock = threading.Lock()


def stop_prompt(prompt_id: str) -> None:
    """Cancel only the timed-out request; never clear another run's queue."""
    try:
        q = _client.get('/queue', timeout=3).json()
        if any(x[1] == prompt_id for x in q.get('queue_running', [])):
            _client.post('/interrupt', json={'prompt_id': prompt_id}, timeout=3)
        _client.post('/queue', json={'delete': [prompt_id]}, timeout=3)
    except (httpx.HTTPError, ValueError):
        pass


def stop_run_prompts(pid: int, attempt: int) -> None:
    with _prompts_lock:
        ids = list(_run_prompts.get((pid, attempt), ()))
    for prompt_id in ids:
        stop_prompt(prompt_id)


def queue_prompt(graph: dict) -> str:
    follow_limits.check()
    payload = {"prompt": copy.deepcopy(graph), "client_id": _CLIENT_PREFIX + uuid.uuid4().hex}
    resp = _client.post("/prompt", json=payload)
    if resp.status_code != 200:
        raise ComfyError(f"ComfyUI /prompt failed ({resp.status_code}): {resp.text}")
    data = resp.json()
    if "prompt_id" not in data:
        raise ComfyError(f"ComfyUI /prompt did not return prompt_id: {data}")
    if run := follow_limits.current():
        with _prompts_lock:
            _run_prompts.setdefault(run, set()).add(data['prompt_id'])
    return data["prompt_id"]


def wait_for_outputs(prompt_id: str, timeout: float = 300.0, poll_interval: float = 2.0) -> dict:
    try:
        return _wait_for_outputs(prompt_id, timeout, poll_interval)
    except follow_limits.RenderExpired:
        stop_prompt(prompt_id)
        raise
    finally:
        if run := follow_limits.current():
            with _prompts_lock:
                _run_prompts.get(run, set()).discard(prompt_id)


def _wait_for_outputs(prompt_id: str, timeout: float = 300.0, poll_interval: float = 2.0) -> dict:
    """Poll /history/{prompt_id} until the job finishes. Returns the outputs mapping {node_id: {...}}."""
    started = time.time()
    deadline = started + timeout
    next_check = started + 15
    while time.time() < deadline:
        follow_limits.check()
        if time.time() >= next_check:
            next_check = time.time() + 15
            crash = _worker_crash_since()
            if crash:
                raise ComfyWorkerDead(f"ComfyUI 작업 스레드가 멈췄습니다 ({crash})")
        try:
            resp = _client.get(f"/history/{prompt_id}", timeout=min(5., follow_limits.remaining(5.)))
        except httpx.ReadTimeout:
            continue  # retry the status request, never resubmit the video graph
        if resp.status_code == 200:
            history = resp.json()
            entry = history.get(prompt_id)
            if entry:
                status = entry.get("status", {})
                if status.get("status_str") == "error":
                    msg = next((m[1].get("exception_message", "") for m in status.get("messages", [])
                                if m and m[0] == "execution_error"), "")
                    raise ComfyError(f"ComfyUI job {prompt_id} failed: {msg or status}")
                outputs = entry.get("outputs")
                if outputs:
                    return outputs
        time.sleep(poll_interval)
    # give the GPU back: a job that ran past its budget (seen after an out-of-memory) otherwise kept
    # ComfyUI busy for hours and every later cut queued behind it
    stop_prompt(prompt_id)
    raise ComfyError(f"ComfyUI job {prompt_id} timed out after {timeout}s")


def interrupt_all() -> None:
    """Force interrupt any currently running job and clear the entire queue in ComfyUI."""
    try:
        _client.post("/interrupt", timeout=5)
    except Exception:
        pass
    try:
        _client.post("/queue", json={"clear": True}, timeout=5)
    except Exception:
        pass



def free_gpu_from_ollama() -> None:
    """Unload gemma before any ComfyUI job. ollama_client keeps it resident between script calls
    while ComfyUI is idle (each reload cost 4-16s); it must never share the 16GB card with
    LTX/TTS/Qwen -- on 2026-09-15 a render and a gemma call together hung the gemma call 3 min."""
    if is_background() and foreground_busy():
        return  # the user's own gemma call (prompt clean-up) may be using it right now
    try:
        for _ in range(6):  # a model busy answering cannot be unloaded: do not spin on it for 10+ s
            loaded = httpx.get(f"{OLLAMA_URL}/api/ps", timeout=5).json().get("models") or []
            if not loaded:
                return
            for m in loaded:
                httpx.post(f"{OLLAMA_URL}/api/generate", json={"model": m["name"], "keep_alive": 0}, timeout=30)
            time.sleep(0.5)
    except (httpx.HTTPError, ValueError):
        pass  # Ollama down or busy: nothing we can free, let the job run


def free_vram(force: bool = False) -> None:
    """Ask ComfyUI to drop its loaded models so gemma can run on the card. With ~13GB held by ComfyUI,
    Ollama put gemma entirely on the CPU and every line/translation took 30s+ (2026-09-22: a 10s run
    sat 11 minutes before its first clip). ComfyUI reloads what it needs on the next job."""
    if not force and _owner != threading.get_ident():
        # only while this thread has the card: a picture pass freed it while waiting for its turn and took the video
        # model out from under a render's next cut (test run 246). gemma_turn frees the card itself when gemma needs
        # it, and _run_locked does at the video -> picture switch.
        return
    # force: the caller holds the ComfyUI lock itself (ollama_client.gemma_turn), so no job is running
    if not _unload(memory=True):
        return
    # a gemma already loaded while the card was full stays on the CPU even after it frees up
    free_gpu_from_ollama()


def _unload(memory: bool) -> bool:
    try:
        httpx.post(f"{base_url()}/free", json={"unload_models": True, "free_memory": memory}, timeout=10)
    except httpx.HTTPError:
        return False
    trace("free", 0.0, "" if memory else "(models only)")
    time.sleep(3)  # ComfyUI frees between queue items, not instantly
    return True


_last_kind: str | None = None  # the model family of the last job on the card


def _wait_for_comfy(max_wait: float = 600.0) -> bool:
    """ComfyUI is gone (crashed or restarting): the watchdog brings it back within a few minutes. Waiting
    here beats failing: on 2026-09-30 22:31 ComfyUI died of a memory error and cuts 2-6 of a 20s run each
    failed at once with "cannot connect" during the 6 minutes it took to come back."""
    deadline = time.time() + max_wait
    while time.time() < deadline:
        follow_limits.check()
        if resolve_url(force=True) is not None:
            return True
        time.sleep(5)
    return False


def run_prompt_and_wait(graph: dict, timeout: float = 300.0, poll_interval: float = 2.0) -> dict:
    """Queue a graph and wait for its outputs, holding the ComfyUI lock for the whole cycle so no
    other job from this app can be submitted in between."""
    _acquire()
    t0 = time.time()
    try:
        return _run_locked(graph, timeout, poll_interval)
    finally:
        try:
            trace(_graph_kind(graph), time.time() - t0)
        finally:
            _release()


def _run_locked(graph: dict, timeout: float, poll_interval: float) -> dict:
    global _last_kind
    if resolve_url() is None and not _wait_for_comfy():
        raise ComfyError("ComfyUI에 연결할 수 없습니다 (8188~8191 모두 응답 없음). ComfyUI를 켜 주세요.")
    kind = _graph_kind(graph)
    if kind == "qwen" and _last_kind == "ltx":
        # straight after an LTX job the first Qwen still died with cudaErrorMemoryAllocation and ComfyUI hung until it
        # was killed (2026-10-01 23:19): an empty card first. Models only -- the video model stays in RAM for the next
        # cut (40 s instead of 44 s after an unload, measured 2026-10-16)
        _unload(memory=False)
    _last_kind = kind
    free_gpu_from_ollama()
    crash = _worker_crash_since()
    if crash and not restart_comfy():  # died earlier (another job, or someone using ComfyUI directly)
        raise ComfyError(f"ComfyUI 작업 스레드가 멈춰 있습니다 ({crash}). ComfyUI를 재시작해 주세요.")
    try:
        prompt_id = queue_prompt(graph)
        return wait_for_outputs(prompt_id, timeout=timeout, poll_interval=poll_interval)
    except ComfyWorkerDead as dead:
        # restart ComfyUI and give the job one more go: the input files are still in its input folder
        if not restart_comfy():
            raise ComfyError(f"{dead} -- ComfyUI를 다시 켜지 못했습니다. ComfyUI를 재시작해 주세요.") from dead
    except httpx.HTTPError as gone:
        # the connection dropped mid-job: the whole ComfyUI process went down. Wait for it and resend.
        if not _wait_for_comfy():
            raise ComfyError("ComfyUI가 작업 중에 꺼졌고 다시 켜지지 않았습니다. ComfyUI를 켜 주세요.") from gone
    prompt_id = queue_prompt(graph)
    return wait_for_outputs(prompt_id, timeout=timeout, poll_interval=poll_interval)


def _find_output_file(filename: str, subfolder: str) -> Path:
    candidate = COMFYUI_OUTPUT_DIR / subfolder / filename if subfolder else COMFYUI_OUTPUT_DIR / filename
    if candidate.exists():
        return candidate
    matches = list(COMFYUI_OUTPUT_DIR.rglob(filename))
    if matches:
        return matches[0]
    raise ComfyError(f"Could not locate ComfyUI output file: {filename} (subfolder={subfolder})")


def collect_first_file(outputs: dict, media_keys: str | list[str]) -> Path:
    """Find the first output file matching any of media_keys (e.g. 'images', 'audio', 'video(s)')."""
    keys = [media_keys] if isinstance(media_keys, str) else media_keys
    for node_output in outputs.values():
        for key in keys:
            files = node_output.get(key)
            if files:
                f = files[0]
                return _find_output_file(f["filename"], f.get("subfolder", ""))
    raise ComfyError(f"No output found for keys {keys} in ComfyUI result: {outputs}")


def save_output_to(outputs: dict, dest_path: Path, media_keys: str | list[str] = "images") -> Path:
    src = collect_first_file(outputs, media_keys)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dest_path)
    return dest_path
