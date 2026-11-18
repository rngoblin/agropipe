"""Opt-in expense accounting on the existing one-shot pilot SDK path.

The old ledger rows/policy are never rewritten by migration. Monetary caps and
calendar expiry are enforced for new dispatch; historical accounting is preserved.
Unknown costs are NULL, never zero, and totals explicitly report incompleteness.
"""
import json
import os
from datetime import datetime, timezone
from .multi_case_budget import PilotLedger, PilotBudgetStop, CASE_RE, SHA_RE, OUTPUTS, FUTURE_REASONING_MAX, cost
from .first_case_budget import payload_bound, _pricing_evidence, INPUT_MICRO, OUTPUT_MICRO

MODE = 'observe-v1'
WARNING_MICRO = 3_000_000


def prepare_schema(path):
    """Explicit offline/deployment migration, never called during service startup."""
    ledger = PilotLedger(path)
    with ledger._db() as db:
        db.execute('''CREATE TABLE IF NOT EXISTS cost_observations(
            job_id TEXT PRIMARY KEY, case_id TEXT NOT NULL, stage TEXT NOT NULL,
            pricing_status TEXT NOT NULL, evidence_sha256 TEXT NOT NULL,
            input_rate INTEGER, output_rate INTEGER, actual_micro INTEGER,
            usage_json TEXT, cost_status TEXT NOT NULL)''')
        db.commit()


def price_observation(evidence, approved_validator=None):
    import hashlib
    digest = hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest()
    try:
        _pricing_evidence(evidence, allow_expired=True)
    except Exception:
        return dict(status='unknown', sha=digest, input=None, output=None)
    if approved_validator is not None:
        try:approved = approved_validator(evidence)
        except Exception:approved = False
        return dict(status='approved_snapshot' if approved else 'unknown', sha=digest,
                    input=INPUT_MICRO if approved else None, output=OUTPUT_MICRO if approved else None)
    try:
        _pricing_evidence(evidence)
        status = 'fresh'
    except Exception:
        status = 'stale_estimate'
    return dict(status=status, sha=digest, input=INPUT_MICRO, output=OUTPUT_MICRO)


