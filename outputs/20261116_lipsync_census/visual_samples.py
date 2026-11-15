from pathlib import Path
import json,random,sys
import cv2 as cv,numpy as np
from PIL import Image,ImageDraw,ImageFont
D=Path(__file__).resolve().parent;R=D.parents[1]
def read(p):return json.loads(p.read_text(encoding='utf8'))
def main():
 rows=read(D/'inventory.json')['rows'];choices=[];rng=random.Random(20261116)
 font=ImageFont.truetype('C:/Windows/Fonts/malgun.ttf',18)
 det=cv.FaceDetectorYN.create(str(R/'server/app/models/face_detection_yunet_2023mar.onnx'),'',(640,360),.60)
 for status in ['screen_pass','sync_offset_flag','mouth_motion_flag','inconclusive']:
  candidates=[]
  for r in rows:
   p=D/'results'/f'{r["sha256"]}.json'
   if r['kind']=='db_single_cut' and p.exists() and read(p)['status']==status:candidates.append(r)
  selected=rng.sample(sorted(candidates,key=lambda r:r['sha256']),min(4,len(candidates)))
  board=Image.new('RGB',(1540,4*265),'#f0f4f8');draw=ImageDraw.Draw(board)
  for row_i,r in enumerate(selected):
   res=read(D/'results'/f'{r["sha256"]}.json');cap=cv.VideoCapture(str(R/r['source']));fs=[]
   while True:
    ok,f=cap.read()
    if not ok:break
    fs.append(f)
   cap.release();db=res['full']['db'];voiced=[i for i,x in enumerate(db) if x is not None and x>-25]
   ix=np.linspace(min(voiced) if voiced else 0,max(voiced) if voiced else len(fs)-1,6).round().astype(int)
   y=row_i*265;c=r['db_cuts'][0]
   draw.text((8,y+3),f'{status} | project {c["project_id"]} cut {c["position"]+1} | {c["line"]}',font=font,fill='#122538')
   board.paste(Image.fromarray(cv.cvtColor(fs[int(ix[0])],cv.COLOR_BGR2RGB)).resize((320,180)),(8,y+40))
   for col,k in enumerate(ix):
    f=fs[int(k)];_,ds=det.detect(cv.resize(f,(640,360)))
    if ds is None:continue
    x,yy,w,h=max(ds,key=lambda d:d[2]*d[3])[:4]*[f.shape[1]/640,f.shape[0]/360,f.shape[1]/640,f.shape[0]/360]
    im=Image.fromarray(cv.cvtColor(f,cv.COLOR_BGR2RGB));box=(int(x),int(yy),int(x+w),int(yy+h));board.paste(im.crop(box).resize((180,180)),(345+col*195,y+40))
    draw.text((345+col*195,y+225),f'{k/res["full"]["fps"]:.2f}s',font=font,fill='#122538')
   choices.append(dict(status=status,sha256=r['sha256'],source=r['source'],project=c['project_id'],cut=c['position']+1,line=c['line']))
  board.save(D/f'sample_{status}.jpg',quality=93)
 (D/'visual_samples.json').write_text(json.dumps(choices,ensure_ascii=False,indent=2),encoding='utf8')
 print('16 deterministic random sample contacts saved; not a full manual phoneme review')
if __name__=='__main__':main()
