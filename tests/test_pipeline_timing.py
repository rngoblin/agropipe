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
