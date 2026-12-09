"""Delivery-only pilot using a private backup and an existing PDF. Never calls Qwen."""

import argparse
import hashlib
from io import BytesIO
import json
import logging
import os
from pathlib import Path
import secrets
import ssl
import httpx
from pypdf import PdfReader
from .store import Store, Conflict, canonical
from . import access, lifecycle, delivery
from .max_pilot import initialize, authorize_delivery
from .max_http import MAXHTTPTransport
from .budget import summary as budget_summary


def prepare(source, target, case, pdf_path, user, bot):
    # Exclusive backup: refuses existing target; source and v6 are never mutated.
    pdf = Path(pdf_path).read_bytes()
    reader = PdfReader(BytesIO(pdf))
    if (
        len(pdf) > 5_000_000
        or len(reader.pages) != 1
        or len(reader.pages[0].images) != 4
    ):
        raise Conflict("invalid_pilot_pdf")
    result = source.checkpoint(case, "VALIDATING")
    if not result or len(result["photos"]) != 4:
        raise Conflict("validated_case_required")
    store = source.backup(Path(target))
    initialize(store, user, bot)
    actor = lifecycle.Actor("pilot-preparation", "admin")
    grant = access.issue(store, actor, user, quota=1, expires=store.now() + 7 * 86400)
    access.activate(store, grant["token"], user)
    ident = secrets.token_hex(16)
    with store.db(write=True) as db:
        if db.execute("SELECT 1 FROM admissions WHERE case_id=?", (case,)).fetchone():
            raise Conflict("case_already_bound")
        if db.execute(
            "SELECT 1 FROM outbox WHERE state IN ('READY','SENDING')"
        ).fetchone():
            raise Conflict("existing_delivery")
        db.execute("INSERT INTO admissions VALUES(?,?,?)", (case, grant["id"], user))
        revision = db.execute(
            "SELECT coalesce(max(revision),0)+1 FROM reports WHERE case_id=?", (case,)
        ).fetchone()[0]
        db.execute(
            "INSERT INTO reports VALUES(?,?,?,?,?,?,?)",
            (
                ident,
                case,
                revision,
                hashlib.sha256(pdf).hexdigest(),
                pdf,
                hashlib.sha256(canonical(result).encode()).hexdigest(),
                store.now(),
            ),
        )
        db.execute("UPDATE cases SET state='AWAITING_APPROVAL' WHERE id=?", (case,))
        db.execute("UPDATE controls SET inference_hold=1,delivery_hold=1")
        store._audit(db, case, "PILOT_EXISTING_PDF", ident)
    return {
        "report_id": ident,
        "pdf_sha256": hashlib.sha256(pdf).hexdigest(),
        "recipient": user,
        "bot_id": bot,
        "authorized": False,
    }


def status(store):
    with store.db() as db:
        return {
            "identity": dict(
                db.execute("SELECT user_id,bot_id FROM max_pilot_config").fetchone()
            ),
            "holds": dict(
                db.execute(
                    "SELECT inference_hold,delivery_hold FROM controls"
                ).fetchone()
            ),
            "deliveries": [
                dict(r)
                for r in db.execute(
                    "SELECT id,report_id,recipient,state,receipt FROM outbox"
                )
            ],
            "permits": [
                dict(r)
                for r in db.execute(
                    "SELECT p.id,p.outbox_id,p.expires,u.attempt_id FROM max_delivery_permits p LEFT JOIN max_delivery_use u ON u.permit_id=p.id"
                )
            ],
            "financial_hold": budget_summary(store)["live_hold"],
            "qwen_calls_in_this_command": 0,
            "recipient_delivery": "NOT_CONFIRMED",
        }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command", choices=["prepare", "status", "authorize", "send"])
    p.add_argument("--db", required=True)
    p.add_argument("--source-db")
    p.add_argument("--case")
    p.add_argument("--pdf")
    p.add_argument("--user-id")
    p.add_argument("--bot-id")
    p.add_argument("--report-id")
    p.add_argument("--permit-id")
    a = p.parse_args()
    try:
        if a.command == "prepare":
            result = prepare(
                Store(a.source_db), a.db, a.case, a.pdf, a.user_id, a.bot_id
            )
        else:
            store = Store(a.db)
            if a.command == "status":
                result = status(store)
            elif a.command == "authorize":
                actor = lifecycle.Actor("owner-explicit-max-delivery", "admin")
                lifecycle.decide(store, actor, a.report_id, "APPROVE")
                with store.db() as db:
                    outbox = db.execute(
                        "SELECT id FROM outbox WHERE report_id=?", (a.report_id,)
                    ).fetchone()[0]
                result = {
                    "permit_id": authorize_delivery(
                        store, actor, outbox, expires=store.now() + 3600
                    ),
                    "max_messages": 1,
                }
            else:
                if not a.permit_id:
                    raise Conflict("permit_required")
                token = os.environ.get("AGROSCAN_V7_MAX_BOT_TOKEN")
                if not token:
                    raise Conflict("credential_missing")
                with store.db() as db:
                    config = db.execute("SELECT * FROM max_pilot_config").fetchone()
                    permit = db.execute(
                        "SELECT 1 FROM max_delivery_permits p WHERE id=? AND expires>? AND NOT EXISTS(SELECT 1 FROM max_delivery_use u WHERE u.permit_id=p.id)",
                        (a.permit_id, store.now()),
                    ).fetchone()
                if not permit:
                    raise Conflict("permit_unavailable")
                # This process has no HTTP debug/info logging or production imports.
                for name in ("httpx", "httpcore"):
                    logging.getLogger(name).setLevel(logging.CRITICAL)
                trust = ssl.create_default_context(
                    cafile=os.environ.get("AGROSCAN_V7_MAX_CA_BUNDLE")
                )
                with httpx.Client(verify=trust, trust_env=False) as client:
                    transport = MAXHTTPTransport(
                        token,
                        client=client,
                        media_hosts={"fu.oneme.ru", "omu.okcdn.ru"},
                        recipient=config["user_id"],
                        settle_seconds=float(
                            os.environ.get("AGROSCAN_V7_MAX_SETTLE_SECONDS", "10")
                        ),
                        readiness_timeout=float(
                            os.environ.get("AGROSCAN_V7_MAX_READINESS_TIMEOUT", "30")
                        ),
                        initial_backoff=float(
                            os.environ.get("AGROSCAN_V7_MAX_INITIAL_BACKOFF", "1")
                        ),
                        max_backoff=float(
                            os.environ.get("AGROSCAN_V7_MAX_MAX_BACKOFF", "5")
                        ),
                    )
                    me = transport._json("GET", "/me")
                    if (
                        str(me.get("user_id")) != config["bot_id"]
                        or me.get("is_bot") is not True
                    ):
                        raise Conflict("wrong_bot")
                    delivery.recover(store)
                    delivery.run_once(store, transport, permit_id=a.permit_id)
                result = status(store)
        print(json.dumps(result, ensure_ascii=False))
    except Exception:
        # Never print exception chains carrying URLs, headers or credentials.
        print(
            json.dumps(
                {
                    "decision": "STOP",
                    "reason": "pilot_failed_inspect_status",
                    "automatic_retry": False,
                }
            )
        )
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
