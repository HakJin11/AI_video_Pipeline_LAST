from pathlib import Path
import subprocess,sys,shutil,json,time,concurrent.futures
D=Path(__file__).resolve().parent;t=time.monotonic()
def one(n):
 label=f'final_{n}';shutil.copy2(D/f'cuts/{n:02d}.mp4',D/f'delivery/{label}_trial.mp4');p=subprocess.run([sys.executable,'-X','utf8',str(D/'face_review.py'),label],capture_output=True,text=True,encoding='utf8')
 if p.returncode:return dict(cut=n,error=p.stderr[-300:])
 e=json.loads((D/f'evidence/{label}_face_audit.json').read_text(encoding='utf8'));v=dict(cut=n,**{k:e[k] for k in ('class','reason','strong_offset_ms','readable','voiced','closed','sync')});print(n,v,flush=True);return v
with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:rows=list(ex.map(one,range(1,9)))
(D/'delivery/final_face_checks.json').write_text(json.dumps(dict(seconds=round(time.monotonic()-t,2),cuts=rows),ensure_ascii=False,indent=2),encoding='utf8')
