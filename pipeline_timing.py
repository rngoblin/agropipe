"""Sanitized timing projection of the existing owner timeline and durable markers.

No telemetry service, case replay, ledger access or external calls. Missing historical
measurements stay unknown. Instrumentation is best-effort and never retries work.
"""
from __future__ import annotations
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
import argparse
import json
import logging
from pathlib import Path
import re
import uuid
from state_atomicity import atomic_append_text, AtomicStateError

TIMELINE_FILENAME='owner_test_e2e_timeline.jsonl'
STAGES=('max_intake','assembly','privacy','extraction','reasoning','assessment',
        'pdf_render','publication','approval','max_delivery','post_delivery_backup')
CATEGORIES={'processing_failed','provider_failed','render_limitation','backup_failed','interrupted'}

def now(): return datetime.now(timezone.utc).isoformat()
def timestamp(value):
    try:
        dt=datetime.fromisoformat(value)
        return dt if dt.tzinfo is not None else None
    except (ValueError,TypeError): return None

def record(case_dir, stage, status, *, started_at=None, ended_at=None, category=None, job_id=None):
    if stage not in STAGES or status not in {'RUNNING','SUCCEEDED','FAILED','UNKNOWN'}:raise ValueError('invalid stage')
    if Path(case_dir).is_symlink() or not Path(case_dir).is_dir():
        return
    row={'case_id':Path(case_dir).name,'stage':stage,'status':status,
         'started_at':started_at,'ended_at':ended_at,'duration_seconds':None,
         'failure_category':category if category in CATEGORIES else ('processing_failed' if category else None),
         'provider_job_id':job_id if isinstance(job_id,str) and re.fullmatch(r'[A-Za-z0-9_-]{1,160}',job_id) else None}
    a,b=timestamp(started_at),timestamp(ended_at)
    if a and b and b>=a:row['duration_seconds']=(b-a).total_seconds()
    event={'schema':'agro.owner-test-e2e-event/v1.0','event_id':'timing_'+uuid.uuid4().hex,
           'event':'pipeline_timing','occurred_at':ended_at or started_at or now(),'details':row}
    try:
        atomic_append_text(Path(case_dir)/TIMELINE_FILENAME,json.dumps(event,sort_keys=True)+'\n')
    except (OSError, AtomicStateError):
        logging.getLogger(__name__).warning('pipeline_timing_unavailable')

@contextmanager
def span(case_dir,stage):
    started=now();record(case_dir,stage,'RUNNING',started_at=started)
    try:yield
    except BaseException:
        record(case_dir,stage,'FAILED',started_at=started,ended_at=now(),category='processing_failed');raise
    else:record(case_dir,stage,'SUCCEEDED',started_at=started,ended_at=now())

def timed(stage):
    """Observe an existing call once; never swallow its failure or retry it."""
    from functools import wraps
    def decorate(function):
        @wraps(function)
        def run(case_dir, *args, **kwargs):
            with span(case_dir, stage):
                return function(case_dir, *args, **kwargs)
        return run
    return decorate

