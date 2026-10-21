"""Offline continuation checks; every case and remote result is synthetic."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import first_case_continuation as continuation
import first_case_binding
import owner_test_e2e as e2e
import owner_workflow
import owner_workflow_state as workflow
from intake_case_builder import build_intake_case, solid_jpeg
from server_boundary.first_case_budget import PROTECTED_CASE_ID, case_correlation
from server_boundary.store import AJobStore
from test_owner_test_e2e import _configuration, _trust, RELEASE, OPERATOR, OWNER

pytestmark = pytest.mark.fast
OLD = continuation.FAILED_JOB


def blocked_case(tmp_path):
    case = tmp_path / 'cases' / continuation.ACTUAL_CASE
    case.mkdir(parents=True)
    workflow.initialize(case, policy_version='owner-bound-test-auto/v1.0', release=RELEASE)
    workflow.record_event(case, event_id='old-job', event='extraction_job_created',
                          occurred_at='2026-10-21T00:00:00+00:00', details={'job_id': OLD})
    workflow.set_blocked(case, category='OwnerTestE2EError', detail='structural_validation')
    return case


def transition(case, *, new='job_' + 'b' * 32):
    return workflow.authorize_continuation(
        case, old_job_id=OLD, new_job_id=new,
        authorization_sha256='sha256:' + 'a' * 64,
        decision_sha256='b' * 64)


def test_blocked_to_authorized_is_durable_and_idempotent(tmp_path):
    case = blocked_case(tmp_path)
    original = (case / workflow.FILENAME).read_bytes()
    changed = transition(case)
    assert changed['status'] == 'RUNNING'
    assert changed['continuation']['old_job_id'] == OLD
    assert changed['provider_jobs']['extraction'] == OLD
    assert transition(case) == changed
    assert workflow.load(case) == changed
    assert original != (case / workflow.FILENAME).read_bytes()


def test_duplicate_wrong_case_job_and_concurrent_continuation_fail_closed(tmp_path):
    case = blocked_case(tmp_path)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [future.result() for future in
                   [pool.submit(transition, case) for _ in range(2)]]
    assert results[0] == results[1]
    with pytest.raises(ValueError, match='another'):
        transition(case, new='job_' + 'c' * 32)
    other = blocked_case(tmp_path / 'other')
    with pytest.raises(ValueError, match='old extraction'):
        workflow.authorize_continuation(
            other, old_job_id='job_' + 'd' * 32, new_job_id='job_' + 'e' * 32,
            authorization_sha256='sha256:' + 'a' * 64, decision_sha256='b' * 64)


def test_unverified_blocked_state_cannot_be_cleared(tmp_path):
    case = blocked_case(tmp_path)
    workflow.set_notification(case, {'state': 'AMBIGUOUS'})
    with pytest.raises(ValueError, match='resolved terminal'):
        transition(case)


def test_recovery_readiness_matches_every_signed_identity():
    decision = {'application_release': RELEASE,
                'extraction_prompt_hash': 'sha256:' + 'a' * 64,
                'extraction_profile_sha256': 'sha256:' + 'b' * 64}
    record = {'new_job_id': 'job_' + 'b' * 32, 'decision_sha256': 'c' * 64,
              'new_authorization': {'authorization_sha256': 'sha256:' + 'd' * 64},
              'budget_decision': decision}
    recovery = {'new_job_id': record['new_job_id'], 'failed_job_id': OLD,
                'authorization_sha256': record['decision_sha256'],
                'a_authorization_sha256': record['new_authorization']['authorization_sha256'],
                **decision}
    readiness = {'first_case_budget': {'recovery': recovery}}
    continuation.verify_recovery_readiness(record, readiness)
    for field in recovery:
        modified = dict(recovery)
        modified[field] = 'wrong'
        with pytest.raises(continuation.ContinuationStop):
            continuation.verify_recovery_readiness(
                record, {'first_case_budget': {'recovery': modified}})


def test_old_failure_requires_terminal_result_and_no_accepted_extraction(tmp_path, monkeypatch):
    case = blocked_case(tmp_path)
    (case / e2e.AUTHORIZATION_FILENAME).write_text(
        '{"execution_profile":"owner-test-anthropic"}', encoding='utf-8')
    usage = SimpleNamespace(input_tokens=18_085, output_tokens=5_289)
    result = SimpleNamespace(status=continuation.RemoteJobStatus.FAILED,
        job_id=OLD, result_checksum=continuation.OLD_RESULT_CHECKSUM,
        error_category='structural_validation',
        validation=SimpleNamespace(structural='failed'),
        validated_structured_output=None,
        provenance=SimpleNamespace(usage=usage))
    job = SimpleNamespace(correlation_id=case_correlation(PROTECTED_CASE_ID),
                          attempt_number=1)

    class Store:
        def __init__(self, _case):
            pass
        def load_remote_job(self, _job):
            return job
        def accepted_result(self, _job):
            return result
        def status(self, _job):
            return continuation.RemoteJobStatus.FAILED

    monkeypatch.setattr(continuation, 'AJobStore', Store)
    monkeypatch.setattr(e2e, '_validate_authorization', lambda *_args, **_kwargs:
                        {'authorization_sha256': 'sha256:' + 'a' * 64})
    monkeypatch.setattr(continuation, 'verify_result_integrity', lambda *_: None)
    assert continuation._old_evidence(case, SimpleNamespace())[-1] is result
    result.validation.structural = 'passed'
    with pytest.raises(continuation.ContinuationStop):
        continuation._old_evidence(case, SimpleNamespace())
    result.validation.structural = 'failed'
    (case / 'extraction.json').write_text('{}', encoding='utf-8')
    with pytest.raises(continuation.ContinuationStop):
        continuation._old_evidence(case, SimpleNamespace())


def test_prepare_sidecar_is_one_time_and_contains_same_b_decision(tmp_path, monkeypatch):
    case = build_intake_case(
        tmp_path / 'cases', continuation.ACTUAL_CASE,
        photos=[('field.jpg', solid_jpeg((32, 32), (20, 80, 40)))],
        files={'intake.md': f'max_user_id: {OWNER}\nкультура: пшеница\n'},
        user_id=str(OWNER),
    )
    config_path, hmac_file = _configuration(tmp_path, provider='anthropic', model='claude-opus-5')
    _trust(monkeypatch, case.parent)
    monkeypatch.setenv('AGROPIPE_OWNER_WORKFLOW_ENABLED', '0')
    monkeypatch.setenv('AGROPIPE_R10_CASE_ID', PROTECTED_CASE_ID)
    monkeypatch.setattr(first_case_binding, 'require_bound_case',
                        lambda directory, identity: {'intake_case_id': directory.name,
                                                      'authorized_case_id': identity})
    monkeypatch.setattr(e2e, '_assert_trusted_case', lambda *_: {})
    (case / e2e.AUTHORIZATION_FILENAME).write_text('{"old":true}', encoding='utf-8')
    AJobStore(case).case_operation_identity()
    workflow.initialize(case, policy_version='owner-bound-test-auto/v1.0', release=RELEASE)
    workflow.record_event(case, event_id='old-job', event='extraction_job_created',
                          occurred_at='2026-10-21T00:00:00+00:00', details={'job_id': OLD})
    workflow.set_blocked(case, category='OwnerTestE2EError', detail='structural_validation')
    old_auth = {'authorization_sha256': 'sha256:' + 'f' * 64}
    monkeypatch.setattr(continuation, '_old_evidence', lambda directory, signing,
        **_: (old_auth, __import__('state_atomicity').sha256_file(
            directory / e2e.AUTHORIZATION_FILENAME), SimpleNamespace()))
    approval = continuation.OWNER_APPROVAL_SHA256
    previous = (date.today() - timedelta(days=1)).isoformat()
    target = (date.today() + timedelta(days=1)).isoformat()
    record = continuation.prepare(case.name, OPERATOR,
        owner_approval_sha256=approval, expected_valid_until=previous,
        valid_until=target, config_path=config_path)
    assert record['old_job_id'] == OLD
    assert record['new_job_id'] != OLD
    assert record['budget_decision']['new_job_id'] == record['new_job_id']
    assert record['budget_decision']['correlation_id'] == case_correlation(PROTECTED_CASE_ID)
    assert record['budget_decision']['a_authorization_sha256'] == (
        record['new_authorization']['authorization_sha256'])
    assert not AJobStore(case).job_dir(record['new_job_id']).exists()
    assert continuation.prepare(case.name, OPERATOR, owner_approval_sha256=approval,
        expected_valid_until=previous, valid_until=target, config_path=config_path) == record
    with pytest.raises(continuation.ContinuationStop):
        continuation.prepare(case.name, OPERATOR,
            owner_approval_sha256='sha256:' + 'e' * 64,
            expected_valid_until=previous, valid_until=target, config_path=config_path)
    assert json.loads((case / continuation.FILENAME).read_text()) == record
