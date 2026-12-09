"""Explicit, signed, one-shot reasoning recovery. No legacy stage is rewritten."""
import json
import os
import re
from datetime import datetime, timezone, timedelta
from pathlib import Path
import sqlite3
from .cost_accounting import AccountingLedger, price_observation
from .multi_case_budget import PilotBudgetStop
from .first_case_budget import payload_bound
from .pre_dispatch_evidence import verify, sign, digest, utc

TABLE = 'reasoning_recoveries'
ACTIVE = ('PREPARED', 'RESERVED', 'DISPATCHING', 'AMBIGUOUS')


def bounded(record):
    return record.get('source_kind')=='manual-semantic-v1'


def validate_manual_scope(v,a_keys):
    from .security import canonical_json_bytes,sha256_bytes
    import hmac
    decision=v['owner_decision'];auth=v.get('manual_authorization',{})
    material={k:x for k,x in auth.items() if k not in ('signature','authorization_sha256')}
    key=a_keys.get(auth.get('a_signing_key_id'))
    if (key is None or auth.get('authorization_sha256')!=sha256_bytes(canonical_json_bytes(material))
        or not hmac.compare_digest(str(auth.get('signature')),sign({**material,'authorization_sha256':auth.get('authorization_sha256')},key)['signature'])
        or auth.get('case_id')!=v['case_id'] or auth.get('authorization_mode')!='explicit-per-case'
        or auth.get('owner_bound') is not True
        or not re.fullmatch(r'sha256:[0-9a-f]{64}',str(auth.get('owner_reference_sha256')))
        or auth.get('authorized_by')!=v['operator'] or v.get('claim_sha256') is not None
        or decision.get('failure_category')!='semantic_validation'
        or decision.get('failed_job_id')!=v['failed_job_id'] or decision.get('extraction_job_id')!=v['extraction_job_id']
        or type(decision.get('case_limit_micro')) is not int or decision['case_limit_micro']!=5000000
        or type(decision.get('global_limit_micro')) is not int or decision['global_limit_micro']!=30000000
        or not re.fullmatch(r'sha256:[0-9a-f]{64}',str(decision.get('case_revision')))):
        raise PilotBudgetStop('manual semantic recovery scope invalid')


def reservation_amount(row,observations):
    """Durable upper bound in existing recovery row; unknown outcome retains it."""
    record=json.loads(row['record_json'])
    if not bounded(record) or row['state'] not in ('RESERVED','DISPATCHING','AMBIGUOUS'):return 0
    obs=next((o for o in observations if o['job_id']==row['job_id']),None)
    if obs is None or obs['input_rate'] is None or obs['output_rate'] is None:raise PilotBudgetStop('bounded reservation evidence missing')
    return row['input_upper']*obs['input_rate']+row['output_max']*obs['output_rate']


def prepare_schema(path):
    """Explicit deployment migration; never called by admission or startup."""
    ledger = AccountingLedger(path)
    with ledger._db() as db:
        db.execute('''CREATE TABLE IF NOT EXISTS reasoning_recoveries(
            job_id TEXT PRIMARY KEY, case_id TEXT NOT NULL UNIQUE,
            record_json TEXT NOT NULL, state TEXT NOT NULL,
            payload_sha256 TEXT, input_upper INTEGER, output_max INTEGER,
            actual_micro INTEGER, input_actual INTEGER, output_actual INTEGER)''')
        db.commit()


def rows(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (TABLE,)).fetchone():
        return []
    return [dict(r) for r in db.execute('SELECT * FROM reasoning_recoveries')]


