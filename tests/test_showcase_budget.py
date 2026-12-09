from datetime import datetime,timezone,timedelta
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace as NS
import json
import pytest
from server_boundary import showcase_budget as show
from server_boundary import test_authorization_budget as scopes
from server_boundary.cost_accounting import AccountingLedger
from server_boundary.multi_case_budget import PilotBudgetStop
from test_production_policy import ledger,history
from test_multi_case_budget import payload

IDENTITY='b'*64

def policy():
    from server_boundary.first_case_budget import WORKSPACE_ID
    now=datetime.now(timezone.utc)
    return dict(kind=show.KIND,provider='anthropic',model='claude-opus-5',workspace=WORKSPACE_ID,sender_sha256=IDENTITY,
        release='a'*40,reserve_micro=12000000,ceiling_micro=24000000,global_micro=300000000,
        input_token_ceiling=1000000,output_caps={'extraction':16000,'reasoning':48000},input_micro=5,output_micro=25,
        rate_basis='owner-approved-standard-rate-assumption',rate_evidence_sha256='sha256:'+'e'*64,
        approved_at=now.isoformat(),expires_at=(now+timedelta(hours=1)).isoformat(),
        excluded_case_ids=['2026-11-17_001','history'],max_cases=2,api_balance_micro=32980000,api_balance_verified_at=now.isoformat(),reviewed_media_sha256=['sha256:'+'c'*64])

@pytest.fixture
def showcase(ledger,monkeypatch):
    for k,v in {'AGROPIPE_SHOWCASE_ENABLED':'1','AGROPIPE_V63_RUNTIME':'1','AGROPIPE_DEPLOYMENT_FINANCIAL_HOLD':'1','AGROPIPE_DEPLOYMENT_HOLD_REASON':'token_cost_bound_unverified'}.items():monkeypatch.setenv(k,v)
    from server_boundary.first_case_budget import WORKSPACE_ID
    monkeypatch.setenv('ANTHROPIC_CUSTOM_HEADERS','anthropic-workspace-id: '+WORKSPACE_ID)
    scopes.prepare_schema(ledger.path);scopes.prepare_single_case_schema(ledger.path)
    show.enroll(ledger.path,authorization_id='showcase',owner_decision_sha256='d'*64,scope=policy())
    return AccountingLedger(ledger.path,production=True)

def job(case='new_1',stage='extraction',**kw):
    v=dict(job_id=case+'_'+stage,pilot_case_id=case,pilot_sender_commitment='sha256:'+IDENTITY,
        stage=NS(value=stage),request_checksum='sha256:'+'1'*64,created_at=datetime.now(timezone.utc),attempt_number=1,
        route=NS(release='a'*40),ordered_media=[NS(sha256='sha256:'+'c'*64)],outbound_bundle=NS(bundle_sha256='sha256:'+'c'*64),privacy_clearance=NS(clearance_sha256='sha256:'+'f'*64))
    v.update(kw);return NS(**v)

def reserve(l,case='new_1',stage='extraction'):
    j=job(case,stage);show.claim(l,j,already_registered=False);scopes.bind_job(l,j,already_registered=False)
    r=l.reserve(case_id=case,identity_sha256=IDENTITY,stage=stage,job_id=j.job_id,payload=payload(stage),pricing_evidence={})
    l.mark_dispatch(job_id=j.job_id,payload_sha256=r['payload_sha256']);return r

def finish(l,case='new_1'):
    for stage in ['extraction','reasoning']:
        r=reserve(l,case,stage);l.settle(job_id=r['job_id'],input_tokens=1000,output_tokens=1000,accepted=True)

def test_two_new_cases_then_close(showcase):
    l=showcase
    assert l.status()['showcase_admission']['remaining_slots']==2
    finish(l);finish(AccountingLedger(l.path,production=True),'new_2')
    s=l.status()['showcase_admission'];assert s['remaining_slots']==0 and not s['ready']
    assert s['spent_micro']==120000 and s['reserved_micro']==0
    with pytest.raises(PilotBudgetStop):reserve(l,'new_3')
    with l._db() as db:assert db.execute("select spent_micro from cases where case_id='history'").fetchone()[0]==5996715

def test_duplicate_webhook_claim_does_not_spend_second_slot(showcase):
    j=job();show.claim(showcase,j,already_registered=False);show.claim(showcase,j,already_registered=False)
    assert showcase.status()['showcase_admission']['remaining_slots']==1
    scopes.bind_job(showcase,j,already_registered=False);scopes.bind_job(showcase,j,already_registered=False)
    with showcase._db() as db:assert db.execute('select count(*) from test_authorization_jobs').fetchone()[0]==1

