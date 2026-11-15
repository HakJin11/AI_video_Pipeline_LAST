from pathlib import Path
import json, shutil, sys, subprocess, hashlib, time
from prepare import D, R, OLD, PLACES, put
from render import read, ff, LENGTHS

BASE = R / 'server/media/follow/1677/final_native24.mp4'


def pcm(path):
    return hashlib.sha256(subprocess.check_output(['ffmpeg','-v','error','-i',str(path),'-vn','-f','s16le','-'])).hexdigest()


def probe(path):
    return json.loads(subprocess.check_output(['ffprobe','-v','error','-show_streams','-show_format','-of','json',str(path)],text=True))


def assemble(place):
    selections = read(D / f'{place}_selected.json')
    folder = D / f'cuts/{place}_final'
    folder.mkdir(exist_ok=True)
    files = []
    for selected in selections:
        record = read(D / f'evidence/{selected["name"]}_render.json')
        start = selected['head']
        for cut in record['cuts']:
            count = LENGTHS[cut-1]+(48 if cut==8 else 0)
            dest = folder / f'{cut:02d}.mp4'
            ff(['-i',D/f'raw/{record["name"]}.mp4','-an','-vf',
                f'trim=start_frame={start}:end_frame={start+count},setpts=N/(24*TB),scale=1280:720,setsar=1',
                '-r','24','-frames:v',count,'-c:v','libx264','-threads','2','-preset','veryfast','-crf','17','-pix_fmt','yuv420p',dest])
            files.append((cut,dest))
            start+=LENGTHS[cut-1]
    files.sort()
    assert [n for n,_ in files]==list(range(1,9))
    concat = D / f'{place}_cuts.txt'
    concat.write_text(''.join("file '"+p.as_posix()+"'\n" for _,p in files),encoding='utf8')
    dest=D/f'delivery/{place}_dialogue_24fps.mp4'
    ff(['-f','concat','-safe','0','-i',concat,'-i',BASE,'-map','0:v','-map','1:a',
        '-vf','setpts=N/(24*TB)','-r','24','-frames:v','299','-c:v','libx264','-threads','2','-preset','veryfast','-crf','17',
        '-c:a','copy','-movflags','+faststart',dest])
    info=probe(dest)
    stream=next(s for s in info['streams'] if s['codec_type']=='video')
    assert stream['avg_frame_rate']=='24/1' and int(stream['nb_frames'])==299
    same=pcm(dest)==pcm(BASE)
    assert same
    put(D/f'evidence/{place}_delivery_check.json',dict(probe=info,original_pcm_identical=same,new_tts_calls=0,
        sha256=hashlib.sha256(dest.read_bytes()).hexdigest(),selections=selections))
    return dest


def compare():
    from PIL import Image, ImageDraw, ImageFont
    canvas=Image.new('RGB',(1920,68),'#152337')
    draw=ImageDraw.Draw(canvas)
    font=ImageFont.truetype('C:/Windows/Fonts/malgunbd.ttf',28)
    for i,title in enumerate(['한강 산책로 · 기존 기준본','대학 캠퍼스 광장 · 새 시험','호수공원 산책로 · 새 시험']):
        draw.text((i*640+20,17),title,font=font,fill='white')
    banner=D/'comparison_header.png';canvas.save(banner)
    existing=OLD/'delivery/walking_dialogue_refined_24fps.mp4'
    shutil.copy2(existing,D/'delivery/hangang_dialogue_24fps.mp4')
    ff(['-i',existing,'-i',D/'delivery/campus_dialogue_24fps.mp4','-i',D/'delivery/lake_dialogue_24fps.mp4','-loop','1','-i',banner,
        '-filter_complex','[0:v]scale=640:360,setsar=1[a];[1:v]scale=640:360,setsar=1[b];[2:v]scale=640:360,setsar=1[c];[a][b][c]hstack=inputs=3[grid];[3:v][grid]vstack=inputs=2[v]',
        '-map','[v]','-map','0:a','-r','24','-frames:v','299','-c:v','libx264','-threads','2','-preset','veryfast','-crf','18','-c:a','copy','-movflags','+faststart',
        D/'delivery/three_places_compare_24fps.mp4'])
    assert pcm(D/'delivery/three_places_compare_24fps.mp4')==pcm(BASE)


if __name__=='__main__':
    for place in sys.argv[1:] or PLACES:
        assemble(place)
    if all((D/f'delivery/{place}_dialogue_24fps.mp4').exists() for place in PLACES):
        compare()
