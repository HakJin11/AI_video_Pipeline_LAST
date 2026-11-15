from pathlib import Path
import json,html,sys,shutil
from summarize import summarize,D,R,LABEL
TITLE={'db_single_unique':'DB 단독 화자 · 중복 파일 제외','db_single_records':'DB 단독 화자 · 저장 컷 건수','suite40_first':'40회 실험 · 첫 생성','suite40_final':'40회 실험 · 마지막 선택','suite40_app_approved':'40회 실험 · 앱 승인분','latest_hangang_selected':'한강 · 최종 선택 8컷','latest_campus_selected':'캠퍼스 · 최종 선택 8컷','latest_lake_selected':'호수 · 최종 선택 8컷','db_multi_records':'2인 설정 컷 · 별도'}
TITLE['recent_db_three_complete_projects']='최근 DB 완료 3편 · 선택·보정 포함'
def main():
 summary,records=summarize();status=summary['all_unique_clips'];complete=status['complete']
 rows=[]
 for name in TITLE:
  s=summary['cohorts'][name];c=s['counts'];rate=f'{s["pass_rate_all"]:.1f}%' if s['complete'] else '진행 중'
  rows.append(f'<tr><th>{TITLE[name]}</th><td>{s["total"]}</td><td>{c.get("screen_pass",0)}</td><td>{c.get("sync_offset_flag",0)}</td><td>{c.get("mouth_motion_flag",0)}</td><td>{c.get("inconclusive",0)}</td><td>{rate}</td></tr>')
 publish='--publish' in sys.argv
 target=R/'server/media/follow/1677/lipsync_census_20261116'
 copied=0
 if publish:(target/'clips').mkdir(exist_ok=True,parents=True)
 role_rows=[]
 for role,rs in summary['by_role']['suite40_final'].items():
  rate=f'{rs["pass_rate_all"]:.1f}%' if rs['complete'] else '진행 중'
  role_rows.append(f'<tr><th>{role}</th><td>{rs["total"]}</td><td>{rs["counts"].get("screen_pass",0)}</td><td>{rate}</td></tr>')
 reviewed_note=''
 control_note=''
 timestamp_note='<p>원본 시간축 전수 확인: 4,569개 모두 프레임 간격 조건에 맞았습니다. 영상·음성 시작 시각이 41.667ms 다른 파일 2개는 별도 재측정했습니다. 원판정 −160ms→−120ms, 0ms→+40ms로 수치가 달라졌으며 통과/시차 의심 분류는 유지됐습니다. <a href="timestamp_review_summary.json">두 예외와 재측정</a> · <a href="timestamp_integrity.json">전체 PTS 근거</a></p>' if (D/'timestamp_review_summary.json').exists() else ''
 if (D/'controls_stress/summary.json').exists():
  cs=[];mode_names={'delay120':'음성 120ms 지연','advance120':'음성 120ms 앞당김','wrong_line':'다른 대사로 교체','freeze_open':'입이 가장 열린 한 프레임 고정','reverse_picture':'영상만 역재생'}
  for folder in ['controls','controls_stress']:
   manifest=json.loads((D/folder/'manifest.json').read_text(encoding='utf8'));observed={(r['cut'],r['mode']):r['status'] for r in json.loads((D/folder/'summary.json').read_text(encoding='utf8'))}
   for r in manifest:cs.append(f'<tr><td>{r["cut"]}</td><td>{mode_names[r["mode"]]}</td><td>{LABEL[observed[(r["cut"],r["mode"])]]}</td><td><a href="evidence.html?sha={r["sha256"]}">영상·판정 근거</a></td></tr>')
  control_note='<p>추가 대조: 입이 가장 열린 한 프레임을 고정한 8개는 전부 보류, 영상만 역재생한 8개는 시차 의심 4·보류 4였습니다. 두 경우 모두 원 음성의 디코딩 PCM과 프레임 수를 보존했습니다. 이 16개 중 자동 통과는 0개입니다. 보류를 원인 확정이나 정확도 100%로 해석하지 않습니다.</p><details><summary>검사 대조군 40개와 판정 근거 펼치기</summary><table><thead><tr><th>원래 컷</th><th>변조 조건</th><th>판정</th><th>확인</th></tr></thead><tbody>'+''.join(cs)+'</tbody></table></details>'
 cut_table=''
 if (D/'stratified_40.json').exists():
  detail=json.loads((D/'stratified_40.json').read_text(encoding='utf8'));cutrows=[]
  for v in detail['by_cut']:
   c=v['reviewed_counts'];cutrows.append('<tr>'+''.join(f'<td>{html.escape(str(x))}</td>' for x in [v['value'],' / '.join(v['lines']),c.get('screen_pass',0),c.get('sync_offset_flag',0),c.get('mouth_motion_flag',0),c.get('inconclusive',0),f'{v["reviewed_pass_rate"]:.1f}%'])+'</tr>')
  cut_table='<details><summary>40회 실험의 대사별 8컷 결과 펼치기</summary><p>각 대사 40개. 이 표만 위의 확인된 사물 오검출 재판독을 반영했습니다. 판독 보류는 확정 실패가 아닙니다.</p><div class="scroll"><table><thead><tr><th>컷</th><th>대사</th><th>통과</th><th>시차</th><th>입 움직임</th><th>보류</th><th>통과/40</th></tr></thead><tbody>'+''.join(cutrows)+'</tbody></table></div><p><a href="stratified_40.json">배우·장소·컷별 상세 집계와 원본 연결</a>. 배우별 역할·대사 분포가 달라 배우의 우열이나 원인으로 해석할 수 없습니다.</p></details>'
 if summary.get('reviewed_objects'):
  reviewed_rows=[]
  for key in ['db_single_unique','suite40_first','suite40_final']:
   v=summary['reviewed_objects']['cohorts'][key]
   reviewed_rows.append(f'{TITLE[key]} {v["counts"].get("screen_pass",0)}/{v["total"]} ({v["pass_rate_all"]:.1f}%)')
  reviewed_note='<h2>검사기의 배경 사물 오검출</h2><p>위 표는 자동 원판정입니다. 메뉴판·양파망을 얼굴로 잡은 5컷은 기존 육안 확인 위치 136개와 파일 해시를 대조하여 별도로 재측정했습니다. 보류 5컷이 통과 1·시차 의심 3·입 움직임 부족 1로 바뀌었습니다. 원래 결과를 덮어쓰지 않았습니다.</p><p>사물 재판독을 반영하면: '+ ' / '.join(reviewed_rows)+'</p><p><a href="reviewed_objects_summary.json">사물 재판독 근거·전체/얼굴 수치</a>. 과거 12.5%는 사물 재판독을 포함한 전체 화면만의 기준입니다. 이번 두 화면 기준과 개선률로 직접 비교하지 마세요.</p>'
 for r in records:
  if publish:
   media=next((p for p in r['paths'] if p.startswith('server/media/')),None)
   if media:r['href']='/media/'+'/'.join(__import__('urllib.parse',fromlist=['quote']).quote(p) for p in media[len('server/media/'):].split('/'))
   else:
    dst=target/'clips'/f'{r["sha256"]}.mp4'
    if not dst.exists():shutil.copy2(R/r['source'],dst);copied+=1
    r['href']='clips/'+dst.name
  else:r['href']='../../'+'/'.join(__import__('urllib.parse',fromlist=['quote']).quote(p) for p in r['source'].split('/'))
  r['result_href']='results/'+r['sha256']+'.json'
  r['search']=' '.join([r['source'],*r['paths'],r['kind'],*[str(c['project_id'])+' '+c.get('line','') for c in r['db_cuts']]])
 data=json.dumps(records,ensure_ascii=False).replace('</','<\\/')
 doc='''<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>립싱크 전수 재검증</title>
<style>body{font:16px/1.6 system-ui;margin:0;background:#f3f6fa;color:#142437}main{max-width:1240px;margin:auto;padding:28px}h1{margin-top:0}.note{background:#fff1cd;padding:14px;border-radius:8px}table{border-collapse:collapse;background:white;width:100%;font-size:14px}td,th{padding:9px;border-bottom:1px solid #dbe2e9;text-align:left}th{background:#e8eef6}input,select,button{font:inherit;padding:10px;border:1px solid #9babbc;border-radius:6px}nav{display:flex;gap:12px;flex-wrap:wrap;margin:18px 0}video{width:100%;max-height:60vh;background:black}a{color:#155a9b}small{color:#516171}.scroll{overflow:auto}.screen_pass{color:#176545}.mouth_motion_flag,.sync_offset_flag{color:#ab3434}.inconclusive{color:#7b5e13}#detail{word-break:break-all}</style>
<main><h1>립싱크 전수 재검증</h1><p>STATE · COUNT</p><p>AGGREGATE</p>
<p class="note"><strong>자동 기준 통과율입니다.</strong> 전체 화면과 얼굴 확대에서 모두 추정 시차가 ±40ms 이내이고 입 정체 표지가 없어야 통과로 셉니다. 한국어 음소별 완벽한 일치를 사람이 인증한 수치는 아닙니다. 판독 보류는 성공에 넣지 않았으며 확정 실패로도 단정하지 않습니다. 입 움직임 표지도 발화 중 닫힌 입의 비율을 이용한 의심 판정이며, 입술을 붙이는 발음까지 음소별로 확인한 결과는 아닙니다.</p>
<p>첫 생성, 마지막 선택, 보정 후보와 캐시는 서로 다른 집단입니다. 여러 번 만든 뒤 선택한 8/8을 새 입력의 성공 확률 100%로 사용하지 마세요. 과거 보고의 앱 승인 92.5%는 립싱크 통과율이 아닙니다.</p>
<div class="scroll"><table><thead><tr><th>집단</th><th>전체</th><th>자동 통과</th><th>시차 의심</th><th>입 움직임 부족</th><th>보류</th><th>통과/전체</th></tr></thead><tbody>COHORT_ROWS</tbody></table></div>
<h2>40회 실험의 역할별 마지막 결과</h2><table><thead><tr><th>역할</th><th>컷</th><th>자동 통과</th><th>비율</th></tr></thead><tbody>ROLE_ROWS</tbody></table><p>A는 1·4·5·8번, B는 2·3·7번, C는 6번 대사입니다. 배우 9명을 바꿔 배정한 과거 실험의 결과이며 특정 배우 한 명의 성공률이 아닙니다.</p><h2>검사 검증</h2><p>통과한 기준 영상의 음성을 ±120ms 이동한 16개는 시차 15개·보류 1개였습니다. 다른 대사를 넣은 8개는 시차 1개·보류 7개로 통과 0개였습니다. 작은 대조 표본이며 실제 전체 영상의 음소 정확도를 증명하지는 않습니다.</p>
REVIEWED_NOTE
CUT_TABLE
CONTROL_NOTE
TIMESTAMP_NOTE
<p><a href="protocol.json">검사 기준·모델 해시</a> · <a href="summary.json">전체 집계</a> · <a href="inventory.json">포함·제외·중복 목록</a> · <a href="cohorts.json">집단별 원본 연결</a> · <a href="visual_review_notes.json">16개 표본 프레임 확인 기록</a></p>
<h2>개별 영상 결과</h2><nav><input id="search" placeholder="프로젝트 번호·대사·폴더 검색" aria-label="검색"><select id="status" aria-label="판정"><option value="">모든 판정</option><option value="screen_pass">자동 통과</option><option value="sync_offset_flag">시차 의심</option><option value="mouth_motion_flag">입 움직임 부족 의심</option><option value="inconclusive">판독 보류</option><option value="no_speech">검출된 발화 없음</option><option value="error">검사 오류</option></select><select id="kind" aria-label="영상 종류"><option value="">모든 종류</option></select></nav>
<p id="count"></p><video id="player" controls preload="none" hidden></video><p id="detail">아래 영상 보기를 누르면 이 페이지에서 재생합니다.</p>
<div class="scroll"><table><thead><tr><th>영상</th><th>판정</th><th>전체/얼굴 시차(ms)</th><th>경로</th></tr></thead><tbody id="clips"></tbody></table></div><nav><button id="prev">이전 50개</button><button id="next">다음 50개</button></nav>
<p><small>서버 실행·GPU 렌더·TTS를 추가하지 않은 CPU 오프라인 검사입니다. 파일 해시로 같은 영상을 합쳤으며 비교 화면, 원본, 얼굴 확대 파생본, 음성 없는 파일과 합본은 별도 목록으로 분리했습니다. 분석 기준일의 저장 자료 전체가 대상이며 현재 버전의 무작위 생성 성능과 동일하지 않습니다.</small></p></main>
<script>const data=DATA,labels=LABELS;let page=0;const s=document.querySelector('#search'),st=document.querySelector('#status'),ki=document.querySelector('#kind'),body=document.querySelector('#clips'),player=document.querySelector('#player');[...new Set(data.map(r=>r.kind))].sort().forEach(k=>{const o=document.createElement('option');o.value=k;o.textContent=({archived_cut:'보관 컷',clip_cache:'완성 클립 캐시',db_multi_cut:'2인 설정 컷',db_single_cut:'단독 화자 설정 컷',edited_candidate:'보정 후보',first_attempt:'첫 시도',raw_attempt:'원시 생성'})[k]||k;ki.append(o)});
function render(){const q=s.value.toLowerCase();const rows=data.filter(r=>(!st.value||r.status===st.value)&&(!ki.value||r.kind===ki.value)&&(!q||(/^\\d+$/.test(q)?r.db_cuts.some(c=>String(c.project_id)===q)||r.paths.some(p=>p.includes('/follow/'+q+'/')||p.includes('/runs/'+q+'/')):r.search.toLowerCase().includes(q))));page=Math.max(0,Math.min(page,Math.max(0,Math.ceil(rows.length/50)-1)));document.querySelector('#count').textContent=`${rows.length}개 · ${page+1} / ${Math.max(1,Math.ceil(rows.length/50))}페이지`;body.replaceChildren();for(const r of rows.slice(page*50,page*50+50)){const tr=document.createElement('tr'),td=document.createElement('td'),b=document.createElement('button');b.textContent='영상 보기';b.onclick=()=>{player.hidden=false;player.src=r.href;player.play();document.querySelector('#detail').textContent=r.source+' | '+labels[r.status]+' | 전체 '+r.full_class+' / 얼굴 '+r.face_class};td.append(b);if(r.status!=='pending'){const a=document.createElement('a');a.href=r.result_href;a.textContent=' 검사 수치';a.target='_blank';td.append(a);const proof=document.createElement('a');proof.href='evidence.html?sha='+r.sha256;proof.textContent=' 판정 근거';proof.target='_blank';td.append(proof)}tr.append(td);for(const text of [labels[r.status],String(r.full_offset_ms??'보류')+' / '+String(r.face_offset_ms??'보류'),r.source]){const cell=document.createElement('td');cell.textContent=text;tr.append(cell)}tr.className=r.status;body.append(tr)}}for(const el of [s,st,ki])el.oninput=()=>{page=0;render()};document.querySelector('#prev').onclick=()=>{page--;render()};document.querySelector('#next').onclick=()=>{page++;render()};render();</script></html>'''
 doc=doc.replace('STATE','검사 완료' if complete else '검사 진행 중').replace('COUNT',f'{status["finished"]:,}/{status["total"]:,}개 검사 대상 고유 파일 · 전체 파일 {summary["inventory"]["paths"]:,}경로').replace('COHORT_ROWS',''.join(rows)).replace('ROLE_ROWS',''.join(role_rows)).replace('DATA',data).replace('LABELS',json.dumps(LABEL,ensure_ascii=False))
 doc=doc.replace('AGGREGATE',' · '.join(f'{LABEL[k]} {v:,}' for k,v in status['counts'].items())).replace('REVIEWED_NOTE',reviewed_note).replace('CUT_TABLE',cut_table).replace('CONTROL_NOTE',control_note).replace('TIMESTAMP_NOTE',timestamp_note)
 if publish:
  (target/'report.html').write_text(doc,encoding='utf8')
  for name in ['summary.json','protocol.json','inventory.json','cohorts.json','reviewed_objects_summary.json','visual_review_notes.json','stratified_40.json']:
   if (D/name).exists():shutil.copy2(D/name,target/name)
  (target/'results').mkdir(exist_ok=True)
  for p in (D/'results').glob('*.json'):
   dst=target/'results'/p.name
   if not dst.exists() or p.stat().st_mtime_ns!=dst.stat().st_mtime_ns:shutil.copy2(p,dst)
  print('Published',target,'new clip copies',copied)
 else:(D/'report.html').write_text(doc,encoding='utf8')
 print('HTML report saved; complete=',complete)
if __name__=='__main__':main()
