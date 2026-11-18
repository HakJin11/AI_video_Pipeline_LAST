import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import db, follow_render as fr
from app.routes import follow


class ViewerCutChoicesTest(unittest.TestCase):
    def setUp(self):
        tmp = self.enter_temp_dir()
        for target, attribute, value in (
            (db, "DB_PATH", tmp / "app.db"),
            (fr, "FOLLOW_DIR", tmp / "follow"),
            (fr, "MEDIA_DIR", tmp),
        ):
            mocked = patch.object(target, attribute, value)
            mocked.start()
            self.addCleanup(mocked.stop)
        prefetch = patch.object(follow.prefetch, "request")
        self.prefetch = prefetch.start()
        self.addCleanup(prefetch.stop)
        db.init_db()
        self.template = db.create_follow_project("test", "", "", 0, 3, "a quiet room")["id"]
        db.update_follow_project(self.template, is_template=1)
        roles = [db.create_follow_cast(self.template, name)["id"] for name in ("A", "B")]
        for i, look in enumerate(("right", "left", "right")):
            cut = db.create_follow_cut(self.template, i, i, i + 1, look)
            db.update_follow_cut(cut["id"], cast_id=roles[i % 2], line="안녕",
                                 ltx_prompt="Preset directions." if i == 1 else None)
        self.pid = db.copy_follow_project(self.template, {})
        self.cuts = db.list_follow_cuts(self.pid)
        for c in self.cuts:
            db.update_follow_cut(c["id"], status="done", clip_path=f"{c['id']}.mp4")
        app = FastAPI()
        app.include_router(follow.router)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.base = f"/api/follow/{self.pid}"

    def enter_temp_dir(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    def test_per_cut_look_survives_reopening_and_role_continuity(self):
        a, b, c = self.cuts
        path = f"{self.base}/cuts/{b['id']}/look"
        response = self.client.patch(path, json={"look": "right"})
        self.assertEqual(response.status_code, 200, response.text)
        follow._remember_looks(self.pid)
        loaded = self.client.get(self.base).json()["cuts"]
        self.assertEqual([(x["look"], x["status"]) for x in loaded],
                         [("right", "done"), ("right", "pending"), ("right", "done")])
        self.assertEqual([x["clip_path"] for x in loaded], [f"{a['id']}.mp4", None, f"{c['id']}.mp4"])
        self.assertEqual(loaded[1]["look_pinned"], 1)
        self.assertIsNone(loaded[1]["ltx_prompt"])
        self.assertEqual(db.list_follow_cuts(self.template)[1]["ltx_prompt"], "Preset directions.")
        self.assertEqual(self.client.patch(path, json={"look": "up"}).status_code, 422)
        self.assertEqual(self.client.patch(f"/api/follow/{self.template}/cuts/{b['id']}/look",
                                          json={"look": "left"}).status_code, 404)

    def test_reply_uses_another_camera_then_returns_to_the_first_speaker(self):
        root = db.create_background("교실", "board", "board.jpg")["id"]
        right = db.create_background("출입문", "door", "door.jpg", parent_id=root, angle="right30")["id"]
        db.create_background("창가", "windows", "window.jpg", parent_id=root, angle="left30")
        options = (self.pid, "board", root, self.cuts[0]["id"], True)
        self.assertTrue(follow._apply_background(*options))
        self.assertEqual([(r["background_id"], r["setting"]) for r in db.list_follow_cuts(self.pid)],
                         [(root, "board"), (right, "door"), (root, "board")])
        db.update_follow_cut(self.cuts[1]["id"], status="done", clip_path="reply.mp4")
        self.assertFalse(follow._apply_background(*options))
        self.assertEqual(db.get_follow_cut(self.cuts[1]["id"])["clip_path"], "reply.mp4")
        self.prefetch.assert_called_once()

    def test_confirming_existing_look_preserves_completed_clip_and_skips_work(self):
        cut = self.cuts[0]
        for _ in range(2):
            response = self.client.patch(f"{self.base}/cuts/{cut['id']}/look", json={"look": cut["look"]})
            self.assertEqual(response.status_code, 200, response.text)
        got = db.get_follow_cut(cut["id"])
        self.assertEqual((got["look_pinned"], got["clip_path"]), (1, f"{cut['id']}.mp4"))
        self.prefetch.assert_not_called()

    def test_same_person_in_the_next_shot_keeps_the_gaze(self):
        a, b, c = self.cuts
        db.update_follow_cut(b["id"], cast_id=a["cast_id"], look="left")  # A, A, B
        follow._chain_looks(self.pid)
        rows = db.list_follow_cuts(self.pid)
        self.assertEqual([x["look"] for x in rows[:2]], [a["look"], a["look"]])
        self.assertEqual((rows[1]["clip_path"], rows[1]["status"]), (None, "pending"))
        self.assertEqual(rows[2]["clip_path"], f"{c['id']}.mp4")  # another person: untouched
        # the continuing shot cannot be turned on its own
        other = "left" if a["look"] == "right" else "right"
        self.assertEqual(self.client.patch(f"{self.base}/cuts/{b['id']}/look", json={"look": other}).status_code, 409)
        self.assertEqual(self.client.patch(f"{self.base}/cuts/{b['id']}", json={"look": other}).status_code, 409)
        self.assertEqual(self.client.patch(f"{self.base}/cuts/{b['id']}/look", json={"look": a["look"]}).status_code, 200)
        # turning the first shot turns the continuing one with it
        db.update_follow_cut(b["id"], status="done", clip_path="b.mp4")
        response = self.client.patch(f"{self.base}/cuts/{a['id']}/look", json={"look": other})
        self.assertEqual(response.status_code, 200, response.text)
        rows = db.list_follow_cuts(self.pid)
        self.assertEqual([x["look"] for x in rows[:2]], [other, other])
        self.assertIsNone(rows[1]["clip_path"])
        # a two-person shot does not chain
        db.update_follow_cut(b["id"], people=2, look=a["look"])
        follow._chain_looks(self.pid)
        self.assertEqual(db.get_follow_cut(b["id"])["look"], a["look"])

    def test_framing_action_and_camera_reach_the_render_prompt(self):
        cut = self.cuts[1]
        result = self.client.patch(f"{self.base}/cuts/{cut['id']}", json={
            "framing": "medium", "camera": "pan_right", "action": "raises one eyebrow", "motion": "lean",
        })
        self.assertEqual(result.status_code, 200, result.text)
        saved = db.get_follow_cut(cut["id"])
        parts = fr.cut_prompt_parts(db.get_follow_project(self.pid), saved, None, None, generate=False)
        prompt = fr.join_prompt(parts).lower()
        for phrase in ("medium close-up", "steady handheld", "eyebrow", "upper body inclines", "left"):
            self.assertIn(phrase, prompt)
        self.assertNotIn("panning", prompt)  # a viewer's pan is saved and shot as a light handheld
        self.assertEqual(saved["camera"], "handheld")
        self.assertEqual(saved["people"], 1)
        self.assertIsNone(saved["ltx_prompt"])

    def test_a_one_person_pan_is_shot_handheld(self):
        project = db.get_follow_project(self.pid)
        cut = {**self.cuts[0], "camera": "pan_left", "people": 1, "framing": "closeup"}
        prompt = fr.join_prompt(fr.cut_prompt_parts(project, cut, None, None, generate=False)).lower()
        self.assertNotIn("panning", prompt)
        self.assertIn("handheld", prompt)
        self.assertEqual(fr._end_guide(project, cut), fr._end_guide(project, {**cut, "camera": "handheld"}))
        two = {**cut, "people": 2, "cast_id2": self.cuts[1]["cast_id"]}
        self.assertEqual(fr._steady_camera(two)["camera"], "pan_left")
