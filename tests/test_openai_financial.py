from datetime import datetime,timezone,timedelta
from types import SimpleNamespace as NS
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import pytest
from server_boundary import openai_financial as oa,beta_budget as beta,test_authorization_budget as auth
from server_boundary.cost_accounting import AccountingLedger
from server_boundary.multi_case_budget import PilotBudgetStop
from test_production_policy import ledger,history
from test_v63_runtime import bound
from test_closed_beta_budget import policy as old_policy
from test_showcase_budget import job,IDENTITY


def policy():
    p=old_policy();now=datetime.now(timezone.utc)
    p.update(provider='openai',model=oa.MODEL,workspace='proj_synthetic',reserve_micro=oa.CAP,
        ceiling_micro=oa.CAP,input_token_ceiling=oa.INPUT_CAP,output_caps=oa.OUTPUT_CAPS,
        input_micro=oa.INPUT_UPPER,output_micro=oa.OUTPUT_UPPER,
        rate_basis='official-openai-standard-account-approved/v1',max_cases=1,
        owner_sender_sha256=IDENTITY,token_count_contract='responses.input_tokens/full-payload/v1',
        approved_at=now.isoformat(),expires_at=(now+timedelta(hours=1)).isoformat(),
        api_balance_verified_at=now.isoformat(),api_balance_micro=5_000_000)
    return p

@pytest.fixture
def live(ledger,monkeypatch):
    for k,v in {'AGROPIPE_B_PROVIDER':'openai','AGROPIPE_OPENAI_CANARY_ENABLED':'1',
        'OPENAI_PROJECT_ID':'proj_synthetic','AGROPIPE_CLOSED_BETA_ENABLED':'1',
        'AGROPIPE_SHOWCASE_ENABLED':'0','AGROPIPE_V63_RUNTIME':'1',
        'AGROPIPE_DEPLOYMENT_FINANCIAL_HOLD':'1','AGROPIPE_DEPLOYMENT_HOLD_REASON':'token_cost_bound_unverified',
        'AGROPIPE_BETA_OPERATING_CAP_MICRO':'5000000'}.items():monkeypatch.setenv(k,v)
    auth.prepare_schema(ledger.path);auth.prepare_single_case_schema(ledger.path)
    beta.enroll(ledger.path,authorization_id='openai_once',owner_decision_sha256='e'*64,scope=policy())
    return AccountingLedger(ledger.path,production=True)


def claim(l,case='openai_new',stage='extraction',identity=IDENTITY):
    j=job(case,stage,pilot_sender_commitment='sha256:'+identity)
    j.privacy_clearance.review_type='client-policy-automated'
    beta.claim(l,j,already_registered=False);auth.bind_job(l,j,already_registered=False)
    return j


def payload(stage='extraction'):
    from llm_execution.openai_provider import OpenAIProvider,OpenAIProviderConfig
    from server_boundary.b_routes import profile_examples
    from llm_execution.contracts import GenerationRequirements
    p=OpenAIProvider(OpenAIProviderConfig(api_key='synthetic',model=oa.MODEL,image_detail='high',timeout_seconds=120,
        max_output_tokens=oa.OUTPUT_CAPS[stage]))
    examples=profile_examples({s:GenerationRequirements(max_output_tokens=oa.OUTPUT_CAPS[s]) for s in oa.OUTPUT_CAPS})
    r,i=examples[0 if stage=='extraction' else 1]
    return p._request_payload(r,i)[0]


def reserve(l,j,p=None):
    p=p or payload(j.stage.value);_,_,digest=oa.payload_bound(p,j.stage.value)
    return l.reserve(case_id=j.pilot_case_id,identity_sha256=IDENTITY,stage=j.stage.value,
        job_id=j.job_id,payload=p,pricing_evidence={'openai_input_tokens':100,'payload_sha256':digest})


def response(**overrides):
    value=dict(model=oa.MODEL,service_tier='default',usage=NS(input_tokens=1000,output_tokens=100,
        input_tokens_details=NS(cached_tokens=100,cache_write_tokens=0)))
    value.update(overrides);return NS(**value)


