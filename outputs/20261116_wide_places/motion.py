from pathlib import Path
import cv2 as cv,numpy as np,json,sys
D=Path(__file__).resolve().parent


def measure(path):
    cap=cv.VideoCapture(str(path));flows=[];previous=None
    while True:
        ok,frame=cap.read()
        if not ok:break
        gray=cv.cvtColor(cv.resize(frame,(640,360)),cv.COLOR_BGR2GRAY)
        if previous is not None:
            mask=np.zeros_like(gray);mask[:, :int(.22*640)]=255;mask[:, int(.80*640):]=255
            pts=cv.goodFeaturesToTrack(previous,150,.015,8,mask=mask)
            if pts is not None:
                tracked,status,error=cv.calcOpticalFlowPyrLK(previous,gray,pts,None)
                valid=(status[:,0]==1)&(error[:,0]<15)
                delta=(tracked[valid]-pts[valid])[:,0,:]
                flows.append(dict(dx=float(np.median(delta[:,0])),dy=float(np.median(delta[:,1])),points=len(delta)) if len(delta)>8 else None)
            else:flows.append(None)
        previous=gray
    cap.release()
    good=[r for r in flows if r]
    return dict(source=path.name,width_for_analysis=640,background_edge_dx_sum_px=sum(r['dx'] for r in good),
        background_edge_dy_sum_px=sum(r['dy'] for r in good),last_second_median_abs_dx=float(np.median([abs(r['dx']) for r in flows[-24:] if r])) if any(flows[-24:]) else None,
        flows=flows,limitation='Screen-space edge feature displacement. Not metric walking speed, true camera calibration, or proof of correct 3D parallax. Moving foliage and actor edges may affect it.')


if __name__=='__main__':
    for name in sys.argv[1:]:
        result=measure(D/'delivery'/name)
        (D/f'evidence/{Path(name).stem}_motion.json').write_text(json.dumps(result,indent=2),encoding='utf8')
        print(json.dumps({k:v for k,v in result.items() if k!='flows'}),flush=True)
