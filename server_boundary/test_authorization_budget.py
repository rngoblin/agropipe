"""Immutable test grants and authorization caps inside the existing pilot ledger.

Explicit migration/enrollment only. No startup migration, inference or policy reset.
The signed case ID selects an owner-enrolled grant; no wire fields are added.
"""
import json
from datetime import datetime, timezone

from .multi_case_budget import CASE_RE, SHA_RE, PilotBudgetStop

PREFIX = 'auth_test_'
CEILING = 10_000_000
CASE_CEILING = 5_000_000
TABLES = ('test_authorizations', 'test_authorization_cases', 'test_authorization_jobs')


def is_test(case_id):
    return isinstance(case_id, str) and case_id.startswith(PREFIX)


def installed(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (TABLES[0],)).fetchone() is not None


def require_schema(db):
    names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type IN ('table','trigger')")}
    required = set(TABLES) | {f'{t}_immutable_{op}' for t in TABLES for op in ('update', 'delete')}
    if not required <= names:
        raise PilotBudgetStop('explicit test authorization migration required')


def prepare_schema(path):
    from .cost_accounting import AccountingLedger
    ledger = AccountingLedger(path, production=True)
    with ledger._db() as db:
        db.execute('BEGIN IMMEDIATE')
        ledger._policy(db)
        db.execute('''CREATE TABLE IF NOT EXISTS test_authorizations(
            authorization_id TEXT PRIMARY KEY,
            ceiling_micro INTEGER NOT NULL CHECK(ceiling_micro=10000000),
            owner_decision_sha256 TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)''')
        db.execute('''CREATE TABLE IF NOT EXISTS test_authorization_cases(
            case_id TEXT PRIMARY KEY,
            authorization_id TEXT NOT NULL REFERENCES test_authorizations(authorization_id),
            identity_sha256 TEXT NOT NULL,
            UNIQUE(case_id,authorization_id))''')
        db.execute('''CREATE TABLE IF NOT EXISTS test_authorization_jobs(
            job_id TEXT PRIMARY KEY,
            case_id TEXT NOT NULL,
            authorization_id TEXT NOT NULL,
            stage TEXT NOT NULL CHECK(stage IN ('extraction','reasoning')),
            request_checksum TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(case_id,stage),
            FOREIGN KEY(case_id,authorization_id)
                REFERENCES test_authorization_cases(case_id,authorization_id))''')
        for table in TABLES:
            for op in ('update', 'delete'):
                db.execute(f'''CREATE TRIGGER IF NOT EXISTS {table}_immutable_{op}
                    BEFORE {op.upper()} ON {table}
                    BEGIN SELECT RAISE(ABORT,'immutable test authorization'); END''')
        require_schema(db)
        db.commit()


def authorize(path, *, authorization_id, owner_decision_sha256, cases):
    """Owner-invoked enrollment of a complete set of NEW reserved-namespace cases.

    `cases` maps case IDs to existing signed sender commitments (without sha256:).
    Repeating the exact enrollment is harmless; extending/resetting it is forbidden.
    This must run before A creates the corresponding jobs.
    """
    from .cost_accounting import AccountingLedger
    if (not isinstance(authorization_id, str) or not CASE_RE.fullmatch(authorization_id)
            or not isinstance(owner_decision_sha256, str) or not SHA_RE.fullmatch(owner_decision_sha256)
            or not isinstance(cases, dict) or not cases
            or any(not is_test(c) or not CASE_RE.fullmatch(c)
                   or not isinstance(h, str) or not SHA_RE.fullmatch(h) for c,h in cases.items())):
        raise PilotBudgetStop('invalid explicit test authorization')
    ledger = AccountingLedger(path, production=True)
    with ledger._db() as db:
        db.execute('BEGIN IMMEDIATE')
        require_schema(db)
        policy = ledger._policy(db)
        existing = db.execute('SELECT * FROM test_authorizations WHERE authorization_id=?', (authorization_id,)).fetchone()
        if existing:
            members = dict(db.execute('SELECT case_id,identity_sha256 FROM test_authorization_cases WHERE authorization_id=?', (authorization_id,)))
            if existing['owner_decision_sha256'] != owner_decision_sha256 or members != cases or existing['ceiling_micro'] != CEILING:
                raise PilotBudgetStop('test authorization is immutable')
            return
        legacy = set(json.loads(policy['legacy_case_ids']))
        for case in cases:
            if (case in legacy or db.execute('SELECT 1 FROM cases WHERE case_id=?', (case,)).fetchone()
                    or db.execute('SELECT 1 FROM stages WHERE case_id=?', (case,)).fetchone()
                    or db.execute('SELECT 1 FROM test_authorization_cases WHERE case_id=?', (case,)).fetchone()):
                raise PilotBudgetStop('historical or already authorized case cannot be enrolled')
        db.execute('INSERT INTO test_authorizations(authorization_id,ceiling_micro,owner_decision_sha256,created_at) VALUES(?,?,?,?)',
                   (authorization_id, CEILING, owner_decision_sha256, datetime.now(timezone.utc).isoformat()))
        db.executemany('INSERT INTO test_authorization_cases VALUES(?,?,?)',
                       [(c, authorization_id, h) for c,h in cases.items()])
        db.commit()