def test_atomic_scope_and_global_history(live):
    j=claim(live);r=reserve(live,j)
    assert live.status()['reserved_micro']==5_000_000
    assert live.status()['spent_micro']==5_996_715
    with pytest.raises(PilotBudgetStop):reserve(live,j)
    live.mark_dispatch(job_id=j.job_id,payload_sha256=r['payload_sha256'])
    result=live.settle_response(job_id=j.job_id,response=response(),accepted=True)
    assert result['actual_micro']==6204
    j2=claim(live,stage='reasoning');r2=reserve(live,j2)
    live.mark_dispatch(job_id=j2.job_id,payload_sha256=r2['payload_sha256'])
    live.settle_response(job_id=j2.job_id,response=response(),accepted=True)
    assert live.status()['reserved_micro']==0
    assert live.status()['spent_micro']==5_996_715+12408
    assert not live.status()['beta_admission']['ready']
    with pytest.raises(PilotBudgetStop):claim(live,'second')


def test_concurrent_single_case(live):
    def attempt(n):
        try:claim(AccountingLedger(live.path,production=True),'case_'+str(n));return 1
        except PilotBudgetStop:return 0
    with ThreadPoolExecutor(2) as p:assert sum(p.map(attempt,[1,2]))==1


def test_unknown_restart_retains_all_commitment(live):
    j=claim(live);r=reserve(live,j);live.mark_dispatch(job_id=j.job_id,payload_sha256=r['payload_sha256'])
    with pytest.raises(PilotBudgetStop):live.settle_response(job_id=j.job_id,response=response(usage=None),accepted=False)
    l=AccountingLedger(live.path,production=True)
    assert l.status()['reserved_micro']==5_000_000
    with pytest.raises(PilotBudgetStop):reserve(l,j)
    with pytest.raises(PilotBudgetStop):claim(l,'second')

@pytest.mark.parametrize('change',[{'model':'other'},{'max_output_tokens':16001},{'tools':[]},{'truncation':'auto'},{'instructions':'x'*400001}])
def test_payload_rejects_unbounded_features(change):
    p=payload();p.update(change)
    with pytest.raises(PilotBudgetStop):oa.payload_bound(p,'extraction')


def test_count_bound_full_reservation_and_no_retry(live):
    j=claim(live);calls=[]
    class SDK:
        def __init__(self):self.responses=self;self.input_tokens=NS(count=self.count)
        def with_options(self,**kw):assert kw.get('max_retries')==0;return self
        def count(self,**kw):
            assert {'input','instructions','text','model','truncation'}<=set(kw)
            calls.append('count');return NS(object='response.input_tokens',input_tokens=100)
        def create(self,**kw):
            calls.append('paid');assert kw['service_tier']=='default'
            assert live.status()['reserved_micro']==5_000_000
            raise TimeoutError('synthetic')
    gate=oa.OpenAIPilotClient(SDK(),live,j)
    with pytest.raises(TimeoutError):gate.create(**payload())
    with pytest.raises(PilotBudgetStop):gate.create(**payload())
    assert calls==['count','paid'] and live.status()['reserved_micro']==5_000_000


def test_disabled_ordinary_wrong_owner_and_unknown_account(live,monkeypatch):
    with pytest.raises(PilotBudgetStop):claim(live,identity='f'*64)
    with pytest.raises(PilotBudgetStop):live.scoped_admission('ordinary')
    j=claim(live);monkeypatch.setenv('OPENAI_PROJECT_ID','proj_other')
    with pytest.raises(PilotBudgetStop):reserve(live,j)
    assert live.status()['reserved_micro']==0


def test_budget_and_global_exhaustion(live):
    with live._db() as db:db.execute("UPDATE cases SET spent_micro=299000000 WHERE case_id='history'");db.commit()
    with pytest.raises(PilotBudgetStop):claim(live)


def test_migration_is_idempotent_and_preserves_rows(live):
    before=history(live.path)
    auth.prepare_single_case_schema(live.path);auth.prepare_single_case_schema(live.path)
    assert history(live.path)==before


def test_known_envelope_and_cache_usage():
    assert oa.CASE_UPPER==3_808_000 and oa.CASE_UPPER<oa.CAP
    assert oa.usage_cost(response())[2]==6204
    with pytest.raises(PilotBudgetStop):oa.usage_cost(response(service_tier='fast'))


@pytest.mark.parametrize('scenario',['success','restart','provider_timeout','provider_reply_lost','delivery_unknown','privacy','pdf_error'])
def test_openai_full_signed_e2e(tmp_path,monkeypatch,reasoning_keys,bound,scenario):
    from test_autonomous_e2e import run_signed_e2e
    run_signed_e2e(tmp_path,monkeypatch,reasoning_keys,bound,scenario,premium=True,beta_mode=True,openai_mode=True)
