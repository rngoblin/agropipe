"""Sanitized timing projection of the existing owner timeline and durable markers.

No telemetry service, case replay, ledger access or external calls. Missing historical
measurements stay unknown. Instrumentation is best-effort and never retries work.
"""
from __future__ import annotations
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
import argparse
import hashlib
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

def record(case_dir, stage, status, *, started_at=None, ended_at=None, category=None, job_id=None, span_id=None, operation_id=None):
    if stage not in STAGES or status not in {'RUNNING','SUCCEEDED','FAILED','UNKNOWN'}:raise ValueError('invalid stage')
    if Path(case_dir).is_symlink() or not Path(case_dir).is_dir():
        return
    row={'case_id':Path(case_dir).name,'stage':stage,'status':status,
         'started_at':started_at,'ended_at':ended_at,'duration_seconds':None,
         'failure_category':category if category in CATEGORIES else ('processing_failed' if category else None),
         'provider_job_id':job_id if isinstance(job_id,str) and re.fullmatch(r'[A-Za-z0-9_-]{1,160}',job_id) else None}
    a,b=timestamp(started_at),timestamp(ended_at)
    if a and b and b>=a:row['duration_seconds']=(b-a).total_seconds()
    row.update(span_id=identifier(span_id), operation_id=identifier(operation_id))
    event={'schema':'agro.owner-test-e2e-event/v1.0','event_id':'timing_'+uuid.uuid4().hex,
           'event':'pipeline_timing','occurred_at':ended_at or started_at or now(),'details':row}
    try:
        atomic_append_text(Path(case_dir)/TIMELINE_FILENAME,json.dumps(event,sort_keys=True)+'\n')
    except (OSError, AtomicStateError):
        logging.getLogger(__name__).warning('pipeline_timing_unavailable')

def identifier(value):
    return value if isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_.-]{1,160}', value) else None

def operation(stage, value):
    if not identifier(value):
        return None
    return 'op_' + hashlib.sha256((stage+':'+value).encode()).hexdigest()

@contextmanager
def span(case_dir, stage):
    started = now()
    span_id = 'span_' + uuid.uuid4().hex
    context = {'operation_id': None}
    record(case_dir, stage, 'RUNNING', started_at=started, span_id=span_id)
    try:
        yield context
    except BaseException:
        record(case_dir, stage, 'FAILED', started_at=started, ended_at=now(),
               category='processing_failed', span_id=span_id)
        raise
    else:
        record(case_dir, stage, 'SUCCEEDED', started_at=started, ended_at=now(),
               span_id=span_id, operation_id=context['operation_id'])

def timed(stage):
    """Observe once; bind successful idempotent commands to their durable identity."""
    from functools import wraps
    def decorate(function):
        @wraps(function)
        def run(case_dir, *args, **kwargs):
            with span(case_dir, stage) as context:
                result = function(case_dir, *args, **kwargs)
                identity = result[0] if stage=='approval' and isinstance(result, tuple) and result else result
                if isinstance(identity, dict):
                    key = {'approval': 'approval_id', 'publication': 'revision'}.get(stage)
                    context['operation_id'] = operation(stage, identity.get(key)) if key else None
                return result
        return run
    return decorate

