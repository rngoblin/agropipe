"""Durable outbox with no automatic repeat after ambiguous MAX send."""

import hashlib
import secrets
from .store import Conflict, canonical
from .max_adapter import MockMAX
from .max_http import valid_message_id
from .lifecycle import audit
from . import access


BLOCKING_ATTEMPT = (
    "SELECT 1 FROM delivery_attempts t WHERE t.outbox_id=o.id AND NOT EXISTS("
    "SELECT 1 FROM admin_audit a WHERE a.action='MAX_PRE_SEND_RECOVERED' AND a.reference=t.id)"
)


READY_REPORT = (
    "SELECT o.*,r.pdf,r.digest,r.case_id FROM outbox o JOIN reports r ON r.id=o.report_id "
    "JOIN decisions d ON d.report_id=r.id AND d.action='APPROVE' "
    "JOIN cases c ON c.id=r.case_id AND c.state='DELIVERING' "
    "JOIN admissions a ON a.case_id=r.case_id AND a.identity=o.recipient "
    "JOIN grants g ON g.id=a.grant_id AND g.identity=a.identity "
    "WHERE o.state='READY' AND (?=1 OR g.expires>?) "
    "AND NOT EXISTS(SELECT 1 FROM grants blocked WHERE blocked.identity=a.identity AND blocked.revoked=1) "
    f"AND NOT EXISTS({BLOCKING_ATTEMPT})"
)


def _proof(row, receipt):
    if (
        not isinstance(receipt, dict)
        or not valid_message_id(receipt.get("mid"))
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


def run_once(store, transport, *, permit_id=None, commercial_case=None,
             commercial_profile=None, confirm_entitlement=None):
    from .max_http import MAXHTTPTransport
    from .commercial import case_filter
    from .commercial_profile import CommercialProfile

    live_commercial = commercial_case is not None and type(transport) is MAXHTTPTransport
    if type(transport) not in (MockMAX, MAXHTTPTransport) or (
        type(transport) is MAXHTTPTransport and not permit_id
    ) or (
        commercial_case is not None and not permit_id
    ):
        raise Conflict("live_max_hold")
    if live_commercial:
        if type(commercial_profile) is not CommercialProfile or not callable(confirm_entitlement):
            raise Conflict("live_max_hold")
        commercial_profile.require_runtime(store)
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
            from .budget import COMMERCIAL_SCOPES, ISOLATED_SCOPES, policy_for, require_worker_authority

            governed = bool(
                db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' "
                    "AND name IN ('public_beta_authority','closed_e2e_authority','closed_pilot_authority')"
                ).fetchone()
            )
            policy = policy_for(db) if governed else None
            if governed:
                require_worker_authority(store, db, policy, case=commercial_case,
                                         recipient=permit["recipient"])
                if (db.execute("SELECT delivery_hold FROM controls").fetchone()[0]
                        or (policy.scope in ISOLATED_SCOPES and not live_commercial)
                        or (live_commercial and (policy.scope not in COMMERCIAL_SCOPES
                                                 or policy.expires <= store.now()))):
                    return False
            if (not governed and permit["recipient"] != config["user_id"]) or permit[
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
            READY_REPORT + case_filter(db, "r.case_id", commercial_case is not None)
            + " AND (? IS NULL OR o.id=?) AND (? IS NULL OR r.case_id=?) ORDER BY r.created LIMIT 1",
            (
                int(access.mode() == "open_beta"),
                store.now(),
                permit["outbox_id"] if permit else None,
                permit["outbox_id"] if permit else None,
                commercial_case,
                commercial_case,
            ),
        ).fetchone()
        if row is None:
            return False
        if commercial_case is not None and not governed:
            raise Conflict("public_delivery_hold")
        if permit and governed:
            from .release import ACTOR, require_delivery_evidence
            from .safe_report import is_restricted

            require_delivery_evidence(store, db, row["report_id"],
                                      auto_required=type(transport) is MAXHTTPTransport,
                                      restricted_allowed=live_commercial)
            if commercial_case is not None and not is_restricted(db, row["report_id"]):
                decision = db.execute("SELECT actor FROM decisions WHERE report_id=?", (row["report_id"],)).fetchone()
                if decision[0] != ACTOR:
                    raise Conflict("commercial_release_authority_required")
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
            if live_commercial and event["category"] == "send_started":
                confirm_entitlement()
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
                if event["category"] == "send_started":
                    access.require_active(db, row["recipient"])
                    if governed:
                        current = policy_for(db)
                        require_worker_authority(store, db, current, case=commercial_case,
                                                 recipient=row["recipient"])
                        if (current.scope not in COMMERCIAL_SCOPES or current.expires <= store.now()
                                or db.execute("SELECT delivery_hold FROM controls").fetchone()[0]):
                            raise Conflict("public_delivery_hold")
                        require_delivery_evidence(store, db, row["report_id"], auto_required=True,
                                                  restricted_allowed=live_commercial)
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


