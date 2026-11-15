"""Align overlap at the actual first video PTS; keep originals and raw scores."""
import subprocess,json,hashlib
import run_audit as base
D,R=base.D,base.R
def read(p):return json.loads(p.read_text(encoding='utf8'))
def main():
 base.setup();folder=D/'timestamp_review';folder.mkdir(exist_ok=True);out=[]
 for row in read(D/'timestamp_integrity.json')['rows']:
  if not row['flags']:continue
  assert row['flags']==['audio/video stream start difference']
  src=R/row['source'];delay=-row['audio_minus_video_start_sec'];assert delay>0
  dst=folder/(row['sha256']+'.mp4')
  subprocess.run(['ffmpeg','-v','error','-y','-i',str(src),'-map','0:v','-map','0:a','-vf','setpts=PTS-STARTPTS','-af',f'atrim=start={delay:.9f},asetpts=PTS-STARTPTS','-c:v','libx264','-threads','1','-preset','fast','-crf','17','-c:a','pcm_s16le','-f','matroska',str(dst.with_suffix('.mkv'))],check=True)
  # The PCM-bearing MKV is analysis-only and preserves all overlapping decoded audio samples.
  dst=dst.with_suffix('.mkv');sha=hashlib.sha256(dst.read_bytes()).hexdigest();result=base.task(dict(sha256=sha,source=dst.relative_to(R).as_posix(),result_subdir='timestamp_review/results'));assert result['status']!='error',result
  raw=read(D/'results'/f'{row["sha256"]}.json');fixed=read(folder/'results'/f'{sha}.json')
  assert fixed['full']['frames']==row['expected_frames']
  out.append(dict(source_sha256=row['sha256'],source=row['source'],analysis_sha256=sha,analysis_file=dst.relative_to(D).as_posix(),original_video_start_sec=float(row['video_stream']['start_time']),original_audio_start_sec=float(row['audio_stream']['start_time']),audio_prefix_trimmed_sec=delay,method='Evaluate overlapping content starting at the first actual video PTS. Video PTS reset; audio prefix preceding first video PTS removed; PCM audio; original unchanged.',raw_status=raw['status'],reviewed_status=fixed['status'],raw_offsets={k:raw[k]['strong_offset_ms'] for k in ['full','face']},reviewed_offsets={k:fixed[k].get('strong_offset_ms') for k in ['full','face']}))
 base.put(D/'timestamp_review_summary.json',dict(reviews=out,scope='Two files with AV start offset only. Not new generation trials; raw records are immutable.'))
 print(json.dumps(out,ensure_ascii=False))
if __name__=='__main__':main()
