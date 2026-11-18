import json
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app import follow_direction as director
from app import follow_render as renderer


class DialogueDirectionTest(unittest.TestCase):
    def test_clap_pose_is_checked_before_caching_and_reused_for_same_source(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            src = root / "actor.png"
            src.write_bytes(b"test frame")
            cut = {"id":55, "position":7, "project_id":99}
            with (patch.object(renderer, "_SHARED_STILLS", root),
                  patch.object(renderer.comfy_client, "gpu_turn", return_value=nullcontext()),
                  patch.object(renderer, "_qwen_edit1", side_effect=lambda s, p, d, seed: d.write_bytes(b"posed")) as edit,
                  patch.object(director, "clap_pose_ok", side_effect=[False, True]) as check):
                result = renderer._clap_start(src, cut)
                self.assertEqual(result.read_bytes(), b"posed")
                self.assertEqual(renderer._clap_start(src, cut), result)
                self.assertEqual((edit.call_count,check.call_count), (2,2))
                self.assertEqual(set(root.glob("*.png")), {src,result})

    def test_readable_eyes_do_not_hide_a_face_leaving_the_picture(self):
        with tempfile.TemporaryDirectory() as folder:
            raw = Path(folder) / 'raw.mp4'
            raw.write_bytes(b'test')
            job = {'cut': {'id': 1, 'people': 1, 'look': 'right'}, 'dest': raw, 'clip_len': 1.3}
            with (patch.object(director, 'frames', return_value=['a', 'b', 'c']),
                  patch.object(director, '_vision', return_value={'gaze': ['away'] * 3, 'count': 1, 'end_look': 'right'}),
                  patch.object(director.subprocess, 'run', return_value=SimpleNamespace(stdout='{"face_exits":true}'))):
                self.assertIn('화면 밖', director.gaze_problem(job, .125))

    def test_retry_changes_the_cause_instead_of_only_changing_the_seed(self):
        for reason, line, eye_fix, guide in [('대화 상대의 반대쪽으로 고개를 돌림', '', True, .4),
                                             ('대화 상대의 반대쪽으로 고개를 돌림', '아 진짜', True, .15),
                                             ('대화 중 얼굴이 화면 밖으로 벗어남', '', False, .45),
                                             ('목소리가 나오는데 입이 움직이지 않음', '아 진짜', False, False)]:
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as folder:
                raw = Path(folder) / 'raw.mp4'
                raw.write_bytes(b'test')
                job = {'cut': {'id': 1, 'project_id': 1, 'position': 0, 'line': line}, 'project': {'id': 1},
                       'dest': raw, 'source_image': 'initial.png', 'directed': True, 'two_shot': False,
                       'pin_end': .15, 'seed': 1, 'stage': {}, 'prompt': 'A conversational shot.'}
                renders = []
                with (patch.object(renderer.comfy_client, 'is_background', return_value=True),
                      patch.object(renderer.comfy_client, 'trace'),
                      patch.object(renderer, 'run_ltx_batch', side_effect=lambda *a, **k: renders.append(job['pin_end'])),
                      patch.object(renderer, '_jumped', return_value=False),
                      patch.object(director, 'gaze_problem', side_effect=[reason, '']),
                      patch.object(renderer, '_dialogue_eyes', return_value=Path('corrected.png')) as eyes):
                    renderer.run_ltx_checked([job], False)
                self.assertEqual(renders, [.15, guide])
                self.assertEqual(eyes.called, eye_fix)
                if eye_fix:
                    self.assertEqual(job['source_image'], Path('corrected.png'))
                elif '화면 밖' in reason:
                    self.assertIn('face fully inside', job['prompt'])
                else:
                    self.assertIn('lips separate for the vowels', job['prompt'])
                    self.assertNotIn(line, job['prompt'])  # keep the spoken words in the audio guide
                self.assertNotIn('quality_error', job)

    def test_static_mouth_requires_readable_unchanging_lips_before_rejection(self):
        with tempfile.TemporaryDirectory() as folder:
            raw = Path(folder) / 'raw.mp4'
            raw.write_bytes(b'test')
            job = {'cut': {'id': 1, 'people': 1, 'look': 'left', 'line': '말하는 중'},
                   'dest': raw, 'clip_len': 1.3, 'voice': 'voice.wav'}
            for articulation, readable, reject in [(False, True, True), (True, True, False), (False, False, False), (None, True, False)]:
                with (self.subTest(articulation=articulation, readable=readable),
                      patch.object(director, 'frames', return_value=['a', 'b', 'c']),
                      patch.object(director.comfy_client, 'trace'),
                      patch.object(director.subprocess, 'run', return_value=SimpleNamespace(stdout='{"speech_images":["x","y","z"]}')),
                      patch.object(director, '_vision', return_value={'gaze': ['away']*3, 'count': 1}),
                      patch.object(director, '_mouth_changes', return_value={'articulation': articulation, 'readable': readable})):
                    self.assertEqual('입이 움직이지' in director.gaze_problem(job, .125), reject)

    def test_voiced_window_catches_closed_word_even_if_the_rest_of_the_line_moves(self):
        verdict = {'gaze': ['away'] * 3, 'count': 1}
        crops = ('{"speech_windows":[{"images":["a","b","c","d","e"],"start_sec":0},'
                 '{"images":["f","g","h","i","j"],"start_sec":0.5}],"speech_images":["all"]}')
        with tempfile.TemporaryDirectory() as folder:
            raw = Path(folder) / 'raw.mp4'
            raw.touch()
            job = {'cut': {'id': 1, 'people': 1, 'line': '아 진짜'}, 'dest': raw, 'clip_len': 1.33, 'voice': 'track.wav'}
            for states, reject in [(['closed'] * 5, True),
                                   (['narrow'] + ['closed'] * 4, True),
                                   (['open'] * 5, False),
                                   (['closed'] * 3 + ['open'] * 2, False),
                                   (['closed'] * 4 + ['unclear'], False)]:
                whole_line = {'articulation': True, 'readable': True}
                with (self.subTest(states=states),
                      patch.object(director, 'frames', return_value=['a', 'b', 'c']),
                      patch.object(director, '_vision', return_value=verdict),
                      patch.object(director.comfy_client, 'trace'),
                      patch.object(director.subprocess, 'run', return_value=SimpleNamespace(stdout=crops)),
                      patch.object(director, '_mouth_changes',
                                   side_effect=[{'shapes': ['open'] * 5}, {'shapes': states}, whole_line])):
                    self.assertEqual('입이 움직이지' in director.gaze_problem(job, .125), reject)

    def test_brief_opening_during_korean_vowels_is_rejected_before_gpu(self):
        with tempfile.TemporaryDirectory() as folder:
            raw = Path(folder) / 'c.mp4'
            raw.touch()
            job = {'cut': {'id': 6, 'line': '여자랑 와야 되는데'}, 'dest': raw,
                   'voice': 'guide.wav', 'clip_len': 1.375}
            with (patch.object(director, '_single_geometry', return_value={'sealed_in_both_halves': True}),
                  patch.object(director, '_vision') as vision, patch.object(director, 'frames') as frames):
                self.assertIn('입이 움직이지', director.gaze_problem(job, .125))
                vision.assert_not_called()
                frames.assert_not_called()
        self.assertFalse(director._mostly_sealed_speech({'sealed_in_both_halves': True}, '음음'))
        self.assertFalse(director._mostly_sealed_speech({}, '여자랑 와야 되는데'))

    def test_cache_hit_never_runs_a_visual_or_mouth_check(self):
        row = {'path': 'first_take.mp4', 'clip_sec': 1.38}
        with (patch.object(renderer.db, 'get_clip_cache', return_value=row),
              patch.object(renderer.render_workers, 'complete_mp4', return_value=True),
              patch.object(director, '_single_geometry') as measure,
              patch.object(renderer, '_left_the_still') as compare):
            self.assertEqual(renderer.cached_clip_for_job('key', {'directed': True}), row)
            measure.assert_not_called()
            compare.assert_not_called()

    def test_existing_checked_clip_is_reused_without_another_render(self):
        old = {'path': 'saved-before-change.mp4', 'clip_sec': 1.38}
        with (patch.object(renderer, 'cached_clip', side_effect=[None, old]) as lookup,
              patch.object(renderer, 'clip_cache_key', return_value='previous-key') as key,
              patch.object(director, 'gaze_problem') as gaze):
            job = {'directed': True}
            self.assertEqual(renderer.cached_clip_for_job('new-key', job), old)
            self.assertEqual([c.args[0] for c in lookup.call_args_list], ['new-key', 'previous-key'])
            key.assert_called_once_with(job, legacy_checked=True)
            gaze.assert_not_called()

    def test_closed_mouth_requires_corroboration_across_the_voiced_line(self):
        with tempfile.TemporaryDirectory() as folder:
            raw = Path(folder) / 'cut.mp4'
            raw.touch()
            job = {'cut': {'id': 1, 'people': 1, 'line': '여자랑 와야 되는데'}, 'dest': raw,
                   'clip_len': 1.375, 'voice': 'voice.wav'}
            for p90, closed, reject in [(.029, 5, True), (.12, 5, False), (.029, 2, False)]:
                stats = dict(lip_gap_p90=p90, lip_gap_median=.013, utterance_images=['img'] * 7,
                             speech_windows=[dict(start_sec=.08, images=['img'] * 5)])
                with (self.subTest(p90=p90, closed=closed),
                      patch.object(director, 'frames', return_value=['a', 'b', 'c']),
                      patch.object(director, '_vision', return_value={'gaze': ['away'] * 3, 'count': 1}),
                      patch.object(director.comfy_client, 'trace'),
                      patch.object(director.subprocess, 'run', return_value=SimpleNamespace(stdout=json.dumps(stats))),
                      patch.object(director, '_mouth_changes', side_effect=[
                          {'shapes': ['closed', 'narrow', 'open', 'narrow', 'closed']},
                          {'shapes': ['closed'] * closed + ['open'] * (7 - closed)}])):
                    self.assertEqual('입이 움직이지' in director.gaze_problem(job, 0), reject)

    def test_failed_speech_measurement_is_not_an_approved_cut(self):
        with tempfile.TemporaryDirectory() as folder:
            raw = Path(folder) / 'raw.mp4'
            raw.touch()
            job = {'cut': {'id': 1, 'line': '한 번만'}, 'dest': raw, 'clip_len': .8, 'voice': 'track.wav'}
            with (patch.object(director, 'frames', return_value=['a', 'b', 'c']),
                  patch.object(director, '_vision', return_value={'gaze': ['away'] * 3}),
                  patch.object(director.subprocess, 'run', side_effect=OSError('worker unavailable')),
                  self.assertRaisesRegex(ValueError, '입 움직임 검사')):
                director.gaze_problem(job, .125)

    def test_native_eye_detail_can_resolve_a_full_frame_false_lens_verdict(self):
        job = {'cut': {'id': 1, 'people': 1, 'look': 'right'}, 'dest': Path('raw.mp4'), 'clip_len': 1.3}
        full = {'gaze': ['lens']*3, 'count': 1, 'broken': False, 'end_look': 'unclear'}
        with (patch.object(director, 'frames', return_value=['a','b','c']),
              patch.object(director, '_single_eye_crops', return_value=['face1','face2','face3']),
              patch.object(director.comfy_client, 'trace'),
              patch.object(director, '_vision', side_effect=[full, {'gaze':['right']*3}]) as vision):
            self.assertEqual(director.gaze_problem(job, .1), '')
            self.assertTrue(job['clear_eyeline'])
            self.assertEqual(vision.call_args.args[1], ['face1','face2','face3'])

    def test_eye_crop_does_not_clear_lens_uncertainty_or_wrong_direction(self):
        job = {'cut': {'id': 1, 'people': 1, 'look': 'right'}, 'dest': Path('raw.mp4'), 'clip_len': 1.3}
        for eyes in [['lens']*3, ['unclear']*3, ['left']*3, ['right','right','lens']]:
            with (self.subTest(eyes=eyes), patch.object(director, 'frames', return_value=['a','b','c']),
                  patch.object(director, '_single_eye_crops', return_value=['x','y','z']),
                  patch.object(director, '_eye_sheet_gaze', return_value=['unclear'] * 3),
                  patch.object(director.comfy_client, 'trace'),
                  patch.object(director, '_vision', side_effect=[{'gaze':['lens']*3, 'count':1}, {'gaze':eyes}])):
                self.assertIn('카메라', director.gaze_problem(job, .1))

    def test_blink_can_be_reexamined_but_requires_two_matching_gazes_including_the_last(self):
        for reading, ok in [(['right','unclear','right'], True), (['right','unclear','unclear'], False),
                            (['right','lens','right'], False)]:
            job = {"cut":{"id":1, "people":1, "look":"right"}, "dest":Path("raw.mp4"), "clip_len":1.}
            with (patch.object(director, "frames", return_value=["a","b","c"]),
                  patch.object(director, "_single_eye_crops", return_value=["x","y","z"]),
                  patch.object(director, "_vision", side_effect=[{"gaze":["lens"]*3,"count":1}, {"gaze":["unclear"]*3}]),
                  patch.object(director, "_eye_sheet_gaze", return_value=reading),
                  patch.object(director.comfy_client, "trace")):
                self.assertEqual(director.gaze_problem(job, .1) == "", ok)

    def test_crops_never_override_extra_actor_or_corruption(self):
        job = {'cut': {'id': 1, 'people': 1, 'look': 'right'}, 'dest': Path('raw.mp4'), 'clip_len': 1.3}
        for extra in [{'count':2}, {'count':1,'broken':True}]:
            with (self.subTest(extra=extra), patch.object(director, 'frames', return_value=['a','b','c']),
                  patch.object(director, '_single_eye_crops') as crops,
                  patch.object(director.comfy_client, 'trace'),
                  patch.object(director, '_vision', return_value={'gaze':['lens']*3, **extra})):
                self.assertTrue(director.gaze_problem(job, .1))
                crops.assert_not_called()

    def test_definite_non_single_does_not_spend_another_mouth_inference(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "raw.mp4"
            path.touch()
            job = {"cut": {"id": 1, "people": 1, "look": "left", "line": "레드버튼에"},
                   "voice": "guide.wav", "dest": path, "clip_len": 1.4}
            with (patch.object(director, "frames", return_value=["a","b","c"]),
                  patch.object(director, "_single_geometry", return_value={"speech_windows":[{"images":["mouth"]}]}),
                  patch.object(director, "_vision", return_value={"gaze":["away"]*3,"count":2}),
                  patch.object(director.comfy_client, "trace"), patch.object(director, "_mouth_changes") as recheck):
                self.assertEqual(director.gaze_problem(job, .125), "한 명을 찍는 구도에 다른 배우가 들어옴")
                recheck.assert_not_called()

    def test_directed_acting_has_one_choreography_and_respects_silence(self):
        project = {"id": 1, "template_id": 5, "use_still": 1}
        cut = {"id": 1, "start_sec": 0, "end_sec": 1.2, "cast_id": 1, "people": 1,
               "framing": "closeup", "look": "left", "motion": "lean", "line": "빨리빨리",
               "action": "bursts out laughing, shoulders shake, then tips the head back"}
        notes = "A half-smile carries the thought. One eyebrow lifts. The gaze rests to the left."
        with (patch.object(renderer, "_end_guide", return_value=.3),
              patch.object(renderer, "_new_place", return_value=True),
              patch.object(renderer, "tone_style", return_value={}),
              patch.object(director, "performance", return_value=notes)):
            parts = renderer.cut_prompt_parts(project, cut, {}, {}, generate=True, sequence=[], roles={})
            prompt = renderer.join_prompt(parts)
            self.assertEqual(prompt.count(notes), 1)
            self.assertNotIn("1.20-second", prompt)  # the voice has not been fitted in this preview
            fitted = renderer.join_prompt(renderer.cut_prompt_parts(
                project, cut, {}, {}, generate=True, sequence=[], roles={}, fitted_seconds=1.705))
            self.assertIn("1.71-second", fitted)
            self.assertEqual(fitted.count(renderer._SPEECH_END_CUE), 1)
            self.assertNotIn("1.20-second", fitted)
            self.assertNotIn("shoulders shake", prompt)
            self.assertNotIn("head tips back", renderer._talking_laugh(cut["action"]))
            silent = renderer.join_prompt(renderer.cut_prompt_parts(
                project, {**cut, "line": ""}, {}, {}, generate=True, sequence=[], roles={}))
            self.assertIn("silent reaction", silent)
            self.assertIn("1.20-second", silent)
            self.assertNotIn(renderer._SPEECH_END_CUE, silent)
            self.assertIn(renderer._REACTION_CUE, silent)

    def test_closeup_on_a_chosen_place_describes_only_the_first_frame(self):
        place = "An eye-level location photograph of river and bridge. a grassy lawn, a picnic mat with cans"
        base = {"id": 1, "template_id": 5, "use_still": 1}
        cut = dict(id=1, position=0, start_sec=0, end_sec=1.3, line="보드게임 재밌나?", look="right",
                   framing="closeup", people=1, background_id=407, setting=place)
        cases = [(base, cut, True), (base, {**cut, "framing": "medium"}, True), (base, {**cut, "framing": "wide"}, False),
                 (base, {**cut, "background_id": None}, False),
                 ({**base, "match_reference": 1}, cut, False), ({**base, "use_still": 0}, cut, False),
                 (base, {**cut, "people": 2, "cast_id2": 9}, False)]
        for project, c, closeup in cases:
            with (self.subTest(framing=c["framing"], bg=c["background_id"], project=project, people=c["people"]),
                  patch.object(renderer, "_end_guide", return_value=.15),
                  patch.object(renderer, "_new_place", return_value=False),
                  patch.object(director, "performance", return_value="")):
                scene = next(p["text"] for p in renderer.cut_prompt_parts(project, c, {}, {}, sequence=[], roles={})
                             if p["key"] == "scene")
                if closeup:
                    self.assertTrue(scene.startswith(renderer._CLOSEUP_SCENE))
                    self.assertNotIn("picnic mat", scene)
                    self.assertNotIn("Keep the location in the first frame", scene)
                else:
                    self.assertFalse(scene.startswith(renderer._CLOSEUP_SCENE))
                    self.assertIn("Keep the location in the first frame.", scene)
                    if project.get("use_still", 1):
                        self.assertIn("picnic mat", scene)
                self.assertIn("Ambient color reflects subtly", scene)

    def test_spoken_cut_prompts_keep_eyeline_and_remove_conflicting_acting_on_first_take(self):
        project={"id":1,"template_id":5}
        for framing in ("wide","medium","closeup"):
            for side in ("left","right"):
                for directed in (False,True):
                    cut=dict(id=1,position=0,start_sec=0,end_sec=.8,line="마지막 말",look=side,
                             framing=framing,people=1,action="speaks with a tense jaw")
                    notes="The speaker holds lifted eyebrows and a tense jaw. The shoulders rise."
                    with (self.subTest(framing=framing,side=side,directed=directed),
                          patch.object(renderer,"_end_guide",return_value=.15),
                          patch.object(renderer,"_new_place",return_value=False),
                          patch.object(director,"performance",return_value=notes if directed else "")):
                        prompt=renderer.join_prompt(renderer.cut_prompt_parts(project,cut,{},{},sequence=[],roles={},
                                                                              fitted_seconds=1.5))
                        self.assertIn("1.50-second",prompt)
                        self.assertIn(side,prompt)
                        self.assertNotIn("tense jaw",prompt)
                        self.assertEqual(prompt.count(renderer._SPEECH_END_CUE),1)
                        self.assertNotIn(cut["line"],prompt)
        custom="Camera moves left. The speaker raises one hand."
        shown=renderer.timed_custom_prompt(custom,cut)
        self.assertIn(custom,shown)
        self.assertEqual(shown,renderer.timed_custom_prompt(shown,cut))
        silent=renderer.timed_custom_prompt(shown,{"line":" "})
        self.assertNotIn(renderer._SPEECH_END_CUE,silent)
        self.assertIn(renderer._REACTION_CUE,silent)

    def test_each_camera_choice_wins_over_stale_camera_choreography(self):
        typed="The actor shrugs. The camera suddenly zooms in. The eyes look off-camera left.\ncamera: whip-pan right"
        for camera in renderer.CAMERAS:
            for framing in renderer.FRAMINGS:
                cut={"camera":camera,"framing":framing,"line":"안녕"}
                p=renderer.timed_custom_prompt(typed,cut)
                self.assertEqual(p,renderer.timed_custom_prompt(p,cut))
                self.assertEqual(p.count("camera:"),1)
                shot = renderer._steady_camera(cut)["camera"]  # a one-person pan is shot handheld
                self.assertEqual(shot, "handheld" if camera in renderer._SLIDING_PANS else camera)
                self.assertIn(renderer._DIALOGUE_CAMERA[shot],p)
                self.assertIn("shrugs",p); self.assertIn("eyes look off-camera left",p)
                self.assertNotIn("suddenly zooms",p);self.assertNotIn("whip-pan",p)

    def test_single_must_finish_toward_its_conversation_partner(self):
        job = {"cut": {"id": 1, "people": 1, "look": "left"}, "dest": Path("raw.mp4"), "clip_len": 1.4}
        with (patch.object(director, "frames", return_value=["a", "b", "c"]),
              patch.object(director.comfy_client, "trace"),
              patch.object(director, "_vision", return_value={"gaze": ["away"] * 3, "count": 1,
                                                            "end_look": "right"})):
            self.assertIn("반대쪽", director.gaze_problem(job, .1))

    def test_pinned_turn_releases_to_the_selected_side_only_for_the_head(self):
        project={"id":1,"template_id":5,"use_still":1}
        cut={"id":1,"start_sec":0,"end_sec":1.4,"cast_id":1,"people":1,"framing":"closeup",
             "look":"left","look_pinned":1,"motion":"turn","line":"게임 진짜 많아","action":"smiles"}
        notes="Her shoulders return to a neutral position. The head settles back into a neutral position while maintaining the same off-camera eyeline."
        with (patch.object(renderer,"_end_guide",return_value=.3),patch.object(renderer,"_new_place",return_value=True),
              patch.object(renderer,"tone_style",return_value={}),patch.object(director,"performance",return_value=notes)):
            for side in ("left","right"):
                pieces=renderer.cut_prompt_parts(project,{**cut,"look":side},{},{},generate=True,sequence=[],roles={})
                action=next(x["text"] for x in pieces if x["key"]=="performance")
                self.assertIn("Her shoulders return to a neutral position.",action)
                self.assertIn(f"The head settles back into its starting angle toward screen-{side}",action)

    def test_preview_and_render_agree_without_running_ollama_on_every_poll(self):
        cut = {"position": 0, "cast_id": 7, "start_sec": 0, "end_sec": 1.4,
               "ref_thumb_path": "ref.jpg", "line": "빨리빨리", "look": "right", "action": "beckons"}
        reply = {"position": 1, "cast_id": 8, "line": "아 진짜"}
        roles = {7: {"label": "A"}, 8: {"label": "B"}}
        args = (cut, [cut, reply], roles, [{"key": "camera", "text": "locked"}])
        notes = {"pickup": "Her brows lift.", "delivery": "One hand beckons.", "release": "Her hand settles."}
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "ref.jpg").write_bytes(b"test reference")
            with (patch.object(director, "MEDIA_DIR", root), patch.object(director, "DATA_DIR", root),
                  patch.object(director.comfy_client, "gpu_turn", return_value=nullcontext()),
                  patch.object(director, "_vision", side_effect=[{**notes, "delivery": "She bursts out laughing."},
                                                                notes]) as model):
                self.assertEqual(director.performance(*args, False), "")
                self.assertEqual(model.call_count, 0)
                actual = director.performance(*args, True)
                self.assertIn("One hand beckons.", actual)
                self.assertEqual(model.call_count, 2)
                self.assertIn("아 진짜", model.call_args.args[0])
                self.assertEqual(director.performance(*args, False), actual)
                clap = renderer._DIRECTED_GESTURES["clap"]
                anchored = director.performance(*args, False, gesture=clap, body=renderer.MOTIONS["lean"][0])
                self.assertIn("single clap", anchored)
                self.assertIn("inclines a few degrees", anchored)
                self.assertNotIn("beckons", anchored)
                self.assertEqual(anchored, director.performance(*args, True, gesture=clap, body=renderer.MOTIONS["lean"][0]))
                reply["line"] = "잠깐만"
                self.assertEqual(director.performance(*args, False), "")
                self.assertEqual(model.call_count, 2)

    def test_sustained_lens_contact_and_wrong_speaker(self):
        job = {"cut": {"id": 1, "cast_id2": 8, "people": 2, "look": "right", "line": "빨리빨리"},
               "dest": Path("raw.mp4"), "clip_len": 1.4}
        for gaze, mouth, count, valid in [
            (["away", "unclear", "away"], "left", 2, True),
            (["lens", "away", "lens"], "left", 2, False),
            (["away", "away", "lens"], "left", 2, False),
            (["away"] * 3, "right", 2, False),
            (["away"] * 3, "left", 1, False),
        ]:
            with (self.subTest(gaze=gaze, mouth=mouth, count=count),
                  patch.object(director, "frames", return_value=["start", "middle", "end"]),
                  patch.object(director.comfy_client, "trace"),
                  patch.object(director, "_vision", return_value={"gaze": gaze, "active_mouth": mouth, "count": count})):
                self.assertEqual(director.gaze_problem(job, .1) == "", valid)

    def test_locked_master_rejects_an_unrequested_push_in(self):
        cut = {"id": 1, "people": 2, "cast_id2": 8, "look": "right", "line": "빨리빨리",
               "framing": "wide", "camera": "locked"}
        job = {"cut": cut, "two_shot": True, "dest": Path("raw.mp4"), "voice": Path("voice.wav"), "clip_len": 1.4}
        verdict = {"gaze": ["away"] * 3, "active_mouth": "unclear", "count": 2}
        with (patch.object(director, "frames", return_value=["a", "b", "c"]),
              patch.object(director.comfy_client, "trace"), patch.object(director, "_vision", return_value=verdict),
              patch.object(director.subprocess, "run") as worker):
            worker.return_value.stdout = '{"speaker":"left","push_in":2.1}'
            self.assertIn("카메라", director.gaze_problem(job, .1))
            cut["camera"] = "push_in"
            self.assertEqual(director.gaze_problem(job, .1), "")