def register(record, *, ledger_path, jobs_path, a_keys, release, route,
             b_key_id, b_key, now=None):
    """Owner-invoked B enrollment, fresh signed receipt; no provider operation."""
    now = now or datetime.now(timezone.utc)
    v = verify(record, a_keys)
    from .test_authorization_budget import is_test
    if is_test(v.get('case_id')):
        raise PilotBudgetStop('test authorization does not permit paid recovery')
    if (v.get('schema') != 'agro.reasoning-only-recovery/v1'
            or v.get('release') != release or v.get('route') != route.model_dump(mode='json')
            or not route.enabled or not timedelta(0) <= utc(v['expires_at'])-now <= timedelta(hours=24)
            or v.get('workflow') != 'PAUSED' or v.get('owner_decision',{}).get('action') != 'reasoning_once'
            or v['owner_decision'].get('case_id') != v['case_id']
            or v['owner_decision'].get('release') != release or v['owner_decision'].get('route_sha256') != route.sha256
            or not re.fullmatch(r'sha256:[0-9a-f]{64}',str(v['owner_decision'].get('owner_approval_sha256')))
            or v['owner_decision']['owner_approval_sha256']=='sha256:'+'0'*64):
        raise PilotBudgetStop('recovery authorization scope invalid')
    if bounded(v):validate_manual_scope(v,a_keys)
    # Validate historical B signatures at issuance only, never for replay.
    from .security import verify_envelope, verify_result_integrity
    from .contracts import parse_remote_result
    with sqlite3.connect(Path(jobs_path).as_uri()+'?mode=ro', uri=True) as db:
        db.row_factory=sqlite3.Row
        if db.execute("SELECT 1 FROM jobs WHERE state NOT IN ('succeeded','failed')").fetchone() or db.execute('SELECT 1 FROM attempts WHERE finished_at IS NULL').fetchone():
            raise PilotBudgetStop('active B operation')
        if db.execute('SELECT 1 FROM jobs WHERE job_id=?',(v['job_id'],)).fetchone() or db.execute('SELECT 1 FROM job_tombstones WHERE job_id=?',(v['job_id'],)).fetchone():
            raise PilotBudgetStop('recovery job already exists')
        for prefix,stage,state in [('extraction','extraction','succeeded'),('failed','reasoning','failed')]:
            row=db.execute('SELECT * FROM jobs WHERE job_id=?',(v[prefix+'_job_id'],)).fetchone()
            if row is None or row['stage']!=stage or row['state']!=state or row['result_checksum']!=v[prefix+'_result_checksum']:
                raise PilotBudgetStop('historical result mismatch')
            raw=row['signed_result']; raw=raw.encode() if isinstance(raw,str) else raw
            envelope=json.loads(raw)
            payload=verify_envelope(raw,expected_direction='b_to_a',expected_payload_type=envelope['payload_type'],keyring={b_key_id:b_key},now=utc(envelope['issued_at'])).payload
            result=parse_remote_result(payload);verify_result_integrity(result)
            if bounded(v) and result.route.release!=v['manual_authorization']['application_release']:raise PilotBudgetStop('manual authorization release history mismatch')
            if prefix=='failed' and (result.validated_structured_output is not None or not (result.error_category=='semantic_validation' if bounded(v) else (result.error_category or '').startswith('result_privacy_rejected_'))):
                raise PilotBudgetStop('unsupported terminal recovery failure')
            attempts=list(db.execute('SELECT * FROM attempts WHERE job_id=?',(row['job_id'],)))
            if len(attempts)!=1 or attempts[0]['finished_at'] is None:
                raise PilotBudgetStop('ambiguous historical attempts')
    ledger=AccountingLedger(ledger_path)
    with ledger._db() as db:
        db.execute('BEGIN IMMEDIATE')
        if db.execute("SELECT 1 FROM stages WHERE state IN ('RESERVED','DISPATCHING','AMBIGUOUS')").fetchone() or db.execute('SELECT 1 FROM cases WHERE reserved_micro!=0').fetchone():
            raise PilotBudgetStop('unresolved ledger operation')
        case=db.execute('SELECT * FROM cases WHERE case_id=?',(v['case_id'],)).fetchone()
        if case is None or case['identity_sha256']!=v['sender_commitment'].removeprefix('sha256:') or case['state']!='STOPPED':
            raise PilotBudgetStop('recovery case identity mismatch')
        for stage,prefix,state in [('extraction','extraction','ACCEPTED'),('reasoning','failed','FAILED')]:
            old=db.execute('SELECT * FROM stages WHERE case_id=? AND stage=?',(v['case_id'],stage)).fetchone()
            if old is None or old['job_id']!=v[prefix+'_job_id'] or old['state']!=state or old['actual_micro'] is None:
                raise PilotBudgetStop('historical ledger stage mismatch')
        existing=db.execute('SELECT * FROM reasoning_recoveries WHERE case_id=?',(v['case_id'],)).fetchone()
        if existing:
            if json.loads(existing['record_json'])!=record or existing['state']!='PREPARED':
                raise PilotBudgetStop('recovery already consumed or different')
        else:
            if any(r['state'] in ACTIVE for r in rows(db)):raise PilotBudgetStop('parallel recovery')
            db.execute('INSERT INTO reasoning_recoveries(job_id,case_id,record_json,state) VALUES(?,?,?,?)',(v['job_id'],v['case_id'],json.dumps(record,sort_keys=True),'PREPARED'))
            db.execute('INSERT INTO audit(case_id,stage,job_id,event,detail) VALUES(?,?,?,?,?)',(v['case_id'],'reasoning',v['job_id'],'RECOVERY_PREPARED',digest(record)))
        db.commit()
    return sign(dict(key_id=b_key_id,schema='agro.reasoning-recovery-ready/v1',record_sha256=digest(record),release=release,route_sha256=route.sha256,issued_at=now.isoformat(),state='PREPARED'),b_key)


