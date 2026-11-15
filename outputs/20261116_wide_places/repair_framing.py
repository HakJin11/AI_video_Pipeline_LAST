from pathlib import Path
import sys, json, concurrent.futures, subprocess, queue
import cv2 as cv
import numpy as np
D=Path(__file__).resolve().parent
R=D.parents[1]
PLACES=['campus','lake']
REFS=['A','B','C','Astop']
def put(path,value):path.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf8')


def inspect():
    detector=cv.FaceDetectorYN.create(str(R/'server/app/models/face_detection_yunet_2023mar.onnx'),'',(640,360),.60)
    rows=[]
    for place in PLACES:
        for role in REFS:
            path=D/f'inputs/{place}_{role}.png'
            frame=cv.imdecode(np.fromfile(str(path),dtype=np.uint8),cv.IMREAD_COLOR)
            _,faces=detector.detect(cv.resize(frame,(640,360)))
            values=[] if faces is None else [float(face[3])/360 for face in faces]
            rows.append(dict(place=place,role=role,face_height_fraction=values,
                             repair=len(values)!=1 or values[0]<.17))
    return rows


if __name__=='__main__':
    rows=inspect()
    put(D/'evidence/framing_before.json',rows)
    print(json.dumps(rows),flush=True)
    pending=queue.Queue()
    for row in rows:
        if row['repair']:pending.put(row)
    urls=['http://127.0.0.1:8188',*json.loads((R/'server/data/render_workers.json').read_text(encoding='utf8'))['comfyui']]
    def lane(url):
        while True:
            try:row=pending.get_nowait()
            except queue.Empty:return
            subprocess.run([str(R/'server/.venv/Scripts/python.exe'),'-X','utf8',str(D/'prepare.py'),'close',row['place'],row['role'],url],check=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(urls)) as pool:
        tasks=[pool.submit(lane,url) for url in urls]
        for task in concurrent.futures.as_completed(tasks):
            task.result()
    after=inspect()
    put(D/'evidence/framing_after.json',after)
    print(json.dumps(after),flush=True)
