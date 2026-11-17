"""Two owner cases, using the existing immutable grants and reservation ledger."""
import json
import os
import re
from datetime import datetime, timezone
from .multi_case_budget import PilotBudgetStop, SHA_RE, CASE_RE

KIND = 'owner-showcase-two/v1'
CEILING = 24_000_000


def validate(scope, *, check_time=True):
    required = {'kind','provider','model','workspace','sender_sha256','release','reserve_micro','ceiling_micro',
        'global_micro','input_token_ceiling','output_caps','input_micro','output_micro','rate_basis',
        'rate_evidence_sha256','approved_at','expires_at','excluded_case_ids','max_cases',
        'api_balance_micro','api_balance_verified_at','reviewed_media_sha256'}
    from .first_case_budget import WORKSPACE_ID
    if scope.get('workspace')!=WORKSPACE_ID:raise PilotBudgetStop('showcase workspace mismatch')
    # A per-case view is derived only from an immutable membership row.
    if set(scope) not in (required, required | {'case_id'}):raise PilotBudgetStop('invalid showcase fields')
    if (scope['kind']!=KIND or scope['provider']!='anthropic' or scope['model']!='claude-opus-5'
        or scope['reserve_micro']!=12_000_000 or scope['ceiling_micro']!=CEILING
        or scope['global_micro']!=300_000_000 or scope['input_token_ceiling']!=1_000_000
        or scope['output_caps']!={'extraction':16000,'reasoning':48000}
        or scope['input_micro']!=5 or scope['output_micro']!=25 or scope['max_cases']!=2
        or scope['rate_basis']!='owner-approved-standard-rate-assumption'):
        raise PilotBudgetStop('invalid showcase limits')
    for key in ('reserve_micro','ceiling_micro','global_micro','input_token_ceiling','input_micro','output_micro','max_cases','api_balance_micro'):
        if type(scope[key]) is not int:raise PilotBudgetStop('invalid showcase precision')
    if any(type(v) is not int for v in scope['output_caps'].values()):raise PilotBudgetStop('invalid token cap')
    if (scope['api_balance_micro']<CEILING or not SHA_RE.fullmatch(str(scope['sender_sha256']))
        or not re.fullmatch('[a-f0-9]{40}',str(scope['release']))
        or not re.fullmatch('sha256:[a-f0-9]{64}',str(scope['rate_evidence_sha256']))):
        raise PilotBudgetStop('showcase financial evidence missing')
    media=scope['reviewed_media_sha256']
    if not isinstance(media,list) or not media or len(set(media))!=len(media) or any(not re.fullmatch('sha256:[a-f0-9]{64}',str(x)) for x in media):
        raise PilotBudgetStop('reviewed visual privacy evidence required')
    excluded=scope['excluded_case_ids']
    if not isinstance(excluded,list) or not excluded or len(set(excluded))!=len(excluded) or any(not CASE_RE.fullmatch(x) for x in excluded):
        raise PilotBudgetStop('historical exclusions missing')
    if '2026-11-17_001' not in excluded:raise PilotBudgetStop('previous canary must be excluded')
    if 'case_id' in scope and (not CASE_RE.fullmatch(scope['case_id']) or scope['case_id'] in excluded):
        raise PilotBudgetStop('historical showcase case')
    try:
        start=datetime.fromisoformat(scope['approved_at']);end=datetime.fromisoformat(scope['expires_at'])
        balance=datetime.fromisoformat(scope['api_balance_verified_at'])
        if any(x.tzinfo is None for x in (start,end,balance)) or not 0<(end-start).total_seconds()<=7200:
            raise ValueError()
        if not 0<=(start-balance).total_seconds()<=900:raise ValueError()
        if check_time and not start<=datetime.now(timezone.utc)<end:raise ValueError()
    except (TypeError,ValueError):raise PilotBudgetStop('showcase window or balance verification expired') from None
    return scope


def grant(db, *, check_time=True):
    from .test_authorization_budget import installed
    if not installed(db) or 'scope_json' not in {r[1] for r in db.execute('PRAGMA table_info(test_authorizations)')}:return None
    rows=[]
    for row in db.execute('SELECT * FROM test_authorizations WHERE scope_json IS NOT NULL'):
        value=json.loads(row['scope_json'])
        if value.get('kind')==KIND:rows.append((row['authorization_id'],value))
    if not rows:return None
    if len(rows)!=1:raise PilotBudgetStop('multiple showcase grants')
    auth,scope=rows[0];validate(scope,check_time=check_time)
    return auth,scope


def runtime_bound(scope):
    return (os.environ.get('AGROPIPE_SHOWCASE_ENABLED')=='1'
        and os.environ.get('AGROPIPE_DEPLOYMENT_FINANCIAL_HOLD')=='1'
        and os.environ.get('AGROPIPE_DEPLOYMENT_HOLD_REASON')=='token_cost_bound_unverified'
        and os.environ.get('ANTHROPIC_CUSTOM_HEADERS')=='anthropic-workspace-id: '+scope['workspace']
        and os.environ.get('ANTHROPIC_BASE_URL','https://api.anthropic.com').rstrip('/')=='https://api.anthropic.com')


