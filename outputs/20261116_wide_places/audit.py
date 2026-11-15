from pathlib import Path
import sys, json, time, subprocess
D=Path(__file__).resolve().parent
R=D.parents[1]
LENGTHS=[31,33,39,31,34,33,28,22]
def put(path,value):path.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf8')
def read(path):return json.loads(path.read_text(encoding='utf8'))
def ff(args):subprocess.run(['ffmpeg','-v','error','-y',*map(str,args)],check=True)
sys.path.insert(0, str(R / 'server/scripts'))
import booth_av_audit as audit
import cv2 as cv
import numpy as np
from scipy.ndimage import median_filter
from PIL import Image, ImageDraw, ImageFont


def frames(path):
    cap = cv.VideoCapture(str(path))
    out = []
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        out.append(frame)
    cap.release()
    return out


def face_crop(src, dest, det):
    fs = frames(src)
    boxes = []
    for frame in fs:
        _, ds = det.detect(cv.resize(frame, (640, 360)))
        if ds is None or len(ds) != 1:
            return False
        x, y, w, h = ds[0][:4] * [frame.shape[1]/640, frame.shape[0]/360, frame.shape[1]/640, frame.shape[0]/360]
        boxes.append((x+w/2, y+h/2, max(w, h)*1.25))
    boxes = median_filter(np.array(boxes), size=(5, 1), mode='nearest')
    command = ['ffmpeg', '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'bgr24', '-s', '448x448', '-r', '24', '-i', 'pipe:0',
        '-i', str(src), '-map', '0:v', '-map', '1:a', '-c:v', 'libx264', '-threads', '2', '-preset', 'veryfast', '-crf', '17', '-c:a', 'copy', str(dest)]
    with subprocess.Popen(command, stdin=subprocess.PIPE) as proc:
        for frame, (x, y, radius) in zip(fs, boxes):
            scale = 224/radius
            transform = np.array([[scale, 0, 224-scale*x], [0, scale, 224-scale*y]])
            proc.stdin.write(cv.warpAffine(frame, transform, (448, 448), borderMode=cv.BORDER_REPLICATE).tobytes())
        proc.stdin.close()
        assert proc.wait() == 0
    return True


def check(name, head):
    rec = read(D / f'evidence/{name}_render.json')
    source = D / f'delivery/{name}_h{head}.mp4'
    cut_dir = D / f'cuts/{name}_h{head}'
    cut_dir.mkdir(exist_ok=True)
    detector = cv.FaceDetectorYN.create(str(R / 'server/app/models/face_detection_yunet_2023mar.onnx'), '', (640, 360), .60)
    rows = []
    start = 0
    started = time.time()
    with audit.mp.solutions.face_mesh.FaceMesh(static_image_mode=True, max_num_faces=2, min_detection_confidence=.35) as mesh:
        for n in rec['cuts']:
            length = LENGTHS[n-1]
            cut = cut_dir / f'{n:02d}.mp4'
            ff(['-i', source, '-filter_complex',
                f'[0:v]trim=start_frame={start}:end_frame={start+length},setpts=N/(24*TB)[v];[0:a]atrim=start={start/24}:end={(start+length)/24},asetpts=PTS-STARTPTS[a]',
                '-map', '[v]', '-map', '[a]', '-r', '24', '-frames:v', length, '-c:v', 'libx264', '-threads', '2', '-preset', 'veryfast', '-crf', '17', '-c:a', 'aac', cut])
            full = audit.audit(cut, mesh, detector)
            crop = cut_dir / f'{n:02d}_face.mp4'
            face = audit.audit(crop, mesh, detector) if face_crop(cut, crop, detector) else dict(**{'class':'uncertain'}, reason='not exactly one detectable face')
            put(D / f'evidence/{name}_h{head}_cut{n}_full.json', full)
            put(D / f'evidence/{name}_h{head}_cut{n}_face.json', face)
            short = lambda value: {k:value.get(k) for k in ('class','reason','strong_offset_ms','readable','voiced','closed','sync')}
            rows.append(dict(cut=n, full=short(full), face=short(face)))
            start += length
    result = dict(name=name, head=head, seconds=round(time.time()-started, 3), cuts=rows)
    put(D / f'evidence/{name}_h{head}_audit.json', result)
    fs = frames(source)
    board = Image.new('RGB', (1600, 700), '#142132')
    draw = ImageDraw.Draw(board)
    font = ImageFont.truetype('C:/Windows/Fonts/malgun.ttf', 18)
    for j, k in enumerate(np.linspace(0, len(fs)-1, 10).round().astype(int)):
        frame = fs[k]
        im = Image.fromarray(cv.cvtColor(frame, cv.COLOR_BGR2RGB))
        x, y = j % 5 * 320, j // 5 * 350
        board.paste(im.resize((320, 180)), (x, y+24))
        draw.text((x+4, y+3), f'{name} / {k/24:.2f}s', font=font, fill='white')
        _, ds = detector.detect(cv.resize(frame, (640, 360)))
        if ds is not None:
            bx, by, bw, bh = max(ds, key=lambda d:d[2]*d[3])[:4]*[frame.shape[1]/640,frame.shape[0]/360,frame.shape[1]/640,frame.shape[0]/360]
            board.paste(im.crop((bx,by,bx+bw,by+bh)).resize((140,140)),(x+90,y+205))
    board.save(D / f'delivery/{name}_h{head}_frames.jpg', quality=93)
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return result


if __name__ == '__main__':
    check(sys.argv[1], int(sys.argv[2]))
