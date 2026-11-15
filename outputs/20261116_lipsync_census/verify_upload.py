"""Verify remote branch commit and every archived manifest entry against Git blobs."""
from pathlib import Path
import subprocess,json,hashlib
D=Path(__file__).resolve().parent;W=Path.home()/'Documents/GitHub/AI_video_Pipeline_research_20261115';folder='outputs/20261116_lipsync_census'
def git(*args,**kw):return subprocess.check_output(['git',*args],cwd=W,**kw)
def main():
 head=git('rev-parse','HEAD').decode().strip()
 remote=git('ls-remote','origin','refs/heads/main').decode().split()[0];assert remote==head
 git('fetch','origin','main');assert git('rev-parse','FETCH_HEAD').decode().strip()==head
 mapping={}
 for line in git('ls-tree','-r','-z',head,'--',folder).split(b'\0'):
  if line:
   meta,path=line.split(b'\t',1);mapping[path.decode()]=meta.split()[2].decode()
 manifest=json.loads((W/folder/'manifest.json').read_text(encoding='utf8'));entries=manifest['files']
 expected={folder+'/'+r['file']:r for r in entries};assert set(mapping)==set(expected)|{folder+'/manifest.json'}
 paths=list(expected);request=('\n'.join(mapping[p] for p in paths)+'\n').encode()
 proc=subprocess.run(['git','cat-file','--batch'],cwd=W,input=request,capture_output=True,check=True);payload=proc.stdout;pos=0
 for path in paths:
  end=payload.index(b'\n',pos);header=payload[pos:end].split();size=int(header[2]);pos=end+1;data=payload[pos:pos+size];pos+=size+1
  entry=expected[path];assert size==entry['bytes'] and hashlib.sha256(data).hexdigest()==entry['sha256'],path
 value=dict(commit=head,remote_main_matches=True,fetch_head_matches=True,manifest_files_verified=len(entries),remote_tree_file_count=len(mapping),all_manifest_sizes_and_sha256_match=True,url='https://github.com/HakJin11/AI_video_Pipeline_LAST/tree/main/'+folder)
 (D/'GitHub_upload_check.json').write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf8');print(json.dumps(value))
if __name__=='__main__':main()
