from pathlib import Path
import sys,json,copy,time,hashlib,shutil
D=Path(__file__).resolve().parent;R=D.parents[1];S=R/'outputs/20261115_같은동선_대화';sys.path.insert(0,str(R/'server'))
from app import follow_render as fr,comfy_client,db
import httpx
def put(p,v):p.write_text(json.dumps(v,ensure_ascii=False,indent=2),encoding='utf8',newline='\n')
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
refs={'B':R/'ouputd/20261115_자연연기_60fps_작업/입력/7.png','A':R/'ouputd/20261115_자연연기_60fps_작업/입력/45.png','C':R/'ouputd/20261114_고정구도_8컷_운영실험/가이드/6.png'}
clothes={'B':'plain black crew-neck T-shirt and dark trousers, no bag','A':'gray blazer, white collared shirt, dark trousers and her black shoulder bag','C':'blue-and-white striped open overshirt over a white T-shirt and dark trousers, no bag'}
def prepare(actor):
 layout=S/'inputs/B.png' if actor=='B' else D/'inputs/B.png'
 who='woman' if actor=='A' else 'man'
 prompt=(f'A photorealistic medium tracking-shot film still on the same riverside promenade as image 1, with ONLY the {who} from image 2. '
 'Frame from the top of the head down to just above the knees. The face is large and clearly readable, both eyes and the full mouth visible. '
 'The camera is in front and to the side of the walking direction, viewing the face at a gentle thirty-degree three-quarter angle, not a profile. '
 'The person is mid-stride walking diagonally toward screen left. The shoulders and hips follow the walking direction naturally. '
 'The face is angled slightly toward a close friend immediately beside the camera at screen left, not into the lens. '
 'Keep the person at screen center, head near the upper fifth, hips visible and room for the arms. '
 f'Preserve the exact identity, hairstyle and natural proportions of image 2; wear {clothes[actor]}. '
 'The same bench, riverside railing, willow trees, bridge and skyline from image 1 are visible behind the person, at a natural photographic perspective. '
 'Soft afternoon sunlight, realistic skin texture, consistent shadows and depth of field, relaxed conversational expression, natural walking arm swing. '
 'One person only, no text, no extra faces or limbs.')
 if actor!='B':prompt+=' Match image 1 exactly for camera angle, framing, subject size, head position, stride phase and background geometry; change only the actor and their clothes.'
 g=copy.deepcopy(fr._COMPOSE_TEMPLATE);g['41']['inputs']['image']=comfy_client.copy_to_comfy_input(layout);g['83']['inputs']['image']=comfy_client.copy_to_comfy_input(refs[actor])
 for enc in ('170:151','170:149'):g[enc]['inputs'].pop('image3',None)
 g['170:151']['inputs']['prompt']=prompt;g['170:149']['inputs']['prompt']='profile face, distant full body, extra people, duplicate, cut off head, deformed face, text, watermark'
 seed=819246620+ord(actor);g['170:169']['inputs']['seed']=seed;g['170:168']['inputs']['value']=True
 g['900']=dict(class_type='LoadImage',inputs=dict(image=comfy_client.copy_to_comfy_input(fr._wide_canvas())));g['901']=dict(class_type='FluxKontextImageScale',inputs=dict(image=['900',0]));g['170:156']['inputs']['pixels']=['901',0]
 t=time.monotonic();start=time.time();out=comfy_client.run_prompt_and_wait(g,timeout=600,poll_interval=2);dest=D/f'inputs/{actor}.png';comfy_client.save_output_to(out,dest,media_keys=['images','image'])
 rec=dict(actor=actor,prompt=prompt,seed=seed,start=start,seconds=round(time.monotonic()-t,2),sha256=sha(dest));put(D/f'evidence/still_{actor}.json',rec);print(actor,rec['seconds'],flush=True)
if __name__=='__main__':
 with db.get_conn() as c:assert not c.execute("SELECT 1 FROM follow_cuts WHERE status IN ('queued','rendering') LIMIT 1").fetchone()
 with httpx.Client(base_url=comfy_client.base_url(),trust_env=False,timeout=8) as cl:
  q=cl.get('/queue').raise_for_status().json();assert not q['queue_running'] and not q['queue_pending'],'main busy'
 with comfy_client.render_session(),comfy_client.gpu_turn('walking-readable-faces'):
  for actor in sys.argv[1:] or ['B','A','C']:prepare(actor)
