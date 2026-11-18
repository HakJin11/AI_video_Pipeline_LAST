import sqlite3
import tempfile
import unittest
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from pydantic import ValidationError
from app import db, follow_render as fr, precompose
from app.routes import follow


class SingleActorTest(unittest.TestCase):
    def test_new_runs_and_all_camera_choices_never_promote_to_two(self):
        with tempfile.TemporaryDirectory() as folder:
            copy = Path(folder) / 'isolated.db'
            with closing(sqlite3.connect(db.DB_PATH)) as source, closing(sqlite3.connect(copy)) as dest:
                source.backup(dest)
            with patch.object(db, 'DB_PATH', copy), patch.object(follow, '_detail', side_effect=lambda p: p), \
                    patch.object(follow.prefetch, 'request'):
                template = db.list_follow_projects(is_template=True, published_only=True)[0]
                source_cut = db.list_follow_cuts(template['id'])[0]
                db.update_follow_cut(source_cut['id'], people=2)
                for seconds in (10, 20, 30):
                    pid = db.copy_follow_project(template['id'], {}, seconds, dialogue_coverage=True)
                    for c in db.list_follow_cuts(pid):
                        self.assertEqual(c['people'], 1)
                        for framing in fr.FRAMINGS:
                            follow.patch_cut(pid, c['id'], follow.CutPatch(framing=framing))
                            self.assertEqual(db.get_follow_cut(c['id'])['people'], 1)
                self.assertEqual(db.get_follow_cut(source_cut['id'])['people'], 2)
                run = db.get_follow_project(pid)
                single, pair, _, _ = precompose._plans(run, db.list_follow_cast(pid), db.list_follow_cuts(pid),
                                                       db.list_characters(), [], [])
                self.assertTrue(single)
                self.assertEqual(pair, {})

    def test_two_people_rejected_at_api_and_render_boundary(self):
        with self.assertRaises(ValidationError):
            follow.CutPatch(people=2)
        with patch.object(fr.db, 'get_follow_cut', return_value={'people': 2}):
            with self.assertRaisesRegex(ValueError, '한 명'):
                fr._prepare_cut(123)
        with self.assertRaisesRegex(ValueError, '한 명'):
            fr._source_frame({}, {'people': 2}, {}, {})

class CompletionTest(unittest.TestCase):
    def setUp(self):
        self.pid = -501
        follow._ASSEMBLY_STATE.pop(self.pid, None)
        self.cuts = [{'id': 1, 'project_id': self.pid, 'status': 'done', 'clip_path': 'one.mp4'}]

    def tearDown(self):
        follow._ASSEMBLY_STATE.pop(self.pid, None)
        follow._ASSEMBLE_LOCKS.pop(self.pid, None)
        fr.RENDER_STAGE.pop(self.pid, None)

    def test_simultaneous_completion_requests_share_job(self):
        with patch.object(db, 'list_follow_cuts', return_value=self.cuts), \
                patch.object(follow.jobs, 'start_job', return_value='one-job') as start:
            with ThreadPoolExecutor(8) as pool:
                ids = list(pool.map(lambda _: follow.request_assembly(self.pid), range(20)))
            self.assertEqual(set(ids), {'one-job'})
            start.assert_called_once()
            self.cuts[0]['status'] = 'rendering'
            self.assertIsNone(follow.request_assembly(self.pid))

    def test_failed_assembly_is_visible_and_needs_explicit_retry(self):
        with patch.object(db, 'list_follow_cuts', return_value=self.cuts), \
                patch.object(db, 'get_follow_project', return_value={'id': self.pid}), \
                patch.object(follow, '_assembled_from', return_value=False), \
                patch.object(fr, 'assemble', side_effect=RuntimeError('bad input')), \
                patch.object(follow.jobs, 'start_job', return_value='job') as start:
            follow.request_assembly(self.pid)
            with self.assertRaisesRegex(RuntimeError, 'bad input'):
                follow._run_assemble(self.pid)
            state = follow._ASSEMBLY_STATE[self.pid]
            self.assertEqual(state['status'], 'error')
            self.assertIn('bad input', state['error'])
            self.assertIsNone(follow.request_assembly(self.pid))
            self.assertEqual(start.call_count, 1)
            self.assertEqual(follow.request_assembly(self.pid, retry=True), 'job')
            self.assertEqual(start.call_count, 2)

    def test_changed_cut_is_not_published_as_current_final(self):
        changed = [{**self.cuts[0], 'clip_path': 'new.mp4'}]
        with patch.object(db, 'list_follow_cuts', side_effect=[self.cuts, changed]), \
                patch.object(db, 'get_follow_project', return_value={'id': self.pid}), \
                patch.object(follow, '_assembled_from', return_value=False), \
                patch.object(fr, 'assemble', return_value=('final.mp4', 'compare.mp4')), \
                patch.object(db, 'update_follow_project') as update:
            with self.assertRaisesRegex(ValueError, '장면이 바뀌'):
                follow._run_assemble(self.pid)
            update.assert_not_called()

    def test_last_individual_cut_starts_assembly_without_browser(self):
        for batch in (False, True):
            with self.subTest(batch=batch), patch.object(db, 'get_follow_cut', return_value=self.cuts[0]), \
                    patch.object(db, 'list_follow_cuts', return_value=self.cuts), \
                    patch.object(fr, 'begin_work'), patch.object(fr, 'over_deadline', return_value=False), \
                    patch.object(fr, 'place_group_ids', return_value=[1]), patch.object(fr, 'prewarm_stills'), \
                    patch.object(fr, 'prewarm_voices'), patch.object(fr, 'render_cut'), \
                    patch.object(fr, 'render_cut_batch'), patch.object(follow, 'request_assembly') as assemble:
                (follow.render_queued_cuts([1]) if batch else follow.render_queued_cut(1))
                assemble.assert_called_once_with(self.pid)

    def test_multiple_queued_chapters_use_the_same_grouped_checks_as_render_all(self):
        cuts = {i: {**self.cuts[0], 'id': i} for i in (1, 2)}
        with (patch.object(db, 'get_follow_cut', side_effect=cuts.get),
              patch.object(db, 'list_follow_cuts', return_value=list(cuts.values())),
              patch.object(fr, 'begin_work'), patch.object(fr, 'over_deadline', return_value=False),
              patch.object(fr, 'place_group_ids', return_value=[1, 2]), patch.object(fr, 'prewarm_stills'),
              patch.object(fr, 'prewarm_voices'), patch.object(fr, 'render_cut_batch') as render,
              patch.object(follow, 'request_assembly')):
            follow.render_queued_cuts([1, 2])
        render.assert_called_once_with([1, 2], batch_size=2)


if __name__ == '__main__':
    unittest.main()