def financial_state(db):
    from .reasoning_recovery_budget import rows,ACTIVE
    recovery=rows(db)
    used=db.execute('SELECT coalesce(sum(spent_micro+reserved_micro),0) FROM cases').fetchone()[0]+sum(r['actual_micro'] or 0 for r in recovery)
    pending=any(r['state'] in ACTIVE for r in recovery)
    pending=pending or db.execute("SELECT 1 FROM stages WHERE state IN ('RESERVED','DISPATCHING','AMBIGUOUS')").fetchone()
    pending=pending or db.execute("SELECT 1 FROM cost_observations WHERE cost_status!='known'").fetchone()
    return used,bool(pending)


def status(db):
    try:
        found=grant(db)
        if not found:return {'ready':False,'remaining_slots':0}
        auth,scope=found
        from .test_authorization_budget import balance
        money=balance(db,auth)
        cases=[r[0] for r in db.execute('SELECT case_id FROM test_authorization_cases WHERE authorization_id=? ORDER BY case_id',(auth,))]
        used,pending=financial_state(db)
        # A claimed case without full reconciliation is not a free concurrency slot.
        for case in cases:
            row=db.execute('SELECT state,reserved_micro FROM cases WHERE case_id=?',(case,)).fetchone()
            if row is None or row['state']!='COMPLETE' or row['reserved_micro']!=0:pending=True
        ready=(runtime_bound(scope) and len(cases)<2 and not pending
               and money['available_micro']>=12_000_000 and used+12_000_000<=300_000_000)
        return {**scope,**money,'case_ids':cases,'remaining_slots':max(0,2-len(cases)),'ready':bool(ready)}
    except (PilotBudgetStop,ValueError,TypeError,KeyError):return {'ready':False,'remaining_slots':0}


def enroll(path, *, authorization_id, owner_decision_sha256, scope):
    from .cost_accounting import AccountingLedger
    from .test_authorization_budget import require_schema
    validate(scope)
    if not CASE_RE.fullmatch(authorization_id) or not SHA_RE.fullmatch(owner_decision_sha256):raise PilotBudgetStop('invalid owner decision')
    ledger=AccountingLedger(path,production=True)
    with ledger._db() as db:
        db.execute('BEGIN IMMEDIATE');require_schema(db);policy=ledger._policy(db)
        if policy['global_micro']!=300_000_000 or grant(db,check_time=False):raise PilotBudgetStop('showcase cannot be renewed')
        spent,pending=financial_state(db)
        if pending:raise PilotBudgetStop('outstanding or unknown operation')
        if spent+CEILING>300_000_000:raise PilotBudgetStop('global budget insufficient')
        db.execute('INSERT INTO test_authorizations(authorization_id,ceiling_micro,owner_decision_sha256,created_at,scope_json) VALUES(?,?,?,?,?)',
            (authorization_id,CEILING,owner_decision_sha256,datetime.now(timezone.utc).isoformat(),json.dumps(scope,sort_keys=True)))
        db.commit()


def claim(ledger,job,*,already_registered):
    """Called only after native HMAC, route and privacy validation, before job creation."""
    with ledger._db() as db:
        found=grant(db,check_time=False)
        if not found:return
        auth,scope=found
        existing=db.execute('SELECT authorization_id,identity_sha256 FROM test_authorization_cases WHERE case_id=?',(job.pilot_case_id,)).fetchone()
        if existing:
            if existing['authorization_id']!=auth:return  # preserve earlier immutable scopes
            validate(scope)
            if existing['identity_sha256']!=job.pilot_sender_commitment.removeprefix('sha256:'):raise PilotBudgetStop('showcase owner changed')
            return
        db.execute('BEGIN IMMEDIATE')
        s=status(db)
        if not s.get('ready') or not ledger.production or not ledger.v63:raise PilotBudgetStop('showcase admission closed')
        if (already_registered or job.stage.value!='extraction' or job.attempt_number!=1
            or job.route.release!=scope['release'] or job.created_at<datetime.fromisoformat(scope['approved_at'])
            or job.pilot_sender_commitment!='sha256:'+scope['sender_sha256']
            or job.pilot_case_id in scope['excluded_case_ids']):raise PilotBudgetStop('showcase case/owner binding rejected')
        if any(db.execute('SELECT 1 FROM '+t+' WHERE case_id=?',(job.pilot_case_id,)).fetchone() for t in ('cases','stages')):
            raise PilotBudgetStop('historical financial case')
        media=[m.sha256 for m in job.ordered_media]
        if not media or len(media)>5 or len(set(media))!=len(media) or not set(media)<=set(scope['reviewed_media_sha256']):
            raise PilotBudgetStop('unreviewed showcase photographs')
        db.execute('INSERT INTO test_authorization_cases VALUES(?,?,?)',(job.pilot_case_id,auth,scope['sender_sha256']))
        db.commit()
