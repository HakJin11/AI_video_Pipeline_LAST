from pathlib import Path
import sys,json,time
D=Path(__file__).resolve().parent;R=D.parents[1];sys.path.insert(0,str(R/'server/scripts'))
import booth_av_audit as a
from PIL import Image,ImageDraw,ImageFont
import cv2 as cv,numpy as np
label=sys.argv[1];p=D/f'delivery/{label}_trial.mp4';t=time.monotonic()
det=cv.FaceDetectorYN.create(str(R/'server/app/models/face_detection_yunet_2023mar.onnx'),'',(640,360),.60)
with a.mp.solutions.face_mesh.FaceMesh(static_image_mode=True,max_num_faces=2,min_detection_confidence=.35) as mesh:ev=a.audit(p,mesh,det)
a.put(D/f'evidence/{label}_audit.json',ev)
cap=cv.VideoCapture(str(p));frames=[]
while True:
 ok,f=cap.read()
 if not ok:break
 frames.append(f)
cap.release();font=ImageFont.truetype('C:/Windows/Fonts/malgun.ttf',16)
inds=np.linspace(0,len(frames)-1,10).round().astype(int);board=Image.new('RGB',(1600,700),'#152337');dr=ImageDraw.Draw(board)
for j,k in enumerate(inds):
 f=frames[k];im=Image.fromarray(cv.cvtColor(f,cv.COLOR_BGR2RGB));x=j%5*320;y=j//5*350;board.paste(im.resize((320,180)),(x,y+24));dr.text((x+4,y+3),f'{k}/ {k/24:.2f}s',font=font,fill='white')
 _,ds=det.detect(cv.resize(f,(640,360)))
 if ds is not None:
  b=max(ds,key=lambda d:d[2]*d[3]);bx,by,bw,bh=b[:4]*[f.shape[1]/640,f.shape[0]/360,f.shape[1]/640,f.shape[0]/360];board.paste(im.crop((bx,by,bx+bw,by+bh)).resize((140,140)),(x+90,y+205))
board.save(D/f'delivery/{label}_frames.jpg',quality=94)
print(json.dumps({k:ev[k] for k in ('class','reason','strong_offset_ms','readable','voiced','closed','sync')},ensure_ascii=False),round(time.monotonic()-t,2),flush=True)
