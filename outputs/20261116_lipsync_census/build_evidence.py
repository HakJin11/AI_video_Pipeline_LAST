"""Explain every stored verdict without promoting it to human-verified success."""
from pathlib import Path
import json,hashlib,statistics,shutil,zipfile,urllib.parse
D=Path(__file__).resolve().parent;R=D.parents[1]
def read(p):return json.loads(p.read_text(encoding='utf8'))
def put(p,v):p.parent.mkdir(parents=True,exist_ok=True);p.write_text(json.dumps(v,ensure_ascii=False,indent=2),encoding='utf8')
def view(v):
 if 'frames' not in v:return dict(available=False,reported_class=v['class'],reason=v.get('reason'),recomputed_class='uncertain')
 n=v['frames'];voiced=v['voiced'];readable=v['readable'];one=sum(x==1 for x in v['faces'])
 gates=dict(readable_at_least_7=readable>=7,readable_at_least_75pct_of_loud_frames=readable>=voiced*.75,single_face_in_at_least_70pct_of_all_frames=one>=n*.7)
 track=all(gates.values());s=v.get('sync');lag=[x[0] for x in s.values()] if s else [];gap=[x[1] for x in s.values()] if s else []
 sync_gates=dict(three_lag_estimates_available=bool(s) and len(s)==3,lag_spread_no_more_than_1_bin=bool(lag) and max(lag)-min(lag)<=1,all_lags_inside_5_bin_search_boundary=bool(lag) and max(map(abs,lag))<5,all_confidence_gaps_at_least_1_5=bool(gap) and min(gap)>=1.5)
 closed_gates=dict(track_usable=track,closed_in_at_least_60pct_of_readable_frames=v['closed']>=readable*.60,closed_streak_at_least_4=v['longest_voiced_closed']>=4)
 frozen=all(closed_gates.values());offset=int(statistics.median(lag))*40 if track and all(sync_gates.values()) else None
 computed='underarticulation' if frozen else ('offset' if abs(offset)>=80 else 'near') if offset is not None else 'uncertain'
 return dict(available=True,reported_class=v['class'],recomputed_class=computed,frames=n,fps=v['fps'],loud_frames=voiced,readable_loud_frames=readable,single_face_frames=one,closed_readable_frames=v['closed'],longest_closed_streak=v['longest_voiced_closed'],readable_loud_ratio=readable/voiced if voiced else None,single_face_ratio=one/n,closed_readable_ratio=v['closed']/readable if readable else None,tracking_gates=gates,sync_gates=sync_gates,mouth_flag_gates=closed_gates,lag_estimates={k:dict(lag_bins=x[0],lag_ms=x[0]*40,confidence_gap=x[1]) for k,x in (s or {}).items()},computed_offset_ms=offset,reason=v.get('reason'))
def expected_status(raw):
 if not raw['full']['voiced']:return 'no_speech'
 cs=[raw[k]['class'] for k in ['full','face']]
 if cs==['near','near']:return 'screen_pass'
 if 'underarticulation' in cs:return 'mouth_motion_flag'
 if 'offset' in cs:return 'sync_offset_flag'
 return 'inconclusive'
