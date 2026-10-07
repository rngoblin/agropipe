"""Receipt freshness uses a post-transport clock; all responses are synthetic."""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from llm_execution.stages import build_request
from server_boundary import server_a as module
from server_boundary.contracts import RemoteJobStatus
from server_boundary.errors import AuthenticationError
from server_boundary.security import sign_payload, verify_envelope
from server_boundary.store import AJobStore
from test_server_boundary import _reasoning_case, _components, B_KEY_ID, B_SECRET
from test_r08_reasoning_only import env, authorize
from server_boundary.reasoning_only import DispatchConsumed

pytestmark = pytest.mark.integration

def delayed(tmp_path, delay=120, skew=0, lifetime=300, provider=None):
    start=datetime.now(timezone.utc)
    receipt=start+timedelta(seconds=delay)
    case=_reasoning_case(tmp_path)
    client,service,_=_components(tmp_path,provider=provider)
    job=client.create_job(build_request('reasoning',case,created_at=start),case,now=start,ttl_seconds=1800)
    state=SimpleNamespace(returned=False,clock_calls=0,wire=None)
    class Transport:
        def send(self,raw):
            response=service.handle(raw,now=start)
            state.wire=sign_payload(json.loads(response)['payload'],direction='b_to_a',payload_type='remote_result',key_id=B_KEY_ID,secret=B_SECRET,now=receipt+timedelta(seconds=skew),lifetime_seconds=lifetime)
            state.returned=True
            return state.wire
    def clock():
        assert state.returned, 'receipt clock sampled before transport returned'
        state.clock_calls+=1
        return receipt
    return SimpleNamespace(start=start,receipt=receipt,case=case,client=client,service=service,job=job,transport=Transport(),clock=clock,state=state)

@pytest.mark.parametrize('delay',[60,61,120,900])
def test_delayed_signed_result_uses_injected_receipt_time(tmp_path,delay):
    e=delayed(tmp_path,delay)
    assert e.client.run_remote(e.job,e.case,e.transport,now=e.start,receipt_clock=e.clock)==e.case/'reasoning.json'
    assert e.state.clock_calls==1 and e.service.provider.calls==1
    assert AJobStore(e.case).status(e.job.job_id)==RemoteJobStatus.SUCCEEDED

def test_default_receipt_clock_is_sampled_after_transport(tmp_path,monkeypatch):
    e=delayed(tmp_path,120)
    class Clock(datetime):
        @classmethod
        def now(cls,tz=None):
            assert tz==timezone.utc
            return e.clock()
    monkeypatch.setattr(module,'datetime',Clock)
    assert e.client.run_remote(e.job,e.case,e.transport,now=e.start)==e.case/'reasoning.json'
    assert e.state.clock_calls==1

@pytest.mark.parametrize('skew,accept',[(60,True),(61,False),(-300,True),(-301,False)])
def test_clock_skew_and_expiry_boundaries_at_receipt(tmp_path,skew,accept):
    e=delayed(tmp_path,120,skew)
    if accept:
        assert e.client.run_remote(e.job,e.case,e.transport,now=e.start,receipt_clock=e.clock)
    else:
        with pytest.raises(AuthenticationError):e.client.run_remote(e.job,e.case,e.transport,now=e.start,receipt_clock=e.clock)
        assert not (e.case/'reasoning.json').exists()
    assert e.state.clock_calls==1

def test_duplicate_then_expired_replay_respects_receipt_freshness(tmp_path):
    e=delayed(tmp_path)
    target=e.client.run_remote(e.job,e.case,e.transport,now=e.start,receipt_clock=e.clock)
    before=target.read_bytes()
    assert e.client.accept_result(e.state.wire,e.case,now=e.receipt+timedelta(seconds=1))==target
    with pytest.raises(AuthenticationError,match='expired'):
        e.client.accept_result(e.state.wire,e.case,now=e.receipt+timedelta(seconds=301))
    assert target.read_bytes()==before and e.service.provider.calls==1

def test_receipt_clock_does_not_weaken_signature_check(tmp_path):
    e=delayed(tmp_path)
    original=e.transport.send
    def tampered(raw):
        value=json.loads(original(raw));value['signature']='hmac-sha256:'+'0'*64
        return json.dumps(value).encode()
    e.transport.send=tampered
    with pytest.raises(AuthenticationError,match='HMAC'):
        e.client.run_remote(e.job,e.case,e.transport,now=e.start,receipt_clock=e.clock)

@pytest.mark.parametrize('delay',[60,61,120,900])
@pytest.mark.parametrize('ambiguous',[False,True])
def test_ronly_bridge_samples_receipt_and_stays_consumed(env,monkeypatch,delay,ambiguous):
    authorize(env);job=env.driver().prepare(now=env.now)
    receipt=env.now+timedelta(seconds=delay);sent=[];sampled=[]
    client=env.driver()._client()
    def accept(wire,case,*,now=None):
        assert now==receipt and len(sent)==1
        verify_envelope(wire,expected_direction='b_to_a',expected_payload_type='remote_result',keyring={B_KEY_ID:B_SECRET},now=now)
        if ambiguous:AJobStore(case).append_event(job.job_id,RemoteJobStatus.UNKNOWN_AMBIGUOUS,now=now)
        return None
    monkeypatch.setattr(client,'accept_result',accept)
    monkeypatch.setattr(type(env.driver()),'_client',lambda self:client)
    class Transport:
        def send(self,raw):
            sent.append(raw)
            return sign_payload({'synthetic':'clock-only'},direction='b_to_a',payload_type='remote_result',key_id=B_KEY_ID,secret=B_SECRET,now=receipt)
    def clock():
        assert len(sent)==1;sampled.append(receipt);return receipt
    env.driver().dispatch(Transport(),now=env.now,receipt_clock=clock)
    for _ in range(2):
        with pytest.raises(DispatchConsumed):env.driver().dispatch(Transport(),now=receipt,receipt_clock=clock)
    assert len(sent)==len(sampled)==1

def test_delayed_signed_ambiguous_result_stays_ambiguous(tmp_path):
    from llm_execution.providers import MockLLMProvider,MockScenario
    e=delayed(tmp_path,900,provider=MockLLMProvider(MockScenario.TIMEOUT))
    assert e.client.run_remote(e.job,e.case,e.transport,now=e.start,receipt_clock=e.clock) is None
    assert AJobStore(e.case).status(e.job.job_id)==RemoteJobStatus.UNKNOWN_AMBIGUOUS
    assert e.service.provider.calls==1 and e.state.clock_calls==1

@pytest.mark.parametrize('error',[TimeoutError,KeyboardInterrupt])
def test_ronly_transport_failure_never_samples_receipt_or_resends(env,error):
    authorize(env);env.driver().prepare(now=env.now);sent=[]
    class Transport:
        def send(self,raw):sent.append(raw);raise error()
    def clock():pytest.fail('receipt clock called without returned response')
    with pytest.raises(error):env.driver().dispatch(Transport(),now=env.now,receipt_clock=clock)
    with pytest.raises(DispatchConsumed):env.driver().dispatch(Transport(),now=env.now,receipt_clock=clock)
    assert len(sent)==1

def test_injected_naive_receipt_clock_rejected(tmp_path):
    e=delayed(tmp_path)
    with pytest.raises(ValueError,match='timezone-aware'):
        e.client.run_remote(e.job,e.case,e.transport,now=e.start,receipt_clock=lambda:e.receipt.replace(tzinfo=None))
