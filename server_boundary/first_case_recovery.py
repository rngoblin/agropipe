"""One-time, signed recovery of an accounted terminal extraction failure.

This is an administrative operation, never an automatic provider retry.  It
keeps the original stage row and debit intact and authorizes one *different*
job ID in the same ledger.  No provider output is read into an audit record.
"""
from __future__ import annotations

import argparse
import ast
from datetime import date, datetime, timedelta, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import sqlite3
import stat

from .first_case_budget import (
    BudgetStop, CALCULATION_ID, CaseBudget, INPUT_LIMIT, MODEL, MODEL_MAX_INPUT,
    OUTPUTS, PRICE_ID, PROTECTED_CASE_ID, _pricing_evidence,
    _require_safe_ledger, case_correlation, cost,
)
from .security import canonical_json_bytes
from .security import calculate_result_checksum


SCHEMA = 'agro.first-case-budget-recovery-authorization/v1.0'
FAILED_JOB = 'job_3861940a6e264c02ce4c39124abb95c6'
FAILED_ATTEMPT = 'batt_6919c2123c62422d982e5bb79953db8a'
FAILED_DEBIT_MICRO = 222_650
_JOB = re.compile(r'job_[0-9a-f]{32}\Z')
_HASH = re.compile(r'sha256:[0-9a-f]{64}\Z')
_KEY = re.compile(r'a-owner-test-[A-Za-z0-9_.:-]{1,100}\Z')
_FIELDS = frozenset({
    'schema', 'authorization_id', 'authorized_by', 'authorized_at_utc',
    'owner_approval_sha256',
    'case_id', 'intake_case_id', 'correlation_id', 'failed_job_id',
    'failed_result_checksum', 'new_job_id', 'calculation_id',
    'application_release', 'extraction_prompt_hash',
    'extraction_profile_sha256', 'a_authorization_sha256',
    'expected_valid_until', 'valid_until', 'key_id',
})


def _utc_time(value):
    try:
        result = datetime.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise BudgetStop('recovery authorization time is invalid') from exc
    if result.tzinfo is None or result.utcoffset() != timedelta(0):
        raise BudgetStop('recovery authorization must use UTC')
    return result


def sign_authorization(material: dict, key: bytes) -> dict:
    """Offline A-side helper; the owner must approve the exact material first."""
    if set(material) != _FIELDS or not isinstance(key, bytes) or len(key) < 32:
        raise BudgetStop('recovery authorization material is incomplete')
    signature = hmac.new(key, canonical_json_bytes(material), hashlib.sha256).hexdigest()
    return {**material, 'signature': 'hmac-sha256:' + signature}


