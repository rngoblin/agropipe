"""Append-only proof that a fenced reservation never reached transport."""
import hashlib
from pathlib import Path
from .store import canonical, Conflict


def _proof(db, job_id):
    row = db.execute("SELECT j.case_id,j.stage,j.cycle,j.tracked_dispatch,p.*,s.status,s.actual_micro,s.category "
                     "FROM jobs j JOIN provider_calls p ON p.job_id=j.id JOIN call_settlements s ON s.job_id=j.id "
                     "WHERE j.id=?", (job_id,)).fetchone()
    if (not row or row['tracked_dispatch'] != 1 or row['stage'] not in ('OBSERVING','REASONING')
            or row['status'] != 'UNKNOWN' or row['category'] != 'worker_interrupted'
            or row['actual_micro'] is not None
            or db.execute('SELECT 1 FROM dispatch_receipts WHERE job_id=?',(job_id,)).fetchone()
            or db.execute('SELECT 1 FROM provider_metadata WHERE job_id=?',(job_id,)).fetchone()):
        raise Conflict('unsubmitted_proof_required')
    database = Path(db.execute('PRAGMA database_list').fetchone()[2])
    receipt = database.parent / 'response-diagnostics' / (row['attempt_id'] + '.receipt.json')
    if receipt.exists() or receipt.is_symlink():
        raise Conflict('unsubmitted_receipt_exists')
    return row, hashlib.sha256(canonical(dict(row)).encode()).hexdigest()


def voided_jobs(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='unsubmitted_proofs' AND type='table'").fetchone():
        return set()
    result = set()
    for row in db.execute('SELECT job_id,proof_sha256 FROM unsubmitted_proofs'):
        _, digest = _proof(db,row['job_id'])
        if digest != row['proof_sha256']:
            raise Conflict('unsubmitted_proof_changed')
        result.add(row['job_id'])
    return result


def record(store, case, recipient, *, worker=False):
    with store.db(write=True) as db:
        if not worker and tuple(db.execute('SELECT inference_hold,delivery_hold FROM controls').fetchone()) != (1,1):
            raise Conflict('unsubmitted_requires_holds')
        row = db.execute("SELECT j.id FROM jobs j JOIN admissions a ON a.case_id=j.case_id "
                         "JOIN cases c ON c.id=j.case_id WHERE j.case_id=? AND a.identity=? "
                         "AND j.stage IN ('OBSERVING','REASONING') AND j.state='UNKNOWN' AND c.state IN ('UNKNOWN_PROVIDER_OUTCOME','BLOCKED') "
                         "AND j.cycle=(SELECT max(cycle) FROM jobs WHERE case_id=j.case_id)", (case,recipient)).fetchone()
        if not row:
            raise Conflict('unsubmitted_case_required')
        _, digest = _proof(db,row['id'])
        if db.execute("SELECT 1 FROM jobs WHERE state='RUNNING'").fetchone():
            raise Conflict('unsubmitted_requires_quiescence')
        db.execute('CREATE TABLE IF NOT EXISTS unsubmitted_proofs(job_id TEXT PRIMARY KEY REFERENCES provider_calls(job_id),'
                   'proof_sha256 TEXT NOT NULL,actor TEXT NOT NULL,created REAL NOT NULL)')
        for verb in ('UPDATE','DELETE'):
            db.execute(f"CREATE TRIGGER IF NOT EXISTS unsubmitted_no_{verb.lower()} BEFORE {verb} ON unsubmitted_proofs "
                       "BEGIN SELECT RAISE(ABORT,'immutable'); END")
        db.execute("CREATE TRIGGER IF NOT EXISTS unsubmitted_no_dispatch BEFORE INSERT ON dispatch_receipts "
                   "WHEN EXISTS(SELECT 1 FROM unsubmitted_proofs WHERE job_id=NEW.job_id) "
                   "BEGIN SELECT RAISE(ABORT,'unsubmitted_reservation_closed'); END")
        old = db.execute('SELECT proof_sha256 FROM unsubmitted_proofs WHERE job_id=?',(row['id'],)).fetchone()
        if old and old[0] != digest:
            raise Conflict('unsubmitted_proof_changed')
        if not old:
            db.execute('INSERT INTO unsubmitted_proofs VALUES(?,?,?,?)',(row['id'],digest,'operator',store.now()))
            store._audit(db,case,'UNSUBMITTED_PROVED',row['id'])
        if worker:
            db.execute("UPDATE cases SET state='BLOCKED',updated=? WHERE id=?",(store.now(),case))
        return row['id']


def schedule(store, case, recipient, config):
    from . import access,budget,intake
    from .commercial import binding_for
    from .pipeline import knowledge
    from . import phenology
    with store.db(write=True) as db:
        if tuple(db.execute('SELECT inference_hold,delivery_hold FROM controls').fetchone()) != (1,1):
            raise Conflict('unsubmitted_requires_holds')
        selected = [dict(db.execute('SELECT * FROM jobs WHERE id=?',(j,)).fetchone())
                    for j in voided_jobs(db)]
        selected = [j for j in selected if j['case_id']==case and j['stage']=='REASONING']
        if len(selected)!=1:
            raise Conflict('unsubmitted_case_required')
        job=selected[0]
        binding=binding_for(db,case)
        if (not binding or binding['identity']!=recipient or not binding['charged'] or binding['error']
                or binding['pending'] or not binding['remote_id']
                or intake.latest_input(db,case)!=intake.analysis_input(db,case)):
            raise Conflict('unsubmitted_binding_required')
        policy=budget.policy_for(db)
        if policy.scope!='closed_pilot': raise Conflict('unsubmitted_scope_required')
        access.require_active(db,recipient)
        budget.require_worker_authority(store,db,policy,config=config,case=case,recipient=recipient)
        n=store._checkpoint(db,case,'NORMALIZING',job['cycle'])
        obs=store._checkpoint(db,case,'OBSERVING',job['cycle'])
        crop=phenology.effective_crop(n,obs['data'])
        expected=knowledge(crop,observed_crop=obs['data']['crop'],visual=n.get('visual_first',False),
                           extended=n.get('extended_phenology',False))['version_sha256']
        if obs['provenance']['knowledge_sha256']!=expected: raise Conflict('knowledge_changed')
        if db.execute("SELECT 1 FROM jobs WHERE case_id=? AND cycle>?",(case,job['cycle'])).fetchone():
            raise Conflict('unsubmitted_already_resumed')
        budget.round_capacity(db,policy,config,case,1,store.now())
        db.execute('CREATE TABLE IF NOT EXISTS technical_recoveries(failed_job TEXT PRIMARY KEY REFERENCES jobs(id),'
                   'retry_job TEXT UNIQUE NOT NULL REFERENCES jobs(id))')
        for verb in ('UPDATE','DELETE'):
            db.execute(f"CREATE TRIGGER IF NOT EXISTS recovery_no_{verb.lower()} BEFORE {verb} ON technical_recoveries "
                       "BEGIN SELECT RAISE(ABORT,'immutable'); END")
        retry=store._job(db,case,'REASONING',max_attempts=1,cycle=job['cycle']+1)
        db.execute('INSERT INTO technical_recoveries VALUES(?,?)',(job['id'],retry))
        db.execute("UPDATE cases SET state='REASONING',updated=? WHERE id=?",(store.now(),case))
        store._audit(db,case,'UNSUBMITTED_CONTINUATION_QUEUED',retry)
        return retry
