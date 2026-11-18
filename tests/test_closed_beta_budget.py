from datetime import datetime,timezone,timedelta
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace as NS
import json
import pytest
from server_boundary import beta_budget as beta,test_authorization_budget as scopes
from server_boundary.cost_accounting import AccountingLedger
from server_boundary.multi_case_budget import PilotBudgetStop
from test_production_policy import ledger
from test_multi_case_budget import payload
from test_showcase_budget import policy as show_policy,job,IDENTITY


def policy():
    p=show_policy()
    for key in ['sender_sha256','max_cases','reviewed_media_sha256']:p.pop(key)
    p.update(kind=beta.KIND,ceiling_micro=300000000,balance_spent_micro=5996715)
    return p

@pytest.fixture
def live(ledger,monkeypatch):
    for k,v in {'AGROPIPE_CLOSED_BETA_ENABLED':'1','AGROPIPE_SHOWCASE_ENABLED':'0','AGROPIPE_V63_RUNTIME':'1','AGROPIPE_DEPLOYMENT_FINANCIAL_HOLD':'1','AGROPIPE_DEPLOYMENT_HOLD_REASON':'token_cost_bound_unverified','AGROPIPE_BETA_OPERATING_CAP_MICRO':'24000000','ANTHROPIC_CUSTOM_HEADERS':'anthropic-workspace-id: '+policy()['workspace']}.items():monkeypatch.setenv(k,v)
    scopes.prepare_schema(ledger.path);scopes.prepare_single_case_schema(ledger.path)
    beta.enroll(ledger.path,authorization_id='beta',owner_decision_sha256='d'*64,scope=policy())
    return AccountingLedger(ledger.path,production=True)


def claim(l,case='new_1',stage='extraction',identity=IDENTITY):
    j=job(case,stage,pilot_sender_commitment='sha256:'+identity)
    j.privacy_clearance.review_type='client-policy-automated'
    beta.claim(l,j,already_registered=False);scopes.bind_job(l,j,already_registered=False)
    return j


def reserve(l,case='new_1',stage='extraction',identity=IDENTITY):
    j=claim(l,case,stage,identity)
    r=l.reserve(case_id=case,identity_sha256=identity,stage=stage,job_id=j.job_id,payload=payload(stage),pricing_evidence={})
    l.mark_dispatch(job_id=j.job_id,payload_sha256=r['payload_sha256']);return r


def finish(l,case):
    for stage in ['extraction','reasoning']:
        r=reserve(l,case,stage);l.settle(job_id=r['job_id'],input_tokens=1000,output_tokens=1000,accepted=True)


def test_multiple_cases_not_personal_quota_and_history_preserved(live):
    for i in range(4):finish(live,'new_'+str(i))
    s=live.status();assert s['beta_admission']['ready']
    assert s['spent_micro']==5996715+240000 and s['reserved_micro']==0
    with live._db() as db:assert db.execute("select spent_micro from cases where case_id='history'").fetchone()[0]==5996715


def test_atomic_concurrency_and_duplicate(live):
    def run(i):
        try:claim(AccountingLedger(live.path,production=True),'new_'+str(i));return True
        except PilotBudgetStop:return False
    with ThreadPoolExecutor(2) as pool:assert sum(pool.map(run,[1,2]))==1
    with live._db() as db:case=db.execute("select case_id from test_authorization_cases where authorization_id='beta'").fetchone()[0]
    claim(live,case);claim(live,case)
    r=reserve(live,case);assert live.status()['reserved_micro']==12000000
    with pytest.raises(PilotBudgetStop):reserve(live,case)
    live.ambiguous(job_id=r['job_id'],reason='synthetic timeout')
    restored=AccountingLedger(live.path,production=True);assert restored.status()['reserved_micro']==12000000
    with pytest.raises(PilotBudgetStop):reserve(restored,'another')
    with pytest.raises(PilotBudgetStop):reserve(restored,case,'reasoning')


def test_operating_cap_adjustable_without_reset(live,monkeypatch):
    finish(live,'new_1');monkeypatch.setenv('AGROPIPE_BETA_OPERATING_CAP_MICRO','12000000')
    s=live.status()['beta_admission'];assert not s['ready'] and s['available_micro']==11940000
    with pytest.raises(PilotBudgetStop):claim(live,'new_2')
    monkeypatch.setenv('AGROPIPE_BETA_OPERATING_CAP_MICRO','24000000');assert live.status()['beta_admission']['ready']
    assert live.status()['beta_admission']['spent_micro']==60000


def test_cap_rechecked_inside_reservation_and_dispatch(live,monkeypatch):
    j=claim(live)
    monkeypatch.setenv('AGROPIPE_BETA_OPERATING_CAP_MICRO','11999999')
    with pytest.raises(PilotBudgetStop):live.reserve(case_id=j.pilot_case_id,identity_sha256=IDENTITY,stage='extraction',job_id=j.job_id,payload=payload('extraction'),pricing_evidence={})
    assert live.status()['reserved_micro']==0
    monkeypatch.setenv('AGROPIPE_BETA_OPERATING_CAP_MICRO','24000000')
    r=live.reserve(case_id=j.pilot_case_id,identity_sha256=IDENTITY,stage='extraction',job_id=j.job_id,payload=payload('extraction'),pricing_evidence={})
    monkeypatch.setenv('AGROPIPE_CLOSED_BETA_ENABLED','0')
    with pytest.raises(PilotBudgetStop):live.mark_dispatch(job_id=j.job_id,payload_sha256=r['payload_sha256'])
    assert live.status()['reserved_micro']==12000000

@pytest.mark.parametrize('change',[{'attempt_number':2},{'pilot_case_id':'history'},{'route':NS(release='f'*40)},{'created_at':datetime(2020,1,1,tzinfo=timezone.utc)}])
def test_signed_binding_rejected(live,change):
    j=job(**change);j.privacy_clearance.review_type='client-policy-automated'
    with pytest.raises(PilotBudgetStop):beta.claim(live,j,already_registered=False)


def test_ordinary_owner_cannot_use_beta_grant(live):
    j=job();j.privacy_clearance.review_type='owner-test-automated'
    with pytest.raises(PilotBudgetStop):beta.claim(live,j,already_registered=False)
    with pytest.raises(PilotBudgetStop):live.scoped_admission('ordinary')
    with pytest.raises(PilotBudgetStop):beta.enroll(live.path,authorization_id='renew',owner_decision_sha256='f'*64,scope=policy())


def test_global_cap_and_api_balance(live,monkeypatch):
    monkeypatch.setenv('AGROPIPE_BETA_OPERATING_CAP_MICRO','300000000')
    with live._db() as db:db.execute("insert into cases values('other',?,290000000,0,'COMPLETE')",(IDENTITY,));db.commit()
    with pytest.raises(PilotBudgetStop):claim(live)
    assert live.status()['reserved_micro']==0
