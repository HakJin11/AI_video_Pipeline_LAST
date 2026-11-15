"""Controls are isolated from the production/archive success-rate denominator."""
from pathlib import Path
import json,hashlib,subprocess,concurrent.futures
from run_audit import D,R,setup,task,put
def run():
 folder=D/'controls';folder.mkdir(exist_ok=True)
 originals=R/'outputs/20261115_립싱크_보행거리_개선/cuts';rows=[]
 # A1->A4, A4->A5, A5->A8, A8->A1, B2->B3, B3->B7, B7->B2; C6->B3.
 other={1:4,2:3,3:7,4:5,5:8,6:3,7:2,8:1}
 for n in range(1,9):
  src=originals/f'{n:02d}.mp4'
  for mode in ['delay120','advance120','wrong_line']:
   dst=folder/f'{n:02d}_{mode}.mp4'
   if not dst.exists():
    if mode=='wrong_line':cmd=['-i',src,'-i',originals/f'{other[n]:02d}.mp4','-map','0:v','-map','1:a','-af','apad']
    else:cmd=['-i',src,'-map','0:v','-map','0:a','-af','adelay=120:all=1,apad' if mode=='delay120' else 'atrim=start=0.12,asetpts=PTS-STARTPTS,apad']
    subprocess.run(['ffmpeg','-v','error','-y',*map(str,cmd),'-c:v','copy','-c:a','aac','-b:a','192k','-shortest',str(dst)],check=True)
   rows.append(dict(sha256=hashlib.sha256(dst.read_bytes()).hexdigest(),source=dst.relative_to(R).as_posix(),result_subdir='controls/results',cut=n,mode=mode))
 put(folder/'manifest.json',rows)
 with concurrent.futures.ProcessPoolExecutor(max_workers=2,initializer=setup) as pool:
  for row,result in zip(rows,pool.map(task,rows)):print(row['cut'],row['mode'],result['status'],flush=True)
 out=[]
 for r in rows:
  j=json.loads((D/r['result_subdir']/f'{r["sha256"]}.json').read_text(encoding='utf8'));out.append(dict(cut=r['cut'],mode=r['mode'],status=j['status'],full=j.get('full',{}).get('strong_offset_ms'),face=j.get('face',{}).get('strong_offset_ms')))
 put(folder/'summary.json',out)
if __name__=='__main__':run()
