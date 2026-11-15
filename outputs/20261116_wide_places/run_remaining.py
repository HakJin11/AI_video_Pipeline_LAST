from render import render, PLACES
from app import comfy_client
import concurrent.futures

if __name__=='__main__':
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        tasks=[pool.submit(render,'campus','A45',version='v2',urls=[comfy_client.base_url()])]
        tasks += [pool.submit(render,place,label) for label in ['A1','B23','C6','A8stop'] for place in PLACES]
        for task in concurrent.futures.as_completed(tasks):task.result()