def _verify_authorization(value, keys):
    if not isinstance(value, dict) or set(value) != _FIELDS | {'signature'}:
        raise BudgetStop('recovery authorization fields differ from reviewed contract')
    material = {key: value[key] for key in _FIELDS}
    key_id = material['key_id']
    if (not isinstance(key_id, str) or not _KEY.fullmatch(key_id)
            or key_id not in keys or len(keys[key_id]) < 32):
        raise BudgetStop('recovery authorization key unavailable')
    expected = sign_authorization(material, keys[key_id])['signature']
    if not isinstance(value['signature'], str) or not hmac.compare_digest(value['signature'], expected):
        raise BudgetStop('recovery authorization signature invalid')
    if (material['schema'] != SCHEMA
            or not isinstance(material['authorization_id'], str)
            or not re.fullmatch(r'recovery_[0-9a-f]{32}', material['authorization_id'])
            or material['authorized_by'] != 'owner'
            or not isinstance(material['owner_approval_sha256'], str)
            or not _HASH.fullmatch(material['owner_approval_sha256'])
            or material['case_id'] != PROTECTED_CASE_ID
            or material['intake_case_id'] != '2026-10-20_001'
            or material['correlation_id'] != case_correlation(PROTECTED_CASE_ID)
            or material['calculation_id'] != CALCULATION_ID
            or not isinstance(material['application_release'], str)
            or not re.fullmatch(r'[0-9a-f]{40}', material['application_release'])
            or any(not isinstance(material[name], str) or not _HASH.fullmatch(material[name])
                   for name in ('extraction_prompt_hash', 'extraction_profile_sha256',
                                'a_authorization_sha256'))
            or not isinstance(material['failed_job_id'], str)
            or not _JOB.fullmatch(material['failed_job_id'])
            or material['failed_job_id'] != FAILED_JOB
            or not isinstance(material['new_job_id'], str)
            or not _JOB.fullmatch(material['new_job_id'])
            or material['failed_job_id'] == material['new_job_id']
            or not isinstance(material['failed_result_checksum'], str)
            or not _HASH.fullmatch(material['failed_result_checksum'])):
        raise BudgetStop('recovery authorization identity mismatch')
    issued = _utc_time(material['authorized_at_utc'])
    now = datetime.now(timezone.utc)
    if not timedelta(0) <= now - issued <= timedelta(hours=24):
        raise BudgetStop('recovery authorization is stale or future-dated')
    try:
        previous = date.fromisoformat(material['expected_valid_until'])
        target = date.fromisoformat(material['valid_until'])
    except (TypeError, ValueError) as exc:
        raise BudgetStop('recovery validity date invalid') from exc
    if target <= previous or target < date.today() or target > date.today() + timedelta(days=2):
        raise BudgetStop('recovery validity exceeds fresh-pricing window')
    return material, hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _private_database(path):
    path = Path(path)
    _require_safe_ledger(path)
    details = path.stat()
    if stat.S_IMODE(details.st_mode) != 0o600 or details.st_uid != os.getuid():
        raise BudgetStop('recovery database must be owned by the operator and mode 0600')
    return path, details.st_ino


def _verify_jobs(db, material, old_stage):
    if db.execute('PRAGMA user_version').fetchone()[0] != 2:
        raise BudgetStop('B jobs schema mismatch')
    if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
        raise BudgetStop('B jobs integrity failure')
    if db.execute("SELECT 1 FROM jobs WHERE state IN ('accepted','running','ambiguous') LIMIT 1").fetchone():
        raise BudgetStop('active or ambiguous B job exists')
    if (db.execute('SELECT 1 FROM jobs WHERE job_id=?', (material['new_job_id'],)).fetchone()
            or db.execute('SELECT 1 FROM job_tombstones WHERE job_id=?',
                          (material['new_job_id'],)).fetchone()):
        raise BudgetStop('new recovery job ID already used')
    old = db.execute('SELECT * FROM jobs WHERE job_id=?', (material['failed_job_id'],)).fetchone()
    if (old is None or old['stage'] != 'extraction' or old['state'] != 'failed'
            or old['failure_category'] != 'structural_validation'
            or old['result_checksum'] != material['failed_result_checksum']
            or old['attempt_reference'] != FAILED_ATTEMPT or old['signed_result'] is None
            or old['execution_owner'] is not None):
        raise BudgetStop('terminal structural failure is not proven')
    attempts = db.execute('SELECT * FROM attempts WHERE job_id=?',
                          (material['failed_job_id'],)).fetchall()
    if (len(attempts) != 1 or attempts[0]['attempt_reference'] != old['attempt_reference']
            or attempts[0]['state'] != 'failed' or attempts[0]['finished_at'] is None
            or attempts[0]['result_checksum'] != old['result_checksum']):
        raise BudgetStop('failed provider attempt history is unresolved')
    try:
        envelope = json.loads(old['signed_result'])
        payload = envelope['payload']
    except (TypeError, ValueError, KeyError) as exc:
        raise BudgetStop('failed signed result unavailable') from exc
    if (payload.get('job_id') != material['failed_job_id']
            or payload.get('correlation_id') != material['correlation_id']
            or payload.get('request_checksum') != old['request_checksum']
            or payload.get('status') != 'failed'
            or payload.get('attempt_status') != 'invalid_output'
            or payload.get('output_schema_id') != 'agro.extraction/v2.0'
            or payload.get('error_category') != 'structural_validation'
            or payload.get('result_checksum') != old['result_checksum']
            or calculate_result_checksum(payload) != old['result_checksum']
            or payload.get('validated_structured_output') is not None
            or payload.get('validation', {}).get('structural') != 'failed'
            or payload.get('provenance', {}).get('attempt_number') != 1
            or payload.get('provenance', {}).get('provider') != 'anthropic'
            or payload.get('provenance', {}).get('model') != MODEL):
        raise BudgetStop('failed result identity or outcome mismatch')
    usage = payload['provenance'].get('usage') or {}
    if (usage.get('input_tokens') != old_stage['input_actual']
            or usage.get('output_tokens') != old_stage['output_actual']):
        raise BudgetStop('failed result usage differs from accounted debit')
    for other in db.execute('SELECT job_id,stage,state,signed_result FROM jobs'):
        if other['job_id'] == material['failed_job_id']:
            continue
        if other['signed_result'] is None:
            if other['state'] == 'succeeded':
                raise BudgetStop('accepted B job lacks durable result evidence')
            continue
        try:
            other_payload = json.loads(other['signed_result'])['payload']
        except (TypeError, ValueError, KeyError) as exc:
            raise BudgetStop('B job result history is unreadable') from exc
        if other_payload.get('correlation_id') == material['correlation_id']:
            raise BudgetStop('another result already uses the first-case correlation')
    return old['attempt_reference']


