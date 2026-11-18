"""Register locked shots to stationary scenery using one transform for the whole picture.
When the scenery cannot be followed reliably, retain the unaltered take.
This helper also works offline; it never starts a render or a lip check.
"""
import math
import subprocess


def _camera_path(frames, cv, np):
    h,w=frames[0].shape[:2]; wh=(400,round(h*400/w))
    small=[cv.cvtColor(cv.resize(f,wh,interpolation=cv.INTER_AREA),cv.COLOR_BGR2GRAY) for f in frames]
    hh,ww=small[0].shape
    # Buildings, rails and scenery near the sides. A central actor must not set the camera path.
    mask=np.zeros((hh,ww),np.uint8);mask[:, :ww//5]=255;mask[:, -ww//5:]=255
    mask[:hh//5,:]=255
    path=[np.eye(3)]; gaps=[]
    for prev,cur in zip(small,small[1:]):
        src=cv.goodFeaturesToTrack(prev,400,.009,4,mask=mask)
        if src is None or len(src)<14:return None
        dst,v,_=cv.calcOpticalFlowPyrLK(prev,cur,src,None,winSize=(21,21),maxLevel=3)
        back,v2,_=cv.calcOpticalFlowPyrLK(cur,prev,dst,None,winSize=(21,21),maxLevel=3)
        ok=(v.ravel()>0)&(v2.ravel()>0)&(np.linalg.norm((src-back)[:,0],axis=1)<1.0)
        a,b=src[ok],dst[ok]
        if len(a)<12:return None
        m,inl=cv.estimateAffinePartial2D(a,b,method=cv.RANSAC,ransacReprojThreshold=1.35)
        if m is None:return None
        hits=a[inl.ravel()>0,0]; upto=max(12,.5*len(a))
        if len(hits)<upto or np.ptp(hits[:,0])<ww*.30:
            # No trusted motion estimate for this pair. Do not use the actor as an anchor.
            gaps.append(len(path));path.append(path[-1]);continue
        step=np.vstack([m,[0,0,1]]); path.append(step@path[-1])
    if len(gaps)>len(frames)*.18 or any(i+2 in gaps and i+1 in gaps for i in gaps):return None
    scale=np.diag([w/ww,h/hh,1]); path=[scale@p@np.linalg.inv(scale) for p in path]
    # Aim at the middle camera pose rather than magnifying to keep a single extreme frame.
    center=np.array([w/2,h/2,1.]);corners=np.float32([[0,0],[w-1,0],[0,h-1],[w-1,h-1]])
    centres=np.array([(m@center)[:2] for m in path]);mid=(centres.min(axis=0)+centres.max(axis=0))/2
    target=path[np.argmin(np.linalg.norm(centres-mid,axis=1))].copy()
    target[:2,2]+=mid-(target@center)[:2];warp=[target@np.linalg.inv(p) for p in path]
    drift=max(np.linalg.norm((p@center-center)[:2])/w for p in path)
    if drift<.009:return None
    if any(abs(math.atan2(m[1,0],m[0,0]))>.075 or not .84<math.hypot(m[0,0],m[1,0])<1.18 for m in warp):return None
    # A single fixed inward crop across the entire shot. No exposed, invented or reflected border.
    for strength in (1.,.85,.7,.55,.4,.25):
        for zoom in np.arange(1.0,1.161,.01):
            z=np.array([[zoom,0,(1-zoom)*w/2],[0,zoom,(1-zoom)*h/2],[0,0,1]])
            final=[z@(np.eye(3)*(1-strength)+m*strength) for m in warp]
            def safe(m):
                pts=cv.transform(corners[None],np.linalg.inv(m)[:2])[0]
                return np.all((pts[:,0]>=1)&(pts[:,0]<=w-2)&(pts[:,1]>=1)&(pts[:,1]<=h-2))
            if all(safe(m) for m in final):return final,round(float(zoom),2),round(float(100*drift),2),strength
    return None


def stabilize(src,dest,ffmpeg):
    import cv2 as cv,numpy as np
    cap=cv.VideoCapture(str(src));fps=cap.get(cv.CAP_PROP_FPS);frames=[]
    try:
        while True:
            ok,f=cap.read()
            if not ok:break
            frames.append(f)
    finally:cap.release()
    if not frames or abs(fps-24)>.01:return None
    info=_camera_path(frames,cv,np)
    if not info:return None
    matrices,zoom,drift,strength=info;h,w=frames[0].shape[:2]
    with subprocess.Popen([ffmpeg,'-loglevel','error','-y','-f','rawvideo','-pix_fmt','bgr24','-s',f'{w}x{h}',
                '-r','24','-i','pipe:0','-i',str(src),'-map','0:v','-map','1:a:0','-c:a','copy','-c:v','libx264',
                '-crf','17','-preset','veryfast','-threads','2','-pix_fmt','yuv420p','-movflags','+faststart',str(dest)],stdin=subprocess.PIPE) as proc:
        try:
            for f,m in zip(frames,matrices):proc.stdin.write(cv.warpAffine(f,m[:2],(w,h),flags=cv.INTER_CUBIC).tobytes())
        finally:proc.stdin.close()
        if proc.wait():raise ValueError('카메라 편집 인코딩 실패')
    return {'fixed_crop':zoom,'original_drift_pct':drift,'strength':strength}
