from pathlib import Path
import sys,json,time,subprocess,shutil,hashlib,datetime
D=Path(__file__).resolve().parent;R=D.parents[1];F=D/'delivery';M=R/'server/media/follow/1677/walking_sync_revision';M.mkdir(exist_ok=True);sys.path.insert(0,str(R/'server/scripts'))
from booth_media_integrity import probe,range_match
from booth_trim_trial import pcm_hash
from PIL import Image,ImageDraw,ImageFont
import cv2 as cv,numpy as np
def read(p):return json.loads(p.read_text(encoding='utf8'))
def put(p,v):p.write_text(json.dumps(v,ensure_ascii=False,indent=2),encoding='utf8',newline='\n')
def ff(args):subprocess.run(['ffmpeg','-v','error','-y',*map(str,args)],check=True)
def union(rows):
 merged=[]
 for s,e in sorted((r['start'],r['start']+r['seconds']) for r in rows):
  if merged and s<=merged[-1][1]:merged[-1][1]=max(e,merged[-1][1])
  else:merged.append([s,e])
 return round(sum(e-s for s,e in merged),2)
full=F/'walking_dialogue_refined_24fps.mp4';old=R/'outputs/20261115_같은동선_대화/delivery/same_direction_dialogue_stop_24fps.mp4';t=time.monotonic()
banner=Image.new('RGB',(1920,40),'#152337');dr=ImageDraw.Draw(banner);font=ImageFont.truetype('C:/Windows/Fonts/malgun.ttf',22);dr.text((14,5),'이전 · 전신 / 옆얼굴 보행',font=font,fill='white');dr.text((974,5),'이번 · 발화 재생성 / 시차·구도 보정 · 24fps',font=font,fill='white');banner.save(D/'compare_banner.png')
compare=F/'before_after_walking_sync_24fps.mp4'
ff(['-i',old,'-i',full,'-loop','1','-framerate','24','-i',D/'compare_banner.png','-filter_complex','[0:v]scale=960:540,setsar=1[a];[1:v]scale=960:540,setsar=1[b];[a][b]hstack=inputs=2:shortest=1,pad=1920:580:0:40[c];[c][2:v]overlay=0:0:shortest=1[v]','-map','[v]','-map','1:a','-frames:v','299','-r','24','-c:v','libx264','-crf','19','-preset','veryfast','-threads','2','-c:a','copy','-movflags','+faststart',compare]);assert pcm_hash(compare)==pcm_hash(full)
shutil.copy2(D/'cuts/08.mp4',F/'last_line_and_settle_24fps.mp4')
selected=read(D/'selected.json');alljobs=[read(p) for p in (D/'evidence').glob('*_render.json')];chosen=[read(D/f"evidence/{v['raw']}_render.json") for v in selected];photos=[read(p) for p in (D/'evidence').glob('still_*.json')]
timing=dict(selected_video_jobs=len(chosen),all_video_jobs=len(alljobs),selected_video_request_seconds=union(chosen),all_video_request_seconds=union(alljobs),still_request_seconds=union(photos),last_assembly_and_full_audit_seconds=read(F/'verification.json')['offline_assembly_audit_seconds'],last_face_audit_seconds=read(F/'final_face_checks.json')['seconds'],comparison_seconds=round(time.monotonic()-t,2),measurement_started_at=read(D/'inspection_start.json')['start'],completed_at=time.time(),worker_devices=sorted({r['device'] for r in alljobs}),helper_note='Helper was occupied by a separate job at the checks; no helper jobs were interrupted or attributed to this experiment.',not_a_single_request_benchmark=True)
timing['elapsed_since_measured_start_seconds']=round(timing['completed_at']-timing['measurement_started_at'],2);timing['elapsed_since_first_script_created_seconds']=round(timing['completed_at']-(D/'check_workers.py').stat().st_ctime,2)
put(F/'timing.json',timing);put(F/'all_render_records.json',alljobs);put(F/'selected_render_records.json',chosen);put(F/'still_records.json',photos)
cap=cv.VideoCapture(str(full));frames=[]
while True:
 ok,f=cap.read()
 if not ok:break
 frames.append(cv.resize(f,(640,360)))
cap.release();flows=[]
for x,y in zip(frames[-24:],frames[-23:]):
 field=cv.calcOpticalFlowFarneback(cv.cvtColor(x,cv.COLOR_BGR2GRAY),cv.cvtColor(y,cv.COLOR_BGR2GRAY),None,.5,3,21,3,5,1.2,0);flows.append(float(np.median(field[140:260,510:625,0])))
