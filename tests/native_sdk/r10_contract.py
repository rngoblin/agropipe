"""Real installed Anthropic SDK + HTTP MockTransport, never public endpoints."""
import pytest
import httpx2 as httpx
from harness import NativeHTTP, KEY, fixture
from test_r10_first_case_budget import policy, job, payload
from server_boundary.first_case_budget import BudgetClient, BudgetStop, MODEL, CaseBudget

pytestmark = pytest.mark.fast


def test_r10_actual_sdk_reserves_before_http_and_restarts(tmp_path,monkeypatch):
    ledger=policy(tmp_path)
    def respond(request):
        snap=ledger.snapshot()
        assert snap['stages'][-1]['state']=='reserved'
        body=fixture('anthropic','extraction');body['model']=MODEL
        body['usage']['cache_read_input_tokens']=0
        body['usage']['cache_creation_input_tokens']=0
        return httpx.Response(200,json=body,request=request)
    harness=NativeHTTP(monkeypatch,'anthropic',handler=respond)
    try:
        from anthropic import Anthropic
        client=Anthropic(api_key=KEY,max_retries=0,timeout=10)
        for stage,suffix in [('extraction','a'),('reasoning','b')]:
            ledger=CaseBudget(ledger.path)
            BudgetClient(client,ledger,job(stage,suffix)).with_options(max_retries=0,timeout=10).messages.create(**payload(stage))
            ledger.finish(job(stage,suffix),True)
        assert len(harness.requests)==2
        assert all(r['path']=='/v1/messages' for r in harness.requests)
        assert all(c.max_retries==0 for c in harness.clients)
        assert all(r['state']=='succeeded' for r in ledger.snapshot()['stages'])
    finally:
        harness.close()


def test_r10_actual_sdk_500_is_one_http_attempt(tmp_path,monkeypatch):
    ledger=policy(tmp_path)
    harness=NativeHTTP(monkeypatch,'anthropic',body=fixture('anthropic','500'),status=500)
    try:
        from anthropic import Anthropic,InternalServerError
        client=Anthropic(api_key=KEY,max_retries=0,timeout=10)
        wrapped=BudgetClient(client,ledger,job()).with_options(max_retries=0,timeout=10)
        with pytest.raises(InternalServerError):wrapped.messages.create(**payload())
        with pytest.raises(BudgetStop):wrapped.messages.create(**payload())
        assert len(harness.requests)==1
        assert ledger.snapshot()['allowance']['stopped']
    finally:
        harness.close()


def test_r10_actual_sdk_timeout_restart_is_not_a_refund(tmp_path,monkeypatch):
    ledger=policy(tmp_path)
    def timeout(request):
        raise httpx.ReadTimeout('synthetic timeout after possible acceptance',request=request)
    harness=NativeHTTP(monkeypatch,'anthropic',handler=timeout)
    try:
        from anthropic import Anthropic,APITimeoutError
        client=Anthropic(api_key=KEY,max_retries=0,timeout=10)
        with pytest.raises(APITimeoutError):
            BudgetClient(client,ledger,job()).with_options(max_retries=0,timeout=10).messages.create(**payload())
        with pytest.raises(BudgetStop):
            BudgetClient(client,CaseBudget(ledger.path),job()).with_options(max_retries=0,timeout=10).messages.create(**payload())
        assert len(harness.requests)==1
        assert ledger.snapshot()['stages'][0]['state']=='reserved'
    finally:
        harness.close()