def recover_before_send(store, actor, outbox_id):
    """One operator recovery when durable evidence proves MAX send never began."""
    from . import budget

    actor.require("admin")
    with store.db(write=True) as db:
        if tuple(db.execute("SELECT inference_hold,delivery_hold FROM controls").fetchone()) != (1, 1):
            raise Conflict("max_recovery_requires_both_holds")
        row = db.execute(
            "SELECT o.recipient,r.case_id,c.state FROM outbox o JOIN reports r ON r.id=o.report_id "
            "JOIN cases c ON c.id=r.case_id WHERE o.id=? AND o.state='UNKNOWN' AND o.receipt IS NULL",
            (outbox_id,),
        ).fetchone()
        if not row or row["state"] != "UNKNOWN_DELIVERY_OUTCOME":
            raise Conflict("not_unknown_delivery")
        policy = budget.policy_for(db)
        if policy.scope not in budget.ISOLATED_SCOPES:
            raise Conflict("max_recovery_scope")
        budget.require_worker_authority(store, db, policy, case=row["case_id"], recipient=row["recipient"])
        access.require_active(db, row["recipient"])
        existing = db.execute("SELECT t.id,d.status FROM delivery_attempts t "
                              "LEFT JOIN delivery_outcomes d ON d.attempt_id=t.id WHERE t.outbox_id=?",
                              (outbox_id,)).fetchall()
        if len(existing) != 1 or existing[0]["status"] != "UNKNOWN":
            raise Conflict("max_recovery_not_proven")
        attempt = existing[0]["id"]
        if (not db.execute("SELECT 1 FROM max_delivery_use WHERE attempt_id=?", (attempt,)).fetchone()
                or db.execute("SELECT 1 FROM max_upload_receipts WHERE outbox_id=?", (outbox_id,)).fetchone()
                or db.execute("SELECT 1 FROM admin_audit WHERE action='MAX_PRE_SEND_RECOVERED' AND reference=?",
                              (attempt,)).fetchone()):
            raise Conflict("max_recovery_not_proven")
        events = db.execute(
            "SELECT json_extract(reference,'$.phase'),json_extract(reference,'$.category'),"
            "json_extract(reference,'$.http_status') FROM audit WHERE case_id=? "
            "AND event='MAX_TRANSPORT_EVENT' AND json_extract(reference,'$.attempt_id')=? ORDER BY seq",
            (row["case_id"], attempt),
        ).fetchall()
        if [tuple(event) for event in events] != [("upload_url", "http_response", 200)]:
            raise Conflict("max_recovery_not_proven")
        audit(store, db, actor, "MAX_PRE_SEND_RECOVERED", attempt)
        store._audit(db, row["case_id"], "MAX_PRE_SEND_RECOVERED", attempt)
        db.execute("UPDATE outbox SET state='READY' WHERE id=?", (outbox_id,))
        db.execute("UPDATE cases SET state='DELIVERING',updated=? WHERE id=?", (store.now(), row["case_id"]))


def reconcile(store, actor, outbox_id, transport, *, commercial_case=None):
    from .commercial import is_bound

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
        if is_bound(db, row["case_id"]) != (commercial_case is not None):
            raise Conflict("delivery_scope")
        if commercial_case is not None:
            actor.require("admin")
            access.require_active(db, row["recipient"])
            if row["case_id"] != commercial_case or not db.execute(
                "SELECT 1 FROM delivery_attempts a JOIN max_delivery_use u ON u.attempt_id=a.id "
                "WHERE a.outbox_id=?", (outbox_id,),
            ).fetchone():
                raise Conflict("delivery_scope")
        _proof(row, receipt)
        db.execute(
            "UPDATE outbox SET state=?,receipt=? WHERE id=?",
            ("API_ACCEPTED" if commercial_case else "SENT", receipt["mid"], outbox_id),
        )
        db.execute(
            "UPDATE cases SET state=?,updated=? WHERE id=?",
            ("DELIVERY_ACCEPTED" if commercial_case else "SENT", store.now(), row["case_id"]),
        )
        audit(store, db, actor, "DELIVERY_RECONCILED", outbox_id + ":" + receipt["mid"])
        store._audit(db, row["case_id"], "DELIVERY_RECONCILED", outbox_id)