class RecoveryLedger(AccountingLedger):
    def __init__(self,path,job,*,a_keys):
        super().__init__(path);self.job=job
        with self._db() as db:
            row=db.execute('SELECT * FROM reasoning_recoveries WHERE job_id=?',(job.job_id,)).fetchone()
            if row is None:raise PilotBudgetStop('recovery not enrolled')
            self.record=json.loads(row['record_json'])
        verify(self.record,a_keys or {})
        v=self.record
        if (job.stage.value!='reasoning' or job.pilot_case_id!=v['case_id']
                or job.request_checksum!=v['request_checksum'] or job.pilot_sender_commitment!=v['sender_commitment']
                or job.route.release!=v['release'] or job.route.route_sha256!=v['route_sha256']):
            raise PilotBudgetStop('recovery job binding mismatch')

    def reserve(self,*,case_id,identity_sha256,stage,job_id,payload,pricing_evidence):
        from .deployment_readiness import reject_paid_dispatch
        reject_paid_dispatch()
        if os.environ.get('AGROPIPE_V63_RUNTIME')=='1':
            raise PilotBudgetStop('V6.3 paid recovery requires separately approved bounded recovery scope')
        from .test_authorization_budget import is_test
        if is_test(case_id) or is_test(self.record['case_id']):
            raise PilotBudgetStop('test authorization cannot switch during paid recovery')
        upper,maximum,h=payload_bound(payload,stage);price=price_observation(pricing_evidence)
        if (case_id!=self.record['case_id'] or stage!='reasoning' or job_id!=self.job.job_id
                or identity_sha256!=self.record['sender_commitment'].removeprefix('sha256:')
                or datetime.now(timezone.utc)>utc(self.record['expires_at'])):
            raise PilotBudgetStop('recovery reservation identity expired or invalid')
        reserve_micro=0
        if bounded(self.record):
            from .first_case_budget import _pricing_evidence
            _pricing_evidence(pricing_evidence)
            self._bounded_pricing=dict(pricing_evidence)
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT * FROM reasoning_recoveries WHERE job_id=?',(job_id,)).fetchone()
            case=db.execute('SELECT * FROM cases WHERE case_id=?',(case_id,)).fetchone()
            if case is None or case['identity_sha256']!=identity_sha256 or case['state']!='STOPPED' or db.execute('SELECT 1 FROM cases WHERE reserved_micro!=0').fetchone():raise PilotBudgetStop('recovery source ledger drift')
            for old_stage,prefix,state in [('extraction','extraction','ACCEPTED'),('reasoning','failed','FAILED')]:
                old=db.execute('SELECT * FROM stages WHERE case_id=? AND stage=?',(case_id,old_stage)).fetchone()
                if old is None or old['job_id']!=self.record[prefix+'_job_id'] or old['state']!=state or old['actual_micro'] is None:raise PilotBudgetStop('historical stage drift')
            if row['state']!='PREPARED' or db.execute("SELECT 1 FROM stages WHERE state IN ('RESERVED','DISPATCHING','AMBIGUOUS')").fetchone() or any(r['job_id']!=job_id and r['state'] in ACTIVE for r in rows(db)):
                raise PilotBudgetStop('recovery consumed or concurrent operation')
            if bounded(self.record):
                policy=self._policy(db)
                if price['status']!='fresh':raise PilotBudgetStop('fresh pricing required')
                if db.execute("SELECT 1 FROM cost_observations WHERE cost_status!='known' OR actual_micro IS NULL").fetchone():raise PilotBudgetStop('unknown or pending cost')
                prior=rows(db)
                total=db.execute('SELECT coalesce(sum(spent_micro),0) FROM cases').fetchone()[0]+sum(r['actual_micro'] or 0 for r in prior)
                case_spent=case['spent_micro']+sum(r['actual_micro'] or 0 for r in prior if r['case_id']==case_id)
                reserve_micro=upper*price['input']+maximum*price['output']
                if (case_spent+reserve_micro>min(policy['per_case_micro'],self.record['owner_decision']['case_limit_micro'])
                    or total+reserve_micro>min(policy['global_micro'],self.record['owner_decision']['global_limit_micro'])):
                    raise PilotBudgetStop('bounded recovery allowance exhausted')
            db.execute("UPDATE reasoning_recoveries SET state='RESERVED',payload_sha256=?,input_upper=?,output_max=? WHERE job_id=?",(h,upper,maximum,job_id))
            db.execute('INSERT INTO cost_observations VALUES(?,?,?,?,?,?,?,?,?,?)',(job_id,case_id,stage,price['status'],price['sha'],price['input'],price['output'],None,None,'pending'))
            db.execute('INSERT INTO audit(case_id,stage,job_id,event,detail) VALUES(?,?,?,?,?)',(case_id,stage,job_id,'RECOVERY_RESERVED',h));db.commit()
        return dict(job_id=job_id,payload_sha256=h,reserve_micro=reserve_micro)

    def mark_dispatch(self,*,job_id,payload_sha256):
        from .deployment_readiness import reject_paid_dispatch
        reject_paid_dispatch()
        if os.environ.get('AGROPIPE_V63_RUNTIME')=='1':
            raise PilotBudgetStop('V6.3 paid recovery requires separately approved bounded recovery scope')
        from .test_authorization_budget import is_test
        if is_test(self.record['case_id']):
            raise PilotBudgetStop('test authorization cannot switch during paid recovery')
        if bounded(self.record):
            from .first_case_budget import _pricing_evidence
            _pricing_evidence(getattr(self,'_bounded_pricing',{}))
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            if bounded(self.record):self._policy(db)
            n=db.execute("UPDATE reasoning_recoveries SET state='DISPATCHING' WHERE job_id=? AND state='RESERVED' AND payload_sha256=?",(job_id,payload_sha256)).rowcount
            if n!=1:raise PilotBudgetStop('recovery dispatch consumed')
            db.execute('INSERT INTO audit(case_id,stage,job_id,event,detail) VALUES(?,?,?,?,?)',(self.record['case_id'],'reasoning',job_id,'RECOVERY_DISPATCHING',payload_sha256));db.commit()

    def ambiguous(self,*,job_id,reason):
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            n=db.execute("UPDATE reasoning_recoveries SET state='AMBIGUOUS' WHERE job_id=? AND state IN ('RESERVED','DISPATCHING')",(job_id,)).rowcount
            if n!=1:raise PilotBudgetStop('recovery ambiguity transition invalid')
            db.execute('INSERT INTO audit(case_id,stage,job_id,event,detail) VALUES(?,?,?,?,?)',(self.record['case_id'],'reasoning',job_id,'RECOVERY_AMBIGUOUS','reconciliation_required'));db.commit()

    def settle_response(self,*,job_id,response,accepted):
        def field(o,k):return o.get(k) if isinstance(o,dict) else getattr(o,k,None)
        u=field(response,'usage');usage={k:field(u,k) for k in ['input_tokens','output_tokens','cache_read_input_tokens','cache_creation_input_tokens']}
        if type(accepted) is not bool or any(type(usage[k]) is not int or usage[k]<0 for k in ['input_tokens','output_tokens']):
            self.ambiguous(job_id=job_id,reason='usage_unknown');raise PilotBudgetStop('recovery usage unknown')
        if bounded(self.record) and any(usage[k] not in (None,0) for k in ['cache_read_input_tokens','cache_creation_input_tokens']):
            self.ambiguous(job_id=job_id,reason='unpriced_usage');raise PilotBudgetStop('bounded recovery usage unknown')
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE');row=db.execute('SELECT * FROM reasoning_recoveries WHERE job_id=?',(job_id,)).fetchone();obs=db.execute('SELECT * FROM cost_observations WHERE job_id=?',(job_id,)).fetchone()
            if row is None or obs is None or row['state']!='DISPATCHING':raise PilotBudgetStop('recovery duplicate settlement')
            if usage['input_tokens']>row['input_upper'] or usage['output_tokens']>row['output_max']:
                db.rollback();self.ambiguous(job_id=job_id,reason='usage_bounds');raise PilotBudgetStop('recovery usage bounds')
            known=obs['input_rate'] is not None and all(usage[k] in (None,0) for k in ['cache_read_input_tokens','cache_creation_input_tokens'])
            actual=usage['input_tokens']*obs['input_rate']+usage['output_tokens']*obs['output_rate'] if known else None
            db.execute('UPDATE reasoning_recoveries SET state=?,actual_micro=?,input_actual=?,output_actual=? WHERE job_id=?',('ACCEPTED' if accepted else 'FAILED',actual,usage['input_tokens'],usage['output_tokens'],job_id))
            db.execute('UPDATE cost_observations SET actual_micro=?,usage_json=?,cost_status=? WHERE job_id=?',(actual,json.dumps(usage,sort_keys=True),'known' if known else 'unknown',job_id))
            db.execute('INSERT INTO audit(case_id,stage,job_id,event,detail) VALUES(?,?,?,?,?)',(row['case_id'],'reasoning',job_id,'RECOVERY_SETTLED',str(actual) if known else 'COST_UNKNOWN'));db.commit()
        return dict(actual_micro=actual)


