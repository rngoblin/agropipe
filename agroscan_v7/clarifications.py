"""Durable, recipient-bound MAX notices with no automatic repeat."""

import re

import httpx

from . import access
from .intake import pending_request
from .max_http import API
from .store import Conflict
from .commercial import case_filter

HOLD_MESSAGE = (
    "По предоставленным материалам достоверное заключение сформировать не удалось. "
    "Если повреждение сохраняется, обратитесь к местной службе диагностики для очного обследования."
)
CONTRADICTION_MESSAGE = (
    "Признаки допускают несколько объяснений, и их нельзя уверенно различить по этим материалам. "
    "Для подтверждения обратитесь в местную службу диагностики."
)
HOLD_STATES = ("QUALITY_HOLD", "BLOCKED", "FAILED", "UNKNOWN_PROVIDER_OUTCOME")


def migrate(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS clarification_outbox("
        "case_id TEXT NOT NULL REFERENCES cases(id), revision INTEGER NOT NULL,"
        "phase TEXT NOT NULL, recipient TEXT NOT NULL, message TEXT NOT NULL,"
        "state TEXT NOT NULL, mid TEXT, PRIMARY KEY(case_id,revision,phase))"
    )


def prepare(db, case):
    request = pending_request(db, case)
    row = db.execute(
        "SELECT c.state,a.identity,coalesce(max(r.revision),0) AS revision "
        "FROM cases c JOIN admissions a ON a.case_id=c.id "
        "LEFT JOIN intake_revisions r ON r.case_id=c.id WHERE c.id=? GROUP BY c.id",
        (case,),
    ).fetchone()
    if row and (request or row["state"] in HOLD_STATES):
        message = request["message"] if request else HOLD_MESSAGE
        if row["state"] == "QUALITY_HOLD":
            gate = db.execute(
                "SELECT json_extract(o.result,'$.quality_gate.reason') FROM jobs j "
                "JOIN attempts a ON a.job_id=j.id JOIN outcomes o ON o.attempt_id=a.id "
                "WHERE j.case_id=? AND j.stage='VALIDATING' AND o.status='SUCCEEDED' "
                "ORDER BY j.cycle DESC,a.number DESC LIMIT 1", (case,),
            ).fetchone()
            if gate and gate[0] in ("crop_conflict", "contradictory_evidence", "unresolved_alternatives"):
                message = CONTRADICTION_MESSAGE
        db.execute(
            "INSERT OR IGNORE INTO clarification_outbox VALUES(?,?,?,?,?,'READY',NULL)",
            (case, row["revision"], row["state"], row["identity"], message),
        )


def run_mock_once(store, transport, *, commercial_case=None):
    if type(transport) is not httpx.MockTransport:
        raise Conflict("clarification_live_transport_disabled")

    def send(recipient, text):
        with httpx.Client(transport=transport, follow_redirects=False, trust_env=False, timeout=5) as client:
            result = client.post(API + "/messages", params={"user_id": recipient}, json={"text": text})
            result.raise_for_status()
            return result.json()

    return _run_once(store, send, commercial_case, "MOCK_ACK")


def run_commercial_once(store, transport, profile, case):
    from .commercial_profile import CommercialProfile
    from .max_http import MAXHTTPTransport

    if type(profile) is not CommercialProfile or type(transport) is not MAXHTTPTransport:
        raise Conflict("clarification_live_transport_disabled")
    profile.require_runtime(store)
    return _run_once(store, transport.send_notice, case, "API_ACK", recipient=transport.recipient)


def _run_once(store, send, commercial_case, ack_state, *, recipient=None):
    with store.db(write=True) as db:
        if recipient is not None:
            from .budget import COMMERCIAL_SCOPES, policy_for, require_worker_authority

            policy = policy_for(db)
            if (policy.scope not in COMMERCIAL_SCOPES or policy.expires <= store.now()
                    or db.execute("SELECT delivery_hold FROM controls").fetchone()[0]):
                return False
            require_worker_authority(store, db, policy, case=commercial_case, recipient=recipient)
        row = db.execute(
            "SELECT q.* FROM clarification_outbox q JOIN cases c ON c.id=q.case_id "
            "JOIN admissions a ON a.case_id=c.id AND a.identity=q.recipient "
            "JOIN grants g ON g.id=a.grant_id AND g.identity=a.identity "
            "WHERE q.state='READY' AND c.state=q.phase "
            "AND (?=1 OR g.expires>?) "
            "AND coalesce((SELECT max(revision) FROM intake_revisions WHERE case_id=c.id),0)=q.revision "
            "AND NOT EXISTS(SELECT 1 FROM grants g WHERE g.identity=q.recipient AND g.revoked=1) "
            + case_filter(db, "c.id", commercial_case is not None, require_charge=False)
            + " AND (? IS NULL OR c.id=?) ORDER BY q.rowid LIMIT 1",
            (int(access.mode() == "open_beta"), store.now(), commercial_case, commercial_case),
        ).fetchone()
        if not row:
            return False
        if recipient is not None and row["recipient"] != recipient:
            raise Conflict("max_recipient_mismatch")
        access.require_active(db, row["recipient"])
        key = (row["case_id"], row["revision"], row["phase"])
        # A lost response or engine crash is terminal until external reconciliation.
        db.execute(
            "UPDATE clarification_outbox SET state='UNKNOWN' WHERE case_id=? AND revision=? AND phase=?", key
        )
    try:
        message = send(row["recipient"], row["message"])["message"]
        mid = message["body"]["mid"]
        if (
            str(message["recipient"]["user_id"]) != row["recipient"]
            or not isinstance(mid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,160}", mid)
        ):
            return True
    except (Conflict, httpx.HTTPError, KeyError, TypeError, ValueError):
        return True
    with store.db(write=True) as db:
        db.execute(
            "UPDATE clarification_outbox SET state=?,mid=? "
            "WHERE case_id=? AND revision=? AND phase=? AND state='UNKNOWN'", (ack_state, mid, *key)
        )
    return True
