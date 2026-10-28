import json,sqlite3
from datetime import datetime,timedelta,timezone
from types import SimpleNamespace
import pytest
from server_boundary.cost_accounting import AccountingLedger,prepare_schema
from server_boundary.multi_case_budget import PilotLedger,PilotBudgetStop,PilotSDKGate,RoutedPilotBudget
from test_multi_case_budget import payload,pricing,FakeSDK
pytestmark=pytest.mark.fast


def ledger(tmp_path):
    tmp_path.chmod(0o700)
    base=PilotLedger.initialize(tmp_path/'cost.sqlite3',per_case_micro=5_000_000,global_micro=30_000_000,
        valid_until=datetime.now(timezone.utc).date().isoformat(),owner_decision_sha256='a'*64)
    with sqlite3.connect(base.path) as db:
        db.execute("UPDATE policy SET valid_until='2000-01-01'")
        db.execute("INSERT INTO cases VALUES('history',?,40000000,0,'COMPLETE')",('b'*64,))
        before=list(db.iterdump())
    prepare_schema(base.path)
    with sqlite3.connect(base.path) as db:
        assert db.execute('SELECT spent_micro FROM cases').fetchone()[0]==40000000
        assert db.execute('SELECT valid_until FROM policy').fetchone()[0]=='2000-01-01'
    return AccountingLedger(base.path)


def call(l,case,stage,evidence=None,inputs=1000,outputs=100):
    job='job_'+case+'_'+stage;request=payload(stage)
    r=l.reserve(case_id=case,identity_sha256='b'*64,stage=stage,job_id=job,payload=request,pricing_evidence=pricing() if evidence is None else evidence)
    l.mark_dispatch(job_id=job,payload_sha256=r['payload_sha256'])
    return l.settle(job_id=job,input_tokens=inputs,output_tokens=outputs,accepted=True)


def test_expired_policy_and_global_cap_are_advisory(tmp_path):
    l=ledger(tmp_path);p=pricing();p['verified_at_utc']=(datetime.now(timezone.utc)-timedelta(days=3)).isoformat()
    call(l,'new','extraction',p);call(l,'new','reasoning',p)
    s=l.status(pricing_evidence=p)
    assert s['ready'] and not s['policy_valid'] and not s['pricing_evidence_ready']
    assert s['spent_micro']==40015000 and s['pricing_status']=='stale_estimate'
    assert 'legacy_validity_expired' in s['warnings']


def test_no_per_case_cap_and_warning_not_retry(tmp_path):
    l=ledger(tmp_path)
    # Existing balance already above the former cap must not block reasoning.
    call(l,'new','extraction')
    with sqlite3.connect(l.path) as db:db.execute("UPDATE cases SET spent_micro=6000000 WHERE case_id='new'")
    call(l,'new','reasoning')
    row=next(r for r in l.status(pricing_evidence=pricing())['cases'] if r['case_id']=='new')
    assert row['high_cost_warning'] and row['cost_micro']==6007500
    with pytest.raises(PilotBudgetStop):call(l,'new','extraction')


def test_unknown_price_never_zero(tmp_path):
    l=ledger(tmp_path);assert call(l,'new','extraction',{})['actual_micro'] is None
    call(l,'new','reasoning',{})
    s=l.status(pricing_evidence={});assert s['ready'] and s['total_cost_micro'] is None and s['unknown_cost_jobs']==2
    row=next(r for r in s['cases'] if r['case_id']=='new')
    assert row['cost_micro'] is None and row['stage_costs']=={'extraction':None,'reasoning':None}


def test_duplicate_settlement_and_dispatch_refused(tmp_path):
    l=ledger(tmp_path);sdk=FakeSDK();req=payload('extraction')
    r=l.reserve(case_id='new',identity_sha256='b'*64,stage='extraction',job_id='job_new',payload=req,pricing_evidence=pricing())
    gate=PilotSDKGate(sdk,l,r,'extraction');response=gate.create(**req)
    l.settle_response(job_id='job_new',response=response,accepted=True)
    with pytest.raises(PilotBudgetStop):gate.create(**req)
    with pytest.raises(PilotBudgetStop):l.settle_response(job_id='job_new',response=response,accepted=True)
    assert sdk.calls==1


