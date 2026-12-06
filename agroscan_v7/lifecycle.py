"""Schema v3 and authenticated application commands; no network side effects."""

from dataclasses import dataclass
import secrets
from .store import Conflict

SCHEMA = [
    """CREATE TABLE controls(id INTEGER PRIMARY KEY CHECK(id=1), inference_hold INTEGER NOT NULL, delivery_hold INTEGER NOT NULL)""",
    "INSERT INTO controls VALUES(1,0,1)",
    """CREATE TABLE admin_audit(seq INTEGER PRIMARY KEY, actor TEXT NOT NULL, action TEXT NOT NULL, reference TEXT NOT NULL, occurred REAL NOT NULL)""",
    """CREATE TABLE grants(id TEXT PRIMARY KEY, verifier TEXT NOT NULL UNIQUE, identity TEXT NOT NULL,
       expires REAL NOT NULL, quota INTEGER NOT NULL, activated INTEGER NOT NULL DEFAULT 0, revoked INTEGER NOT NULL DEFAULT 0)""",
    """CREATE TABLE admissions(case_id TEXT PRIMARY KEY REFERENCES cases(id), grant_id TEXT NOT NULL REFERENCES grants(id), identity TEXT NOT NULL)""",
    """CREATE TABLE ingress(event_id TEXT PRIMARY KEY, digest TEXT NOT NULL, case_id TEXT NOT NULL UNIQUE REFERENCES cases(id))""",
    """CREATE TABLE reports(id TEXT PRIMARY KEY, case_id TEXT NOT NULL REFERENCES cases(id), revision INTEGER NOT NULL,
       digest TEXT NOT NULL, pdf BLOB NOT NULL, evidence_digest TEXT NOT NULL, created REAL NOT NULL, UNIQUE(case_id,revision))""",
    """CREATE TABLE decisions(report_id TEXT PRIMARY KEY REFERENCES reports(id), actor TEXT NOT NULL, action TEXT NOT NULL, occurred REAL NOT NULL)""",
    """CREATE TABLE outbox(id TEXT PRIMARY KEY, report_id TEXT NOT NULL UNIQUE REFERENCES reports(id), recipient TEXT NOT NULL,
       state TEXT NOT NULL, lease TEXT, deadline REAL, receipt TEXT)""",
    """CREATE TABLE delivery_attempts(id TEXT PRIMARY KEY, outbox_id TEXT NOT NULL REFERENCES outbox(id), lease TEXT NOT NULL UNIQUE, started REAL NOT NULL)""",
    """CREATE TABLE delivery_outcomes(attempt_id TEXT PRIMARY KEY REFERENCES delivery_attempts(id), status TEXT NOT NULL, receipt TEXT, occurred REAL NOT NULL)""",
    """CREATE TABLE worker_status(name TEXT PRIMARY KEY, last_seen REAL NOT NULL, phase TEXT NOT NULL)""",
]
for table in (
    "admin_audit",
    "admissions",
    "ingress",
    "reports",
    "decisions",
    "delivery_attempts",
    "delivery_outcomes",
):
    for verb in ("UPDATE", "DELETE"):
        SCHEMA.append(
            f"CREATE TRIGGER {table}_no_{verb.lower()} BEFORE {verb} ON {table} BEGIN SELECT RAISE(ABORT,'immutable'); END"
        )


@dataclass(frozen=True)
class Actor:
    name: str
    role: str

    def require(self, role="operator"):
        if (
            not self.name
            or len(self.name) > 80
            or self.role not in ("operator", "admin")
            or (role == "admin" and self.role != "admin")
        ):
            raise Conflict("operator_forbidden")


def audit(store, db, actor, action, reference):
    actor.require()
    db.execute(
        "INSERT INTO admin_audit(actor,action,reference,occurred) VALUES(?,?,?,?)",
        (actor.name, action, reference, store.now()),
    )


def controls(store):
    with store.db() as db:
        return dict(
            db.execute("SELECT inference_hold,delivery_hold FROM controls").fetchone()
        )


def set_hold(store, actor, kind, enabled):
    actor.require("admin")
    if kind not in ("inference", "delivery") or type(enabled) is not bool:
        raise Conflict("invalid_control")
    with store.db(write=True) as db:
        db.execute(f"UPDATE controls SET {kind}_hold=? WHERE id=1", (int(enabled),))
        audit(store, db, actor, "HOLD_CHANGED", kind + ":" + str(enabled))
    # These pause offline operations only; neither enables live transport/spending.


