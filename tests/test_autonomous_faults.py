"""Fault boundaries around the existing worker and notification markers."""
import asyncio
import json
import sqlite3
import time
from types import SimpleNamespace
import httpx
import pytest
import autonomous
import owner_workflow
import owner_workflow_state
from test_owner_workflow import _policy, OWNER, RELEASE
from test_server_boundary_network import mtls_material, StubResponse, _script_transport


class API:
    def __init__(self, error=None):self.calls=[];self.error=error
    async def send_text(self, uid, text):
        self.calls.append((uid,text))
        if self.error:raise self.error
        return {'message':{'body':{'mid':'receipt'}}}


def test_notification_safe_retry_survives_restart_and_is_bounded(tmp_path):
    api=API(httpx.ConnectError('private URL must never reach an alert'))
    async def send():return await autonomous.notice(api,tmp_path,'sent',OWNER)
    for n in range(4):
        row=asyncio.run(send())
        assert len(api.calls)==n+1
        asyncio.run(send());assert len(api.calls)==n+1
        marker=tmp_path/'NOTIFIED_V65_sent'
        v=json.loads(marker.read_bytes());v['retry_at']=0;marker.write_text(json.dumps(v))
    assert row['state']=='FAILED'
    asyncio.run(send());assert len(api.calls)==4
    assert 'private URL' not in marker.read_text()


@pytest.mark.parametrize('failure',['unknown','no_ack','restart'])
def test_notification_unknown_is_never_repeated(tmp_path,failure):
    api=API(httpx.ReadTimeout('unknown') if failure=='unknown' else None)
    if failure=='no_ack':
        async def noack(*args):api.calls.append(args);return {}
        api.send_text=noack
    if failure=='restart':
        (tmp_path/'NOTIFIED_V65_sent').write_text(json.dumps({'state':'SENDING'}))
    for _ in range(4):asyncio.run(autonomous.notice(api,tmp_path,'sent',OWNER))
    assert len(api.calls)==(0 if failure=='restart' else 1)
    assert json.loads((tmp_path/'NOTIFIED_V65_sent').read_bytes())['state']=='AMBIGUOUS'


def test_retry_notice_delivered_once_after_max_recovers(tmp_path):
    api=API(httpx.ConnectError('offline'))
    asyncio.run(autonomous.notice(api,tmp_path,'sent',OWNER))
    marker=tmp_path/'NOTIFIED_V65_sent';v=json.loads(marker.read_bytes());v['retry_at']=0;marker.write_text(json.dumps(v))
    api.error=None
    asyncio.run(autonomous.retry_notices(api,tmp_path));asyncio.run(autonomous.retry_notices(api,tmp_path))
    assert len(api.calls)==2 and json.loads(marker.read_bytes())['state']=='SENT'


@pytest.mark.parametrize('failure',[sqlite3.OperationalError('database is locked'),httpx.ConnectError('offline')])
def test_case_retry_count_not_reset_by_restart(tmp_path,monkeypatch,failure):
    owner_workflow_state.initialize(tmp_path,policy_version='test')
    monkeypatch.setattr(autonomous,'recovery_needed',lambda _:False)
    for i in range(4):
        row=autonomous.on_failure(tmp_path,failure)
        assert row['retry_count']==min(i+1,3)
        assert (row['status']=='RETRY_WAIT') == (i<3)
    assert row['current_stage']=='NEEDS_ATTENTION'


def test_storage_failure_stops_worker_and_notification_survives(tmp_path,monkeypatch):
    monkeypatch.setenv('AGROPIPE_V65_AUTONOMOUS','1')
    policy=_policy(tmp_path);policy.state_dir.mkdir()
    calls=[]
    async def fail(*a,**k):calls.append(1);raise sqlite3.OperationalError('database is locked')
    monkeypatch.setattr(owner_workflow,'_run_owner_workflow_once',fail)
    api=API()
    def tick():return asyncio.run(owner_workflow.run_owner_workflow_once(api,policy=policy,activation={},owner_user_id=OWNER,release=RELEASE))
    for n in range(4):
        assert not tick()
        p=policy.state_dir/'workflow_retry.json';row=json.loads(p.read_bytes())
        assert row['count']==n+1
        tick();assert len(calls)==n+1
        row['retry_at']=0;p.write_text(json.dumps(row))
    assert row['status']=='NEEDS_ATTENTION' and len(api.calls)==1
    assert not tick() and len(calls)==4