def test_ambiguous_never_replayed_or_released(tmp_path):
    l=ledger(tmp_path)
    class Broken(FakeSDK):
        def create(self,**kwargs):self.calls+=1;raise TimeoutError('unknown')
    sdk=Broken();req=payload('extraction');r=l.reserve(case_id='new',identity_sha256='b'*64,stage='extraction',job_id='job_new',payload=req,pricing_evidence=pricing())
    gate=PilotSDKGate(sdk,l,r,'extraction')
    with pytest.raises(TimeoutError):gate.create(**req)
    with pytest.raises(PilotBudgetStop):gate.create(**req)
    assert sdk.calls==1 and not l.status(pricing_evidence=pricing())['ready']
    with pytest.raises(PilotBudgetStop):call(l,'other','extraction')


def test_explicit_migration_and_opt_in(tmp_path,monkeypatch):
    l=ledger(tmp_path);p=tmp_path/'pricing.json';p.write_text(json.dumps(pricing()));p.chmod(0o600)
    monkeypatch.setenv('AGROPIPE_COST_ACCOUNTING_MODE','observe-v1')
    routed=RoutedPilotBudget(l.path,p,'a'*64);assert routed.readiness()['ready']
    p.unlink();assert routed.readiness()['pricing_status']=='unknown'
    monkeypatch.setenv('AGROPIPE_COST_ACCOUNTING_MODE','pilot')
    p.write_text(json.dumps(pricing()));p.chmod(0o600)
    assert not RoutedPilotBudget(l.path,p,'a'*64).readiness()['ready']


def test_unknown_cache_price_records_usage_without_fake_zero(tmp_path):
    l=ledger(tmp_path);r=l.reserve(case_id='new',identity_sha256='b'*64,stage='extraction',job_id='job_cache',payload=payload('extraction'),pricing_evidence=pricing())
    l.mark_dispatch(job_id='job_cache',payload_sha256=r['payload_sha256'])
    result=l.settle_response(job_id='job_cache',response={'usage':{'input_tokens':1000,'output_tokens':100,'cache_read_input_tokens':50}},accepted=True)
    assert result['actual_micro'] is None
    s=l.status(pricing_evidence=pricing());assert s['unknown_cost_jobs']==1 and s['total_cost_micro'] is None
    assert json.loads(s['cost_observations'][0]['usage_json'])['cache_read_input_tokens']==50


def test_warning_strictly_above_three_dollars(tmp_path):
    l=ledger(tmp_path)
    with sqlite3.connect(l.path) as db:db.execute("UPDATE cases SET spent_micro=3000000 WHERE case_id='history'")
    assert not l.status(pricing_evidence=pricing())['cases'][0]['high_cost_warning']
    with sqlite3.connect(l.path) as db:db.execute("UPDATE cases SET spent_micro=3000001 WHERE case_id='history'")
    assert l.status(pricing_evidence=pricing())['cases'][0]['high_cost_warning']


@pytest.mark.parametrize('a_mode,b_mode',[('observe-v1',None),('pilot','observe-v1'),('invalid','observe-v1')])
def test_ab_mode_mismatch_rejected(monkeypatch,a_mode,b_mode):
    import owner_test_e2e as e
    import server_boundary.first_case_budget as f
    monkeypatch.setattr(f,'configured_case',lambda:None);monkeypatch.setattr(f,'required_case',lambda *a:None);monkeypatch.setattr(f,'pilot_mode',lambda:True)
    monkeypatch.setenv('AGROPIPE_COST_ACCOUNTING_MODE',a_mode)
    config=SimpleNamespace(route=SimpleNamespace(compatibility=SimpleNamespace(job_protocol='1.3')))
    with pytest.raises(e.OwnerTestE2EError):
        e._verify_readiness(config,{'pilot_budget':{'ready':True,'accounting_mode':b_mode,'unresolved_stages':0}},'a'*40,'case')


def test_migration_required_and_old_rows_preserved(tmp_path):
    tmp_path.chmod(0o700)
    old=PilotLedger.initialize(tmp_path/'old.sqlite',per_case_micro=5000000,global_micro=30000000,
        valid_until=datetime.now(timezone.utc).date().isoformat(),owner_decision_sha256='a'*64)
    with sqlite3.connect(old.path) as db:before={t:list(db.execute('SELECT * FROM '+t)) for t in ['policy','cases','stages','audit']}
    with pytest.raises(PilotBudgetStop,match='migration'):AccountingLedger(old.path)
    prepare_schema(old.path);prepare_schema(old.path)
    with sqlite3.connect(old.path) as db:assert before=={t:list(db.execute('SELECT * FROM '+t)) for t in before}
