"""Optional LAN ComfyUI renderers. The host owns all run data, quality checks and assembly."""
import json
import logging
import math
import statistics
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import httpx

from app import comfy_client, follow_limits
from app.config import DATA_DIR

CONFIG = DATA_DIR / "render_workers.json"
log = logging.getLogger(__name__)
_slots = {}
_samples = {}  # (device, preview mode) -> (completion time, seconds per two-second clip)
_RATE_MAX_AGE = 30 * 60
_sample_lock = threading.Lock()
_available = {}
# "남은 시간" (user 2026-11-19: "남은시간이 정확히 안되는거같음"). Replaying 1837 (8 cuts, 3 GPUs, 141.31 s) the old
# estimate was off by 10.2 s on average (max 16): the host's first video cut after the stills/voices reloads LTX
# (48.1 s vs ~30), so the estimate ran 13 s short until it finished and that one slow sample then made it 11-16 s
# long. Counting HOST_LOAD_SEC until the host's first cut of a request and keeping that cut out of the samples:
# 1.5 s average (max 11 s at the very start). Tuned and checked on the same run: ouputd/20261119_남은시간_계산.
HOST_LOAD_SEC = 18
_host_warm_at = 0.0  # time.time() of the host's last finished video cut in a foreground request
_ONLINE_MEMORY_SEC = 6 * 3600  # a helper last seen online counts in the estimate before this request probes it


