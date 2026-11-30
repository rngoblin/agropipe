"""Durable outbox with no automatic repeat after ambiguous MAX send."""

import hashlib
import re
import secrets
from .store import Conflict, canonical
from .max_adapter import MockMAX
from .lifecycle import audit
from . import access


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


def run_once(store, transport, *, permit_id=None):
    from .max_http import MAXHTTPTransport

    if type(transport) not in (MockMAX, MAXHTTPTransport) or (
        type(transport) is MAXHTTPTransport and not permit_id
    ):
        raise Conflict("live_max_hold")
    with store.db(write=True) as db:
        permit = None
        if permit_id:
            permit = db.execute(
                "SELECT p.* FROM max_delivery_permits p WHERE p.id=? AND p.expires>? AND NOT EXISTS(SELECT 1 FROM max_delivery_use u WHERE u.permit_id=p.id)",
                (permit_id, store.now()),
            ).fetchone()
            if not permit:
                return False
            config = db.execute("SELECT * FROM max_pilot_config").fetchone()
            from .budget import policy_for, _public_gate

            public = bool(
                db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='public_beta_authority'"
                ).fetchone()
            )
            policy = policy_for(db) if public else None
            if public:
                _public_gate(store, db, policy)
                if db.execute("SELECT delivery_hold FROM controls").fetchone()[0]:
                    return False
            if (not public and permit["recipient"] != config["user_id"]) or permit[
                "bot_id"
            ] != config["bot_id"]:
                raise Conflict("permit_scope")
            if (
                type(transport) is MAXHTTPTransport
                and transport.recipient != permit["recipient"]
            ):
                raise Conflict("permit_scope")
        if (
            not permit
            and db.execute("SELECT delivery_hold FROM controls").fetchone()[0]
        ):
            return False
        row = db.execute(
            "SELECT o.*,r.pdf,r.digest,r.case_id FROM outbox o JOIN reports r ON r.id=o.report_id "
            "JOIN admissions a ON a.case_id=r.case_id JOIN grants g ON g.id=a.grant_id "
            "WHERE o.state='READY' AND (?=1 OR (g.revoked=0 AND g.expires>?)) AND (? IS NULL OR o.id=?) ORDER BY r.created LIMIT 1",
            (
                int(access.mode() == "open_beta"),
                store.now(),
                permit["outbox_id"] if permit else None,
                permit["outbox_id"] if permit else None,
            ),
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
            or (
                access.mode() != "open_beta"
                and (grant["revoked"] or grant["expires"] <= store.now())
            )
        ):
            raise Conflict("delivery_gate_closed")
        if hashlib.sha256(row["pdf"]).hexdigest() != row["digest"]:
            raise Conflict("report_integrity")
        if permit and (
            row["digest"] != permit["digest"] or row["recipient"] != permit["recipient"]
        ):
            raise Conflict("permit_scope")
        lease = secrets.token_hex(24)
        attempt = secrets.token_hex(16)
        db.execute(
            "UPDATE outbox SET state='SENDING',lease=?,deadline=? WHERE id=?",
            (lease, store.now() + (180 if permit else 60), row["id"]),
        )
        db.execute(
            "INSERT INTO delivery_attempts VALUES(?,?,?,?)",
            (attempt, row["id"], lease, store.now()),
        )
        if permit:
            db.execute("INSERT INTO max_delivery_use VALUES(?,?)", (permit_id, attempt))
        store._audit(db, row["case_id"], "DELIVERY_DISPATCHED", attempt)
    receipt = None
    if permit and type(transport) is MAXHTTPTransport:

        def persist_upload(operation, token, digest):
            with store.db(write=True) as db:
                live = db.execute(
                    "SELECT * FROM outbox WHERE id=?", (operation,)
                ).fetchone()
                if (
                    not live
                    or live["lease"] != lease
                    or live["deadline"] <= store.now()
                ):
                    raise Conflict("stale_delivery_lease")
                db.execute(
                    "INSERT INTO max_upload_receipts VALUES(?,?,?,?)",
                    (operation, token, digest, store.now()),
                )

        def persist_event(operation, event):
            with store.db(write=True) as db:
                live = db.execute(
                    "SELECT * FROM outbox WHERE id=?", (operation,)
                ).fetchone()
                if (
                    not live
                    or live["lease"] != lease
                    or live["deadline"] <= store.now()
                ):
                    raise Conflict("stale_delivery_lease")
                store._audit(
                    db,
                    row["case_id"],
                    "MAX_TRANSPORT_EVENT",
                    canonical({"attempt_id": attempt, **event}),
                )

        transport.on_upload = persist_upload
        transport.on_event = persist_event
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
        state = ("API_ACCEPTED" if permit else "SENT") if receipt else "UNKNOWN"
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
                ("DELIVERY_ACCEPTED" if permit else "SENT")
                if receipt
                else "UNKNOWN_DELIVERY_OUTCOME",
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
