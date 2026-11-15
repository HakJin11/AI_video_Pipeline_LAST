from pathlib import Path
import sys,json,time
D=Path(__file__).resolve().parent;R=D.parents[1];sys.path.insert(0,str(R/'server'))
from app import comfy_client,db
import httpx
for n in ('inputs','raw','evidence','delivery'):(D/n).mkdir(exist_ok=True)
urls=[comfy_client.base_url()]+json.loads((R/'server/data/render_workers.json').read_text(encoding='utf8'))['comfyui'];rows=[]
for i,u in enumerate(urls):
 try:
  with httpx.Client(base_url=u,trust_env=False,timeout=8) as c:
   q=c.get('/queue').raise_for_status().json();device=c.get('/system_stats').raise_for_status().json()['devices'][0]['name'];rows.append(dict(worker=i,running=len(q['queue_running']),pending=len(q['queue_pending']),device=device))
 except Exception as e:rows.append(dict(worker=i,error=type(e).__name__))
with db.get_conn() as c:active=c.execute("SELECT count(*) FROM follow_cuts WHERE status IN ('queued','rendering')").fetchone()[0]
v=dict(start=time.time(),workers=rows,web_active=active);(D/'inspection_start.json').write_text(json.dumps(v,ensure_ascii=False,indent=2),encoding='utf8');print(v,flush=True)
