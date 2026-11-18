"""CPU-only picture edit. Runs in a separate process; neither Comfy worker waits for a quality check."""
import os
import site
import sys
import sysconfig
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_models = {}


def bridge(left, right, dest, ffmpeg):
    """Two in-between frames during the protected release, with motion compensation (no frozen dissolve)."""
    site.addsitedir(sysconfig.get_path('purelib', vars={'base':sys.base_prefix,'platbase':sys.base_prefix}))
    import cv2 as cv, numpy as np
    cv.setNumThreads(1)
    def anchor(path,last):
        cap=cv.VideoCapture(str(path))
        try:
            if last: cap.set(cv.CAP_PROP_POS_FRAMES,max(0,int(cap.get(cv.CAP_PROP_FRAME_COUNT))-3))
            ok,f=cap.read()
            if not ok: raise ValueError("연결할 화면을 읽을 수 없습니다")
            return f
        finally: cap.release()
    a,b=anchor(left,True),anchor(right,False)
    h,w=a.shape[:2]
    b=cv.resize(b,(w,h))
    # A big pose or scale change is a real cut. Interpolating it gives the performer two faces.
    aa=cv.resize(a,(80,45),interpolation=cv.INTER_AREA).astype(np.float32)
    bb=cv.resize(b,(80,45),interpolation=cv.INTER_AREA).astype(np.float32)
    change=np.abs(aa-bb)
    if change.mean()>25 or change[8:,14:66].mean()>32:
        return False
    def flow(a,b):
        gray=lambda f:cv.cvtColor(cv.resize(f,(w//2,h//2)),cv.COLOR_BGR2GRAY)
        return cv.resize(cv.DISOpticalFlow_create(cv.DISOPTICAL_FLOW_PRESET_FAST).calc(gray(a),gray(b),None),(w,h))*2
    ab,ba=flow(a,b),flow(b,a)
    yy,xx=np.indices((h,w),dtype=np.float32)
    frames=[]
    for t in (1/3,2/3):
        aa=cv.remap(a,xx-t*ab[:,:,0],yy-t*ab[:,:,1],cv.INTER_LINEAR,borderMode=cv.BORDER_REPLICATE)
        bb=cv.remap(b,xx-(1-t)*ba[:,:,0],yy-(1-t)*ba[:,:,1],cv.INTER_LINEAR,borderMode=cv.BORDER_REPLICATE)
        frames.append(cv.addWeighted(aa,1-t,bb,t,0))
    subprocess.run([ffmpeg,'-v','error','-y','-f','rawvideo','-pix_fmt','bgr24','-s',f'{w}x{h}','-r','24','-i','pipe:0',
                    '-c:v','libx264','-threads','2','-crf','15','-pix_fmt','yuv420p',str(dest)],
                   input=b''.join(f.tobytes() for f in frames),check=True,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    return True


def _load(mouth):
    if 'seg' not in _models:
        # The installed Windows CPU media environment is separate from the HTTP server's venv.
        sys.path.insert(0, str(ROOT / 'data/booth_qa/deps'))
        site.addsitedir(sysconfig.get_path('purelib', vars={'base':sys.base_prefix, 'platbase':sys.base_prefix}))
        import cv2, mediapipe as mp
        cv2.setNumThreads(1)
        _models['seg'] = mp.solutions.selfie_segmentation.SelfieSegmentation(model_selection=1)
        _models['det'] = cv2.FaceDetectorYN.create(str(ROOT/'app/models/face_detection_yunet_2023mar.onnx'), '', (640,360), .65)
    if mouth and 'net' not in _models:
        import torch
        base = Path(os.environ.get('BOOTH_WAV2LIP', str(Path.home()/'Desktop/ComfyUI_windows_portable/ComfyUI/custom_nodes/ComfyUI_wav2lip')))
        sys.path.insert(0,str(base))
        from Wav2Lip.models import Wav2Lip
        torch.set_num_threads(2)
        model = Wav2Lip().eval()
        state = torch.load(base/'checkpoints/wav2lip_gan.pth',map_location='cpu',weights_only=True)
        model.load_state_dict({k.removeprefix('module.'):v for k,v in state['state_dict'].items()})
        _models['net'] = model


def mel_features(wave):
    """80 Slaney-normalized mel bins, 16 kHz, 800-sample Hann window, 200-sample hop."""
    import numpy as np
    from scipy.signal import lfilter, get_window
    fft = np.arange(401)*20
    def mel(h):
        return h/(200/3) if h<1000 else 15+np.log(h/1000)/(np.log(6.4)/27)
    m=np.linspace(mel(55),mel(7600),82)
    hz=np.where(m<15,(200/3)*m,1000*np.exp((m-15)*np.log(6.4)/27))
    delta=np.diff(hz)
    slopes=hz[:,None]-fft
    bank=np.maximum(0,np.minimum(-slopes[:-2]/delta[:-1,None],slopes[2:]/delta[1:,None]))*(2/(hz[2:]-hz[:-2]))[:,None]
    signal=np.pad(lfilter([1,-.97],[1],wave),(400,400))
    windows=np.lib.stride_tricks.sliding_window_view(signal,800)[::200]
    spectrum=np.abs(np.fft.rfft(windows*get_window('hann',800),axis=1)).T
    return np.clip((20*np.log10(np.maximum(1e-5,bank@spectrum))+80)*.08-4,-4,4).astype('float32')


def _speaker(faces, last_box):
    if faces is None or not len(faces): return None
    if len(faces)==1: return faces[0]
    if last_box is None: return None
    # A distant passerby at the frame edge must not cancel an established close-up.
    # Two comparable faces, or a discontinuous track, are still ambiguous.
    ordered=sorted(faces,key=lambda d:d[2]*d[3],reverse=True)
    lead,extra=ordered[:2];x,y,w,h=lead[:4];px,py,pw,ph=last_box
    if (extra[2]*extra[3]>.18*w*h or abs(x+w/2-px-pw/2)>.22*pw
            or abs(y+h/2-py-ph/2)>.22*ph or not .75<w/pw<1.33):return None
    return lead


def finish(src, dest, ffmpeg, plate, speak, still=None, anchor_body=True):
    """Keep clean encoded audio. Only edit a trackable single mouth; never paste onto an uncertain face."""
    _load(speak)
    import cv2 as cv, numpy as np
    from scipy.ndimage import median_filter
    cap=cv.VideoCapture(str(src)); fps=cap.get(cv.CAP_PROP_FPS); frames=[]; boxes=[]; track=speak; last_box=None
    try:
        while True:
            ok,f=cap.read()
            if not ok: break
            frames.append(f)
            if not track: continue
            h,w=f.shape[:2]
            _,ds=_models['det'].detect(cv.resize(f,(640,360)))
            face=_speaker(ds,last_box)
            if face is None:
                track=False; continue
            last_box=face[:4]
            x,y,fw,fh=face[:4]*[w/640,h/360,w/640,h/360]
            box=np.array([max(0,x-fw*.05),max(0,y-fh*.045),min(w,x+fw*1.05),min(h,y+fh*1.10)])
            if min(fw,fh)<64 or (boxes and np.linalg.norm((box[:2]+box[2:]-boxes[-1][:2]-boxes[-1][2:])/2)>.42*max(fw,fh)):
                track=False; continue
            boxes.append(box)
    finally: cap.release()
    if not frames or abs(fps-24)>.01: raise ValueError("편집 입력은 24fps 영상이어야 합니다")
    h,w=frames[0].shape[:2]
    if plate:
        with open(plate,'rb') as fp: bg=cv.resize(cv.imdecode(np.frombuffer(fp.read(),np.uint8),cv.IMREAD_COLOR),(w,h))
    anchor=None
    if plate and still and anchor_body and track:
        with open(still,'rb') as fp: anchor=cv.resize(cv.imdecode(np.frombuffer(fp.read(),np.uint8),cv.IMREAD_COLOR),(w,h))
        _,basefaces=_models['det'].detect(cv.resize(anchor,(640,360)))
        if basefaces is None or len(basefaces)!=1: anchor=None
        else:
            ax,ay,aw,ah=basefaces[0][:4]*[w/640,h/360,w/640,h/360]
            # Convert to the padded face ROI used for mouth synthesis.
            target=np.array([ax-.05*aw,ay-.045*ah,ax+1.05*aw,ay+1.10*ah])
            tx,ty=(target[:2]+target[2:])/2
            lower=np.broadcast_to(np.clip((ty+1.15*ah-np.arange(h)[:,None])/(.23*ah),0,1),(h,w)).astype('float32')
            # Choose one consistent composition for the shot. Crossfading between two
            # different head positions halfway through the take produces a ghost outline.
            excessive=max(max(abs((u+x)/2-tx)/aw,abs((y+v)/2-ty)/ah) for x,y,u,v in boxes)>.40
            roi=(slice(min(h-1,round(ty+.68*ah)),h),slice(max(0,round(tx-.29*aw)),min(w,round(tx+.29*aw))))
            ref=anchor[roi].astype('int16')
            obstructed=ref.size and max(float((np.linalg.norm(frame[roi].astype('int16')-ref,axis=2)>80).mean()) for frame in frames)>.40
            lock=bool(excessive or obstructed)
            if lock:
                # Feed the chosen actor directly to the audio model. Warping a generated
                # speaking face onto another expression displaced the nose and mouth.
                x,y,u,v=target
                boxes=[np.array((max(0,x),max(0,y),min(w,u),min(h,v)))]*len(frames)
                frames=[anchor.copy() for _ in frames]
    if track:
        import torch
        wave=np.frombuffer(subprocess.check_output([ffmpeg,'-v','error','-i',str(src),'-vn','-ar','16000','-ac','1','-f','f32le','-']),'<f4')
        mel=mel_features(np.pad(wave,(round(3*16000/fps),4800)))
        boxes=median_filter(np.array(boxes),size=(3,1),mode='nearest').round().astype(int)
        with torch.inference_mode():
            for start in range(0,len(frames),6):
                faces=[]; mels=[]
                for i in range(start,min(start+6,len(frames))):
                    x,y,u,v=boxes[i]; im=cv.resize(frames[i][y:v,x:u],(96,96))
                    masked=im.copy();masked[48:]=0
                    faces.append(np.concatenate([masked,im],axis=2).transpose(2,0,1))
                    j=int(80*i/fps); mels.append(mel[:,j:j+16][None])
                pred=_models['net'](torch.from_numpy(np.stack(mels)),torch.from_numpy(np.stack(faces)).float()/255).numpy()
                for k,img in enumerate(pred):
                    i=start+k;x,y,u,v=boxes[i];fw,fh=u-x,v-y
                    patch=cv.resize(np.uint8(np.clip(img.transpose(1,2,0)*255,0,255)),(fw,fh),interpolation=cv.INTER_CUBIC)
                    mask=np.zeros((fh,fw),np.float32)
                    cv.ellipse(mask,(int(fw*.5),int(fh*.73)),(int(fw*.43),int(fh*.24)),0,0,360,1,-1)
                    mix=cv.GaussianBlur(mask,(0,0),max(1,fw*.045))[...,None]
                    roi=frames[i][y:v,x:u]; roi[:]=(patch*mix+roi*(1-mix)).astype('uint8')
    cmd=[ffmpeg,'-v','error','-y','-f','rawvideo','-pix_fmt','bgr24','-s',f'{w}x{h}','-r','24','-i','pipe:0','-i',str(src),'-map','0:v','-map','1:a','-c:a','copy','-c:v','libx264','-threads','2','-preset','veryfast','-crf','17','-pix_fmt','yuv420p','-movflags','+faststart',str(dest)]
    with subprocess.Popen(cmd,stdin=subprocess.PIPE,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0)) as proc:
        try:
            for i,f in enumerate(frames):
                if plate and not (anchor is not None and lock):
                    mask=_models['seg'].process(cv.cvtColor(f,cv.COLOR_BGR2RGB)).segmentation_mask
                    alpha=np.clip((mask-.10)/.80,0,1)
                    f=cv.blendLinear(f,bg,alpha,1-alpha)
                    if anchor is not None:
                        f=cv.blendLinear(f,anchor,lower,1-lower)
                proc.stdin.write(f.tobytes())
        finally: proc.stdin.close()
        if proc.wait(): raise ValueError('대화 영상의 화면 편집에 실패했습니다')
    return {'mouth':bool(track),'plate':bool(plate),'anchored':bool(anchor is not None and lock),'frames':len(frames)}
