import unittest
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from app import follow_direction as direction, follow_render as fr, db
from app.routes import follow


class RenderInvalidationTest(unittest.TestCase):
    def setUp(self):
        trace = patch.object(fr.comfy_client, 'trace')
        trace.start()
        self.addCleanup(trace.stop)
        self.cut = {'id': 1, 'project_id': 10, 'position': 0, 'cast_id': 7, 'cast_id2': 8,
                    'people': 1, 'line': '빨리빨리', 'look': 'right', 'framing': 'medium'}
        self.next = {'id': 2, 'position': 1, 'cast_id': 8, 'line': '아 진짜'}
        self.sequence = [self.cut, self.next]
        self.job = {'cut': dict(self.cut), 'neighbours': direction.dialogue_continuity(self.cut, self.sequence)}

    def changed(self, current):
        with patch.object(fr.db, 'get_follow_cut', return_value=current), \
                patch.object(fr.db, 'list_follow_cuts', return_value=self.sequence):
            return fr._changed_during_render(self.job)

    def test_choosing_the_next_chapters_actor_does_not_discard_single_shot(self):
        self.next['cast_id'] = 19
        self.assertFalse(self.changed({**self.cut, 'cast_id2': 19}))

    def test_actual_speaker_and_own_acting_changes_still_require_a_remake(self):
        for key, value in [('cast_id', 19), ('look', 'left'), ('line', '다시 해'), ('framing', 'closeup')]:
            with self.subTest(key=key):
                self.assertTrue(self.changed({**self.cut, key: value}))

    def test_changed_adjacent_words_or_speaker_continuity_still_require_a_remake(self):
        self.next['line'] = '잠깐만'
        self.assertTrue(self.changed(self.cut))
        self.next['line'] = '아 진짜'
        self.next['cast_id'] = self.cut['cast_id']
        self.assertTrue(self.changed(self.cut))

    def test_invisible_listener_does_not_invalidate_the_still_plan(self):
        cut = {**self.cut, 'setting': '', 'background_id': 20}
        with patch.object(fr.db, 'get_follow_project', return_value={}), \
                patch.object(fr.db, 'list_follow_cast', return_value=[]), \
                patch.object(fr.db, 'list_follow_cuts', return_value=[cut]):
            before = fr._people_place_sig(10)
            cut['cast_id2'] = 19
            self.assertEqual(before, fr._people_place_sig(10))

    def test_live_person_endpoint_on_an_isolated_copy_keeps_the_first_chapter(self):
        # Reproduce the kiosk sequence, not just a manually edited signature.
        with tempfile.TemporaryDirectory() as folder:
            copy = Path(folder) / 'isolated.db'
            with closing(sqlite3.connect(db.DB_PATH)) as source, closing(sqlite3.connect(copy)) as dest:
                source.backup(dest)
            with patch.object(db, 'DB_PATH', copy), patch.object(follow.prefetch, 'request'), \
                    patch.object(follow, '_detail', side_effect=lambda p: p):
                db.init_db()  # Apply the same schema migrations as app startup to the isolated snapshot.
                template = db.list_follow_projects(is_template=True, published_only=True)[0]
                pid = db.copy_follow_project(template['id'], {}, 10, dialogue_coverage=True)
                cuts = db.list_follow_cuts(pid)
                first, second = cuts[:2]
                self.assertNotEqual(first['cast_id'], second['cast_id'])
                first = db.update_follow_cut(first['id'], status='rendering')
                job = {'cut': first, 'neighbours': direction.dialogue_continuity(first, cuts)}
                old_neighbours = direction.neighbours(first, cuts)
                used = {r['character_id'] for r in db.list_follow_cast(pid)}
                person = next(c for c in db.list_characters() if c['id'] not in used and c.get('image_path'))
                follow.set_cut_person(pid, second['id'], follow.CutPerson(character_id=person['id']))
                self.assertNotEqual(old_neighbours, direction.neighbours(first, db.list_follow_cuts(pid)))
                self.assertFalse(fr._changed_during_render(job))

    def test_duplicate_make_request_for_finished_video_keeps_its_time_and_starts_no_work(self):
        cuts = [{'status':'done','clip_path':'saved.mp4'}]
        with patch.object(db, 'get_follow_project', return_value={'id':10,'total_sec':615}), \
                patch.object(db, 'list_follow_cuts', return_value=cuts), \
                patch.object(follow, '_assembled_from', return_value=True), \
                patch.object(fr, 'mark_work_started') as clock, patch.object(follow.jobs, 'start_job') as start:
            self.assertTrue(follow.start_render_all(10)['already_complete'])
            clock.assert_not_called()
            start.assert_not_called()


if __name__ == '__main__':
    unittest.main()
