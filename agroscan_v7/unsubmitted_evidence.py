"""Verify existing proof that a reserved provider request never reached transport."""

import hashlib
import hmac
from pathlib import Path
import re

from .store import Conflict, canonical


def proof_digest(db, job_id):
    row = db.execute(
        "SELECT j.case_id,j.stage,j.cycle,j.tracked_dispatch,p.*,s.status,s.actual_micro,s.category "
        "FROM jobs j JOIN provider_calls p ON p.job_id=j.id JOIN call_settlements s ON s.job_id=j.id "
        "WHERE j.id=?", (job_id,),
    ).fetchone()
    if (not row or row["tracked_dispatch"] != 1
            or row["stage"] not in ("OBSERVING", "REASONING")
            or row["status"] != "UNKNOWN" or row["category"] != "worker_interrupted"
            or row["actual_micro"] is not None
            or db.execute("SELECT 1 FROM dispatch_receipts WHERE job_id=?", (job_id,)).fetchone()
            or db.execute("SELECT 1 FROM provider_metadata WHERE job_id=?", (job_id,)).fetchone()):
        raise Conflict("unsubmitted_proof_required")
    database = Path(db.execute("PRAGMA database_list").fetchone()[2])
    attempt = row["attempt_id"]
    if not database.is_absolute() or not isinstance(attempt, str) or not re.fullmatch(r"[a-f0-9]{32}", attempt):
        raise Conflict("unsubmitted_receipt_unverified")
    receipt = database.parent / "response-diagnostics" / (attempt + ".receipt.json")
    if receipt.exists() or receipt.is_symlink():
        raise Conflict("unsubmitted_receipt_unverified")
    return hashlib.sha256(canonical(dict(row)).encode()).hexdigest()


def voided_jobs(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='unsubmitted_proofs' AND type='table'").fetchone():
        return set()
    verified = set()
    for row in db.execute("SELECT job_id,proof_sha256 FROM unsubmitted_proofs"):
        expected = row["proof_sha256"]
        if (not isinstance(expected, str) or not re.fullmatch(r"[a-f0-9]{64}", expected)
                or not hmac.compare_digest(proof_digest(db, row["job_id"]), expected)):
            raise Conflict("unsubmitted_proof_changed")
        verified.add(row["job_id"])
    return verified