def report(case_dir, *, costs=None):
    case_dir=Path(case_dir); rows=[]; events=[]; partial=False
    path=case_dir/TIMELINE_FILENAME
    if path.is_file():
        for line in path.read_text().splitlines():
            try:events.append(json.loads(line))
            except ValueError:partial=True
    starts={}; jobs=set(); attempts=set()
    for event in events:
        name=event.get('event');details=event.get('details') or {};at=event.get('occurred_at')
        if name=='pipeline_timing':
            if details.get('stage') in STAGES:
                # Whitelist fields, never echo arbitrary native event details.
                rows.append({k:details.get(k) for k in ['case_id','stage','status','started_at','ended_at','duration_seconds','failure_category','provider_job_id']})
            continue
        for stage in ('extraction','reasoning'):
            if name==stage+'_job_created':
                starts[stage]=at;jobs.add(details.get('job_id'))
                rows.append(dict(case_id=case_dir.name,stage=stage,status='RUNNING',started_at=at,ended_at=None,
                                 duration_seconds=None,failure_category=None,provider_job_id=details.get('job_id')))
            if name in {stage+'_succeeded',stage+'_failed'}:
                job=details.get('job_id');attempt=details.get('attempt_number')
                if job and isinstance(attempt,int):attempts.add((job,attempt))
                start=starts.get(stage); a,b=timestamp(start),timestamp(at)
                rows.append(dict(case_id=case_dir.name,stage=stage,status='FAILED' if name.endswith('_failed') else 'SUCCEEDED',
                    started_at=start,ended_at=at,duration_seconds=(b-a).total_seconds() if a and b and b>=a else None,
                    failure_category='provider_failed' if name.endswith('_failed') else None,provider_job_id=job))
        if name=='workflow_completed':ready=at
    # Native markers supply point-in-time evidence where durations were not captured.
    def point(stage,at,status='SUCCEEDED'):
        rows.append(dict(case_id=case_dir.name,stage=stage,status=status,started_at=None,ended_at=at,
                         duration_seconds=None,failure_category=None,provider_job_id=None))
    def read(name):
        p=case_dir/name
        if not p.is_file() or p.is_symlink():return {}
        try:return json.loads(p.read_text())
        except ValueError:return {}
    assembly=read('assembly.json');publication=read('publication.json');approved=read('APPROVED');sent=read('SENT')
    for stage,item,keys in [('assembly',assembly,['committed_at']),('publication',publication,['committed_at']),
                            ('approval',approved,['approved_at','recorded_at']),('max_delivery',sent,['sent_at'])]:
        at=next((item[k] for k in keys if item.get(k)),None)
        if at and not any(r['stage']==stage and r['status']=='SUCCEEDED' for r in rows):point(stage,at)
    for path in sorted((case_dir/'delivery_history').glob('*.json')):
        item=read(str(path.relative_to(case_dir)))
        history=item.get('events') or []
        if not history: continue
        first,last=history[0],history[-1]
        start=item.get('started_at') or first.get('recorded_at'); finish=last.get('recorded_at')
        a,b=timestamp(start),timestamp(finish)
        category=last.get('category','')
        status='SUCCEEDED' if category in {'DELIVERED_CONFIRMED'} else 'UNKNOWN'
        rows.append(dict(case_id=case_dir.name,stage='max_delivery',status=status,started_at=start,ended_at=finish,
                         duration_seconds=(b-a).total_seconds() if a and b and b>=a else None,
                         failure_category=None if status=='SUCCEEDED' else 'processing_failed',provider_job_id=None))
    for stage in STAGES:
        if not any(r['stage']==stage for r in rows):point(stage,None,'UNKNOWN')
    # Keep intervals/attempts, including interrupted RUNNING markers, not just a last state.
    def end(stage):return next((r['ended_at'] for r in reversed(rows) if r['stage']==stage and r['status']=='SUCCEEDED' and r['ended_at']),None)
    completed=end('max_intake') or end('assembly'); ready=next((e['occurred_at'] for e in reversed(events) if e.get('event') in {'workflow_completed','workflow_recovered_complete'}),None)
    a,b=timestamp(completed),timestamp(ready)
    elapsed=(b-a).total_seconds() if a and b and b>=a else None
    costs = costs or {}
    if 'cases' in costs:
        costs = next((c for c in costs['cases'] if c.get('case_id')==case_dir.name), {})
    safe_cost={k:costs.get(k) for k in ['actual_micro','estimated_micro','cost_complete']}
    if 'cost_micro' in costs:
        safe_cost['actual_micro']=costs['cost_micro'] if costs.get('cost_complete') is True else None
    safe_cost['reserved_micro']=costs.get('reserved_micro')
    pdf_at=end('pdf_render'); pdf_time=timestamp(pdf_at)
    pdf_elapsed=(pdf_time-a).total_seconds() if a and pdf_time and pdf_time>=a else None
    return {'schema':'agro.pipeline-timing-report/v1','case_id':case_dir.name,'stages':rows,
            'completed_intake_at':completed,'approval_required_at':ready,'time_to_approval_required_seconds':elapsed,
            'pdf_ready_at':pdf_at,'time_to_pdf_ready_seconds':pdf_elapsed,
            'end_to_end_processing_seconds':pdf_elapsed,'target_seconds':[600,720],'sla_demonstrated':False,
            'provider_jobs':len(jobs-{None}),'provider_attempts_observed':len(attempts),
            'provider_attempts_complete':len(attempts)==len(jobs-{None}) and bool(jobs),
            'failure_stages':sorted({r['stage'] for r in rows if r['status']=='FAILED'}),
            'partial_timeline':partial,'cost':safe_cost,
            'limitations':['Unknown timing is not zero; legacy naive timestamps are not assigned a timezone.',
                          'Observed attempts are accepted result metadata, not proof of absent hidden retries.',
                          'Cost must come from an explicitly supplied accounting projection; no ledger is opened.']}

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('case_dir',type=Path);p.add_argument('--costs',type=Path)
    a=p.parse_args();print(json.dumps(report(a.case_dir,costs=json.loads(a.costs.read_text()) if a.costs else None),ensure_ascii=False,indent=2))
if __name__=='__main__':main()
