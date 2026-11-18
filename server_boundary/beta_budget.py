"""Closed-beta policy adapter over the existing authorization and pilot ledger.

No provider operations or second financial store. Disabled by default. The signed
A boundary attests client entitlement and privacy; B atomically binds that signed
job to this immutable grant. All spending uses AccountingLedger.reserve/settle.
"""
import json,os,re
from datetime import datetime,timezone
from .multi_case_budget import PilotBudgetStop,SHA_RE,CASE_RE
from .showcase_budget import financial_state

KIND='closed-beta/v1'
HARD_CEILING=300_000_000


def validate(scope,*,check_time=True):
    fields={'kind','provider','model','workspace','release','reserve_micro','ceiling_micro','global_micro',
        'input_token_ceiling','output_caps','input_micro','output_micro','rate_basis','rate_evidence_sha256',
        'approved_at','expires_at','excluded_case_ids','api_balance_micro','api_balance_verified_at','balance_spent_micro'}
    from .first_case_budget import WORKSPACE_ID
    openai=isinstance(scope,dict) and scope.get('provider')=='openai'
    if openai:fields |= {'max_cases','owner_sender_sha256','token_count_contract'}
    if not isinstance(scope,dict) or set(scope) not in (fields,fields|{'case_id','sender_sha256'}):raise PilotBudgetStop('invalid beta scope')
    expected=dict(kind=KIND,provider='anthropic',model='claude-opus-5',workspace=WORKSPACE_ID,
        reserve_micro=12000000,ceiling_micro=HARD_CEILING,global_micro=HARD_CEILING,input_token_ceiling=1000000,
        output_caps={'extraction':16000,'reasoning':48000},input_micro=5,output_micro=25,rate_basis='owner-approved-standard-rate-assumption')
    if openai:
        from .openai_financial import validate_scope,MODEL,CAP,INPUT_CAP,OUTPUT_CAPS,INPUT_UPPER,OUTPUT_UPPER
        validate_scope(scope)
        expected.update(provider='openai',model=MODEL,workspace=scope['workspace'],reserve_micro=CAP,ceiling_micro=CAP,input_token_ceiling=INPUT_CAP,output_caps=OUTPUT_CAPS,input_micro=INPUT_UPPER,output_micro=OUTPUT_UPPER,rate_basis='official-openai-standard-account-approved/v1')
    if any(scope[k]!=v for k,v in expected.items()):raise PilotBudgetStop('beta financial assumptions mismatch')
    for key in ['reserve_micro','ceiling_micro','global_micro','input_token_ceiling','input_micro','output_micro','api_balance_micro','balance_spent_micro']:
        if type(scope[key]) is not int or scope[key]<0:raise PilotBudgetStop('invalid beta money')
    if scope['api_balance_micro']<scope['reserve_micro']:raise PilotBudgetStop('insufficient confirmed API balance')
    if not re.fullmatch('[a-f0-9]{40}',str(scope['release'])) or not re.fullmatch('sha256:[a-f0-9]{64}',str(scope['rate_evidence_sha256'])):raise PilotBudgetStop('beta evidence missing')
    ids=scope['excluded_case_ids']
    if not isinstance(ids,list) or not ids or len(set(ids))!=len(ids) or any(not CASE_RE.fullmatch(x) for x in ids):raise PilotBudgetStop('beta historical exclusions missing')
    if 'case_id' in scope and (scope['case_id'] in ids or not CASE_RE.fullmatch(scope['case_id']) or not SHA_RE.fullmatch(scope['sender_sha256'])):raise PilotBudgetStop('beta case binding invalid')
    try:
        start=datetime.fromisoformat(scope['approved_at']);end=datetime.fromisoformat(scope['expires_at']);balance=datetime.fromisoformat(scope['api_balance_verified_at'])
        if any(x.tzinfo is None for x in [start,end,balance]) or not 0<(end-start).total_seconds()<=30*86400 or not 0<=(start-balance).total_seconds()<=900:raise ValueError()
        if check_time and not start<=datetime.now(timezone.utc)<end:raise ValueError()
    except (ValueError,TypeError):raise PilotBudgetStop('beta review or balance evidence expired') from None
    return scope


