"""두 화자 · 세 사람 메뉴 (2026-12-02 merge): the menus written on another PC meet this app's render rules.

On this app a 따라하기 cut shows one person, a render is registered as (job id, epoch), and a prompt gets a speech
timing line. A 두 화자 8컷 run is the one place where two people share the frame, so these checks pin down where the
two meet. Nothing is drawn and no ComfyUI is called."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import db, follow_render as fr, jobs
from app.routes import duo, duo10, follow, trio


class DuoTrioMenusTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for target, attribute, value in ((db, "DB_PATH", root / "app.db"), (fr, "FOLLOW_DIR", root / "follow"),
                                         (fr, "MEDIA_DIR", root)):
            mocked = patch.object(target, attribute, value)
            mocked.start()
            self.addCleanup(mocked.stop)
        mocked = patch.object(follow.prefetch, "request")
        mocked.start()
        self.addCleanup(mocked.stop)
        db.init_db()
        app = FastAPI()
        for module in (follow, duo, duo10, trio):
            app.include_router(module.router)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.addCleanup(follow._ACTIVE_RENDERS.clear)

    def _duo(self) -> dict:
        r = self.client.post("/api/duo", json={"title": "", "from_original": False})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def _two_line_cut(self, pid: int) -> dict:
        cut = db.list_follow_cuts(pid)[0]
        rows = [{"speaker": "A", "text": "빨리빨리"}, {"speaker": "B", "text": "알았어"}]
        return db.update_follow_cut(cut["id"], line="빨리빨리", line2="알았어",
                                    duo_lines=json.dumps(rows, ensure_ascii=False))

    def test_duo_run_has_eight_two_person_cuts_and_stays_out_of_the_follow_lists(self):
        test = self._duo()
        cuts = db.list_follow_cuts(test["id"])
        self.assertEqual(len(cuts), 8)
        self.assertTrue(all(c["people"] == 2 and c["cast_id"] and c["cast_id2"] for c in cuts))
        self.assertEqual([t["id"] for t in self.client.get("/api/duo").json()], [test["id"]])
        self.assertEqual(self.client.get("/api/follow?kind=run").json(), [])

    def test_two_people_pass_the_one_person_rule_only_in_a_duo_run(self):
        test = self._duo()
        cut = db.list_follow_cuts(test["id"])[0]
        project = db.get_follow_project(test["id"])
        cast = db.get_follow_cast(cut["cast_id"])
        with patch.object(fr, "ensure_pair_still", return_value=Path("pair.png")) as pair:
            self.assertEqual(fr._source_frame(project, cut, cast, None), Path("pair.png"))
        self.assertEqual(pair.call_count, 1)
        with self.assertRaisesRegex(ValueError, "한 명"):
            fr._source_frame({**project, "duo": 0}, cut, cast, None)
        plain = db.create_follow_project("run", "", "", 0, 2, "a room")
        other = db.create_follow_cut(plain["id"], 0, 0, 2)
        db.update_follow_cut(other["id"], people=2, cast_id=cut["cast_id"], cast_id2=cut["cast_id2"])
        with self.assertRaisesRegex(ValueError, "한 명"):
            fr._prepare_cut(other["id"])

    def test_two_voice_cut_keeps_its_own_audio_line(self):
        test = self._duo()
        cut = self._two_line_cut(test["id"])
        project = db.get_follow_project(test["id"])
        parts = {p["key"]: p["text"] for p in fr.cut_prompt_parts(project, cut, db.get_follow_cast(cut["cast_id"]),
                                                                  None, fitted_seconds=3.2)}
        self.assertIn("two lines spoken one after the other by two voices", parts["audio"])
        self.assertNotIn("speech timing", parts["audio"])  # the beats of the first line alone would mislead
        self.assertTrue(parts["paragraph"].startswith("A 3.20-second "))
        self.assertIn("First the first person speaks", parts["paragraph"])
        one_line = db.update_follow_cut(cut["id"], line2="", duo_lines=None)
        audio = {p["key"]: p["text"] for p in fr.cut_prompt_parts(project, one_line, db.get_follow_cast(cut["cast_id"]),
                                                                  None, fitted_seconds=1.5)}["audio"]
        self.assertIn("Only the mouth on screen-", audio)

    def test_duo_place_comes_from_the_cut(self):
        test = self._duo()
        bg = db.create_background("lobby", "a cinema lobby", "bg/lobby.png")
        cut = db.update_follow_cut(db.list_follow_cuts(test["id"])[0]["id"], bg_id=bg["id"])
        seen = fr.cut_place(db.get_follow_project(test["id"]), cut)
        self.assertEqual((seen["background_id"], seen["setting"]), (bg["id"], "a cinema lobby"))
        self.assertEqual(fr.cut_place({"id": 1, "setting": "x"}, {"bg_id": None}), {"id": 1, "setting": "x"})

    def test_generate_registers_the_job_the_way_follow_reads_it(self):
        test = self._duo()
        pid = test["id"]
        with db.get_conn() as conn:
            conn.execute("UPDATE follow_cuts SET line = '안녕' WHERE project_id = ?", (pid,))
        ready = patch.object(duo, "_check_ready")
        ready.start()
        self.addCleanup(ready.stop)
        seen = {}

        def start_job(fn, run, todo):
            seen["status"] = {db.get_follow_cut(cid)["status"] for cid in todo}  # waiting before the job starts
            return "job-1"

        with patch.object(jobs, "start_job", side_effect=start_job), \
                patch.object(jobs, "get_job", return_value={"status": "running"}):
            r = self.client.post(f"/api/duo/{pid}/generate")
            self.assertEqual(r.json(), {"job_id": "job-1", "queued": 8})
            self.assertEqual(seen["status"], {"queued"})
            self.assertEqual(follow._ACTIVE_RENDERS[pid], ("job-1", fr.render_epoch(pid)))
            self.assertTrue(self.client.get(f"/api/duo/{pid}").json()["running"])
            self.assertEqual(self.client.post(f"/api/duo/{pid}/generate").json(), {"already_running": True})

    def test_duo_job_renders_without_the_removed_end_check(self):
        test = self._duo()
        pid = test["id"]
        todo = [c["id"] for c in db.list_follow_cuts(pid)]
        with patch.object(duo, "_translate_scenes"), patch.object(fr, "prewarm_voices"), \
                patch.object(fr, "render_cut_batch", return_value={"rendered": 0}) as batch:
            duo._generate_job(pid, todo)
        batch.assert_called_once_with(todo)

    def test_duo10_and_trio_answer_on_an_empty_library(self):
        self.assertEqual(self.client.get("/api/duo10").status_code, 409)  # no 보드게임 original here: said, not a 500
        self.assertFalse(self.client.get("/api/duo10/status").json()["running"])
        r = self.client.post("/api/trio", json={"title": ""})
        self.assertEqual(r.status_code, 200, r.text)
        tid = r.json()["id"]
        self.assertEqual([t["id"] for t in self.client.get("/api/trio").json()], [tid])
        self.assertEqual(self.client.get("/api/duo").json(), [])
        self.assertEqual(self.client.get("/api/follow?kind=run").json(), [])
        self.assertEqual(self.client.get(f"/api/trio/{tid}").status_code, 200)

    def test_duo10_scene_is_made_once_more_after_a_hard_cut_or_a_drawn_subtitle(self):
        from app import duo10_render
        trace = patch.object(duo10_render.comfy_client, "trace")
        trace.start()
        self.addCleanup(trace.stop)
        with tempfile.TemporaryDirectory() as folder:
            clip = Path(folder) / "scene.mp4"
            clip.write_bytes(b"x")
            for cut, caption, runs, stage in ((False, None, 1, {}), (True, None, 2, {"recut": True}),
                                              (False, {"frame": 12}, 2, {"caption": True})):
                job = {"dest": clip, "seed": 5, "stage": {}}
                with patch.object(fr, "run_ltx_batch") as batch, patch.object(fr, "_has_hard_cut", return_value=cut), \
                        patch.object(duo10_render.caption_check, "burned_caption", return_value=caption):
                    duo10_render._run_ltx(job)
                self.assertEqual((batch.call_count, job["seed"], job["stage"]),
                                 (runs, 5 + 7919 * (runs - 1), stage))
            job = {"dest": clip, "seed": 5, "stage": {}}  # a check that fails never stops the render
            with patch.object(fr, "run_ltx_batch") as batch, patch.object(fr, "_has_hard_cut", return_value=False), \
                    patch.object(duo10_render.caption_check, "burned_caption", side_effect=OSError("no ffmpeg")):
                duo10_render._run_ltx(job)
            self.assertEqual(batch.call_count, 1)

    def test_duo10_prompt_leaves_the_words_of_the_line_out(self):
        from app import duo10_render
        turns = [duo10_render.Turn(start=0, speaker="A", listener="B", text="빨리빨리"),
                 duo10_render.Turn(start=32, speaker="B", listener="A", text="아 진짜...")]
        cast = {k: {"character_id": None, "costume": "a grey jacket"} for k in "AB"}
        text = duo10_render._prompt(("A", "B"), list(zip(turns, (32, 64))), cast)
        self.assertNotRegex(text, "[가-힣]")  # LTX draws quoted words as a subtitle (3 of 3 scenes, 2026-12-02)
        self.assertNotRegex(text.lower(), "korean line|subtitle|caption")  # ("a young Korean person" is how people are described)
        self.assertIn("only the person on the left speaks", text)
        self.assertIn("only the person on the right speaks", text)


if __name__ == "__main__":
    unittest.main()
