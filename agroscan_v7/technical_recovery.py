"""One explicit retry of a known, settled model failure on the same case."""

from . import access, budget, intake
from .store import Conflict


# A successful transport with a bill and a rejected/incomplete model answer.
FAILURE = """
    f.state='FAILED' AND s.status='REPORTED' AND s.provider_id IS NOT NULL
    AND s.actual_micro IS NOT NULL AND o.status=s.category
    AND json_extract(m.document,'$.http_status')=200
    AND json_extract(m.document,'$.reported_model')='qwen/qwen4-max'
    AND ((s.category='invalid_evidence' AND json_extract(m.document,'$.finish_reason')='stop')
         OR (s.category='output_limit' AND json_extract(m.document,'$.finish_reason')='length'))
"""
PROOF = """
    JOIN provider_calls p ON p.job_id=f.id
    JOIN dispatch_receipts d ON d.job_id=f.id AND d.request_hash=p.request_hash
    JOIN call_settlements s ON s.job_id=f.id
    JOIN provider_metadata m ON m.job_id=f.id
    JOIN outcomes o ON o.attempt_id=p.attempt_id
"""


def _exists(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE name='technical_recoveries' AND type='table'").fetchone()


def candidate(db, case):
    row = db.execute(
        "SELECT f.id,f.stage,f.cycle FROM jobs f JOIN cases c ON c.id=f.case_id " + PROOF
        + " WHERE c.id=? AND c.state='BLOCKED' AND f.stage IN ('OBSERVING','REASONING') "
          "AND f.cycle=(SELECT max(cycle) FROM jobs WHERE case_id=c.id) AND " + FAILURE,
        (case,),
    ).fetchone()
    if row and _exists(db) and db.execute(
        "SELECT 1 FROM technical_recoveries WHERE failed_job=? OR retry_job=?", (row['id'], row['id']),
    ).fetchone():
        return None
    return row


def schedule(store, db, case, config, *, recipient, actor):
    """Reserve a new job identity, with exact inputs inherited from the failed cycle."""
    from .commercial import binding_for
    from .pipeline import knowledge

    row = candidate(db, case)
    binding = binding_for(db, case)
    if (not row or not binding or binding['identity'] != recipient or not binding['charged']
            or not binding['remote_id'] or binding['pending'] or binding['error']
            or intake.latest_input(db, case) != intake.analysis_input(db, case)):
        raise Conflict('technical_recovery_unavailable')
    policy = budget.policy_for(db)
    if policy.scope != 'closed_pilot' or any(db.execute('SELECT inference_hold,delivery_hold FROM controls').fetchone()):
        raise Conflict('technical_recovery_unavailable')
    access.require_active(db, recipient)
    budget.require_worker_authority(store, db, policy, config=config, case=case, recipient=recipient)
    normalized = store._checkpoint(db, case, 'NORMALIZING', row['cycle'])
    if not normalized or not normalized['images']:
        raise Conflict('technical_recovery_unavailable')
    if row['stage'] == 'REASONING':
        observed = store._checkpoint(db, case, 'OBSERVING', row['cycle'])
        if (not observed or observed['provenance']['knowledge_sha256'] != knowledge(
                normalized['crop'], visual=normalized.get('visual_first', False))['version_sha256']):
            raise Conflict('technical_recovery_unavailable')
    budget.round_capacity(db, policy, config, case, 2 if row['stage'] == 'OBSERVING' else 1, store.now())
    db.execute(
        "CREATE TABLE IF NOT EXISTS technical_recoveries(failed_job TEXT PRIMARY KEY REFERENCES jobs(id),"
        "retry_job TEXT UNIQUE NOT NULL REFERENCES jobs(id))",
    )
    for action in ('UPDATE', 'DELETE'):
        db.execute(f"CREATE TRIGGER IF NOT EXISTS recovery_no_{action.lower()} BEFORE {action} "
                   "ON technical_recoveries BEGIN SELECT RAISE(ABORT,'immutable'); END")
    retry = store._job(db, case, row['stage'], max_attempts=1, cycle=row['cycle'] + 1)
    db.execute('INSERT INTO technical_recoveries VALUES(?,?)', (row['id'], retry))
    db.execute('UPDATE cases SET state=?,updated=? WHERE id=?', (row['stage'], store.now(), case))
    store._audit(db, case, 'TECHNICAL_RECOVERY_REQUESTED', f'{actor}:{retry}')
    return row['stage']


def source_cycle(db, case, stage, cycle):
    if stage not in ('NORMALIZING', 'OBSERVING') or not _exists(db):
        return None
    row = db.execute(
        "SELECT f.cycle FROM technical_recoveries t JOIN jobs f ON f.id=t.failed_job "
        "JOIN jobs r ON r.id=t.retry_job AND r.case_id=f.case_id "
        "WHERE r.case_id=? AND r.cycle=coalesce(?,(SELECT max(cycle) FROM jobs WHERE case_id=?)) "
        "AND (?='NORMALIZING' OR r.stage='REASONING')",
        (case, cycle, case, stage),
    ).fetchone()
    return row[0] if row else None


def recovered_jobs(db, case):
    """A historical failure ceases to block a PDF only after its exact retry succeeds."""
    if not _exists(db):
        return set()
    from .unsubmitted import voided_jobs
    voided = voided_jobs(db)
    recovered_unsubmitted = {row[0] for row in db.execute(
        "SELECT t.failed_job FROM technical_recoveries t JOIN jobs r ON r.id=t.retry_job "
        "JOIN provider_calls p ON p.job_id=r.id JOIN dispatch_receipts d ON d.job_id=r.id AND d.request_hash=p.request_hash "
        "JOIN call_settlements s ON s.job_id=r.id JOIN outcomes o ON o.attempt_id=p.attempt_id "
        "WHERE r.case_id=? AND r.state='DONE' AND s.status='REPORTED' AND s.category='success' AND o.status='SUCCEEDED'", (case,))
        if row[0] in voided}
    return recovered_unsubmitted | {row[0] for row in db.execute(
        "SELECT f.id FROM technical_recoveries t JOIN jobs f ON f.id=t.failed_job " + PROOF
        + " JOIN jobs r ON r.id=t.retry_job AND r.case_id=f.case_id AND r.stage=f.stage AND r.cycle=f.cycle+1 "
          "JOIN call_settlements rs ON rs.job_id=r.id "
          "JOIN provider_calls rp ON rp.job_id=r.id JOIN dispatch_receipts rd ON rd.job_id=r.id "
          "AND rd.request_hash=rp.request_hash JOIN outcomes ro ON ro.attempt_id=rp.attempt_id "
          "WHERE f.case_id=? AND r.state='DONE' AND ro.status='SUCCEEDED' "
          "AND rs.status='REPORTED' AND rs.category='success' AND " + FAILURE, (case,),
    )}


def retry_failed(db, case):
    return _exists(db) and db.execute(
        "SELECT 1 FROM technical_recoveries t JOIN jobs r ON r.id=t.retry_job "
        "WHERE r.case_id=? AND r.state='FAILED' AND r.cycle=(SELECT max(cycle) FROM jobs WHERE case_id=?)",
        (case, case),
    ).fetchone()
