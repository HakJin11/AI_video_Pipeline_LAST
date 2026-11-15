import render_trial as r
import json
good=json.loads((r.D/'evidence/A8stop_v4_render.json').read_text(encoding='utf8'))
r.render('A8stop','main','_v5',seed=good['seed'],source_override=r.D/'inputs/A_walk_end.png',stop_target=r.D/'inputs/A_walk_end.png',prompt_override=good['prompt'],use_default_negative=True)
