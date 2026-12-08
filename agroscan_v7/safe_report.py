"""Restricted non-diagnostic PDF admission for the isolated MAX acceptance test."""

import hashlib
import os
import secrets

from . import access, budget, intake, lifecycle, quality
from .store import Conflict, Store


FLAG = "AGROSCAN_V7_CLOSED_SAFE_PDF"
ACTOR = "safe-document-gate"
AUDIT = "SAFE_DOCUMENT_APPROVED"
TERMINAL = ("QUALITY_HOLD", "QUALITY_PAUSED")
HOLD_REASONS = frozenset(("no_reviewed_rules", "no_supported_hypothesis", "unresolved_alternatives"))
PAUSE_REASONS = frozenset(("materials_exhausted", "repeated_question"))


def enabled():
    return os.environ.get(FLAG) == "1"


def resumable(db, case):
    """Keep client-requested preliminary deliveries open in the CRM contract."""
    row = db.execute(
        "SELECT d.actor,o.state,o.receipt FROM reports r JOIN decisions d ON d.report_id=r.id "
        "JOIN outbox o ON o.report_id=r.id WHERE r.case_id=? ORDER BY r.revision DESC LIMIT 1", (case,),
    ).fetchone()
    return bool(row and row["actor"] == ACTOR and row["state"] == "API_ACCEPTED" and row["receipt"]
                and db.execute("SELECT 1 FROM audit WHERE case_id=? AND event='CLIENT_REQUESTED_FINALIZATION'",
                               (case,)).fetchone())


def _authority(store, db, case, recipient):
    policy = budget.policy_for(db)
    if (not enabled() or policy.scope not in budget.ISOLATED_SCOPES or policy.expires <= store.now()
            or any(db.execute("SELECT inference_hold,delivery_hold FROM controls").fetchone())):
        raise Conflict("safe_document_hold")
    budget.require_worker_authority(store, db, policy, case=case, recipient=recipient)
    access.require_active(db, recipient)
    if not db.execute(
        "SELECT 1 FROM admissions a JOIN grants g ON g.id=a.grant_id AND g.identity=a.identity "
        "WHERE a.case_id=? AND a.identity=? AND g.activated=1 AND (? OR g.expires>?)",
        (case, recipient, access.mode() == "open_beta", store.now()),
    ).fetchone():
        raise Conflict("safe_document_hold")


def _evidence(db, case, terminal):
    gate_result = Store._checkpoint(db, case, "VALIDATING", None)
    normalized = Store._checkpoint(db, case, "NORMALIZING", None)
    if not gate_result or not normalized or not normalized["images"] or not gate_result.get("provider_billing"):
        return None
    gate = gate_result["quality_gate"]
    if gate["schema"] != quality.VERSION or gate["catalog_sha256"] != quality.digest(quality.load_catalog()):
        return None
    if terminal == "QUALITY_HOLD":
        if gate["status"] != "HOLD" or gate["reason"] not in HOLD_REASONS:
            return None
    else:
        pause = db.execute(
            "SELECT reference FROM audit WHERE case_id=? AND event='DIAGNOSTIC_PAUSED' ORDER BY seq DESC LIMIT 1",
            (case,),
        ).fetchone()
        if gate["status"] != "CLARIFY" or not pause or pause[0] not in PAUSE_REASONS:
            return None
    analysis = intake.analysis_input(db, case)
    latest = intake.latest_input(db, case)
    if not analysis or not latest or intake.new_evidence(analysis, latest):
        return None
    from .technical_recovery import recovered_jobs

    recovered = recovered_jobs(db, case)
    unprocessed = db.execute("SELECT id FROM jobs WHERE case_id=? AND state!='DONE'", (case,))
    unsettled = db.execute(
        "SELECT j.id FROM provider_calls p JOIN jobs j ON j.id=p.job_id "
        "LEFT JOIN call_settlements s ON s.job_id=p.job_id "
        "WHERE j.case_id=? AND (s.status IS NOT 'REPORTED' OR s.category IS NOT 'success')", (case,),
    )
    if any(row[0] not in recovered for row in unprocessed) or any(row[0] not in recovered for row in unsettled):
        return None
    stamp = quality.digest(["agro.v7.restricted-report/v1", case, terminal, normalized, gate_result, latest])
    if latest.get("measurements") and not gate_result.get("measured_results", {}).get("source_sha256"):
        from . import max_measurements

        measured = max_measurements.results(latest["measurements"], normalized, gate_result.get("photo_assessment"))
        if measured:
            gate_result = {**gate_result, "measured_results": measured}
    return normalized, gate_result, stamp


