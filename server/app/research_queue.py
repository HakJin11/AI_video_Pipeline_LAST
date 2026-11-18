"""Cooperative research jobs on the existing ComfyUI FIFO queues.

One outstanding prompt per caller/worker. Never clear, interrupt, move or re-submit an
accepted prompt. Separate processes/servers coordinate through ComfyUI's own queue;
the locks here only prevent two threads from selecting the same idle card at once.
"""
import json
import logging
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import httpx

from app import comfy_client, db, render_workers

log = logging.getLogger(__name__)
_selection = threading.Lock()
_reserved = set()
POLL_SEC = 2.0


class QueuedWorker(render_workers.Worker):
    def __init__(self, client, journal=None):
        super().__init__(client)
        self.journal = Path(journal) if journal else None
        self.last_run = None

    def event(self, state, **values):
        record = dict(at=time.time(), worker=str(self.http.base_url).rstrip('/'), state=state, **values)
        if self.journal:
            self.journal.parent.mkdir(parents=True, exist_ok=True)
            with self.journal.open('a', encoding='utf-8') as stream:
                stream.write(json.dumps(record, ensure_ascii=False) + '\n')
        log.info('Research queue %s', record)

    def run(self, graph, timeout):
        client_id = 'aivp-research-fifo-' + uuid4().hex
        self.event('submitting', client_id=client_id)
        # A POST timeout is ambiguous: the server may have accepted it. Do not retry.
        try:
            reply = self.http.post('/prompt', json={'prompt': graph, 'client_id': client_id},
                                   timeout=15).raise_for_status().json()
            prompt_id = reply['prompt_id']
        except Exception:
            self.event('submission_unconfirmed', client_id=client_id)
            raise
        self.event('accepted', prompt_id=prompt_id, client_id=client_id)
        return self.wait(prompt_id, timeout)

    def wait(self, prompt_id, execution_timeout, outage_timeout=None):
        """Resume the same prompt ID. Confirmed FIFO waiting does not spend execution time."""
        began = time.monotonic()
        running_at = None
        missing_at = None
        offline_at = None
        last_state = None
        state_since = began
        queue_wait = 0.
        while True:
            try:
                history = self.http.get(f'/history/{prompt_id}', timeout=6).raise_for_status().json()
                entry = history.get(prompt_id)
                if entry:
                    status = entry.get('status', {})
                    if status.get('status_str') == 'error':
                        self.event('failed', prompt_id=prompt_id, status=status)
                        raise RuntimeError(f'ComfyUI failed prompt {prompt_id}: {status}')
                    if entry.get('outputs'):
                        ended = time.monotonic()
                        elapsed = ended - began
                        stamps = {name: data['timestamp'] / 1000 for name, data in status.get('messages', [])
                                  if name in ('execution_start', 'execution_success') and 'timestamp' in data}
                        execution = (stamps['execution_success'] - stamps['execution_start']
                                     if all(k in stamps for k in ('execution_start', 'execution_success')) else
                                     (time.monotonic() - running_at if running_at is not None else None))
                        if last_state == 'queued':
                            # A short job may finish between queue polls. Its own execution is
                            # not waiting behind someone else, even if 'running' was never seen.
                            queue_wait += max(0., ended - state_since - (execution or 0.))
                        self.last_run = dict(prompt_id=prompt_id, observed_total_sec=round(elapsed, 3),
                                             execution_sec=execution,
                                             queue_wait_sec=round(queue_wait, 3),
                                             timing_source='comfy_history' if all(k in stamps for k in ('execution_start', 'execution_success'))
                                             else ('poll_estimate' if execution is not None else 'unknown'))
                        self.event('completed', render_timer_running=False, **self.last_run)
                        return entry['outputs']
                queue = self.http.get('/queue', timeout=6).raise_for_status().json()
                pending = any(row[1] == prompt_id for row in queue['queue_pending'])
                running = any(row[1] == prompt_id for row in queue['queue_running'])
                offline_at = None
            except (httpx.HTTPError, ValueError, KeyError) as exc:
                now = time.monotonic()
                if offline_at is None:
                    offline_at = now
                    self.event('connection_wait', prompt_id=prompt_id, error=type(exc).__name__)
                if outage_timeout is not None and now - offline_at >= outage_timeout:
                    self.event('observation_paused', prompt_id=prompt_id, reason='connection unavailable')
                    raise RuntimeError(f'Cannot observe {prompt_id}; not cancelled or resubmitted. Resume this ID.') from exc
                time.sleep(POLL_SEC)
                continue
            now = time.monotonic()
            if running:
                if running_at is None:
                    running_at = now
                state = 'running'
            elif pending:
                state = 'queued'
            else:
                # History and queue are separate snapshots; allow the completion race.
                state = 'awaiting_history'
            if state != last_state:
                if last_state == 'queued':
                    queue_wait += now - state_since
                state_since = now
                self.event(state, prompt_id=prompt_id, render_timer_running=state == 'running')
                last_state = state
            if running or pending:
                missing_at = None
            elif missing_at is None:
                missing_at = now
            elif now - missing_at >= 30:
                self.event('observation_paused', prompt_id=prompt_id, reason='prompt absent from queue and history')
                raise RuntimeError(f'Prompt {prompt_id} disappeared; check server history before any retry.')
            if running_at is not None and now - running_at >= execution_timeout:
                self.event('observation_paused', prompt_id=prompt_id, reason='execution timeout')
                raise TimeoutError(f'Prompt {prompt_id} exceeded execution budget; left running, not resubmitted.')
            time.sleep(POLL_SEC)


def _web_busy():
    # The web app's batch may be between individual GPU jobs. Give it its existing turn.
    with db.get_conn() as conn:
        return bool(conn.execute("SELECT 1 FROM follow_cuts WHERE status IN ('queued','rendering') "
                                 "UNION ALL SELECT 1 FROM story_scenes WHERE status IN ('queued','rendering') LIMIT 1").fetchone())


@contextmanager
def worker_turn(urls=None, journal=None):
    """Take an idle card, or join one existing FIFO if every available card is busy.

Do not enqueue a whole research batch ahead of the other server. Release this context
after one render so the next render selects an available card again.
"""
    urls = list(dict.fromkeys(urls or [comfy_client.base_url(), *render_workers.addresses()]))
    chosen = None
    while chosen is None:
        with _selection:
            candidates = []
            web_busy = _web_busy()
            for url in urls:
                if url in _reserved or (web_busy and url == comfy_client.base_url()):
                    continue
                try:
                    with httpx.Client(base_url=url, trust_env=False, timeout=2) as client:
                        q = client.get('/queue').raise_for_status().json()
                    candidates.append((len(q['queue_running']) + len(q['queue_pending']), urls.index(url), url))
                except (httpx.HTTPError, ValueError, KeyError):
                    continue
            if candidates:
                chosen = min(candidates)[2]
                _reserved.add(chosen)
        if chosen is None:
            time.sleep(POLL_SEC)
    try:
        with httpx.Client(base_url=chosen, trust_env=False, timeout=15) as client:
            worker = QueuedWorker(client, journal)
            worker.ltx_profile = (chosen in (render_workers._settings().get('ltx_projection_workers') or [])
                                  and worker.supports_ltx_profile())
            worker.event('selected')
            yield worker
    finally:
        with _selection:
            _reserved.discard(chosen)
