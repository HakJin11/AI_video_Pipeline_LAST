from prepare import D,R,OLD,PLACES,put,save_image
from app import research_queue,follow_render as fr
import copy,time,shutil,concurrent.futures


def repair(place):
    dest=D/f'inputs/{place}_C.png'
    shutil.copy2(dest,dest.with_name(dest.stem+'_identity_rejected.png'))
    prompt=('Keep the striped-shirt man in image 1 completely unchanged: his exact facial identity, tousled brown hair, '
            'three-quarter face looking toward screen left, clothes, pose, size and placement. '
            'Replace ONLY the scenery behind him with the location from image 2. '
            'The foreground walking path and distant scenery of image 2 surround him naturally with matching daylight. '
            'The camera and framing stay exactly as image 1. One man only, no other person, no text.')
    seed=1611202950+list(PLACES).index(place)
    began=time.time()
    with research_queue.worker_turn(journal=D/f'evidence/{place}_C_identity_queue.jsonl') as worker:
        graph=copy.deepcopy(fr._COMPOSE_TEMPLATE)
        graph['41']['inputs']['image']=worker.upload(OLD/'inputs/C_closer.png')
        graph['83']['inputs']['image']=worker.upload(D/f'inputs/{place}_background.png')
        for enc in ('170:151','170:149'):graph[enc]['inputs'].pop('image3',None)
        graph['170:151']['inputs']['prompt']=prompt
        graph['170:149']['inputs']['prompt']='different man, different hairstyle, straight black side-part hair, front-facing portrait, full body, extra person, foreground head, changed face, text, watermark'
        graph['170:169']['inputs']['seed']=seed;graph['170:168']['inputs']['value']=True
        graph['900']=dict(class_type='LoadImage',inputs=dict(image=worker.upload(fr._wide_canvas())))
        graph['901']=dict(class_type='FluxKontextImageScale',inputs=dict(image=['900',0]))
        graph['170:156']['inputs']['pixels']=['901',0]
        output=worker.run(graph,600);save_image(worker,output,dest)
        put(D/f'evidence/{place}_C_identity.json',dict(kind='composite',place=place,actor='C',prompt=prompt,seed=seed,
            began=began,ended=time.time(),queue=worker.last_run,reason='Previous layout replacement retained too much of B face and straight hair.'))
    print('identity',place,flush=True)


if __name__=='__main__':
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        for result in pool.map(repair,PLACES):pass
