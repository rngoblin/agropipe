import json
import pytest
from pipeline_timing import record,report,span,TIMELINE_FILENAME

def test_report_preserves_unknowns_and_sanitizes(tmp_path):
    case=tmp_path/'synthetic';case.mkdir()
    record(case,'assembly','SUCCEEDED',started_at='2026-01-01T00:00:00+00:00',ended_at='2026-01-01T00:00:02+00:00')
    record(case,'pdf_render','FAILED',started_at='2026-01-01T00:00:03+00:00',ended_at='2026-01-01T00:00:04+00:00',category='SECRET',job_id='SECRET / token')
    with (case/TIMELINE_FILENAME).open('a') as f:f.write(json.dumps(dict(event='workflow_completed',occurred_at='2026-01-01T00:10:02+00:00',details={'private_reasoning':'SECRET'}))+'\n')
    result=report(case);text=json.dumps(result)
    assert result['time_to_approval_required_seconds']==600
    assert result['failure_stages']==['pdf_render'] and result['cost']['actual_micro'] is None
    assert 'SECRET' not in text and not result['sla_demonstrated']
    assert any(r['stage']=='reasoning' and r['duration_seconds'] is None for r in result['stages'])

def test_exception_no_retry_and_durable(tmp_path):
    with pytest.raises(ValueError):
        with span(tmp_path,'privacy'):raise ValueError('private secret')
    a=report(tmp_path);assert a['failure_stages']==['privacy']
    assert 'private secret' not in (tmp_path/TIMELINE_FILENAME).read_text()
    assert report(tmp_path)==a

def test_legacy_naive_times_not_fabricated(tmp_path):
    (tmp_path/'assembly.json').write_text(json.dumps({'committed_at':'2026-01-01T12:00:00'}))
    assert report(tmp_path)['time_to_approval_required_seconds'] is None

def test_corrupt_tail_is_explicit(tmp_path):
    (tmp_path/TIMELINE_FILENAME).write_text('{unfinished')
    assert report(tmp_path)['partial_timeline']

def test_missing_terminal_stays_running(tmp_path):
    record(tmp_path,'reasoning','RUNNING',started_at='2026-01-01T00:00:00+00:00')
    assert next(r for r in report(tmp_path)['stages'] if r['stage']=='reasoning')['status']=='RUNNING'

def test_real_delivery_history_and_cost_projection(tmp_path):
    history=tmp_path/'delivery_history';history.mkdir()
    (history/'attempt.json').write_text(json.dumps({'started_at':'2026-01-01T00:00:00+00:00','events':[{'category':'STARTED','recorded_at':'2026-01-01T00:00:00+00:00'},{'category':'DELIVERED_CONFIRMED','recorded_at':'2026-01-01T00:00:05+00:00','provider_metadata':{'secret':'DO_NOT_EXPORT'}}]}))
    r=report(tmp_path,costs={'cases':[{'case_id':tmp_path.name,'cost_complete':True,'cost_micro':123,'reserved_micro':0}]})
    assert next(s for s in r['stages'] if s['stage']=='max_delivery')['duration_seconds']==5
    assert r['cost']['actual_micro']==123 and 'DO_NOT_EXPORT' not in json.dumps(r)


def test_duplicate_event_ids_and_terminal_priority(tmp_path):
    start='2026-01-01T00:00:00+00:00';end='2026-01-01T00:00:05+00:00'
    record(tmp_path,'reasoning','SUCCEEDED',started_at=start,ended_at=end,span_id='span_1')
    record(tmp_path,'reasoning','RUNNING',started_at=start,span_id='span_1')
    path=tmp_path/TIMELINE_FILENAME;raw=path.read_bytes();path.write_bytes(raw+raw)
    r=report(tmp_path);rows=[v for v in r['stages'] if v['stage']=='reasoning']
    assert len(rows)==1 and rows[0]['status']=='SUCCEEDED' and rows[0]['duration_seconds']==5
    assert r['deduplicated_events']==2 and path.read_bytes()==raw+raw


def test_sent_summary_does_not_duplicate_durable_delivery(tmp_path):
    start='2026-01-01T00:00:00+00:00';end='2026-01-01T00:00:05+00:00'
    (tmp_path/'delivery_history').mkdir()
    (tmp_path/'delivery_history'/'attempt_1.json').write_text(json.dumps(dict(attempt_id='attempt_1',started_at=start,events=[dict(category='DELIVERED_CONFIRMED',recorded_at=end)])))
    (tmp_path/'SENT').write_text(json.dumps(dict(attempt_id='attempt_1',sent_at=end)))
    record(tmp_path,'max_delivery','RUNNING',started_at=start)
    record(tmp_path,'max_delivery','SUCCEEDED',started_at=start,ended_at=end)
    rows=[v for v in report(tmp_path)['stages'] if v['stage']=='max_delivery']
    assert len(rows)==1 and rows[0]['status']=='SUCCEEDED' and rows[0]['duration_seconds']==5


def test_idempotent_operation_and_distinct_attempts(tmp_path):
    from pipeline_timing import timed
    @timed('approval')
    def approve(case_dir,identity):return {'approval_id':identity}
    approve(tmp_path,'approval_1');approve(tmp_path,'approval_1');approve(tmp_path,'approval_2')
    rows=[v for v in report(tmp_path)['stages'] if v['stage']=='approval']
    assert len(rows)==2 and all(r['status']=='SUCCEEDED' for r in rows)


def test_conflicting_event_id_is_unknown_not_fabricated(tmp_path):
    record(tmp_path,'privacy','RUNNING',started_at='2026-01-01T00:00:00+00:00')
    path=tmp_path/TIMELINE_FILENAME;event=json.loads(path.read_text());event['details']['status']='SUCCEEDED'
    with path.open('a') as f:f.write(json.dumps(event)+'\n')
    result=report(tmp_path)
    assert result['partial_timeline'] and result['conflicting_event_ids']==1
    assert next(r for r in result['stages'] if r['stage']=='privacy')['status']=='UNKNOWN'


def test_readonly_reporting_and_untrusted_category(tmp_path):
    import hashlib
    case=tmp_path/'case_1';case.mkdir()
    record(case,'privacy','FAILED',started_at='2026-01-01T00:00:00+00:00')
    timeline=case/TIMELINE_FILENAME
    event=json.loads(timeline.read_text());event['details']['failure_category']='PRIVATE_TOKEN'
    timeline.write_text(json.dumps(event)+'\n')
    # A SQLite-looking file must never be opened/initialized by reporting.
    (case/'jobs.sqlite').write_bytes(b'opaque synthetic database')
    before={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in case.iterdir()}
    for p in case.iterdir():p.chmod(0o400)
    case.chmod(0o500)
    try:
        result=report(case)
        assert 'PRIVATE_TOKEN' not in json.dumps(result)
        assert {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in case.iterdir()}==before
    finally:
        case.chmod(0o700)
        for p in case.iterdir():p.chmod(0o600)


def test_combined_approval_command_deduplicates_identity(tmp_path):
    from pipeline_timing import timed
    @timed('approval')
    def combined(case_dir):return ({'approval_id':'approval_1'}, {'request_id':'synthetic'})
    combined(tmp_path);combined(tmp_path)
    rows=[r for r in report(tmp_path)['stages'] if r['stage']=='approval']
    assert len(rows)==1 and rows[0]['status']=='SUCCEEDED'