class AccountingLedger(PilotLedger):
    def __init__(self, path, *, production=False):
        self.v63 = production and os.environ.get("AGROPIPE_V63_RUNTIME") == "1"
        self.production = production
        self.approved_pricing_validator = None
        super().__init__(path)
        with self._db() as db:
            columns = [r[1] for r in db.execute('PRAGMA table_info(cost_observations)')]
            if columns != ['job_id','case_id','stage','pricing_status','evidence_sha256',
                           'input_rate','output_rate','actual_micro','usage_json','cost_status']:
                raise PilotBudgetStop('explicit accounting migration required')

    def _policy(self, db):
        if not self.production:return super()._policy(db)
        from .production_policy import policy
        return policy(db)

    def status(self, *, pricing_evidence=None):
        result = super().status(pricing_evidence=pricing_evidence)
        with self._db() as db:
            observations = [dict(r) for r in db.execute('SELECT * FROM cost_observations ORDER BY rowid')]
        from .reasoning_recovery_budget import rows,reservation_amount
        with self._db() as db: recoveries = rows(db)
        result['reserved_micro'] += sum(reservation_amount(r,observations) for r in recoveries)
        extra = sum(r['actual_micro'] or 0 for r in recoveries)
        result['spent_micro'] += extra
        result['unresolved_stages'] += sum(r['state'] in ('RESERVED','DISPATCHING','AMBIGUOUS') for r in recoveries)
        for case in result['cases']:
            case['spent_micro'] += sum(r['actual_micro'] or 0 for r in recoveries if r['case_id']==case['case_id'])
            case['reserved_micro'] += sum(reservation_amount(r,observations) for r in recoveries if r['case_id']==case['case_id'])
        unknown = sum(r['cost_status']=='unknown' for r in observations)
        pending = sum(r['cost_status']=='pending' for r in observations)
        for case in result['cases']:
            costs = [r for r in observations if r['case_id']==case['case_id']]
            case['cost_complete'] = all(r['cost_status']=='known' for r in costs)
            case['cost_micro'] = case['spent_micro'] if case['cost_complete'] else None
            case['high_cost_warning'] = case['spent_micro'] > WARNING_MICRO
            case['stage_costs'] = {stage: (sum(r['actual_micro'] for r in costs if r['stage']==stage) if all(r['actual_micro'] is not None for r in costs if r['stage']==stage) else None) for stage in {r['stage'] for r in costs}}
            case['calls'] = costs
        price = price_observation(pricing_evidence, self.approved_pricing_validator if self.production else None)
        if self.production:
            with self._db() as db:p=self._policy(db)
            result.update(policy_valid=True,valid_until=None,per_case_micro=None,global_micro=p['global_micro'],production_policy_version=p['version'])
        result.update(accounting_mode='production-v1' if self.production else MODE, ready=result['unresolved_stages']==0 and result['policy_valid'] and price['status'] in {'fresh','approved_snapshot'} and unknown==0 and result['spent_micro']+result['reserved_micro']<result['global_micro'],
                      cost_complete=unknown==pending==result['unresolved_stages']==0,
                      total_cost_micro=result['spent_micro'] if unknown==pending==result['unresolved_stages']==0 else None,
                      known_subtotal_micro=result['spent_micro'],
                      cost_estimated=any(r['pricing_status'] not in {'fresh','approved_snapshot'} for r in observations),
                      cost_observations=observations,
                      unknown_cost_jobs=unknown, pending_cost_jobs=pending,
                      pricing_status=price['status'], pricing_evidence_ready=price['status'] in {'fresh','approved_snapshot'}, warning_threshold_micro=WARNING_MICRO,
                      warnings=([price['status']] if price['status'] not in {'fresh','approved_snapshot'} else [])+
                      (['legacy_validity_expired'] if not result['policy_valid'] else [])+
                      (['unknown_cost'] if unknown else []))
        if self.production:
            result['warnings'] += [f'cumulative_spend_{n}_usd' for n in (200,270) if result['spent_micro']>=n*1000000]
        from .test_authorization_budget import status as authorization_status
        with self._db() as db:
            result['test_authorizations'] = authorization_status(db)
        if self.v63:
            from v6.financial_runtime import status
            result['financial_admission']=status()
            result['ready']=result['ready'] and result['financial_admission']['ready']
        from .deployment_readiness import hold_reason
        if hold_reason() is not None:
            result['ready'] = False
            result['deployment_financial_hold'] = hold_reason()
        # Restricted case admission is separate from global readiness/HOLD.
        result['single_case_admission']={'ready':False}
        from . import test_authorization_budget as tests
        with self._db() as db:
            if 'scope_json' in {r[1] for r in db.execute('PRAGMA table_info(test_authorizations)')}:
                grants=db.execute('SELECT authorization_id,scope_json FROM test_authorizations WHERE scope_json IS NOT NULL').fetchall()
                if len(grants)==1:
                    try:
                        scope=tests.validate_single_case(json.loads(grants[0]['scope_json']))
                        balance=tests.balance(db,grants[0]['authorization_id'])
                        ready=(self.production and self.v63 and hold_reason()=='token_cost_bound_unverified'
                            and result['cost_complete'] and result['unresolved_stages']==0
                            and result['global_micro']==300_000_000
                            and result['spent_micro']+result['reserved_micro']+scope['reserve_micro']<=300_000_000
                            and balance['available_micro']>=scope['reserve_micro']
                            and db.execute('SELECT 1 FROM cases WHERE case_id=?',(scope['case_id'],)).fetchone() is None)
                        result['single_case_admission']={**scope,'authorization_id':grants[0]['authorization_id'],'ready':bool(ready)}
                    except (ValueError,KeyError,TypeError,PilotBudgetStop):pass
        from .showcase_budget import status as showcase_status
        with self._db() as db:result['showcase_admission']=showcase_status(db)
        from .beta_budget import status as beta_status
        with self._db() as db:result['beta_admission']=beta_status(db)
        return result

    def scoped_admission(self, case_id, *, check_time=True):
        from . import test_authorization_budget as tests
        from .deployment_readiness import hold_reason, reject_paid_dispatch
        with self._db() as db:
            columns={r[1] for r in db.execute('PRAGMA table_info(test_authorizations)')}
            mode=('scope_json' in columns and db.execute('SELECT 1 FROM test_authorizations WHERE scope_json IS NOT NULL').fetchone() is not None)
            scope=tests.single_case(db,case_id,check_time=check_time)
        if mode:
            if (not scope or not self.production or not self.v63
                    or hold_reason()!='token_cost_bound_unverified'):
                raise PilotBudgetStop('ordinary dispatch blocked by single-case authority')
            from .showcase_budget import KIND,runtime_bound
            if scope['kind']==KIND and not runtime_bound(scope):
                raise PilotBudgetStop('showcase disabled')
            from .beta_budget import KIND as BETA,runtime_bound as beta_bound
            if scope['kind']==BETA and not beta_bound(scope):raise PilotBudgetStop('beta disabled')
            return scope
        reject_paid_dispatch()
        return None

    def reserve(self, *, case_id, identity_sha256, stage, job_id, payload, pricing_evidence):
        scope=self.scoped_admission(case_id)
        if (not CASE_RE.fullmatch(case_id) or not SHA_RE.fullmatch(identity_sha256)
                or not CASE_RE.fullmatch(job_id) or stage not in OUTPUTS):
            raise PilotBudgetStop('invalid accounting identity')
        openai=scope is not None and scope['provider']=='openai'
        if openai:
            from .openai_financial import payload_bound as openai_bound, INPUT_CAP
            upper,maximum,digest=openai_bound(payload,stage)
            n=pricing_evidence.get('openai_input_tokens')
            if type(n) is not int or not 0<=n<=INPUT_CAP or pricing_evidence.get('payload_sha256')!=digest:
                raise PilotBudgetStop('exact OpenAI count not bound to payload')
        else:
            upper, maximum, digest = payload_bound(payload, stage)
        if scope:
            upper=scope['input_token_ceiling']
            price=dict(status='approved_openai_bound' if openai else 'approved_standard_assumption',sha=scope['rate_evidence_sha256'],input=scope['input_micro'],output=scope['output_micro'])
        else:
            price = price_observation(pricing_evidence, self.approved_pricing_validator if self.production else None)
            if price['status'] not in {'fresh','approved_snapshot'}:raise PilotBudgetStop('fresh model and pricing evidence required')
        bound=None
        if self.v63 and not scope:
            from v6.financial_runtime import authorized_bound,FinancialHold
            try:bound=authorized_bound()
            except FinancialHold as exc:raise PilotBudgetStop(str(exc)) from None
        maximum_cost=(upper*bound.input_micro_per_token+maximum*bound.output_micro_per_token
                      if bound else upper*scope['input_micro']+maximum*scope['output_micro'] if scope else cost(upper,maximum))
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            policy=self._policy(db)
            from . import test_authorization_budget as tests
            if scope:tests.validate_single_case(scope)
            authorization_id=tests.job_grant(db,case_id=case_id,job_id=job_id,stage=stage,identity_sha256=identity_sha256)
            if authorization_id and not self.production:
                raise PilotBudgetStop('test authorization requires production-v1')
            if self.v63 and policy['global_micro']!=300_000_000:
                raise PilotBudgetStop('V6.3 requires the approved cumulative $300 policy')
            if self.production and case_id in json.loads(policy['legacy_case_ids']):
                raise PilotBudgetStop('historical case replay forbidden')
            from .reasoning_recovery_budget import rows, ACTIVE
            recoveries=rows(db)
            if any(r['state'] in ACTIVE for r in recoveries):
                raise PilotBudgetStop('explicit recovery pending; normal dispatch blocked')
            if db.execute("SELECT 1 FROM stages WHERE state IN ('RESERVED','DISPATCHING','AMBIGUOUS')").fetchone():
                raise PilotBudgetStop('unresolved paid operation')
            if db.execute("SELECT 1 FROM cost_observations WHERE cost_status!='known'").fetchone():raise PilotBudgetStop('unknown or pending historical cost requires review')
            existing = db.execute('SELECT * FROM cases WHERE case_id=?',(case_id,)).fetchone()
            case_extra=sum(r['actual_micro'] or 0 for r in recoveries if r['case_id']==case_id)
            global_used=db.execute('SELECT COALESCE(SUM(spent_micro+reserved_micro),0) FROM cases').fetchone()[0]+sum(r['actual_micro'] or 0 for r in recoveries)
            commitment=maximum_cost+FUTURE_REASONING_MAX if stage=='extraction' else maximum_cost
            if self.v63 and not scope:
                from v6.financial_plan import plan_case
                previous=db.execute("SELECT input_upper,output_max FROM stages WHERE case_id=? AND stage='extraction'",(case_id,)).fetchone()
                stages={'extraction':(upper,maximum) if stage=='extraction' else tuple(previous) if previous else (200000,16000),
                        'reasoning':(200000,48000) if stage=='extraction' else (upper,maximum)}
                try:plan_case(bound,stages=stages,spent_micro=global_used-(existing['reserved_micro'] if existing else 0),reserved_micro=0)
                except ValueError:raise PilotBudgetStop('case or cumulative planned allowance exhausted') from None
                commitment=5_000_000 if stage=='extraction' else maximum_cost
                if existing and existing['spent_micro']+case_extra+maximum_cost>5_000_000:
                    raise PilotBudgetStop('case planned allowance exhausted')
            if scope:
                if not authorization_id:raise PilotBudgetStop('single-case grant not bound')
                commitment=scope['reserve_micro'] if stage=='extraction' else maximum_cost
                if (existing['spent_micro'] if existing else 0)+case_extra+maximum_cost>scope['reserve_micro']:
                    raise PilotBudgetStop('single-case commitment exhausted')
                tests.check_reservation(db,authorization_id,old_reserved=existing['reserved_micro'] if existing else 0,commitment=commitment)
                from .beta_budget import KIND as BETA,check_reservation as beta_check
                if scope['kind']==BETA:beta_check(db,authorization_id,scope,old_reserved=existing['reserved_micro'] if existing else 0,commitment=commitment)
            elif authorization_id:
                # Both this scope check and the global check hold the SAME write lock.
                commitment=tests.CASE_CEILING if stage=='extraction' else maximum_cost
                if ((maximum_cost+FUTURE_REASONING_MAX if stage=='extraction' else maximum_cost)
                        +(existing['spent_micro'] if existing else 0)+case_extra > tests.CASE_CEILING):
                    raise PilotBudgetStop('authorized test case allowance exhausted')
                tests.check_reservation(db,authorization_id,
                    old_reserved=existing['reserved_micro'] if existing else 0,commitment=commitment)
            cap=policy['global_micro'] if self.production else min(policy['global_micro'],30000000)
            case_exceeded=not self.production and case_extra+(existing['spent_micro'] if existing else 0)+commitment>min(policy['per_case_micro'],5000000)
            if case_exceeded or global_used-(existing['reserved_micro'] if existing else 0)+commitment>cap:
                raise PilotBudgetStop('bounded pilot allowance exhausted')
            if stage=='extraction':
                if existing is not None:
                    raise PilotBudgetStop('case already admitted; automatic retry forbidden')
                db.execute('INSERT INTO cases VALUES(?,?,?,?,?)',(case_id,identity_sha256,0,commitment,'EXTRACTION_RESERVED'))
            else:
                if (existing is None or existing['identity_sha256']!=identity_sha256
                        or existing['state']!='EXTRACTION_ACCEPTED'):
                    raise PilotBudgetStop('reasoning requires accepted extraction and same recipient')
                db.execute("UPDATE cases SET reserved_micro=?,state='REASONING_RESERVED' WHERE case_id=?",(maximum_cost,case_id))
            # Atomic hard reservation includes previous recovery charges.
            db.execute('INSERT INTO stages VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                       (case_id,stage,job_id,digest,upper,maximum,maximum_cost,None,None,None,'RESERVED'))
            db.execute('INSERT INTO cost_observations VALUES(?,?,?,?,?,?,?,?,?,?)',
                       (job_id,case_id,stage,price['status'],price['sha'],price['input'],price['output'],None,None,'pending'))
            db.execute('INSERT INTO audit(case_id,stage,job_id,event,detail) VALUES(?,?,?,?,?)',
                       (case_id,stage,job_id,'RESERVED',digest))
            if authorization_id:
                db.execute('INSERT INTO audit(case_id,stage,job_id,event,detail) VALUES(?,?,?,?,?)',
                    (case_id,stage,job_id,'TEST_AUTHORIZATION_RESERVED',authorization_id))
            if scope:
                import hashlib
                db.execute('INSERT INTO audit(case_id,stage,job_id,event,detail) VALUES(?,?,?,?,?)',
                    (case_id,stage,job_id,'SINGLE_CASE_SCOPE',hashlib.sha256(json.dumps(scope,sort_keys=True).encode()).hexdigest()))
            elif self.v63:
                db.execute('INSERT INTO audit(case_id,stage,job_id,event,detail) VALUES(?,?,?,?,?)',
                    (case_id,stage,job_id,'V63_FINANCIAL_BOUND',json.dumps({'approval_reference':bound.approval_reference,
                    'upper_input_micro':bound.input_micro_per_token,'upper_output_micro':bound.output_micro_per_token,
                    'planned_case_micro':5_000_000,'stage_upper_cost_micro':maximum_cost},sort_keys=True)))
            if openai:
                db.execute('INSERT INTO audit(case_id,stage,job_id,event,detail) VALUES(?,?,?,?,?)',
                    (case_id,stage,job_id,'OPENAI_INPUT_COUNT',json.dumps({'provider':'openai','model':scope['model'],'input_tokens':n,'payload_sha256':digest})))
            db.commit()
        return dict(case_id=case_id,stage=stage,job_id=job_id,payload_sha256=digest,reserve_micro=maximum_cost)

    def mark_dispatch(self, *, job_id, payload_sha256):
        with self._db() as db:
            prior=db.execute('SELECT case_id FROM stages WHERE job_id=?',(job_id,)).fetchone()
        if prior is None:raise PilotBudgetStop('unreserved dispatch')
        scope=self.scoped_admission(prior['case_id'])
        if self.v63 and not scope:
            from v6.financial_runtime import authorized_bound,FinancialHold
            try:bound=authorized_bound()
            except FinancialHold as exc:raise PilotBudgetStop(str(exc)) from None
            with self._db() as db:
                row=db.execute("SELECT detail FROM audit WHERE job_id=? AND event='V63_FINANCIAL_BOUND'",(job_id,)).fetchone()
            if row is None or json.loads(row['detail'])['approval_reference']!=bound.approval_reference:
                raise PilotBudgetStop('reserved financial authority changed; reconciliation required')
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT * FROM stages WHERE job_id=?',(job_id,)).fetchone()
            if row is None or row['state']!='RESERVED' or row['payload_sha256']!=payload_sha256:
                raise PilotBudgetStop('dispatch was already consumed or identity changed')
            from . import test_authorization_budget as tests
            authorization_id=tests.job_grant(db,case_id=row['case_id'],job_id=job_id,stage=row['stage'])
            if scope:
                tests.validate_single_case(scope)
                import hashlib
                saved=db.execute("SELECT detail FROM audit WHERE job_id=? AND event='SINGLE_CASE_SCOPE'",(job_id,)).fetchone()
                if saved is None or saved[0]!=hashlib.sha256(json.dumps(scope,sort_keys=True).encode()).hexdigest():
                    raise PilotBudgetStop('reserved single-case authority changed')
                if db.execute("SELECT 1 FROM cost_observations WHERE job_id!=? AND cost_status!='known'",(job_id,)).fetchone():
                    raise PilotBudgetStop('unknown cost blocks dispatch')
                from .reasoning_recovery_budget import rows, ACTIVE
                if any(r['state'] in ACTIVE for r in rows(db)):
                    raise PilotBudgetStop('recovery obligation blocks dispatch')
                if db.execute("SELECT 1 FROM stages WHERE job_id!=? AND state IN ('RESERVED','DISPATCHING','AMBIGUOUS')",(job_id,)).fetchone():
                    raise PilotBudgetStop('concurrent paid obligation')
            if scope:
                from .beta_budget import KIND as BETA,check_reservation as beta_check
                if scope['kind']==BETA:beta_check(db,authorization_id,scope,old_reserved=0,commitment=0)
            if authorization_id:
                if not self.production or tests.balance(db,authorization_id)['available_micro']<0:
                    raise PilotBudgetStop('authorization accounting inconsistent')
                self._policy(db)
                total=db.execute('SELECT coalesce(sum(spent_micro+reserved_micro),0) FROM cases').fetchone()[0]
                from .reasoning_recovery_budget import rows
                if total+sum(r['actual_micro'] or 0 for r in rows(db))>300_000_000:
                    raise PilotBudgetStop('global accounting inconsistent')
            db.execute("UPDATE stages SET state='DISPATCHING' WHERE job_id=?",(job_id,))
            db.execute('INSERT INTO audit(case_id,stage,job_id,event,detail) VALUES(?,?,?,?,?)',
                (row['case_id'],row['stage'],job_id,'DISPATCHING',payload_sha256))
            db.commit()

    def settle(self, *, job_id, input_tokens, output_tokens, accepted, usage_unknown=False, usage=None, _openai_actual=None):
        if type(accepted) is not bool or any(type(n) is not int or n<0 for n in (input_tokens,output_tokens)):
            raise PilotBudgetStop('invalid provider usage')
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT * FROM stages WHERE job_id=?',(job_id,)).fetchone()
            obs=db.execute('SELECT * FROM cost_observations WHERE job_id=?',(job_id,)).fetchone()
            if row is None or obs is None or row['state']!='DISPATCHING':
                raise PilotBudgetStop('unknown or duplicate settlement')
            if input_tokens>row['input_upper'] or output_tokens>row['output_max']:
                raise PilotBudgetStop('provider usage exceeds technical profile')
            from . import test_authorization_budget as tests
            authorization_id=tests.job_grant(db,case_id=row['case_id'],job_id=job_id,stage=row['stage'])
            scoped=tests.single_case(db,row['case_id'])
            if scoped and scoped['provider']=='openai' and (type(_openai_actual) is not int or _openai_actual<0):
                raise PilotBudgetStop('OpenAI requires provider-specific usage reconciliation')
            actual=(input_tokens*obs['input_rate']+output_tokens*obs['output_rate']
                    if not usage_unknown and obs['input_rate'] is not None else None)
            if scoped and scoped['provider']=='openai':actual=_openai_actual
            if actual is not None and actual>row['reserved_micro']:raise PilotBudgetStop('usage exceeds reserved bound')
            scope=tests.single_case(db,row['case_id'])
            case_cap=scope['reserve_micro'] if scope else 5_000_000
            remaining=(case_cap-actual if (self.v63 or authorization_id) and actual is not None else FUTURE_REASONING_MAX) if row['stage']=='extraction' and accepted else 0
            if (self.v63 or authorization_id) and actual is None:
                remaining=db.execute('SELECT reserved_micro FROM cases WHERE case_id=?',(row['case_id'],)).fetchone()[0]
            state='EXTRACTION_ACCEPTED' if row['stage']=='extraction' and accepted else 'COMPLETE' if accepted else 'STOPPED'
            db.execute('UPDATE stages SET actual_micro=?,input_actual=?,output_actual=?,state=? WHERE job_id=?',
                       (actual,input_tokens,output_tokens,'ACCEPTED' if accepted else 'FAILED',job_id))
            db.execute('UPDATE cases SET spent_micro=spent_micro+?,reserved_micro=?,state=? WHERE case_id=?',
                       (actual if actual is not None else 0,remaining,state,row['case_id']))
            db.execute('UPDATE cost_observations SET actual_micro=?,usage_json=?,cost_status=? WHERE job_id=?',
                       (actual,json.dumps(usage or dict(input_tokens=input_tokens,output_tokens=output_tokens),sort_keys=True),
                        'known' if actual is not None else 'unknown',job_id))
            db.execute('INSERT INTO audit(case_id,stage,job_id,event,detail) VALUES(?,?,?,?,?)',
                       (row['case_id'],row['stage'],job_id,'ACCEPTED' if accepted else 'FAILED',
                        str(actual) if actual is not None else 'COST_UNKNOWN'))
            db.commit()
        return dict(actual_micro=actual,cost_status='known' if actual is not None else 'unknown')

    def settle_response(self, *, job_id, response, accepted):
        def field(obj,k):return obj.get(k) if isinstance(obj,dict) else getattr(obj,k,None)
        with self._db() as db:
            row=db.execute('SELECT case_id FROM stages WHERE job_id=?',(job_id,)).fetchone()
            from .test_authorization_budget import single_case
            scope=single_case(db,row[0]) if row else None
        if scope and scope['provider']=='openai':
            from .openai_financial import usage_cost
            try:
                inp,out,actual,detail=usage_cost(response)
                return self.settle(job_id=job_id,input_tokens=inp,output_tokens=out,accepted=accepted,usage=detail,_openai_actual=actual)
            except PilotBudgetStop:
                self.ambiguous(job_id=job_id,reason='openai_usage_unknown');raise
        usage=field(response,'usage')
        values={k:field(usage,k) for k in ['input_tokens','output_tokens','cache_read_input_tokens','cache_creation_input_tokens']}
        if any(type(values[k]) is not int or values[k]<0 for k in ['input_tokens','output_tokens']):
            self.ambiguous(job_id=job_id,reason='unknown_usage');raise PilotBudgetStop('usage reconciliation required')
        try:
            return self.settle(job_id=job_id,input_tokens=values['input_tokens'],output_tokens=values['output_tokens'],
                               accepted=accepted,usage=values,
                               usage_unknown=any(values[k] not in (None,0) for k in ['cache_read_input_tokens','cache_creation_input_tokens']))
        except PilotBudgetStop:
            # Keep unknown network/usage risk durable, never silently release it.
            with self._db() as db:
                row=db.execute('SELECT state FROM stages WHERE job_id=?',(job_id,)).fetchone()
            if row and row[0]=='DISPATCHING':self.ambiguous(job_id=job_id,reason='usage_reconciliation')
            raise
