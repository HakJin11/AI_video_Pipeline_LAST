"""Negative controls: frozen maximally open mouth and reversed picture, original audio."""
import json,hashlib,subprocess,concurrent.futures
from run_audit import D,R,setup,task,put
def read(p):return json.loads(p.read_text(encoding='utf8'))
def pcm_sha(p):return hashlib.sha256(subprocess.check_output(['ffmpeg','-v','error','-i',str(p),'-map','0:a:0','-f','s16le','-acodec','pcm_s16le','-'])).hexdigest()
def main():
 folder=D/'controls_stress';folder.mkdir(exist_ok=True);rows=[]
 originals=read(D/'cohorts.json')['cohorts']['latest_hangang_selected']
 for row in originals:
  n=row['cut'];src=R/row['source'];a=read(D/'results'/f'{row["sha256"]}.json')['full'];idx=max((i for i,v in enumerate(a['aperture']) if v is not None),key=lambda i:a['aperture'][i]);frames=a['frames'];fps=a['fps'];audio_sha=pcm_sha(src)
  for mode in ['freeze_open','reverse_picture']:
   dst=folder/f'{n:02d}_{mode}.mp4'
   filt=f'select=eq(n\\,{idx}),loop=loop={frames-1}:size=1:start=0,setpts=N/({fps}*TB)' if mode=='freeze_open' else 'reverse'
   if not dst.exists():subprocess.run(['ffmpeg','-v','error','-y','-i',str(src),'-map','0:v','-map','0:a','-vf',filt,'-c:v','libx264','-threads','1','-preset','fast','-crf','17','-c:a','copy',str(dst)],check=True)
   probe=json.loads(subprocess.check_output(['ffprobe','-v','error','-select_streams','v:0','-show_entries','stream=nb_frames,avg_frame_rate','-of','json',str(dst)]))['streams'][0]
   assert int(probe['nb_frames'])==frames,(n,mode,probe)
   assert pcm_sha(dst)==audio_sha,(n,mode,'audio changed')
   rows.append(dict(sha256=hashlib.sha256(dst.read_bytes()).hexdigest(),source=dst.relative_to(R).as_posix(),result_subdir='controls_stress/results',cut=n,mode=mode,source_sha256=row['sha256'],audio_pcm_sha256=audio_sha,frozen_frame=idx if mode=='freeze_open' else None,frames=frames))
 put(folder/'manifest.json',rows)
 with concurrent.futures.ProcessPoolExecutor(max_workers=4,initializer=setup) as pool:
  for row,result in zip(rows,pool.map(task,rows)):print(row['cut'],row['mode'],result['status'],flush=True)
 out=[]
 for row in rows:
  j=read(D/row['result_subdir']/f'{row["sha256"]}.json');assert j['status']!='error',j
  out.append(dict(cut=row['cut'],mode=row['mode'],status=j['status'],full=j['full']['class'],face=j['face']['class'],sha256=row['sha256']))
 put(folder/'summary.json',out)
if __name__=='__main__':main()
