"""Persistent CPU-only full/face recheck, one result per source SHA-256."""
from pathlib import Path
import os,sys,json,time,hashlib,concurrent.futures,subprocess,tempfile,traceback,collections
D=Path(__file__).resolve().parent;R=D.parents[1]
os.environ['CUDA_VISIBLE_DEVICES']='';os.environ['OMP_NUM_THREADS']='1';os.environ['MKL_NUM_THREADS']='1';os.environ['TF_CPP_MIN_LOG_LEVEL']='3'
def read(p):return json.loads(p.read_text(encoding='utf8'))
def put(p,v):
 p.parent.mkdir(exist_ok=True,parents=True);tmp=p.with_suffix('.tmp');tmp.write_text(json.dumps(v,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf8');os.replace(tmp,p)
def setup():
 global audit,cv,np,mesh,det,median_filter
 sys.path.insert(0,str(R/'server/scripts'))
 import booth_av_audit as audit
 import cv2 as cv
 import numpy as np
 from scipy.ndimage import median_filter
 audit.torch.set_num_threads(1);cv.setNumThreads(1)
 mesh=audit.mp.solutions.face_mesh.FaceMesh(static_image_mode=True,max_num_faces=2,min_detection_confidence=.35)
 det=cv.FaceDetectorYN.create(str(R/'server/app/models/face_detection_yunet_2023mar.onnx'),'',(640,360),.60)
 if os.name=='nt':
  import ctypes
  ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(),0x4000)
def crop(src,dest,known):
 cap=cv.VideoCapture(str(src));fps=cap.get(cv.CAP_PROP_FPS);frames=[];boxes=[]
 while True:
  ok,frame=cap.read()
  if not ok:break
  reduced=cv.resize(frame,(640,360));_,ds=det.detect(reduced);ds=[] if ds is None else list(ds)
  if known is not None:ds=[d for d in ds if not audit.matches_object(reduced,d,known)]
  if len(ds)!=1:cap.release();return dict(ok=False,reason='not exactly one detected face in every frame')
  x,y,w,h=ds[0][:4]*[frame.shape[1]/640,frame.shape[0]/360,frame.shape[1]/640,frame.shape[0]/360]
  frames.append(frame);boxes.append((x+w/2,y+h/2,max(w,h)*1.25))
 cap.release()
 if not frames:return dict(ok=False,reason='empty video')
 boxes=median_filter(np.array(boxes),size=(5,1),mode='nearest')
 with subprocess.Popen(['ffmpeg','-v','error','-y','-f','rawvideo','-pix_fmt','bgr24','-s','448x448','-r',str(fps),'-i','pipe:0','-i',str(src),'-map','0:v','-map','1:a','-c:v','libx264','-threads','1','-preset','veryfast','-crf','17','-c:a','copy',str(dest)],stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE) as proc:
  for frame,(x,y,radius) in zip(frames,boxes):
   scale=224/radius;transform=np.array([[scale,0,224-scale*x],[0,scale,224-scale*y]])
   proc.stdin.write(cv.warpAffine(frame,transform,(448,448),borderMode=cv.BORDER_REPLICATE).tobytes())
  proc.stdin.close();err=proc.stderr.read();code=proc.wait()
  if code:raise RuntimeError(err.decode('utf8','replace')[-500:])
 return dict(ok=True)
def task(row):
 begin=time.time();dst=D/row.get('result_subdir','results')/f'{row["sha256"]}.json';src=R/row['source']
 try:
  if hashlib.sha256(src.read_bytes()).hexdigest()!=row['sha256']:raise ValueError('source changed since inventory')
  known=audit.checked_backdrop(row.get('known_picture'))
  full=audit.audit(src,mesh,det,known)
  if not full['voiced']:
   face=dict(**{'class':'uncertain'},reason='no voiced frames');status='no_speech'
  else:
   # Each scratch file belongs to this process and this source. No directory deletion.
   scratch=D/'scratch'/f'{os.getpid()}_{row["sha256"]}.mp4';scratch.parent.mkdir(exist_ok=True)
   try:
    info=crop(src,scratch,known)
    face=audit.audit(scratch,mesh,det) if info['ok'] else dict(**{'class':'uncertain'},reason=info['reason'])
   finally:
    if scratch.is_file():scratch.unlink()
   if full['class']=='near' and face['class']=='near':status='screen_pass'
   elif 'underarticulation' in (full['class'],face['class']):status='mouth_motion_flag'
   elif 'offset' in (full['class'],face['class']):status='sync_offset_flag'
   else:status='inconclusive'
  result=dict(sha256=row['sha256'],source=row['source'],status=status,full=full,face=face,seconds=time.time()-begin)
 except Exception as e:result=dict(sha256=row['sha256'],source=row['source'],status='error',error=str(e),trace=traceback.format_exc()[-1500:],seconds=time.time()-begin)
 put(dst,result);return dict(sha256=row['sha256'],status=result['status'],seconds=round(result['seconds'],3))
def main():
 inventory=read(D/'inventory.json');rows=[r for r in inventory['rows'] if r['audit_eligible']]
 # Retain the five previously visually verified background false detections.
 known={}
 suite=R/'ouputd/20261113_40회_전체검증'
 for p in suite.glob('case_*/합성.json'):
  pictures=read(p)['frames']
  for m in (p.parent/'측정').glob('*.json'):
   j=read(m);n=int(m.stem)-1
   if j.get('sha256') and 0<=n<len(pictures):known[j['sha256']]=pictures[n]
 for row in rows:
  if row['sha256'] in known:row['known_picture']=known[row['sha256']]
 rows.sort(key=lambda r:(0 if any('20261116_넓은배경' in p or '20261115_립싱크_보행거리' in p for p in r['paths']) else 1 if r['kind']=='db_single_cut' else 2 if any('40회_전체검증' in p for p in r['paths']) else 3,r['source']))
 (D/'results').mkdir(exist_ok=True);todo=[r for r in rows if not (D/'results'/f'{r["sha256"]}.json').exists()]
 counts=collections.Counter(read(p)['status'] for p in (D/'results').glob('*.json'));started=time.time();done=len(rows)-len(todo)
 print('start',len(rows),'todo',len(todo),flush=True)
 workers=int(os.environ.get('LIPSYNC_AUDIT_WORKERS','8'))
 with concurrent.futures.ProcessPoolExecutor(max_workers=workers,initializer=setup) as pool:
  pending={pool.submit(task,r):r['sha256'] for r in todo}
  for future in concurrent.futures.as_completed(pending):
   result=future.result();done+=1;counts[result['status']]+=1
   if done%25==0 or done==len(rows):
    status=dict(done=done,total=len(rows),counts=dict(counts),elapsed_sec=round(time.time()-started,2),last=result)
    put(D/'progress.json',status);print(json.dumps(status,ensure_ascii=False),flush=True)
 put(D/'completed.json',dict(total=len(rows),counts=dict(counts),elapsed_sec=time.time()-started))
if __name__=='__main__':main()