def _candidate(store, db, case, recipient):
    row = db.execute(
        "SELECT c.state FROM cases c JOIN commercial_cases b ON b.case_id=c.id AND b.charged=1 "
        "JOIN admissions a ON a.case_id=c.id "
        "WHERE c.id=? AND a.identity=? AND b.pending IS NULL AND b.error IS NULL "
        "AND EXISTS(SELECT 1 FROM max_dialogue_replies WHERE case_id=c.id AND kind='intake_feedback')",
        (case, recipient),
    ).fetchone()
    if not row or row[0] not in TERMINAL:
        return None
    policy = budget.policy_for(db)
    if policy.scope not in budget.ISOLATED_SCOPES:
        return None
    _authority(store, db, case, recipient)
    evidence = _evidence(db, case, row[0])
    if not evidence:
        return None
    previous = db.execute("SELECT evidence_digest FROM reports WHERE case_id=?", (case,)).fetchall()
    if previous and (not resumable(db, case) or any(entry[0] == evidence[2] for entry in previous)):
        return None
    return row[0], evidence, len(previous) + 1


def queue(store, case, recipient, config):
    """Render from settled evidence and enqueue once after a fenced recheck."""
    from . import closed_e2e, report

    if not enabled():
        return False
    with store.db() as db:
        candidate = _candidate(store, db, case, recipient)
    if not candidate:
        return False
    terminal, (normalized, result, stamp), revision = candidate
    closed_e2e.verify_billing(store, config)
    try:
        pdf = report.render(case, revision, normalized, result, restricted=True)
    except (ValueError, KeyError, TypeError) as exc:
        raise Conflict("safe_document_render_failed") from exc
    with store.db(write=True) as db:
        current = _candidate(store, db, case, recipient)
        if not current or (current[0], current[1][2], current[2]) != (terminal, stamp, revision):
            return False
        ident = secrets.token_hex(16)
        sha = hashlib.sha256(pdf).hexdigest()
        db.execute("INSERT INTO reports VALUES(?,?,?,?,?,?,?)", (ident, case, revision, sha, pdf, stamp, store.now()))
        actor = lifecycle.Actor(ACTOR, "admin")
        lifecycle._record_decision(store, db, actor, ident, case, recipient, "APPROVE")
        lifecycle.audit(store, db, actor, AUDIT, f"{ident}:{terminal}:{stamp}")
    return True


def require_report(store, db, report_id):
    """Validate the restricted decision at permit creation, dispatch, and MAX send."""
    row = db.execute(
        "SELECT r.case_id,r.evidence_digest,o.recipient,d.actor,c.state,b.charged,b.error "
        "FROM reports r JOIN decisions d ON d.report_id=r.id AND d.action='APPROVE' "
        "JOIN outbox o ON o.report_id=r.id JOIN cases c ON c.id=r.case_id "
        "JOIN commercial_cases b ON b.case_id=c.id "
        "JOIN admissions a ON a.case_id=c.id AND a.identity=o.recipient WHERE r.id=?",
        (report_id,),
    ).fetchone()
    if (not row or row["actor"] != ACTOR or row["state"] != "DELIVERING"
            or row["charged"] != 1 or row["error"] is not None):
        raise Conflict("safe_document_hold")
    _authority(store, db, row["case_id"], row["recipient"])
    for terminal in TERMINAL:
        evidence = _evidence(db, row["case_id"], terminal)
        if evidence and row["evidence_digest"] == evidence[2] and db.execute(
            "SELECT 1 FROM admin_audit WHERE action=? AND actor=? AND reference=?",
            (AUDIT, ACTOR, f"{report_id}:{terminal}:{evidence[2]}"),
        ).fetchone():
            return
    raise Conflict("safe_document_hold")


def is_restricted(db, report_id):
    row = db.execute("SELECT actor FROM decisions WHERE report_id=? AND action='APPROVE'", (report_id,)).fetchone()
    return bool(row and row[0] == ACTOR)
