"""Explicit, one-time A-side continuation of the terminal first-case failure.

Preparation never dispatches a job. Execution is a separate operator action
and is not reachable from the automatic owner workflow.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
from pathlib import Path
import uuid

from llm_execution.contracts import StageName
from server_boundary.bundle import OutboundBundleStore, verify_clearance
from server_boundary.contracts import RemoteJobStatus
from server_boundary.first_case_budget import (
    CALCULATION_ID, PROTECTED_CASE_ID, case_correlation,
)
from server_boundary.first_case_recovery import (
    FAILED_JOB, FAILED_DEBIT_MICRO, SCHEMA as B_RECOVERY_SCHEMA,
    sign_authorization as sign_b_recovery,
)
from server_boundary.routes import RouteStore
from server_boundary.security import canonical_json_bytes, verify_result_integrity
from server_boundary.store import AJobStore
from state_atomicity import AtomicWriteConflict, atomic_write_json, bounded_file_lock, sha256_file

import owner_test_e2e as e2e
import owner_workflow_state


SCHEMA = 'agro.first-case-continuation/v1.0'
FILENAME = 'first_case_continuation.json'
ACTUAL_CASE = '2026-10-20_001'
OLD_RESULT_CHECKSUM = 'sha256:3fec5a1f8878b76f92d01911bc73b8e71538b08af3569907267820e5b3dda7c6'
EXPECTED_EXTRACTION_PROFILE_SHA256 = 'sha256:b287226b183311500678e9fd997ef9a911fbdd5006ad7b2c5e380313d14eb026'
OWNER_DECISION = {
    'decision': 'one-additional-paid-extraction',
    'intake_case_id': ACTUAL_CASE,
    'authorized_case_id': PROTECTED_CASE_ID,
    'correlation_id': case_correlation(PROTECTED_CASE_ID),
    'failed_job_id': FAILED_JOB,
    'historical_debit_micro_usd': FAILED_DEBIT_MICRO,
    'allowance_micro_usd': 10_000_000,
    'new_allowance_authorized': False,
}


class ContinuationStop(RuntimeError):
    pass


def _hash(value):
    return 'sha256:' + hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _signature(value, secret):
    return 'hmac-sha256:' + hmac.new(secret, canonical_json_bytes(value), hashlib.sha256).hexdigest()


OWNER_APPROVAL_SHA256 = _hash(OWNER_DECISION)


def _route_config(config_path, route_id=None, expected_route_sha256=None):
    """Select an installed route for preparation without activating or binding it."""
    if (route_id is None) != (expected_route_sha256 is None):
        raise ContinuationStop('explicit route requires its reviewed SHA256')
    config = e2e.load_route_config(config_path, route_id=route_id)
    if route_id is not None:
        route = config.route
        if (not isinstance(expected_route_sha256, str)
                or not e2e.SHA_RE.fullmatch(expected_route_sha256)
                or route.route_id != route_id or route.sha256 != expected_route_sha256
                or route.release != config.expected_release or not route.enabled
                or route.for_stage(StageName.EXTRACTION).execution_profile_sha256
                != EXPECTED_EXTRACTION_PROFILE_SHA256
                or any(e2e._generation(config, stage) != route.for_stage(stage).generation
                       for stage in StageName)):
            raise ContinuationStop('inactive route differs from reviewed release or profile')
    return config


def _old_evidence(case_dir, signing, *, allow_running=False):
    old_auth_path = case_dir / e2e.AUTHORIZATION_FILENAME
    old_record = e2e._load_json(old_auth_path)
    old_auth = e2e._validate_authorization(
        case_dir, old_record, signing,
        execution_profile=old_record['execution_profile'],
        allow_expired=True,
    )
    store = AJobStore(case_dir)
    old_job = store.load_remote_job(FAILED_JOB)
    old_result = store.accepted_result(FAILED_JOB)
    state = owner_workflow_state.load(case_dir)
    allowed_status = {'BLOCKED', 'RUNNING', 'APPROVAL_REQUIRED'} if allow_running else {'BLOCKED'}
    referenced_old_job = ((state.get('continuation') or {}).get('old_job_id')
                          if state is not None and allow_running and state.get('continuation')
                          else (state.get('provider_jobs') or {}).get('extraction') if state is not None else None)
    accepted_recovery = False
    if allow_running and state is not None and state.get('continuation'):
        candidate = state['continuation']['new_job_id']
        if store.job_dir(candidate).is_dir():
            accepted_recovery = (store.status(candidate) == RemoteJobStatus.SUCCEEDED
                                 and store.accepted_result(candidate) is not None)
    if (state is None or state.get('status') not in allowed_status
            or state.get('ambiguity') is True
            or referenced_old_job != FAILED_JOB
            or (state.get('publication') is not None and state.get('status') != 'APPROVAL_REQUIRED')
            or store.status(FAILED_JOB) != RemoteJobStatus.FAILED
            or old_job.correlation_id != case_correlation(PROTECTED_CASE_ID)
            or old_job.attempt_number != 1
            or old_result is None or old_result.status != RemoteJobStatus.FAILED
            or old_result.job_id != FAILED_JOB
            or old_result.result_checksum != OLD_RESULT_CHECKSUM
            or old_result.error_category != 'structural_validation'
            or old_result.validation.structural != 'failed'
            or old_result.validated_structured_output is not None
            or old_result.provenance.usage is None
            or old_result.provenance.usage.input_tokens != 18_085
            or old_result.provenance.usage.output_tokens != 5_289
            or ((case_dir / 'extraction.json').exists() and not accepted_recovery)):
        raise ContinuationStop('old extraction is not a terminal, unaccepted structural failure')
    verify_result_integrity(old_result)
    return old_auth, sha256_file(old_auth_path), old_result


def _verify_record(case_dir, record, signing, config, *, allow_running=False):
    if not isinstance(record, dict) or record.get('schema') != SCHEMA or set(record) != {
        'schema', 'case_id', 'authorized_case_id', 'correlation_id', 'old_job_id',
        'old_authorization_file_sha256', 'old_result_checksum', 'new_job_id',
        'request_created_at',
        'new_authorization', 'budget_decision', 'decision_sha256',
        'owner_approval_sha256', 'signature',
    }:
        raise ContinuationStop('continuation schema differs from reviewed contract')
    material = {k: v for k, v in record.items() if k != 'signature'}
    if (not isinstance(record['signature'], str)
            or not hmac.compare_digest(record['signature'], _signature(material, signing.secret))):
        raise ContinuationStop('continuation signature invalid')
    if (record['case_id'] != ACTUAL_CASE
            or record['authorized_case_id'] != PROTECTED_CASE_ID
            or record['correlation_id'] != case_correlation(PROTECTED_CASE_ID)
            or record['old_job_id'] != FAILED_JOB
            or record['old_result_checksum'] != OLD_RESULT_CHECKSUM):
        raise ContinuationStop('continuation case or old-job identity mismatch')
    from first_case_binding import require_bound_case
    require_bound_case(case_dir, PROTECTED_CASE_ID)
    old_auth, old_file_sha, _ = _old_evidence(case_dir, signing, allow_running=allow_running)
    if record['old_authorization_file_sha256'] != old_file_sha:
        raise ContinuationStop('original authorization changed')
    new_auth = e2e._validate_authorization(
        case_dir, record['new_authorization'], signing,
        execution_profile=config.execution_profile,
    )
    decision = record['budget_decision']
    from server_boundary.first_case_recovery import _verify_authorization
    decision_material, decision_hash = _verify_authorization(
        decision, {signing.key_id: signing.secret})
    if (record['decision_sha256'] != decision_hash
            or decision_material['owner_approval_sha256'] != record['owner_approval_sha256']
            or decision_material['failed_result_checksum'] != OLD_RESULT_CHECKSUM
            or decision_material['new_job_id'] != record['new_job_id']
            or decision_material['application_release'] != new_auth['application_release']
            or decision_material['extraction_prompt_hash'] != new_auth['prompt_hash']
            or decision_material['extraction_profile_sha256']
            != config.route.for_stage(StageName.EXTRACTION).execution_profile_sha256
            or decision_material['a_authorization_sha256'] != new_auth['authorization_sha256']
            or new_auth['application_release'] != config.expected_release
            or new_auth['route'] != config.route.model_dump(mode='json')):
        raise ContinuationStop('A/B recovery authorization mismatch')
    try:
        created_at = datetime.fromisoformat(record['request_created_at'])
    except (TypeError, ValueError) as exc:
        raise ContinuationStop('continuation request time invalid') from exc
    if created_at.tzinfo is None:
        raise ContinuationStop('continuation request time must be timezone-aware')
    request = e2e._request(config, StageName.EXTRACTION, case_dir,
                           created_at=created_at)
    if (request.case_revision != new_auth['case_revision']
            or request.input_manifest_hash != new_auth['input_manifest_hash']
            or request.prompt_hash != new_auth['prompt_hash']
            or e2e._client(signing).preview_job_id(
                request, case_dir, new_auth['outbound_bundle_sha256']) != record['new_job_id']
            or record['new_job_id'] == FAILED_JOB):
        raise ContinuationStop('new deterministic extraction identity changed')
    if old_auth is not None and old_auth['authorization_sha256'] == new_auth['authorization_sha256']:
        raise ContinuationStop('new authorization reused original identity')
    return record


def prepare(case_id: str, operator: str, *, owner_approval_sha256: str,
            expected_valid_until: str, valid_until: str,
            config_path: Path | str = e2e.DEFAULT_CONFIG,
            route_id: str | None = None, expected_route_sha256: str | None = None):
    if case_id != ACTUAL_CASE or owner_approval_sha256 != OWNER_APPROVAL_SHA256:
        raise ContinuationStop('case or explicit approval evidence invalid')
    import owner_workflow
    if owner_workflow.load_policy().enabled:
        raise ContinuationStop('automatic owner workflow must remain paused')
    case_dir = e2e._case_dir(case_id)
    with bounded_file_lock(case_dir / '.first_case_continuation.lock', timeout_seconds=30):
        return _prepare_locked(case_id, operator,
            owner_approval_sha256=owner_approval_sha256,
            expected_valid_until=expected_valid_until, valid_until=valid_until,
            config_path=config_path, route_id=route_id,
            expected_route_sha256=expected_route_sha256)


def _prepare_locked(case_id: str, operator: str, *, owner_approval_sha256: str,
                    expected_valid_until: str, valid_until: str,
                    config_path: Path | str,
                    route_id: str | None, expected_route_sha256: str | None):
    import owner_workflow
    if owner_workflow.load_policy().enabled:
        raise ContinuationStop('automatic owner workflow must remain paused')
    if case_id != ACTUAL_CASE or owner_approval_sha256 != OWNER_APPROVAL_SHA256:
        raise ContinuationStop('case or explicit approval evidence invalid')
    case_dir = e2e._case_dir(case_id)
    e2e._assert_trusted_case(case_dir, operator)
    config = _route_config(config_path, route_id, expected_route_sha256)
    signing = e2e.load_signing_material(config.hmac_file)
    if e2e._release_head() != config.expected_release:
        raise ContinuationStop('A release does not match continuation route')
    from first_case_binding import require_bound_case
    require_bound_case(case_dir, PROTECTED_CASE_ID)
    old_auth, old_file_sha, _ = _old_evidence(case_dir, signing)
    path = case_dir / FILENAME
    if path.is_symlink():
        raise ContinuationStop('continuation sidecar must not be a symlink')
    if path.exists():
        existing = _verify_record(case_dir, e2e._load_json(path), signing, config)
        if (existing['owner_approval_sha256'] != owner_approval_sha256
                or existing['budget_decision']['expected_valid_until'] != expected_valid_until
                or existing['budget_decision']['valid_until'] != valid_until):
            raise ContinuationStop('existing continuation binds a different decision')
        return existing
    request = e2e._request(config, StageName.EXTRACTION, case_dir)
    client = e2e._client(signing)
    preview = client.prepare_privacy_preview(request, case_dir)
    bundle_sha = preview['bundle_sha256']
    clearance = client.approve_owner_test_automated_clearance(
        request, case_dir, actor='owner-test-recovery-privacy-gate')
    verify_clearance(OutboundBundleStore(case_dir).load(bundle_sha), clearance)
    if clearance.review_type not in {'owner-test-automated', 'human-reviewed'}:
        raise ContinuationStop('recovery privacy clearance not accepted')
    new_job_id = client.preview_job_id(request, case_dir, bundle_sha)
    if new_job_id == FAILED_JOB or AJobStore(case_dir).job_dir(new_job_id).exists():
        raise ContinuationStop('new extraction job identity already used')
    now = datetime.now(timezone.utc)
    auth_material = e2e._authorization_material(
        case_dir=case_dir, operator=operator, request=request,
        bundle_sha256=bundle_sha, clearance_id=clearance.clearance_id,
        signing=signing, release=config.expected_release,
        authorized_at=now, expires_at=now + timedelta(hours=24),
        authorization_mode='explicit-per-case',
        policy_version='owner-test-recovery/v1.0',
        execution_profile=config.execution_profile, route=config.route,
        authorized_routes=(config.route,),
    )
    auth_hash = _hash(auth_material)
    new_auth = {**auth_material, 'authorization_sha256': auth_hash,
                'signature': e2e._hmac_signature(
                    signing.secret, {**auth_material, 'authorization_sha256': auth_hash})}
    e2e._validate_authorization(case_dir, new_auth, signing,
                                execution_profile=config.execution_profile)
    decision = sign_b_recovery({
        'schema': B_RECOVERY_SCHEMA,
        'authorization_id': 'recovery_' + uuid.uuid4().hex,
        'authorized_by': 'owner', 'authorized_at_utc': now.isoformat(),
        'owner_approval_sha256': owner_approval_sha256,
        'case_id': PROTECTED_CASE_ID, 'intake_case_id': ACTUAL_CASE,
        'correlation_id': case_correlation(PROTECTED_CASE_ID),
        'failed_job_id': FAILED_JOB, 'failed_result_checksum': OLD_RESULT_CHECKSUM,
        'new_job_id': new_job_id, 'calculation_id': CALCULATION_ID,
        'application_release': config.expected_release,
        'extraction_prompt_hash': request.prompt_hash,
        'extraction_profile_sha256': config.route.for_stage(
            StageName.EXTRACTION).execution_profile_sha256,
        'a_authorization_sha256': auth_hash,
        'expected_valid_until': expected_valid_until,
        'valid_until': valid_until, 'key_id': signing.key_id,
    }, signing.secret)
    decision_sha = hashlib.sha256(canonical_json_bytes(decision)).hexdigest()
    material = {
        'schema': SCHEMA, 'case_id': ACTUAL_CASE,
        'authorized_case_id': PROTECTED_CASE_ID,
        'correlation_id': case_correlation(PROTECTED_CASE_ID),
        'old_job_id': FAILED_JOB,
        'old_authorization_file_sha256': old_file_sha,
        'old_result_checksum': OLD_RESULT_CHECKSUM,
        'request_created_at': request.created_at.isoformat(),
        'new_job_id': new_job_id, 'new_authorization': new_auth,
        'budget_decision': decision, 'decision_sha256': decision_sha,
        'owner_approval_sha256': owner_approval_sha256,
    }
    record = {**material, 'signature': _signature(material, signing.secret)}
    try:
        atomic_write_json(path, record, expected_sha256=None)
    except AtomicWriteConflict:
        if not path.is_file() or path.is_symlink():
            raise
        existing = _verify_record(case_dir, e2e._load_json(path), signing, config)
        if (existing['owner_approval_sha256'] != owner_approval_sha256
                or existing['budget_decision']['expected_valid_until'] != expected_valid_until
                or existing['budget_decision']['valid_until'] != valid_until):
            raise ContinuationStop('existing continuation binds a different decision')
        return existing
    return _verify_record(case_dir, record, signing, config)


def verify_recovery_readiness(record, readiness):
    recovery = (readiness.get('first_case_budget') or {}).get('recovery') or {}
    decision = record['budget_decision']
    expected = {
        'new_job_id': record['new_job_id'], 'failed_job_id': FAILED_JOB,
        'authorization_sha256': record['decision_sha256'],
        'a_authorization_sha256': record['new_authorization']['authorization_sha256'],
        'application_release': decision['application_release'],
        'extraction_prompt_hash': decision['extraction_prompt_hash'],
        'extraction_profile_sha256': decision['extraction_profile_sha256'],
    }
    if recovery != expected:
        raise ContinuationStop('B recovery readiness differs from signed A decision')


def run(case_id: str, operator: str,
        config_path: Path | str = e2e.DEFAULT_CONFIG):
    if case_id != ACTUAL_CASE:
        raise ContinuationStop('only the bound first MAX case may continue')
    import owner_workflow
    if owner_workflow.load_policy().enabled:
        raise ContinuationStop('automatic owner workflow must remain paused')
    case_dir = e2e._case_dir(case_id)
    e2e._assert_trusted_case(case_dir, operator)
    config = e2e.load_route_config(config_path)
    signing = e2e.load_signing_material(config.hmac_file)
    with bounded_file_lock(case_dir / '.first_case_continuation.lock', timeout_seconds=2):
        record = _verify_record(case_dir, e2e._load_json(case_dir / FILENAME),
                                signing, config, allow_running=True)
        return e2e.run(case_id, operator, config_path, continuation=record)


def main() -> None:
    parser = argparse.ArgumentParser(description='Explicit first-case recovery; no automatic retry')
    parser.add_argument('action', choices=('prepare', 'status', 'export-decision', 'run'))
    parser.add_argument('--case-id', default=ACTUAL_CASE)
    parser.add_argument('--operator', required=True)
    parser.add_argument('--config', type=Path, default=e2e.DEFAULT_CONFIG)
    parser.add_argument('--expected-valid-until')
    parser.add_argument('--valid-until')
    parser.add_argument('--owner-approval-sha256', default=OWNER_APPROVAL_SHA256)
    parser.add_argument('--decision-file', type=Path)
    parser.add_argument('--route')
    parser.add_argument('--expected-route-sha256')
    args = parser.parse_args()
    if (args.route is None) != (args.expected_route_sha256 is None):
        parser.error('explicit route requires --route and --expected-route-sha256')
    if args.action == 'prepare':
        if not args.expected_valid_until or not args.valid_until:
            parser.error('prepare requires both reviewed validity dates')
        record = prepare(args.case_id, args.operator,
                         owner_approval_sha256=args.owner_approval_sha256,
                         expected_valid_until=args.expected_valid_until,
                         valid_until=args.valid_until, config_path=args.config,
                         route_id=args.route,
                         expected_route_sha256=args.expected_route_sha256)
        print(json.dumps({'status': 'PREPARED', 'case_id': record['case_id'],
                          'old_job_id': record['old_job_id'],
                          'new_job_id': record['new_job_id'],
                          'decision_sha256': record['decision_sha256']}, sort_keys=True))
    elif args.action in {'status', 'export-decision'}:
        case_dir = e2e._case_dir(args.case_id)
        e2e._assert_trusted_case(case_dir, args.operator)
        config = _route_config(args.config, args.route, args.expected_route_sha256)
        signing = e2e.load_signing_material(config.hmac_file)
        record = _verify_record(case_dir, e2e._load_json(case_dir / FILENAME),
                                signing, config, allow_running=True)
        if args.action == 'export-decision':
            target = args.decision_file
            if (target is None or not target.is_absolute() or target.is_symlink()
                    or not target.parent.is_dir() or target.exists()):
                raise ContinuationStop('exclusive absolute decision file required')
            atomic_write_json(target, record['budget_decision'], expected_sha256=None,
                              mode=0o600)
        print(json.dumps({'status': 'DECISION_EXPORTED' if args.action == 'export-decision'
                          else 'VERIFIED', 'case_id': record['case_id'],
                          'new_job_id': record['new_job_id'],
                          'decision_sha256': record['decision_sha256']}, sort_keys=True))
    else:
        if args.expected_valid_until or args.valid_until or args.route:
            parser.error('run requires the active route and cannot change validity')
        outcome = run(args.case_id, args.operator, args.config)
        print(json.dumps({'status': 'COMPLETE', 'case_id': outcome['case_id'],
                          'next_state': outcome['next_state']}, sort_keys=True))


if __name__ == '__main__':
    main()
