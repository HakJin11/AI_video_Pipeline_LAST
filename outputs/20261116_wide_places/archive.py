from pathlib import Path
import json,hashlib,shutil
D=Path(__file__).resolve().parent
T=Path.home()/'Documents/GitHub/AI_video_Pipeline_research_20261115/outputs'
P=T/'20261116_wide_places'
P.mkdir(exist_ok=True)
def put(p,v):p.write_text(json.dumps(v,ensure_ascii=False,indent=2),encoding='utf8',newline='\n')
for src in D.rglob('*'):
 if not src.is_file() or '__pycache__' in src.parts:continue
 dst=P/src.relative_to(D);dst.parent.mkdir(parents=True,exist_ok=True)
 if src.suffix in ['.py','.json','.jsonl','.md','.txt','.html']:
  dst.write_text(src.read_text(encoding='utf8'),encoding='utf8',newline='\n')
 else:shutil.copy2(src,dst)
(P/'README.md').write_text('# 넓은 배경 보행 대화 시험\n\n[전체 결과·실패·실측 기록](delivery/README.md) · [세 장소 24fps 비교](delivery/three_places_compare_24fps.mp4).\n\n한강 기존본과 캠퍼스·호수공원 새 8컷 두 편. B/C/정지 컷 문제를 포함한 실험본이며 운영 립싱크 완성본이 아니다.\n',encoding='utf8',newline='\n')
put(P/'manifest.json',dict(files=[dict(file=p.relative_to(P).as_posix(),bytes=p.stat().st_size,sha256=hashlib.sha256(p.read_bytes()).hexdigest()) for p in sorted(P.rglob('*')) if p.is_file() and p.name!='manifest.json']))
videos=list(T.rglob('*.mp4'));unique={hashlib.sha256(p.read_bytes()).hexdigest() for p in videos}
s=T/'upload-summary.json';v=json.loads(s.read_text(encoding='utf8'));v.update(current_video_files=len(videos),current_unique_videos=len(unique),current_video_bytes=sum(p.stat().st_size for p in videos),latest_comparison_folder=P.name);put(s,v)
root=T/'README.md';content=root.read_text(encoding='utf8');heading='\n## 넓은 배경 보행 대화 비교 · 2026-11-16\n'
if heading not in content:content+=heading+'\n[한강·캠퍼스·호수공원 비교와 남은 문제](20261116_wide_places/delivery/README.md). 새 두 장소 8컷, 24fps. 시작 사진 20회·영상 19회와 실패 후보를 보관했다. B/C 립싱크와 마지막 정지 시선은 미해결이다.\n'+f'\n최신 집계: 고유 영상 {len(unique):,}개 / MP4 경로 {len(videos):,}개.\n'
root.write_text(content,encoding='utf8',newline='\n')
print(json.dumps(dict(folder=P.as_posix(),files=sum(p.is_file() for p in P.rglob('*')),video_paths=len(videos),unique_videos=len(unique)),ensure_ascii=False))
