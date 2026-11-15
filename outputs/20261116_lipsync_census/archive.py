"""Archive only this completed research audit to the user-authorized checkout."""
from pathlib import Path
import json,hashlib,shutil
D=Path(__file__).resolve().parent
T=Path.home()/'Documents/GitHub/AI_video_Pipeline_research_20261115/outputs'
P=T/'20261116_lipsync_census'
def put(p,v):p.write_text(json.dumps(v,ensure_ascii=False,indent=2),encoding='utf8',newline='\n')
def main():
 integrity=json.loads((D/'integrity.json').read_text(encoding='utf8'));assert integrity['complete']
 s=json.loads((D/'summary.json').read_text(encoding='utf8'));assert s['all_unique_clips']['complete']
 P.mkdir(exist_ok=True)
 for src in D.rglob('*'):
  if not src.is_file() or any(k in src.parts for k in ['scratch','__pycache__']) or src.name in ['GitHub_upload_check.json','archive_receipt.json']:continue
  dst=P/src.relative_to(D);dst.parent.mkdir(parents=True,exist_ok=True)
  if src.suffix in ['.py','.json','.jsonl','.md','.txt','.html','.log']:
   dst.write_text(src.read_text(encoding='utf8'),encoding='utf8',newline='\n')
  else:shutil.copy2(src,dst)
 summary=(D/'results_summary.txt').read_text(encoding='utf8')
 (P/'README.md').write_text('# 립싱크 저장자료 전수 재검증\n\n'+summary+'\n## 자료 범위\n\n`results/`는 고유 원본 SHA별 자동 원판정, `reviewed_objects/`는 확인된 배경 사물 오검출 5컷만 별도 재판독한 기록입니다. `stratified_40.json`은 배우·장소·대사별 상세 집계입니다.\n\n이번 폴더의 MP4 40개는 검사기를 검증하기 위해 음성을 이동·교체하거나 화면을 정지·역재생한 대조 영상이며 생성 성공 영상이 아닙니다. 4,569개 입력의 사본을 전부 새로 올렸다는 뜻이 아닙니다. 원래 경로와 해시는 inventory.json에 있습니다. 재생 보고서는 원 작업 PC의 8010 서버에서 열 수 있으며 GitHub HTML은 서버 역할을 하지 않습니다.\n\n재현 스크립트는 원 프로젝트의 server/scripts, SyncNet 가중치·의존성과 원 입력 경로가 필요합니다. 이 저장소 사본만으로 GPU 생성이나 분석을 자동 실행하지 않습니다.\n',encoding='utf8',newline='\n')
 put(P/'manifest.json',dict(files=[dict(file=p.relative_to(P).as_posix(),bytes=p.stat().st_size,sha256=hashlib.sha256(p.read_bytes()).hexdigest()) for p in sorted(P.rglob('*')) if p.is_file() and p.name!='manifest.json']))
 videos=list(T.rglob('*.mp4'));unique={hashlib.sha256(p.read_bytes()).hexdigest() for p in videos}
 upload=T/'upload-summary.json';v=json.loads(upload.read_text(encoding='utf8'));v.update(current_video_files=len(videos),current_unique_videos=len(unique),current_video_bytes=sum(p.stat().st_size for p in videos),latest_audit_folder=P.name);put(upload,v)
 root=T/'README.md';content=root.read_text(encoding='utf8');heading='\n## 립싱크 저장자료 전수 재검증 · 2026-11-16\n'
 if heading not in content:content+=heading+'\n[4,569개 개별 영상의 자동 검사·근거·한계](20261116_lipsync_census/README.md). 첫 생성/선택/보정/캐시를 구분하고 단독화자·A/B/C·대사·배우·장소별 결과와 검사기의 오검출을 함께 보관합니다. 새 GPU 생성 없이 CPU로 분석했습니다. 추가 MP4 40개는 검사 대조군입니다.\n'+f'\n현재 저장소 고유 영상 {len(unique):,}개 / MP4 경로 {len(videos):,}개(대조군 포함).\n'
 root.write_text(content,encoding='utf8',newline='\n')
 receipt=dict(folder=P.as_posix(),files=sum(p.is_file() for p in P.rglob('*')),video_paths=len(videos),unique_videos=len(unique))
 put(D/'archive_receipt.json',receipt);print(json.dumps(receipt,ensure_ascii=False))
if __name__=='__main__':main()
