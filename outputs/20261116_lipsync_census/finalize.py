from pathlib import Path
import json,hashlib,time,datetime,subprocess,sys,collections
from summarize import D,R,summarize,LABEL
def read(p):return json.loads(p.read_text(encoding='utf8'))
def put(p,v):p.write_text(json.dumps(v,ensure_ascii=False,indent=2),encoding='utf8')
def main():
 inv=read(D/'inventory.json');rows=[r for r in inv['rows'] if r['audit_eligible']];errors=[];starts=[];ends=[]
 for row in rows:
  p=D/'results'/f'{row["sha256"]}.json'
  if not p.is_file():raise RuntimeError('Audit still pending: '+row['source'])
  result=read(p);end=p.stat().st_mtime;ends.append(end);starts.append(end-result['seconds'])
  if result['sha256']!=row['sha256']:errors.append(dict(source=row['source'],reason='result SHA key mismatch'))
  if hashlib.sha256((R/row['source']).read_bytes()).hexdigest()!=row['sha256']:errors.append(dict(source=row['source'],reason='source changed'))
  if result['status']=='error':errors.append(dict(source=row['source'],reason=result['error']))
  if 'full' in result and row['probe'].get('frames') and int(row['probe']['frames'])!=result['full']['frames']:errors.append(dict(source=row['source'],reason='decoded frame count differs'))
 put(D/'integrity.json',dict(expected=len(rows),checked=len(rows),errors=errors,complete=not errors,checks=['all planned SHA result files exist','source file SHA still matches snapshot','stored result SHA matches source key','decoded frame count matches ffprobe metadata','no swallowed analysis exceptions']))
 assert not errors,errors[:5]
 s,_=summarize();assert s['all_unique_clips']['complete']
 timings=dict(snapshot_started_kst=datetime.datetime.fromtimestamp(inv['started'],datetime.timezone(datetime.timedelta(hours=9))).isoformat(),audit_started_kst_estimate=datetime.datetime.fromtimestamp(min(starts),datetime.timezone(datetime.timedelta(hours=9))).isoformat(),audit_last_result_kst=datetime.datetime.fromtimestamp(max(ends),datetime.timezone(datetime.timedelta(hours=9))).isoformat(),audit_wall_sec_estimate=round(max(ends)-min(starts),2),snapshot_to_last_result_sec=round(max(ends)-inv['started'],2),new_gpu_jobs=0,new_tts_calls=0,production_restarts=0,production_quality_checks_added=0,workers='CPU only, one Torch thread per worker, below-normal process priority; initially 4 then 8 then 12 workers; completed hashes retained across restarts',note='Timing from result file completion stamps minus each task elapsed includes runner gaps and initialization approximately; excludes final report/upload work. Controls are separate and overlap the audit.')
 put(D/'timing.json',timings)
 groups=['db_single_unique','db_single_records','suite40_first','suite40_final','recent_db_three_complete_projects','latest_hangang_selected','latest_campus_selected','latest_lake_selected']
 names=['DB 단독화자 설정: 중복제외','DB 단독화자 설정: 논리 기록','40회 실험 첫 생성','40회 실험 마지막 선택','최근 DB 완료3편(선택/보정 포함)','한강 선택본','캠퍼스 선택본','호수 선택본']
 lines=['립싱크 저장자료 전수 자동 재검증 — 2026-11-16','',f'목록 {inv["file_paths"]:,}경로 / SHA고유 {inv["unique_files"]:,}파일 / 오디오 트랙 있는 개별 영상 {len(rows):,}개 검사 완료.','비교·촬영 원본·확대 파생본·합본/긴 영상·오디오 트랙 없는 파일의 제외 사유는 inventory.json. 각 영상의 판정/근거는 results/와 clip_index.json.','', '중요: 아래는 고정한 자동 기준 통과율이며 한국어 음소별 인간 정답률이 아니다. 판독 보류를 성공이나 확정 실패로 임의 변환하지 않았다. 오래된 버전·보정·선택된 파일을 현재 첫 생성 확률로 사용하지 말 것.','']
 # All-archive categories include selected, corrected and raw variants; not independent generation trials.
 lines+=['전체 개별 파일(자동 원판정): '+', '.join(f'{LABEL[k]} {v}' for k,v in s['all_unique_clips']['counts'].items())+'.','음성 트랙 없는234개는 제외했고, 오디오 트랙은 있으나 발화가 검출되지 않은 파일은 별도 no_speech 표시. 합본·긴 영상207개는 개별 컷과 별도이며 새 성공 시도로 중복 가산하지 않았다.','']
 for key,name in zip(groups,names):
  a=s['cohorts'][key];c=a['counts'];lines.append(f'{name}: 통과 {c.get("screen_pass",0)}/{a["total"]} ({a["pass_rate_all"]:.2f}%), 시차 {c.get("sync_offset_flag",0)}, 입 움직임 {c.get("mouth_motion_flag",0)}, 보류 {c.get("inconclusive",0)}.')
 lines+=['','40회 마지막 선택의 A/B/C:']
 for role,a in s['by_role']['suite40_final'].items():lines.append(f'{role}: {a["counts"].get("screen_pass",0)}/{a["total"]} ({a["pass_rate_all"]:.2f}%).')
 lines+=['','첫생성→마지막 선택 짝 대조(자동 원판정): 통과로 바뀐 컷5, 통과에서 벗어난 컷7, 계속 통과27. 입 움직임 부족30→11, 시차167→182, 자동 통과34→32. 두 시점 모두 8컷 전체가 자동기준을 통과한 회차0/40. 이것을 모든 회차의 실제 품질 실패로 단정하지 말 것.','과거 저장된320컷의 single-view 자동 원판정은 이번 full-view 재측정과320/320 동일(39/320 near). 과거 보고의12.5%(40/320)는 사물오검출5컷의 육안 위치 확인 후 재판독을 포함한다. 이번 자동10.0%(32/320)는 full+face를 모두 요구하며 사물 재판독을 제외한 값이다. 기준 차이를 개선/퇴보로 비교하지 말 것.','','배경 사물 오검출 별도 재판독: 메뉴판·양파망136개 위치의 기존 확인 그림을 다시 열어 확인. 원본/좌표/그림 SHA와 제외136박스를 재현한5컷만 재측정. 결과는 보류5→통과1/시차3/입움직임1. 원래 자동결과 파일은 불변이며 reviewed_objects_summary.json 및 summary.json의 reviewed_objects에 별도 보관.']
 for key in ['db_single_unique','suite40_first','suite40_final']:
  a=s['reviewed_objects']['cohorts'][key];lines.append(f'사물 재판독 반영 {key}: {a["counts"].get("screen_pass",0)}/{a["total"]} ({a["pass_rate_all"]:.2f}%).')
 lines+=['','검사 대조: ±120ms 이동16개 중 시차15/보류1. 다른 대사8개 중 시차1/보류7/통과0. 작은 통제표본으로 전체 음소 정확도를 인증할 수 없음.','육안 확인 범위: 고정난수로 선택한16개 컷의 전체/얼굴 프레임 및 위 사물136개 그림. 전체4,569개를 사람이 듣고 음소별 채점했다는 뜻이 아님. visual_review_notes.json 참고.','',f'새GPU생성0/TTS0/운영재시작0. 이번 재검증 약 {timings["audit_wall_sec_estimate"]/60:.1f}분은 연구용 CPU 전수검사 시간이며 사용자 생성 경로에 추가한 시간이 아니다.','', '재생보고서: http://127.0.0.1:8010/media/follow/1677/lipsync_census_20261116/report.html','프로젝트 폴더의 report.html은 원래 작업 폴더에서 상대경로로 재생. GitHub 연구 사본에서는 집계와 근거를 보관하며 원래 모든 미디어의 재배포를 뜻하지 않는다.']
 lines+=['','근거 보강: 4,569개 원판정 각각의 추적·시차·입 정체 조건을 저장 수치로 다시 계산하고 판정과 일치하는지 대조했다. evidence/ 및 evidence.html에서 원 영상, 음량/입 벌림 그래프, 세 시차와 신뢰도 gap, 조건별 판독 이유를 연결한다. 이는 보고 논리 검증이며 모델의 독립 정답률 검증이 아니다.','추가 대조16개: 가장 입을 벌린 한 프레임을 고정한8개 전부 보류, 영상만 역재생한8개는 시차4/보류4. 원 음성 디코딩 PCM과 프레임 수 동일. 통과0/16. 기존24개와 합40개 대조는 본시험 분모 제외.','실제 음소별 성공률: 미확정. 전수 사람이 보고 들은 정답표가 없으므로 자동 통과율만 보고하며, 판독 보류를 확정 실패로 바꾸지 않는다.']
 lines+=['','시간축/PTS 별도 전수 확인: 4,569개 프레임 간격 조건 일치. 두 파일은 영상이 음성보다41.667ms 늦게 시작한다. 원판정의 같은 시작점 가정이 맞지 않아 시간축을 반영한 분석 사본으로 재측정: listen0은 −160→−120ms, 3번_원음_짧은대본_복원대본은0→+40ms. 두 분류는 시차 의심/자동 통과로 유지됐으나 수치가 달랐다. 원본·원측정 불변. 잘라낸 앞부분을 제외한 PCM이 분석 사본과 완전히 일치함도 검증했다. timestamp_review_summary.json, timestamp_review_pcm_verification.json 참고.']
 (D/'results_summary.txt').write_text('\n'.join(lines)+'\n',encoding='utf8')
 for args in [[],['--publish']]:subprocess.run([sys.executable,'-X','utf8',str(D/'make_report.py'),*args],check=True,stdout=subprocess.DEVNULL)
 published=R/'server/media/follow/1677/lipsync_census_20261116';mirror_errors=[]
 for row in rows:
  media=next((p for p in row['paths'] if p.startswith('server/media/')),None)
  selected=R/media if media else published/'clips'/f'{row["sha256"]}.mp4'
  if not selected.is_file() or hashlib.sha256(selected.read_bytes()).hexdigest()!=row['sha256']:mirror_errors.append(str(selected))
 put(D/'published_media_integrity.json',dict(checked=len(rows),all_published_video_files_match_source_sha256=not mirror_errors,errors=mirror_errors));assert not mirror_errors,mirror_errors[:5]
 print(json.dumps(dict(integrity=True,files=len(rows),timing=timings,summary=str(D/'results_summary.txt')),ensure_ascii=False))
if __name__=='__main__':main()
