from pathlib import Path
import json, subprocess
D=Path(__file__).resolve().parent
F=D/'delivery'
def read(p):return json.loads(p.read_text(encoding='utf8'))
def put(p,v):p.write_text(json.dumps(v,ensure_ascii=False,indent=2),encoding='utf8')
rows=[]
labels={'near':'큰 시차 미검출','uncertain':'판독 보류','offset':'시차 검출','underarticulation':'입 움직임 부족'}
for place in ['campus','lake']:
 for item in read(D/f'{place}_selected.json'):
  a=read(D/f'evidence/{item["name"]}_h{item["head"]}_audit.json')
  for cut in a['cuts']:
   rows.append(dict(place=place,name=item['name'],head=item['head'],**cut))
put(F/'selected_audit.json',rows)
t=read(F/'timing.json')
def duration(v):return f'{int(v)//60}분 {round(v)%60:02d}초'
table='\n'.join(f'| {"캠퍼스" if r["place"]=="campus" else "호수"} | {r["cut"]} | {labels[r["full"]["class"]]} | {labels[r["face"]["class"]]} |' for r in rows)
body=f'''# 넓은 배경 보행 대화 비교 — 2026-11-16

이번 걷는 대화에는 한강 산책로, 넓은 캠퍼스 광장, 호수공원처럼 이동 경로가 보이는 장소가 적합하다. PC방·코인노래방·분식집·강의실은 이번 보행 후보에서 제외했다. 실내 장소를 전체 카탈로그에서 삭제하지 않았다.

## 영상

- [세 장소 8컷 비교](three_places_compare_24fps.mp4): 왼쪽 한강 기존본 / 가운데 캠퍼스 / 오른쪽 호수공원.
- [캠퍼스 새 8컷](campus_dialogue_24fps.mp4), [호수공원 새 8컷](lake_dialogue_24fps.mp4), [한강 기존 기준본](hangang_dialogue_24fps.mp4).
- [4·5번 같은 화자의 연결 구간만 비교](walking_segment_compare_24fps.mp4). 이 짧은 예시가 전체 립싱크 통과를 뜻하지 않는다.
- [재생 페이지](index.html).

새 장소의 결과는 **배경 적합성 실험본**이며 립싱크 완성본이 아니다. 기존 웹앱 기본 결과를 교체하지 않았다.

## 관찰과 남은 문제

1. **캠퍼스:** A의 4·5번 연속 장면에서 나무·벤치의 이동이 보여 걷는 느낌이 가장 명확하다. 다만 일부 얼굴 크기와 건물·나무 배치가 화자 전환에서 달라진다. 하나의 정확한 3D 공간이 유지됐다는 뜻은 아니다.
2. **호수공원:** 공간은 넓지만 먼 배경 변화가 작고 일부 컷은 배우만 옆으로 흐르는 느낌이 남는다. A 4·5번 화면 가장자리 optical flow는 640×360 기준 누적 약 −6px, 캠퍼스는 약 +42px다. 물리적 보행 속도 측정은 아니다.
3. **B:** 캠퍼스 2번 첫 대사에서 입 선행 약 120ms가 검출됐다. 이어지는 3번은 큰 시차가 검출되지 않아, 두 대사를 일괄 이동해 해결할 수 없다. 7번도 보류/입 움직임 부족이다.
4. **C 6번:** 캠퍼스는 입을 연 채 유지되는 구간이 있고, 호수는 발화 중 입이 작게 움직이다 옆으로 돌아 판독까지 어려워진다. 새 프롬프트 재시도가 개선을 보장하지 않았다. 통과로 처리하지 않는다.
5. **마지막 정지:** 강한 정지 참조는 입과 몸을 같이 멈추는 실패를 만들었다. 강도를 낮춘 v2는 손·머리가 움직이지만 시선이 정면으로 돌아오고 립싱크 판독은 여전히 보류다. 자연스러운 보행→정지 구현 완료로 보고하지 않는다.
6. 시작 사진 중 지나친 정면 확대, 너무 작은 전신, C 정체성 변화 후보는 거절하고 보관했다. 얼굴 크기만 측정하는 검사로는 잘못된 구도를 걸러내지 못했다.

한강을 보행 연출의 기준으로 두고, 넓은 장소 중에서도 근거리 나무·벤치·길 경계가 있어 이동을 읽기 쉬운 배경을 우선하는 것이 이번 결과에 맞다. 넓은 배경만으로 립싱크와 시선 오류가 해결되지는 않는다. 인물 간 실제 거리와 m/s 보행 속도는 단독 인물 생성으로 보장하지 못한다.

## 보존·검증

- 새 합본 각각 **24fps, 299프레임, 12.458초**. 원래 대사 구간 251프레임 + 끝의 조용한 여유 48프레임.
- 같은 화자 2·3번 및 4·5번은 각각 한 생성 영상의 연속 프레임을 사용했다.
- 기존 1677번 음성을 AAC 복사했다. 두 합본과 세 장소 비교의 디코딩 PCM SHA-256이 기존 음성과 동일하다. 새 TTS 호출 0. 추가 합본 음성 지연·대사 삭제 없음. 이것은 화면 입모양 일치와 별개다.
- 실제 워커 입력 WAV를 회수한 3건의 해시가 로컬과 일치했다. 해당 표본에서 TCP 전송 중 음성이 변한 증거는 없다.
- 아래 검사는 오프라인 실험 판독이다. 운영 생성 경로에 검사나 자동 재생성 시간을 추가하지 않았다. 서버 재시작도 하지 않았다.
- `near`는 큰 시차가 검출되지 않았다는 뜻이며 음소별 완벽한 일치를 인증하지 않는다. 짧은 대사·옆얼굴·작은 얼굴 때문에 full/face 판정이 엇갈린다. `uncertain`은 통과가 아니다.

| 장소 | 컷 | 전체 화면 검사 | 얼굴 확대 검사 |
|---|---:|---|---|
{table}

## 실제 시간과 GPU

- 첫 GPU 제출부터 두 합본 저장까지 **{duration(t['test_recorded_wall_sec'])}**.
- 우리 작업이 양쪽 모두 대기한 구간 **약 {duration(t['all_our_gpu_work_waiting_sec_estimate'])}** 제외 시 **약 {duration(t['recorded_elapsed_excluding_all_gpu_wait_estimate_sec'])}**.
- 이 수치는 **새 장소 2곳 × 8컷**, 시작 사진 20회, 영상 생성 19회(실패·재시도 포함), 중간 확인·편집을 포함한다. 한 편 8컷 렌더 속도와 비교하면 안 된다. 첫 제출 전 준비와 최종 문서·업로드 시간은 제외했다.
- 메인 28작업 / 보조 11작업. 두 GPU의 서버 실행 기록을 저장했다. 영상 실행시간 합은 {t['video_execution_sum_sec']:.2f}초, 선택된 영상 실행시간 합은 {t['selected_video_execution_sum_sec']:.2f}초로 서로 겹칠 수 있으므로 경과 시간과 다르다.
- 다른 작업을 중단하지 않고 ComfyUI FIFO에서 기다렸다. 보조가 기다려도 메인이 우리 작업을 실행 중이면 전체 타이머는 계속 센다. 대기 추정은 2초 폴링 오차가 있다.

## 이어서 작업할 때

`../campus_selected.json`, `../lake_selected.json`이 선택 목록이다. `../evidence`에 프롬프트/그래프/서버 실행 기록/독립 검사, `../raw`에 실패 포함 원시 영상, `../inputs`에 시작 사진·변경하지 않은 가이드 음성을 보존했다. 실험 스크립트는 원래 작업 폴더와 로컬 모델·기존 1677 음성을 전제로 하며 독립 설치 패키지가 아니다. 최신 후보가 더 좋다는 가정으로 v1을 v2로 자동 교체하지 말 것.
'''
(F/'README.md').write_text(body,encoding='utf8')
subprocess.run(['ffmpeg','-v','error','-y','-i',str(F/'three_places_compare_24fps.mp4'),'-filter_complex','[0:v]trim=start_frame=103:end_frame=168,setpts=N/(24*TB)[v];[0:a]atrim=start_sample=206000:end_sample=336000,asetpts=PTS-STARTPTS[a]','-map','[v]','-map','[a]','-r','24','-frames:v','65','-c:v','libx264','-threads','2','-crf','18','-c:a','aac','-movflags','+faststart',str(F/'walking_segment_compare_24fps.mp4')],check=True)
for name in ['hangang','campus','lake']:
 subprocess.run(['ffmpeg','-v','error','-y','-ss','4.8','-i',str(F/f'{name}_dialogue_24fps.mp4'),'-frames:v','1',str(F/f'{name}_poster.jpg')],check=True)
print('report and comparison excerpt saved')
