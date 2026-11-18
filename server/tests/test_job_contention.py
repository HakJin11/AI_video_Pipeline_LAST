import asyncio
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

from app import comfy_refresh, db, jobs, prefetch
from app.routes import follow


class JobContentionTests(unittest.TestCase):
    def test_refresh_requires_two_distinct_finished_slow_jobs(self):
        def job(rate, finished=True):
            bar = f"\r100% | 5/5 [00:20<00:00,  {rate}]"
            return bar + bar + ("\nPrompt executed in 20 seconds\n" if finished else "")

        for logs, expected in [(job("4.1s/it"), None),
                               (job("4.1s/it") + job("4.2s/it", False), None),
                               (job("4.1s/it") + job("2.0it/s"), .5),
                               (job("4.1s/it") + job("4.2s/it"), 4.1)]:
            with (self.subTest(expected=expected), patch.object(comfy_refresh.httpx, "get") as read,
                  patch("app.scene_render._speed_tuning", return_value={"ltx_stage1_steps": 5})):
                read.return_value.json.return_value = {"entries": [{"m": logs}]}
                self.assertEqual(comfy_refresh._last_stage1_step_sec(), expected)

    def test_failed_or_deleted_prefetch_requests_leave_the_queue(self):
        class StopLoop(BaseException):
            pass
        for project in (None, {"render_error": "failed"}):
            with self.subTest(project=project):
                wake = Mock()
                wake.wait.side_effect = [True, StopLoop()]
                with (patch.dict(prefetch._want, {7: 0}, clear=True),
                      patch.dict(prefetch._state, {7: {"state": "waiting"}}, clear=True),
                      patch.object(prefetch, "_wake", wake),
                      patch.object(db, "get_follow_project", side_effect=[project, StopLoop()]) as get):
                    with self.assertRaises(StopLoop):
                        prefetch._loop()
                    self.assertEqual(get.call_count, 1)
                    self.assertNotIn(7, prefetch._want)
                    self.assertEqual(prefetch._state[7]["state"], "error")

    def test_replacement_prefetch_request_survives_stale_work(self):
        class StopLoop(BaseException):
            pass
        def supersede(pid, stamp):
            if stamp == 0:
                prefetch._want[pid] = 1
                raise prefetch._Changed()
            raise StopLoop()
        with (patch.dict(prefetch._want, {7: 0}, clear=True),
              patch.dict(prefetch._state, {7: {"state": "waiting"}}, clear=True),
              patch.object(prefetch, "_wake", Mock()), patch.object(prefetch, "_work", supersede)):
            with self.assertRaises(StopLoop):
                prefetch._loop()
            self.assertEqual(prefetch._want[7], 1)
            self.assertEqual(prefetch._state[7]["state"], "waiting")

    def test_scoped_lookups_keep_independent_transactions(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(db, "DB_PATH", Path(temp)/"test.db"):
            with db.connection_scope():
                with db.get_conn() as first:
                    first.execute("CREATE TABLE sample (n INTEGER)")
                with self.assertRaises(ValueError), db.get_conn() as write:
                    write.execute("INSERT INTO sample VALUES (1)")
                    raise ValueError("rollback this lookup")
                with db.get_conn() as read, db.get_conn() as nested:
                    self.assertIs(first, read)
                    self.assertIsNot(read, nested)
                    self.assertEqual(read.execute("SELECT COUNT(*) FROM sample").fetchone()[0], 0)
            with self.assertRaises(sqlite3.ProgrammingError):
                first.execute("SELECT 1")

    def test_story_queue_defers_prefetch_and_maintenance(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(db, "DB_PATH", Path(temp)/"test.db"):
            with db.get_conn() as conn:
                conn.execute("CREATE TABLE follow_cuts (status TEXT)")
                conn.execute("CREATE TABLE story_scenes (status TEXT)")
                conn.execute("INSERT INTO story_scenes VALUES ('queued')")
            with prefetch.comfy_client.background_mode():
                self.assertTrue(prefetch.comfy_client.foreground_busy())
            with patch.object(comfy_refresh.httpx, "get") as poll:
                self.assertFalse(comfy_refresh._idle())
                poll.assert_not_called()
            with db.get_conn() as conn:
                conn.execute("UPDATE story_scenes SET status='done'")
            self.assertFalse(db.has_pending_renders())


class TranslationContentionTests(unittest.IsolatedAsyncioTestCase):
    def test_translation_keeps_card_free_between_back_to_back_renders(self):
        from app import comfy_client, ollama_client
        with (patch.object(comfy_client, "_last_interactive_render_end", None),
              patch.object(comfy_client.time, "monotonic", return_value=100.0) as clock,
              patch.object(prefetch, "_last_activity", 0), patch.object(db, "get_translation", return_value=None),
              patch.object(db, "has_pending_renders", return_value=False), patch.object(db, "put_translation") as save,
              patch.object(ollama_client, "translate", return_value="translated") as call):
            with comfy_client.render_session():
                with comfy_client.render_session():
                    self.assertTrue(comfy_client.lesson_render_gap())
                self.assertIsNone(comfy_client._last_interactive_render_end)
            clock.return_value = 104.0
            self.assertIsNone(follow._translate_if_idle("line", "en"))
            with comfy_client.render_session():
                pass  # the next interactive render is not subject to the lesson's cooldown
            clock.return_value = 117.0
            self.assertIsNone(follow._translate_if_idle("line", "en"))
            call.assert_not_called()
            clock.return_value = 120.0
            self.assertTrue(follow._translate_if_idle("line", "en"))
            save.assert_called_once_with("line", "en", "translated")

    async def test_deferred_lesson_translation_leaves_the_job_executor_available(self):
        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
        asleep, resume = asyncio.Event(), asyncio.Event()

        async def wait_until_idle(_seconds):
            asleep.set()
            await resume.wait()

        with (patch.dict(jobs._jobs, clear=True), patch.object(jobs, "_loop", None),
              patch.object(follow, "_missing_translations", return_value=[("line", "en")]),
              patch.object(follow, "_translate_if_idle", side_effect=[None, True]),
              patch.object(follow.asyncio, "sleep", wait_until_idle)):
            jid = jobs.create_job()
            lesson = asyncio.create_task(jobs.run_job(jid, follow._fill_translations, 7))
            try:
                await asyncio.wait_for(asleep.wait(), 2)
                foreground = jobs.create_job()
                await asyncio.wait_for(jobs.run_job(foreground, lambda: "done"), 2)
                self.assertEqual(jobs.get_job(foreground)["result"], "done")
            finally:
                resume.set()
                await asyncio.wait_for(lesson, 2)
            self.assertEqual(jobs.get_job(jid)["result"], {"translated": 1})