def recover_budget(path, jobs_path, authorization, verification_keys, pricing_evidence,
                   *, fault_hook=None):
    """Commit one audited authorization; never create a new allowance or ledger."""
    material, authorization_sha = _verify_authorization(authorization, verification_keys)
    evidence_json = _pricing_evidence(pricing_evidence)
    evidence_sha = hashlib.sha256(evidence_json.encode()).hexdigest()
    path, ledger_inode = _private_database(path)
    jobs_path, jobs_inode = _private_database(jobs_path)
    if path == jobs_path:
        raise BudgetStop('ledger and jobs database must be distinct')
    operation_id = hashlib.sha256(canonical_json_bytes({
        'authorization_sha256': authorization_sha, 'pricing_sha256': evidence_sha,
    })).hexdigest()
    jobs = sqlite3.connect(jobs_path.as_uri() + '?mode=rw', uri=True, timeout=10,
                           isolation_level=None)
    ledger = sqlite3.connect(path.as_uri() + '?mode=rw', uri=True, timeout=10,
                             isolation_level=None)
    jobs.row_factory = ledger.row_factory = sqlite3.Row
    try:
        jobs.execute('BEGIN IMMEDIATE')
        ledger.execute('PRAGMA synchronous=FULL')
        ledger.execute('BEGIN IMMEDIATE')
        if (ledger.execute('PRAGMA user_version').fetchone()[0] != 1
                or ledger.execute('PRAGMA integrity_check').fetchone()[0] != 'ok'):
            raise BudgetStop('budget schema or integrity mismatch')
        rows = ledger.execute('SELECT * FROM allowance').fetchall()
        if len(rows) != 1:
            raise BudgetStop('budget allowance mismatch')
        policy = rows[0]
        stages = ledger.execute('SELECT * FROM stages ORDER BY stage').fetchall()
        if (len(stages) != 1 or stages[0]['stage'] != 'extraction'
                or stages[0]['job'] != material['failed_job_id']
                or stages[0]['state'] != 'accounted'):
            raise BudgetStop('failed stage history differs from reviewed recovery')
        old = stages[0]
        if (policy['id'] != 1 or policy['correlation'] != material['correlation_id']
                or policy['calculation_id'] != CALCULATION_ID
                or policy['price_id'] != PRICE_ID or policy['limit_micro'] != 10_000_000
                or old['output_max'] != OUTPUTS['extraction']
                or not isinstance(old['input_upper'], int)
                or not 0 <= old['input_upper'] <= INPUT_LIMIT
                or old['reserve_micro'] != cost(old['input_upper'], old['output_max'])
                or old['risk_micro'] != cost(MODEL_MAX_INPUT, old['output_max'])
                or not isinstance(old['actual_micro'], int)
                or old['actual_micro'] != cost(old['input_actual'], old['output_actual'])
                or old['actual_micro'] != FAILED_DEBIT_MICRO
                or old['actual_micro'] > old['reserve_micro']):
            raise BudgetStop('ledger identity or debit mismatch')
        try:
            counted = json.loads(old['usage_json'])
        except (TypeError, ValueError) as exc:
            raise BudgetStop('old usage evidence is unreadable') from exc
        if (counted != {'input_tokens': old['input_actual'],
                        'output_tokens': old['output_actual'],
                        'cache_read_input_tokens': 0, 'cache_creation_input_tokens': 0}
                or old['input_actual'] > old['input_upper']
                or old['output_actual'] > old['output_max']):
            raise BudgetStop('old usage evidence differs from debit')
        if (old['actual_micro'] + cost(INPUT_LIMIT, OUTPUTS['extraction'])
                + cost(MODEL_MAX_INPUT, OUTPUTS['reasoning']) > policy['limit_micro']):
            raise BudgetStop('remaining allowance cannot admit both stages')
        recovery_tables = {'recovery_authorization', 'recovery_stages', 'recovery_audit'}
        present = {row[0] for row in ledger.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'recovery_%'")}
        if present not in (set(), recovery_tables):
            raise BudgetStop('partial or unexpected recovery schema exists')
        ledger.execute('''CREATE TABLE IF NOT EXISTS recovery_authorization (
            id INTEGER PRIMARY KEY CHECK(id=1), authorization_id TEXT NOT NULL UNIQUE,
            failed_job TEXT NOT NULL, failed_attempt TEXT NOT NULL,
            failed_result_checksum TEXT NOT NULL, new_job TEXT NOT NULL UNIQUE,
            authorization_sha256 TEXT NOT NULL, pricing_sha256 TEXT NOT NULL,
            application_release TEXT NOT NULL, extraction_prompt_hash TEXT NOT NULL,
            extraction_profile_sha256 TEXT NOT NULL, a_authorization_sha256 TEXT NOT NULL,
            old_reason TEXT NOT NULL, old_valid_until TEXT NOT NULL,
            new_valid_until TEXT NOT NULL)''')
        ledger.execute('''CREATE TABLE IF NOT EXISTS recovery_stages (
            stage TEXT PRIMARY KEY CHECK(stage='extraction'), job TEXT UNIQUE NOT NULL,
            payload_sha TEXT NOT NULL, input_upper INTEGER NOT NULL,
            output_max INTEGER NOT NULL, reserve_micro INTEGER NOT NULL,
            risk_micro INTEGER NOT NULL, state TEXT NOT NULL,
            input_actual INTEGER, output_actual INTEGER, actual_micro INTEGER,
            usage_json TEXT)''')
        ledger.execute('''CREATE TABLE IF NOT EXISTS recovery_audit (
            operation_id TEXT PRIMARY KEY, at_utc TEXT NOT NULL,
            authorization_id TEXT NOT NULL, authorization_sha256 TEXT NOT NULL,
            owner_approval_sha256 TEXT NOT NULL,
            pricing_sha256 TEXT NOT NULL, failed_job TEXT NOT NULL,
            failed_attempt TEXT NOT NULL, new_job TEXT NOT NULL,
            old_valid_until TEXT NOT NULL, new_valid_until TEXT NOT NULL,
            old_reason TEXT NOT NULL, spent_micro INTEGER NOT NULL)''')
        expected_columns = {
            'recovery_authorization': [
                'id', 'authorization_id', 'failed_job', 'failed_attempt',
                'failed_result_checksum', 'new_job', 'authorization_sha256',
                'pricing_sha256', 'application_release', 'extraction_prompt_hash',
                'extraction_profile_sha256', 'a_authorization_sha256',
                'old_reason', 'old_valid_until', 'new_valid_until'],
            'recovery_stages': [
                'stage', 'job', 'payload_sha', 'input_upper', 'output_max',
                'reserve_micro', 'risk_micro', 'state', 'input_actual',
                'output_actual', 'actual_micro', 'usage_json'],
            'recovery_audit': [
                'operation_id', 'at_utc', 'authorization_id',
                'authorization_sha256', 'owner_approval_sha256', 'pricing_sha256',
                'failed_job', 'failed_attempt', 'new_job', 'old_valid_until',
                'new_valid_until', 'old_reason', 'spent_micro'],
        }
        for table, columns in expected_columns.items():
            if [row['name'] for row in ledger.execute(f'PRAGMA table_info({table})')] != columns:
                raise BudgetStop('recovery schema mismatch')
        existing = ledger.execute('SELECT * FROM recovery_authorization WHERE id=1').fetchone()
        audit = ledger.execute('SELECT * FROM recovery_audit WHERE operation_id=?',
                               (operation_id,)).fetchone()
        if present and existing is None:
            raise BudgetStop('recovery schema exists without authorization')
        if existing is not None:
            recovery_rows = ledger.execute('SELECT stage,job FROM recovery_stages').fetchall()
            if (audit is None or existing['authorization_id'] != material['authorization_id']
                    or existing['failed_job'] != material['failed_job_id']
                    or existing['failed_attempt'] != FAILED_ATTEMPT
                    or existing['failed_result_checksum'] != material['failed_result_checksum']
                    or existing['new_job'] != material['new_job_id']
                    or existing['authorization_sha256'] != authorization_sha
                    or existing['pricing_sha256'] != evidence_sha
                    or existing['application_release'] != material['application_release']
                    or existing['extraction_prompt_hash'] != material['extraction_prompt_hash']
                    or existing['extraction_profile_sha256'] != material['extraction_profile_sha256']
                    or existing['a_authorization_sha256'] != material['a_authorization_sha256']
                    or audit['authorization_sha256'] != authorization_sha
                    or audit['owner_approval_sha256'] != material['owner_approval_sha256']
                    or audit['pricing_sha256'] != evidence_sha
                    or audit['failed_job'] != FAILED_JOB
                    or audit['failed_attempt'] != FAILED_ATTEMPT
                    or audit['new_job'] != material['new_job_id']
                    or audit['old_valid_until'] != material['expected_valid_until']
                    or audit['new_valid_until'] != material['valid_until']
                    or audit['spent_micro'] != old['actual_micro']
                    or policy['valid_until'] != material['valid_until']
                    or len(recovery_rows) > 1
                    or any(row['stage'] != 'extraction' or row['job'] != material['new_job_id']
                           for row in recovery_rows)
                    or ledger.execute('SELECT COUNT(*) FROM recovery_audit').fetchone()[0] != 1):
                raise BudgetStop('recovery already exists with different history')
            outcome = 'already_applied'
        else:
            if (policy['stopped'] != 1 or policy['reason'] != 'unaccepted_or_ambiguous_result'
                    or policy['valid_until'] != material['expected_valid_until']
                    or audit is not None):
                raise BudgetStop('stopped state or validity differs from recovery decision')
            failed_attempt = _verify_jobs(jobs, material, old)
            ledger.execute('INSERT INTO recovery_authorization VALUES (1,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (material['authorization_id'], material['failed_job_id'], failed_attempt,
                 material['failed_result_checksum'], material['new_job_id'],
                 authorization_sha, evidence_sha, material['application_release'],
                 material['extraction_prompt_hash'], material['extraction_profile_sha256'],
                 material['a_authorization_sha256'], policy['reason'],
                 policy['valid_until'], material['valid_until']))
            ledger.execute('INSERT INTO recovery_audit VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (operation_id, datetime.now(timezone.utc).isoformat(),
                 material['authorization_id'], authorization_sha,
                 material['owner_approval_sha256'], evidence_sha,
                 material['failed_job_id'], failed_attempt, material['new_job_id'],
                 policy['valid_until'], material['valid_until'], policy['reason'],
                 old['actual_micro']))
            changed = ledger.execute('''UPDATE allowance
                SET stopped=0, reason=NULL, valid_until=?
                WHERE id=1 AND stopped=1 AND valid_until=?''',
                (material['valid_until'], material['expected_valid_until']))
            if changed.rowcount != 1:
                raise BudgetStop('concurrent recovery state change')
            if fault_hook:
                fault_hook('before_commit')
            outcome = 'authorized'
        ledger.commit()
        jobs.rollback()  # Read/lock only; the B jobs database is never modified.
    except BaseException:
        ledger.rollback()
        jobs.rollback()
        raise
    finally:
        ledger.close()
        jobs.close()
    if path.stat().st_ino != ledger_inode or jobs_path.stat().st_ino != jobs_inode:
        raise BudgetStop('database inode changed during recovery')
    return {'outcome': outcome, 'operation_id': operation_id,
            'new_job_id': material['new_job_id'], 'spent_micro': old['actual_micro'],
            'remaining_micro': policy['limit_micro'] - old['actual_micro'],
            'valid_until': material['valid_until']}


