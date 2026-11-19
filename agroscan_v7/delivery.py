"""Durable outbox with no automatic repeat after ambiguous MAX send."""

import hashlib
import re
import secrets
from .store import Conflict
from .max_adapter import MockMAX
from .lifecycle import audit


def _proof(row, receipt):
    if (
        not isinstance(receipt, dict)
        or not isinstance(receipt.get("mid"), str)
        or not re.fullmatch(r"[A-Za-z0-9_-]{1,160}", receipt["mid"])
        or receipt.get("recipient") != row["recipient"]
        or receipt.get("digest") != row["digest"]
    ):
        raise Conflict("delivery_receipt_mismatch")


def recover(store):
    with store.db(write=True) as db:
        rows = db.execute(
            "SELECT * FROM outbox WHERE state='SENDING' AND deadline<=?", (store.now(),)
        ).fetchall()
        for row in rows:
            attempt = db.execute(
                "SELECT id FROM delivery_attempts WHERE lease=?", (row["lease"],)
            ).fetchone()[0]
            db.execute(
                "INSERT INTO delivery_outcomes VALUES(?,?,NULL,?)",
                (attempt, "UNKNOWN", store.now()),
            )
            db.execute(
                "UPDATE outbox SET state='UNKNOWN',lease=NULL,deadline=NULL WHERE id=?",
                (row["id"],),
            )
            case = db.execute(
                "SELECT case_id FROM reports WHERE id=?", (row["report_id"],)
            ).fetchone()[0]
            db.execute(
                "UPDATE cases SET state='UNKNOWN_DELIVERY_OUTCOME',updated=? WHERE id=?",
                (store.now(), case),
            )
            store._audit(db, case, "DELIVERY_UNKNOWN", attempt)
        return len(rows)


def run_once(store, transport):
    if type(transport) is not MockMAX:
        raise Conflict("live_max_hold")
    with store.db(write=True) as db:
        if db.execute("SELECT delivery_hold FROM controls").fetchone()[0]:
            return False
        row = db.execute(
            "SELECT o.*,r.pdf,r.digest,r.case_id FROM outbox o JOIN reports r ON r.id=o.report_id "
            "JOIN admissions a ON a.case_id=r.case_id JOIN grants g ON g.id=a.grant_id "
            "WHERE o.state='READY' AND g.revoked=0 AND g.expires>? ORDER BY r.created LIMIT 1",
            (store.now(),),
        ).fetchone()
        if row is None:
            return False
        approved = db.execute(
            "SELECT 1 FROM decisions WHERE report_id=? AND action='APPROVE'",
            (row["report_id"],),
        ).fetchone()
        case = db.execute(
            "SELECT state FROM cases WHERE id=?", (row["case_id"],)
        ).fetchone()
        grant = db.execute(
            "SELECT g.* FROM grants g JOIN admissions a ON a.grant_id=g.id WHERE a.case_id=?",
            (row["case_id"],),
        ).fetchone()
        if (
            not approved
            or case[0] != "DELIVERING"
            or not grant
            or grant["revoked"]
            or grant["expires"] <= store.now()
        ):
            raise Conflict("delivery_gate_closed")
        if hashlib.sha256(row["pdf"]).hexdigest() != row["digest"]:
            raise Conflict("report_integrity")
        lease = secrets.token_hex(24)
        attempt = secrets.token_hex(16)
        db.execute(
            "UPDATE outbox SET state='SENDING',lease=?,deadline=? WHERE id=?",
            (lease, store.now() + 60, row["id"]),
        )
        db.execute(
            "INSERT INTO delivery_attempts VALUES(?,?,?,?)",
            (attempt, row["id"], lease, store.now()),
        )
        store._audit(db, row["case_id"], "DELIVERY_DISPATCHED", attempt)
    receipt = None
    try:
        ack = transport.send_pdf(row["id"], row["recipient"], row["pdf"])
        receipt = transport.receipt(row["id"])
        _proof(row, receipt)
        if (
            str(ack["message"]["recipient"]["user_id"]) != row["recipient"]
            or ack["message"]["body"]["mid"] != receipt["mid"]
        ):
            raise Conflict("invalid_ack")
    except Exception:
        receipt = None
    with store.db(write=True) as db:
        live = db.execute("SELECT * FROM outbox WHERE id=?", (row["id"],)).fetchone()
        if (
            live["state"] != "SENDING"
            or live["lease"] != lease
            or live["deadline"] <= store.now()
        ):
            raise Conflict("stale_delivery_lease")
        state = "SENT" if receipt else "UNKNOWN"
        db.execute(
            "INSERT INTO delivery_outcomes VALUES(?,?,?,?)",
            (attempt, state, receipt["mid"] if receipt else None, store.now()),
        )
        db.execute(
            "UPDATE outbox SET state=?,receipt=?,lease=NULL,deadline=NULL WHERE id=?",
            (state, receipt["mid"] if receipt else None, row["id"]),
        )
        db.execute(
            "UPDATE cases SET state=?,updated=? WHERE id=?",
            (
                "SENT" if receipt else "UNKNOWN_DELIVERY_OUTCOME",
                store.now(),
                row["case_id"],
            ),
        )
        store._audit(db, row["case_id"], "DELIVERY_" + state, attempt)
    return True


def reconcile(store, actor, outbox_id, transport):
    actor.require()
    if type(transport) is not MockMAX:
        raise Conflict("live_max_hold")
    receipt = transport.receipt(outbox_id)
    with store.db(write=True) as db:
        row = db.execute(
            "SELECT o.*,r.digest,r.case_id FROM outbox o JOIN reports r ON r.id=o.report_id WHERE o.id=?",
            (outbox_id,),
        ).fetchone()
        if not row or row["state"] != "UNKNOWN":
            raise Conflict("not_unknown_delivery")
        _proof(row, receipt)
        db.execute(
            "UPDATE outbox SET state='SENT',receipt=? WHERE id=?",
            (receipt["mid"], outbox_id),
        )
        db.execute(
            "UPDATE cases SET state='SENT',updated=? WHERE id=?",
            (store.now(), row["case_id"]),
        )
        audit(store, db, actor, "DELIVERY_RECONCILED", outbox_id + ":" + receipt["mid"])
        store._audit(db, row["case_id"], "DELIVERY_RECONCILED", outbox_id)
