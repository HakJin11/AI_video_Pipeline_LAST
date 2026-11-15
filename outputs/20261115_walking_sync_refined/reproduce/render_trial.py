from pathlib import Path
import sys,json,time,hashlib,wave,subprocess,concurrent.futures
D=Path(__file__).resolve().parent;R=D.parents[1];sys.path.insert(0,str(R/'server'))
from app import comfy_client,scene_render,render_workers,db,follow_render as fr
import httpx
BASE=R/'server/media/follow/1677/final_native24.mp4';lengths=[31,33,39,31,34,33,28,22];starts=[sum(lengths[:i]) for i in range(8)]
groups={'A1':('A',[1]),'B23':('B',[2,3]),'A45':('A',[4,5]),'C6':('C',[6]),'B7':('B',[7]),'A8stop':('A',[8])}
urls={'main':comfy_client.base_url(),'helper':json.loads((R/'server/data/render_workers.json').read_text(encoding='utf8'))['comfyui'][0]}
def put(p,v):p.write_text(json.dumps(v,ensure_ascii=False,indent=2),encoding='utf8',newline='\n')
def ff(args):subprocess.run(['ffmpeg','-v','error','-y',*map(str,args)],check=True)
def wav(p,data):
 with wave.open(str(p),'wb') as f:f.setparams((1,2,24000,0,'NONE',''));f.writeframes(data)
