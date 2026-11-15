from prepare import D,R,OLD,PLACES,put,save_image
from app import research_queue,follow_render as fr
import copy,time,shutil,concurrent.futures,sys


def match(place,role):
    dest=D/f'inputs/{place}_{role}.png'
    if dest.exists():shutil.copy2(dest,dest.with_name(dest.stem+'_close_rejected.png'))
    reference=OLD/'inputs'/('A_closer_walk.png' if role=='A' else 'C_closer.png')
    who='woman' if role=='A' else 'striped-shirt man'
    prompt=(f'Replace ONLY the black-shirt man in image 1 with the {who} from image 2. '
            'Keep image 1 exactly for camera position, framing, the size and position of the person, the three-quarter face angle looking toward screen left, and the natural walking posture. '
            'Keep the precise face, hair and clothing of the person in image 2. '
            'Preserve all of the background from image 1 with the same geometry and perspective. Match the daylight and shadows naturally. '
            f'Exactly one {who}, no other people, empty scenery at both frame edges. No text.')
    seed=1611202800+(10 if place=='lake' else 0)+(1 if role=='A' else 2)
    start=time.time()
    with research_queue.worker_turn(journal=D/f'evidence/{place}_{role}_layout_queue.jsonl') as worker:
        graph=copy.deepcopy(fr._COMPOSE_TEMPLATE)
        graph['41']['inputs']['image']=worker.upload(D/f'inputs/{place}_B.png')
        graph['83']['inputs']['image']=worker.upload(reference)
        for encoder in ('170:151','170:149'):graph[encoder]['inputs'].pop('image3',None)
        graph['170:151']['inputs']['prompt']=prompt
        graph['170:149']['inputs']['prompt']='extra people, foreground head or shoulder, full body, closeup portrait, looking directly at camera, different camera angle, changed background, text, watermark'
        graph['170:169']['inputs']['seed']=seed;graph['170:168']['inputs']['value']=True
        graph['900']=dict(class_type='LoadImage',inputs=dict(image=worker.upload(fr._wide_canvas())))
        graph['901']=dict(class_type='FluxKontextImageScale',inputs=dict(image=['900',0]))
        graph['170:156']['inputs']['pixels']=['901',0]
        outputs=worker.run(graph,600);save_image(worker,outputs,dest)
        put(D/f'evidence/{place}_{role}_layout.json',dict(kind='composite',place=place,actor=role,prompt=prompt,seed=seed,
            began=start,ended=time.time(),queue=worker.last_run,layout=f'inputs/{place}_B.png',reference=str(reference.relative_to(R))))
    print('layout',place,role,flush=True)


if __name__=='__main__':
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        tasks=[pool.submit(match,place,role) for place,role in [('campus','C'),('lake','A'),('lake','C')]]
        for task in concurrent.futures.as_completed(tasks):task.result()
    for place in PLACES:
        src=D/f'inputs/{place}_Astop.png'
        if src.exists():shutil.copy2(src,src.with_name(src.stem+'_unused.png'))
        shutil.copy2(D/f'inputs/{place}_A.png',src)
    put(D/'evidence/stop_reference_policy.json',dict(source='Use each location A image as the shared start and end reference; keep the same background geometry.',
        note='Earlier stop stills changed the camera to a frontal closeup and are retained as unused candidates.'))