def runtime_bound(scope):
    if scope['provider']=='openai':
        from .openai_financial import runtime_bound as ob
        return ob(scope) and os.environ.get('AGROPIPE_CLOSED_BETA_ENABLED')=='1' and os.environ.get('AGROPIPE_DEPLOYMENT_FINANCIAL_HOLD')=='1' and os.environ.get('AGROPIPE_DEPLOYMENT_HOLD_REASON')=='token_cost_bound_unverified'
    return (os.environ.get('AGROPIPE_B_PROVIDER','anthropic')=='anthropic'
        and os.environ.get('AGROPIPE_CLOSED_BETA_ENABLED')=='1'
        and os.environ.get('AGROPIPE_SHOWCASE_ENABLED','0')=='0'
        and os.environ.get('AGROPIPE_DEPLOYMENT_FINANCIAL_HOLD')=='1'
        and os.environ.get('AGROPIPE_DEPLOYMENT_HOLD_REASON')=='token_cost_bound_unverified'
        and os.environ.get('ANTHROPIC_CUSTOM_HEADERS')=='anthropic-workspace-id: '+scope['workspace']
        and os.environ.get('ANTHROPIC_BASE_URL','https://api.anthropic.com').rstrip('/')=='https://api.anthropic.com')


def operational_limit():
    raw=os.environ.get('AGROPIPE_BETA_OPERATING_CAP_MICRO','0')
    if not re.fullmatch('[0-9]+',raw) or not 0<=int(raw)<=HARD_CEILING:raise PilotBudgetStop('invalid beta operating limit')
    return int(raw)


def grant(db,*,check_time=True):
    from .test_authorization_budget import installed
    if not installed(db) or 'scope_json' not in {r[1] for r in db.execute('pragma table_info(test_authorizations)')}:return None
    found=[]
    for row in db.execute('select authorization_id,scope_json from test_authorizations where scope_json is not null'):
        scope=json.loads(row['scope_json'])
        if scope.get('kind')==KIND and scope.get('provider')==os.environ.get('AGROPIPE_B_PROVIDER','anthropic'):found.append((row['authorization_id'],validate(scope,check_time=check_time)))
    if len(found)>1:raise PilotBudgetStop('beta grant cannot be reset')
    return found[0] if found else None


def check_reservation(db,authorization_id,scope,*,old_reserved,commitment):
    """Called while the SAME financial BEGIN IMMEDIATE is held."""
    from .test_authorization_budget import balance
    validate(scope)
    if not runtime_bound(scope):raise PilotBudgetStop('beta financial admission disabled')
    money=balance(db,authorization_id)
    if money['spent_micro']+money['reserved_micro']-old_reserved+commitment>operational_limit():raise PilotBudgetStop('beta operating budget exhausted')
    used,_=financial_state(db)
    if used<scope['balance_spent_micro']:raise PilotBudgetStop('beta historical spending inconsistent')
    if used-scope['balance_spent_micro']-old_reserved+commitment>scope['api_balance_micro']:raise PilotBudgetStop('confirmed API balance exhausted')


