from pathlib import Path
import shutil,json,hashlib
D=Path(__file__).resolve().parent;R=D.parents[1];F=D/'delivery';T=Path.home()/'Documents/GitHub/AI_video_Pipeline_research_20261115/outputs';P=T/'20261115_walking_sync_refined';P.mkdir(exist_ok=True)
def put(p,v):p.write_text(json.dumps(v,ensure_ascii=False,indent=2),encoding='utf8',newline='\n')
names=['walking_dialogue_refined_24fps.mp4','before_after_walking_sync_24fps.mp4','last_line_and_settle_24fps.mp4','README.md','index.html','final_frames.jpg','verification.json','final_face_checks.json','framing.json','timing.json','all_render_records.json','selected_render_records.json','still_records.json','stop_observation.json','delivery_check.json']
for name in names:shutil.copy2(F/name,P/name)
for source,name in [(D/'raw','raw'),(D/'cuts','cuts')]:shutil.copytree(source,P/name,dirs_exist_ok=True)
for sub in ['inputs','evidence','reproduce']:(P/sub).mkdir(exist_ok=True)
for p in (D/'inputs').glob('*.png'):shutil.copy2(p,P/'inputs'/p.name)
for p in D.glob('*.py'):shutil.copy2(p,P/'reproduce'/p.name)
shutil.copy2(D/'selected.json',P/'selected.json')
for p in (D/'evidence').glob('*.json'):
 text=p.read_text(encoding='utf8').replace(str(R).replace('\\','\\\\')+'\\\\','').replace(R.as_posix()+'/','');(P/'evidence'/p.name).write_text(text,encoding='utf8',newline='\n')
for sub in ['assembly_v1','assembly_v2']:
 shutil.copytree(D/'evidence'/sub,P/'evidence'/sub,dirs_exist_ok=True)
for p in P.rglob('*'):
 if p.is_file() and p.suffix in ['.json','.md','.txt','.html','.py']:p.write_bytes(p.read_bytes().replace(b'\r\n',b'\n'))
put(P/'manifest.json',dict(files=[dict(file=p.relative_to(P).as_posix(),bytes=p.stat().st_size,sha256=hashlib.sha256(p.read_bytes()).hexdigest()) for p in sorted(P.rglob('*')) if p.is_file() and p.name!='manifest.json']))
videos=list(T.rglob('*.mp4'));unique={hashlib.sha256(p.read_bytes()).hexdigest() for p in videos};s=T/'upload-summary.json';v=json.loads(s.read_text(encoding='utf8'));v.update(current_video_files=len(videos),current_unique_videos=len(unique),current_video_bytes=sum(p.stat().st_size for p in videos),latest_comparison_folder=P.name);put(s,v)
root=T/'README.md';content=root.read_text(encoding='utf8');heading='\n## 보행 대화 립싱크·구도 수정 시험\n'
if heading not in content:content+=heading+'\n[24fps 8컷 수정본·이전 비교·실측](20261115_walking_sync_refined/README.md). 일반 화면/얼굴 확대 검사와 실패 후보를 함께 보관했다. 21개 영상 시도, 선택 6개; 실제 공간 거리·보행 속도의 한계도 기록했다.\n'+f'\n최신 집계: 고유 영상 {len(unique):,}개 / MP4 경로 {len(videos):,}개.\n'
root.write_text(content,encoding='utf8',newline='\n');print(json.dumps(dict(files=len(list(P.rglob('*'))),video_paths=len(videos),unique_videos=len(unique),folder=P.name)),flush=True)
