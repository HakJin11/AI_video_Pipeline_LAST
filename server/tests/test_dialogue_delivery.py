import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from app import follow_render as fr
from app.dialogue_finish import _speaker


class DialogueDelivery(unittest.TestCase):
    def test_speech_timing_describes_the_actual_first_word_after_edit(self):
        start={'line':'보드게임 재밌나?', 'camera':'locked', 'framing':'closeup'}
        one=fr.timed_custom_prompt("The actor leans toward the listener.",start)
        self.assertIn("lips together just before",one)
        self.assertIn("end of the first word",one)
        changed=fr.timed_custom_prompt(one,{**start,'line':'야 보드게임 뭐 이런 거 재밌나?'})
        self.assertNotIn("lips together just before",changed)
        self.assertIn("leans toward",changed)
        self.assertEqual(changed,fr.timed_custom_prompt(changed,{**start,'line':'야 보드게임 뭐 이런 거 재밌나?'}))
        self.assertNotIn('speech timing:',fr.timed_custom_prompt(changed,{'line':''}))

    def test_locked_camera_never_replaces_requested_body_motion(self):
        j={'cut':{'line':'안녕','people':1,'camera':'locked','motion':'lean'},
           'voice':'guide','clip_len':1.5,'dest':'raw','plate':'old-plate','speak_edit':True}
        with patch.object(fr,'_encode_cut') as encode,patch.object(fr._EDIT_CPU,'submit',side_effect=AssertionError):
            fr._encode_job(j,'file')
        encode.assert_called_once_with('raw',1.5,'file','guide',picture_head=1/24)
        self.assertEqual(fr._picture_head({**j,'cut':{'line':' '}}),fr._HEAD_SEC)

    def test_small_background_face_does_not_break_established_speaker(self):
        main=(270,62,124,171);tiny=(92,-2,45,60)
        self.assertIs(_speaker([tiny,main],(268,64,123,170)),main)
        self.assertIsNone(_speaker([main,(80,60,120,160)],main))
        self.assertIsNone(_speaker([main,tiny],(40,60,124,170)))
        self.assertIsNone(_speaker([main,tiny],None))

    def test_shared_closeup_does_not_trigger_vision_or_use_wrong_side(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); sheet=Image.new('RGB',(100,50),'blue')
            sheet.paste((200,50,10),(0,0,50,50));sheet.save(root/'bg.png')
            still=root/'mirrored-closeup.png';sheet.save(still)
            shared=root/'medium.png'
            fr._face_file(shared).write_text('{"x":0.85,"y":0.5}')
            def dest(p,cast,size):
                return still if p.get('mirror_actor') and size=='closeup' else root/('absent'+size)
            with (patch.object(fr,'MEDIA_DIR',root),patch.object(fr,'_SHARED_STILLS',root),
                  patch.object(fr,'_still_dest',side_effect=dest),patch.object(fr,'_who_key',return_value='person'),
                  patch.object(fr,'_shared_still',return_value=shared),patch.object(fr,'_still_side',side_effect=AssertionError)):
                plate=fr._locked_plate({},dict(framing='closeup',look='left'),{},dict(image_path='bg.png'),still)
            with Image.open(plate) as result:
                self.assertEqual(result.getpixel((50,25)),(0,0,255))
                self.assertGreater(result.getpixel((0,25))[0],100)

    def test_picture_continuity_respects_the_viewers_camera_place_and_eyeline(self):
        left=dict(cast_id=22,line='레드버튼에',look='left',background_id=2,framing='medium',camera='locked')
        right={**left,'line':'게임 진짜 많아'}
        self.assertTrue(fr._continues_picture(left,right))
        for field,val in [('look','right'),('camera','pan_left'),('cast_id',23),('framing','wide'),('background_id',3),('line','')]:
            self.assertFalse(fr._continues_picture(left,{**right,field:val}))