def report(case_dir, *, costs=None):
    """Canonical intervals, not raw journal rows. Never rewrites the journal."""
    case_dir = Path(case_dir)
    case_id = identifier(case_dir.name)
    partial = False
    duplicates = 0
    events = []
    seen = {}
    conflicts = set()
    path = case_dir / TIMELINE_FILENAME
    if path.is_file() and not path.is_symlink():
        for line in path.read_text().splitlines():
            try:
                event = json.loads(line)
                if not isinstance(event, dict) or not isinstance(event.get('details', {}), dict):
                    raise ValueError()
                encoded = json.dumps(event, sort_keys=True, separators=(',', ':'))
                key = identifier(event.get('event_id')) or hashlib.sha256(encoded.encode()).hexdigest()
                if key in seen:
                    duplicates += 1
                    if seen[key] != encoded:
                        conflicts.add(key)
                        partial = True
                    continue
                seen[key] = encoded
                events.append((key, event))
            except (ValueError, TypeError):
                partial = True
    events = [event for key, event in events if key not in conflicts]

    def utc(value):
        dt = timestamp(value)
        return dt.astimezone(timezone.utc).isoformat() if dt else None

    def row(stage, status, start=None, end=None, category=None, job=None, op=None):
        a, b = utc(start), utc(end)
        duration = (timestamp(b)-timestamp(a)).total_seconds() if a and b else None
        return dict(case_id=case_id, stage=stage, status=status, started_at=a, ended_at=b,
                    duration_seconds=duration if duration is not None and duration >= 0 else None,
                    failure_category=category if category in CATEGORIES else ('processing_failed' if status=='FAILED' else None),
                    provider_job_id=identifier(job), operation_id=op)

    intervals = {}
    def merge(key, value):
        previous = intervals.get(key)
        if previous is None:
            intervals[key] = value
        elif value['status'] == 'RUNNING' and previous['status'] != 'RUNNING':
            return
        elif previous['status'] == 'RUNNING' and value['status'] != 'RUNNING':
            intervals[key] = value
        elif (value['ended_at'] or '') > (previous['ended_at'] or ''):
            intervals[key] = value

    jobs, attempts = set(), set()
    starts = {}
    # First gather starts so out-of-order terminal records still bind correctly.
    for event in events:
        name, details = event.get('event'), event.get('details') or {}
        for stage in ('extraction', 'reasoning'):
            if name == stage+'_job_created':
                job = identifier(details.get('job_id'))
                if job:
                    starts[(stage, job)] = utc(event.get('occurred_at'))
                    jobs.add(job)
    for index, event in enumerate(events):
        name, details, at = event.get('event'), event.get('details') or {}, event.get('occurred_at')
        if name == 'pipeline_timing':
            stage, status = details.get('stage'), details.get('status')
            if stage not in STAGES or status not in {'RUNNING', 'SUCCEEDED', 'FAILED', 'UNKNOWN'}:
                partial = True
                continue
            start = utc(details.get('started_at'))
            span_id = identifier(details.get('span_id'))
            job = identifier(details.get('provider_job_id'))
            key = (stage, span_id or start or ('event', index), job)
            merge(key, row(stage, status, start, details.get('ended_at'),
                           details.get('failure_category'), job, identifier(details.get('operation_id'))))
        for stage in ('extraction', 'reasoning'):
            job = identifier(details.get('job_id'))
            if job and name in {stage+'_job_created', stage+'_succeeded', stage+'_failed'}:
                state = 'RUNNING' if name.endswith('_job_created') else ('FAILED' if name.endswith('_failed') else 'SUCCEEDED')
                attempt = details.get('attempt_number')
                if state != 'RUNNING' and type(attempt) is int and attempt > 0:
                    attempts.add((job, attempt))
                merge((stage, job), row(stage, state, starts.get((stage, job)),
                                       None if state=='RUNNING' else at,
                                       'provider_failed' if state=='FAILED' else None, job))

    # Merge only proven identical successful operations (approval ID/revision),
    # keeping the first actual successful interval, not later no-op replay time.
    rows = []
    operations = {}
    for value in intervals.values():
        key = (value['stage'], value['operation_id'])
        if value['operation_id'] and value['status'] == 'SUCCEEDED':
            if key not in operations or (value['ended_at'] or '') < (operations[key]['ended_at'] or ''):
                operations[key] = value
        else:
            rows.append(value)
    rows.extend(operations.values())

    def read(name):
        nonlocal partial
        p = case_dir / name
        if not p.is_file() or p.is_symlink():
            return {}
        try:
            value = json.loads(p.read_text())
            if not isinstance(value, dict):
                raise ValueError()
            return value
        except (ValueError, TypeError):
            partial = True
            return {}

    # Detailed durable delivery attempts take precedence over the SENT summary.
    sent = read('SENT')
    deliveries = []
    for file in sorted((case_dir/'delivery_history').glob('*.json')):
        item = read(str(file.relative_to(case_dir)))
        raw_history = item.get('events', [])
        if not isinstance(raw_history, list):
            partial = True
            continue
        history = [e for e in raw_history if isinstance(e, dict)]
        if not history:
            continue
        start = item.get('started_at') or history[0].get('recorded_at')
        terminal = [e for e in history if e.get('category') != 'STARTED']
        last = max(terminal or history, key=lambda e: utc(e.get('recorded_at')) or '')
        attempt_id = identifier(item.get('attempt_id')) or identifier(file.stem)
        confirmed = last.get('category') == 'DELIVERED_CONFIRMED'
        if sent.get('attempt_id') == attempt_id and utc(sent.get('sent_at')):
            confirmed = True
            last = {'recorded_at': sent['sent_at']}
        state = 'SUCCEEDED' if confirmed else ('RUNNING' if not terminal else 'UNKNOWN')
        deliveries.append(row('max_delivery', state, start,
                              last.get('recorded_at') if state!='RUNNING' else None,
                              None if confirmed or state=='RUNNING' else 'interrupted', op=operation('max_delivery', attempt_id)))
    if deliveries:
        rows = [r for r in rows if r['stage'] != 'max_delivery'] + deliveries
    elif utc(sent.get('sent_at')):
        existing = [r for r in rows if r['stage']=='max_delivery' and r['status']=='SUCCEEDED']
        if not existing:
            rows = [r for r in rows if r['stage']!='max_delivery']
            rows.append(row('max_delivery', 'SUCCEEDED', end=sent['sent_at']))

    for stage, name, field in [('assembly', 'assembly.json', 'committed_at'),
                                ('publication', 'publication.json', 'committed_at'),
                                ('approval', 'APPROVED', 'approved_at')]:
        marker = read(name)
        at = utc(marker.get(field))
        if at and not any(r['stage']==stage and r['status']=='SUCCEEDED' for r in rows):
            rows.append(row(stage, 'SUCCEEDED', end=at))
    for stage in STAGES:
        if not any(r['stage'] == stage for r in rows):
            rows.append(row(stage, 'UNKNOWN'))
    rows.sort(key=lambda r: (STAGES.index(r['stage']), r['started_at'] or '', r['ended_at'] or ''))
    def end(stage):
        values = [r['ended_at'] for r in rows if r['stage']==stage and r['status']=='SUCCEEDED' and r['ended_at']]
        return max(values) if values else None
    def elapsed(start, finish):
        a, b = timestamp(start), timestamp(finish)
        return (b-a).total_seconds() if a and b and b>=a else None
    completed = end('max_intake') or end('assembly')
    ready_times = [utc(e.get('occurred_at')) for e in events if e.get('event') in {'workflow_completed','workflow_recovered_complete'}]
    ready = max((v for v in ready_times if v), default=None)
    pdf_at = end('pdf_render')
    costs = costs if isinstance(costs, dict) else {}
    if isinstance(costs.get('cases'), list):
        costs = next((c for c in costs['cases'] if isinstance(c, dict) and c.get('case_id')==case_id), {})
    def amount(value):return value if type(value) is int and value>=0 else None
    complete = costs.get('cost_complete') if type(costs.get('cost_complete')) is bool else None
    actual = costs.get('actual_micro')
    if 'cost_micro' in costs:
        actual = costs['cost_micro'] if complete is True else None
    safe_cost = dict(actual_micro=amount(actual), estimated_micro=amount(costs.get('estimated_micro')),
                     reserved_micro=amount(costs.get('reserved_micro')), cost_complete=complete)
    return {'schema':'agro.pipeline-timing-report/v1','case_id':case_id,'stages':rows,
            'completed_intake_at':completed,'approval_required_at':ready,
            'time_to_approval_required_seconds':elapsed(completed,ready),
            'pdf_ready_at':pdf_at,'time_to_pdf_ready_seconds':elapsed(completed,pdf_at),
            'end_to_end_processing_seconds':elapsed(completed,pdf_at),'target_seconds':[600,720],'sla_demonstrated':False,
            'provider_jobs':len(jobs),'provider_attempts_observed':len(attempts),
            'provider_attempts_complete':len(attempts)==len(jobs) and bool(jobs),
            'failure_stages':sorted({r['stage'] for r in rows if r['status']=='FAILED'}),
            'partial_timeline':partial,'deduplicated_events':duplicates,'conflicting_event_ids':len(conflicts),'cost':safe_cost,
            'limitations':['Unknown timing is not zero; legacy naive timestamps are not assigned a timezone.',
                          'Observed attempts are result metadata, not proof of absent hidden retries.',
                          'Cost is an explicit accounting projection; no ledger is opened.',
                          'Nested render/publication intervals are not additive.']}

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('case_dir',type=Path);p.add_argument('--costs',type=Path)
    a=p.parse_args();print(json.dumps(report(a.case_dir,costs=json.loads(a.costs.read_text()) if a.costs else None),ensure_ascii=False,indent=2))
if __name__=='__main__':main()
