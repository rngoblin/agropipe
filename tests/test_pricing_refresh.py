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
    assert result['status']=='BLOCKED' and result['category']==reason
    assert not p.admission(evidence,old) and evidence.read_bytes()==old
    assert 'SECRET' not in p.status_path(evidence).read_text()
    if reason in p.HOLD:
        assert p.refresh(evidence,key='synthetic',get=lambda *_:pytest.fail('latched hold must not fetch'))==result

@pytest.mark.parametrize('point',['verified','archived','replaced'])
def test_interruption_restart_recovers_without_accepting_partial(evidence,point):
    class Crash(BaseException):pass
    def crash(stage):
        if stage==point:raise Crash()
    with pytest.raises(Crash):p.refresh(evidence,key='synthetic',get=get,fault=crash)
    assert not p.admission(evidence,evidence.read_bytes())
    assert p.refresh(evidence,key='synthetic',get=get)['status']=='READY'
    assert p.admission(evidence,evidence.read_bytes())

@pytest.mark.parametrize('document',[b'',DOC+DOC,DOC.replace(b'Input',b'Cache input'),DOC.replace(b'/ MTok',b'/ token')])
def test_unknown_source_not_inferred(document):
    with pytest.raises(p.RefreshStop):p.official_rates(document)

def test_required_gate_and_startup_no_service_shutdown(evidence,monkeypatch):
    from server_boundary.multi_case_budget import RoutedPilotBudget
    budget=object.__new__(RoutedPilotBudget);budget.accounting_mode='production-v1';budget.pricing_evidence_path=evidence
    monkeypatch.setenv('AGROPIPE_PRICING_REFRESH_REQUIRED','1')
    assert budget._pricing_evidence()=={}
    assert budget._pricing_evidence(allow_expired=True)==json.loads(evidence.read_bytes())
    p.refresh(evidence,key='synthetic',get=get)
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