def case_grant(db, case_id, identity_sha256=None):
    if not is_test(case_id):
        return None
    require_schema(db)
    row = db.execute('SELECT * FROM test_authorization_cases WHERE case_id=?', (case_id,)).fetchone()
    if row is None or (identity_sha256 is not None and row['identity_sha256'] != identity_sha256):
        raise PilotBudgetStop('test case has no matching owner authorization')
    return row


def bind_job(ledger, job, *, already_registered):
    """Called after signed request verification, BEFORE durable B job creation.

    Orphan grants after an interrupted registration stay pinned. An existing B job
    without a grant is never backfilled. Case/stage uniqueness forbids paid recovery.
    """
    if not is_test(job.pilot_case_id):
        return
    if not getattr(ledger, 'production', False):
        raise PilotBudgetStop('test authorization requires production-v1 accounting')
    with ledger._db() as db:
        db.execute('BEGIN IMMEDIATE')
        grant = case_grant(db, job.pilot_case_id, job.pilot_sender_commitment.removeprefix('sha256:'))
        desired = (job.job_id, job.pilot_case_id, grant['authorization_id'], job.stage.value, job.request_checksum)
        row = db.execute('SELECT job_id,case_id,authorization_id,stage,request_checksum FROM test_authorization_jobs WHERE job_id=?', (job.job_id,)).fetchone()
        if row:
            if tuple(row) != desired:
                raise PilotBudgetStop('job authorization or signed request changed')
            return
        created = db.execute('SELECT created_at FROM test_authorizations WHERE authorization_id=?', (grant['authorization_id'],)).fetchone()[0]
        if job.created_at < datetime.fromisoformat(created):
            raise PilotBudgetStop('authorization must precede signed job creation')
        if already_registered or db.execute('SELECT 1 FROM stages WHERE job_id=?', (job.job_id,)).fetchone():
            raise PilotBudgetStop('cannot authorize a historical job')
        if db.execute('SELECT 1 FROM test_authorization_jobs WHERE case_id=? AND stage=?', (job.pilot_case_id,job.stage.value)).fetchone():
            raise PilotBudgetStop('test stage already bound; paid recovery forbidden')
        db.execute('INSERT INTO test_authorization_jobs(job_id,case_id,authorization_id,stage,request_checksum) VALUES(?,?,?,?,?)', desired)
        db.commit()


def job_grant(db, *, case_id, job_id, stage, identity_sha256=None):
    grant = case_grant(db, case_id, identity_sha256)
    if grant is None:
        # Cannot reuse a bound test job ID via a normal case or another accounting mode.
        if installed(db) and db.execute('SELECT 1 FROM test_authorization_jobs WHERE job_id=?', (job_id,)).fetchone():
            raise PilotBudgetStop('test job cannot change case or authorization')
        return None
    row = db.execute('SELECT * FROM test_authorization_jobs WHERE job_id=?', (job_id,)).fetchone()
    if row is None or row['case_id'] != case_id or row['stage'] != stage or row['authorization_id'] != grant['authorization_id']:
        raise PilotBudgetStop('durable test job authorization required before admission')
    return grant['authorization_id']


def balance(db, authorization_id):
    row = db.execute('SELECT ceiling_micro FROM test_authorizations WHERE authorization_id=?', (authorization_id,)).fetchone()
    if row is None or row['ceiling_micro'] != CEILING:
        raise PilotBudgetStop('invalid authorization ceiling')
    spent,reserved = db.execute('''SELECT coalesce(sum(c.spent_micro),0),coalesce(sum(c.reserved_micro),0)
        FROM cases c JOIN test_authorization_cases a ON a.case_id=c.case_id
        WHERE a.authorization_id=?''', (authorization_id,)).fetchone()
    if type(spent) is not int or type(reserved) is not int or spent < 0 or reserved < 0:
        raise PilotBudgetStop('unreliable authorization accounting')
    return dict(authorization_id=authorization_id, ceiling_micro=row['ceiling_micro'],
                spent_micro=spent, reserved_micro=reserved, available_micro=row['ceiling_micro']-spent-reserved)


def check_reservation(db, authorization_id, *, old_reserved, commitment):
    totals = balance(db, authorization_id)
    if totals['spent_micro'] + totals['reserved_micro'] - old_reserved + commitment > totals['ceiling_micro']:
        raise PilotBudgetStop('test authorization allowance exhausted')


def status(db):
    if not installed(db):
        return []
    require_schema(db)
    return [balance(db, r[0]) for r in db.execute('SELECT authorization_id FROM test_authorizations ORDER BY authorization_id')]
