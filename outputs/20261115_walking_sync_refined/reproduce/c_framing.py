import render_trial as r
import json
good=json.loads((r.D/'evidence/C6_v6_render.json').read_text(encoding='utf8'))
r.render('C6','main','_v8',seed=good['seed'],source_override=r.D/'inputs/C_closer.png',prompt_override=good['prompt'],use_default_negative=True,end_target=r.D/'inputs/C_closer.png',end_strength=.3)