def main():
 assert read(D/'integrity.json')['complete'];inv=read(D/'inventory.json');rows=[r for r in inv['rows'] if r['audit_eligible']];primary_count=len(rows);control_rows=[]
 for folder in ['controls','controls_stress']:
  for c in read(D/folder/'manifest.json'):
   control_rows.append(dict(c,paths=[c['source']],kind='control',control_type=c['mode'],control_web_href=folder+'/'+Path(c['source']).name))
 rows+=control_rows
 assets=D/'assets';assets.mkdir(exist_ok=True)
 wheel=next((D/'scratch/plotly_package').glob('plotly-*.whl'))
 with zipfile.ZipFile(wheel) as z:
  (assets/'plotly.min.js').write_bytes(z.read('plotly/package_data/plotly.min.js'))
  license_name=next(n for n in z.namelist() if n.endswith('/LICENSE.txt') or n.endswith('/LICENSE'))
  (assets/'plotly-LICENSE.txt').write_bytes(z.read(license_name))
 put(assets/'provenance.json',dict(package=wheel.name,source='PyPI plotly wheel downloaded with pip download --no-deps; no system installation',wheel_sha256=hashlib.sha256(wheel.read_bytes()).hexdigest(),plotly_js_sha256=hashlib.sha256((assets/'plotly.min.js').read_bytes()).hexdigest()))
 reviewed={r['sha256']:r for r in read(D/'reviewed_objects_summary.json')['results']};checks=[]
 timestamps={r['sha256']:r for r in read(D/'timestamp_integrity.json')['rows']}
 timestamp_reviews={r['source_sha256']:r for r in read(D/'timestamp_review_summary.json')['reviews']}
 baselines={r['cut']:r['sha256'] for r in read(D/'cohorts.json')['cohorts']['latest_hangang_selected']}
 for row in rows:
  h=row['sha256'];raw_href=row.get('result_subdir','results')+'/'+h+'.json';raw=read(D/raw_href);views={k:view(raw[k]) for k in ['full','face']}
  assert all(v['reported_class']==v['recomputed_class'] for v in views.values()),h
  assert expected_status(raw)==raw['status'],h
  media=next((p for p in row['paths'] if p.startswith('server/media/')),None)
  esc=lambda p:'/'.join(urllib.parse.quote(v) for v in p.split('/'))
  item=dict(sha256=h,source=row['source'],paths=row['paths'],kind=row['kind'],raw_href=raw_href,control_type=row.get('control_type'),raw_status=raw['status'],human_phoneme_verified=False,human_review_scope='No full-video human phoneme score. Selected still-frame observations and object-box review are documented separately.',why=views,original_record_canonical_sha256=hashlib.sha256(json.dumps(raw,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest(),canonicalization='UTF-8 JSON, ensure_ascii=False, recursively sorted keys, compact separators',local_href='../../'+esc(row['source']),web_href=row.get('control_web_href') or ('/media/'+esc(media[len('server/media/'):]) if media else 'clips/'+h+'.mp4'))
  if h in reviewed:item['object_review']=dict(status=reviewed[h]['status'],why={k:view(reviewed[h][k]) for k in ['full','face']},note='Only 136 exact archived object detection boxes across five source clips were excluded; this is not human phoneme verification.')
  if h in timestamps:item['timestamps']=timestamps[h]
  if h in timestamp_reviews:item['timestamp_review']=timestamp_reviews[h]
  if row.get('control_type'):item['control_source_sha256']=row.get('source_sha256') or baselines[row['cut']]
  put(D/'evidence'/f'{h}.json',item);checks.append(h)
 put(D/'evidence_integrity.json',dict(expected_primary=primary_count,explained_primary=primary_count,controls_separate=len(control_rows),explained_including_controls=len(checks),all_raw_classifications_recomputed_from_stored_metrics=True,all_combined_statuses_match=True,human_phoneme_success_rate_established=False,note='This verifies reporting/logic consistency, not independent model accuracy. Audio loudness gates are not speech recognition. Full and face views use the same model and are not independent human raters.'))
 put(D/'control_index.json',control_rows)
 source=D/'evidence_template.html';shutil.copy2(source,D/'evidence.html')
 target=R/'server/media/follow/1677/lipsync_census_20261116';target.mkdir(parents=True,exist_ok=True)
 for name in ['assets','evidence','reviewed_objects','controls','controls_stress','timestamp_review']:shutil.copytree(D/name,target/name,dirs_exist_ok=True)
 for name in ['evidence.html','evidence_integrity.json','integrity.json','published_media_integrity.json','timing.json','results_summary.txt','control_index.json','timestamp_integrity.json','timestamp_review_summary.json','timestamp_review_pcm_verification.json']:shutil.copy2(D/name,target/name)
 print(json.dumps(dict(explained=len(checks),model_accuracy_claimed=False,human_success_claimed=False),ensure_ascii=False))
if __name__=='__main__':main()
