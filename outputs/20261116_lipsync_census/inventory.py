from pathlib import Path
import json,hashlib,subprocess,sqlite3,concurrent.futures,collections,time,re
D=Path(__file__).resolve().parent;R=D.parents[1]
def put(p,x):p.write_text(json.dumps(x,ensure_ascii=False,indent=2),encoding='utf8')
def probe(p):
 try:
  j=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_streams','-show_format','-of','json',str(p)],stderr=subprocess.PIPE,timeout=30))
  vs=[s for s in j['streams'] if s['codec_type']=='video'];aus=[s for s in j['streams'] if s['codec_type']=='audio']
  if not vs:return dict(error='no video')
  v=vs[0];return dict(duration=float(j['format']['duration']),width=v['width'],height=v['height'],fps=v['avg_frame_rate'],frames=v.get('nb_frames'),audio=bool(aus),audio_duration=float(aus[0].get('duration',0)) if aus else None)
 except Exception as e:return dict(error=str(e))
def digest(p):
 before=p.stat();h=hashlib.sha256(p.read_bytes()).hexdigest();after=p.stat()
 return p,h,before.st_size,before.st_size==after.st_size and before.st_mtime_ns==after.st_mtime_ns
def main():
 started=time.time();cutmap=collections.defaultdict(list);refs=set();finals=set();compares=set()
 conn=sqlite3.connect('file:'+str(R/'server/data/app.db').replace('\\','/')+'?mode=ro',uri=True);conn.row_factory=sqlite3.Row
 cuts=[dict(r) for r in conn.execute('select id,project_id,position,people,status,clip_path,clip_sec,created_at,cast_id,line,ref_clip_path from follow_cuts where clip_path is not null')]
 projects=[dict(r) for r in conn.execute('select id,title,ref_video_path,final_video_path,compare_video_path from follow_projects')];conn.close()
 for c in cuts:
  cutmap['server/media/'+c['clip_path'].replace('\\','/')].append(c)
  if c['ref_clip_path']:refs.add('server/media/'+c['ref_clip_path'].replace('\\','/'))
 for p in projects:
  for key,target in [('ref_video_path',refs),('final_video_path',finals),('compare_video_path',compares)]:
   if p[key]:target.add('server/media/'+p[key].replace('\\','/'))
 review_mirror=R/'server/media/follow/1677/lipsync_census_20261116'
 paths=[p for root in [R/'outputs',R/'ouputd',R/'server/media'] for p in root.rglob('*.mp4') if D not in p.parents and review_mirror not in p.parents]
 groups={};changed=[]
 with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
  for p,h,size,stable in pool.map(digest,paths):
   rel=p.relative_to(R).as_posix()
   if not stable:changed.append(rel);continue
   g=groups.setdefault(h,dict(sha256=h,bytes=size,paths=[],db_cuts=[]));g['paths'].append(rel);g['db_cuts'].extend(cutmap.get(rel,[]))
 print('hashed',len(paths),'paths',len(groups),'unique',flush=True)
 def enrich(g):
  paths=g['paths'];g['source']=next((p for p in paths if p in cutmap),paths[0]);meta=probe(R/g['source']);g['probe']=meta
  joined='|'.join(paths);names=[Path(p).name.lower() for p in paths]
  if meta.get('error'):kind='unreadable'
  elif g['db_cuts']:kind='db_single_cut' if all(c['people']==1 for c in g['db_cuts']) else 'db_multi_cut'
  elif any(p in refs for p in paths) or '/reference-inputs/' in joined:kind='reference'
  elif any(p in compares for p in paths) or meta['width']/meta['height']>2.1 or any(any(k in n for k in ['compare','비교','동시','검토전용']) for n in names):kind='comparison'
  elif any('/대사바꿔치기_대조군/' in p or '/controls/' in p or '/대조군/' in p for p in paths):kind='control'
  elif any(n.endswith('_face.mp4') or n.startswith('face_') for n in names) or (meta['width']==meta['height'] and meta['width'] in [224,448]):kind='face_analysis'
  elif any(p in finals for p in paths) or meta['duration']>8 or (meta['duration']>=6 and any(any(k in n for k in ['전체','합본','final','dialogue','8컷','8cuts']) for n in names)):kind='assembled_or_long'
  elif '/comfy-output/' in joined or '/raw/' in joined or '/시도/' in joined:kind='raw_attempt'
  elif any(any(k in p for k in ['보정','repair','correct','edited','시작점','cpu','fixed']) for p in paths):kind='edited_candidate'
  elif any('/clip-cache/' in p or '/_clips/' in p for p in paths):kind='clip_cache'
  elif any('/초기시도/' in p for p in paths):kind='first_attempt'
  else:kind='archived_cut'
  g['kind']=kind
  g['audit_eligible']=not meta.get('error') and meta.get('audio',False) and meta.get('duration',0)>=.35 and kind not in ['comparison','reference','control','face_analysis','assembled_or_long']
  if not g['audit_eligible']:g['exclusion']=kind if kind in ['comparison','reference','control','face_analysis','assembled_or_long','unreadable'] else ('no_audio' if not meta.get('audio') else 'too_short')
  return g
 with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
  rows=list(pool.map(enrich,groups.values()))
 put(D/'inventory.json',dict(started=started,completed=time.time(),roots=['outputs','ouputd','server/media'],file_paths=len(paths),unique_files=len(rows),changed_during_read=changed,db_cut_rows=len(cuts),rows=rows))
 summary=dict(paths=len(paths),unique=len(rows),eligible=sum(r['audit_eligible'] for r in rows),kinds=dict(collections.Counter(r['kind'] for r in rows)),excluded=dict(collections.Counter(r.get('exclusion') for r in rows if not r['audit_eligible'])),elapsed=round(time.time()-started,2))
 put(D/'inventory_summary.json',summary);print(json.dumps(summary,ensure_ascii=False),flush=True)
if __name__=='__main__':main()