def test_corrupt_checkpoint_preserved_and_no_execution(tmp_path,monkeypatch):
    monkeypatch.setenv('AGROPIPE_V65_AUTONOMOUS','1')
    policy=_policy(tmp_path);policy.state_dir.mkdir()
    p=policy.state_dir/'workflow_retry.json';p.write_text('{broken')
    async def forbidden(*a,**k):pytest.fail('must not process corrupt state')
    monkeypatch.setattr(owner_workflow,'_run_owner_workflow_once',forbidden)
    api=API()
    for _ in range(2):asyncio.run(owner_workflow.run_owner_workflow_once(api,policy=policy,activation={},owner_user_id=OWNER,release=RELEASE))
    assert p.read_text()=='{broken' and len(api.calls)==1


def test_concurrent_workers_serialize_and_slow_alert_once(tmp_path,monkeypatch):
    monkeypatch.setenv('AGROPIPE_V65_AUTONOMOUS','1')
    monkeypatch.setattr(autonomous,'PROCESSING_NOTICE_SECONDS',0.01)
    policy=_policy(tmp_path);policy.state_dir.mkdir();case=policy.cases_root/'one';case.mkdir(parents=True)
    owner_workflow_state.initialize(case,policy_version=policy.version)
    async def noop(*a):pass
    monkeypatch.setattr(autonomous,'maintain',noop)
    monkeypatch.setattr(owner_workflow,'eligible_cases',lambda *a,**k:[case])
    calls=[]
    def process(*a,**k):
        calls.append(1);time.sleep(.1)
        owner_workflow_state.set_quality_decision(case,{'status':'AUTO_APPROVED'})
    monkeypatch.setattr(owner_workflow,'process_case',process)
    api=API()
    async def run():
        async def tick():return await owner_workflow.run_owner_workflow_once(api,policy=policy,activation={},owner_user_id=OWNER,release=RELEASE)
        return await asyncio.gather(tick(),tick())
    assert sorted(asyncio.run(run()))==[False,True]
    assert len(calls)==1 and len(api.calls)==1
    assert 'превысила' in api.calls[0][1]


def test_health_503_exposes_hold_without_dispatch(monkeypatch,mtls_material):
    body=json.dumps({'status':'not_ready','deployment':{'financial_hold':'token_cost_bound_unverified'}}).encode()
    transport=_script_transport(monkeypatch,mtls_material,[{'response':StubResponse(status=503,body=body)}])
    status=transport.health_status('ready')
    assert status['deployment']['financial_hold']=='token_cost_bound_unverified'
    from test_server_boundary_network import ScriptedHTTPSConnection
    assert ScriptedHTTPSConnection.instances[0].request_row[:2]==('GET','/health/ready')


def test_health_503_cannot_masquerade_as_ready(monkeypatch,mtls_material):
    from server_boundary.errors import MalformedNetworkResponse
    transport=_script_transport(monkeypatch,mtls_material,[{'response':StubResponse(status=503,body=b'{"status":"ready"}')}])
    with pytest.raises(MalformedNetworkResponse):transport.health_status('ready')


def test_slow_alert_storage_failure_keeps_lock_until_processing_ends(tmp_path,monkeypatch):
    monkeypatch.setenv('AGROPIPE_V65_AUTONOMOUS','1')
    monkeypatch.setattr(autonomous,'PROCESSING_NOTICE_SECONDS',0.01)
    policy=_policy(tmp_path);policy.state_dir.mkdir();case=policy.cases_root/'one';case.mkdir(parents=True)
    owner_workflow_state.initialize(case,policy_version=policy.version)
    async def noop(*a):pass
    async def broken_notice(*a,**k):raise OSError('synthetic unavailable disk')
    monkeypatch.setattr(autonomous,'maintain',noop)
    monkeypatch.setattr(autonomous,'notice',broken_notice)
    monkeypatch.setattr(owner_workflow,'eligible_cases',lambda *a,**k:[case])
    calls=[]
    def process(*a,**k):calls.append(1);time.sleep(.2)
    monkeypatch.setattr(owner_workflow,'process_case',process)
    async def run():
        async def tick(delay):
            await asyncio.sleep(delay)
            if delay:
                from state_atomicity import bounded_file_lock, AtomicWriteConflict
                # Observe the lock while the underlying thread is still active,
                # independent of the global backoff checkpoint.
                with pytest.raises(AtomicWriteConflict):
                    with bounded_file_lock(policy.state_dir/'.owner-workflow.lock',timeout_seconds=0):pass
            return await owner_workflow.run_owner_workflow_once(API(),policy=policy,activation={},owner_user_id=OWNER,release=RELEASE)
        return await asyncio.gather(tick(0),tick(.05))
    assert asyncio.run(run())==[False,False]
    assert len(calls)==1