def pcm():return subprocess.check_output(['ffmpeg','-v','error','-i',str(BASE),'-vn','-ac','1','-ar','24000','-f','s16le','-'])
def render(label,device='main',tag='',previous=None,seed=486112440,stop_target=None,prompt_override=None,guide_gain=1.0,end_target=None,guide_tempo=1.0,source_override=None,use_default_negative=False,end_strength=.7):
 actor,cuts=groups[label];name=label+tag;N=sum(lengths[n-1] for n in cuts);tail=48 if label=='A8stop' else 0;audio=pcm();spoken=b''.join(audio[starts[n-1]*2000:(starts[n-1]+lengths[n-1])*2000] for n in cuts)
 contexts=[];head=4;prefix=b'\0'*8000;source=source_override or D/f'inputs/{actor}.png'
 if previous:
  end=previous['head']+previous['visible_frames']-1;folder=D/f'inputs/context_{name}';folder.mkdir(exist_ok=True)
  ff(['-i',D/f"raw/{previous['label']}.mp4",'-vf',f'select=between(n\\,{end-8}\\,{end})','-fps_mode','passthrough',folder/'frame_%02d.png']);contexts=sorted(folder.glob('frame_*.png'));assert len(contexts)==9
  source=contexts[0];head=9;prefix=b''.join(audio[starts[n-1]*2000:(starts[n-1]+lengths[n-1])*2000] for n in previous['cuts'])[-18000:]
 conditioned=spoken
 if guide_tempo!=1:
  original_voice=D/f'inputs/{name}_tempo_source.wav';wav(original_voice,spoken)
  conditioned=subprocess.check_output(['ffmpeg','-v','error','-i',str(original_voice),'-af',f'atempo={guide_tempo}','-ar','24000','-ac','1','-f','s16le','-'])
 duration=fr._render_len(head/24+len(conditioned)/48000+tail/24+1/3);guide=D/f'inputs/{name}.wav';data=prefix+conditioned
 if guide_gain!=1:
  import array
  samples=array.array('h',data);peak=max(abs(v) for v in samples);guide_gain=min(guide_gain,32000/max(1,peak));data=array.array('h',(round(v*guide_gain) for v in samples)).tobytes()
 wav(guide,data+b'\0'*max(0,round(duration*24000)*2-len(data)))
 who='woman' if actor=='A' else 'man';subj='She' if actor=='A' else 'He';obj='her' if actor=='A' else 'him'
 prompt=(f'Medium tracking shot. The {who} in the image talks expressively with accurate lip movements synchronized to the supplied voice. '
 f'{subj} keeps the face angled gently toward screen left with both eyes and mouth clearly visible while walking slowly left. '
 f'The camera follows {obj} at the same relaxed walking speed, keeping the same framing and subject size. '
 'Short even strides, gentle natural shoulder sway and arm swing. The path, bench and trees move slowly right behind the actor with coherent parallax. '
 'Exactly one person throughout, empty park edges. Same face, clothes and lighting, one continuous take.')
 if tail:prompt+=(f' After finishing the short spoken phrase, {subj.lower()} gradually slows over one final step and settles into standing, with natural breathing and slight posture adjustments. The tracking camera decelerates together and remains stationary for the last second. The lips rest after speech.')
 if prompt_override:prompt=prompt_override
 with db.get_conn() as c:assert not c.execute("SELECT 1 FROM follow_cuts WHERE status IN ('queued','rendering') LIMIT 1").fetchone()
 with comfy_client.render_session(),httpx.Client(base_url=urls[device],trust_env=False,timeout=15) as cl:
  q=cl.get('/queue').raise_for_status().json();assert not q['queue_running'] and not q['queue_pending'],f'{device} busy'
  worker=render_workers.Worker(cl);worker.ltx_profile=worker.supports_ltx_profile() if device=='helper' else False
  uploads=[worker.upload(p) for p in contexts];target=worker.upload(stop_target) if stop_target else None;endimage=worker.upload(end_target) if end_target else None;original=worker.run
  def graph_run(graph,timeout):
   if not use_default_negative:graph['340:314']['inputs']['text']='extra person, foreground head, crowd, full profile, closed mouth during speech, rubber mouth, frozen torso, stiff mannequin, sprinting, skating, camera cut, reversed walking direction, camera orbit, abrupt zoom, text, watermark'
   if contexts:
    ref=None
    for i,namei in enumerate(uploads):
     key=f'ctx_image_{i}';graph[key]=dict(class_type='LoadImage',inputs=dict(image=namei))
     if ref is None:ref=[key,0]
     else:
      kb=f'ctx_batch_{i}';graph[kb]=dict(class_type='ImageBatch',inputs=dict(image1=ref,image2=[key,0]));ref=[kb,0]
    graph['340:297#0']['inputs']['input']=ref;graph['340:325#0']['inputs']['strength']=1.0
   if target:
    graph['stop_target_image']=dict(class_type='LoadImage',inputs=dict(image=target))
    graph['stop_at_49']=dict(class_type='LTXVAddGuide',inputs=dict(positive=['340:307#0',0],negative=['340:307#0',1],vae=['340:317',2],latent=['340:325#0',0],image=['stop_target_image',0],frame_idx=49,strength=1.0))
    scene_render._pin_end_frame(graph,'#0',strength=1.0);graph['900#0']['inputs'].update(positive=['stop_at_49',0],negative=['stop_at_49',1],latent=['stop_at_49',2],image=['stop_target_image',0])
   elif endimage:
    graph['walking_end']=dict(class_type='LoadImage',inputs=dict(image=endimage));scene_render._pin_end_frame(graph,'#0',strength=end_strength);graph['900#0']['inputs']['image']=['walking_end',0]
   return original(graph,timeout)
  worker.run=graph_run;start=time.time();t=time.monotonic();out=D/f'raw/{name}.mp4'
  scene_render.run_ltx_batch([dict(source_image=source,track=guide,voice=guide,prompt=prompt,duration_sec=duration,seed=seed,pin_end=False,dest=out,fast=False)],fast=False,worker=worker)
  rec=dict(label=name,actor=actor,cuts=cuts,head=head,visible_frames=N+tail,spoken_frames=N,stop_tail_frames=tail,context_frames=len(contexts),render_duration=duration,seed=seed,prompt=prompt,start=start,seconds=round(time.monotonic()-t,2),device=cl.get('/system_stats').raise_for_status().json()['devices'][0]['name'],profile=worker.ltx_profile,raw_sha256=hashlib.sha256(out.read_bytes()).hexdigest(),new_tts_calls=0,stop_target=bool(target),end_target=bool(endimage),guide_gain=guide_gain,guide_tempo=guide_tempo)
  put(D/f'evidence/{name}_render.json',rec);print(name,rec['seconds'],flush=True)
 review=D/f'delivery/{name}_trial.mp4';clean=D/f'inputs/{name}_clean.wav';wav(clean,spoken+b'\0'*(tail*2000))
 vf=(f'trim=start_frame={head},setpts={guide_tempo}*(PTS-STARTPTS),fps=24,trim=end_frame={N+tail}' if guide_tempo!=1 else f'trim=start_frame={head}:end_frame={head+N+tail},setpts=N/(24*TB)')
 ff(['-i',out,'-i',clean,'-map','0:v','-map','1:a','-vf',vf+',scale=1280:720,setsar=1','-r','24','-frames:v',N+tail,'-c:v','libx264','-threads','2','-preset','veryfast','-crf','17','-c:a','aac','-b:a','192k','-movflags','+faststart',review]);return rec
if __name__=='__main__':render(sys.argv[1],sys.argv[2] if len(sys.argv)>2 else 'main',sys.argv[3] if len(sys.argv)>3 else '')