def _settings():
    try:
        data = json.loads(CONFIG.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            raise ValueError("expected a configuration object")
        return data
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        log.warning("Cannot load render workers: %s", exc)
        return {}


def _cost(job):
    # Loading, text encoding and decoding have a fixed cost in addition to frame generation.
    return (2 + job.get("duration_sec", 2)) / 4


def _recent_rate(key, fast):
    cutoff = time.time() - _RATE_MAX_AGE
    with _sample_lock:
        seen = [rate for stamp, rate in _samples.get((key, fast), ()) if stamp >= cutoff]
    if seen:
        median = statistics.median(seen)
        return median if key == "host" else max(median, seen[-1])
    return None


def _rate(key, fast, defaults):
    return _recent_rate(key, fast) or defaults.get(key, defaults.get("host", 28)) * (.65 if fast else 1)


def _record(key, job, seconds, completed_at=None):
    with _sample_lock:
        samples = _samples.setdefault((key, bool(job.get("fast"))), deque(maxlen=5))
        samples.append((completed_at if completed_at is not None else time.time(), seconds / _cost(job)))


def _remote_index(waiting, host_remaining, host_rate, remote_rate):
    """Pick the cut that minimizes time until both cards finish. Leave a faster local tail alone."""
    total = host_remaining + host_rate * sum(_cost(job) for job in waiting)
    finishes = [max(total - host_rate * _cost(job), remote_rate * _cost(job)) for job in waiting]
    best = min(finishes, default=total)
    # Prefer the earlier chapter when the difference is smaller than normal per-cut jitter.
    for i, finish in enumerate(finishes):
        if finish < total and finish <= best + .1 * host_rate:
            return i
    return None


def _note_host_cut(job, seconds, first):
    """A host video cut finished: the host is warm; the first cut of a request is not a speed sample (model load)."""
    global _host_warm_at
    _host_warm_at = time.time()
    if not first:
        _record("host", job, seconds)


def generation_eta(fast, waiting, running, since=None):
    """Simulate the remaining GPU work using observed workers and time already spent on each card. `since` is when
    this request started (time.time()): until the host finishes a cut after it, the host lane carries the model load."""
    settings = _settings()
    defaults = _default_rates(settings)
    now = time.monotonic()
    lanes = {"host": 0.0}
    for url in settings.get("comfyui", []):
        seen, online = _available.get(url, (0, False))
        if online and now - seen < _ONLINE_MEMORY_SEC:
            lanes[url] = 0.0
    cold = since is not None and _host_warm_at < since
    if cold:
        lanes["host"] = float(HOST_LOAD_SEC)
    overrun = False
    for device, cost, elapsed in running:
        predicted = cost * _rate(device, fast, defaults) + (HOST_LOAD_SEC if cold and device == "host" else 0)
        overrun |= elapsed > predicted + 2.
        lanes[device] = max(1., predicted - elapsed)
    rates = {device: _rate(device, fast, defaults) for device in lanes}
    for cost in sorted(waiting, reverse=True):
        device = min(lanes, key=lambda k: lanes[k] + cost * rates[k])
        lanes[device] += cost * rates[device]
    return max(lanes.values()), rates["host"], overrun


def _default_rates(settings):
    rates = settings.get("seconds_per_cut", {})
    if not isinstance(rates, dict):
        return {}
    return {key: value for key, value in rates.items()
            if isinstance(value, (int, float)) and math.isfinite(value) and value > 0}


def addresses():
    try:
        rows = _settings().get("comfyui", [])
        if not isinstance(rows, list):
            raise ValueError("comfyui must be a list of worker URLs")
        return list(dict.fromkeys(str(httpx.URL(url)).rstrip("/") for url in rows
                                  if isinstance(url, str) and url.startswith(("http://", "https://"))))
    except (ValueError, httpx.InvalidURL) as exc:
        log.warning("Cannot load render workers: %s", exc)
        return []


def complete_mp4(path):
    """Check top-level MP4 lengths without decoding samples or copying the payload again."""
    if not path.is_file():
        return False
    size = path.stat().st_size
    found = set()
    with path.open("rb") as stream:
        offset = 0
        while offset < size:
            stream.seek(offset)
            header = stream.read(8)
            if len(header) != 8:
                return False
            length, kind = int.from_bytes(header[:4], "big"), header[4:]
            header_size = 8
            if length == 1:
                extended = stream.read(8)
                if len(extended) != 8:
                    return False
                length, header_size = int.from_bytes(extended, "big"), 16
            elif length == 0:
                length = size - offset
            if length < header_size or offset + length > size:
                return False
            if length > header_size:
                found.add(kind)
            offset += length
    return {b"ftyp", b"moov", b"mdat"} <= found


class Worker:
    def __init__(self, client):
        self.http = client
        self.ltx_profile = False

    def supports_ltx_profile(self):
        response = self.http.get("/object_info/DualCLIPLoader", timeout=3)
        if response.status_code == 404:
            return False
        info = response.raise_for_status().json().get("DualCLIPLoader")
        if not info:
            return False
        combo = info["input"]["required"]["clip_name2"]
        choices = combo[0] if isinstance(combo[0], list) else combo[1].get("options", [])
        return "ltx-2.3_text_projection_bf16.safetensors" in choices

    def idle(self, fast=False):
        q = self.http.get("/queue", timeout=1.5).raise_for_status().json()
        if q["queue_running"] != [] or q["queue_pending"] != []:
            return False
        url = str(self.http.base_url).rstrip("/")
        if _recent_rate(url, fast) is None:
            self._read_last_timing(url, fast)
        return True

    def _read_last_timing(self, url, fast):
        """Seed a cold scheduler from this helper's latest completed single-cut LTX job."""
        try:
            history = self.http.get("/history", params={"max_items": 1}, timeout=1.5).raise_for_status().json()
            if len(history) != 1:
                return
            entry = next(iter(history.values()))
            prompt, status = entry["prompt"], entry["status"]
            if (not str(prompt[3].get("client_id", "")).startswith("aivp-worker-")
                    or status["status_str"] != "success" or set(entry["outputs"]) != {"341#0"}):
                return
            graph = prompt[2]
            samples = graph["340:316#0"]["inputs"]["samples"]
            if samples != (["340:309#0", 0] if fast else ["340:311#0", 0]):
                return
            duration = float(graph["340:331#0"]["inputs"]["value"])
            stamps = {name: data["timestamp"] / 1000 for name, data in status["messages"]
                      if name in ("execution_start", "execution_success")}
            end = stamps["execution_success"]
            elapsed = end - stamps["execution_start"]
            if (0 < duration <= 60 and 1 < elapsed and -60 <= time.time() - end < _RATE_MAX_AGE):
                _record(url, {"duration_sec": duration, "fast": fast}, elapsed, min(time.time(), end))
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError, AttributeError):
            return  # history is optional on older servers; the configured estimate is still usable

    def upload(self, path):
        name = uuid4().hex + Path(path).suffix.lower()
        with Path(path).open("rb") as src:
            result = self.http.post("/upload/image", files={"image": (name, src)},
                                    timeout=follow_limits.remaining(15)).raise_for_status().json()
        if result.get("type") != "input" or result.get("name") != name or result.get("subfolder"):
            raise ValueError("Unexpected ComfyUI input name")
        return name

    def run(self, graph, timeout):
        reply = self.http.post("/prompt", json={"prompt": graph, "client_id": "aivp-worker-" + uuid4().hex},
                               timeout=follow_limits.remaining(10)).raise_for_status().json()
        pid = reply["prompt_id"]
        deadline = time.monotonic() + follow_limits.remaining(timeout)
        missed_reads = 0
        try:
            while time.monotonic() < deadline:
                try:
                    poll_timeout = min(deadline - time.monotonic(), follow_limits.remaining(6))
                    if poll_timeout <= 0:
                        break
                    data = self.http.get(f"/history/{pid}", timeout=poll_timeout).raise_for_status().json()
                    missed_reads = 0
                except httpx.ReadTimeout:
                    # A slow status response does not mean the accepted GPU job failed.
                    # Poll its existing ID once more before handing it back to the host.
                    missed_reads += 1
                    if missed_reads >= 2:
                        raise
                    continue
                entry = data.get(pid)
                if entry:
                    if entry.get("status", {}).get("status_str") == "error":
                        raise RuntimeError(f"Remote ComfyUI failed prompt {pid}")
                    if entry.get("outputs"):
                        return entry["outputs"]
                time.sleep(min(1, follow_limits.remaining(1)))
            raise TimeoutError(f"Remote ComfyUI timed out on prompt {pid}")
        except (TimeoutError, httpx.HTTPError):
            # Delete only our pending item. Older Comfy versions can interrupt unrelated work.
            try:
                self.http.post("/queue", json={"delete": [pid]}, timeout=2)
            except httpx.HTTPError:
                pass
            raise

    def save(self, output, dest):
        for key in ("video", "videos", "gifs", "images"):
            for item in output.get(key, []):
                if not str(item.get("filename", "")).lower().endswith(".mp4"):
                    continue
                params = {k: item[k] for k in ("filename", "subfolder", "type") if k in item}
                tmp = Path(dest).with_suffix(".part")
                try:
                    with self.http.stream("GET", "/view", params=params, timeout=follow_limits.remaining(20)) as res:
                        res.raise_for_status()
                        with tmp.open("wb") as file:
                            for chunk in res.iter_bytes(262144):
                                follow_limits.check()
                                file.write(chunk)
                    if not complete_mp4(tmp):
                        raise ValueError("Remote clip is not a complete MP4 container")
                    tmp.replace(dest)
                finally:
                    tmp.unlink(missing_ok=True)
                return
        raise ValueError("Remote ComfyUI returned no MP4")


