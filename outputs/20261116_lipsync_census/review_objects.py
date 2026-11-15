"""Reproduce five archived, visually verified object false detections separately.
Raw automatic results remain immutable. Exact source/annotation SHA and box counts
are checked; no image masks or global detection threshold changes are applied.
"""
import json,hashlib,time
import run_audit as base
D,R=base.D,base.R
def read(p):return json.loads(p.read_text(encoding='utf8'))
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def main():
 base.setup()
 from booth_review_objects import ReviewedDetector
 case=R/'ouputd/20261113_40회_전체검증/case_04'
 manifest=read(case/'재판독_육안확인.json')
 assert manifest['visually_verified']
 for k in ['contact_sheet','coordinates']:
  assert sha(case/manifest[k])==manifest[k+'_sha256']
 rows=read(case/manifest['coordinates']);original=base.det;out=[]
 dest=D/'reviewed_objects';dest.mkdir(exist_ok=True)
 for row in rows:
  begin=time.time();src=case/row['clip'];assert sha(src)==row['sha256']
  expected=sum(map(len,row['frames_for_inspection'].values()))
  adapter=ReviewedDetector(original,row['frames_for_inspection'])
  full=base.audit.audit(src,base.mesh,adapter)
  assert full['frames']==row['frame_count'] and adapter.removed==expected
  base.det=ReviewedDetector(original,row['frames_for_inspection'])
  scratch=dest/f'{row["cut"]:02d}_face.mp4'
  try:
   info=base.crop(src,scratch,None)
   crop_removed=base.det.removed
   base.det=original
   face=base.audit.audit(scratch,base.mesh,original) if info['ok'] else {'class':'uncertain','reason':info['reason']}
  finally:
   base.det=original
   if scratch.exists():scratch.unlink()
  if full['class']=='near' and face['class']=='near':status='screen_pass'
  elif 'underarticulation' in (full['class'],face['class']):status='mouth_motion_flag'
  elif 'offset' in (full['class'],face['class']):status='sync_offset_flag'
  else:status='inconclusive'
  raw=read(D/'results'/f'{row["sha256"]}.json')
  result=dict(sha256=row['sha256'],source=str(src.relative_to(R)).replace('\\','/'),cut=row['cut'],raw_status=raw['status'],status=status,full=full,face=face,verified_object_detections=expected,crop_removed_before_end_or_abort=crop_removed,seconds=time.time()-begin)
  base.put(dest/f'{row["sha256"]}.json',result);out.append(result)
 summary=dict(scope='Exact five SHA-matched case_04 sources and 136 archived object boxes only; raw audit results are unchanged.',contact_sheet_reinspected=True,annotation=manifest,results=out)
 base.put(D/'reviewed_objects_summary.json',summary)
 print(json.dumps([dict(cut=r['cut'],before=r['raw_status'],after=r['status'],full=r['full']['class'],face=r['face']['class']) for r in out],ensure_ascii=False))
if __name__=='__main__':main()
