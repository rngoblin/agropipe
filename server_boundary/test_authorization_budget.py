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
    if not is_test(case_id) and not single_case(db, case_id):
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
    with ledger._db() as db:
        scoped = single_case(db, job.pilot_case_id)
    if not is_test(job.pilot_case_id) and not scoped:
        return
    if not getattr(ledger, 'production', False):
        raise PilotBudgetStop('test authorization requires production-v1 accounting')
    with ledger._db() as db:
        db.execute('BEGIN IMMEDIATE')
        grant = case_grant(db, job.pilot_case_id, job.pilot_sender_commitment.removeprefix('sha256:'))
        if scoped:
            validate_single_case(scoped)
            if scoped['sender_sha256'] != job.pilot_sender_commitment.removeprefix('sha256:'):
                raise PilotBudgetStop('single-case sender changed')
            if job.attempt_number != 1 or job.route.release != scoped['release']:
                raise PilotBudgetStop('single-case release or attempt changed')
            if scoped['kind']==SINGLE_CASE_KIND and job.stage.value == 'extraction' and (job.outbound_bundle.bundle_sha256 != scoped['extraction_bundle_sha256']
                    or job.privacy_clearance.clearance_sha256 != scoped['privacy_clearance_sha256']):
                raise PilotBudgetStop('single-case reviewed bundle changed')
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
    if row is None or row['ceiling_micro'] not in (5_000_000, CEILING, 15_000_000, 24_000_000, 300_000_000):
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


SINGLE_CASE_KIND = 'single-case-context-envelope/v1'


def prepare_single_case_schema(path):
    """Explicit same-ledger migration; never runs at startup or creates grants.

    Rebuild ONLY the authorization metadata table to widen its CHECK. Existing
    financial rows, case/job bindings and their immutable triggers are untouched.
    """
    from .cost_accounting import AccountingLedger
    ledger = AccountingLedger(path, production=True)
    with ledger._db() as db:
        require_schema(db)
        db.execute('PRAGMA foreign_keys=OFF')
        db.execute('BEGIN IMMEDIATE')
        if 'IN (5000000,' not in db.execute("SELECT sql FROM sqlite_master WHERE name='test_authorizations'").fetchone()[0]:
            has_scope = 'scope_json' in {r[1] for r in db.execute('PRAGMA table_info(test_authorizations)')}
            old = [tuple(r) for r in db.execute('SELECT * FROM test_authorizations ORDER BY authorization_id')]
            db.execute("""CREATE TABLE test_authorizations_next(
                authorization_id TEXT PRIMARY KEY,
                ceiling_micro INTEGER NOT NULL CHECK(ceiling_micro IN (5000000,10000000,15000000,24000000,300000000)),
                owner_decision_sha256 TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                scope_json TEXT,
                CHECK((ceiling_micro=10000000 AND scope_json IS NULL) OR
                      (ceiling_micro IN (5000000,15000000,24000000,300000000) AND scope_json IS NOT NULL)))""")
            db.execute('INSERT INTO test_authorizations_next SELECT '+('*' if has_scope else '*,NULL')+' FROM test_authorizations')
            db.execute('DROP TABLE test_authorizations')
            db.execute('ALTER TABLE test_authorizations_next RENAME TO test_authorizations')
            for op in ('update','delete'):
                db.execute(f"""CREATE TRIGGER test_authorizations_immutable_{op}
                    BEFORE {op.upper()} ON test_authorizations
                    BEGIN SELECT RAISE(ABORT,'immutable test authorization'); END""")
            assert old == [tuple(r) for r in db.execute('SELECT '+('*' if has_scope else 'authorization_id,ceiling_micro,owner_decision_sha256,created_at')+' FROM test_authorizations ORDER BY authorization_id')]
        require_schema(db)
        if list(db.execute('PRAGMA foreign_key_check')):
            raise PilotBudgetStop('authorization migration foreign key violation')
        db.commit()
        db.execute('PRAGMA foreign_keys=ON')


