"""Durable, recipient-bound MAX notices with no automatic repeat."""

import httpx

from . import access, technical_recovery, texts
from .intake import pending_request
from .max_http import API, valid_message_id
from .store import Conflict, Store
from .commercial import case_filter

HOLD_STATES = ("QUALITY_HOLD", "BLOCKED", "FAILED", "UNKNOWN_PROVIDER_OUTCOME")
NOTICE_STATES = HOLD_STATES + ("DELIVERY_ACCEPTED",)


def retry_notice(db, case):
    if technical_recovery.retry_failed(db, case):
        return "RECOVERY_BLOCKED", texts.TEXT["technical_retry_failed"]
    if (db.execute("SELECT 1 FROM sqlite_master WHERE name='closed_pilot_authority'").fetchone()
            and technical_recovery.candidate(db, case)):
        return "BLOCKED", texts.TEXT["technical_retry_offer"]
    return "BLOCKED", texts.TEXT["hold_technical"]


def _hold(db, case, state):
    row = None
    if state == "QUALITY_HOLD":
        row = db.execute(
            "SELECT json_extract(o.result,'$.quality_gate.reason') FROM jobs j "
            "JOIN attempts a ON a.job_id=j.id JOIN outcomes o ON o.attempt_id=a.id "
            "WHERE j.case_id=? AND j.stage='VALIDATING' AND o.status='SUCCEEDED' "
            "ORDER BY j.cycle DESC,a.number DESC LIMIT 1", (case,),
        ).fetchone()
    return texts.hold_message(state, row[0] if row else None)


def preview(db, case):
    from . import safe_report
    from .client_report import preliminary

    row = db.execute(
        "SELECT max(j.cycle) FROM jobs j JOIN attempts a ON a.job_id=j.id "
        "JOIN outcomes o ON o.attempt_id=a.id WHERE j.case_id=? AND j.stage='VALIDATING' "
        "AND o.status='SUCCEEDED'", (case,),
    ).fetchone()
    cycle = row[0]
    reason = db.execute(
        "SELECT reference FROM audit WHERE case_id=? AND event='DIAGNOSTIC_PAUSED' "
        "ORDER BY seq DESC LIMIT 1", (case,),
    ).fetchone()
    result = Store._checkpoint(db, case, "VALIDATING", cycle) if cycle is not None else None
    gate = (result or {}).get("quality_gate", {})
    wrapping_up = safe_report.enabled() and bool(result and result.get("provider_billing")) and (
        gate.get("reason") in safe_report.HOLD_REASONS or reason and reason[0] in safe_report.PAUSE_REASONS
    )
    return preliminary(
        Store._checkpoint(db, case, "NORMALIZING", cycle) if cycle is not None else None, result,
        financial=bool(reason and reason[0] == "financial_limit"),
        can_resume=not wrapping_up,
    )


