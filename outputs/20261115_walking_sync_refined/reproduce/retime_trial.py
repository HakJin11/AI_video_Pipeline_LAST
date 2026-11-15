import render_trial as r
import sys,json
label=sys.argv[1];head=int(sys.argv[2]);name=label+'_h'+str(head);rec=json.loads((r.D/f'evidence/{label}_render.json').read_text(encoding='utf8'));out=r.D/f'delivery/{name}_trial.mp4';N=rec['visible_frames']
tempo=rec.get('guide_tempo',1);vf=(f'trim=start_frame={head},setpts={tempo}*(PTS-STARTPTS),fps=24,trim=end_frame={N}' if tempo!=1 else f'trim=start_frame={head}:end_frame={head+N},setpts=N/(24*TB)')
r.ff(['-i',r.D/f'raw/{label}.mp4','-i',r.D/f'inputs/{label}_clean.wav','-map','0:v','-map','1:a','-vf',vf+',scale=1280:720,setsar=1','-r','24','-frames:v',N,'-c:v','libx264','-threads','2','-preset','veryfast','-crf','17','-c:a','aac','-b:a','192k','-movflags','+faststart',out])
r.put(r.D/f'evidence/{name}_edit.json',dict(source_raw=label,original_head=rec['head'],head=head,guide_tempo=tempo,visual_delay_ms=(rec['head']-head)/24*1000*tempo,audio_changed=False,frames=N))
