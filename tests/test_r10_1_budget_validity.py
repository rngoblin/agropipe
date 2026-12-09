"""Offline, file-backed checks for the one-time pricing-validity operation."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
import json
import sqlite3

import pytest

from server_boundary.first_case_budget import (
    BudgetStop, CALCULATION_ID, CaseBudget, MODEL, MODEL_MAX_INPUT,
    OUTPUT_MICRO, INPUT_MICRO, PRICE_ID, PRICING_SOURCE,
    PROTECTED_CASE_ID, WORKSPACE_ID, cost,
)

pytestmark = pytest.mark.fast


def ledger(tmp_path):
    return CaseBudget.initialize(tmp_path / 'budget.sqlite3', PROTECTED_CASE_ID,
                                 valid_until=date.today().isoformat())


def evidence():
    return {
        'model_id': MODEL, 'max_input_tokens': MODEL_MAX_INPUT,
        'max_output_tokens': 128_000,
        'input_usd_per_mtok': INPUT_MICRO,
        'output_usd_per_mtok': OUTPUT_MICRO,
        'price_id': PRICE_ID, 'calculation_id': CALCULATION_ID,
        'workspace_id': WORKSPACE_ID, 'models_api_verified': True,
        'pricing_source': PRICING_SOURCE,
        'verified_at_utc': datetime.now(timezone.utc).isoformat(),
    }


def extend(path, *, observed=None, previous=None, target=None, case_id=PROTECTED_CASE_ID,
           calculation_id=CALCULATION_ID):
    return CaseBudget.extend_validity(
        path, case_id, calculation_id=calculation_id,
        expected_valid_until=previous or date.today().isoformat(),
        valid_until=target or (date.today() + timedelta(days=1)).isoformat(),
        pricing_evidence=observed or evidence())


def audit(path):
    with sqlite3.connect(path) as db:
        return db.execute('SELECT * FROM validity_audit').fetchall()


def test_success_preserves_file_identity_allowance_and_history(tmp_path):
    original = ledger(tmp_path)
    before = original.status_snapshot(original.path)
    inode = original.path.stat().st_ino
    observed = evidence()
    result = extend(original.path, observed=observed)
    after = CaseBudget.status_snapshot(original.path)
    assert result['outcome'] == 'extended'
    assert original.path.stat().st_ino == inode
    assert after['stages'] == before['stages'] == []
    assert {k: v for k, v in after['allowance'].items() if k != 'valid_until'} == {
        k: v for k, v in before['allowance'].items() if k != 'valid_until'}
    assert after['allowance']['valid_until'] == result['valid_until']
    assert len(audit(original.path)) == 1
    assert json.loads(audit(original.path)[0][-1]) == observed


def test_expired_ledger_can_be_inspected_and_extended(tmp_path):
    original = ledger(tmp_path)
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    with sqlite3.connect(original.path) as db:
        db.execute('UPDATE allowance SET valid_until=?', (yesterday,))
    with pytest.raises(BudgetStop, match='expired'):
        CaseBudget(original.path)
    assert CaseBudget.status_snapshot(original.path)['allowance']['valid_until'] == yesterday
    assert extend(original.path, previous=yesterday)['outcome'] == 'extended'
    assert CaseBudget(original.path).readiness()['ready'] is True


@pytest.mark.parametrize('change', ['case', 'calculation', 'evidence_price',
                                     'evidence_model', 'ledger_price', 'stopped'])
def test_identity_or_pricing_mismatch_refuses_without_mutation(tmp_path, change):
    original = ledger(tmp_path)
    observed = evidence()
    kwargs = {}
    if change == 'case':
        kwargs['case_id'] = 'another_case'
    elif change == 'calculation':
        kwargs['calculation_id'] = 'wrong'
    elif change == 'evidence_price':
        observed['input_usd_per_mtok'] += 1
    elif change == 'evidence_model':
        observed['model_id'] = 'another_model'
    elif change == 'ledger_price':
        with sqlite3.connect(original.path) as db:
            db.execute("UPDATE allowance SET price_id='wrong'")
    else:
        with sqlite3.connect(original.path) as db:
            db.execute("UPDATE allowance SET stopped=1,reason='previous_failure'")
    before = CaseBudget.status_snapshot(original.path)
    with pytest.raises(BudgetStop):
        extend(original.path, observed=observed, **kwargs)
    assert CaseBudget.status_snapshot(original.path) == before
    with sqlite3.connect(original.path) as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='validity_audit'").fetchone()


def test_existing_reservation_is_never_extended(tmp_path):
    original = ledger(tmp_path)
    with sqlite3.connect(original.path) as db:
        db.execute('''INSERT INTO stages(stage,job,payload_sha,input_upper,output_max,
            reserve_micro,risk_micro,state) VALUES(?,?,?,?,?,?,?,?)''',
            ('extraction', 'job_' + 'a' * 32, 'digest', 1000, 16000, 405000, 5400000,
             'reserved'))
    before = CaseBudget.status_snapshot(original.path)
    with pytest.raises(BudgetStop, match='unresolved'):
        extend(original.path)
    assert CaseBudget.status_snapshot(original.path) == before


def test_resolved_extraction_is_preserved_and_corrupt_history_refused(tmp_path):
    original = ledger(tmp_path)
    usage = {'input_tokens': 100, 'output_tokens': 10,
             'cache_read_input_tokens': 0, 'cache_creation_input_tokens': 0}
    with sqlite3.connect(original.path) as db:
        db.execute('''INSERT INTO stages(stage,job,payload_sha,input_upper,output_max,
            reserve_micro,risk_micro,state,input_actual,output_actual,actual_micro,usage_json)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?)''',
            ('extraction', 'job_' + 'a' * 32, 'b' * 64, 1000, 16000,
             cost(1000, 16000), cost(MODEL_MAX_INPUT, 16000), 'succeeded',
             100, 10, cost(100, 10), json.dumps(usage)))
    before = CaseBudget.status_snapshot(original.path)['stages']
    assert extend(original.path)['outcome'] == 'extended'
    assert CaseBudget.status_snapshot(original.path)['stages'] == before
    # A subsequent mismatch in the recorded reserve fails even with a valid status flag.
    with sqlite3.connect(original.path) as db:
        db.execute("UPDATE stages SET reserve_micro=1 WHERE stage='extraction'")
    with pytest.raises(BudgetStop, match='unverified stage accounting'):
        extend(original.path)


def test_concurrent_same_operation_is_serial_and_idempotent(tmp_path):
    original = ledger(tmp_path)
    observed = evidence()
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(extend, original.path, observed=observed) for _ in range(2)]
        outcomes = {future.result()['outcome'] for future in futures}
    assert outcomes == {'extended', 'already_applied'}
    assert len(audit(original.path)) == 1


def test_identical_repeat_has_one_audit_and_changed_evidence_is_refused(tmp_path):
    original = ledger(tmp_path)
    observed = evidence()
    first = extend(original.path, observed=observed)
    repeated = extend(original.path, observed=observed)
    assert first['operation_id'] == repeated['operation_id']
    assert repeated['outcome'] == 'already_applied'
    assert len(audit(original.path)) == 1
    other = dict(observed)
    other['verified_at_utc'] = (datetime.fromisoformat(observed['verified_at_utc'])
                                - timedelta(seconds=1)).isoformat()
    with pytest.raises(BudgetStop, match='matching audit'):
        extend(original.path, observed=other)


def test_failure_mid_transaction_rolls_back_update_and_audit(tmp_path):
    original = ledger(tmp_path)
    before = CaseBudget.status_snapshot(original.path)
    with sqlite3.connect(original.path) as db:
        db.execute('''CREATE TRIGGER simulate_crash BEFORE UPDATE OF valid_until ON allowance
            BEGIN SELECT RAISE(ABORT, 'simulated crash'); END''')
    with pytest.raises(sqlite3.DatabaseError, match='simulated crash'):
        extend(original.path)
    assert CaseBudget.status_snapshot(original.path) == before
    with sqlite3.connect(original.path) as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='validity_audit'").fetchone()
