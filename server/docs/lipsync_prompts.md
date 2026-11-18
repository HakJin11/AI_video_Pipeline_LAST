# 립싱크 프롬프트 정리 (2026-11-18 기준 운영 코드)

말하는 컷의 입 모양이 음성을 따라가도록 LTX 2.3 영상 프롬프트를 어떻게 바꿨는지 정리한다. 코드는 대부분 `app/follow_render.py`에 있다.

이 문서는 프롬프트 변경을 기록한 것이다. **실제 음소별 립싱크 성공률은 아직 확정되지 않았다**(아래 "근거와 한계"). "나아졌다"는 말은 아래에 적은 측정 범위 안에서만 쓴다.

## 1. 지금 말하는 컷 하나에 들어가는 프롬프트 구조

`cut_prompt_parts` → `join_prompt`가 만든다. 예시는 1833 챕터 2("아 진짜...", 한 사람, 클로즈업)다.

```
A 1.38-second candid live-action conversation shot, continuing from the supplied first frame.
The single actor keeps the established three-quarter angle and focuses at eye height just beyond the right edge.
The face stays readable in the selected framing.
The visible speaker follows the supplied voice: lips round or spread with the vowels, briefly meet on
lip-closed sounds and open again with the next voiced beat. The jaw moves naturally; the eyes and cheeks
carry the emotion during speech. ...(Ollama가 쓴 원본 연기 메모)...

scene: The same spot as the first frame: the background behind the speaker stays the place ...
character: the same face, proportions, skin tone and hair as in the first frame, ...
audio: the speaker follows the timing of the supplied voice, including its pauses. Stay on the speaker in one
continuous shot. Keep the mouth visible as it shapes the final syllable; hold the same view for a beat after the voice ends.
speech timing: Follow the recorded rhythm from the first audible syllable, ... Let the last audible vowel or
consonant finish with the recording before relaxing the mouth.
camera: Steady handheld framing with minimal sway. Keep the speaker centered in the same area. head-and-shoulders close-up, ...
```

## 2. 립싱크 때문에 바꾼 것

| 바꾼 것 | 코드 | 이유 |
|---|---|---|
| **말하는 입 지시**: 모음에서 입을 둥글게·넓게, 입술 닫는 소리에서 잠깐 닫고 다음 소리에서 연다. 턱은 자연스럽게, 감정은 눈과 볼로 | `_SPEAKING_CUE` | 감정 연기를 턱으로 하면 말하는 동안 입이 굳었다 |
| **끝음절 지시**: 마지막 음절이 끝날 때까지 입이 보이게 하고, 소리가 끝난 뒤 한 박자 같은 화면을 유지한다 | `_SPEECH_END_CUE` | 말끝 전에 고개를 돌리거나 컷이 넘어가며 마지막 입 모양이 잘렸다 |
| **speech timing 줄**: 대사 글자를 보고 붙인다. 첫 소리가 ㅁ·ㅂ·ㅃ·ㅍ이면 "직전에 입술을 닫았다 연다", 첫 단어 끝이 ㅁ·ㅂ이면 "잠깐 닫고 쉬지 않고 다음 단어로". 마지막 소리는 녹음과 함께 끝낸다 | `_speech_beats` | 시계(타이밍)는 녹음 음성이 맡는다. 글자로는 눈에 보이는 입 모양만 알려 준다 |
| **턱 잠금 표현 제거**: 연기 메모의 "tense / tight / clenched / locked jaw"를 지우거나 "tension around the eyes"로 바꾼다 | `_free_speaking_jaw`, `_JAW_LOCK` | 1484·1486 프롬프트가 "턱에 힘, 입 닫은 연기"를 지시했고, 대사 중 입이 거의 닫혔다 |
| **실제 길이 표시**: "A 1.38-second ..."에 음성을 맞춘 뒤의 실제 길이(`fitted_seconds`)를 쓴다. 음성이 아직 없으면 초를 쓰지 않는다 | `cut_prompt_parts` | 11/13 23회까지 184컷 중 49컷에서 길이 지시가 1프레임 이상 틀렸고, 20컷은 지시한 끝 시각을 넘어서도 소리가 났다 |
| **카메라 지시는 카메라 줄 하나만**: 연기 메모 안의 카메라 이동 문장은 지우고, 고른 카메라 문장만 남긴다 | `_without_camera_cues`, `_camera_line` | 메모에 "camera pushes in" 같은 말이 섞이면 얼굴이 화면 밖으로 나가 입을 못 읽었다 |
| **한국어 대사와 "Korean" 단어를 넣지 않는다** | `join_prompt` | 넣으면 모델이 자막 같은 한글을 그렸다. 입 재시도 문구도 대사 원문 대신 "녹음에 맞춰"라고 쓴다 |
| **입 덧그리기 없음**: 생성 뒤 Wav2Lip 96×96으로 입을 덧그리던 단계를 뺐다 | `_finish_cut` | 입 주변이 뿌옇게 번지고 자연스러움이 사라졌다(사용자 지적, 11/17). 지금은 GPU가 만든 입을 그대로 쓴다 |

같은 시기에 함께 들어간 화면 안정 변경(립싱크 자체는 아님):
- 한 사람 클로즈업 + 고른 장소: 장소 설명 대신 "첫 화면의 장소 유지" 문장을 쓴다(`_CLOSEUP_SCENE`). 클로즈업 사진에 없는 잔디·돗자리를 그리려다 다른 장소로 튀던 문제다. 같은 사진·시드 A/B에서 튐 26.1/55.8 → 0.6/0.7.
- 한 사람 컷의 팬은 핸드헬드로 찍는다(`_steady_camera`). 사람은 멈추고 배경만 흐르던 문제다.
- 모델이 그린 자막을 컷마다 검사하고, 걸리면 새 시드로 한 번 다시 만든다(`app/caption_check.py`).
- 바로 앞 챕터와 같은 사람이 이어지는 챕터는 앞 챕터의 시선을 따른다(`routes/follow._chain_looks`).

## 3. 근거와 한계

- **11/15 보행 대화 최종 8컷**(`outputs/20261115_walking_sync_refined`): 전체 화면 검사와 얼굴 확대 검사 모두 `near`였고, 세 가지 시차 추정이 ±40ms 안이었다. 테이크를 골라 쓴 결과이고, 음소별 정답을 보장하지 않는다.
- **11/16 저장 영상 전수 검사**(`outputs/20261116_lipsync_census`, 4,569개): 단독 화자 설정 840파일 중 자동 통과는 161개(19.2%)였다. 자동 통과를 실제 성공으로 단정하지 않는다. 보류를 실패로 바꾸지도 않는다.
- **1486 C 6번 프롬프트 A/B**(턱 잠금 제거만 바꿈): 입이 거의 닫힌 프레임이 A 10, B 12로 개선이 입증되지 않았다. 턱 잠금 제거는 "턱을 잠그라는 지시를 주지 않는다"는 원칙으로 유지한다.
- **1777 → 1783**(같은 시드, 11/17): 입 덧그리기를 뺀 뒤 입술과 치아가 선명해졌다. 립싱크 정확도는 따로 재지 않았다.
- 2026-11-18 운영 코드 기준 서버 테스트 115개가 통과했다.
