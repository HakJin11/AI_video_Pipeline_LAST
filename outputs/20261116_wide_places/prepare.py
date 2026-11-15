from pathlib import Path
import sys, json, time, copy, hashlib, concurrent.futures

D = Path(__file__).resolve().parent
R = D.parents[1]
OLD = R / 'outputs/20261115_립싱크_보행거리_개선'
sys.path.insert(0, str(R / 'server'))
from app import research_queue, local_images, follow_render as fr, comfy_client
from PIL import Image

PLACES = {
    'campus': dict(ko='대학 캠퍼스 광장', en='a spacious South Korean university campus pedestrian plaza, a broad pale stone walkway runs horizontally across the foreground, open lawn behind it, widely spaced mature ginkgo trees and low concrete benches set back from the walkway, a modest red-brick university library and glass academic building far behind the lawn'),
    'lake': dict(ko='호수공원 산책로', en='a spacious South Korean lake park promenade, a broad gently worn light concrete path runs horizontally across the foreground, a low dark railing beyond a strip of grass, a wide natural lake and softly forested hills in the distance, a few widely spaced willow trees and low benches set well back from the walking area'),
}
REFS = {'A': 'A_closer_walk.png', 'B': 'B_closer.png', 'C': 'C_closer.png', 'Astop': 'A_walk_end.png'}
for folder in ['inputs', 'raw', 'evidence', 'delivery', 'cuts']:
    (D / folder).mkdir(exist_ok=True)