def migrate(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS clarification_outbox("
        "case_id TEXT NOT NULL REFERENCES cases(id), revision INTEGER NOT NULL,"
        "phase TEXT NOT NULL, recipient TEXT NOT NULL, message TEXT NOT NULL,"
        "state TEXT NOT NULL, mid TEXT, PRIMARY KEY(case_id,revision,phase))"
    )


def prepare(store, db, case):
    request = pending_request(db, case)
    row = db.execute(
        "SELECT c.state,a.identity,coalesce(max(r.revision),0) AS revision "
        "FROM cases c JOIN admissions a ON a.case_id=c.id "
        "LEFT JOIN intake_revisions r ON r.case_id=c.id WHERE c.id=? GROUP BY c.id",
        (case,),
    ).fetchone()
    if row and (request or row["state"] in NOTICE_STATES or row["state"] in ("INTAKE_PAUSED", "QUALITY_PAUSED")):
        state = row["state"]
        if state in ("INTAKE_PAUSED", "QUALITY_PAUSED"):
            message = preview(db, case)
        elif state == "QUALITY_CLARIFY":
            if db.execute(
                "SELECT 1 FROM sqlite_master WHERE name='max_dialogue_replies' AND type='table'"
            ).fetchone() and db.execute(
                "SELECT 1 FROM max_dialogue_replies WHERE case_id=? AND kind='intake_feedback'", (case,),
            ).fetchone():
                from .intake import quality_missing

                fields = quality_missing(db, case)
                questions = texts.question(fields, quality=True, crop=request["crop"],
                                           view=request["view"], numbered=True,
                                           differential=request.get("differential"),
                                           reproductive=request.get("reproductive"),
                                           pest_group=request.get("pest_group"), pest_organ=request.get("pest_organ"),
                                           pest_traces=request.get("pest_traces", False)) if fields else ""
                message = texts.clarification_message(questions, reproductive=request.get("reproductive"),
                                                        pest_group=request.get("pest_group"),
                                                        pest_organ=request.get("pest_organ"))
                repeated = db.execute(
                    "SELECT 1 FROM clarification_outbox WHERE case_id=? AND phase='QUALITY_CLARIFY' AND message=? "
                    "AND state IN ('API_ACK','MOCK_ACK','UNKNOWN')", (case, message),
                ).fetchone()
                if not questions or repeated:
                    state = "QUALITY_PAUSED"
                    from . import intake

                    # Preserve the ledger reason for restricted-document admission.
                    intake.pause(store, db, case, "repeated_question")
                    message = preview(db, case)
            else:
                message = request["message"]
        elif state == "QUALITY_HOLD":
            message = preview(db, case) + "\n" + _hold(db, case, state)
        else:
            message = request["message"] if request else _hold(db, case, state)
        if state == "BLOCKED":
            state, message = retry_notice(db, case)
        if state == "DELIVERY_ACCEPTED":
            from . import client_report, quality, safe_report

            delivered = db.execute(
                "SELECT r.id FROM reports r JOIN outbox o ON o.report_id=r.id "
                "WHERE r.case_id=? AND o.state='API_ACCEPTED' AND o.receipt IS NOT NULL AND "
                "EXISTS(SELECT 1 FROM max_dialogue_replies WHERE case_id=r.case_id AND kind='intake_feedback')",
                (case,),
            ).fetchone()
            if not delivered:
                return
            if safe_report.is_restricted(db, delivered["id"]):
                message = texts.TEXT["ready_restricted_pdf"]
            else:
                try:
                    result = quality.require_report(db, delivered["id"])
                    normalized = Store._checkpoint(db, case, "NORMALIZING", None)
                    message = client_report.message(normalized, result)
                except (KeyError, TypeError, ValueError):
                    message = texts.TEXT["ready_pdf"]
        db.execute(
            "INSERT OR IGNORE INTO clarification_outbox VALUES(?,?,?,?,?,'READY',NULL)",
            (case, row["revision"], state, row["identity"], message),
        )


def run_mock_once(store, transport, *, commercial_case=None):
    if type(transport) is not httpx.MockTransport:
        raise Conflict("clarification_live_transport_disabled")

    def send(recipient, text, phase):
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
    def send(recipient, text, phase):
        return transport.send_notice(recipient, text, finish_button=phase == "QUALITY_CLARIFY" and profile.isolated)

    return _run_once(store, send, case, "API_ACK", recipient=transport.recipient)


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
            "WHERE q.state='READY' AND (c.state=q.phase OR c.state='BLOCKED' AND q.phase='RECOVERY_BLOCKED') "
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
        current = pending_request(db, row["case_id"])
        if row["phase"] in ("INTAKE_PAUSED", "QUALITY_PAUSED"):
            message = preview(db, row["case_id"])
        elif row["phase"] == "QUALITY_CLARIFY":
            message = row["message"]
        elif row["phase"] == "QUALITY_HOLD":
            message = preview(db, row["case_id"]) + "\n" + _hold(db, row["case_id"], row["phase"])
        elif row["phase"] == "BLOCKED":
            _, message = retry_notice(db, row["case_id"])
        elif row["phase"] in HOLD_STATES:
            message = _hold(db, row["case_id"], row["phase"])
        elif current:
            message = current["message"]
        else:
            message = row["message"]
        # A lost response or engine crash is terminal until external reconciliation.
        db.execute(
            "UPDATE clarification_outbox SET state='UNKNOWN',message=? "
            "WHERE case_id=? AND revision=? AND phase=?", (message, *key)
        )
    try:
        message = send(row["recipient"], message, row["phase"])["message"]
        mid = message["body"]["mid"]
        if (
            str(message["recipient"]["user_id"]) != row["recipient"]
            or not valid_message_id(mid)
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
