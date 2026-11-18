import array
import hashlib
import math
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from app import follow_render as fr


class FollowAudioTest(unittest.TestCase):
    def test_loudness_is_identical_under_korean_and_ascii_paths(self):
        with tempfile.TemporaryDirectory() as folder:
            original=Path(folder)/"voice.wav"; korean=Path(folder)/"시도_탈락_대사.wav"
            rate=24000; samples=array.array("h",(round(7000*math.sin(2*math.pi*220*i/rate)) for i in range(rate)))
            with wave.open(str(original),"wb") as f:
                f.setparams((1,2,rate,0,"NONE",""));f.writeframes(samples.tobytes())
            korean.write_bytes(original.read_bytes())
            ref=fr._clip_gain(original,0,1)
            self.assertIsNotNone(ref)
            self.assertEqual(fr._clip_gain(korean,0,1),ref)

    def test_edge_trim_keeps_phrase_pause_and_quiet_consonants(self):
        # Two voiced phrases, with soft consonants at each outside edge. The old
        # repeated silence filter removed this intentional 400 ms thinking pause.
        rate = 24000
        samples = array.array("h")
        for seconds, amplitude in [(0.35, 0), (0.08, 90), (0.3, 12000),
                                   (0.4, 0), (0.3, 12000), (0.08, 90), (0.35, 0)]:
            samples.extend(round(amplitude * math.sin(2 * math.pi * 700 * i / rate))
                           for i in range(round(seconds * rate)))
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "phrases.wav"
            with wave.open(str(source), "wb") as wav:
                wav.setparams((1, 2, rate, 0, "NONE", ""))
                wav.writeframes(samples.tobytes())
            original = hashlib.sha256(source.read_bytes()).digest()
            result = fr._tighten(source)
            with wave.open(str(result), "rb") as wav:
                self.assertEqual((wav.getnchannels(), wav.getsampwidth(), wav.getframerate()), (1, 2, rate))
                output = array.array("h", wav.readframes(wav.getnframes()))
            # Edge trimming must retain every interior PCM sample, including the
            # pause and the quiet onset/release; only outside zeros can disappear.
            nonzero = [i for i, value in enumerate(samples) if value]
            offset = (next(i for i, value in enumerate(samples) if abs(value) > 500)
                      - next(i for i, value in enumerate(output) if abs(value) > 500))
            start, end = nonzero[0] - offset, nonzero[-1] + 1 - offset
            self.assertGreaterEqual(start, 0)
            self.assertLessEqual(end, len(output))
            expected = samples[nonzero[0]:nonzero[-1] + 1]
            self.assertLessEqual(max(abs(a - b) for a, b in zip(expected, output[start:end])), 1)
            self.assertLess(len(output), len(samples) - rate * .2)
            self.assertEqual(hashlib.sha256(source.read_bytes()).digest(), original)

    def test_long_sentence_extends_cut_instead_of_rushing_or_truncating(self):
        for duration, target in [(0.7, 0.6), (1.8, 1.0), (3.2, 1.5), (0.7, 2.0)]:
            with self.subTest(duration=duration, target=target):
                factor, length = fr._fit_voice(duration, target)
                self.assertGreaterEqual(factor, 1)
                self.assertLessEqual(factor, 1.08)
                self.assertGreaterEqual(length, target)
                self.assertGreaterEqual(length - fr._LEAD_SEC - duration / factor, .10 - 1e-8)
        self.assertEqual(fr._fit_voice(.7, 2)[0], 1)

    def test_quiet_final_sound_after_a_pause_survives_fitting_encoding_and_assembly(self):
        import subprocess
        import struct
        rate = 24000
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            take = root / "line.wav"
            # Last sound well below the original edge detector (-70 dBFS), after a long pause.
            samples = array.array("h")
            for seconds, amplitude, hz in [(.2,0,0),(.28,14000,220),(.35,0,0),(.21,13,1700)]:
                samples.extend(round(amplitude*math.sin(2*math.pi*hz*i/rate)) for i in range(round(seconds*rate)))
            with wave.open(str(take),"wb") as f:
                f.setparams((1,2,rate,0,"NONE","")); f.writeframes(samples.tobytes())
            with patch.object(fr,"FOLLOW_DIR",root), patch.object(fr,"MEDIA_DIR",root):
                trimmed = fr._tighten(take)
                with wave.open(str(trimmed),"rb") as f:
                    self.assertEqual(f.readframes(f.getnframes())[-2048:], samples.tobytes()[-2048:])
                track, length, render = fr.fitted_speech(take, "", .48, 0)
                self.assertAlmostEqual(length*24,round(length*24))
                with wave.open(str(track),"rb") as f:
                    pcm = array.array("h", f.readframes(f.getnframes()))
                last = max(i for i,x in enumerate(pcm) if x)
                start = round((fr._HEAD_SEC + fr._AUDIO_ADVANCE)*rate)
                self.assertGreater(last-start, .68*rate)
                self.assertGreaterEqual(length - (last-start+1)/rate, fr._TAIL_SEC)
                raw=root/'raw.mp4'; clip=root/'spoken.mp4'
                fr._ff(["-f","lavfi","-i","color=white:s=160x90:r=24","-t",str(render+.2),"-c:v","libx264",str(raw)])
                fr._encode_cut(raw,length,clip,track)
                self.assertAlmostEqual(fr._picture_len(clip),length)
                short=root/'short.mp4'
                fr._ff(["-i",str(raw),"-t","0.25","-c:v","libx264",str(short)])
                with self.assertRaisesRegex(ValueError,"편집점"):
                    fr._encode_cut(short,length,root/'bad.mp4',track)
                self.assertFalse((root/'bad.mp4').exists())
                cuts=[dict(clip_path=clip.name,start_sec=0,end_sec=.48)]*2
                final,_=fr.assemble(dict(id=1,ref_video_path=raw.name),cuts)
                self.assertAlmostEqual(fr._picture_len(root/final),2*length)
                def decode(p):
                    data=subprocess.check_output([fr.FFMPEG_PATH,"-v","error","-i",str(p),"-ac","1","-ar",str(rate),
                                                  "-f","f32le","-"])
                    return [v[0] for v in struct.iter_unpack("<f",data)]
                # End consonant still audible on each side's own timeline in the actual joined MP4.
                signal=decode(root/final)
                for offset in [0,round(length*rate)]:
                    end=offset+last-start
                    self.assertGreater(max(map(abs,signal[end-1800:end-200])),.00008)
                    self.assertLess(max(map(abs,signal[end+1000:offset+round(length*rate)-200])),.00005)
