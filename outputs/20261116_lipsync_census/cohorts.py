from pathlib import Path
import json,hashlib,collections
D=Path(__file__).resolve().parent;R=D.parents[1]
def read(p):return json.loads(p.read_text(encoding='utf8'))
def put(p,v):p.write_text(json.dumps(v,ensure_ascii=False,indent=2),encoding='utf8')
def build():
 inv=read(D/'inventory.json');by_path={p:r for r in inv['rows'] for p in r['paths']};by_sha={r['sha256']:r for r in inv['rows']};cohorts=collections.defaultdict(list);missing=[]
 def add(group,path=None,sha=None,**meta):
  rel=path.relative_to(R).as_posix() if isinstance(path,Path) else path
  row=by_path.get(rel) if rel else by_sha.get(sha)
  if not row:missing.append(dict(group=group,path=rel,sha256=sha,**meta));return
  cohorts[group].append(dict(sha256=row['sha256'],source=row['source'],eligible=row['audit_eligible'],**meta))
 for r in inv['rows']:
  for c in r['db_cuts']:
   add('db_single_records' if c['people']==1 else 'db_multi_records',sha=r['sha256'],project=c['project_id'],cut_id=c['id'],cut=c['position']+1,actor=c['cast_id'],line=c['line'],created_at=c['created_at'])
 project_counts=collections.Counter(r['project'] for r in cohorts['db_single_records'])
 latest=sorted([pid for pid,n in project_counts.items() if n==8])[-3:]
 cohorts['recent_db_three_complete_projects']=[dict(r) for r in cohorts['db_single_records'] if r['project'] in latest]
 suite=R/'ouputd/20261113_40회_전체검증'
 for p in sorted(suite.glob('case_*/실행결과.json')):
  case=int(p.parent.name[-2:]);data=read(p);attempts=read(p.parent/'GPU_실행증거.json')['attempts']
  for c in data['cuts']:
   n=c['position']+1;m=read(p.parent/'측정'/f'{n:02d}.json');last=add('suite40_final',sha=m.get('sha256'),case=case,cut=n,role='A' if n in [1,4,5,8] else 'B' if n in [2,3,7] else 'C',app_status=c['status'])
   if c['status']=='done':add('suite40_app_approved',sha=m.get('sha256'),case=case,cut=n)
   a=[a for a in attempts if a['cut']==n]
   if max(x['attempt'] for x in a)>1:
    add('suite40_first',path=p.parent/'초기시도'/f'{n:02d}'/'첫시도_검토용.mp4',case=case,cut=n,role='A' if n in [1,4,5,8] else 'B' if n in [2,3,7] else 'C')
   else:add('suite40_first',sha=m.get('sha256'),case=case,cut=n,role='A' if n in [1,4,5,8] else 'B' if n in [2,3,7] else 'C')
 old=R/'outputs/20261115_립싱크_보행거리_개선'
 for n in range(1,9):add('latest_hangang_selected',path=old/f'cuts/{n:02d}.mp4',cut=n,role='A' if n in [1,4,5,8] else 'B' if n in [2,3,7] else 'C')
 wide=R/'outputs/20261116_넓은배경_보행비교'
 for place in ['campus','lake']:
  for choice in read(wide/f'{place}_selected.json'):
   rec=read(wide/f'evidence/{choice["name"]}_render.json')
   for n in rec['cuts']:add(f'latest_{place}_selected',path=wide/f'cuts/{choice["name"]}_h{choice["head"]}/{n:02d}.mp4',cut=n,role='A' if n in [1,4,5,8] else 'B' if n in [2,3,7] else 'C')
 value=dict(cohorts=dict(cohorts),missing=missing,denominator_notes='DB records count logical saved cut rows; file totals deduplicate exact SHA. First and final cohorts share unchanged clips; do not sum them. Latest clips are selected after retries, not first-attempt probability.')
 put(D/'cohorts.json',value);print(json.dumps(dict(groups={k:len(v) for k,v in cohorts.items()},missing=missing),ensure_ascii=False))
 return value
if __name__=='__main__':build()
