"""Restart ComfyUI by itself when it has gone slow (2026-10-06).

After running for days, the video sampler crawled: LTX stage-1 steps took 5.5 s instead of 1.5 s and a 1.3 s cut
took 110 s instead of 60 s, with only ~1.5 GB of the 32 GB RAM left (ComfyUI held 36 GB of private memory).
A fresh ComfyUI was back to full speed at once. So while nothing is being made, this checks the speed of the last
video job in ComfyUI's own log and restarts it when the steps got slow. (Its private memory is no guide: a
fresh ComfyUI holds ~31 GB after one video.)
"""
import re
import subprocess
import threading
import time
from pathlib import Path

import httpx

from app import comfy_client, db

CHECK_EVERY_SEC = 300
SLOW_STEP_SEC = 3.0  # LTX stage 1 (8 steps): ~1.5 s/step fresh, 4.5-6 s/step when it had gone slow
_last_restart = 0.0
_state = {"last_check": None, "last_step_sec": None, "private_gb": None, "restarts": 0, "last_reason": None}


def status() -> dict:
    return dict(_state)


def _last_stage1_step_sec() -> float | None:
    try:
        entries = httpx.get(f"{comfy_client.base_url()}/internal/logs/raw", timeout=5).json().get("entries", [])
    except (httpx.HTTPError, ValueError):
        return None
    text = "".join(e.get("m", "") for e in entries)
    # stage 1 = its own step count (8, now 5 since 2026-10-06 -- an "8/8" match never fired after that); the last
    # finished bar tells the current speed. Stills are 4/4 bars, stage 2 is 3/3.
    from app.scene_render import _speed_tuning
    t = _speed_tuning()
    if t.get("ltx_sigmas1"):
        n = len([x for x in str(t["ltx_sigmas1"]).split(",") if x.strip()]) - 1
    else:
        n = int(t.get("ltx_stage1_steps") or 8)
    bar = re.compile(rf"\b{n}/{n} \[[0-9:]+<[0-9:]+,\s+(\d+(?:\.\d+)?)\s*(s/it|it/s)\]")
    # tqdm prints the 100% line twice. Count a sample once the prompt finishes,
    # and include fast bars reported in iterations/second as well.
    samples = []
    for completed in reversed(text.split("Prompt executed in ")[:-1]):
        hits = bar.findall(completed)
        if hits:
            rate, unit = hits[-1]
            if float(rate) > 0:
                samples.append(float(rate) if unit == "s/it" else 1. / float(rate))
        if len(samples) == 2:
            return min(samples)
    return None


def _private_gb() -> float | None:
    script = ("Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*' -and "
              "$_.CommandLine -like '*ComfyUI*main.py*' -and $_.CommandLine -notlike '*uvicorn*' } | "
              "Measure-Object -Property PrivatePageCount -Sum | ForEach-Object { $_.Sum }")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True,
                             timeout=30).stdout.strip()
        return float(out) / 2 ** 30 if out else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def _idle() -> bool:
    """Nothing made or waited for: no cut queued/rendering, ComfyUI's queue empty, no job holding the GPU."""
    if db.has_pending_renders() or comfy_client.foreground_busy():
        return False
    try:
        q = httpx.get(f"{comfy_client.base_url()}/queue", timeout=3).raise_for_status().json()
    except (httpx.HTTPError, ValueError):
        return False
    return isinstance(q, dict) and q.get("queue_running") == [] and q.get("queue_pending") == []


def _outside_runner_active() -> bool:
    """A batch runner outside the app (scripts/story_runner.py) is using ComfyUI: its queue is empty only for the
    seconds between two clips. On 2026-11-17 this check restarted ComfyUI in such a gap (14:14:59, right after the
    Set007 3인 clip): its history -- the clip's measured run time -- was lost and the next clip loaded cold. The story
    clips run ~5 s/step at their size, so "slow" was never a sign of a ComfyUI that had gone bad there."""
    log = Path(r"C:\Users\301\Desktop\립싱크_동일조건_1인2인3인_실험\원본대사_v2\runner.log")
    try:
        return time.time() - log.stat().st_mtime < 900 and "runner stopped" not in log.read_text(
            encoding="utf-8", errors="replace")[-300:]
    except OSError:
        return False


def check_once() -> str | None:
    """Restart ComfyUI if it is idle and slow. Returns the reason when it restarted."""
    global _last_restart
    step = _last_stage1_step_sec()
    priv = _private_gb()
    _state.update(last_check=time.strftime("%H:%M:%S"), last_step_sec=step, private_gb=priv and round(priv, 1))
    reason = None
    if step is not None and step > SLOW_STEP_SEC:
        reason = f"video steps slowed to {step:.1f}s"
    if (not reason or time.time() - _last_restart < 1800 or _outside_runner_active()
            or not comfy_client._comfy_lock.acquire(blocking=False)):
        return None
    try:
        if not _idle() or not comfy_client.restart_comfy():
            return None
    finally:
        comfy_client._comfy_lock.release()
    _last_restart = time.time()
    _state.update(restarts=_state["restarts"] + 1, last_reason=reason)
    return reason


def start() -> None:
    def loop():
        time.sleep(60)
        while True:
            try:
                check_once()
            except Exception:  # noqa: BLE001 - a check must never take the app down
                pass
            time.sleep(CHECK_EVERY_SEC)
    threading.Thread(target=loop, daemon=True, name="comfy-refresh").start()