def status(db):
    try:
        found=grant(db)
        if not found:return {'ready':False,'reason':'beta_authorization_missing'}
        auth,scope=found
        from .test_authorization_budget import balance
        money=balance(db,auth);used,pending=financial_state(db)
        members=[r[0] for r in db.execute('select case_id from test_authorization_cases where authorization_id=?',(auth,))]
        for case in members:
            row=db.execute('select state,reserved_micro from cases where case_id=?',(case,)).fetchone()
            if row is None or row['reserved_micro'] or row['state'] not in ('COMPLETE','STOPPED'):pending=True
        reason=None
        exhausted=scope['provider']=='openai' and len(members)>=1
        try:check_reservation(db,auth,scope,old_reserved=0,commitment=scope['reserve_micro'])
        except PilotBudgetStop as exc:reason=str(exc)
        ready=not exhausted and reason is None and not pending and used+scope['reserve_micro']<=HARD_CEILING
        return {**scope,**money,'enabled':runtime_bound(scope),'ready':ready,'reason':None if ready else reason or 'beta_operation_pending','operating_cap_micro':operational_limit(),'available_micro':min(money['available_micro'],operational_limit()-money['spent_micro']-money['reserved_micro'],scope['api_balance_micro']-(used-scope['balance_spent_micro']),HARD_CEILING-used),'case_ids':members}
    except (PilotBudgetStop,ValueError,TypeError,KeyError) as exc:return {'ready':False,'reason':str(exc)}


def enroll(path,*,authorization_id,owner_decision_sha256,scope):
    from .cost_accounting import AccountingLedger
    from .test_authorization_budget import require_schema
    validate(scope)
    if not CASE_RE.fullmatch(authorization_id) or not SHA_RE.fullmatch(owner_decision_sha256):raise PilotBudgetStop('invalid beta owner decision')
    ledger=AccountingLedger(path,production=True)
    with ledger._db() as db:
        db.execute('BEGIN IMMEDIATE');require_schema(db)
        if ledger._policy(db)['global_micro']!=HARD_CEILING or grant(db,check_time=False):raise PilotBudgetStop('beta authority exists or policy changed')
        used,pending=financial_state(db)
        if pending or used!=scope['balance_spent_micro']:raise PilotBudgetStop('beta financial snapshot inconsistent')
        db.execute('insert into test_authorizations(authorization_id,ceiling_micro,owner_decision_sha256,created_at,scope_json) values(?,?,?,?,?)',
            (authorization_id,scope['ceiling_micro'],owner_decision_sha256,datetime.now(timezone.utc).isoformat(),json.dumps(scope,sort_keys=True)))
        db.commit()


def claim(ledger,job,*,already_registered):
    with ledger._db() as db:
        found=grant(db,check_time=False)
        if not found:return
        auth,scope=found
        member=db.execute('select * from test_authorization_cases where case_id=?',(job.pilot_case_id,)).fetchone()
        if member:
            if member['authorization_id']!=auth:return
            if member['identity_sha256']!=job.pilot_sender_commitment.removeprefix('sha256:'):raise PilotBudgetStop('beta sender changed')
            return
        db.execute('BEGIN IMMEDIATE')
        if not ledger.production or not ledger.v63 or not status(db).get('ready'):raise PilotBudgetStop('beta financial admission unavailable')
        if scope['provider']=='openai' and job.pilot_sender_commitment!='sha256:'+scope['owner_sender_sha256']:
            raise PilotBudgetStop('OpenAI owner-only canary')
        # Only signed A client privacy proofs, not ordinary owner/historical jobs.
        if (already_registered or job.stage.value!='extraction' or job.attempt_number!=1
            or job.route.release!=scope['release'] or job.created_at<datetime.fromisoformat(scope['approved_at'])
            or job.pilot_case_id in scope['excluded_case_ids']
            or job.privacy_clearance.review_type!='client-policy-automated'
            or not re.fullmatch('sha256:[a-f0-9]{64}',str(job.pilot_sender_commitment))
            or not 1<=len(job.ordered_media)<=5):raise PilotBudgetStop('beta signed client binding rejected')
        if any(db.execute('select 1 from '+t+' where case_id=?',(job.pilot_case_id,)).fetchone() for t in ('cases','stages')):raise PilotBudgetStop('historical beta case')
        db.execute('insert into test_authorization_cases values(?,?,?)',(job.pilot_case_id,auth,job.pilot_sender_commitment.removeprefix('sha256:')))
        db.commit()
