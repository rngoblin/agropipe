import json
from datetime import datetime,timedelta,timezone
import pytest
from server_boundary import pricing_refresh as p
from server_boundary.first_case_budget import _pricing_evidence
from test_multi_case_budget import pricing

DOC=b'<table><tr><th>Model</th><th>Input</th><th>Output</th></tr><tr><td>Claude Opus 5</td><td>$5 / MTok</td><td>$25 / MTok</td></tr></table>'
MODEL={'type':'model','id':p.MODEL,'max_input_tokens':1000000,'max_tokens':128000}

def get(url,headers):
    if url==p.MODEL_URL:
        assert headers['anthropic-workspace-id']==p.WORKSPACE_ID
        return json.dumps(MODEL).encode()
    assert url==p.PRICING_SOURCE and 'x-api-key' not in headers
    return DOC

@pytest.fixture
def evidence(tmp_path):
    f=tmp_path/'pricing.json';f.write_text(json.dumps(pricing()));f.chmod(0o600);return f

@pytest.mark.parametrize('expired',[False,True])
def test_fresh_expired_refresh_preserves_policy(evidence,expired):
    v=json.loads(evidence.read_text())
    if expired:v['verified_at_utc']=(datetime.now(timezone.utc)-timedelta(days=2)).isoformat()
    evidence.write_text(json.dumps(v));old=evidence.read_bytes()
    if expired:
        with pytest.raises(Exception):_pricing_evidence(v)
    result=p.refresh(evidence,key='synthetic',get=get)
    assert result['status']=='READY' and p.admission(evidence,evidence.read_bytes())
    new=json.loads(evidence.read_bytes());_pricing_evidence(new)
    assert {k:v for k,v in new.items() if k!='verified_at_utc'}=={k:v for k,v in json.loads(old).items() if k!='verified_at_utc'}
    assert (evidence.parent/'pricing.json.history'/(p.digest(old)+'.json')).read_bytes()==old

@pytest.mark.parametrize('reason',['provider_unavailable','model_unavailable','pricing_changed','workspace_mismatch'])
def test_failure_blocks_even_previous_fresh_and_no_leak(evidence,reason):
    old=evidence.read_bytes()
    def bad(url,headers):
        if reason=='pricing_changed':return DOC.replace(b'$5 /',b'$6 /') if url==p.PRICING_SOURCE else get(url,headers)
        if reason=='workspace_mismatch':return json.dumps({**MODEL,'workspace_id':'wrong'}).encode()
        raise p.RefreshStop(reason)
    result=p.refresh(evidence,key='SECRET',get=bad)
    assert result['status']=='FAILED' and result['category']==reason
    assert not p.admission(evidence,old) and evidence.read_bytes()==old
    assert 'SECRET' not in p.status_path(evidence).read_text()
    if reason in p.HOLD:
        assert p.PricingLifecycle(evidence).refresh(key='synthetic',get=lambda *_:pytest.fail('latched hold must not fetch'),recover_interrupted=True)['category']==reason

@pytest.mark.parametrize('point',['refreshing','verified','archived','replaced'])
def test_interruption_restart_recovers_without_accepting_partial(evidence,point):
    class Crash(BaseException):pass
    def crash(stage):
        if stage==point:raise Crash()
    with pytest.raises(Crash):p.refresh(evidence,key='synthetic',get=get,fault=crash)
    assert not p.admission(evidence,evidence.read_bytes())
    restarted=p.PricingLifecycle(evidence)
    assert not restarted.admission(evidence.read_bytes())
    assert restarted.refresh(key='synthetic',get=lambda *_:pytest.fail('interrupted hold must not fetch'))['category']=='interrupted_refresh'
    assert restarted.refresh(key='synthetic',get=get,recover_interrupted=True)['status']=='READY'
    assert restarted.admission(evidence.read_bytes())

@pytest.mark.parametrize('document',[b'',DOC+DOC,DOC.replace(b'Input',b'Cache input'),DOC.replace(b'/ MTok',b'/ token')])
def test_unknown_source_not_inferred(document):
    with pytest.raises(p.RefreshStop):p.official_rates(document)

