import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from app import research_queue as queue


class Clock:
    def __init__(self):
        self.now = 0.

    def tick(self, seconds):
        self.now += seconds


class ResearchQueueTests(unittest.TestCase):
    def run_worker(self, handler, timeout=4):
        clock = Clock()
        with (httpx.Client(base_url='http://worker', transport=httpx.MockTransport(handler)) as client,
              patch.object(queue.time, 'monotonic', side_effect=lambda: clock.now),
              patch.object(queue.time, 'sleep', side_effect=clock.tick)):
            return queue.QueuedWorker(client).run({}, timeout)

    def test_waiting_longer_than_execution_budget_still_completes_once(self):
        calls = []
        polls = 0

        def handle(req):
            nonlocal polls
            calls.append((req.method, req.url.path))
            if req.url.path == '/prompt':
                body = json.loads(req.content)
                self.assertNotIn('front', body)
                self.assertNotIn('number', body)
                return httpx.Response(200, json={'prompt_id': 'ours'})
            if req.url.path == '/queue':
                polls += 1
                return httpx.Response(200, json={'queue_running': [[0, 'someone-else']] if polls < 8 else [[1, 'ours']],
                                                'queue_pending': [[1, 'ours']] if polls < 8 else []})
            return httpx.Response(200, json={} if polls < 8 else {'ours': {'outputs': {'video': {}}}})

        self.assertEqual(self.run_worker(handle), {'video': {}})
        self.assertEqual([call for call in calls if call[0] == 'POST'], [('POST', '/prompt')])
        self.assertEqual(polls, 8)  # 14+ seconds in queue, with a 4-second execution budget

    def test_repeated_status_timeouts_recover_without_duplicate_submission(self):
        reads = 0
        posts = []

        def handle(req):
            nonlocal reads
            if req.method == 'POST':
                posts.append(req.url.path)
                return httpx.Response(200, json={'prompt_id': 'ours'})
            reads += 1
            if reads <= 3:
                raise httpx.ReadTimeout('temporary slow response', request=req)
            return httpx.Response(200, json={'ours': {'outputs': {'video': {}}}})

        self.assertEqual(self.run_worker(handle), {'video': {}})
        self.assertEqual(posts, ['/prompt'])

    def test_submission_timeout_is_journaled_and_never_retried(self):
        calls = []

        def handle(req):
            calls.append(req.url.path)
            raise httpx.ReadTimeout('may already be accepted', request=req)

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'queue.jsonl'
            with httpx.Client(base_url='http://worker', transport=httpx.MockTransport(handle)) as client:
                with self.assertRaises(httpx.ReadTimeout):
                    queue.QueuedWorker(client, path).run({}, 4)
            records = [json.loads(row) for row in path.read_text(encoding='utf8').splitlines()]
            self.assertEqual([r['state'] for r in records], ['submitting', 'submission_unconfirmed'])
            self.assertEqual(records[0]['client_id'], records[1]['client_id'])
        self.assertEqual(calls, ['/prompt'])

    def test_execution_timeout_does_not_interrupt_or_delete_other_work(self):
        posts = []

        def handle(req):
            if req.method == 'POST':
                posts.append(req.url.path)
                return httpx.Response(200, json={'prompt_id': 'ours'})
            return httpx.Response(200, json={'queue_running': [[1, 'ours']], 'queue_pending': []}
                                  if req.url.path == '/queue' else {})

        with self.assertRaisesRegex(TimeoutError, 'left running'):
            self.run_worker(handle)
        self.assertEqual(posts, ['/prompt'])

    def test_missing_accepted_prompt_does_not_get_resubmitted(self):
        posts = []

        def handle(req):
            if req.method == 'POST':
                posts.append(req.url.path)
                return httpx.Response(200, json={'prompt_id': 'ours'})
            return httpx.Response(200, json={'queue_running': [], 'queue_pending': []}
                                  if req.url.path == '/queue' else {})

        with self.assertRaisesRegex(RuntimeError, 'disappeared'):
            self.run_worker(handle)
        self.assertEqual(posts, ['/prompt'])

    def test_resume_reads_saved_id_without_posting_again(self):
        calls = []

        def handle(req):
            calls.append((req.method, req.url.path))
            return httpx.Response(200, json={'saved': {'outputs': {'video': {}}}})

        with httpx.Client(base_url='http://worker', transport=httpx.MockTransport(handle)) as client:
            self.assertEqual(queue.QueuedWorker(client).wait('saved', 4), {'video': {}})
        self.assertEqual(calls, [('GET', '/history/saved')])

    def test_other_jobs_wait_does_not_count_in_server_execution_time(self):
        clock = Clock()

        def handle(req):
            if req.url.path == '/prompt':
                return httpx.Response(200, json={'prompt_id': 'ours'})
            if req.url.path == '/queue':
                busy = clock.now < 10
                return httpx.Response(200, json={'queue_running': [[0, 'other']] if busy else [[1, 'ours']],
                                                'queue_pending': [[1, 'ours']] if busy else []})
            return httpx.Response(200, json={} if clock.now < 14 else {'ours': {
                'outputs': {'video': {}}, 'status': {'messages': [
                    ['execution_start', {'timestamp': 510000}],
                    ['execution_success', {'timestamp': 514000}]]}}})

        with (httpx.Client(base_url='http://worker', transport=httpx.MockTransport(handle)) as client,
              patch.object(queue.time, 'monotonic', side_effect=lambda: clock.now),
              patch.object(queue.time, 'sleep', side_effect=clock.tick)):
            worker = queue.QueuedWorker(client)
            worker.run({}, 5)
        self.assertEqual(worker.last_run['observed_total_sec'], 14)
        self.assertEqual(worker.last_run['queue_wait_sec'], 10)
        self.assertEqual(worker.last_run['execution_sec'], 4)
        self.assertEqual(worker.last_run['timing_source'], 'comfy_history')

    def test_idle_worker_first_and_reservations_released_after_failure(self):
        original = httpx.Client

        def handle(req):
            self.assertEqual(req.url.path, '/queue')
            return httpx.Response(200, json={'queue_running': [[1, 'external']] if req.url.host == 'busy' else [],
                                            'queue_pending': []})

        def client(**kwargs):
            return original(**kwargs, transport=httpx.MockTransport(handle))

        with (patch.object(queue.httpx, 'Client', side_effect=client), patch.object(queue, '_web_busy', return_value=False),
              patch.object(queue.render_workers, '_settings', return_value={})):
            with self.assertRaisesRegex(RuntimeError, 'callback failed'):
                with queue.worker_turn(['http://busy', 'http://idle']) as first:
                    self.assertEqual(first.http.base_url.host, 'idle')
                    with queue.worker_turn(['http://busy', 'http://idle']) as second:
                        self.assertEqual(second.http.base_url.host, 'busy')
                    raise RuntimeError('callback failed')
        self.assertEqual(queue._reserved, set())

    def test_short_execution_between_polls_is_not_counted_as_waiting(self):
        clock = Clock()

        def handle(req):
            if req.url.path == '/prompt':
                return httpx.Response(200, json={'prompt_id': 'ours'})
            if req.url.path == '/queue':
                return httpx.Response(200, json={'queue_running': [[0, 'other']], 'queue_pending': [[1, 'ours']]})
            return httpx.Response(200, json={} if clock.now == 0 else {'ours': {
                'outputs': {'video': {}}, 'status': {'messages': [
                    ['execution_start', {'timestamp': 1000}], ['execution_success', {'timestamp': 2000}]]}}})

        with (httpx.Client(base_url='http://worker', transport=httpx.MockTransport(handle)) as client,
              patch.object(queue.time, 'monotonic', side_effect=lambda: clock.now),
              patch.object(queue.time, 'sleep', side_effect=clock.tick)):
            worker = queue.QueuedWorker(client)
            worker.run({}, 4)
        self.assertEqual(worker.last_run['execution_sec'], 1)
        self.assertEqual(worker.last_run['queue_wait_sec'], 1)

    def test_web_batch_between_jobs_keeps_its_main_gpu_turn(self):
        original = httpx.Client
        probed = []

        def handle(req):
            probed.append(req.url.host)
            return httpx.Response(200, json={'queue_running': [], 'queue_pending': []})

        def client(**kwargs):
            return original(**kwargs, transport=httpx.MockTransport(handle))

        with (patch.object(queue.httpx, 'Client', side_effect=client), patch.object(queue, '_web_busy', return_value=True),
              patch.object(queue.comfy_client, 'base_url', return_value='http://main'),
              patch.object(queue.render_workers, '_settings', return_value={})):
            with queue.worker_turn(['http://main', 'http://helper']) as worker:
                self.assertEqual(worker.http.base_url.host, 'helper')
        self.assertEqual(probed, ['helper'])


if __name__ == '__main__':
    unittest.main()