def validate_single_case(scope, *, check_time=True):
    from .beta_budget import KIND as BETA, validate as validate_beta
    if isinstance(scope,dict) and scope.get("kind")==BETA:return validate_beta(scope,check_time=check_time)
    from .showcase_budget import KIND, validate
    if isinstance(scope,dict) and scope.get('kind')==KIND:return validate(scope,check_time=check_time)
    from .first_case_budget import MODEL
    required = {'kind','provider','model','case_id','sender_sha256','release','extraction_bundle_sha256',
                'privacy_clearance_sha256','reserve_micro','ceiling_micro','global_micro',
                'input_token_ceiling','output_caps','input_micro','output_micro',
                'rate_basis','rate_evidence_sha256','approved_at','expires_at'}
    if (not isinstance(scope,dict) or set(scope)!=required or scope['kind']!=SINGLE_CASE_KIND
        or scope['case_id']!='2026-11-17_001'
        or scope['provider']!='anthropic' or scope['model']!=MODEL
        or is_test(scope['case_id']) or scope['reserve_micro']!=12_000_000
        or scope['ceiling_micro']!=15_000_000 or scope['global_micro']!=300_000_000
        or scope['input_token_ceiling']!=1_000_000 or scope['input_micro']!=5 or scope['output_micro']!=25
        or scope['output_caps']!={'extraction':16000,'reasoning':48000}
        or scope['rate_basis']!='owner-approved-standard-rate-assumption'):
        raise PilotBudgetStop('invalid single-case financial scope')
    for key in ('reserve_micro','ceiling_micro','global_micro','input_token_ceiling','input_micro','output_micro'):
        if type(scope[key]) is not int:raise PilotBudgetStop('non-integer single-case monetary bound')
    if any(type(v) is not int for v in scope['output_caps'].values()):raise PilotBudgetStop('invalid output caps')
    import re
    if not re.fullmatch('[0-9a-f]{40}',str(scope['release'])) or not SHA_RE.fullmatch(str(scope['sender_sha256'])):
        raise PilotBudgetStop('invalid single-case identity')
    for key in ('extraction_bundle_sha256','privacy_clearance_sha256','rate_evidence_sha256'):
        if not re.fullmatch('sha256:[0-9a-f]{64}',str(scope[key])):
            raise PilotBudgetStop('missing single-case reviewed evidence')
    try:
        start=datetime.fromisoformat(scope['approved_at']);end=datetime.fromisoformat(scope['expires_at'])
        if start.tzinfo is None or end.tzinfo is None or not 0<(end-start).total_seconds()<=86400:
            raise ValueError()
        if check_time and not start<=datetime.now(timezone.utc)<end:raise ValueError()
    except (ValueError,TypeError):raise PilotBudgetStop('single-case authority expired or invalid') from None
    return scope


def single_case(db, case_id, *, check_time=False):
    if not installed(db) or 'scope_json' not in {r[1] for r in db.execute('PRAGMA table_info(test_authorizations)')}:
        return None
    row=db.execute("""SELECT a.scope_json,c.identity_sha256 FROM test_authorizations a
        JOIN test_authorization_cases c ON c.authorization_id=a.authorization_id
        WHERE c.case_id=? AND a.scope_json IS NOT NULL""",(case_id,)).fetchone()
    if row is None:return None
    scope=json.loads(row[0])
    from .showcase_budget import KIND
    if scope.get('kind')==KIND:scope={**scope,'case_id':case_id}
    from .beta_budget import KIND as BETA
    if scope.get('kind')==BETA:scope={**scope,'case_id':case_id,'sender_sha256':row[1]}
    validate_single_case(scope,check_time=check_time)
    if scope['case_id']!=case_id:raise PilotBudgetStop('single-case binding corrupt')
    return scope


def authorize_single_case(path, *, authorization_id, owner_decision_sha256, scope):
    """No grants for existing paid jobs. Immutable enrollment, not network dispatch."""
    from .cost_accounting import AccountingLedger
    validate_single_case(scope)
    if not CASE_RE.fullmatch(authorization_id) or not SHA_RE.fullmatch(owner_decision_sha256):
        raise PilotBudgetStop('invalid scoped owner decision')
    ledger=AccountingLedger(path,production=True);case=scope['case_id']
    with ledger._db() as db:
        db.execute('BEGIN IMMEDIATE');policy=ledger._policy(db);require_schema(db)
        if policy['global_micro']!=300_000_000 or case in json.loads(policy['legacy_case_ids']):
            raise PilotBudgetStop('historical case or global policy mismatch')
        if 'scope_json' not in {r[1] for r in db.execute('PRAGMA table_info(test_authorizations)')}:
            raise PilotBudgetStop('explicit single-case migration required')
        if db.execute('SELECT 1 FROM test_authorizations WHERE scope_json IS NOT NULL').fetchone():
            raise PilotBudgetStop('single-case authorization already consumed; cannot renew')
        if any(db.execute('SELECT 1 FROM '+t+' WHERE case_id=?',(case,)).fetchone()
               for t in ('cases','stages','test_authorization_cases','test_authorization_jobs')):
            raise PilotBudgetStop('cannot retroactively authorize financial history')
        if db.execute("SELECT 1 FROM stages WHERE state IN ('RESERVED','DISPATCHING','AMBIGUOUS')").fetchone():
            raise PilotBudgetStop('outstanding operation blocks enrollment')
        if db.execute("SELECT 1 FROM cost_observations WHERE cost_status!='known'").fetchone():
            raise PilotBudgetStop('unknown accounting blocks enrollment')
        db.execute('INSERT INTO test_authorizations(authorization_id,ceiling_micro,owner_decision_sha256,created_at,scope_json) VALUES(?,?,?,?,?)',
                   (authorization_id,15_000_000,owner_decision_sha256,datetime.now(timezone.utc).isoformat(),json.dumps(scope,sort_keys=True)))
        db.execute('INSERT INTO test_authorization_cases VALUES(?,?,?)',(case,authorization_id,scope['sender_sha256']))
        db.commit()