def for_job(ledger,job,*,a_keys=None):
    with ledger._db() as db:found=any(r['job_id']==job.job_id for r in rows(db))
    return RecoveryLedger(ledger.path,job,a_keys=a_keys) if found else ledger


def main(argv=None):
    import argparse,os
    from .b_service import _runtime_config, _absolute_path
    from .b_routes import load_catalog
    from .release import load_release_identity
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('action',choices=['migrate','register']);p.add_argument('--record',type=Path);a=p.parse_args(argv)
    try:
        config=_runtime_config()
        if config.port!=8444 or config.limits.max_concurrent_jobs!=1 or os.environ.get('AGROPIPE_COST_ACCOUNTING_MODE')!='observe-v1':raise PilotBudgetStop('isolated observation mode required')
        load_release_identity(config.release_manifest,config.expected_release_sha)
        ledger=_absolute_path('AGROPIPE_PILOT_BUDGET_DB')
        if a.action=='migrate':prepare_schema(ledger);print(json.dumps({'status':'SCHEMA_READY'}));return 0
        if a.record.is_symlink() or a.record.stat().st_size>1000000:raise PilotBudgetStop('bounded recovery record required')
        record=json.loads(a.record.read_text());routes=load_catalog(_absolute_path('AGROPIPE_B_ROUTE_CATALOG'),release=config.expected_release_sha)
        bound=routes[record['route']['route_id']];bound.verify(release=config.expected_release_sha,database_schema=2)
        receipt=register(record,ledger_path=ledger,jobs_path=config.database_path,a_keys=config.a_verification_keys,release=config.expected_release_sha,route=bound.route,b_key_id=config.signing_key_id,b_key=config.signing_secret)
        print(json.dumps(receipt));return 0
    except Exception:
        print(json.dumps({'status':'HOLD','reason':'reasoning_recovery_enrollment_rejected'}));return 1

if __name__=='__main__':raise SystemExit(main())
