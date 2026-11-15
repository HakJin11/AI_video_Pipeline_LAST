from pathlib import Path
import sys,json,time,subprocess
D=Path(__file__).resolve().parent
target=int(sys.argv[1])
deadline=time.monotonic()+1800
seen=set()
while time.monotonic()<deadline:
    for path in sorted((D/'evidence').glob('*_render.json')):
        try:record=json.loads(path.read_text(encoding='utf8'))
        except ValueError:continue
        name,head=record['name'],record['head']
        key=f'{name}_h{head}'
        report=D/f'evidence/{key}_audit.json'
        if key in seen:continue
        if not report.exists():
            clip=D/f'delivery/{key}.mp4'
            if not clip.exists():continue
            valid=subprocess.run(['ffprobe','-v','error','-select_streams','v:0','-show_entries','stream=nb_frames','-of','csv=p=0',str(clip)],capture_output=True,text=True)
            if valid.returncode or not valid.stdout.strip().isdigit():continue
            audit=subprocess.run([sys.executable,'-X','utf8',str(D/'audit.py'),name,str(head)],capture_output=True,text=True,encoding='utf8')
            (D/f'evidence/{key}_audit_run.log').write_text(audit.stdout+'\n'+audit.stderr,encoding='utf8')
            if audit.returncode:
                print('AUDIT_ERROR',key,audit.stderr[-300:],flush=True)
                seen.add(key)
                continue
        result=json.loads(report.read_text(encoding='utf8'))
        print(json.dumps(dict(name=name,head=head,cuts=[dict(cut=r['cut'],full=r['full']['class'],face=r['face']['class'],offset=r['face']['strong_offset_ms']) for r in result['cuts']]),ensure_ascii=False),flush=True)
        seen.add(key)
    if len(seen)>=target:break
    time.sleep(2)
else:raise TimeoutError(f'Only observed {len(seen)} of {target} renders')
