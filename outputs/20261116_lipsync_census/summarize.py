from pathlib import Path
import json,collections,html,time
D=Path(__file__).resolve().parent;R=D.parents[1]
def read(p):return json.loads(p.read_text(encoding='utf8'))
def put(p,v):p.write_text(json.dumps(v,ensure_ascii=False,indent=2),encoding='utf8')
LABEL={'screen_pass':'자동 기준 통과','sync_offset_flag':'시차 의심','mouth_motion_flag':'입 움직임 부족 의심','inconclusive':'판독 보류','no_speech':'검출된 발화 없음','error':'검사 오류','pending':'미완료'}
def summarize():
 inventory=read(D/'inventory.json');cohorts=read(D/'cohorts.json')['cohorts'];results={p.stem:read(p) for p in (D/'results').glob('*.json')};eligible=[r for r in inventory['rows'] if r['audit_eligible']]
 def count(rows,overrides=None):
  c=collections.Counter((overrides or {}).get(r['sha256'],results.get(r['sha256'],{})).get('status','pending') for r in rows)
  return dict(total=len(rows),finished=len(rows)-c['pending'],counts=dict(c),pass_rate_all=round(100*c['screen_pass']/len(rows),3) if rows and c['pending']==0 else None,complete=c['pending']==0)
 allresult=count(eligible);stats={name:count(rows) for name,rows in cohorts.items()}
 bykind={kind:count([r for r in eligible if r['kind']==kind]) for kind in sorted({r['kind'] for r in eligible})}
 byrole={group:{role:count([r for r in cohorts[group] if r.get('role')==role]) for role in ['A','B','C']} for group in ['suite40_first','suite40_final','latest_hangang_selected','latest_campus_selected','latest_lake_selected']}
 db_unique=list({r['sha256']:r for r in cohorts['db_single_records']}.values());stats['db_single_unique']=count(db_unique)
 bydate={date:count([r for r in cohorts['db_single_records'] if r['created_at'][:10]==date]) for date in sorted({r['created_at'][:10] for r in cohorts['db_single_records']})}
 suite_success={}
 for group in ['suite40_first','suite40_final']:
  cases=collections.defaultdict(list)
  for row in cohorts[group]:cases[row['case']].append(row)
  suite_success[group]=dict(cases=len(cases),all_eight_screen_pass=sum(len(rows)==8 and all(results.get(r['sha256'],{}).get('status')=='screen_pass' for r in rows) for rows in cases.values()),complete=stats[group]['complete'])
 controls=read(D/'controls/summary.json') if (D/'controls/summary.json').exists() else []
 if (D/'controls_stress/summary.json').exists():controls+=read(D/'controls_stress/summary.json')
 value=dict(updated_at=time.time(),inventory=dict(paths=inventory['file_paths'],unique=inventory['unique_files'],eligible=len(eligible),excluded=len(inventory['rows'])-len(eligible)),all_unique_clips=allresult,cohorts=stats,by_kind=bykind,by_role=byrole,db_by_created_utc_date=bydate,suite_all_eight=suite_success,controls={mode:dict(collections.Counter(r['status'] for r in controls if r['mode']==mode)) for mode in ['delay120','advance120','wrong_line','freeze_open','reverse_picture']},disclaimer='Automatic screening pass is not phoneme-perfect human-verified success. Archived attempts and selected corrections must not be combined as first-attempt probability.')
 reviewed=read(D/'reviewed_objects_summary.json') if (D/'reviewed_objects_summary.json').exists() else None
 overrides={r['sha256']:r for r in reviewed['results']} if reviewed else {}
 if reviewed:
  value['reviewed_objects']=dict(scope=reviewed['scope'],affected_unique_clips=len(overrides),all_unique_clips=count(eligible,overrides),cohorts={**{name:count(rows,overrides) for name,rows in cohorts.items()},'db_single_unique':count(db_unique,overrides)},suite40_final_by_role={role:count([r for r in cohorts['suite40_final'] if r.get('role')==role],overrides) for role in ['A','B','C']})
 put(D/'summary.json',value)
 records=[]
 for row in eligible:
  result=results.get(row['sha256'],{});full=result.get('full',{});face=result.get('face',{})
  records.append(dict(sha256=row['sha256'],source=row['source'],paths=row['paths'],kind=row['kind'],db_cuts=row['db_cuts'],status=result.get('status','pending'),full_class=full.get('class'),face_class=face.get('class'),full_offset_ms=full.get('strong_offset_ms'),face_offset_ms=face.get('strong_offset_ms'),full_reason=full.get('reason'),face_reason=face.get('reason'),seconds=result.get('seconds')))
  if row['sha256'] in overrides:records[-1]['reviewed_status']=overrides[row['sha256']]['status']
 put(D/'clip_index.json',records)
 print(json.dumps(dict(done=allresult['finished'],total=allresult['total'],counts=allresult['counts'],cohorts=stats,all_eight=suite_success),ensure_ascii=False))
 return value,records
if __name__=='__main__':summarize()
