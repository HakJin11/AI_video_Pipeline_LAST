"""Check constant-frame-rate and AV start assumptions against source packet PTS."""
from pathlib import Path
import json,subprocess,concurrent.futures,time,fractions
D=Path(__file__).resolve().parent;R=D.parents[1]
def read(p):return json.loads(p.read_text(encoding='utf8'))
def task(row):
 try:
  src=R/row['source'];cmd=['ffprobe','-v','error','-show_entries','stream=index,codec_type,start_time,avg_frame_rate,r_frame_rate,nb_frames,duration:packet=stream_index,pts_time','-of','json',str(src)]
  j=json.loads(subprocess.check_output(cmd,stderr=subprocess.PIPE,timeout=30));v=next(s for s in j['streams'] if s['codec_type']=='video');a=next(s for s in j['streams'] if s['codec_type']=='audio');fps=float(fractions.Fraction(v['avg_frame_rate']));pts=sorted(float(p['pts_time']) for p in j['packets'] if p['stream_index']==v['index'] and 'pts_time' in p);step=1/fps;maxerr=max((abs(y-x-step) for x,y in zip(pts,pts[1:])),default=0);count=int(row['probe']['frames']);startdiff=float(a.get('start_time',0))-float(v.get('start_time',0));flags=[]
  if len(pts)!=count:flags.append('packet/frame count mismatch')
  if maxerr>max(.000002,step*.01):flags.append('nonconstant presentation intervals')
  if abs(startdiff)>max(.002,step*.1):flags.append('audio/video stream start difference')
  return dict(sha256=row['sha256'],source=row['source'],video_stream=v,audio_stream=a,video_packet_pts_count=len(pts),expected_frames=count,first_video_pts=pts[0] if pts else None,last_video_pts=pts[-1] if pts else None,max_interval_error_sec=maxerr,audio_minus_video_start_sec=startdiff,flags=flags,error=None)
 except Exception as e:return dict(sha256=row['sha256'],source=row['source'],error=str(e),flags=['unverified'])
def main():
 rows=[r for r in read(D/'inventory.json')['rows'] if r['audit_eligible']];started=time.time();out=[]
 with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
  for i,result in enumerate(pool.map(task,rows),1):
   out.append(result)
   if i%500==0:print('timestamp checks',i,'/',len(rows),flush=True)
 value=dict(expected=len(rows),checked=len(out),errors=sum(bool(r['error']) for r in out),flagged=sum(bool(r['flags']) for r in out),elapsed_sec=time.time()-started,criteria='Video packet presentation times sorted by PTS. Interval error tolerance max(2us,1% of frame period). Stream start difference tolerance max(2ms,10% of frame period). AAC priming packet timestamps are not treated as decoded audio start; stream start_time is used.',rows=out)
 (D/'timestamp_integrity.json').write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf8');print(json.dumps({k:v for k,v in value.items() if k!='rows'}),flush=True)
if __name__=='__main__':main()
