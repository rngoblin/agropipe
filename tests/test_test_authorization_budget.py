"""Authorization-scoped admission; temporary ledgers and fake provider only."""
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timezone,timedelta
from types import SimpleNamespace
import pytest

from server_boundary import test_authorization_budget as scopes
from server_boundary.cost_accounting import AccountingLedger
from server_boundary.multi_case_budget import PilotBudgetStop
from server_boundary.first_case_budget import payload_bound
from test_production_policy import ledger,history,reserve as normal_reserve,settle as normal_settle
from test_multi_case_budget import pricing,payload

IDENTITY='b'*64

@pytest.fixture
def scoped(ledger):
    scopes.prepare_schema(ledger.path)
    scopes.authorize(ledger.path,authorization_id='owner_test_10',owner_decision_sha256='d'*64,
        cases={f'auth_test_{n}':IDENTITY for n in range(8)})
    return ledger


def job(case='auth_test_0',stage='extraction',**changes):
    v=dict(job_id=f'job_{case}_{stage}',pilot_case_id=case,pilot_sender_commitment='sha256:'+IDENTITY,
        stage=SimpleNamespace(value=stage),request_checksum='sha256:'+'e'*64,created_at=datetime.now(timezone.utc))
    v.update(changes)
    return SimpleNamespace(**v)


def reserve(l,case='auth_test_0',stage='extraction',large=False):
    j=job(case,stage);scopes.bind_job(l,j,already_registered=False)
    p=payload(stage)
    if large:p['system']='x'*140000
    result=l.reserve(case_id=case,identity_sha256=IDENTITY,stage=stage,job_id=j.job_id,payload=p,pricing_evidence=pricing())
    return result,p


def finish(l,r,p,*,accepted=True,maximum=False):
    l.mark_dispatch(job_id=r['job_id'],payload_sha256=r['payload_sha256'])
    upper,out,_=payload_bound(p,p['output_config']['effort']=='low' and 'extraction' or 'reasoning')
    l.settle(job_id=r['job_id'],input_tokens=upper if maximum else 1000,output_tokens=out if maximum else 100,accepted=accepted)


def balances(l):
    with l._db() as db:return scopes.balance(db,'owner_test_10')


def test_additive_migration_and_idempotent_authority(ledger):
    before=history(ledger.path)
    scopes.prepare_schema(ledger.path);scopes.prepare_schema(ledger.path)
    after=history(ledger.path)
    assert all(after[k]==v for k,v in before.items())
    args=dict(authorization_id='owner_test_10',owner_decision_sha256='d'*64,cases={'auth_test_new':IDENTITY})
    scopes.authorize(ledger.path,**args);scopes.authorize(ledger.path,**args)
    with pytest.raises(PilotBudgetStop):scopes.authorize(ledger.path,**{**args,'cases':{'auth_test_other':IDENTITY}})
    with sqlite3.connect(ledger.path) as db:
        assert db.execute('SELECT count(*) FROM production_policy_audit').fetchone()[0]==1
        for statement in ["UPDATE test_authorizations SET ceiling_micro=20000000","DELETE FROM test_authorizations","UPDATE test_authorization_cases SET authorization_id='another'"]:
            with pytest.raises(sqlite3.IntegrityError):db.execute(statement)


def test_below_limit_partial_settlement_restart_and_actual_cost(scoped):
    r,p=reserve(scoped)
    assert balances(scoped)['reserved_micro']==5000000
    finish(scoped,r,p)
    scoped=AccountingLedger(scoped.path,production=True)
    assert balances(scoped)['spent_micro']==7500 and balances(scoped)['reserved_micro']==4992500
    r,p=reserve(scoped,stage='reasoning');finish(scoped,r,p)
    b=balances(scoped)
    assert (b['spent_micro'],b['reserved_micro'],b['available_micro'])==(15000,0,9985000)
    s=scoped.status(pricing_evidence=pricing())
    assert s['spent_micro']==5996715+15000 and s['test_authorizations']==[b]
    scopes.prepare_schema(scoped.path)
    scopes.authorize(scoped.path,authorization_id='owner_test_10',owner_decision_sha256='d'*64,
        cases={f'auth_test_{n}':IDENTITY for n in range(8)})
    assert balances(scoped)==b  # Neither re-migration nor re-enrollment resets expenditure.


def test_authorization_exhaustion_from_actual_settlements(scoped):
    for n in range(2):
        for stage in ('extraction','reasoning'):
            r,p=reserve(scoped,f'auth_test_{n}',stage,large=True);finish(scoped,r,p,maximum=True)
    assert balances(scoped)['spent_micro']>5000000
    before=history(scoped.path)
    # A prebound new job is okay; reserve must atomically leave every financial row untouched.
    scopes.bind_job(scoped,job('auth_test_2'),already_registered=False)
    before=history(scoped.path)
    with pytest.raises(PilotBudgetStop,match='authorization allowance'):reserve(scoped,'auth_test_2')
    assert history(scoped.path)==before


