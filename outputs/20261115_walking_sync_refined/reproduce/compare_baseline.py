from pathlib import Path
import subprocess,sys,shutil,json,time
D=Path(__file__).resolve().parent;R=D.parents[1];t=time.monotonic();rows=[]
for n in range(1,9):
 label=f'previous_{n}';shutil.copy2(R/f'outputs/20261115_같은동선_대화/cuts/{n:02d}.mp4',D/f'delivery/{label}_trial.mp4')
 p=subprocess.run([sys.executable,'-X','utf8',str(D/'face_review.py'),label],capture_output=True,text=True,encoding='utf8')
 if p.returncode:rows.append(dict(cut=n,error=p.stderr[-300:]));continue
 e=json.loads((D/f'evidence/{label}_face_audit.json').read_text(encoding='utf8'));rows.append(dict(cut=n,**{k:e[k] for k in ('class','reason','strong_offset_ms','readable','voiced','closed','sync')}));print(n,rows[-1],flush=True)
(D/'evidence/previous_face_checks.json').write_text(json.dumps(dict(seconds=round(time.monotonic()-t,2),cuts=rows),ensure_ascii=False,indent=2),encoding='utf8')
