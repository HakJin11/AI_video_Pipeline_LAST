import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import follow_render as fr


class RenderPhasesTest(unittest.TestCase):
    def test_last_save_and_assembly_track_only_remaining_work(self):
        p = {"id": 6000, "fast_preview": False, "template_id": 5}
        cut = {"id": 400, "cast_id": 2, "position": 7, "start_sec": 9, "end_sec": 10,
               "ref_clip_path": "ref", "status": "rendering", "clip_path": None}
        with patch.dict(fr._CUT_PHASES, {400: ("save", 99., "host", None)}), patch.object(fr.time, "monotonic", return_value=100):
            eta = fr.render_eta(p, [cut])
            self.assertEqual((eta["generated"], eta["phase"]), (1, "save"))
            self.assertLess(eta["sec"], 4)
            done = {**cut, "status": "done", "clip_path": "clip.mp4"}
            with patch.object(fr.time, "time", return_value=100):
                eta = fr.render_eta(p, [done], assembly={"status":"running", "started":95})
                self.assertEqual((eta["phase"], eta["sec"]), ("assemble", 0))
            self.assertIsNone(fr.render_eta(p, [done], assembly={"status":"done"}))
            remake = fr.render_eta(p, [{**cut, "clip_path":"old.mp4"}])
            self.assertEqual(remake["phase"], "save")
            self.assertEqual(remake["remaking"], [8])
            self.assertLess(remake["sec"], 4)

    def test_tail_gpu_overrun_is_identified_until_actual_completion(self):
        cut = {"id": 3, "position": 0, "cast_id": 2, "ref_clip_path":"source.mp4",
               "start_sec": 0, "end_sec": 1, "status": "rendering"}
        with (patch.dict(fr._CUT_PHASES, {3: ("generate", 0., "lan", 2.)}),
              patch.object(fr.render_workers, "_rate", return_value=30), patch.object(fr.time, "monotonic", return_value=40)):
            eta = fr.render_eta({"id": 1, "template_id": 5}, [cut])
            self.assertEqual(eta["phase"], "render_overrun")
            self.assertEqual(eta["check"], 0)

    def test_stage_keeps_showing_the_still_busy_card(self):
        cuts = [{"id":10, "position":0, "status":"rendering"},
                {"id":80, "position":7, "status":"rendering"}]
        with (patch.dict(fr.RENDER_STAGE, {1:{"text":"1번 컷 · 영상 생성 중"}}),
              patch.dict(fr._CUT_PHASES, {10:("generated", 1., "host", None),
                                          80:("generate", 2., "lan", 2.)})):
            self.assertEqual(fr.stage_snapshot(1, cuts, {})["text"], "8번 컷 영상 생성 중")
            self.assertIn("합치는 중", fr.stage_snapshot(1, [], {"status":"running"})["text"])

    def test_first_take_saved_without_visual_pass_or_quality_retries(self):
        with tempfile.TemporaryDirectory() as folder:
            jobs = self.jobs(folder)
            stub = b"".join((9).to_bytes(4, "big") + kind + b"0" for kind in (b"ftyp", b"mdat", b"moov"))
            events = []
            def render(batch, **kw):
                job, = batch
                cid = job["cut"]["id"]
                events.append(("render", cid))
                job["dest"].write_bytes(stub if cid != 2 else stub[:-1])
            with (patch.object(fr.comfy_client, "is_background", return_value=True),
                  patch.object(fr.comfy_client, "trace"), patch.object(fr, "run_ltx_batch", side_effect=render),
                  patch.object(fr, "_jumped") as jump, patch.object(fr.follow_direction, "gaze_problem") as gaze,
                  patch.object(fr, "_repair_dialogue_shot") as repair):
                fr.run_ltx_once(jobs, False, lambda job: events.append(
                    ("error" if job.get("quality_error") else "save", job["cut"]["id"])))
            self.assertEqual(events, [("render",1),("save",1),("render",2),("error",2),("render",3),("save",3)])
            for check in (jump, gaze, repair):
                check.assert_not_called()

    def test_failed_scene_jump_in_final_attempt_is_an_error_for_manual_prompts(self):
        with tempfile.TemporaryDirectory() as folder:
            job = self.jobs(folder)[0]
            job.update(directed=False)
            with (patch.object(fr.comfy_client, "is_background", return_value=True),
                  patch.object(fr.comfy_client, "trace"), patch.object(fr, "_jumped", return_value=True),
                  patch.object(fr, "run_ltx_batch", side_effect=lambda batch, **kw: job["dest"].touch()) as run,
                  patch.object(fr, "_repair_dialogue_shot")):
                fr.run_ltx_checked([job], False)
            self.assertEqual(run.call_count, 3)
            self.assertIn("원본 구도", job["quality_error"])

    def test_estimate_counts_only_save_for_generated_clips_and_uses_both_gpu_clocks(self):
        project = {"id": 1, "template_id": 5, "fast_preview": False}
        cuts = [{"id": i, "position": i, "status": "rendering", "cast_id": 1, "ref_clip_path": "ref",
                 "start_sec": 0, "end_sec": 1, "clip_path": None} for i in range(3)]
        url = "http://unit.test"
        phases = {0: ("save", 98, "host", None), 1: ("generated", 90, "host", None),
                  2: ("generated", 91, url, None)}
        with (patch.dict(fr._CUT_PHASES, phases, clear=True), patch.object(fr.time, "monotonic", return_value=100),
              patch.dict(fr.render_workers._samples, clear=True),
              patch.object(fr.render_workers, "_settings", return_value={"seconds_per_cut": {"host": 30, url: 60}})):
            eta = fr.render_eta(project, cuts, ready_ids=[0])
            self.assertEqual((eta["generated"], eta["inspecting"], eta["ready"]), (3, 0, 0))
            self.assertLess(eta["sec"], 20)
            fr._CUT_PHASES.update({0: ("generate", 80, "host", 2), 1: ("generate", 65, url, 2)})
            eta = fr.render_eta(project, cuts)
            self.assertEqual(eta["generated"], 1)
            self.assertAlmostEqual(eta["sec"], 27, delta=2)  # max(30-20, 60-35) plus assembly

    def jobs(self, folder):
        return [{'cut': {'id': i, 'project_id': 1, 'position': i-1, 'line': '말하기'},
                 'project': {'id': 1}, 'dest': Path(folder) / f'{i}.mp4', 'directed': True,
                 'two_shot': False, 'pin_end': .15, 'seed': i, 'stage': {}, 'prompt': 'Speaking.',
                 'source_image': Path(folder) / 'still.png'} for i in (1, 2, 3)]

    def test_stream_rechecks_a_mouth_repair_before_saving(self):
        for failures in (1, 3):
            with self.subTest(failures=failures), tempfile.TemporaryDirectory() as folder:
                job = self.jobs(folder)[0]
                job["clip_len"] = .8
                seeds, saved = [], []
                verdicts = ["목소리가 나오는데 입이 움직이지 않음"] * failures + [""]

                def draw(items, **kwargs):
                    seeds.append(items[0]["seed"])
                    items[0]["dest"].touch()

                def dispatch(batch, local, remote, **options):
                    local(batch[0])
                    if "inspect_ready" in options:
                        self.assertTrue(options["inspect_ready"](False))
                        # The second take can wait through other generation work.
                        self.assertFalse(options["inspect_ready"](False))
                        while options["inspect_ready"](True):
                            pass

                with (patch.object(fr.render_workers, "addresses", return_value=["http://worker"]),
                      patch.object(fr.render_workers, "distribute", side_effect=dispatch),
                      patch.object(fr, "run_ltx_batch", side_effect=draw), patch.object(fr, "_jumped", return_value=False),
                      patch.object(fr.follow_direction, "gaze_problem", side_effect=verdicts),
                      patch.object(fr, "set_stage"), patch.object(fr, "_cut_phase"),
                      patch.object(fr, "_record_phase"), patch.object(fr.comfy_client, "trace")):
                    fr.run_ltx_checked([job], False, on_checked=lambda j: saved.append(j["seed"]), refill=lambda: [])
                self.assertEqual(seeds, [1, 7920] if failures == 1 else [1, 7920, 15839])
                self.assertEqual(saved, [7920] if failures == 1 else [])
                self.assertEqual("quality_error" in job, failures == 3)

    def test_all_videos_then_checks_then_only_failed_cut_is_corrected_and_remade(self):
        events = []
        with tempfile.TemporaryDirectory() as folder:
            jobs = self.jobs(folder)
            seen = set()
            def render(batch, **kw):
                self.assertEqual(len(batch), 1)  # same peak memory as a single cut
                job = batch[0]; events.append(('render', job['cut']['id'])); job['dest'].touch()
            def check(job, *args):
                cid = job['cut']['id']; events.append(('check', cid))
                if cid == 2 and cid not in seen:
                    seen.add(cid)
                    return '대화 상대의 반대쪽으로 고개를 돌림'
                return ''
            def correct(job, **kw):
                events.append(('correct', job['cut']['id']))
                return Path(folder) / 'corrected.png'
            with (patch.object(fr.comfy_client, 'is_background', return_value=True),
                  patch.object(fr.comfy_client, 'trace'), patch.object(fr, 'run_ltx_batch', side_effect=render),
                  patch.object(fr, '_jumped', return_value=False),
                  patch.object(fr.follow_direction, 'gaze_problem', side_effect=check),
                  patch.object(fr, '_dialogue_eyes', side_effect=correct)):
                fr.run_ltx_checked(jobs, False, on_checked=lambda j: events.append(('save', j['cut']['id'])))
            self.assertEqual(events, [('render',1), ('render',2), ('render',3),
                                      ('check',1), ('save',1), ('check',2), ('check',3), ('save',3),
                                      ('correct',2), ('render',2), ('check',2), ('save',2)])
            self.assertTrue(all('check' in j['phase_seconds'] for j in jobs))

    def test_one_generation_error_never_skips_the_other_clips_checks(self):
        saved = []; checked = []
        with tempfile.TemporaryDirectory() as folder:
            jobs = self.jobs(folder)
            def render(batch, **kw):
                if batch[0]['cut']['id'] == 2:
                    raise OSError('single clip failed')
                batch[0]['dest'].touch()
            with (patch.object(fr.comfy_client, 'is_background', return_value=True),
                  patch.object(fr.comfy_client, 'trace'), patch.object(fr, 'run_ltx_batch', side_effect=render),
                  patch.object(fr, '_jumped', return_value=False),
                  patch.object(fr.follow_direction, 'gaze_problem', side_effect=lambda j,*a: checked.append(j['cut']['id']) or '')):
                fr.run_ltx_checked(jobs, False, on_checked=lambda j: saved.append(j['cut']['id']))
            self.assertEqual(checked, [1, 3])
            self.assertEqual(saved, [1, 3])
            self.assertIn('quality_error', jobs[1])

    def test_later_batch_failure_keeps_an_already_saved_cut(self):
        with tempfile.TemporaryDirectory() as folder:
            jobs = self.jobs(folder)
            for job in jobs:
                job['cut']['status'] = 'queued'
                job['stage'].update(still=0., voice=0., direction=0.)
            by_id = {j['cut']['id']: j for j in jobs}
            def partial(batch, fast, on_ready):
                batch[0]['phase_seconds'] = {'render': 20.}
                on_ready(batch[0])
                raise RuntimeError('later generation failed')
            with (patch.object(fr.db, 'get_follow_cut', side_effect=lambda cid: by_id[cid]['cut']),
                  patch.object(fr.db, 'update_follow_cut') as update,
                  patch.object(fr, 'over_deadline', return_value=False), patch.object(fr, 'set_stage'),
                  patch.object(fr, '_prepare_cut', side_effect=lambda cid: by_id[cid]),
                  patch.object(fr, 'clip_cache_key', side_effect=lambda j: str(j['cut']['id'])),
                  patch.object(fr, 'cached_clip_for_job', return_value=None),
                  patch.object(fr, 'run_ltx_once', side_effect=partial),
                  patch.object(fr, '_finish_cut') as save):
                result = fr._render_cut_batch([1, 2, 3], 8, None)
            self.assertEqual(result['rendered'], 1)
            self.assertEqual(save.call_count, 1)
            self.assertEqual([c.args[0] for c in update.call_args_list if c.kwargs.get('status') == 'error'], [2, 3])


if __name__ == '__main__':
    unittest.main()