stop=dict(last_second_unique_frames=len({hashlib.sha256(f.tobytes()).hexdigest() for f in frames[-24:]}),last_second_background_horizontal_median_pixels_per_frame=float(np.median(flows)),no_post_render_repeated_frames=True,feet_not_visible='The closer framing cannot establish exact foot contact or metric walking speed.');put(F/'stop_observation.json',stop)
rows=read(F/'final_face_checks.json')['cuts'];lines=['빨리빨리','아 진짜...','야 보드게임 뭐 이런 거 재밌나?','레드버튼에','게임 진짜 많아','여자랑 와야 되는데','그냥 코노나 가자','한 번만...'];table='\n'.join(f"| {r['cut']} | {lines[r['cut']-1]} | {r.get('class')} | {r.get('strong_offset_ms')} | {r.get('readable')}/{r.get('voiced')} |" for r in rows)
mins=lambda x:f'{int(x//60)}분 {round(x%60):02d}초'
report=f'''# 보행 대화 · 립싱크와 구도 수정 시험

[24fps 수정본](walking_dialogue_refined_24fps.mp4) · [수정 전후 비교](before_after_walking_sync_24fps.mp4) · [마지막 대사와 정지](last_line_and_settle_24fps.mp4)

## 결과

24fps, 1280×720, 299프레임, 12.458333초. 원래 10.458333초 대사를 그대로 쓰고 뒤에 2초의 무음 동작 구간을 유지했다. 최종 합본의 AAC 스트림을 원본 1677에서 복사했고 디코딩 PCM도 완전히 같다. 새 TTS 생성, 상체 고정, 입 영역 덧씌우기는 0회다. 음성/영상 시작 시차는 0ms이며 모든 최종 프레임이 의도한 컷 순서와 일치한다.

2·3번과 4·5번은 각각 한 테이크다. 표시는 8컷이지만 선택된 영상 생성 작업은 6개다. 새 시작 사진·발화 프롬프트·보행 연기를 시험하고, 원시 영상의 시작점을 2~4프레임 조정해 음성과 맞췄다. 최종 선택에는 음성 속도를 바꾼 실험을 쓰지 않았다. C의 속도 변형 가이드 시험은 실패 후보로만 보관했다.

같은 배우라도 시작 사진의 촬영 거리가 달라 화면 크기가 튀던 부분을 테이크별로 맞췄다. 전체 화면에 같은 확대와 부드러운 수평 크롭을 적용해 몸·목·배경을 함께 유지한다. 인물과 배경을 따로 고정하거나 스크롤하지 않았다. 얼굴을 읽을 수 있는 허리 위 구도라 이전 전신 영상보다 걷는 발은 덜 보인다.

## 컷별 독립 확인

원본 크기의 검사와 얼굴 확대 검사를 모두 저장했다. 아래 표는 두 번째 검사다. 이전 영상도 동일한 확대 방법으로 검사했으며 7컷 판정 불확실, 7번 입 움직임 부족이었다. 얼굴 확대는 분석용이며 전달 영상에서 얼굴만 따로 합성하지 않았다.

| 컷 | 대사 | 판정 | 시차 추정(ms) | 판독/발화 프레임 |
|---|---|---|---:|---:|
{table}

`near`는 세 시차 추정이 가까우며 0 또는 ±40ms 범위라는 뜻이다. 음소별 완벽 일치를 보증하지 않는다. `uncertain`는 약한 신호, 추정 간 불일치 또는 얼굴 판독 부족이며 통과로 세지 않는다. 특히 긴 테이크의 평균이 짧은 대사의 입 정체를 가릴 수 있어 8컷을 따로 다시 검사했다. B의 첫 생성 묶음은 이 단계에서 탈락하고 다시 생성했다.

## 보행·거리의 남은 한계

인물의 화면상 크기와 시선 높이를 맞추고, 느린 짧은 보폭과 같은 방향의 추적 카메라를 지시했다. 실제 보행 속도와 인물 간 간격을 하나의 3D 공간에서 강제하거나 미터 단위로 검증하지는 못했다. A의 첫 이동과 C의 화면 내 이동량에는 차이가 남으며, 프롬프트만으로 보폭·카메라 속도를 완전히 같게 만들었다고 주장하지 않는다. 다른 화자가 말하는 동안의 이동을 공통 세계 좌표에서 시뮬레이션한 결과도 아니다.

마지막 컷은 큰 이동 대신 짧은 동작이 가라앉으며 서 있는 장면이다. 마지막 1초에 서로 다른 디코딩 프레임은 {stop['last_second_unique_frames']}개이며, 관측한 배경 영역의 수평 이동 중앙값은 {stop['last_second_background_horizontal_median_pixels_per_frame']:.4f}px/프레임(640×360 측정)이다. 발이 보이지 않으므로 발 디딤까지 완벽한 정지라고 단정하지 않는다.

## 실측 시간

- 선택된 6개 영상 요청 실행 구간 합: **{mins(timing['selected_video_request_seconds'])}**.
- 실패·대조군 포함 {len(alljobs)}개 영상 요청 실행 구간 합: **{mins(timing['all_video_request_seconds'])}**.
- 사진 준비·수정 요청: **{mins(timing['still_request_seconds'])}**.
- 이번 기록 시작부터 비교본 완성까지: **{mins(timing['elapsed_since_first_script_created_seconds'])}**. 검사, 코드 수정, 재시도, 검토를 포함한다. 최초 읽기 작업은 이 기록 전에 시작되었을 수 있다.
- 마지막 합본·전체 화면 검사 {timing['last_assembly_and_full_audit_seconds']:.2f}초, 확대 검사 {timing['last_face_audit_seconds']:.2f}초. 여러 차례 앞선 진단 시간은 전체 경과 시간에 포함된다.

이번 영상 생성은 메인 RTX 4080 SUPER에서 수행했다. 보조 RTX 4070 Ti SUPER는 확인 시 별도 작업 중이어서 중단하거나 이번 실험의 동시 실행으로 계산하지 않았다. 위 선택 시간은 여러 시도에서 고른 작업의 합이며, 새 요청 1건의 8컷 처리 시간이나 두 GPU 성능 측정이 아니다.

## 저장 및 적용

실험 원시 출력·실패 후보·선택 정보·검사 결과를 보관했다. 운영 웹앱의 기존 결과, DB, 기본 워크플로, 자동 검사 경로는 바꾸지 않았다. 연구용 미디어만 별도 경로에 복사했다.

[전체 검사](verification.json) · [확대 검사](final_face_checks.json) · [시간](timing.json) · [선택 프롬프트](selected_render_records.json) · [전체 생성 기록](all_render_records.json) · [화면 크기와 크롭](framing.json)
'''
(F/'README.md').write_text(report,encoding='utf8',newline='\n')
html='''<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>보행 대화 · 립싱크 수정 비교</title><style>body{max-width:1100px;margin:18px auto;padding:0 16px;background:#142132;color:#f2f6fc;font:16px/1.6 system-ui}h1{font-size:24px}h2{font-size:20px}video{display:block;width:100%;max-height:65vh;background:#000;object-fit:contain}button{padding:12px 18px;margin:8px 0;background:#d8e8ff;color:#152337;border:0;border-radius:5px}a{color:#b1d7ff}</style><h1>보행 대화 · 립싱크 수정본</h1><p>24fps · 12.46초 · 기존 음성 유지</p><video id="final" controls playsinline preload="auto" src="walking_dialogue_refined_24fps.mp4"></video><button onclick="document.getElementById('final').currentTime=0;document.getElementById('final').play()">수정본 처음부터 재생</button><h2>이전 / 이번 비교</h2><video id="compare" controls playsinline preload="metadata" src="before_after_walking_sync_24fps.mp4"></video><button onclick="document.getElementById('compare').currentTime=0;document.getElementById('compare').play()">비교본 처음부터 재생</button><p>인물 간 실제 거리와 발 디딤까지 완전히 검증한 결과는 아닙니다. 컷별 판독 결과와 남은 한계를 기록했습니다.</p><p><a href="README.md">결과·실측 시간·남은 문제</a></p></html>''';(F/'index.html').write_text(html,encoding='utf8',newline='\n')
checks={}
for name in ['walking_dialogue_refined_24fps.mp4','before_after_walking_sync_24fps.mp4','last_line_and_settle_24fps.mp4','README.md','index.html']:
 p=F/name;shutil.copy2(p,M/name)
 if p.suffix=='.mp4':checks[name]=dict(probe=probe(p),http_range_matches=range_match(M/name),sha256=hashlib.sha256(p.read_bytes()).hexdigest());assert checks[name]['http_range_matches']
put(F/'delivery_check.json',checks);print(json.dumps(timing,ensure_ascii=False,indent=2),flush=True)
