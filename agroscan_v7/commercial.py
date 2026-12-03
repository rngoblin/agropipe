"""Versioned CRM transport and an isolated commercial executor."""

import base64
import hashlib
import json
import re
from dataclasses import dataclass

import httpx

from . import access
from .store import Conflict, canonical

VERSION = "agro.v7.crm/v1"
BASE = "https://crm.invalid/api/agroscan-v1.php"
PRODUCTION_BASE = "https://agroscan.pro/api/agroscan-v1.php"
STATES = {
    "INTAKE_CLARIFY": "CLARIFY",
    "QUALITY_CLARIFY": "CLARIFY",
    "QUALITY_INPUT_RECEIVED": "CLARIFY",
    "QUALITY_HOLD": "HOLD",
    "AWAITING_APPROVAL": "AWAITING_AUTHORITY",
    "UNKNOWN_PROVIDER_OUTCOME": "HOLD",
    "UNKNOWN_DELIVERY_OUTCOME": "DELIVERY_UNKNOWN",
    "DELIVERY_ACCEPTED": "DELIVERED",
    "REJECTED": "REJECTED",
    "BLOCKED": "HOLD",
    "FAILED": "HOLD",
}


def migrate(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS commercial_cases("
        "case_id TEXT PRIMARY KEY REFERENCES admissions(case_id), company TEXT NOT NULL,"
        "employee TEXT NOT NULL, bot TEXT NOT NULL,"
        "remote_id TEXT, charged INTEGER NOT NULL DEFAULT 0, sequence INTEGER NOT NULL DEFAULT 0,"
        "synced TEXT, pending TEXT, error TEXT, retry_at REAL NOT NULL DEFAULT 0,"
        "failures INTEGER NOT NULL DEFAULT 0)"
    )
    db.execute(
        "CREATE TRIGGER IF NOT EXISTS commercial_binding_immutable "
        "BEFORE UPDATE OF case_id,company,employee,bot ON commercial_cases "
        "BEGIN SELECT RAISE(ABORT,'immutable'); END"
    )
    db.execute(
        "CREATE TRIGGER IF NOT EXISTS commercial_binding_no_delete BEFORE DELETE ON commercial_cases "
        "BEGIN SELECT RAISE(ABORT,'immutable'); END"
    )


def has_registry(db):
    return bool(db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='commercial_cases'"
    ).fetchone())


def case_filter(db, column, enabled, *, require_charge=True):
    """Keep normal executors away from cases requiring CRM authorization."""
    if not has_registry(db):
        return " AND 0" if enabled else ""
    predicate = "EXISTS" if enabled else "NOT EXISTS"
    charged = " AND cc.charged=1" if enabled and require_charge else ""
    if enabled:
        charged += " AND cc.error IS NULL"
    return (
        f" AND {predicate}(SELECT 1 FROM commercial_cases cc "
        f"WHERE cc.case_id={column}{charged})"
    )