def _read_operator_file(path, maximum_bytes):
    path = Path(path)
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        raise BudgetStop('protected recovery input missing or unsafe')
    details = path.stat()
    if (details.st_uid not in {0, os.getuid()} or details.st_mode & 0o007
            or details.st_size > maximum_bytes or details.st_size == 0):
        raise BudgetStop('protected recovery input has unsafe owner, mode, or size')
    return path.read_text(encoding='utf-8')


def _read_a_verification_keys(path):
    """Read only the existing protected B HMAC EnvironmentFile; never print it."""
    lines = _read_operator_file(path, 16_384).splitlines()
    matches = [line.partition('=')[2].strip() for line in lines
               if line.startswith('AGROPIPE_A_HMAC_KEYS=')]
    if len(matches) != 1:
        raise BudgetStop('A verification keyring is unavailable')
    raw = matches[0]
    try:
        encoded = ast.literal_eval(raw) if raw.startswith(("'", '"')) else raw
        parsed = json.loads(encoded)
        keys = {str(key): bytes.fromhex(value) for key, value in parsed.items()}
    except (ValueError, TypeError, SyntaxError, AttributeError) as exc:
        raise BudgetStop('A verification keyring is malformed') from exc
    if not keys or any(len(value) < 32 for value in keys.values()):
        raise BudgetStop('A verification keyring is invalid')
    return keys


def main():
    parser = argparse.ArgumentParser(description='One-time first-case recovery; no API calls')
    parser.add_argument('--database', required=True)
    parser.add_argument('--jobs-database', required=True)
    parser.add_argument('--authorization', required=True)
    parser.add_argument('--pricing-evidence', required=True)
    parser.add_argument('--hmac-file', required=True)
    args = parser.parse_args()
    authorization = json.loads(_read_operator_file(args.authorization, 4096))
    pricing = json.loads(_read_operator_file(args.pricing_evidence, 4096))
    result = recover_budget(args.database, args.jobs_database, authorization,
                            _read_a_verification_keys(args.hmac_file), pricing)
    print(json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    main()
