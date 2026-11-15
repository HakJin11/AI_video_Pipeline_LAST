from pathlib import Path
import json,time,datetime
D=Path(__file__).resolve().parent


def report():
    events=[]
    for path in (D/'evidence').glob('*queue.jsonl'):
        events.extend(json.loads(line) for line in path.read_text(encoding='utf8').splitlines() if line.strip())
    events.sort(key=lambda e:e['at'])
    ended=max((p.stat().st_mtime for p in (D/'delivery').glob('*dialogue_24fps.mp4')),default=time.time())
    began=min(e['at'] for e in events if e['state']=='submitting')
    completed={e['prompt_id']:e for e in events if e['state']=='completed'}
    render_ids=set()
    for path in (D/'evidence').glob('*_render.json'):
        render_ids.add(json.loads(path.read_text(encoding='utf8'))['queue']['prompt_id'])
    selected_ids=set()
    for path in D.glob('*_selected.json'):
        for item in json.loads(path.read_text(encoding='utf8')):
            record=json.loads((D/f'evidence/{item["name"]}_render.json').read_text(encoding='utf8'))
            selected_ids.add(record['queue']['prompt_id'])
    states={}; boundaries=[]
    for event in events:
        pid=event.get('prompt_id');state=event['state']
        if not pid or state not in ('queued','running','completed'):continue
        previous=states.get(pid)
        if previous:
            kind,stamp=previous
            if kind in ('queued','running'):
                boundaries.extend([(stamp,kind,1),(event['at'],kind,-1)])
        states[pid]=(state,event['at'])
    count={'queued':0,'running':0};pause=0.;active=0.;last=None
    for stamp,kind,delta in sorted(boundaries):
        if last is not None:
            if count['running']>0:active+=stamp-last
            elif count['queued']>0:pause+=stamp-last
        count[kind]+=delta;last=stamp
    execution=lambda rows:round(sum(e.get('execution_sec') or 0 for e in rows),3)
    values=dict(started_kst=datetime.datetime.fromtimestamp(began,datetime.timezone(datetime.timedelta(hours=9))).isoformat(),
        test_recorded_wall_sec=round(ended-began,3),
        all_our_gpu_work_waiting_sec_estimate=round(pause,3),
        recorded_elapsed_excluding_all_gpu_wait_estimate_sec=round(ended-began-pause,3),
        own_gpu_active_union_sec_estimate=round(active,3),
        image_execution_sum_sec=execution(e for pid,e in completed.items() if pid not in render_ids),
        video_execution_sum_sec=execution(e for pid,e in completed.items() if pid in render_ids),
        selected_video_execution_sum_sec=execution(e for pid,e in completed.items() if pid in selected_ids),
        completed_image_jobs=sum(pid not in render_ids for pid in completed),completed_video_jobs=sum(pid in render_ids for pid in completed),
        workers={url:dict(jobs=sum(e['worker']==url for e in completed.values()),execution_sum_sec=execution(e for e in completed.values() if e['worker']==url)) for url in sorted({e['worker'] for e in completed.values()})},
        caveats=['This is two new eight-cut location tests plus photo preparation, failed photo candidates, review and any video retries; not one eight-cut benchmark.',
                 'Execution sums use server execution_start/success and may overlap across GPUs; they are not wall time.',
                 'Queue pause excludes only intervals with confirmed pending work and no observed running work of ours on either GPU. Polling interval is 2 seconds.',
                 'Other PC work is not interrupted; comparison retains the old Hangang baseline rather than counting it as a new render.'])
    (D/'delivery/timing.json').write_text(json.dumps(values,ensure_ascii=False,indent=2),encoding='utf8')
    print(json.dumps(values,ensure_ascii=False),flush=True)
    return values


if __name__=='__main__':report()
