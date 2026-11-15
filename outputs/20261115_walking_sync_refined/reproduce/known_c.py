import render_trial as r
import json
old=json.loads((r.R/'ouputd/20261114_자연연기_보드게임/준비.json').read_text(encoding='utf8'))['cuts'][5]
prompt=old['prompt'].split('\n\nscene:')[0]
prompt=prompt.replace('The actor lifts both shoulders in a shrug with palms turned up, then lets the shoulders settle.','While walking slowly left, he briefly turns one palm upward in a small conversational gesture.').replace('His shoulders drop back down as his expression remains weary.','His shoulders and hips sway naturally with short slow steps.')
prompt+='\nThe supplied voice is the exact timing reference; mouth shapes follow every syllable and relax at the end. Camera: a smooth leftward tracking shot at his slow walking speed, preserving the initial face size and three-quarter angle. The nearby bench shifts right, with coherent background parallax. Exactly one speaker in the same empty riverside park, same face and clothing, continuous take.'
r.render('C6','main','_v6',seed=old['seed'],source_override=r.D/'inputs/C_closer.png',prompt_override=prompt,use_default_negative=True)