def test_global_limit_rolls_back_scope_and_legacy_rows(scoped):
    with sqlite3.connect(scoped.path) as db:
        db.execute("INSERT INTO cases VALUES('other_spending',?,290000000,0,'COMPLETE')",(IDENTITY,))
    scopes.bind_job(scoped,job(),already_registered=False);before=history(scoped.path)
    with pytest.raises(PilotBudgetStop):reserve(scoped)
    assert history(scoped.path)==before and balances(scoped)['reserved_micro']==0


def test_interrupted_transaction_rolls_back_both_and_can_retry(scoped):
    scopes.bind_job(scoped,job(),already_registered=False)
    with sqlite3.connect(scoped.path) as db:
        db.execute("CREATE TRIGGER interrupt_test BEFORE INSERT ON audit WHEN NEW.event='TEST_AUTHORIZATION_RESERVED' BEGIN SELECT RAISE(ABORT,'synthetic interrupted transaction'); END")
    before=history(scoped.path)
    with pytest.raises(sqlite3.IntegrityError):reserve(scoped)
    assert history(scoped.path)==before
    with sqlite3.connect(scoped.path) as db:db.execute('DROP TRIGGER interrupt_test')
    reserve(AccountingLedger(scoped.path,production=True))
    assert balances(scoped)['reserved_micro']==5000000


@pytest.mark.parametrize('near',['scope','global','both'])
def test_concurrent_reservations_cannot_cross_either_ceiling(scoped,near):
    # Synthetic known charges, placed before the concurrent operations.
    with sqlite3.connect(scoped.path) as db:
        if near in ('scope','both'):
            db.execute("INSERT INTO cases VALUES('auth_test_7',?,5000000,0,'COMPLETE')",(IDENTITY,))
        if near in ('global','both'):
            other=300000000-5996715-5000000-(5000000 if near=='both' else 0)
            db.execute("INSERT INTO cases VALUES('other_spend',?,?,0,'COMPLETE')",(IDENTITY,other))
    def attempt(n):
        l=AccountingLedger(scoped.path,production=True)
        try:reserve(l,f'auth_test_{n}');return True
        except PilotBudgetStop:return False
    with ThreadPoolExecutor(2) as pool:assert sum(pool.map(attempt,[0,1]))==1
    s=scoped.status(pricing_evidence=pricing());b=balances(scoped)
    assert s['spent_micro']+s['reserved_micro']<=300000000
    assert b['spent_micro']+b['reserved_micro']<=10000000


@pytest.mark.parametrize('outcome',['ambiguous','unknown_cost'])
def test_unknown_retains_reservation_and_blocks_new_paid_operations(scoped,outcome):
    r,p=reserve(scoped);scoped.mark_dispatch(job_id=r['job_id'],payload_sha256=r['payload_sha256'])
    if outcome=='ambiguous':scoped.ambiguous(job_id=r['job_id'],reason='synthetic missing response')
    else:scoped.settle(job_id=r['job_id'],input_tokens=1000,output_tokens=100,accepted=False,usage_unknown=True)
    restarted=AccountingLedger(scoped.path,production=True)
    assert balances(restarted)['reserved_micro']==5000000
    with pytest.raises(PilotBudgetStop):reserve(restarted,'auth_test_1')
    with pytest.raises(PilotBudgetStop):restarted.mark_dispatch(job_id=r['job_id'],payload_sha256=r['payload_sha256'])


def test_duplicates_and_restart_preserve_original_authorization(scoped):
    j=job();scopes.bind_job(scoped,j,already_registered=False)
    scopes.bind_job(scoped,j,already_registered=True)
    r,p=reserve(scoped)
    before=history(scoped.path)
    with pytest.raises(PilotBudgetStop):reserve(scoped)
    assert history(scoped.path)==before
    restarted=AccountingLedger(scoped.path,production=True)
    restarted.mark_dispatch(job_id=r['job_id'],payload_sha256=r['payload_sha256'])
    with pytest.raises(PilotBudgetStop):restarted.mark_dispatch(job_id=r['job_id'],payload_sha256=r['payload_sha256'])
    with pytest.raises(PilotBudgetStop):scopes.bind_job(restarted,job(request_checksum='sha256:'+'f'*64),already_registered=True)
    with pytest.raises(PilotBudgetStop):scopes.bind_job(restarted,job(job_id='job_new_recovery'),already_registered=False)
    with sqlite3.connect(scoped.path) as db:
        with pytest.raises(sqlite3.IntegrityError):db.execute("UPDATE test_authorization_jobs SET authorization_id='other'")


@pytest.mark.parametrize('failure',['missing_schema','missing_grant','late_grant','historical_job','wrong_sender','unbound_job'])
def test_fail_closed_binding(ledger,failure):
    if failure!='missing_schema':scopes.prepare_schema(ledger.path)
    early=job()
    if failure not in ('missing_schema','missing_grant'):
        scopes.authorize(ledger.path,authorization_id='owner_test_10',owner_decision_sha256='d'*64,cases={'auth_test_0':IDENTITY})
    with pytest.raises(PilotBudgetStop):
        if failure=='unbound_job':
            ledger.reserve(case_id='auth_test_0',identity_sha256=IDENTITY,stage='extraction',job_id=early.job_id,payload=payload('extraction'),pricing_evidence=pricing())
        else:
            j=early if failure=='late_grant' else job()
            if failure=='wrong_sender':j.pilot_sender_commitment='sha256:'+'f'*64
            scopes.bind_job(ledger,j,already_registered=failure=='historical_job')


