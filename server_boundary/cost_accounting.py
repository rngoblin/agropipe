"""Opt-in expense accounting on the existing one-shot pilot SDK path.

The old ledger rows/policy are never rewritten by migration. Monetary caps and
calendar expiry are enforced for new dispatch; historical accounting is preserved.
Unknown costs are NULL, never zero, and totals explicitly report incompleteness.
"""
import json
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
        return result

    def reserve(self, *, case_id, identity_sha256, stage, job_id, payload, pricing_evidence):
        if (not CASE_RE.fullmatch(case_id) or not SHA_RE.fullmatch(identity_sha256)
                or not CASE_RE.fullmatch(job_id) or stage not in OUTPUTS):
            raise PilotBudgetStop('invalid accounting identity')
        upper, maximum, digest = payload_bound(payload, stage)
        price = price_observation(pricing_evidence, self.approved_pricing_validator if self.production else None)
        if price['status'] not in {'fresh','approved_snapshot'}:raise PilotBudgetStop('fresh model and pricing evidence required')
        maximum_cost=cost(upper,maximum)
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            policy=self._policy(db)
            if self.production and case_id in json.loads(policy['legacy_case_ids']):
                raise PilotBudgetStop('historical case replay forbidden')
            from .reasoning_recovery_budget import rows, ACTIVE
            recoveries=rows(db)
            if any(r['state'] in ACTIVE for r in recoveries):
                raise PilotBudgetStop('explicit recovery pending; normal dispatch blocked')
            if db.execute("SELECT 1 FROM stages WHERE state IN ('RESERVED','DISPATCHING','AMBIGUOUS')").fetchone():
                raise PilotBudgetStop('unresolved paid operation')
            if db.execute("SELECT 1 FROM cost_observations WHERE cost_status='unknown'").fetchone():raise PilotBudgetStop('unknown historical cost requires review')
            existing = db.execute('SELECT * FROM cases WHERE case_id=?',(case_id,)).fetchone()
            case_extra=sum(r['actual_micro'] or 0 for r in recoveries if r['case_id']==case_id)
            global_used=db.execute('SELECT COALESCE(SUM(spent_micro+reserved_micro),0) FROM cases').fetchone()[0]+sum(r['actual_micro'] or 0 for r in recoveries)
            commitment=maximum_cost+FUTURE_REASONING_MAX if stage=='extraction' else maximum_cost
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
            db.commit()
        return dict(case_id=case_id,stage=stage,job_id=job_id,payload_sha256=digest,reserve_micro=maximum_cost)

    def settle(self, *, job_id, input_tokens, output_tokens, accepted, usage_unknown=False, usage=None):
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
            actual=(input_tokens*obs['input_rate']+output_tokens*obs['output_rate']
                    if not usage_unknown and obs['input_rate'] is not None else None)
            if actual is not None and actual>row['reserved_micro']:raise PilotBudgetStop('usage exceeds reserved bound')
            remaining=FUTURE_REASONING_MAX if row['stage']=='extraction' and accepted else 0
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
