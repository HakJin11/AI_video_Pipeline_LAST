import prepare_cast as p
import time,shutil
src=p.D/'inputs/B.png';failed=p.D/'inputs/B_foreground_rejected.png';shutil.copy2(src,failed)
prompt='Remove the large blurry head and shoulder in the left foreground completely, filling that area with the natural continuation of the empty riverside path, grass, railing and water. Keep ONLY the single black T-shirt man in the middle of the picture. Keep his face, clothing, walking pose, size and position unchanged. Keep all other scenery, perspective, sunlight and colors unchanged. The left and right edges of the frame show only scenery. No foreground person, no other people, no text.'
with p.comfy_client.render_session(),p.comfy_client.gpu_turn('remove-unwanted-foreground'):
 t=time.monotonic();start=time.time();p.fr._qwen_edit1(failed,prompt,src,49264247)
 p.put(p.D/'evidence/still_B_cleanup.json',dict(prompt=prompt,start=start,seconds=round(time.monotonic()-t,2),sha256=p.sha(src)));print('cleaned',round(time.monotonic()-t,2),flush=True)
