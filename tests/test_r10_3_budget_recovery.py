"""Synthetic, offline incident rehearsal; never opens the production databases."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
import json
import sqlite3

import pytest

from server_boundary.durable_store import SQLiteBJobStore
from server_boundary.first_case_budget import (
    BudgetStop, CALCULATION_ID, CaseBudget, INPUT_MICRO, MODEL,
    MODEL_MAX_INPUT, OUTPUT_MICRO, PRICE_ID, PRICING_SOURCE,
    PROTECTED_CASE_ID, WORKSPACE_ID, case_correlation, cost,
)
from server_boundary.first_case_recovery import (
    FAILED_ATTEMPT, FAILED_DEBIT_MICRO, FAILED_JOB,
    SCHEMA, _read_a_verification_keys, recover_budget, sign_authorization,
)
from server_boundary.security import calculate_result_checksum

pytestmark = pytest.mark.fast
KEY = b'synthetic-recovery-key-material-only!'  # No production credential.
NEW_JOB = 'job_' + 'b' * 32
RELEASE = 'a' * 40
PROMPT = 'sha256:' + 'b' * 64
PROFILE = 'sha256:' + 'c' * 64
AUTH_HASH = 'sha256:' + 'e' * 64


def evidence():
    return {
        'model_id': MODEL, 'max_input_tokens': MODEL_MAX_INPUT,
        'max_output_tokens': 128_000, 'input_usd_per_mtok': INPUT_MICRO,
        'output_usd_per_mtok': OUTPUT_MICRO, 'price_id': PRICE_ID,
        'calculation_id': CALCULATION_ID, 'workspace_id': WORKSPACE_ID,
        'models_api_verified': True, 'pricing_source': PRICING_SOURCE,
        'verified_at_utc': datetime.now(timezone.utc).isoformat(),
    }


def fixture(tmp_path):
    previous = (date.today() - timedelta(days=1)).isoformat()
    target = (date.today() + timedelta(days=1)).isoformat()
    ledger = CaseBudget.initialize(tmp_path / 'ledger.sqlite3', PROTECTED_CASE_ID,
                                   valid_until=date.today().isoformat())
    with sqlite3.connect(ledger.path) as db:
        db.execute('UPDATE allowance SET stopped=1, reason=?, valid_until=?',
                   ('unaccepted_or_ambiguous_result', previous))
        db.execute('''INSERT INTO stages VALUES (?,?,?,?,?,?,?,?,?,?,?,?)''',
                   ('extraction', FAILED_JOB, 'a' * 64, 102_088, 16_000,
                    cost(102_088, 16_000), cost(MODEL_MAX_INPUT, 16_000),
                    'accounted', 18_085, 5_289, FAILED_DEBIT_MICRO,
                    json.dumps({'input_tokens': 18_085, 'output_tokens': 5_289,
                                'cache_read_input_tokens': 0,
                                'cache_creation_input_tokens': 0})))
        db.execute('CREATE TABLE validity_audit (operation_id TEXT PRIMARY KEY)')
        db.execute('INSERT INTO validity_audit VALUES (?)', ('original-audit',))
    jobs_path = tmp_path / 'jobs.sqlite3'
    SQLiteBJobStore(jobs_path).initialize()
    payload = {
        'job_id': FAILED_JOB, 'correlation_id': case_correlation(PROTECTED_CASE_ID),
        'request_checksum': 'sha256:' + 'a' * 64,
        'status': 'failed', 'attempt_status': 'invalid_output',
        'output_schema_id': 'agro.extraction/v2.0',
        'error_category': 'structural_validation',
        'validated_structured_output': None,
        'validation': {'structural': 'failed'},
        'provenance': {'attempt_number': 1, 'provider': 'anthropic', 'model': MODEL,
                       'usage': {'input_tokens': 18_085, 'output_tokens': 5_289}},
    }
    payload['result_checksum'] = calculate_result_checksum(payload)
    with sqlite3.connect(jobs_path) as db:
        db.execute('''INSERT INTO jobs (job_id,idempotency_key,request_checksum,stage,
            state,attempt_reference,result_checksum,signed_result,created_at,updated_at,
            expires_at,execution_owner,failure_category)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)''',
            (FAILED_JOB, 'idem-old', 'sha256:' + 'a' * 64, 'extraction', 'failed',
             FAILED_ATTEMPT, payload['result_checksum'],
             json.dumps({'payload': payload}).encode(), 't', 't', 't', None,
             'structural_validation'))
        db.execute('INSERT INTO attempts VALUES (?,?,?,?,?,?)',
                   (FAILED_ATTEMPT, FAILED_JOB, 'failed', 't', 't', payload['result_checksum']))
    material = {
        'schema': SCHEMA, 'authorization_id': 'recovery_' + 'c' * 32,
        'authorized_by': 'owner', 'authorized_at_utc': datetime.now(timezone.utc).isoformat(),
        'owner_approval_sha256': 'sha256:' + 'd' * 64,
        'case_id': PROTECTED_CASE_ID, 'intake_case_id': '2026-10-20_001',
        'correlation_id': case_correlation(PROTECTED_CASE_ID),
        'failed_job_id': FAILED_JOB, 'failed_result_checksum': payload['result_checksum'],
        'new_job_id': NEW_JOB, 'calculation_id': CALCULATION_ID,
        'application_release': RELEASE, 'extraction_prompt_hash': PROMPT,
        'extraction_profile_sha256': PROFILE,
        'a_authorization_sha256': AUTH_HASH,
        'expected_valid_until': previous, 'valid_until': target,
        'key_id': 'a-owner-test-fixture',
    }
    return ledger.path, jobs_path, material


def run(paths, material, **changes):
    signed = sign_authorization({**material, **changes}, KEY)
    observed = evidence()
    observed['verified_at_utc'] = material['authorized_at_utc']
    return recover_budget(*paths, signed, {'a-owner-test-fixture': KEY}, observed)


def test_success_idempotent_restart_and_old_history(tmp_path):
    ledger, jobs, material = fixture(tmp_path)
    inode = ledger.stat().st_ino
    old = CaseBudget.status_snapshot(ledger)['stages']
    first = run((ledger, jobs), material)
    assert first['outcome'] == 'authorized'
    assert first['spent_micro'] == 222_650
    assert run((ledger, jobs), material)['outcome'] == 'already_applied'
    assert ledger.stat().st_ino == inode
    snapshot = CaseBudget.status_snapshot(ledger)
    assert snapshot['stages'] == old
    assert snapshot['allowance']['limit_micro'] == 10_000_000
    assert snapshot['allowance']['stopped'] == 0
    assert CaseBudget(ledger).readiness()['ready'] is True
    with sqlite3.connect(ledger) as db:
        assert db.execute('SELECT COUNT(*) FROM recovery_audit').fetchone()[0] == 1
        assert db.execute('SELECT operation_id FROM validity_audit').fetchone()[0] == 'original-audit'


@pytest.mark.parametrize('change', [
    {'case_id': 'other'}, {'correlation_id': 'corr_' + 'a' * 32},
    {'failed_job_id': 'job_' + 'd' * 32}, {'new_job_id': FAILED_JOB},
    {'calculation_id': 'other'},
])
def test_wrong_identity_never_changes_ledger(tmp_path, change):
    ledger, jobs, material = fixture(tmp_path)
    before = CaseBudget.status_snapshot(ledger)
    with pytest.raises(BudgetStop):
        run((ledger, jobs), material, **change)
    assert CaseBudget.status_snapshot(ledger) == before


@pytest.mark.parametrize('state', ['ambiguous', 'succeeded', 'running'])
def test_unresolved_or_accepted_job_refused(tmp_path, state):
    ledger, jobs, material = fixture(tmp_path)
    with sqlite3.connect(jobs) as db:
        db.execute('UPDATE jobs SET state=? WHERE job_id=?', (state, FAILED_JOB))
    with pytest.raises(BudgetStop):
        run((ledger, jobs), material)
    assert CaseBudget.status_snapshot(ledger)['allowance']['stopped'] == 1


def test_existing_accepted_extraction_refused(tmp_path):
    ledger, jobs, material = fixture(tmp_path)
    with sqlite3.connect(jobs) as db:
        db.execute('''INSERT INTO jobs (job_id,idempotency_key,request_checksum,stage,
            state,signed_result,created_at,updated_at,expires_at)
            VALUES (?,?,?,?,?,?,?,?,?)''',
            ('job_' + 'e' * 32, 'idem-other', 'sha256:' + 'e' * 64,
             'extraction', 'succeeded', json.dumps({'payload': {
                 'correlation_id': material['correlation_id']}}).encode(), 't', 't', 't'))
    with pytest.raises(BudgetStop):
        run((ledger, jobs), material)


def test_concurrent_recovery_one_audit(tmp_path):
    ledger, jobs, material = fixture(tmp_path)
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = [future.result()['outcome'] for future in
                    [pool.submit(run, (ledger, jobs), material) for _ in range(2)]]
    assert set(outcomes) == {'authorized', 'already_applied'}
    with sqlite3.connect(ledger) as db:
        assert db.execute('SELECT COUNT(*) FROM recovery_audit').fetchone()[0] == 1


def test_crash_before_commit_rolls_back_every_change(tmp_path):
    ledger, jobs, material = fixture(tmp_path)
    before = CaseBudget.status_snapshot(ledger)
    signed = sign_authorization(material, KEY)
    def crash(_phase):
        raise RuntimeError('synthetic crash')
    with pytest.raises(RuntimeError, match='synthetic crash'):
        recover_budget(ledger, jobs, signed, {'a-owner-test-fixture': KEY},
                       evidence(), fault_hook=crash)
    assert CaseBudget.status_snapshot(ledger) == before
    assert run((ledger, jobs), material)['outcome'] == 'authorized'


def test_expired_pricing_evidence_and_insufficient_budget(tmp_path):
    ledger, jobs, material = fixture(tmp_path)
    signed = sign_authorization(material, KEY)
    stale = evidence()
    stale['verified_at_utc'] = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    with pytest.raises(BudgetStop):
        recover_budget(ledger, jobs, signed, {'a-owner-test-fixture': KEY}, stale)
    with sqlite3.connect(ledger) as db:
        db.execute('UPDATE allowance SET limit_micro=1000000')
    with pytest.raises(BudgetStop):
        run((ledger, jobs), material)


def test_new_job_replay_fails_before_sdk_and_old_job_never_reopens(tmp_path):
    from types import SimpleNamespace
    from server_boundary.first_case_budget import BudgetClient
    ledger_path, jobs, material = fixture(tmp_path)
    run((ledger_path, jobs), material)
    ledger = CaseBudget(ledger_path)
    recovered = SimpleNamespace(stage=SimpleNamespace(value='extraction'),
        correlation_id=material['correlation_id'], job_id=NEW_JOB, attempt_number=1,
        prompt_hash=PROMPT, route=SimpleNamespace(release=RELEASE,
            execution_profile_sha256=PROFILE))
    payload = {'model': MODEL, 'system': 'synthetic test',
        'messages': [{'role': 'user', 'content': [
            {'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/jpeg', 'data': '/9j/2Q=='}}]}],
        'max_tokens': 16_000, 'thinking': {'type': 'adaptive'},
        'output_config': {'effort': 'low'}}
    ledger.claim(recovered, payload)
    assert CaseBudget.status_snapshot(ledger_path)['recovery_stages'][0]['state'] == 'reserved'
    class NoNetworkSDK:
        def __init__(self):
            self.messages = self
            self.calls = 0
        def create(self, **_payload):
            self.calls += 1
            raise AssertionError('duplicate must not reach SDK')
    sdk = NoNetworkSDK()
    with pytest.raises(BudgetStop):
        BudgetClient(sdk, CaseBudget(ledger_path), recovered).messages.create(**payload)
    assert sdk.calls == 0
    assert CaseBudget.status_snapshot(ledger_path)['stages'][0]['job'] == FAILED_JOB


def test_recovered_extraction_then_reasoning_charges_both_extractions(tmp_path):
    from types import SimpleNamespace
    from server_boundary.first_case_budget import BudgetClient
    ledger_path, jobs, material = fixture(tmp_path)
    run((ledger_path, jobs), material)
    ledger = CaseBudget(ledger_path)

    class SyntheticSDK:
        messages = None
        calls = 0

        def __init__(self):
            self.messages = self

        def with_options(self, **_kwargs):
            return self

        def create(self, **_kwargs):
            self.calls += 1
            return SimpleNamespace(model=MODEL, stop_reason='end_turn', usage=SimpleNamespace(
                input_tokens=1000, output_tokens=100,
                cache_read_input_tokens=0, cache_creation_input_tokens=0))

    def job(stage, suffix):
        return SimpleNamespace(stage=SimpleNamespace(value=stage),
            correlation_id=material['correlation_id'], job_id='job_' + suffix * 32,
            attempt_number=1, prompt_hash=PROMPT,
            route=SimpleNamespace(release=RELEASE, execution_profile_sha256=PROFILE))

    def payload(stage):
        content = [{'type': 'text', 'text': 'synthetic offline'}]
        if stage == 'extraction':
            content.append({'type': 'image', 'source': {
                'type': 'base64', 'media_type': 'image/jpeg', 'data': '/9j/2Q=='}})
        return {'model': MODEL, 'system': 'synthetic offline',
            'messages': [{'role': 'user', 'content': content}],
            'max_tokens': 16_000 if stage == 'extraction' else 48_000,
            'thinking': {'type': 'adaptive'},
            'output_config': {'effort': 'low' if stage == 'extraction' else 'high'}}

    extraction = job('extraction', 'b')
    sdk = SyntheticSDK()
    BudgetClient(sdk, ledger, extraction).messages.create(**payload('extraction'))
    ledger.finish(extraction, True)
    ledger = CaseBudget(ledger_path)  # Process restart between stages.
    reasoning = job('reasoning', 'f')
    BudgetClient(sdk, ledger, reasoning).messages.create(**payload('reasoning'))
    ledger.finish(reasoning, True)
    snapshot = CaseBudget.status_snapshot(ledger_path)
    assert sdk.calls == 2
    assert snapshot['stages'][0]['actual_micro'] == FAILED_DEBIT_MICRO
    assert snapshot['recovery_stages'][0]['state'] == 'succeeded'
    assert snapshot['stages'][1]['state'] == 'succeeded'
    assert sum(row['actual_micro'] for row in
               snapshot['stages'] + snapshot['recovery_stages']) == FAILED_DEBIT_MICRO + 7_500 * 2
    assert len(snapshot['recovery_audit']) == 1


def test_expired_recovery_target_refused(tmp_path):
    ledger, jobs, material = fixture(tmp_path)
    with pytest.raises(BudgetStop, match='validity'):
        run((ledger, jobs), material,
            valid_until=(date.today() - timedelta(days=1)).isoformat())
    assert CaseBudget.status_snapshot(ledger)['allowance']['stopped'] == 1


def test_failed_signature_or_missing_owner_approval_refused(tmp_path):
    ledger, jobs, material = fixture(tmp_path)
    signed = sign_authorization(material, KEY)
    signed['new_job_id'] = 'job_' + 'e' * 32
    with pytest.raises(BudgetStop, match='signature'):
        recover_budget(ledger, jobs, signed, {'a-owner-test-fixture': KEY}, evidence())
    with pytest.raises(BudgetStop, match='identity'):
        run((ledger, jobs), material, owner_approval_sha256='missing')


def test_operator_keyring_read_is_private_and_never_uses_values_in_errors(tmp_path):
    source = tmp_path / 'hmac.env'
    source.write_text("AGROPIPE_A_HMAC_KEYS='" + json.dumps({
        'a-owner-test-fixture': KEY.hex()}) + "'\n", encoding='utf-8')
    source.chmod(0o600)
    assert _read_a_verification_keys(source) == {'a-owner-test-fixture': KEY}
    source.chmod(0o644)
    with pytest.raises(BudgetStop, match='unsafe'):
        _read_a_verification_keys(source)


def test_missing_recovery_audit_fails_closed_before_dispatch(tmp_path):
    ledger_path, jobs, material = fixture(tmp_path)
    run((ledger_path, jobs), material)
    with sqlite3.connect(ledger_path) as db:
        db.execute('DELETE FROM recovery_audit')
    with pytest.raises(BudgetStop, match='audit'):
        CaseBudget(ledger_path).readiness()