def test_concurrent_cases_cannot_both_claim(showcase):
    def attempt(i):
        try:show.claim(AccountingLedger(showcase.path,production=True),job('new_'+str(i)),already_registered=False);return 1
        except PilotBudgetStop:return 0
    with ThreadPoolExecutor(2) as pool:assert sum(pool.map(attempt,[1,2]))==1

def test_unknown_retains_full_reservation_and_blocks_next(showcase):
    r=reserve(showcase);showcase.ambiguous(job_id=r['job_id'],reason='synthetic timeout')
    l=AccountingLedger(showcase.path,production=True)
    assert l.status()['reserved_micro']==12000000
    with pytest.raises(PilotBudgetStop):reserve(l,'new_2')
    with pytest.raises(PilotBudgetStop):reserve(l,'new_1')
    with pytest.raises(PilotBudgetStop):reserve(l,'new_1','reasoning')

@pytest.mark.parametrize('kwargs',[{'pilot_case_id':'2026-11-17_001'},{'pilot_sender_commitment':'sha256:'+'c'*64},{'route':NS(release='f'*40)},{'attempt_number':2},{'stage':'reasoning'},{'created_at':datetime(2020,1,1,tzinfo=timezone.utc)}])
def test_wrong_binding_never_claims(showcase,kwargs):
    with pytest.raises(PilotBudgetStop):show.claim(showcase,job(**kwargs),already_registered=False)
    assert showcase.status()['showcase_admission']['remaining_slots']==2

def test_prior_job_no_retroactive_grant(showcase):
    with pytest.raises(PilotBudgetStop):show.claim(showcase,job(),already_registered=True)

def test_global_ceiling_atomic(showcase):
    with showcase._db() as db:db.execute("insert into cases values('other',?,290000000,0,'COMPLETE')",(IDENTITY,));db.commit()
    with pytest.raises(PilotBudgetStop):reserve(showcase)
    assert showcase.status()['reserved_micro']==0

def test_budget_policy_not_reset_or_extended(showcase):
    with pytest.raises(PilotBudgetStop):show.enroll(showcase.path,authorization_id='again',owner_decision_sha256='e'*64,scope=policy())
    for key,val in [('ceiling_micro',25000000),('reserve_micro',13000000),('max_cases',3),('api_balance_micro',23000000)]:
        p=policy();p[key]=val
        with pytest.raises(PilotBudgetStop):show.validate(p)

def test_expiry_and_disable_block_dispatch_not_settlement(showcase,monkeypatch):
    r=reserve(showcase)
    monkeypatch.setenv('AGROPIPE_SHOWCASE_ENABLED','0')
    with pytest.raises(PilotBudgetStop):reserve(showcase,'new_2')
    showcase.settle(job_id=r['job_id'],input_tokens=1000,output_tokens=1000,accepted=True)
    assert showcase.status()['reserved_micro']==11970000
    with pytest.raises(PilotBudgetStop):reserve(showcase,'new_1','reasoning')

def test_migration_preserves_existing_15_grant(ledger,monkeypatch):
    from test_single_case_admission import policy as old_policy
    scopes.prepare_schema(ledger.path);scopes.prepare_single_case_schema(ledger.path)
    scopes.authorize_single_case(ledger.path,authorization_id='old',owner_decision_sha256='f'*64,scope=old_policy())
    before=history(ledger.path);scopes.prepare_single_case_schema(ledger.path)
    assert history(ledger.path)==before

def test_interrupted_claim_has_no_slot(showcase):
    with showcase._db() as db:
        db.execute("CREATE TRIGGER fail_claim BEFORE INSERT ON test_authorization_cases BEGIN SELECT RAISE(ABORT,'synthetic'); END");db.commit()
    import sqlite3
    with pytest.raises(sqlite3.IntegrityError):show.claim(showcase,job(),already_registered=False)
    assert showcase.status()['showcase_admission']['remaining_slots']==2

def test_photo_selection_accepts_null_polarity():
    from agronomy.photo_selection import select_frames
    value={'observations':[{'id':'o','polarity':None}], 'frames':[{'file':'a.jpg','usable':True,'contains':['o'],'slot':'РАСТЕНИЕ'}]}
    assert len(select_frames(value))==1


def test_unreviewed_visible_photo_does_not_claim(showcase):
    with pytest.raises(PilotBudgetStop,match='unreviewed'):
        show.claim(showcase,job(ordered_media=[NS(sha256='sha256:'+'9'*64)]),already_registered=False)
    assert showcase.status()['showcase_admission']['remaining_slots']==2


def test_workspace_change_blocks_before_reservation(showcase,monkeypatch):
    monkeypatch.setenv('ANTHROPIC_CUSTOM_HEADERS','anthropic-workspace-id: wrong')
    with pytest.raises(PilotBudgetStop):reserve(showcase)
    assert showcase.status()['reserved_micro']==0
