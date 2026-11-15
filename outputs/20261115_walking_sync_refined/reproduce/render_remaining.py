import render_trial as r
import json,time
t=time.monotonic()
a1=r.render('A1','main','_v1',seed=21468734056644)
a45=r.render('A45','main','_v1',previous=a1,seed=21468734056644)
c6=r.render('C6','main','_v1',seed=987654320004)
b=json.loads((r.D/'evidence/B23_v2_render.json').read_text(encoding='utf8'));b['head']=0
b7=r.render('B7','main','_v1',previous=b,seed=6579301676547)
print('remaining wall',round(time.monotonic()-t,2),flush=True)
