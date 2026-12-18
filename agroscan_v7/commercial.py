"""Versioned CRM transport and an isolated commercial executor."""

import base64
import hashlib
import json
import os
import re
import ssl
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from . import access, case_status
from .store import Conflict, Store, canonical

VERSION = "agro.v7.crm/v1"
BASE = "https://crm.invalid/api/agroscan-v1.php"
CRM_PATH = "/api/agroscan-v1.php"
PRODUCTION_ORIGIN = "https://agroscan.pro"
PRODUCTION_BASE = PRODUCTION_ORIGIN + CRM_PATH
STATES = {
    "INTAKE_CLARIFY": "CLARIFY",
    "INTAKE_PAUSED": "HOLD",
    "QUALITY_CLARIFY": "CLARIFY",
    "QUALITY_INPUT_RECEIVED": "CLARIFY",
    "QUALITY_HOLD": "HOLD",
    "QUALITY_PAUSED": "HOLD",
    "AWAITING_APPROVAL": "AWAITING_AUTHORITY",
    "UNKNOWN_PROVIDER_OUTCOME": "HOLD",
    "UNKNOWN_DELIVERY_OUTCOME": "DELIVERY_UNKNOWN",
    "DELIVERY_ACCEPTED": "DELIVERED",
    "REJECTED": "REJECTED",
    "BLOCKED": "HOLD",
    "FAILED": "HOLD",
}


# The deployed CRM v1 accepts a narrower photo projection than the V7 model contract.
CRM_STAGE_MARKERS = frozenset(("expanded_leaves", "one_tiller", "spike_half_emerged",
                               "whole_spike_emerged", "tassel_mid_emerged", "silks_visible",
                               "bud_between_leaves", "ray_flowers_open"))
CRM_VISUAL_ORGANS = frozenset(("leaf", "stem", "root", "head", "spike", "ear", "tassel"))
CRM_VISUAL_PATTERNS = frozenset(("spot", "holes", "necrosis", "discoloration", "deformation", "pustules", "insect"))
CRM_VISUAL_LOCATIONS = frozenset(("edge", "between_veins", "veins", "tip", "base", "underside", "surface", "unknown"))
CRM_VISUAL_VIEWS = frozenset(("whole_plant", "leaf_underside", "stem_base", "reproductive", "closeup", "field_view"))


def _crm_photo_assessment(visual):
    from .phenology import reference

    findings = [{key: value for key, value in item.items() if key not in ("pest_traits", "leaf_tier", "appearance")}
                for item in visual["findings"]
                if item["organ"] in CRM_VISUAL_ORGANS and item["pattern"] in CRM_VISUAL_PATTERNS
                and item["location"] in CRM_VISUAL_LOCATIONS][:6]
    extent = visual["extent"]
    if extent and not any(item["confidence"] == "high" and item["pattern"] != "insect"
                          and extent["photo"] in item["photos"]
                          and (extent["unit"] == "plant" or item["organ"] == "leaf") for item in findings):
        extent = None
    if visual["reference"] != reference()["revision"]:
        raise Conflict("crm_photo_contract_unknown")
    fields = ("reference", "crop", "crop_signs")
    stage = visual["stage"]
    if stage and stage["marker"] not in CRM_STAGE_MARKERS:
        stage = None
    return {**{key: visual[key] for key in fields}, "stage": stage, "findings": findings, "extent": extent,
            "missing_views": [view for view in visual["missing_views"] if view in CRM_VISUAL_VIEWS]}