def put(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf8')


def save_image(worker, outputs, dest):
    item = next(item for out in outputs.values() for item in out.get('images', []) if item.get('type') == 'output')
    response = worker.http.get('/view', params={k: item[k] for k in ('filename', 'subfolder', 'type') if k in item}, timeout=30)
    response.raise_for_status()
    tmp = dest.with_suffix('.part')
    tmp.write_bytes(response.content)
    with Image.open(tmp) as image:
        image.verify()
    tmp.replace(dest)


def plate(place):
    info = PLACES[place]
    prompt = ('An unstaged, photorealistic location photograph of ' + info['en'] + '. '
              'Eye-level camera looking across the walkway toward the far landscape, 35mm lens, level horizon, generous unobstructed walking space from the left to the right edge. '
              'Soft late-afternoon daylight, restrained natural colors, ordinary surface wear and subtle irregularities in paving, physically consistent shadows, detailed but not oversharpened. '
              'Real place, no people, no text, no large object or furniture in the foreground, no CGI or glossy architectural rendering. Horizontal 16:9 composition.')
    seed = 1611202601 + list(PLACES).index(place)
    graph = local_images._graph(prompt, seed, width=1344, height=768)
    dest = D / f'inputs/{place}_background.png'
    began = time.time()
    with research_queue.worker_turn([comfy_client.base_url()], D / f'evidence/{place}_background_queue.jsonl') as worker:
        outputs = worker.run(graph, timeout=600)
        save_image(worker, outputs, dest)
        put(D / f'evidence/{place}_background.json', dict(kind='background', place=place, prompt=prompt, seed=seed,
            began=began, ended=time.time(), queue=worker.last_run, sha256=hashlib.sha256(dest.read_bytes()).hexdigest()))
    print('background', place, flush=True)


def actor(place, actor, close=False, urls=None):
    info = PLACES[place]
    ref = OLD / 'inputs' / REFS[actor]
    who = 'woman' if actor.startswith('A') else 'man'
    prompt = (f'A candid live-action film still of ONLY the exact {who} in image 2, now at the location in image 1. '
              'Use image 1 for the entire environment, walkway, distant scenery and lighting. '
              'Preserve the exact face, hair, clothes, body proportions and readable three-quarter face angle of image 2. '
              'Match image 2 for the size and position of the person in frame, with both eyes and the whole mouth clearly visible. '
              'The single person is taking a small relaxed step toward screen left, face gently angled just left of camera, shoulders and hips following the walking direction. '
              'Use a natural medium shot with head, torso and arm movement readable, head fully inside the frame with some breathing room. '
              'Place the person on the broad unobstructed foreground path; the open space extends naturally beyond both sides. '
              'The background is continuous real scenery behind the person, with matching perspective, natural depth of field, soft directional light and realistic contact shadows. '
              'Keep distant buildings, trees or hills far away rather than immediately behind the head. '
              'Only one person, no foreground shoulder or head, no companions, no text. '
              f'The location is {info["en"]}.')
    if actor == 'Astop':
        prompt = prompt.replace('is taking a small relaxed step toward screen left', 'has just finished a small step toward screen left, standing with a relaxed balanced posture')
    seed = 1611202620 + 10 * list(PLACES).index(place) + list(REFS).index(actor)
    dest = D / f'inputs/{place}_{actor}.png'
    if close:
        prompt = (f'Keep the exact {who} in image 1 at exactly the same size, framing and pose as image 1. '
                  'Change only the background to the outdoor location of image 2, matching its natural daylight on the face and clothes. '
                  'A medium conversation shot framed from the top of the head to the hips. The head is near the upper edge with a little headroom, the face is large, both eyes and the mouth clearly visible. '
                  'The hips are at the lower frame edge; no knees or feet are shown. The person is close to the camera in the foreground. '
                  'Keep the exact facial identity, hair, clothing, gaze direction and body posture of image 1. '
                  'The wide open path, grass, distant water or buildings from image 2 are behind the person, receding naturally into the distance. '
                  'The setting has space to walk but the camera does not move far from the person. One person only, no other people, no text, natural location photography.')
        seed += 100
        if dest.exists():
            import shutil
            shutil.copy2(dest, dest.with_name(dest.stem+'_wide_rejected.png'))
            evidence = D / f'evidence/{place}_{actor}_still.json'
            if evidence.exists():
                shutil.copy2(evidence, evidence.with_name(evidence.stem+'_wide_rejected.json'))
    began = time.time()
    with research_queue.worker_turn(urls=urls,journal=D / f'evidence/{place}_{actor}_still_queue.jsonl') as worker:
        graph = copy.deepcopy(fr._COMPOSE_TEMPLATE)
        graph['41']['inputs']['image'] = worker.upload(ref if close else D / f'inputs/{place}_background.png')
        graph['83']['inputs']['image'] = worker.upload(D / f'inputs/{place}_background.png' if close else ref)
        for encoder in ('170:151', '170:149'):
            graph[encoder]['inputs'].pop('image3', None)
        graph['170:151']['inputs']['prompt'] = prompt
        graph['170:149']['inputs']['prompt'] = 'extra person, foreground shoulder, crowd, duplicate, small distant face, profile face, distorted face, extra limbs, cut off head, text, watermark, studio backdrop, pasted cutout'
        graph['170:169']['inputs']['seed'] = seed
        graph['170:168']['inputs']['value'] = True
        graph['900'] = dict(class_type='LoadImage', inputs=dict(image=worker.upload(fr._wide_canvas())))
        graph['901'] = dict(class_type='FluxKontextImageScale', inputs=dict(image=['900', 0]))
        graph['170:156']['inputs']['pixels'] = ['901', 0]
        outputs = worker.run(graph, timeout=600)
        save_image(worker, outputs, dest)
        put(D / f'evidence/{place}_{actor}_still.json', dict(kind='composite', place=place, actor=actor, prompt=prompt, seed=seed,
            began=began, ended=time.time(), queue=worker.last_run, reference=str(ref.relative_to(R)),
            sha256=hashlib.sha256(dest.read_bytes()).hexdigest()))
    print('actor', place, actor, flush=True)


if __name__ == '__main__':
    if sys.argv[1] == 'close':
        actor(sys.argv[2],sys.argv[3],close=True,urls=[sys.argv[4]] if len(sys.argv)>4 else None)
    elif sys.argv[1] == 'pilot':
        for place in PLACES:
            plate(place)
            actor(place, 'A')
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            tasks = [pool.submit(actor, place, role) for role in sys.argv[1:] or ['B', 'C', 'Astop'] for place in PLACES]
            for task in concurrent.futures.as_completed(tasks):
                task.result()
