from pathlib import Path
import sys,json,time,subprocess,hashlib
D=Path(__file__).resolve().parent;R=D.parents[1];F=D/'delivery';sys.path.insert(0,str(R/'server/scripts'))
import booth_av_audit as a
from booth_media_integrity import probe
from booth_trim_trial import pcm_hash
from scipy.ndimage import gaussian_filter1d,median_filter
import cv2 as cv,numpy as np
from PIL import Image,ImageDraw,ImageFont
def put(p,v):p.write_text(json.dumps(v,ensure_ascii=False,indent=2),encoding='utf8',newline='\n')
def ff(args):subprocess.run(['ffmpeg','-v','error','-y',*map(str,args)],check=True)
def read(p):return json.loads(p.read_text(encoding='utf8'))
def frames(p):
 cap=cv.VideoCapture(str(p));out=[]
 while True:
  ok,f=cap.read()
  if not ok:break
  out.append(f)
 cap.release();return out
selected=read(D/'selected.json');base=R/'server/media/follow/1677/final_native24.mp4';lengths=[31,33,39,31,34,33,28,22];starts=[sum(lengths[:i]) for i in range(8)]
for folder in ('framed','cuts'):(D/folder).mkdir(exist_ok=True)
t=time.monotonic();det=cv.FaceDetectorYN.create(str(R/'server/app/models/face_detection_yunet_2023mar.onnx'),'',(640,360),.60);data={}
for choice in selected:
 name=choice['trial'];fs=frames(F/f'{name}_trial.mp4');boxes=[]
 for i,f in enumerate(fs):
  _,ds=det.detect(cv.resize(f,(640,360)));assert ds is not None and len(ds)==1,(name,i,'face ambiguity')
  boxes.append(ds[0][:4]*[f.shape[1]/640,f.shape[0]/360,f.shape[1]/640,f.shape[0]/360])
 data[name]=(fs,np.array(boxes))
group_h={c['trial']:float(np.median(data[c['trial']][1][:,3])) for c in selected}
target=max(230,max(group_h.values())*1.02);records=[]
for c in selected:
 name=c['trial'];fs,bs=data[name];h,w=fs[0].shape[:2];scale=max(1,target/group_h[name]);rw,rh=w/scale,h/scale
 centers=bs[:,0]+bs[:,2]/2;xs=np.clip(gaussian_filter1d(centers,sigma=6,mode='nearest')-.52*rw,0,w-rw)
 y=float(np.clip(np.median(bs[:,1]+bs[:,3]/2)-.24*rh,0,h-rh));out=D/f'framed/{name}.mp4'
 cmd=['ffmpeg','-v','error','-y','-f','rawvideo','-pix_fmt','bgr24','-s',f'{w}x{h}','-r','24','-i','pipe:0','-i',str(F/f'{name}_trial.mp4'),'-map','0:v','-map','1:a','-c:v','libx264','-crf','17','-preset','veryfast','-threads','2','-pix_fmt','yuv420p','-c:a','copy','-movflags','+faststart',str(out)]
 with subprocess.Popen(cmd,stdin=subprocess.PIPE) as proc:
  for f,x in zip(fs,xs):proc.stdin.write(cv.warpAffine(f,np.array([[scale,0,-scale*x],[0,scale,-scale*y]]),(w,h),flags=cv.INTER_CUBIC).tobytes())
  proc.stdin.close();assert proc.wait()==0
 rec=dict(**c,scale=scale,whole_frame_crop=True,body_or_background_separated=False,median_face_height_before=float(np.median(bs[:,3])),median_face_height_after=float(np.median(bs[:,3]*scale)),horizontal_center_range_before=float(np.ptp(centers)),horizontal_center_range_after=float(np.ptp((centers-xs)*scale)),crop_x=xs.tolist(),crop_y=y);records.append(rec)
 head=0
 for n in c['cuts']:
  count=lengths[n-1]+(48 if n==8 else 0);outcut=D/f'cuts/{n:02d}.mp4';audio=D/f'inputs/final_audio_{n}.m4a'
  ff(['-i',base,'-vn','-af',f'atrim=start_sample={starts[n-1]*2000}:end_sample={(starts[n-1]+lengths[n-1])*2000},asetpts=PTS-STARTPTS','-c:a','aac','-b:a','192k',audio])
  ff(['-i',out,'-i',audio,'-map','0:v','-map','1:a','-vf',f'trim=start_frame={head}:end_frame={head+count},setpts=N/(24*TB)','-r','24','-frames:v',count,'-c:v','libx264','-crf','17','-preset','veryfast','-threads','2','-c:a','copy','-movflags','+faststart',outcut]);head+=lengths[n-1]
lst=D/'ordered_cuts.txt';lst.write_text(''.join("file '"+(D/f'cuts/{n:02d}.mp4').as_posix()+"'\n" for n in range(1,9)),encoding='utf8');full=F/'walking_dialogue_refined_24fps.mp4'
ff(['-f','concat','-safe','0','-i',lst,'-i',base,'-map','0:v','-map','1:a','-vf','setpts=N/(24*TB)','-frames:v','299','-r','24','-c:v','libx264','-crf','17','-preset','veryfast','-threads','2','-c:a','copy','-movflags','+faststart',full]);info=probe(full);assert info['fps']==24 and info['frames']==299 and info['pts_uniform'];assert pcm_hash(full)==pcm_hash(base)
actual=frames(full);expected=[f for n in range(1,9) for f in frames(D/f'cuts/{n:02d}.mp4')];errors=[float(np.abs(x.astype('int16')-y.astype('int16')).mean()) for x,y in zip(actual,expected)];assert len(actual)==len(expected)==299 and max(errors)<4
rows=[];board=Image.new('RGB',(1280,8*170),'#152337');dr=ImageDraw.Draw(board);font=ImageFont.truetype('C:/Windows/Fonts/malgun.ttf',17)
with a.mp.solutions.face_mesh.FaceMesh(static_image_mode=True,max_num_faces=2,min_detection_confidence=.35) as mesh:
 for n in range(1,9):
  p=D/f'cuts/{n:02d}.mp4';ev=a.audit(p,mesh,det);put(D/f'evidence/final_cut{n}_full_audit.json',ev);fs=frames(p)
  dr.text((6,(n-1)*170),f'Cut {n} · {len(fs)} frames',font=font,fill='white')
  for col,k in enumerate([0,len(fs)//4,len(fs)//2,3*len(fs)//4,len(fs)-1]):board.paste(Image.fromarray(cv.cvtColor(fs[k],cv.COLOR_BGR2RGB)).resize((256,144)),(col*256,(n-1)*170+24))
  rows.append(dict(cut=n,**{k:ev[k] for k in ('class','reason','strong_offset_ms','readable','voiced','closed','sync')}));print(n,rows[-1],flush=True)
board.save(F/'final_frames.jpg',quality=94)
put(F/'framing.json',records);put(F/'verification.json',dict(probe=info,original_pcm_identical=True,new_tts_calls=0,body_freezing=False,mouth_overlay=False,max_frame_mad=max(errors),offline_assembly_audit_seconds=round(time.monotonic()-t,2),cuts=rows));print('ASSEMBLED',info,flush=True)
