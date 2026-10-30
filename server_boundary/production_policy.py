"""Explicit additive production policy migration; no startup writes or resets."""
import hashlib,json,sqlite3
from .multi_case_budget import PilotBudgetStop,SHA_RE

MODE='production-v1'
CEILING=300_000_000

def policy(db):
    try:r=db.execute('SELECT * FROM production_policy ORDER BY version DESC LIMIT 1').fetchone()
    except sqlite3.Error:raise PilotBudgetStop('explicit production migration required') from None
    if (r is None or r['version']!=1 or r['global_micro']!=CEILING
            or not SHA_RE.fullmatch(r['owner_decision_sha256'])):
        raise PilotBudgetStop('invalid production policy')
    return dict(r)

def migrate(path, *, owner_decision_sha256, expected_spent_micro=5_996_715):
    """Owner-approved transition; exact replay is a no-op, conflicting replay stops."""
    from .cost_accounting import AccountingLedger
    from .reasoning_recovery_budget import rows,ACTIVE
    if not SHA_RE.fullmatch(owner_decision_sha256):raise PilotBudgetStop('owner decision required')
    ledger=AccountingLedger(path)
    with ledger._db() as db:
        db.execute('BEGIN IMMEDIATE')
        exists=db.execute("SELECT 1 FROM sqlite_master WHERE name='production_policy'").fetchone()
        if exists:
            p=policy(db)
            if p['owner_decision_sha256']!=owner_decision_sha256 or p['baseline_spent_micro']!=expected_spent_micro:
                raise PilotBudgetStop('production migration conflict')
            return p
        recoveries=rows(db)
        if (db.execute("SELECT 1 FROM stages WHERE state IN ('RESERVED','DISPATCHING','AMBIGUOUS')").fetchone()
                or db.execute('SELECT 1 FROM cases WHERE reserved_micro!=0').fetchone()
                or any(r['state'] in ACTIVE for r in recoveries)
                or db.execute("SELECT 1 FROM cost_observations WHERE cost_status!='known' OR actual_micro IS NULL").fetchone()):
            raise PilotBudgetStop('unresolved accounting prevents migration')
        spent=db.execute('SELECT COALESCE(SUM(spent_micro),0) FROM cases').fetchone()[0]+sum(r['actual_micro'] or 0 for r in recoveries)
        if spent!=expected_spent_micro or not 0<=spent<CEILING:raise PilotBudgetStop('historical spend mismatch')
        tables=[r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        history={t:[list(r) for r in db.execute('SELECT * FROM "'+t+'" ORDER BY rowid')] for t in tables}
        digest=hashlib.sha256(json.dumps(history,sort_keys=True).encode()).hexdigest()
        legacy=json.dumps([r[0] for r in db.execute('SELECT case_id FROM cases ORDER BY case_id')])
        db.execute('CREATE TABLE production_policy(version INTEGER PRIMARY KEY, global_micro INTEGER NOT NULL, owner_decision_sha256 TEXT NOT NULL, baseline_spent_micro INTEGER NOT NULL, history_sha256 TEXT NOT NULL, legacy_case_ids TEXT NOT NULL)')
        db.execute('CREATE TABLE production_policy_audit(version INTEGER PRIMARY KEY, event TEXT NOT NULL, decision_sha256 TEXT NOT NULL, history_sha256 TEXT NOT NULL, occurred_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)')
        db.execute('INSERT INTO production_policy VALUES(1,?,?,?,?,?)',(CEILING,owner_decision_sha256,spent,digest,legacy))
        db.execute("INSERT INTO production_policy_audit(version,event,decision_sha256,history_sha256) VALUES(1,'ACTIVATE_PRODUCTION_POLICY',?,?)",(owner_decision_sha256,digest))
        # Historical rows, including audit/sqlite_sequence, must remain byte-for-byte logical equivalents.
        assert history=={t:[list(r) for r in db.execute('SELECT * FROM "'+t+'" ORDER BY rowid')] for t in tables}
        db.commit()
        return policy(db)

if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser();p.add_argument('--ledger',required=True);p.add_argument('--owner-decision-sha256',required=True)
    a=p.parse_args();print(json.dumps(migrate(a.ledger,owner_decision_sha256=a.owner_decision_sha256)))