def test_required_gate_and_startup_no_service_shutdown(evidence,monkeypatch):
    from server_boundary.multi_case_budget import RoutedPilotBudget
    budget=object.__new__(RoutedPilotBudget);budget.accounting_mode='production-v1';budget.pricing_evidence_path=evidence
    monkeypatch.setenv('AGROPIPE_PRICING_REFRESH_REQUIRED','1')
    assert budget._pricing_evidence()=={}
    assert budget._pricing_evidence(allow_expired=True)==json.loads(evidence.read_bytes())
    budget.pricing_lifecycle=p.PricingLifecycle(evidence)
    budget.pricing_lifecycle.refresh(key='synthetic',get=get)
    assert budget._pricing_evidence()==json.loads(evidence.read_bytes())
    p.status_path(evidence).unlink();assert budget._pricing_evidence()=={}

def test_late_failure_checked_before_reservation(evidence):
    from server_boundary.multi_case_budget import RoutedPilotClient
    class Ledger:
        def reserve(self,**kwargs):
            assert kwargs['pricing_evidence']=={}
            raise p.RefreshStop('no reservation')
    from types import SimpleNamespace as NS
    c=RoutedPilotClient(None,Ledger(),NS(pilot_case_id='synthetic',pilot_sender_commitment='sha256:x',stage=NS(value='extraction'),job_id='synthetic'),pricing(),pricing_loader=lambda:{})
    with pytest.raises(p.RefreshStop):c.create()
    assert not c.state['dispatched']

def test_get_only_transport():
    from io import BytesIO
    class Response(BytesIO):
        status=200
        def geturl(self):return p.MODEL_URL
    class Opener:
        def open(self,request,timeout):
            assert request.method=='GET' and request.data is None and timeout==30
            return Response(b'{}')
    assert p.get_once(p.MODEL_URL,{},Opener())==b'{}'

@pytest.mark.parametrize('target',['REFRESHING','READY','all'])
def test_failed_state_write_revokes_previous_ready(evidence,monkeypatch,target):
    lifecycle=p.PricingLifecycle(evidence)
    assert lifecycle.refresh(key='synthetic',get=get)['status']=='READY'
    before=evidence.read_bytes()
    write=p.atomic_write_json
    def fail(path,value,**kw):
        if path==p.status_path(evidence) and (target=='all' or value.get('status') in {target,'FAILED'}):
            raise OSError('SECRET storage failure')
        return write(path,value,**kw)
    monkeypatch.setattr(p,'atomic_write_json',fail)
    assert lifecycle.refresh(key='synthetic',get=get)['status']=='FAILED'
    assert not lifecycle.admission(evidence.read_bytes())
    with pytest.raises(p.RefreshStop):
        with lifecycle.dispatch_guard():pytest.fail('dispatch admitted')
    assert not p.PricingLifecycle(evidence).admission(evidence.read_bytes())
    if target in {'all','REFRESHING'}:assert evidence.read_bytes()==before
    else:assert (evidence.parent/'pricing.json.history'/(p.digest(before)+'.json')).read_bytes()==before
    assert 'SECRET' not in p.status_path(evidence).read_text()


def test_restart_does_not_trust_previous_process_ready(evidence):
    old=p.PricingLifecycle(evidence)
    assert old.refresh(key='synthetic',get=get)['status']=='READY'
    new=p.PricingLifecycle(evidence)
    assert not new.admission(evidence.read_bytes())
    assert new.refresh(key='synthetic',get=get)['status']=='READY'
    assert new.admission(evidence.read_bytes()) and not old.admission(evidence.read_bytes())

@pytest.mark.parametrize('hours',[-25,2])
def test_ready_gate_revalidates_evidence_time(evidence,monkeypatch,hours):
    lifecycle=p.PricingLifecycle(evidence)
    lifecycle.refresh(key='synthetic',get=get)
    value=json.loads(evidence.read_bytes())
    value['verified_at_utc']=(datetime.now(timezone.utc)+timedelta(hours=hours)).isoformat()
    evidence.write_text(json.dumps(value))
    state=json.loads(p.status_path(evidence).read_text());state['evidence_sha256']=p.digest(evidence.read_bytes())
    p.atomic_write_json(p.status_path(evidence),state)
    assert not lifecycle.admission(evidence.read_bytes())


def test_refresh_dispatch_mutual_exclusion(evidence):
    import threading
    lifecycle=p.PricingLifecycle(evidence)
    lifecycle.refresh(key='synthetic',get=get)
    entered=threading.Event();release=threading.Event()
    def slow(url,headers):
        entered.set();assert release.wait(5)
        return get(url,headers)
    thread=threading.Thread(target=lambda:lifecycle.refresh(key='synthetic',get=slow))
    thread.start()
    try:
        assert entered.wait(5)
        with pytest.raises(p.RefreshStop):
            with lifecycle.dispatch_guard():pytest.fail('dispatch during refresh')
    finally:release.set();thread.join(5)
    results=[]
    with lifecycle.dispatch_guard():
        thread=threading.Thread(target=lambda:results.append(lifecycle.refresh(key='synthetic',get=lambda *_:pytest.fail('refresh during dispatch'))))
        thread.start();thread.join(5)
    assert results[0]['category']=='refresh_busy'
    assert lifecycle.admission(evidence.read_bytes())


