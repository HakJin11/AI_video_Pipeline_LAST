from pathlib import Path
import shutil
from prepare import D, R

PAGE = '''<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>넓은 배경 · 보행 대화 비교</title><style>
body{margin:0;background:#111d29;color:#eef3f8;font:16px/1.6 system-ui}main{max-width:1200px;margin:auto;padding:24px 18px}h1{font-size:26px;margin:0 0 8px}p{color:#c5d2df}button,a{touch-action:manipulation}nav{display:flex;flex-wrap:wrap;gap:10px;margin:18px 0}button{font:inherit;border:1px solid #59748b;border-radius:8px;background:#243c50;color:white;padding:12px 18px;cursor:pointer}button[aria-pressed=true]{background:#b6d8e9;color:#142330}video{width:100%;max-height:66vh;background:black;border-radius:8px}a{color:#b9deef}.note{font-size:14px}section{margin-top:26px}
</style><main><h1>넓은 배경에서 걷고 멈추며 대화하기</h1><p>같은 대사 · 같은 배우 · 24fps · 화자별 8컷</p>
<nav aria-label="장소 선택"><button data-src="hangang_dialogue_24fps.mp4" aria-pressed="true">한강 산책로 · 기존</button><button data-src="campus_dialogue_24fps.mp4" aria-pressed="false">대학 캠퍼스 광장</button><button data-src="lake_dialogue_24fps.mp4" aria-pressed="false">호수공원 산책로</button></nav>
<p><strong>배경 적합성 실험본입니다.</strong> B의 첫 대사·7번, C 6번, 마지막 정지 컷의 립싱크와 시선 문제가 남았습니다.</p>
<video id="placeVideo" controls playsinline preload="metadata" poster="hangang_poster.jpg" src="hangang_dialogue_24fps.mp4"></video>
<button id="replay">선택한 장소 처음부터 재생</button>
<section><h2>세 장소를 같은 시점으로 비교</h2><video id="compareVideo" controls playsinline preload="metadata" src="three_places_compare_24fps.mp4"></video><button id="comparePlay">세 장소 비교 재생</button></section>
<p class="note">한강은 기존 전달본, 캠퍼스와 호수공원은 새 생성 시험입니다. 기존 결과를 교체하지 않았습니다. 구체적인 판독 결과와 남은 문제는 아래 기록을 확인해 주세요.</p>
<p><a href="README.md">판독·시간·한계 기록</a> · <a href="timing.json">실측 기록</a></p></main>
<script>
const player=document.querySelector('#placeVideo'),compare=document.querySelector('#compareVideo');
document.querySelectorAll('nav button').forEach(button=>button.onclick=()=>{compare.pause();player.pause();document.querySelectorAll('nav button').forEach(b=>b.setAttribute('aria-pressed',String(b===button)));player.poster=button.dataset.src.replace('_dialogue_24fps.mp4','_poster.jpg');player.src=button.dataset.src;player.load();player.play();});
document.querySelector('#replay').onclick=()=>{compare.pause();player.currentTime=0;player.play();};
document.querySelector('#comparePlay').onclick=()=>{player.pause();compare.currentTime=0;compare.play();};
</script></html>'''

if __name__ == '__main__':
    target = R / 'server/media/follow/1677/wide_places_compare'
    target.mkdir(exist_ok=True)
    for name in ('hangang_dialogue_24fps.mp4','campus_dialogue_24fps.mp4','lake_dialogue_24fps.mp4','three_places_compare_24fps.mp4','walking_segment_compare_24fps.mp4','hangang_poster.jpg','campus_poster.jpg','lake_poster.jpg','README.md','timing.json'):
        shutil.copy2(D/'delivery'/name,target/name)
    (D/'delivery/index.html').write_text(PAGE,encoding='utf8')
    (target/'index.html').write_text(PAGE,encoding='utf8')
    print('http://127.0.0.1:8010/media/follow/1677/wide_places_compare/index.html',flush=True)