def decide(store, actor, report_id, action, *, qualification=None):
    from .commercial import is_bound
    from .release import ACTOR

    actor.require()
    if action not in ("APPROVE", "REJECT"):
        raise Conflict("invalid_decision")
    with store.db(write=True) as db:
        report = db.execute("SELECT * FROM reports WHERE id=?", (report_id,)).fetchone()
        if report is None:
            raise Conflict("report_missing")
        if (
            action == "APPROVE" and is_bound(db, report["case_id"])
            and (qualification is None or actor.name != ACTOR)
        ):
            raise Conflict("commercial_release_authority_required")
        old = db.execute(
            "SELECT action FROM decisions WHERE report_id=?", (report_id,)
        ).fetchone()
        if old:
            if old["action"] == action:
                return
            raise Conflict("decision_conflict")
        state = db.execute(
            "SELECT state FROM cases WHERE id=?", (report["case_id"],)
        ).fetchone()[0]
        current = db.execute(
            "SELECT id FROM reports WHERE case_id=? ORDER BY revision DESC LIMIT 1",
            (report["case_id"],),
        ).fetchone()[0]
        if current != report_id or state != "AWAITING_APPROVAL":
            raise Conflict("approval_state_conflict")
        recipient = db.execute(
            "SELECT identity FROM admissions WHERE case_id=?", (report["case_id"],)
        ).fetchone()
        if action == "APPROVE" and recipient is None:
            raise Conflict("client_binding_missing")
        reference = report_id
        if qualification is not None:
            if action != "APPROVE":
                raise Conflict("invalid_automatic_decision")
            reference = report_id + ":" + qualification(db, report, recipient[0])
        _record_decision(store, db, actor, report_id, report["case_id"], recipient[0] if recipient else None, action)
        audit(store, db, actor, "AUTO_APPROVE" if qualification else action, reference)


def _record_decision(store, db, actor, report_id, case, recipient, action):
    db.execute("INSERT INTO decisions VALUES(?,?,?,?)", (report_id, actor.name, action, store.now()))
    if action == "APPROVE":
        db.execute("INSERT INTO outbox VALUES(?,?,?,?,NULL,NULL,NULL)",
                   (secrets.token_hex(16), report_id, recipient, "READY"))
    db.execute("UPDATE cases SET state=?,updated=? WHERE id=?",
               ("DELIVERING" if action == "APPROVE" else "REJECTED", store.now(), case))


def revise(store, actor, case):
    """New report revision from immutable evidence; corrections require a new case."""
    actor.require()
    with store.db(write=True) as db:
        row = db.execute("SELECT state FROM cases WHERE id=?", (case,)).fetchone()
        if not row or row[0] != "REJECTED":
            raise Conflict("revision_requires_rejection")
        job = db.execute(
            "SELECT * FROM jobs WHERE case_id=? AND stage='RENDERING'", (case,)
        ).fetchone()
        if not job or job["attempts"] >= job["max_attempts"]:
            raise Conflict("render_attempt_limit")
        db.execute(
            "UPDATE jobs SET state='READY',available=? WHERE id=?",
            (store.now(), job["id"]),
        )
        db.execute(
            "UPDATE cases SET state='RENDERING',updated=? WHERE id=?",
            (store.now(), case),
        )
        audit(store, db, actor, "REVISION_REQUESTED", case)


def retry_local(store, actor, case):
    actor.require()
    with store.db(write=True) as db:
        row = db.execute("SELECT state FROM cases WHERE id=?", (case,)).fetchone()
        if not row or row[0] not in ("BLOCKED", "FAILED"):
            raise Conflict("unsafe_retry")
        job = db.execute(
            "SELECT * FROM jobs WHERE case_id=? AND state='FAILED' ORDER BY rowid DESC LIMIT 1",
            (case,),
        ).fetchone()
        if not job or job["attempts"] >= job["max_attempts"]:
            raise Conflict("attempt_limit")
        if db.execute(
            "SELECT 1 FROM provider_calls WHERE job_id=?", (job["id"],)
        ).fetchone():
            raise Conflict("provider_reconciliation_required")
        db.execute(
            "UPDATE jobs SET state='READY',available=? WHERE id=?",
            (store.now(), job["id"]),
        )
        db.execute(
            "UPDATE cases SET state='RETRY_WAIT',updated=? WHERE id=?",
            (store.now(), case),
        )
        audit(store, db, actor, "SAFE_RETRY", case)