def test_cannot_borrow_from_another_authorization(scoped):
    scopes.authorize(scoped.path,authorization_id='second',owner_decision_sha256='e'*64,cases={'auth_test_second':IDENTITY})
    with pytest.raises(PilotBudgetStop):scopes.authorize(scoped.path,authorization_id='third',owner_decision_sha256='f'*64,cases={'auth_test_0':IDENTITY})
    scopes.bind_job(scoped,job(),already_registered=False)
    with pytest.raises(PilotBudgetStop):scopes.bind_job(scoped,job('auth_test_second',job_id=job().job_id),already_registered=False)
    with scoped._db() as db:
        assert scopes.balance(db,'second')['available_micro']==10000000


def test_non_test_workflow_and_historical_accounting_unchanged(scoped):
    with sqlite3.connect(scoped.path) as db:original=tuple(db.execute("SELECT * FROM cases WHERE case_id='history'").fetchone())
    for stage in ('extraction','reasoning'):normal_settle(scoped,normal_reserve(scoped,stage=stage))
    assert balances(scoped)['spent_micro']==0 and balances(scoped)['reserved_micro']==0
    with sqlite3.connect(scoped.path) as db:assert tuple(db.execute("SELECT * FROM cases WHERE case_id='history'").fetchone())==original


def test_paid_recovery_cannot_switch_scope(scoped):
    from server_boundary.reasoning_recovery_budget import RecoveryLedger
    recovery=object.__new__(RecoveryLedger);recovery.record={'case_id':'auth_test_0'}
    with pytest.raises(PilotBudgetStop,match='cannot switch'):
        recovery.reserve(case_id='ordinary',identity_sha256=IDENTITY,stage='reasoning',job_id='x',payload={},pricing_evidence={})
    with pytest.raises(PilotBudgetStop,match='cannot switch'):recovery.mark_dispatch(job_id='x',payload_sha256='')


def test_historical_prefixed_case_cannot_be_enrolled(ledger):
    scopes.prepare_schema(ledger.path)
    with sqlite3.connect(ledger.path) as db:
        db.execute("INSERT INTO cases VALUES('auth_test_history',?,12345,0,'COMPLETE')",(IDENTITY,))
    before=history(ledger.path)
    with pytest.raises(PilotBudgetStop,match='historical'):
        scopes.authorize(ledger.path,authorization_id='late',owner_decision_sha256='d'*64,
            cases={'auth_test_history':IDENTITY})
    assert history(ledger.path)==before


def test_same_transaction_contains_both_checks_and_reservation(scoped,monkeypatch):
    from contextlib import contextmanager
    scopes.bind_job(scoped,job(),already_registered=False)
    original=scoped._db;trace=[]
    @contextmanager
    def traced():
        with original() as db:
            db.set_trace_callback(trace.append)
            yield db
    monkeypatch.setattr(scoped,'_db',traced)
    scoped.reserve(case_id='auth_test_0',identity_sha256=IDENTITY,stage='extraction',
        job_id=job().job_id,payload=payload('extraction'),pricing_evidence=pricing())
    begin=trace.index('BEGIN IMMEDIATE');commit=trace.index('COMMIT')
    transaction=trace[begin:commit]
    assert any('SUM(spent_micro+reserved_micro)' in q for q in transaction)
    assert any('JOIN test_authorization_cases' in q for q in transaction)
    assert any(q.startswith('INSERT INTO cases') for q in transaction)
    assert any(q.startswith('INSERT INTO stages') for q in transaction)
    assert trace.count('COMMIT')==1


def test_reasoning_unknown_keeps_stage_reservation_after_partial_reconciliation(scoped):
    r,p=reserve(scoped);finish(scoped,r,p)
    r,p=reserve(scoped,stage='reasoning')
    expected=balances(scoped)['reserved_micro']
    scoped.mark_dispatch(job_id=r['job_id'],payload_sha256=r['payload_sha256'])
    scoped.settle(job_id=r['job_id'],input_tokens=100,output_tokens=100,accepted=True,usage_unknown=True)
    restarted=AccountingLedger(scoped.path,production=True)
    assert balances(restarted)['spent_micro']==7500
    assert balances(restarted)['reserved_micro']==expected>0
    assert not restarted.status(pricing_evidence=pricing())['ready']


def test_bound_job_cannot_disguise_itself_as_non_test(scoped):
    scopes.bind_job(scoped,job(),already_registered=False)
    with pytest.raises(PilotBudgetStop,match='cannot change case'):
        scoped.reserve(case_id='ordinary',identity_sha256=IDENTITY,stage='extraction',
            job_id=job().job_id,payload=payload('extraction'),pricing_evidence=pricing())