def needs_early_speech_check(job):
    line = (job.get("cut", {}).get("line") or "").strip()
    seconds = job.get("clip_len", 0)
    return bool(job.get("directed") and line and seconds and
                (seconds < 1 or sum(char.isalnum() for char in line) / seconds >= 7))


def distribute(jobs, local, remote, refill=None, inspect_ready=None, check_backlog=None):
    """Local renders stay on the calling thread, which owns the ComfyUI render session."""
    foreground = not comfy_client.is_background()
    urls = addresses() if (len(jobs) > 1 or refill) and foreground else []
    if not urls:
        for i, job in enumerate(jobs):
            start = time.monotonic()
            local(job)
            if foreground and not job.get("quality_error"):
                _note_host_cut(job, time.monotonic() - start, first=i == 0)
            if refill:
                jobs.extend(refill())
        return
    run = follow_limits.current()
    waiting = list(jobs[1:])
    fallback = deque()
    lock = threading.Condition()
    accepting = bool(refill)
    remote_busy = set()
    settings = _settings()
    defaults = _default_rates(settings)
    fast = bool(jobs[0].get("fast"))
    host_until = time.monotonic() + _rate("host", fast, defaults) * _cost(jobs[0])

    def next_remote(url):
        with lock:
            while True:
                # Completed shots can be inspected on the host while the helper finishes its tail.
                overlap = check_backlog() if check_backlog else 0
                index = _remote_index(waiting, overlap + max(0, host_until - time.monotonic()),
                                      _rate("host", fast, defaults), _rate(url, fast, defaults))
                if index is not None:
                    remote_busy.add(url)
                    return waiting.pop(index)
                if not accepting:
                    return None
                lock.wait()

    def drain_host(first=None):
        nonlocal host_until
        job = first
        host_first = True
        while True:
            if accepting:
                # A later cut may need a GPU pose edit on the host. Release each ready cut to
                # the LAN card immediately instead of waiting for the entire new group to prepare.
                for prepared in refill():
                    jobs.append(prepared)
                    with lock:
                        waiting.append(prepared)
                        lock.notify_all()
            if inspect_ready and job is None:
                with lock:
                    busy = bool(remote_busy)
                    idle = not (fallback or waiting)
                if busy and inspect_ready(idle):
                    continue
            with lock:
                if job is None:
                    if fallback:
                        job = fallback.popleft()
                    elif waiting:
                        # Start long cuts early on the host so a slow worker cannot inherit one near the end.
                        index = max(range(len(waiting)),
                                    key=lambda i: (bool(inspect_ready) and needs_early_speech_check(waiting[i]), _cost(waiting[i])))
                        job = waiting.pop(index)
                    elif remote_busy:
                        host_until = 0
                        lock.wait(.25 if accepting else None)
                        continue
                    else:
                        host_until = 0
                        return
                start = time.monotonic()
                host_until = start + _rate("host", fast, defaults) * _cost(job)
                lock.notify_all()
            local(job)
            if not job.get("quality_error"):
                _note_host_cut(job, time.monotonic() - start, first=host_first)
            host_first = False
            job = None

    def work(url):
        slot = _slots.setdefault(url, threading.Lock())
        if not slot.acquire(blocking=False):
            return
        try:
            with follow_limits.budget(*(run or (None, None))), httpx.Client(base_url=url, trust_env=False) as client:
                worker = Worker(client)
                if not worker.idle(fast):
                    _available[url] = (time.monotonic(), False)
                    return
                _available[url] = (time.monotonic(), True)
                if not fast and url in (settings.get("ltx_projection_workers") or []):
                    worker.ltx_profile = worker.supports_ltx_profile()
                while (job := next_remote(url)) is not None:
                    try:
                        start = time.monotonic()
                        remote(job, worker)
                        elapsed = time.monotonic() - start
                        _record(url, job, elapsed)
                        comfy_client.trace("remote-ltx", elapsed, f"cut {job['cut']['id']} on {url}")
                    except follow_limits.RenderExpired:
                        raise
                    except Exception:
                        with lock:
                            fallback.append(job)
                        raise
                    finally:
                        with lock:
                            remote_busy.discard(url)
                            lock.notify_all()
        except follow_limits.RenderExpired:
            raise
        except Exception as exc:
            _available[url] = (time.monotonic(), False)
            log.warning("Render worker %s unavailable: %s", url, exc)
        finally:
            slot.release()

    # An interactive batch can start with one cut and receive the remaining cuts via refill.
    slots = len(urls) if refill else min(len(urls), max(1, len(jobs) - 1))
    with ThreadPoolExecutor(max_workers=slots, thread_name_prefix="lan-ltx") as pool:
        futures = [pool.submit(work, url) for url in urls]
        try:
            drain_host(jobs[0])
        finally:
            with lock:
                accepting = False
                lock.notify_all()
        for future in futures:
            future.result()
    drain_host()
