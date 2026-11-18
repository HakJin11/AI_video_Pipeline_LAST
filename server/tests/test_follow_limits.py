import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock

import httpx
from app import db, follow_limits as limits, follow_render as fr, comfy_client


class RenderLimitTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dbpatch = patch.object(db, 'DB_PATH', Path(self.tmp.name) / 'test.db')
        self.dbpatch.start()
        db.init_db()
        self.p = db.create_follow_project('test', '', 'ref.mp4', 0, 10, 'room')['id']
        db.update_follow_project(self.p, is_template=0)
        with db.get_conn() as con:
            for i in range(2):
                con.execute("INSERT INTO follow_cuts(project_id,position,start_sec,end_sec,created_at,status,clip_path) "
                            "VALUES(?,?,?,?,?,?,?)", (self.p, i, i, i+1, db.now_iso(), 'done' if i==0 else 'queued',
                                                      'saved.mp4' if i==0 else None))
        self.clock = patch.object(limits.time, 'time', return_value=1000)
        self.now = self.clock.start()
        self.stop = patch.object(comfy_client, 'stop_run_prompts')
        self.stopped = self.stop.start()
        self.prefetch = patch('app.prefetch.set_enabled')
        self.prefetch.start()

    def tearDown(self):
        fr.RENDER_STAGE.pop(self.p, None)
        self.prefetch.stop(); self.stop.stop(); self.clock.stop(); self.dbpatch.stop(); self.tmp.cleanup()

    def test_deadline_never_slides_when_next_batch_or_background_starts(self):
        limits.start(self.p)
        self.assertEqual(db.get_follow_project(self.p)['render_deadline'], 1900)
        self.now.return_value = 1500
        limits.start(self.p)
        with patch.object(fr, 'work_budget', return_value=500):
            fr.begin_work(self.p, [])
        fr.extend_deadline(self.p, 9000)
        self.assertEqual(fr.RENDER_STAGE[self.p]['deadline'], 1900)
        self.assertEqual(db.get_follow_project(self.p)['render_deadline'], 1900)

    def test_expiry_preserves_finished_clips_and_restart_cannot_extend_it(self):
        limits.start(self.p)
        self.now.return_value = 1901
        limits.sweep()
        cuts = db.list_follow_cuts(self.p)
        self.assertEqual(cuts[0]['status'], 'done')
        self.assertEqual(cuts[0]['clip_path'], 'saved.mp4')
        self.assertEqual(cuts[1]['status'], 'error')
        self.assertIn('15분', cuts[1]['error_message'])
        self.stopped.assert_called_once_with(self.p, 1)
        limits.start(self.p, retry=False)
        self.assertEqual(db.get_follow_project(self.p)['render_deadline'], 1900)
        self.assertTrue(db.get_follow_project(self.p)['render_error'])

    def test_explicit_retry_gets_fresh_budget_but_old_worker_cannot_write(self):
        limits.start(self.p)
        with self.assertRaises(limits.RenderExpired):
            with limits.budget(self.p):
                self.now.return_value = 1901
                limits.expire(self.p)
                limits.start(self.p, retry=True)
                p = db.get_follow_project(self.p)
                self.assertEqual(p['render_attempt'], 2)
                self.assertEqual(p['render_deadline'], 2801)
                self.assertIsNone(p['render_error'])
                limits.check()

    def test_hung_history_reads_cannot_bypass_deadline(self):
        limits.start(self.p)
        def timeout(*a, **kw):
            self.assertLessEqual(kw['timeout'], 5)
            self.now.return_value = 1901
            raise httpx.ReadTimeout('stalled read')
        with limits.budget(self.p), patch.object(comfy_client, '_client') as client, \
                patch.object(comfy_client, 'stop_prompt') as stop:
            client.get.side_effect = timeout
            with self.assertRaises(limits.RenderExpired):
                comfy_client.wait_for_outputs('our-prompt', timeout=99999)
            stop.assert_called_once_with('our-prompt')
            client.post.assert_not_called()
            # Reset only the fake clock to let the enclosing context unwind normally.
            db.update_follow_project(self.p, render_error=None, render_deadline=3000)

    def test_scoped_stop_does_not_interrupt_someone_elses_gpu_job(self):
        with patch.object(comfy_client, '_client') as client:
            client.get.return_value.json.return_value = {'queue_running': [[1, 'someone-else']]}
            comfy_client.stop_prompt('our-prompt')
            client.post.assert_called_once_with('/queue', json={'delete': ['our-prompt']}, timeout=3)

    def test_expired_request_cannot_publish_a_late_clip(self):
        limits.start(self.p)
        with self.assertRaises(limits.RenderExpired), limits.budget(self.p), patch.object(fr, '_encode_cut') as encode:
            self.now.return_value = 1901
            fr._finish_cut({}, 0)
        encode.assert_not_called()

    def test_waiting_for_prefetch_obeys_the_same_deadline(self):
        limits.start(self.p)
        key = 'test-prefetch'
        fr._MAKING.add(key)
        def wait(seconds):
            self.assertLessEqual(seconds, 2)
            self.now.return_value = 1901
        try:
            with self.assertRaises(limits.RenderExpired), limits.budget(self.p), patch.object(fr._making_cv, 'wait', side_effect=wait):
                fr.wait_if_making(key, 99999)
        finally:
            fr._MAKING.discard(key)

    def test_failed_eyeline_edit_is_not_reused_for_the_next_attempt(self):
        root = Path(self.tmp.name)
        src = root / 'actor.png'
        src.write_bytes(b'identity reference')
        job = {'source_image': src, 'two_shot': False, 'cut': {'project_id': self.p, 'render_seed': 1, 'look': 'left'}}
        def edit(src, instruction, dest, seed):
            dest.write_bytes(b'new candidate')
        with patch.object(fr, 'project_dir', return_value=root), patch.object(fr, '_qwen_edit1', side_effect=edit) as draw:
            first = fr._dialogue_eyes(job, True)
            self.assertEqual(fr._dialogue_eyes(job, False), src)
            job['eye_pass'] = 2
            second = fr._dialogue_eyes(job, True)
            self.assertNotEqual(first, second)
            second.with_suffix('.eyeline-ok').touch()
            self.assertEqual(fr._dialogue_eyes(job, False), second)
            job['cut']['render_seed'] = 2
            self.assertEqual(fr._dialogue_eyes(job, False), src)
            self.assertEqual(draw.call_count, 2)


if __name__ == '__main__':
    unittest.main()