def test_failed_refresh_blocks_sdk_before_reservation(evidence,monkeypatch):
    from server_boundary.multi_case_budget import RoutedPilotClient
    from types import SimpleNamespace as NS
    lifecycle=p.PricingLifecycle(evidence)
    lifecycle.refresh(key='synthetic',get=get)
    class SDK:
        def with_options(self,**kw):return self
        def create(self,**kw):pytest.fail('paid dispatch forbidden')
        @property
        def messages(self):return self
    class Ledger:
        def reserve(self,**kw):pytest.fail('reservation forbidden')
    client=RoutedPilotClient(SDK(),Ledger(),NS(),pricing(),pricing_guard=lifecycle.dispatch_guard)
    wrapper=client.with_options(max_retries=0)
    monkeypatch.setattr(p,'atomic_write_json',lambda *a,**k:(_ for _ in ()).throw(OSError('denied')))
    lifecycle.refresh(key='synthetic',get=get)
    with pytest.raises(p.RefreshStop):wrapper.create()
    assert not client.state['dispatched']


def test_worker_uses_injected_transport_and_stops(evidence):
    import threading
    done=threading.Event();lifecycle=p.PricingLifecycle(evidence)
    original=lifecycle.refresh
    def observed(**kwargs):
        result=original(**kwargs);done.set();return result
    lifecycle.refresh=observed
    lifecycle.start(key='synthetic',get=get,interval_seconds=60)
    try:
        assert done.wait(5)
        assert lifecycle.admission(evidence.read_bytes())
    finally:lifecycle.stop()
    assert not lifecycle._thread.is_alive()


def test_readonly_release_cannot_be_refreshed(evidence):
    lifecycle=p.PricingLifecycle(evidence)
    lifecycle.refresh(key='synthetic',get=get)
    before={str(f.relative_to(evidence.parent)):f.read_bytes() for f in evidence.parent.rglob('*') if f.is_file()}
    evidence.parent.chmod(0o500)
    try:
        assert lifecycle.refresh(key='synthetic',get=lambda *_:pytest.fail('readonly checkout must fail before GET'))['status']=='FAILED'
        assert not lifecycle.admission(evidence.read_bytes())
        assert {str(f.relative_to(evidence.parent)):f.read_bytes() for f in evidence.parent.rglob('*') if f.is_file()}==before
    finally:evidence.parent.chmod(0o700)

@pytest.mark.parametrize('checkpoint',['during_temp_write','before_replace','after_replace'])
def test_interrupted_atomic_state_write_never_admits(evidence,monkeypatch,checkpoint):
    lifecycle=p.PricingLifecycle(evidence)
    lifecycle.refresh(key='synthetic',get=get)
    old=evidence.read_bytes();write=p.atomic_write_json
    def interrupt(path,value,**kwargs):
        def fault(name,target):
            if name==checkpoint:raise OSError('synthetic interrupted write')
        if path==p.status_path(evidence):kwargs['fault_hook']=fault
        return write(path,value,**kwargs)
    monkeypatch.setattr(p,'atomic_write_json',interrupt)
    assert lifecycle.refresh(key='synthetic',get=get)['status']=='FAILED'
    assert not lifecycle.admission(evidence.read_bytes())
    assert evidence.read_bytes()==old
    assert not p.PricingLifecycle(evidence).admission(evidence.read_bytes())


def test_interrupt_after_durable_ready_requires_new_verification(evidence):
    lifecycle=p.PricingLifecycle(evidence)
    class Crash(BaseException):pass
    def crash(stage):
        if stage=='ready_persisted':raise Crash()
    with pytest.raises(Crash):lifecycle.refresh(key='synthetic',get=get,fault=crash)
    assert json.loads(p.status_path(evidence).read_text())['status']=='READY'
    assert not lifecycle.admission(evidence.read_bytes())
    restarted=p.PricingLifecycle(evidence)
    assert not restarted.admission(evidence.read_bytes())
    assert restarted.refresh(key='synthetic',get=get)['status']=='READY'
