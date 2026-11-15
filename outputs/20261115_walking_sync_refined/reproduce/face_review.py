from pathlib import Path
import sys,json,subprocess,time
D=Path(__file__).resolve().parent;R=D.parents[1];sys.path.insert(0,str(R/'server/scripts'))
import booth_av_audit as a
import cv2 as cv,numpy as np
from scipy.ndimage import median_filter
label=sys.argv[1];src=D/f'delivery/{label}_trial.mp4';dest=D/f'evidence/{label}_face.mp4';t=time.monotonic()
det=cv.FaceDetectorYN.create(str(R/'server/app/models/face_detection_yunet_2023mar.onnx'),'',(640,360),.60)
cap=cv.VideoCapture(str(src));frames=[];boxes=[]
while True:
 ok,f=cap.read()
 if not ok:break
 _,ds=det.detect(cv.resize(f,(640,360)))
 assert ds is not None and len(ds)==1,('not one unique face',len(frames),len(ds) if ds is not None else 0)
 x,y,w,h=ds[0][:4]*[f.shape[1]/640,f.shape[0]/360,f.shape[1]/640,f.shape[0]/360];boxes.append((x+w/2,y+h/2,max(w,h)*1.25));frames.append(f)
cap.release();boxes=median_filter(np.array(boxes),size=(5,1),mode='nearest')
cmd=['ffmpeg','-v','error','-y','-f','rawvideo','-pix_fmt','bgr24','-s','448x448','-r','24','-i','pipe:0','-i',str(src),'-map','0:v','-map','1:a','-c:v','libx264','-crf','16','-preset','veryfast','-threads','2','-c:a','copy','-movflags','+faststart',str(dest)]
with subprocess.Popen(cmd,stdin=subprocess.PIPE) as proc:
 for f,(x,y,r) in zip(frames,boxes):
  sc=224/r;M=np.array([[sc,0,224-sc*x],[0,sc,224-sc*y]]);crop=cv.warpAffine(f,M,(448,448),borderMode=cv.BORDER_REPLICATE);proc.stdin.write(crop.tobytes())
 proc.stdin.close();assert proc.wait()==0
with a.mp.solutions.face_mesh.FaceMesh(static_image_mode=True,max_num_faces=2,min_detection_confidence=.35) as mesh:ev=a.audit(dest,mesh,det)
ev.update(analysis_only_face_crop=True,source=str(src),source_face_width_median=round(float(np.median(boxes[:,2])/1.25),2),seconds=round(time.monotonic()-t,2));a.put(D/f'evidence/{label}_face_audit.json',ev)
print(json.dumps({k:ev[k] for k in ('class','reason','strong_offset_ms','readable','voiced','closed','sync')},ensure_ascii=False),flush=True)
