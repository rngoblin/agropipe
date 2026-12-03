"""Durable clarification intents and an offline-only MAX wire runner."""

import re

import httpx

from . import access
from .intake import pending_request
from .max_http import API
from .store import Conflict


def migrate(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS clarification_outbox("
        "case_id TEXT NOT NULL REFERENCES cases(id), revision INTEGER NOT NULL,"
        "phase TEXT NOT NULL, recipient TEXT NOT NULL, message TEXT NOT NULL,"
        "state TEXT NOT NULL, mid TEXT, PRIMARY KEY(case_id,revision,phase))"
    )


def prepare(db, case):
    request = pending_request(db, case)
    if not request:
        return
    row = db.execute(
        "SELECT c.state,a.identity,coalesce(max(r.revision),0) AS revision "
        "FROM cases c JOIN admissions a ON a.case_id=c.id "
        "LEFT JOIN intake_revisions r ON r.case_id=c.id WHERE c.id=? GROUP BY c.id",
        (case,),
    ).fetchone()
    if row:
        db.execute(
            "INSERT OR IGNORE INTO clarification_outbox VALUES(?,?,?,?,?,'READY',NULL)",
            (case, row["revision"], row["state"], row["identity"], request["message"]),
        )


def run_mock_once(store, transport):
    if type(transport) is not httpx.MockTransport:
        raise Conflict("clarification_live_transport_disabled")
    with store.db(write=True) as db:
        row = db.execute(
            "SELECT q.* FROM clarification_outbox q JOIN cases c ON c.id=q.case_id "
            "JOIN admissions a ON a.case_id=c.id AND a.identity=q.recipient "
            "JOIN grants g ON g.id=a.grant_id AND g.identity=a.identity "
            "WHERE q.state='READY' AND c.state=q.phase "
            "AND (?=1 OR g.expires>?) "
            "AND coalesce((SELECT max(revision) FROM intake_revisions WHERE case_id=c.id),0)=q.revision "
            "AND NOT EXISTS(SELECT 1 FROM grants g WHERE g.identity=q.recipient AND g.revoked=1) "
            "ORDER BY q.rowid LIMIT 1", (int(access.mode() == "open_beta"), store.now())
        ).fetchone()
        if not row:
            return False
        access.require_active(db, row["recipient"])
        key = (row["case_id"], row["revision"], row["phase"])
        # A lost response or engine crash is terminal until external reconciliation.
        db.execute(
            "UPDATE clarification_outbox SET state='UNKNOWN' WHERE case_id=? AND revision=? AND phase=?", key
        )
    try:
        with httpx.Client(transport=transport, follow_redirects=False, trust_env=False, timeout=5) as client:
            result = client.post(
                API + "/messages", params={"user_id": row["recipient"]}, json={"text": row["message"]}
            )
            result.raise_for_status()
            message = result.json()["message"]
        mid = message["body"]["mid"]
        if (
            str(message["recipient"]["user_id"]) != row["recipient"]
            or not isinstance(mid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,160}", mid)
        ):
            return True
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        return True
    with store.db(write=True) as db:
        db.execute(
            "UPDATE clarification_outbox SET state='MOCK_ACK',mid=? "
            "WHERE case_id=? AND revision=? AND phase=? AND state='UNKNOWN'", (mid, *key)
        )
    return True
