"""Descriptive breakdown of the fixed 40-run experiment; no new renders."""
from pathlib import Path
import json,collections,sqlite3
D=Path(__file__).resolve().parent;R=D.parents[1]
def read(p):return json.loads(p.read_text(encoding='utf8'))
def main():
 suite=R/'ouputd/20261113_40회_전체검증'
 plan={p['number']:p for p in read(suite/'계획.json')}
 inv={r['sha256']:r for r in read(D/'inventory.json')['rows']}
 cohorts=read(D/'cohorts.json')['cohorts'];reviewed={r['sha256']:r for r in read(D/'reviewed_objects_summary.json')['results']}
 con=sqlite3.connect('file:'+str(R/'server/data/app.db').replace('\\','/')+'?mode=ro',uri=True)
 casts={r[0]:dict(project=r[1],role=r[2],character_id=r[3]) for r in con.execute('select id,project_id,label,character_id from follow_cast')};con.close()
 allrows=[];checks=[]
 for row in cohorts['suite40_final']:
  p=plan[row['case']];meta=read(suite/f'case_{row["case"]:02d}'/'실행결과.json')
  c=next(c for c in meta['cuts'] if c['position']==row['cut']-1);i='ABC'.index(row['role'])
  saved=[v for v in inv[row['sha256']]['db_cuts'] if v['project_id']==meta['pid'] and v['position']==row['cut']-1]
  for v in saved:
   cast=casts[v['cast_id']]
   checks.append(dict(case=row['case'],cut=row['cut'],expected_actor=p['actors'][i],saved_cast_id=v['cast_id'],saved_actor=cast['character_id'],match=p['actors'][i]==cast['character_id'] and meta['pid']==cast['project']))
  raw=read(D/'results'/f'{row["sha256"]}.json')
  allrows.append(dict(**row,actor=p['actors'][i],actor_name=p['names'][i],place=p['place'],line=c['line'],raw_status=raw['status'],reviewed_status=reviewed.get(row['sha256'],raw)['status']))
 def group(key):
  out=[]
  for value in sorted({r[key] for r in allrows},key=str):
   rows=[r for r in allrows if r[key]==value];total=len(rows);raw=collections.Counter(r['raw_status'] for r in rows);review=collections.Counter(r['reviewed_status'] for r in rows)
   out.append(dict(value=value,total=total,raw_counts=dict(raw),reviewed_counts=dict(review),raw_pass_rate=100*raw['screen_pass']/total,reviewed_pass_rate=100*review['screen_pass']/total,lines=sorted({r['line'] for r in rows}),roles=dict(collections.Counter(r['role'] for r in rows))))
  return out
 mismatches=[c for c in checks if not c['match']]
 value=dict(scope='Historical 40-run final selection only. Raw and verified object-review variants retained separately; not current first-try probability. Actor distribution across roles/lines differs, so this is not a causal actor ranking.',saved_cast_checks=len(checks),saved_cast_mismatches=mismatches,by_cut=group('cut'),by_actor_name=group('actor_name'),by_place=group('place'),rows=allrows)
 (D/'stratified_40.json').write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf8')
 assert not mismatches,mismatches
 print(json.dumps(dict(cast_checks=len(checks),cuts=[dict(cut=r['value'],line=r['lines'],pass_count=r['reviewed_counts'].get('screen_pass',0),total=r['total']) for r in value['by_cut']]),ensure_ascii=False))
if __name__=='__main__':main()
