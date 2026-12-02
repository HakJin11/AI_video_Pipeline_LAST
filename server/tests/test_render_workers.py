import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
import httpx

from collections import deque

from app import follow_render as fr, render_queue, render_workers as workers, scene_render


class RenderWorkerTests(unittest.TestCase):
    def test_raw_tail_jump_only_matters_when_it_can_be_shown(self):
        # Project 1509/1: frames 3..34 shown; a hard cut at frame 36 was never shown.
        def trace(jump_at, fps=24):
            return "\n".join(f"frame:{i} pts:{i} pts_time:{i/fps:.6f}\nlavfi.scene_score={.4 if i == jump_at else .01}"
                             for i in range(48))
        for frame, fps, length, result in [(36, 24, 1.333, False), (34, 24, 1.333, True),
                                           (35, 24, 1.334, True), (36, 24, None, True),
                                           (47, 30, 1.333, True)]:
            with self.subTest(frame=frame, fps=fps, length=length), patch.object(
                    fr.subprocess, 'run', return_value=Mock(stderr=trace(frame, fps))):
                self.assertEqual(fr._has_hard_cut(Path("raw.mp4"), kept_seconds=length), result)

    def test_incomplete_helper_response_keeps_previous_clip(self):
        def box(kind, body):
            return (len(body)+8).to_bytes(4,"big")+kind+body
        mp4=box(b"ftyp",b"isom0000")+box(b"moov",b"data")+box(b"mdat",b"samples")
        with tempfile.TemporaryDirectory() as folder:
            dest=Path(folder)/"cut.mp4"
            dest.write_bytes(mp4)
            for body in (mp4[:-2], b"<html>not a video</html>", b""):
                with self.subTest(size=len(body)), httpx.Client(base_url="http://helper",transport=httpx.MockTransport(lambda _: httpx.Response(200, content=body))) as client:
                    with self.assertRaisesRegex(ValueError,"complete MP4"):
                        workers.Worker(client).save({"gifs":[{"filename":"new.mp4"}]},dest)
                    self.assertEqual(dest.read_bytes(),mp4)
                    self.assertFalse(dest.with_suffix(".part").exists())

    def test_recent_same_mode_helper_time_prevents_a_slow_tail_after_restart(self):
        url = "http://worker"
        graph = {"340:331#0": {"inputs": {"value": 2}},
                 "340:316#0": {"inputs": {"samples": ["340:311#0", 0]}}}
        entry = {"prompt": [0, "id", graph, {"client_id": "aivp-worker-test"}],
                 "outputs": {"341#0": {}}, "status": {"status_str": "success", "messages": [
                     ["execution_start", {"timestamp": 100000}], ["execution_success", {"timestamp": 272000}]]}}
        calls = []
        def handle(request):
            calls.append(request.url.path)
            if request.url.path == "/queue":
                return httpx.Response(200, json={"queue_running": [], "queue_pending": []})
            self.assertEqual(request.url.params.get("max_items"), "1")
            return httpx.Response(200, json={"id": entry})
        with (httpx.Client(transport=httpx.MockTransport(handle), base_url=url) as client,
              patch.dict(workers._samples, clear=True), patch.object(workers.time, "time", return_value=280) as now):
            helper = workers.Worker(client)
            self.assertTrue(helper.idle(fast=True))
            self.assertIsNone(workers._recent_rate(url, True))
            self.assertTrue(helper.idle(fast=False))
            rate = workers._rate(url, False, {url: 95})
            self.assertEqual(rate, 172)
            waiting = [{"duration_sec": 2}] * 4
            self.assertIsNone(workers._remote_index(waiting, 28, 28, rate))
            self.assertIsNotNone(workers._remote_index(waiting, 28, 28, 95))
            calls.clear()
            self.assertTrue(helper.idle())
            self.assertEqual(calls, ["/queue"])
            now.return_value += workers._RATE_MAX_AGE
            self.assertTrue(helper.idle())
            self.assertEqual(workers._rate(url, False, {url: 95}), 95)

    def test_current_helper_slowdown_counts_even_with_previous_fast_cuts(self):
        url = "http://worker"
        with patch.dict(workers._samples, clear=True):
            for value in (67, 69, 68, 175):
                workers._record(url, {"duration_sec": 2}, value)
            self.assertEqual(workers._recent_rate(url, False), 175)

    def test_host_model_load_counts_until_its_first_cut_and_is_not_a_speed_sample(self):
        settings = {"comfyui": ["http://w"], "seconds_per_cut": {"host": 30, "http://w": 42}}
        with (patch.object(workers, "_settings", return_value=settings), patch.dict(workers._samples, clear=True),
              patch.dict(workers._available, {"http://w": (workers.time.monotonic() - 3600, True)}, clear=True),
              patch.object(workers, "_host_warm_at", 0.0)):
            # a helper seen online an hour ago still counts before this request probes it
            warm, _, _ = workers.generation_eta(False, [1.0, 1.0], [])
            self.assertEqual(warm, 42)
            cold, _, _ = workers.generation_eta(False, [1.0, 1.0], [], since=100.0)
            # the host lane starts at 18 s: cut 1 -> helper (42 < 48), cut 2 -> host (48 < 84)
            self.assertEqual(cold, 48)
            running, _, _ = workers.generation_eta(False, [], [("host", 1.0, 10.0)], since=100.0)
            self.assertEqual(running, 38)  # 30 + 18 load - 10 elapsed
            with patch.object(workers.time, "time", return_value=200.0):
                workers._note_host_cut({"duration_sec": 2}, 48.0, first=True)   # load cut: warm, not a sample
                self.assertIsNone(workers._recent_rate("host", False))
                workers._note_host_cut({"duration_sec": 2}, 31.0, first=False)
                self.assertEqual(workers._recent_rate("host", False), 31.0)
                warm_again, _, _ = workers.generation_eta(False, [], [("host", 1.0, 10.0)], since=100.0)
                self.assertEqual(warm_again, 21)  # 31 - 10, no load once the host finished a cut of this request

    def test_one_initial_cut_can_refill_onto_two_helpers_at_once(self):
        jobs = [{"cut": {"id": 1}}]
        remaining = [{"cut": {"id": n}} for n in range(2, 8)]
        helpers = set()
        finished = []
        both = threading.Event()
        release = threading.Event()
        lock = threading.Lock()

        def refill():
            batch = remaining[:]
            remaining.clear()
            return batch

        def remote(job, worker):
            with lock:
                helpers.add(str(worker.http.base_url))
                if len(helpers) == 2:
                    both.set()
            release.wait(3)
            finished.append(job["cut"]["id"])

        def local(job):
            if job is jobs[0]:
                try:
                    self.assertTrue(both.wait(2))
                finally:
                    release.set()
            finished.append(job["cut"]["id"])

        with (patch.object(workers, "addresses", return_value=["http://helper-a", "http://helper-b"]),
              patch.object(workers, "_rate", return_value=28), patch.dict(workers._samples, clear=True),
              patch.object(workers.Worker, "idle", return_value=True), patch.object(workers.comfy_client, "trace")):
            workers.distribute(jobs, local, remote, refill)
        self.assertCountEqual(finished, range(1, 8))

    def test_host_recovers_failed_cut_while_other_helper_is_still_working(self):
        jobs = [{"cut": {"id": n}} for n in range(3)]
        both_started = threading.Barrier(3, timeout=3)
        fail = threading.Event()
        recovered = threading.Event()
        overlapped = []
        def remote(job, worker):
            both_started.wait()
            if worker.http.base_url.host == "helper-a":
                fail.wait(3)
                raise OSError("worker disconnected")
            overlapped.append(recovered.wait(2))
        def local(job):
            if job is jobs[0]:
                both_started.wait()
                threading.Timer(.1, fail.set).start()
            else:
                recovered.set()
        with (patch.object(workers, "addresses", return_value=["http://helper-a", "http://helper-b"]),
              patch.object(workers, "_rate", return_value=28), patch.dict(workers._samples, clear=True),
              patch.object(workers.Worker, "idle", return_value=True), patch.object(workers.comfy_client, "trace")):
            workers.distribute(jobs, local, remote)
        self.assertEqual(overlapped, [True])

    def test_lan_can_sample_a_ready_cut_during_later_host_preparation(self):
        jobs = [{"cut":{"id":1}}]
        helper_started = threading.Event()
        offered = False
        def refill():
            nonlocal offered
            if not offered:
                offered = True
                yield {"cut":{"id":2}}
                # Simulate a later cut awaiting its pose on the host.
                self.assertTrue(helper_started.wait(2))
                yield {"cut":{"id":3}}
        def remote(job, worker):
            helper_started.set()
        with (patch.object(workers, "addresses", return_value=["http://unit.test"]),
              patch.object(workers, "_rate", return_value=28),
              patch.dict(workers._samples, clear=True), patch.object(workers.Worker, "idle", return_value=True),
              patch.object(workers.comfy_client, "trace")):
            workers.distribute(jobs, lambda job: None, remote, refill)
        self.assertEqual([j["cut"]["id"] for j in jobs], [1,2,3])

    def test_slow_status_response_resumes_same_remote_prompt(self):
        calls = []
        def handle(request):
            path = request.url.path
            calls.append(path)
            if path == "/prompt":
                return httpx.Response(200, json={"prompt_id":"known"})
            if calls.count(path) == 1:
                raise httpx.ReadTimeout("slow read", request=request)
            return httpx.Response(200, json={"known":{"outputs":{"341": {"videos":[{}]}}}})
        with httpx.Client(transport=httpx.MockTransport(handle), base_url="http://worker") as client:
            self.assertIn("341", workers.Worker(client).run({}, 10))
        self.assertEqual(calls, ["/prompt", "/history/known", "/history/known"])

    def test_interactive_cuts_join_running_pass_on_both_cards(self):
        url = "http://unit.test"
        jobs = [{"cut": {"id": 1}}]
        confirmed = []
        taken = []
        helper_started = threading.Event()
        def local(job):
            cid = job["cut"]["id"]
            taken.append(cid)
            if cid == 1:
                confirmed.extend({"cut": {"id": i}} for i in (2, 3, 4))
            elif len(taken) == 2:
                self.assertTrue(helper_started.wait(2))
        def remote(job, worker):
            taken.append(job["cut"]["id"])
            helper_started.set()
        def refill():
            new = confirmed[:]
            confirmed.clear()
            return new
        with (patch.object(workers, "addresses", return_value=[url]),
              patch.object(workers, "_rate", return_value=28),
              patch.dict(workers._samples, clear=True), patch.object(workers.Worker, "idle", return_value=True),
              patch.object(workers.comfy_client, "trace")):
            workers.distribute(jobs, local, remote, refill)
        self.assertTrue(helper_started.is_set())
        self.assertCountEqual(taken, (1, 2, 3, 4))
        self.assertEqual([j["cut"]["id"] for j in jobs], [1, 2, 3, 4])

    def test_another_project_retains_its_turn_in_the_queue(self):
        pending = deque([("cut", 2), ("cut", 3), ("cut", 4)])
        def get_cut(cid):
            return {"project_id": 44 if cid == 3 else 20}
        with patch.object(render_queue, "_pending", pending), patch.object(render_queue.db, "get_follow_cut", get_cut):
            batch = render_queue._take_batch(("cut", 1), {"cut_batch": True})
        self.assertEqual(batch, [("cut", 1), ("cut", 2)])
        self.assertEqual(list(pending), [("cut", 3), ("cut", 4)])

    def test_tail_stays_local_unless_remote_can_move_the_finish_forward(self):
        cut = {"duration_sec": 2}
        # Even with a local cut still running, two more 28s cuts finish before the 117s worker.
        self.assertIsNone(workers._remote_index([cut, cut], 14, 28, 117))
        self.assertEqual(workers._remote_index([cut] * 5, 14, 28, 117), 0)
        # If this worker becomes faster, let it take a cut from the very same short tail.
        self.assertEqual(workers._remote_index([cut, cut], 14, 28, 35), 0)

    def test_cut_length_counts_toward_both_finish_times(self):
        waiting = [{"duration_sec": n} for n in (4, 1, 2)]
        self.assertEqual(workers._remote_index(waiting, 15, 28, 95), 1)

    def test_small_estimate_differences_keep_chapter_order(self):
        waiting = [{"duration_sec": n} for n in (2, 2, 2, 2.33, 2, 2, 1.33)]
        self.assertEqual(workers._remote_index(waiting, 28, 28, 95), 0)

    def test_longer_cut_starts_on_host_while_worker_is_busy(self):
        url = "http://unit.test"
        jobs = [{"cut": {"id": i}, "duration_sec": n} for i, n in enumerate((2, 2, 2, 2.33, 2, 2, 2, 1.33))]
        taken, host_done = threading.Event(), threading.Event()
        host_ids, worker_ids = [], []

        def local(job):
            host_ids.append(job["cut"]["id"])
            if job is jobs[0]:
                self.assertTrue(taken.wait(2))
            if len(host_ids) == 7:
                host_done.set()

        def remote(job, worker):
            worker_ids.append(job["cut"]["id"])
            taken.set()
            if not host_done.wait(2):
                raise RuntimeError("host did not finish")

        with (patch.object(workers, "addresses", return_value=[url]),
              patch.object(workers, "_settings", return_value={"seconds_per_cut": {"host": 28, url: 95}}),
              patch.dict(workers._samples, clear=True), patch.object(workers.Worker, "idle", return_value=True),
              patch.object(workers.comfy_client, "trace")):
            workers.distribute(jobs, local, remote)
        self.assertEqual(host_ids[:2], [0, 3])
        self.assertEqual(worker_ids, [1])
        self.assertCountEqual(host_ids + worker_ids, range(8))

    def test_worker_profile_keeps_both_sampling_stages_and_speech_input(self):
        worker = Mock(spec=workers.Worker)
        worker.ltx_profile = True
        worker.upload.side_effect = lambda name: name
        worker.run.return_value = {f"341#{i}": {"videos": [{}]} for i in range(2)}
        item = dict(source_image="still.png", track="speech.wav", prompt="line", duration_sec=2, seed=3,
                    dest=Path("clip.mp4"))
        retry = {**item, "track": "silent-guide.wav", "voice": "speech.wav", "mouth_retry": True}
        scene_render.run_ltx_batch([retry, item], worker=worker)
        graph = worker.run.call_args.args[0]
        self.assertEqual(graph["276#0"]["inputs"]["audio"], "speech.wav")
        for i in range(2):
            self.assertEqual(graph[f"340:332#{i}"]["inputs"]["audio"], [f"276#{i}", 0])
            self.assertEqual(graph[f"340:312#{i}"]["inputs"]["images"], [f"340:316#{i}", 0])
            self.assertEqual(graph[f"340:316#{i}"]["inputs"]["samples"][0], f"340:311#{i}")
        self.assertNotIn("audio", graph["340:312#0"]["inputs"])
        self.assertIn("audio", graph["340:312#1"]["inputs"])

    def test_host_and_lan_receive_identical_acting_speech_and_seed(self):
        worker = Mock(spec=workers.Worker)
        worker.ltx_profile = True
        worker.upload.side_effect = str
        outputs = {"341#0": {"videos": [{}]}}
        worker.run.return_value = outputs
        item = dict(source_image="actor.png", track="line.wav", voice="line.wav",
                    prompt="The single actor claps at chest height facing screen-left.", duration_sec=2,
                    seed=777, dest=Path("cut.mp4"))
        with (patch.object(scene_render.comfy_client, "copy_to_comfy_input", side_effect=str),
              patch.object(scene_render.comfy_client, "save_output_to"),
              patch.object(scene_render.comfy_client, "run_prompt_and_wait", return_value=outputs) as submit):
            scene_render.run_ltx_batch([item])
            scene_render.run_ltx_batch([item], worker=worker)
        host, lan = submit.call_args.args[0], worker.run.call_args.args[0]
        for node in ("269#0", "276#0", "340:319#0", "340:285#0", "340:286#0", "340:332#0", "340:331#0"):
            self.assertEqual(host[node]["inputs"], lan[node]["inputs"], node)
        self.assertEqual(host["340:319#0"]["inputs"]["value"], item["prompt"])

    def test_local_and_remote_overlap_and_failed_cut_returns_to_host(self):
        for fail in (False, True):
            with self.subTest(fail=fail):
                jobs = [{"cut": {"id": number}} for number in range(3)]
                occupied = threading.Event()
                local_started = threading.Event()
                local_ids, remote_ids = [], []

                def local(job):
                    local_ids.append(job["cut"]["id"])
                    if job is jobs[0]:
                        local_started.set()
                        self.assertTrue(occupied.wait(2))

                def remote(job, worker):
                    remote_ids.append(job["cut"]["id"])
                    if not local_started.wait(2):
                        raise AssertionError("The local renderer never started")
                    occupied.set()
                    if fail:
                        raise OSError("worker disconnected")

                with (patch.dict(workers._samples, clear=True),
                      patch.object(workers, "addresses", return_value=["http://unit.test"]),
                      patch.object(workers.Worker, "idle", return_value=True),
                      patch.object(workers.comfy_client, "trace")):
                    workers.distribute(jobs, local, remote)
                self.assertTrue(remote_ids)
                self.assertCountEqual(local_ids if fail else local_ids + remote_ids, [0, 1, 2])

    def test_correct_first_frame_is_kept_when_only_end_head_is_wrong(self):
        with tempfile.TemporaryDirectory() as temp:
            still = Path(temp) / "still.png"
            still.touch()
            job = {"cut": {"id": 3, "look": "left", "line": "대사"}, "two_shot": False, "source_image": still,
                   "prompt": "Speaking.", "seed": 2, "stage": {}}
            with (patch.object(fr.comfy_client, "is_background", return_value=True),
                  patch.object(fr, "_still_side", return_value="left"), patch.object(fr, "_dialogue_eyes") as edit):
                fr._repair_dialogue_shot(job, "대화 상대의 반대쪽으로 고개를 돌림", 0)
            edit.assert_not_called()
            self.assertIn("screen-left through the final frame", job["prompt"])
            self.assertIn("articulate", job["prompt"])

    def test_scene_jump_retry_bounds_only_the_generated_closeup_camera(self):
        cam = "camera: slowly pushing in toward the person, a gentle continuous move, no cut, head-and-shoulders close-up, the face filling much of the frame"
        spoken = "The speaker says the supplied recording.\nscene: classroom\naudio: match the voice\n"
        for custom, two, reason, change in [
                (False, False, "원본 구도에서 장면이 튐", True),
                (True, False, "원본 구도에서 장면이 튐", False),
                (False, True, "원본 구도에서 장면이 튐", False),
                (False, False, "", False)]:
            with self.subTest(custom=custom, two=two, reason=reason):
                job = dict(cut=dict(camera="push_in", framing="closeup", ltx_prompt=cam if custom else ""),
                           prompt=spoken+cam, retry_reason=reason, directed=True, two_shot=two, seed=3, stage={})
                fr._repair_dialogue_shot(job, "", 0)
                self.assertEqual(job["seed"], 7922)
                self.assertTrue(job["prompt"].startswith(spoken))
                if change:
                    self.assertIn("slight, steady push-in", job["prompt"])
                    self.assertNotIn("face filling", job["prompt"])
                    before = job["prompt"]
                    fr._repair_dialogue_shot(job, "", 1)
                    self.assertEqual(before, job["prompt"])
                else:
                    self.assertEqual(job["prompt"], spoken+cam)

    def test_single_speech_retry_keeps_the_acting_but_drops_conflicting_generated_jaw_cue(self):
        before = ("One actor. " + fr._SPEAKING_CUE + "The speaker holds a slightly furrowed brow and a tense jaw, "
                  "leaning slightly forward.\nscene: a poster reads 'furrowed brow and a tense jaw'\naudio: supplied WAV")
        for custom, pair in [(False, False), (True, False), (False, True)]:
            with self.subTest(custom=custom,pair=pair):
                j = dict(prompt=before, cut=dict(ltx_prompt=before if custom else ''), directed=True,
                         two_shot=pair, seed=8, stage={})
                fr._repair_dialogue_shot(j, '목소리가 나오는데 입이 움직이지 않음', 0)
                first = j['prompt']
                self.assertEqual(first[first.index('\n'):], before[before.index('\n'):])
                if custom or pair:
                    self.assertIn(before,first)
                else:
                    self.assertNotIn('tense jaw',first.split('\n')[0])
                    self.assertIn('furrowed brow, leaning slightly forward', first)
                    self.assertNotIn(fr._SPEAKING_CUE,first)
                    self.assertLess(len(first.split()),len(before.split()))
                fr._repair_dialogue_shot(j, '목소리가 나오는데 입이 움직이지 않음', 1)
                self.assertEqual(j['prompt'],first)
