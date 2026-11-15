from pathlib import Path
import sys, json, time, shutil, subprocess, concurrent.futures, hashlib
from prepare import D, R, OLD, PLACES, put
from app import research_queue, scene_render

SELECTED = {
 'A1': dict(old='A1_v1', actor='A', cuts=[1], head=1),
 'B23': dict(old='B23_v3', actor='B', cuts=[2, 3], head=0),
 'A45': dict(old='A45_v3', actor='A', cuts=[4, 5], head=0),
 'C6': dict(old='C6_v6', actor='C', cuts=[6], head=1),
 'B7': dict(old='B7_v1', actor='B', cuts=[7], head=5),
 'A8stop': dict(old='A8stop_v5', actor='Astop', cuts=[8], head=2),
}
LENGTHS = [31, 33, 39, 31, 34, 33, 28, 22]


def ff(args):
    subprocess.run(['ffmpeg', '-v', 'error', '-y', *map(str, args)], check=True)


def read(path):
    return json.loads(path.read_text(encoding='utf8'))


def render(place, label, version='v1', seed=None, prompt_override=None, urls=None, stop_strength=1.0, end_strength=1.0):
    choice = SELECTED[label]
    old = read(OLD / f'evidence/{choice["old"]}_render.json')
    name = f'{place}_{label}_{version}'
    guide = D / f'inputs/{name}.wav'
    clean = D / f'inputs/{name}_clean.wav'
    shutil.copy2(OLD / f'inputs/{choice["old"]}.wav', guide)
    shutil.copy2(OLD / f'inputs/{choice["old"]}_clean.wav', clean)
    source = D / f'inputs/{place}_{choice["actor"]}.png'
    prompt = old['prompt']
    for a, b in [('empty riverside park', PLACES[place]['en']), ('riverside park', PLACES[place]['en']),
                 ('park', 'campus plaza' if place == 'campus' else 'lake promenade'),
                 ('bench and path', 'paving and path'), ('bench shifts right', 'nearby paving shifts right'),
                 ('distant skyline', 'distant campus buildings' if place == 'campus' else 'distant wooded hills')]:
        prompt = prompt.replace(a, b)
    prompt += ' Maintain the same broad open walking area throughout, continuous ground plane and coherent natural parallax. No change of location.'
    if prompt_override:
        prompt = prompt_override
    contexts = []
    if label == 'B7':
        previous = read(D / f'evidence/{place}_B23_selected.json')
        end = previous['head'] + 72 - 1
        folder = D / f'inputs/{name}_context'
        folder.mkdir(exist_ok=True)
        ff(['-i', D / f'raw/{previous["name"]}.mp4', '-vf', f'select=between(n\\,{end-8}\\,{end})',
            '-fps_mode', 'passthrough', folder / 'frame_%02d.png'])
        contexts = sorted(folder.glob('frame_*.png'))
        assert len(contexts) == 9
        source = contexts[0]
    began = time.time()
    with research_queue.worker_turn(urls=urls,journal=D / f'evidence/{name}_queue.jsonl') as worker:
        original = worker.run
        uploads = [worker.upload(p) for p in contexts]
        target = worker.upload(source) if label == 'A8stop' else None

        def graph_run(graph, timeout):
            if label in ('A1', 'B7'):
                graph['340:314']['inputs']['text'] = 'extra person, foreground head, crowd, full profile, closed mouth during speech, rubber mouth, frozen torso, stiff mannequin, sprinting, skating, camera cut, reversed walking direction, camera orbit, abrupt zoom, text, watermark'
            if contexts:
                ref = None
                for i, image in enumerate(uploads):
                    key = f'context_image_{i}'
                    graph[key] = dict(class_type='LoadImage', inputs=dict(image=image))
                    if ref is None:
                        ref = [key, 0]
                    else:
                        batch = f'context_batch_{i}'
                        graph[batch] = dict(class_type='ImageBatch', inputs=dict(image1=ref, image2=[key, 0]))
                        ref = [batch, 0]
                graph['340:297#0']['inputs']['input'] = ref
                graph['340:325#0']['inputs']['strength'] = 1.0
            if target:
                graph['stop_image'] = dict(class_type='LoadImage', inputs=dict(image=target))
                graph['stop_at_49'] = dict(class_type='LTXVAddGuide', inputs=dict(positive=['340:307#0', 0], negative=['340:307#0', 1],
                    vae=['340:317', 2], latent=['340:325#0', 0], image=['stop_image', 0], frame_idx=49, strength=stop_strength))
                scene_render._pin_end_frame(graph, '#0', strength=end_strength)
                graph['900#0']['inputs'].update(positive=['stop_at_49', 0], negative=['stop_at_49', 1],
                    latent=['stop_at_49', 2], image=['stop_image', 0])
            put(D / f'evidence/{name}_graph.json', graph)
            return original(graph, timeout)

        worker.run = graph_run
        actual_seed = old['seed'] if seed is None else seed
        dest = D / f'raw/{name}.mp4'
        scene_render.run_ltx_batch([dict(source_image=source, track=guide, voice=guide, prompt=prompt,
            duration_sec=old['render_duration'], seed=actual_seed, pin_end=False, dest=dest)], worker=worker)
        record = dict(name=name, place=place, label=label, cuts=choice['cuts'], head=choice['head'], prompt=prompt,
            seed=actual_seed, began=began, ended=time.time(), queue=worker.last_run, worker=str(worker.http.base_url),
            profile=worker.ltx_profile, source=str(source.relative_to(R)), guide_sha256=hashlib.sha256(guide.read_bytes()).hexdigest(),
            frames=sum(LENGTHS[n-1] for n in choice['cuts'])+(48 if label=='A8stop' else 0), new_tts_calls=0,
            stop_strength=stop_strength if label=='A8stop' else None,end_strength=end_strength if label=='A8stop' else None)
        put(D / f'evidence/{name}_render.json', record)
    make_trial(record)
    print(name, record['queue'], flush=True)
    return record


def make_trial(record, head=None):
    name = record['name']
    head = record['head'] if head is None else head
    count = record['frames']
    dest = D / f'delivery/{name}_h{head}.mp4'
    ff(['-i', D / f'raw/{name}.mp4', '-i', D / f'inputs/{name}_clean.wav', '-map', '0:v', '-map', '1:a',
        '-vf', f'trim=start_frame={head}:end_frame={head+count},setpts=N/(24*TB),scale=1280:720,setsar=1',
        '-r', '24', '-frames:v', count, '-c:v', 'libx264', '-threads', '2', '-preset', 'veryfast', '-crf', '17',
        '-c:a', 'aac', '-b:a', '192k', '-movflags', '+faststart', dest])
    return dest


if __name__ == '__main__':
    labels = ['A45'] if sys.argv[1] == 'pilot' else sys.argv[1:]
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(render, place, label) for label in labels for place in PLACES]
        for future in concurrent.futures.as_completed(futures):
            future.result()