def reference(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", value):
        raise ValueError("invalid_reference")
    return value


@dataclass(frozen=True)
class Entitlement:
    company: str
    employee: str
    plan: str
    remaining: int
    expires: int | None


class CRM:
    def __init__(self, transport):
        if type(transport) is not httpx.MockTransport:
            raise Conflict("commercial_live_transport_disabled")
        self._transport = transport
        self._token = None

    @property
    def live(self):
        return self._token is not None

    @classmethod
    def for_deployment(cls, token_file):
        from .private_files import private_read

        try:
            token = private_read(token_file, 129).decode("ascii").removesuffix("\n")
            if not re.fullmatch(r"[a-zA-Z0-9_-]{43,128}", token):
                raise ValueError()
        except (OSError, ValueError, TypeError):
            raise Conflict("crm_credentials_invalid") from None
        obj = object.__new__(cls)
        obj._transport, obj._token = None, token
        return obj

    @classmethod
    def from_profile(cls, path):
        from .private_files import private_read
        from .provider import strict_json

        try:
            config = strict_json(private_read(path, 4096))
            if (set(config) != {"schema", "endpoint", "token_file"}
                    or config["schema"] != VERSION or config["endpoint"] != PRODUCTION_BASE):
                raise ValueError()
            return cls.for_deployment(config["token_file"])
        except (OSError, ValueError, TypeError, KeyError):
            raise Conflict("crm_profile_invalid") from None

    def request(self, method, path, body, *, key=None):
        if not (
            (method == "POST" and path == "?resource=entitlement")
            or (method == "PUT" and re.fullmatch(r"\?resource=case&key=[a-f0-9]{32}", path))
        ):
            raise Conflict("crm_operation_invalid")
        headers = {"Accept-Encoding": "identity"}
        if key:
            headers["Idempotency-Key"] = key
        if self.live:
            headers["Authorization"] = "Bearer " + self._token
        try:
            with httpx.Client(
                transport=httpx.HTTPTransport(retries=0, trust_env=False) if self.live else self._transport,
                trust_env=False, follow_redirects=False, timeout=5,
            ) as client, client.stream(
                method, (PRODUCTION_BASE if self.live else BASE) + path,
                json={"schema": VERSION, **body}, headers=headers,
            ) as reply:
                if reply.status_code in (403, 404):
                    raise Conflict("crm_access_denied")
                if reply.status_code == 422:
                    raise Conflict("crm_quota_exhausted")
                if reply.status_code == 409:
                    raise Conflict("crm_sync_conflict")
                reply.raise_for_status()
                if reply.headers.get("content-encoding", "identity") != "identity":
                    raise ValueError()
                raw = bytearray()
                for chunk in reply.iter_bytes():
                    if len(raw) + len(chunk) > 32768:
                        raise ValueError()
                    raw.extend(chunk)
            data = json.loads(raw)
            if type(data) is not dict or data.get("schema") != VERSION:
                raise ValueError()
            return data
        except Conflict:
            raise
        except (httpx.HTTPError, ValueError):
            raise Conflict("crm_unavailable") from None

    def resolve(self, bot, subject, now):
        data = self.request("POST", "?resource=entitlement", {
            "bot": reference(bot), "max_user": access.identity(subject),
        })
        try:
            expires = data["expires_at"]
            if data["state"] != "ACTIVE" or (type(expires) is int and expires <= now):
                raise Conflict("crm_access_denied")
            if (expires is not None and type(expires) is not int
                    or type(data["remaining"]) is not int or data["remaining"] < 0):
                raise ValueError()
            return Entitlement(
                reference(data["company"]), reference(data["employee"]),
                reference(data["plan"]), data["remaining"], expires,
            )
        except Conflict:
            raise
        except (KeyError, ValueError, TypeError):
            raise Conflict("crm_unavailable") from None


def binding_for(db, case):
    return db.execute(
        "SELECT cc.*,a.identity FROM commercial_cases cc JOIN admissions a ON a.case_id=cc.case_id "
        "WHERE cc.case_id=?", (case,),
    ).fetchone()


def is_bound(db, case):
    return has_registry(db) and bool(binding_for(db, case))


def require_binding(db, case, entitlement, bot, subject):
    row = binding_for(db, case)
    if not row or (row["company"], row["employee"], row["bot"], row["identity"]) != (
        entitlement.company, entitlement.employee, bot, subject,
    ):
        raise Conflict("intake_case_unavailable")
    return row


def bind(db, case, entitlement, bot, subject):
    db.execute(
        "INSERT OR IGNORE INTO commercial_cases(case_id,company,employee,bot) VALUES(?,?,?,?)",
        (case, entitlement.company, entitlement.employee, bot),
    )
    require_binding(db, case, entitlement, bot, subject)


def overview(db, now):
    rows = db.execute(
        "SELECT c.state,count(*) AS count,max(?-c.created) AS oldest_age_seconds,"
        "avg(c.updated-c.created) AS mean_elapsed_seconds "
        "FROM commercial_cases cc JOIN cases c ON c.id=cc.case_id GROUP BY c.state", (now,),
    )
    return {
        "mode": "mock_only",
        "states": [dict(row) for row in rows],
        "queue": [dict(row) for row in db.execute(
            "SELECT j.stage,j.state,count(*) AS count,max(max(?,j.available)-j.available) AS oldest_wait_seconds "
            "FROM commercial_cases cc JOIN jobs j ON j.case_id=cc.case_id "
            "WHERE j.state IN ('READY','RUNNING','WAITING_INPUT','UNKNOWN','FAILED') "
            "GROUP BY j.stage,j.state", (now,),
        )],
        "crm_errors": [dict(row) for row in db.execute(
            "SELECT error,count(*) AS count FROM commercial_cases WHERE error IS NOT NULL GROUP BY error"
        )],
        "crm_pending": db.execute("SELECT count(*) FROM commercial_cases WHERE pending IS NOT NULL").fetchone()[0],
        "crm_charged": db.execute("SELECT count(*) FROM commercial_cases WHERE charged=1").fetchone()[0],
        "provider_outcomes": [dict(row) for row in db.execute(
            "SELECT s.status,s.category,count(*) AS count FROM commercial_cases cc "
            "JOIN jobs j ON j.case_id=cc.case_id JOIN call_settlements s ON s.job_id=j.id GROUP BY s.status,s.category"
        )],
        "provider_cost": [dict(row) for row in db.execute(
            "SELECT p.currency,sum(CASE WHEN s.status='REPORTED' THEN s.actual_micro ELSE 0 END) AS reported_micro,"
            "sum(CASE WHEN s.status='REPORTED' THEN 0 ELSE max(p.reserved_micro,coalesce(s.actual_micro,0)) END)"
            " AS unconfirmed_exposure_micro,count(*) AS calls FROM commercial_cases cc "
            "JOIN jobs j ON j.case_id=cc.case_id JOIN provider_calls p ON p.job_id=j.id "
            "LEFT JOIN call_settlements s ON s.job_id=p.job_id GROUP BY p.currency"
        )],
    }


def _wire_status(case, charged):
    state = case["state"]
    if state == "RECEIVED":
        return "RUNNING"
    if state in ("NORMALIZING", "OBSERVING", "REASONING", "VALIDATING", "RENDERING",
                 "DELIVERING", "RETRY_WAIT"):
        return "RUNNING" if not charged or not case["has_report"] else "AWAITING_AUTHORITY"
    return STATES.get(state, "HOLD")


def _inference_authorized(store, db):
    from . import budget

    if db.execute("SELECT inference_hold FROM controls").fetchone()[0]:
        return False
    try:
        policy = budget.policy_for(db)
        if policy.scope != "public_beta":
            return False
        budget._public_gate(store, db, policy)
    except budget.FinancialHold:
        return False
    return True


def _update(store, case, crm):
    """Persist the exact operation before transport; even a lost ACK keeps its key."""
    with store.db(write=True) as db:
        row = binding_for(db, case)
        if not row or row["retry_at"] > store.now():
            return False
        access.require_active(db, row["identity"])
        current = db.execute(
            "SELECT c.state,coalesce(max(i.revision),0) AS revision,"
            "EXISTS(SELECT 1 FROM reports r WHERE r.case_id=c.id) AS has_report "
            "FROM cases c LEFT JOIN intake_revisions i ON i.case_id=c.id "
            "WHERE c.id=? GROUP BY c.id", (case,),
        ).fetchone()
        if not row["pending"]:
            status = _wire_status(current, row["charged"])
            if status == "RUNNING" and not row["charged"] and not _inference_authorized(store, db):
                status = "QUEUED"
            document = {"status": status, "revision": current["revision"],
                        "charge": bool(row["charged"] or status == "RUNNING")}
            if status == "DELIVERED":
                delivered = db.execute(
                    "SELECT r.id,r.digest FROM reports r JOIN outbox o ON r.id=o.report_id "
                    "WHERE r.case_id=? AND o.state='API_ACCEPTED' AND o.receipt IS NOT NULL", (case,),
                ).fetchone()
                if not delivered:
                    raise Conflict("crm_delivery_unconfirmed")
                document["report"] = {"id": delivered["id"], "sha256": delivered["digest"]}
            pending = canonical(document)
            if pending == row["synced"]:
                return False
            sequence = row["sequence"] + 1
            db.execute("UPDATE commercial_cases SET sequence=?,pending=? WHERE case_id=?",
                       (sequence, pending, case))
        else:
            pending, sequence = row["pending"], row["sequence"]
            document = json.loads(pending)
            if document["charge"] and not row["charged"] and not _inference_authorized(store, db):
                return False
        payload = {
            "company": row["company"], "employee": row["employee"], "bot": row["bot"],
            "max_user": row["identity"], "sequence": sequence, **document,
        }
        if "report" in document:
            pdf = db.execute("SELECT pdf FROM reports WHERE id=? AND case_id=?",
                             (document["report"]["id"], case)).fetchone()[0]
            if hashlib.sha256(pdf).hexdigest() != document["report"]["sha256"]:
                raise Conflict("report_integrity")
            payload["report"] = {**document["report"], "pdf_base64": base64.b64encode(pdf).decode()}

    reply = crm.request("PUT", "?resource=case&key=" + case, payload, key=f"{case}:{sequence}")
    try:
        remote_id = reference(reply["case"])
        if (
            reply["company"] != row["company"] or reply["employee"] != row["employee"]
            or reply["charged"] is not document["charge"]
            or type(reply["sequence"]) is not int or reply["sequence"] != sequence
            or (row["remote_id"] and remote_id != row["remote_id"])
        ):
            raise ValueError()
    except (KeyError, ValueError, TypeError):
        raise Conflict("crm_ack_mismatch") from None
    with store.db(write=True) as db:
        db.execute(
            "UPDATE commercial_cases SET remote_id=?, charged=?, synced=?, pending=NULL, "
            "error=NULL,failures=0,retry_at=0 WHERE case_id=? AND sequence=? AND pending=?",
            (remote_id, int(document["charge"]), pending, case, sequence, pending),
        )
    return True


class Flow:
    """Offline commercial executor. The service and production workers never install it."""

    def __init__(self, store, crm, provider, max_transport, notice_transport):
        from .max_adapter import MockMAX
        from .provider import QwenProvider

        if (type(crm) is not CRM or crm.live or type(max_transport) is not MockMAX
                or type(notice_transport) is not httpx.MockTransport
                or type(provider) is not QwenProvider or type(provider._transport) is not httpx.MockTransport):
            raise Conflict("commercial_live_transport_disabled")
        self.store, self.crm, self.provider = store, crm, provider
        self.max, self.notices = max_transport, notice_transport

    def _active(self, case):
        with self.store.db() as db:
            row = binding_for(db, case)
            if not row:
                raise Conflict("intake_case_unavailable")
            access.require_active(db, row["identity"])
        entitlement = self.crm.resolve(row["bot"], row["identity"], self.store.now())
        with self.store.db() as db:
            require_binding(db, case, entitlement, row["bot"], row["identity"])

    def reconcile_mock_delivery(self, case, actor):
        from .delivery import reconcile

        actor.require("admin")
        self._active(case)
        with self.store.db() as db:
            row = db.execute(
                "SELECT o.id FROM outbox o JOIN reports r ON r.id=o.report_id "
                "WHERE r.case_id=? AND o.state='UNKNOWN'", (case,),
            ).fetchone()
        if not row:
            raise Conflict("not_unknown_delivery")
        reconcile(self.store, actor, row["id"], self.max, commercial_case=case)

    def tick(self, case):
        from . import budget, clarifications, delivery, reanalysis, release, report
        from .lifecycle import Actor
        from .max_pilot import authorize_delivery
        from .pipeline import Pipeline

        with self.store.db() as db:
            row = binding_for(db, case)
            if not row or row["retry_at"] > self.store.now():
                return False
        self.store.recover()
        delivery.recover(self.store)
        try:
            self._active(case)
            if _update(self.store, case, self.crm):
                return True
            with self.store.db(write=True) as db:
                db.execute(
                    "UPDATE commercial_cases SET error=NULL,retry_at=0 WHERE case_id=? AND error IS NOT NULL",
                    (case,),
                )
                state = db.execute("SELECT state FROM cases WHERE id=?", (case,)).fetchone()[0]
                if state in ("QUALITY_HOLD", "BLOCKED", "FAILED", "UNKNOWN_PROVIDER_OUTCOME"):
                    clarifications.prepare(db, case)
            if clarifications.run_mock_once(self.store, self.notices, commercial_case=case):
                return True
            if state == "QUALITY_INPUT_RECEIVED" and reanalysis.schedule(self.store, case):
                return True
            if Pipeline(self.store, self.provider, case_id=case).run_once(commercial=True):
                return True
            if report.run_once(self.store, case_id=case, commercial=True):
                return True
            if state == "AWAITING_APPROVAL":
                return release.run_once(self.store, commercial_case=case)
            with self.store.db() as db:
                order = db.execute(delivery.READY_REPORT + " AND r.case_id=?", (
                    int(access.mode() == "open_beta"), self.store.now(), case,
                )).fetchone()
                expires = budget.policy_for(db).evidence_expires if order else None
            if not order:
                return False
            self._active(case)
            permit = authorize_delivery(
                self.store, Actor("commercial-mock", "admin"), order["id"],
                expires=min(self.store.now() + 180, expires), public_beta=True,
                commercial_case=case,
            )
            return delivery.run_once(self.store, self.max, permit_id=permit, commercial_case=case)
        except Conflict as exc:
            error = str(exc) if str(exc) in (
                "crm_unavailable", "crm_ack_mismatch", "crm_quota_exhausted", "crm_access_denied",
                "crm_sync_conflict", "client_blocked", "intake_case_unavailable",
            ) else "execution_hold"
            with self.store.db(write=True) as db:
                failures = db.execute("SELECT failures FROM commercial_cases WHERE case_id=?",
                                      (case,)).fetchone()[0] + 1
                db.execute(
                    "UPDATE commercial_cases SET error=?,failures=?,retry_at=? WHERE case_id=?",
                    (error, failures, self.store.now() + min(300, 2 ** min(failures, 9)), case),
                )
            return False