def migrate(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS commercial_cases("
        "case_id TEXT PRIMARY KEY REFERENCES admissions(case_id), company TEXT NOT NULL,"
        "employee TEXT NOT NULL, bot TEXT NOT NULL,"
        "remote_id TEXT, charged INTEGER NOT NULL DEFAULT 0, sequence INTEGER NOT NULL DEFAULT 0,"
        "synced TEXT, pending TEXT, error TEXT, retry_at REAL NOT NULL DEFAULT 0,"
        "failures INTEGER NOT NULL DEFAULT 0)"
    )
    db.execute("CREATE TABLE IF NOT EXISTS commercial_charge_receipts("
               "case_id TEXT PRIMARY KEY REFERENCES commercial_cases(case_id), "
               "remote_id TEXT NOT NULL, confirmed_at REAL NOT NULL)")
    for verb in ("UPDATE", "DELETE"):
        db.execute(f"CREATE TRIGGER IF NOT EXISTS commercial_charge_receipts_no_{verb.lower()} "
                   f"BEFORE {verb} ON commercial_charge_receipts BEGIN SELECT RAISE(ABORT,'immutable'); END")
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
    unlimited: bool = False

    @property
    def can_start(self):
        return self.unlimited or self.remaining > 0


class CRM:
    path = CRM_PATH
    schema = VERSION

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
        return cls._from_token(token_file, PRODUCTION_ORIGIN + cls.path)

    @classmethod
    def _from_token(cls, token_file, endpoint, *, transport_options=None):
        from .private_files import private_read

        try:
            token = private_read(token_file, 129).decode("ascii").removesuffix("\n")
            if not re.fullmatch(r"[a-zA-Z0-9_-]{43,128}", token):
                raise ValueError()
        except (OSError, ValueError, TypeError):
            raise Conflict("crm_credentials_invalid") from None
        obj = object.__new__(cls)
        obj._transport, obj._token, obj._endpoint = None, token, endpoint
        obj._transport_options = transport_options or {}
        return obj

    @classmethod
    def from_profile(cls, path, *, allowed_origin=PRODUCTION_ORIGIN):
        from .private_files import private_read
        from .provider import strict_json

        try:
            config = strict_json(private_read(path, 4096))
            origin = urlsplit(allowed_origin)
            host = origin.hostname or ""
            required = {"schema", "endpoint", "token_file"}
            isolated = {"tls_ca_file", "unix_socket"}
            if (len(host) > 253 or not all(
                    re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                    for label in host.split(".")
                ) or "." not in host or not host.rsplit(".", 1)[-1][0].isalpha()
                    or allowed_origin != "https://" + host
                    or set(config) not in (required, required | isolated)
                    or config["schema"] != cls.schema or config["endpoint"] != allowed_origin + cls.path):
                raise ValueError()
            if isolated <= config.keys():
                if host in ("agroscan.pro", "www.agroscan.pro"):
                    raise ValueError()
                endpoint_socket = Path(config["unix_socket"])
                if (not endpoint_socket.is_absolute() or endpoint_socket.is_symlink()
                        or any(p.is_symlink() for p in endpoint_socket.parents)
                        or endpoint_socket.parent.stat().st_mode & 0o077
                        or not endpoint_socket.is_socket()):
                    raise ValueError()
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                context.load_verify_locations(cadata=private_read(config["tls_ca_file"], 65536).decode("ascii"))
                return cls._from_token(config["token_file"], config["endpoint"], transport_options={
                    "verify": context, "uds": str(endpoint_socket),
                })
            return cls._from_token(config["token_file"], config["endpoint"])
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            raise Conflict("crm_profile_invalid") from None

    def request(self, method, path, body, *, key=None):
        if not (
            (method == "POST" and path == "?resource=entitlement")
            or (method == "PUT" and re.fullmatch(r"\?resource=case&key=[a-f0-9]{32}", path))
        ):
            raise Conflict("crm_operation_invalid")
        return self._exchange(method, path, body, key=key)

    def _exchange(self, method, path, body, *, key=None, reply_limit=32_768):
        headers = {"Accept-Encoding": "identity"}
        if key:
            headers["Idempotency-Key"] = key
        if self.live:
            headers["Authorization"] = "Bearer " + self._token
        try:
            with httpx.Client(
                transport=(httpx.HTTPTransport(retries=0, trust_env=False, **self._transport_options)
                           if self.live else self._transport),
                trust_env=False, follow_redirects=False, timeout=5,
            ) as client, client.stream(
                method, (self._endpoint if self.live else BASE.removesuffix(CRM_PATH) + self.path) + path,
                json={"schema": self.schema, **body}, headers=headers,
            ) as reply:
                if self.schema == VERSION:
                    if reply.status_code == 422:
                        raise Conflict("crm_quota_exhausted")
                    if reply.status_code == 409:
                        raise Conflict("crm_sync_conflict")
                forbidden = reply.status_code == 403
                rejected_photo = reply.status_code == 400 and method == "PUT" and "photo_assessment" in body
                admin_error = self.schema != VERSION and reply.status_code in (400, 403, 404, 405, 409, 422)
                if not (forbidden or rejected_photo or admin_error):
                    reply.raise_for_status()
                if reply.headers.get("content-encoding", "identity") != "identity":
                    raise ValueError()
                raw = bytearray()
                for chunk in reply.iter_bytes():
                    if len(raw) + len(chunk) > reply_limit:
                        raise ValueError()
                    raw.extend(chunk)
            data = json.loads(raw)
            if type(data) is not dict or data.get("schema") != self.schema:
                raise ValueError()
            if admin_error:
                code = data.get("error")
                raise Conflict(code if code in ("invalid_phone", "phone_conflict", "max_conflict", "binding_conflict",
                            "company_archived", "archive_test_only", "company_not_archived", "invalid_category") else "crm_admin_rejected")
            if rejected_photo:
                if data.get("error") == "invalid_photo_assessment":
                    raise Conflict("crm_photo_contract_rejected")
                raise ValueError()
            if forbidden:
                # A reverse proxy's 403 or a missing endpoint is an outage, not a customer's denial.
                if data.get("error") != "access_denied":
                    raise ValueError()
                raise Conflict("crm_access_denied")
            return data
        except Conflict:
            raise
        except (httpx.HTTPError, ValueError):
            raise Conflict("crm_unavailable") from None

    def link_phone(self, bot, subject, phone, *, company=None):
        if not re.fullmatch(r"\+[1-9][0-9]{7,14}", phone):
            raise Conflict("crm_phone_invalid")
        data = self._exchange("POST", "?resource=phone-link", {
            "bot": reference(bot), "max_user": access.identity(subject), "phone": phone,
            **({"company": reference(company)} if company is not None else {}),
        })
        try:
            if data["state"] != "LINKED":
                raise ValueError()
            return reference(data["company"]), reference(data["employee"])
        except (KeyError, TypeError, ValueError):
            raise Conflict("crm_unavailable") from None

    def resolve(self, bot, subject, now):
        data = self.request("POST", "?resource=entitlement", {
            "bot": reference(bot), "max_user": access.identity(subject),
        })
        try:
            expires = data["expires_at"]
            if data["state"] != "ACTIVE" or (type(expires) is int and expires <= now):
                raise Conflict("crm_access_denied")
            unlimited = data.get("unlimited", False)
            if (type(unlimited) is not bool or expires is not None and type(expires) is not int
                    or type(data["remaining"]) is not int or data["remaining"] < 0):
                raise ValueError()
            return Entitlement(
                reference(data["company"]), reference(data["employee"]),
                reference(data["plan"]), data["remaining"], expires, unlimited,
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
        "mode": "protected_scope" if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='commercial_runtime_scope'"
        ).fetchone() else "mock_only",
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


def _inference_authorized(store, db, config_hash, *, case=None):
    from . import budget

    if db.execute("SELECT inference_hold FROM controls").fetchone()[0]:
        return False
    try:
        policy = budget.policy_for(db)
        if (policy.scope not in budget.COMMERCIAL_SCOPES or policy.expires <= store.now()
                or policy.config_hash != config_hash):
            return False
        budget.require_worker_authority(store, db, policy, case=case)
        if policy.scope == "closed_pilot":
            from .pilot_finance import require_active

            require_active(db, store.now())
    except budget.FinancialHold:
        return False
    return True


def _update(store, case, crm, config_hash):
    """Persist the exact operation before transport; even a lost ACK keeps its key."""
    from . import safe_report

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
            from .intake import latest_input

            status = _wire_status(current, row["charged"])
            if status == "DELIVERED" and safe_report.resumable(db, case):
                status = "HOLD"
            if (status == "RUNNING" and not row["charged"]
                    and not _inference_authorized(store, db, config_hash, case=case)):
                status = "QUEUED"
            document = {"status": status, "revision": current["revision"],
                        "charge": bool(row["charged"] or status == "RUNNING")}
            materials = latest_input(db, case)
            if materials and materials.get("voice_notes"):
                document["voice_notes"] = materials["voice_notes"]
            analyzed = db.execute(
                "SELECT coalesce((SELECT revision FROM analysis_retries WHERE case_id=? ORDER BY cycle DESC LIMIT 1),"
                "(SELECT max(revision) FROM intake_revisions WHERE case_id=? AND state='accepted'))",
                (case, case),
            ).fetchone()[0]
            if (current["revision"] == analyzed and current["state"] in (
                    "QUALITY_CLARIFY", "QUALITY_HOLD", "QUALITY_PAUSED", "AWAITING_APPROVAL", "DELIVERY_ACCEPTED")):
                assessment = Store._checkpoint(db, case, "VALIDATING", None) or {}
                if assessment.get("photo_assessment"):
                    document["photo_assessment"] = _crm_photo_assessment(assessment["photo_assessment"])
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
            if (document["charge"] and not row["charged"]
                    and not _inference_authorized(store, db, config_hash, case=case)):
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

    try:
        reply = crm.request("PUT", "?resource=case&key=" + case, payload, key=f"{case}:{sequence}")
    except Conflict as exc:
        if str(exc) != "crm_photo_contract_rejected" or "photo_assessment" not in document:
            raise
        visual = _crm_photo_assessment(document["photo_assessment"])
        if visual == document["photo_assessment"]:
            raise
        # PHP validates the photo object before recording this sequence. A confirmed refusal
        # can be corrected on the same sequence. A timeout or unknown response cannot.
        revised = canonical({**document, "photo_assessment": visual})
        with store.db(write=True) as db:
            changed = db.execute(
                "UPDATE commercial_cases SET pending=?,error=NULL,retry_at=0 "
                "WHERE case_id=? AND sequence=? AND pending=?", (revised, case, sequence, pending),
            ).rowcount
            if changed:
                store._audit(db, case, "CRM_REJECTED_PHOTO_PROJECTION_REPLACED", str(sequence))
        return bool(changed)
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
        changed = db.execute(
            "UPDATE commercial_cases SET remote_id=?, charged=?, synced=?, pending=NULL, "
            "error=NULL,failures=0,retry_at=0 WHERE case_id=? AND sequence=? AND pending=?",
            (remote_id, int(document["charge"]), pending, case, sequence, pending),
        ).rowcount
        if changed and document["charge"] and not row["charged"] and db.execute(
                "SELECT 1 FROM sqlite_master WHERE name='commercial_charge_receipts'").fetchone():
            db.execute("INSERT INTO commercial_charge_receipts VALUES(?,?,?)",
                       (case, remote_id, store.now()))
    return bool(changed)


def operation_retryable(db, case):
    booking = binding_for(db, case)
    if not booking or not booking["error"] or booking["failures"] < case_status.RETRY_LIMIT:
        return False
    state = db.execute("SELECT state FROM cases WHERE id=?", (case,)).fetchone()[0]
    return (state in case_status.RUNNING and not db.execute(
        "SELECT 1 FROM jobs WHERE case_id=? AND state IN ('RUNNING','UNKNOWN')", (case,),
    ).fetchone() and not db.execute(
        "SELECT 1 FROM outbox o JOIN reports r ON r.id=o.report_id "
        "WHERE r.case_id=? AND o.state IN ('SENDING','UNKNOWN')", (case,),
    ).fetchone())


def retry_operation(store, db, case, config, *, entitlement, bot, recipient, actor):
    """Continue the same job and persisted CRM operation after an operational interruption."""
    binding = require_binding(db, case, entitlement, bot, recipient)
    access.require_active(db, recipient)
    if (not operation_retryable(db, case) or not (binding["charged"] or entitlement.can_start)
            or not _inference_authorized(store, db, config.digest, case=case)
            or db.execute("SELECT delivery_hold FROM controls").fetchone()[0]):
        raise Conflict("technical_recovery_unavailable")
    db.execute("UPDATE commercial_cases SET failures=0,retry_at=0 WHERE case_id=?", (case,))
    store._audit(db, case, "COMMERCIAL_OPERATION_RESUMED", actor)
    return "operation"


class Flow:
    """Run commercial cases without sharing claims with non-CRM workers."""

    def __init__(self, store, crm, provider, max_transport, notice_transport=None, *, profile=None,
                 finance_bootstrap=False):
        from .commercial_profile import CommercialProfile
        from .max_adapter import MockMAX
        from .provider import QwenProvider

        if type(crm) is not CRM or type(provider) is not QwenProvider:
            raise Conflict("commercial_live_transport_disabled")
        if profile is not None:
            if (type(profile) is not CommercialProfile or not crm.live
                    or not callable(max_transport) or notice_transport is not None):
                raise Conflict("commercial_live_transport_disabled")
            profile.require_runtime(store, crm=crm, provider=provider, finance_bootstrap=finance_bootstrap)
        elif (crm.live or type(max_transport) is not MockMAX
                or type(notice_transport) is not httpx.MockTransport
                or type(provider._transport) is not httpx.MockTransport):
            raise Conflict("commercial_live_transport_disabled")
        self.store, self.crm, self.provider = store, crm, provider
        self.max, self.notices = max_transport, notice_transport
        self.profile = profile
        self.cursor = ""

    def _active(self, case):
        with self.store.db() as db:
            row = binding_for(db, case)
            if not row:
                raise Conflict("intake_case_unavailable")
            if self.profile and (
                row["bot"] != self.profile.bot
                or not self.profile.allows_recipient(db, row["identity"])
            ):
                raise Conflict("crm_access_denied")
            access.require_active(db, row["identity"])
        entitlement = self.crm.resolve(row["bot"], row["identity"], self.store.now())
        if self.profile:
            self.profile.require_company(self.store, row["identity"], entitlement)
        with self.store.db() as db:
            require_binding(db, case, entitlement, row["bot"], row["identity"])
        return row["identity"]

    def run_once(self):
        """Round-robin, with no wire checks for settled or parked cases."""
        from . import clarifications, delivery, intake, release, safe_report

        self.store.recover()
        delivery.recover(self.store)
        dialogue = ("EXISTS(SELECT 1 FROM max_dialogue_replies WHERE case_id=c.id AND kind='intake_feedback')"
                    if self.profile else "0")
        with self.store.db() as db:
            rows = db.execute(
                "SELECT c.id,c.state,c.updated,a.identity,cc.pending,cc.synced,cc.charged,"
                "coalesce((SELECT max(revision) FROM intake_revisions WHERE case_id=c.id),0) AS revision,"
                "EXISTS(SELECT 1 FROM reports WHERE case_id=c.id) AS has_report,"
                "(SELECT state FROM clarification_outbox WHERE case_id=c.id "
                " AND (phase=c.state OR c.state='BLOCKED' AND phase='RECOVERY_BLOCKED') "
                " AND revision=coalesce((SELECT max(revision) FROM intake_revisions WHERE case_id=c.id),0) "
                " ORDER BY phase='RECOVERY_BLOCKED' DESC LIMIT 1) AS notice,"
                f"{dialogue} AS dialogue,"
                "EXISTS(SELECT 1 FROM jobs WHERE case_id=c.id AND state='READY' AND available<=?) AS work "
                "FROM commercial_cases cc JOIN cases c ON c.id=cc.case_id JOIN admissions a ON a.case_id=c.id "
                "WHERE c.id>? AND cc.retry_at<=? AND cc.failures<? ORDER BY c.id LIMIT 32",
                (self.store.now(), self.cursor, self.store.now(), case_status.RETRY_LIMIT),
            ).fetchall()
            resumable = {row["id"] for row in rows if row["state"] == "DELIVERY_ACCEPTED"
                         and safe_report.resumable(db, row["id"])}
            delivery_hold = db.execute("SELECT delivery_hold FROM controls").fetchone()[0]
            config_hash = self.provider.config.digest
            inference_enabled = _inference_authorized(self.store, db, config_hash)
        for row in rows:
            self.cursor = row["id"]
            state = row["state"]
            status = _wire_status(row, row["charged"])
            if row["id"] in resumable:
                status = "HOLD"
            if status == "RUNNING" and not row["charged"] and not inference_enabled:
                status = "QUEUED"
            previous = json.loads(row["synced"] or "{}")
            should_sync = (
                previous.get("status") != status or previous.get("revision") != row["revision"]
            )
            needs_notice = (row["notice"] == "READY" and not delivery_hold
                    or row["notice"] is None and (
                        state in clarifications.HOLD_STATES
                        or state == "DELIVERY_ACCEPTED" and row["dialogue"]
                    ))
            inactive = (row["dialogue"] and state in ("INTAKE_CLARIFY", "QUALITY_CLARIFY")
                        and row["updated"] <= self.store.now() - intake.DIALOGUE_IDLE_SECONDS)
            needs_safe_pdf = False
            if (self.profile and self.profile.isolated and row["dialogue"]
                    and inference_enabled and not delivery_hold and safe_report.enabled()
                    and state in safe_report.TERMINAL):
                with self.store.db() as db:
                    try:
                        needs_safe_pdf = safe_report._candidate(
                            self.store, db, row["id"], row["identity"],
                        ) is not None
                    except Conflict:
                        pass
            if (row["pending"] or should_sync or needs_notice or inactive
                    or needs_safe_pdf
                    or inference_enabled and (row["work"] or state == "QUALITY_INPUT_RECEIVED")
                    or state == "AWAITING_APPROVAL" and os.environ.get(release.FLAG) == "1"
                    or state == "DELIVERING" and not delivery_hold):
                return self.tick(row["id"])
        if len(rows) < 32:
            self.cursor = ""
        return False

    def reconcile_mock_delivery(self, case, actor):
        from .delivery import reconcile

        if self.profile is not None:
            raise Conflict("live_reconciliation_required")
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
        from . import budget, clarifications, closed_e2e, conversation, delivery, intake, reanalysis, release, report, safe_report
        from .lifecycle import Actor
        from .max_pilot import authorize_delivery
        from .pipeline import Pipeline

        with self.store.db() as db:
            row = binding_for(db, case)
            if not row or row["retry_at"] > self.store.now() or row["failures"] >= case_status.RETRY_LIMIT:
                return False
        self.store.recover()
        delivery.recover(self.store)
        try:
            recipient = self._active(case)
            if self.profile and self.profile.budget_scope == "closed_pilot" and not (row["charged"] or row["pending"]):
                from .budget import policy_for, round_capacity

                with self.store.db() as db:
                    config = self.provider.config
                    starting = (db.execute("SELECT state FROM cases WHERE id=?", (case,)).fetchone()[0] == "RECEIVED"
                                and _inference_authorized(self.store, db, config.digest, case=case))
                    if starting:
                        round_capacity(db, policy_for(db), config, case, 2, self.store.now())
                if starting:
                    closed_e2e.verify_billing(self.store, config, before_dispatch=True)
            if self.profile is not None and conversation.has_waiting(self.store, case, row):
                active = self.crm.resolve(row["bot"], recipient, self.store.now())
                with self.store.db(write=True) as db:
                    require_binding(db, case, active, row["bot"], recipient)
                    if conversation.apply_waiting(self.store, db, case, row, active):
                        return True
            if _update(self.store, case, self.crm, self.provider.config.digest):
                return True
            with self.store.db(write=True) as db:
                db.execute(
                    "UPDATE commercial_cases SET error=NULL,retry_at=0 WHERE case_id=? AND error IS NOT NULL",
                    (case,),
                )
                state = db.execute("SELECT state FROM cases WHERE id=?", (case,)).fetchone()[0]
                if self.profile is not None and state in ("INTAKE_CLARIFY", "QUALITY_CLARIFY"):
                    inactive = db.execute(
                        "SELECT 1 FROM cases c WHERE c.id=? AND c.updated<=? AND EXISTS("
                        "SELECT 1 FROM max_dialogue_replies WHERE case_id=c.id AND kind='intake_feedback')",
                        (case, self.store.now() - intake.DIALOGUE_IDLE_SECONDS),
                    ).fetchone()
                    if inactive:
                        intake.pause(self.store, db, case, "inactivity")
                        clarifications.prepare(self.store, db, case)
                        return True
                if state in clarifications.HOLD_STATES or state == "DELIVERY_ACCEPTED" and self.profile:
                    clarifications.prepare(self.store, db, case)
            if (self.profile and self.profile.isolated and state in safe_report.TERMINAL
                    and safe_report.queue(self.store, case, recipient, self.provider.config)):
                return True
            if self.profile is not None:
                sent = clarifications.run_commercial_once(
                    self.store, self.max(recipient), self.profile, case,
                )
            else:
                sent = clarifications.run_mock_once(self.store, self.notices, commercial_case=case)
            if sent:
                return True
            if state == "QUALITY_INPUT_RECEIVED" and reanalysis.schedule(
                self.store, case, self.provider.config,
            ):
                return True
            if Pipeline(self.store, self.provider, case_id=case).run_once(
                commercial=True, commercial_profile=self.profile,
            ):
                return True
            if report.run_once(self.store, case_id=case, commercial=True):
                return True
            if state == "AWAITING_APPROVAL":
                return release.run_once(self.store, commercial_case=case)
            with self.store.db() as db:
                order = db.execute(delivery.READY_REPORT + " AND r.case_id=?", (
                    int(access.mode() == "open_beta"), self.store.now(), case,
                )).fetchone()
                policy = budget.policy_for(db) if order else None
                restricted = bool(order and safe_report.is_restricted(db, order["report_id"]))
            if not order:
                if row["failures"]:
                    with self.store.db(write=True) as db:
                        db.execute("UPDATE commercial_cases SET failures=0 WHERE case_id=? AND error IS NULL",
                                   (case,))
                return False
            def confirm_entitlement():
                self._active(case)
                if restricted or (self.profile and self.profile.budget_scope == "closed_pilot"):
                    closed_e2e.verify_billing(self.store, self.provider.config)

            confirm_entitlement()
            permit = authorize_delivery(
                self.store, Actor("commercial-runtime" if self.profile else "commercial-mock", "admin"),
                order["id"], expires=min(self.store.now() + 180, policy.evidence_expires, policy.expires),
                public_beta=True,
                commercial_case=case,
            )
            transport = self.max(recipient) if self.profile else self.max
            return delivery.run_once(
                self.store, transport, permit_id=permit, commercial_case=case,
                commercial_profile=self.profile, confirm_entitlement=confirm_entitlement,
            )
        except Conflict as exc:
            error = str(exc) if str(exc) in (
                "crm_unavailable", "crm_ack_mismatch", "crm_quota_exhausted", "crm_access_denied",
                "crm_sync_conflict", "crm_photo_contract_rejected", "client_blocked", "intake_case_unavailable",
            ) else "execution_hold"
            with self.store.db(write=True) as db:
                failures = db.execute("SELECT failures FROM commercial_cases WHERE case_id=?",
                                      (case,)).fetchone()[0] + 1
                db.execute(
                    "UPDATE commercial_cases SET error=?,failures=?,retry_at=? WHERE case_id=?",
                    (error, failures, self.store.now() + min(300, 2 ** min(failures, 9)), case),
                )
            return False
