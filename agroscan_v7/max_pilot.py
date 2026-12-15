"""Isolated MAX ingress and single-report delivery permits. No production imports."""

import hashlib
import hmac
import secrets
import httpx
from . import access, commercial, conversation, dashboard_routes, intake, max_contact, max_start, navigation, pilot_technical, texts
from .budget import FinancialHold
from .max_adapter import ATTACHMENT_NOTICE
from .max_http import MAXHTTPTransport, valid_message_id
from .store import Conflict, SCHEMA_VERSION, canonical
from .provider import strict_json


def create_permit_table(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS max_delivery_permits(id TEXT PRIMARY KEY,outbox_id TEXT NOT NULL,recipient TEXT,digest TEXT,bot_id TEXT,expires REAL,actor TEXT)"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS delivery_permits_outbox ON max_delivery_permits(outbox_id,expires)"
    )
    for verb in ("UPDATE", "DELETE"):
        db.execute(
            f"CREATE TRIGGER IF NOT EXISTS max_delivery_permits_no_{verb.lower()} "
            f"BEFORE {verb} ON max_delivery_permits BEGIN SELECT RAISE(ABORT,'immutable'); END"
        )


def initialize(store, user_id, bot_id):
    user_id = access.identity(str(user_id))
    bot_id = access.identity(str(bot_id))
    with store.db(write=True) as db:
        if db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
            raise Conflict("explicit_v7_migration_required")
        db.execute(
            "CREATE TABLE IF NOT EXISTS max_pilot_config(id INTEGER PRIMARY KEY CHECK(id=1), user_id TEXT, bot_id TEXT)"
        )
        db.execute(
            "INSERT OR IGNORE INTO max_pilot_config VALUES(1,?,?)", (user_id, bot_id)
        )
        row = db.execute("SELECT user_id,bot_id FROM max_pilot_config").fetchone()
        if tuple(row) != (user_id, bot_id):
            raise Conflict("pilot_identity_changed")
        db.execute(
            "CREATE TABLE IF NOT EXISTS max_events(event_key TEXT PRIMARY KEY,digest TEXT,route TEXT,raw TEXT,state TEXT,case_id TEXT,lease TEXT,deadline REAL)"
        )
        db.execute(
            "CREATE TRIGGER IF NOT EXISTS max_route_immutable BEFORE UPDATE OF event_key,digest,route,raw ON max_events BEGIN SELECT RAISE(ABORT,'immutable'); END"
        )
        conversation.migrate(db)
        create_permit_table(db)
        db.execute(
            "CREATE TABLE IF NOT EXISTS max_delivery_use(permit_id TEXT PRIMARY KEY,attempt_id TEXT UNIQUE)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS max_upload_receipts(outbox_id TEXT PRIMARY KEY,token TEXT,digest TEXT,occurred REAL)"
        )
        for table in (
            "max_delivery_use",
            "max_upload_receipts",
        ):
            for verb in ("UPDATE", "DELETE"):
                db.execute(
                    f"CREATE TRIGGER IF NOT EXISTS {table}_{verb.lower()} BEFORE {verb} ON {table} BEGIN SELECT RAISE(ABORT,'immutable'); END"
                )


class Receiver:
    def __init__(self, store, adapter, *, notice_transport=None):
        self.store, self.adapter = store, adapter
        self.notice_transport = notice_transport

    def _replay(self, db, key, digest):
        old = db.execute("SELECT * FROM max_events WHERE event_key=?", (key,)).fetchone()
        if not old:
            return None
        if old["digest"] != digest:
            raise Conflict("event_content_conflict")
        status = "denied" if old["state"] == "DENIED" else "duplicate"
        reply = {"route": old["route"], "event_id": key, "status": status}
        if (self.adapter.crm is None and old["case_id"] and not commercial.is_bound(db, old["case_id"])
                and (request := intake.pending_request(db, old["case_id"]))):
            reply["clarification"] = request
        return reply

    def _deny(self, key, digest, user=None):
        with self.store.db(write=True) as db:
            if old := self._replay(db, key, digest):
                return old
            db.execute("INSERT INTO max_events VALUES(?,?,'v7',NULL,'DENIED',NULL,NULL,NULL)",
                       (key, digest))
            if user is not None and self.adapter.dialogue:
                conversation.enqueue(db, key, user, None, {"case_id": None, "status": "access",
                                                            "message": texts.TEXT["access"]})
        return {"route": "v7", "event_id": key, "status": "denied"}

    def _accept_phone(self, event, user, mid, key, digest, profile):
        profile.require_routed_event(key, digest)
        with self.store.db() as db:
            if old := self._replay(db, key, digest):
                return old
        try:
            with self.store.db() as db:
                access.require_active(db, user)
            phone = max_contact.verified_phone(self.adapter.transport, event, user=user, bot=profile.bot, mid=mid)
            expected = (dashboard_routes.phone_route_company(self.store, profile, user)
                        if profile.dashboard_admission else None)
            company, _ = self.adapter.crm.link_phone(profile.bot, user, phone, company=expected)
            result = "phone_linked"
            if profile.dashboard_admission and dashboard_routes.admit_phone_route(
                self.store, profile, user, company, key,
            ) != "routed":
                result = "phone_deferred"
        except Conflict as exc:
            reason = str(exc)
            if reason == "max_contact_invalid":
                result = "phone_invalid"
            elif reason in ("client_blocked", "crm_access_denied", "closed_pilot_recipient_rebind_denied"):
                result = "phone_denied"
            else:
                raise
        kind = navigation.LINKED_PHONE if result in ("phone_linked", "phone_deferred") else max_contact.REPLY_KIND
        return self._onboarding_notice(key, digest, user, kind, texts.TEXT[result])

    def _onboarding_notice(self, key, digest, user, kind, message):
        with self.store.db(write=True) as db:
            if old := self._replay(db, key, digest):
                return old
            db.execute("INSERT INTO max_events VALUES(?,?,'v7',NULL,'ONBOARDING',NULL,NULL,NULL)", (key, digest))
            conversation.enqueue(db, key, user, None, {"case_id": None, "status": kind, "message": message})
        return {"route": "v7", "event_id": key, "status": "persisted"}

    def _accept_linked_menu(self, profile, user, key, digest, command, *, intake_paused):
        profile.require_routed_event(key, digest)
        with self.store.db() as db:
            if old := self._replay(db, key, digest):
                return old
        try:
            with self.store.db() as db:
                access.require_active(db, user)
            entitlement = self.adapter.crm.resolve(profile.bot, user, self.store.now())
            if dashboard_routes.phone_route_company(self.store, profile, user) != entitlement.company:
                raise Conflict("crm_access_denied")
        except Conflict as exc:
            if str(exc) not in ("client_blocked", "crm_access_denied"):
                raise
            return self._deny(key, digest, user)

        can_start = False
        if command == "начать диагностику" and not intake_paused and entitlement.can_start:
            try:
                profile.require_runtime(self.store)
            except FinancialHold:
                pass
            else:
                with self.store.db() as db:
                    can_start = not any(db.execute("SELECT inference_hold,delivery_hold FROM controls").fetchone())
        if can_start:
            can_start = dashboard_routes.admit_phone_route(
                self.store, profile, user, entitlement.company, key,
            ) == "routed"
        with self.store.db(write=True) as db:
            if old := self._replay(db, key, digest):
                return old
            access.require_active(db, user)
            can_start = can_start and not any(db.execute("SELECT inference_hold,delivery_hold FROM controls").fetchone())
            db.execute("INSERT INTO max_events VALUES(?,?,'v7',NULL,'NAVIGATION',NULL,NULL,NULL)", (key, digest))
            profile.remember_membership(db, key, entitlement)
            result = conversation.linked_menu(self.store, db, profile.bot, user, entitlement, command,
                                              can_start=can_start)
            conversation.enqueue(db, key, user, entitlement, result)
        return {"route": "v7", "event_id": key, "status": "persisted"}

    def accept(self, raw, headers):
        secret = next(
            (v for k, v in headers.items() if k.lower() == "x-max-bot-api-secret"), ""
        )
        if not isinstance(secret, str) or not hmac.compare_digest(
            secret.encode(), self.adapter.secret.encode()
        ):
            raise Conflict("webhook_unauthenticated")
        if not isinstance(raw, bytes) or len(raw) > 100_000:
            raise Conflict("invalid_message")
        event = strict_json(raw)
        if not isinstance(event, dict):
            raise Conflict("invalid_message")
        started = event.get("update_type") == "bot_started"
        if not self.adapter.dialogue and access.mode() == "open_beta" and started:
            with self.store.db() as db:
                config = db.execute("SELECT * FROM max_pilot_config").fetchone()
            if (
                self.adapter.public_beta
                or str(event.get("user", {}).get("user_id")) == config["user_id"]
            ):
                return self.adapter.receive(raw, headers)
            return {"route": "v66", "status": "forward"}
        with self.store.db() as db:
            config = db.execute("SELECT * FROM max_pilot_config").fetchone()
        try:
            if started and self.adapter.dialogue:
                user, mid = max_start.identify(event)
                command = "/start"
            else:
                m = event["message"]
                user = access.identity(str(m["sender"]["user_id"]))
                mid = m["body"]["mid"]
                if (event["update_type"] != "message_created" or m["sender"].get("is_bot") is not False
                        or m["recipient"].get("chat_type") != "dialog"
                        or not isinstance(mid, str) or not 1 <= len(mid) <= 160):
                    raise ValueError()
                if str(m["recipient"].get("user_id")) != config["bot_id"]:
                    raise Conflict("wrong_bot")
                command = str(m["body"].get("text", ""))
        except Conflict:
            raise
        except (AttributeError, KeyError, TypeError, ValueError):
            raise Conflict("invalid_message") from None
        profile = self.adapter.commercial_profile
        crm_admission = profile is not None and profile.crm_admission
        key = hashlib.sha256(canonical([config["bot_id"], mid]).encode()).hexdigest()
        digest = hashlib.sha256(canonical(event).encode()).hexdigest()
        contact = max_contact.is_contact(event)
        if self.adapter.onboarding_only:
            profile.require_runtime(self.store, onboarding_only=True)
        if contact:
            if not (self.adapter.dialogue and profile is not None and profile.phone_onboarding):
                raise Conflict("max_contact_invalid")
            return self._accept_phone(event, user, mid, key, digest, profile)
        if self.adapter.dialogue and profile is not None and profile.dashboard_admission:
            menu_command = navigation.linked_control(event, profile.bot)
            if menu_command and dashboard_routes.phone_route_company(self.store, profile, user):
                paused = self.adapter.onboarding_only or any(
                    k.lower() == "x-agroscan-intake-paused" and v == "1" for k, v in headers.items()
                )
                return self._accept_linked_menu(profile, user, key, digest, menu_command,
                                                intake_paused=paused)
        if self.adapter.onboarding_only:
            raise Conflict("onboarding_only")
        if crm_admission and self.adapter.dialogue:
            reply = navigation.public_reply(event, profile.bot)
            if reply is not None and reply.kind == navigation.WELCOME:
                profile.require_routed_event(key, digest)
                return self._onboarding_notice(key, digest, reply.recipient, reply.kind, reply.text)
        if profile is not None and profile.dashboard_admission:
            with self.store.db() as db:
                enrolled = profile.allows_recipient(db, user)
            if not enrolled and (company := dashboard_routes.phone_route_company(self.store, profile, user)):
                dashboard_routes.admit_phone_route(self.store, profile, user, company, key)
        self.adapter.require_commercial_event(event, user, mid)
        if crm_admission or self.adapter.dialogue:
            with self.store.db() as db:
                if old := self._replay(db, key, digest):
                    return old
        # Activation is committed by access.activate; its plaintext never enters queue.
        if (crm_admission or self.adapter.dialogue) and (
            command.lstrip().casefold().startswith("/activate")
            or not self.adapter.dialogue and command.casefold().split(maxsplit=1)[:1] == ["/start"]
        ):
            return self._deny(key, digest, user)
        if not self.adapter.dialogue and (self.adapter.public_beta or user == config["user_id"]) and (
            command.startswith("/activate")
            or (
                access.mode() == "open_beta"
                and command.split(maxsplit=1)[:1] == ["/start"]
            )
        ):
            return self.adapter.receive(raw, headers)
        if self.adapter.crm is not None:
            try:
                with self.store.db() as db:
                    access.require_active(db, user)
                resolved = self.adapter.crm.resolve(config["bot_id"], user, self.store.now())
                if profile is not None:
                    profile.require_company(self.store, user, resolved)
                if not self.adapter.dialogue:
                    try:
                        _, target, _ = intake.parse(command)
                    except ValueError:
                        raise Conflict("invalid_message") from None
                    with self.store.db() as db:
                        if target:
                            commercial.require_binding(db, target, resolved, config["bot_id"], user)
                    if crm_admission and not target and not resolved.can_start:
                        raise Conflict("crm_quota_exhausted")
            except Conflict as exc:
                if (crm_admission or self.adapter.dialogue) and str(exc) in (
                    "client_blocked", "crm_access_denied", "crm_quota_exhausted",
                    "intake_case_unavailable", "invalid_message",
                ):
                    return self._deny(key, digest, user)
                raise
        with self.store.db(write=True) as db:
            access.require_active(db, user)
            if old := self._replay(db, key, digest):
                return old
            route = (
                "v7" if self.adapter.public_beta or user == config["user_id"] else "v66"
            )
            if route == "v7" and not self.adapter.dialogue:
                try:
                    _, target, _ = intake.parse(command)
                except ValueError:
                    raise Conflict("invalid_message") from None
                if target:
                    intake.owned_case(db, target, user, commercial=self.adapter.crm is not None)
                else:
                    access.grant_for(self.store, db, user)
            db.execute(
                "INSERT INTO max_events VALUES(?,?,?,?,?,NULL,NULL,NULL)",
                (
                    key,
                    digest,
                    route,
                    canonical(event) if route == "v7" else None,
                    "READY" if route == "v7" else "FORWARD",
                ),
            )
            if crm_admission or self.adapter.dialogue:
                profile.remember_membership(db, key, resolved)
        return {"route": route, "event_id": key, "status": "persisted"}

    def _attachment_notice_once(self):
        profile = self.adapter.commercial_profile
        if self.notice_transport is None or profile is None:
            return False
        from .budget import FinancialHold, policy_for, require_worker_authority

        with self.store.db() as db:
            if db.execute("SELECT delivery_hold FROM controls").fetchone()[0]:
                return False
            row = db.execute(
                "SELECT event_key,raw FROM max_events WHERE route='v7' "
                "AND state='ATTACHMENT_REJECTED' ORDER BY rowid LIMIT 1"
            ).fetchone()
        if not row:
            return False
        event = strict_json(row["raw"].encode())
        message = event["message"]
        recipient = access.identity(str(message["sender"]["user_id"]))
        _, target, _ = intake.parse(message["body"].get("text") or "")
        try:
            self.adapter.require_commercial_event(event, recipient, message["body"]["mid"])
            with self.store.db() as db:
                access.require_active(db, recipient)
                require_worker_authority(self.store, db, policy_for(db), recipient=recipient)
            crm = self.adapter.crm.resolve(profile.bot, recipient, self.store.now())
            with self.store.db(write=True) as db:
                if db.execute("SELECT delivery_hold FROM controls").fetchone()[0]:
                    return False
                access.require_active(db, recipient)
                require_worker_authority(self.store, db, policy_for(db), recipient=recipient)
                if profile.crm_admission:
                    profile.require_membership(db, row["event_key"], crm)
                if target:
                    commercial.require_binding(db, target, crm, profile.bot, recipient)
                elif not crm.can_start:
                    raise Conflict("crm_quota_exhausted")
                transport = self.notice_transport(recipient)
                if type(transport) is not MAXHTTPTransport or transport.recipient != recipient:
                    raise Conflict("max_recipient_mismatch")
                claimed = db.execute(
                    "UPDATE max_events SET state='ATTACHMENT_NOTICE_UNKNOWN' "
                    "WHERE event_key=? AND state='ATTACHMENT_REJECTED'", (row["event_key"],),
                ).rowcount
        except FinancialHold:
            return False
        except Conflict:
            # A revoked recipient or unavailable entitlement must not get a message.
            with self.store.db(write=True) as db:
                db.execute("UPDATE max_events SET state='ATTACHMENT_NOTICE_BLOCKED' "
                           "WHERE event_key=? AND state='ATTACHMENT_REJECTED'", (row["event_key"],))
            return True
        if not claimed:
            return False
        try:
            ack = transport.send_notice(recipient, ATTACHMENT_NOTICE)["message"]
            if str(ack["recipient"]["user_id"]) != recipient or not valid_message_id(ack["body"]["mid"]):
                return True
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            return True  # Never repeat a send with an ambiguous outcome.
        with self.store.db(write=True) as db:
            db.execute("UPDATE max_events SET state='ATTACHMENT_NOTICE_ACK' "
                       "WHERE event_key=? AND state='ATTACHMENT_NOTICE_UNKNOWN'", (row["event_key"],))
        return True

    def _dialogue_reply_once(self, *, navigation_only=False):
        profile = self.adapter.commercial_profile
        if self.notice_transport is None or profile is None or not self.adapter.dialogue:
            return False
        from .budget import FinancialHold, policy_for, require_worker_authority

        with self.store.db() as db:
            holds = tuple(db.execute("SELECT inference_hold,delivery_hold FROM controls").fetchone())
            if self.adapter.onboarding_only and holds != (1, 1):
                return False
            row = db.execute(
                "SELECT q.*,e.digest,e.state AS event_state FROM max_dialogue_replies q "
                "JOIN max_events e USING(event_key) WHERE q.state='READY' AND e.route='v7' "
                "AND (NOT ? OR e.state IN ('ONBOARDING','NAVIGATION')) ORDER BY q.rowid LIMIT 1",
                (holds[1] or navigation_only,),
            ).fetchone()
        if not row:
            return False
        key, recipient = row["event_key"], row["recipient"]
        onboarding = row["event_state"] == "ONBOARDING"
        linked_menu = row["event_state"] == "NAVIGATION"
        try:
            if onboarding:
                if (not profile.phone_onboarding or row["kind"] not in (
                            max_contact.REPLY_KIND, navigation.LINKED_PHONE, navigation.WELCOME
                        )
                        or row["company"] is not None or row["case_id"] is not None):
                    raise Conflict("notice_recipient_unconfirmed")
                profile.require_routed_event(key, row["digest"])
            elif linked_menu:
                if (not profile.dashboard_admission or row["kind"] not in navigation.KINDS
                        or row["company"] is None or row["case_id"] is not None
                        or dashboard_routes.phone_route_company(self.store, profile, recipient) != row["company"]):
                    raise Conflict("notice_recipient_unconfirmed")
                profile.require_routed_event(key, row["digest"])
            else:
                profile.require_runtime(self.store)
                profile.require_event(recipient, key, row["digest"])
            crm = self.adapter.crm.resolve(profile.bot, recipient, self.store.now()) if row["company"] else None
            with self.store.db(write=True) as db:
                if self.adapter.onboarding_only and tuple(db.execute(
                    "SELECT inference_hold,delivery_hold FROM controls"
                ).fetchone()) != (1, 1):
                    return False
                if not (onboarding or linked_menu):
                    if db.execute("SELECT delivery_hold FROM controls").fetchone()[0]:
                        return False
                    require_worker_authority(self.store, db, policy_for(db), recipient=recipient)
                if row["kind"] == pilot_technical.REPLY and (
                    profile.budget_scope != "closed_pilot"
                    or crm is None
                    or not pilot_technical.is_recipient(self.adapter.technical_profile, recipient)
                ):
                    raise Conflict("technical_recipient_revoked")
                if crm is not None:
                    access.require_active(db, recipient)
                    profile.require_membership(db, key, crm)
                    if row["case_id"]:
                        commercial.require_binding(db, row["case_id"], crm, profile.bot, recipient)
                elif row["kind"] != "access" and not onboarding:
                    raise Conflict("notice_recipient_unconfirmed")
                transport = self.notice_transport(recipient)
                if type(transport) is not MAXHTTPTransport or transport.recipient != recipient:
                    raise Conflict("max_recipient_mismatch")
                claim = db.execute(
                    "UPDATE max_dialogue_replies SET state='UNKNOWN' WHERE event_key=? AND state='READY'", (key,),
                ).rowcount
        except FinancialHold:
            return False
        except Conflict:
            with self.store.db(write=True) as db:
                db.execute("UPDATE max_dialogue_replies SET state='BLOCKED' WHERE event_key=? AND state='READY'", (key,))
            return True
        if not claim:
            return False
        try:
            options = navigation.options(
                row["kind"], phone_onboarding=profile.phone_onboarding and row["company"] is None,
            )
            ack = transport.send_notice(recipient, row["message"], **options)["message"]
            mid = ack["body"]["mid"]
            if str(ack["recipient"]["user_id"]) != recipient or not valid_message_id(mid):
                return True
        except (httpx.HTTPError, Conflict, KeyError, TypeError, ValueError):
            return True  # Never repeat a send with an ambiguous outcome.
        with self.store.db(write=True) as db:
            db.execute("UPDATE max_dialogue_replies SET state='API_ACK',mid=? "
                       "WHERE event_key=? AND state='UNKNOWN'", (mid, key))
        return True

    def work_once(self):
        if self.adapter.onboarding_only:
            return self._dialogue_reply_once(navigation_only=True)
        if self._dialogue_reply_once(navigation_only=True):
            return True
        # Download may repeat after restart, but adapter admission is durably deduplicated.
        with self.store.db(write=True) as db:
            row = db.execute(
                "SELECT * FROM max_events WHERE route='v7' AND ("
                "(state='READY' AND (deadline IS NULL OR deadline<=?)) OR "
                "(state='RUNNING' AND deadline<=?)) ORDER BY rowid LIMIT 1",
                (self.store.now(), self.store.now()),
            ).fetchone()
            if row:
                lease = secrets.token_hex(24)
                lease_seconds = 240 if self.adapter.voice is not None else 120
                db.execute(
                    "UPDATE max_events SET state='RUNNING',lease=?,deadline=? WHERE event_key=?",
                    (lease, self.store.now() + lease_seconds, row["event_key"]),
                )
        if not row:
            return self._dialogue_reply_once() or self._attachment_notice_once()
        try:
            result = self.adapter.receive(
                row["raw"].encode(), {"X-Max-Bot-Api-Secret": self.adapter.secret}
            )
            handled = result.get("case_id") or result.get("status") in ("dialogue", pilot_technical.REPLY, *navigation.KINDS)
            state = "DONE" if handled else "REJECTED"
            if not self.adapter.dialogue and self.notice_transport is not None and result.get("status") == "attachment_unavailable":
                state = "ATTACHMENT_REJECTED"
        except Conflict as exc:
            result = {}
            profile = self.adapter.commercial_profile
            held = profile is not None and profile.dashboard_admission and (
                isinstance(exc, FinancialHold) or str(exc) == "pilot_paused"
            )
            retriable = held or str(exc) in ("crm_unavailable", "commercial_route_unavailable")
            state = "READY" if self.adapter.crm is not None and retriable else "FAILED"
        except Exception:
            result = {}
            state = "FAILED"
        with self.store.db(write=True) as db:
            changed = db.execute(
                "UPDATE max_events SET state=?,case_id=?,lease=NULL,deadline=? WHERE event_key=? AND lease=? AND deadline>?",
                (
                    state,
                    result.get("case_id"),
                    self.store.now() + 30 if state == "READY" else None,
                    row["event_key"],
                    lease,
                    self.store.now(),
                ),
            ).rowcount
            if not changed:
                raise Conflict("stale_ingress_lease")
        return True


def authorize_delivery(store, actor, outbox_id, *, expires, public_beta=False, commercial_case=None):
    """Operator command only after owner authorization; never called by preparation."""
    actor.require("admin")
    if not store.now() < expires <= store.now() + 3600:
        raise Conflict("permit_expiry")
    with store.db(write=True) as db:
        row = db.execute(
            "SELECT o.*,r.digest FROM outbox o JOIN reports r ON r.id=o.report_id WHERE o.id=?",
            (outbox_id,),
        ).fetchone()
        config = db.execute("SELECT * FROM max_pilot_config").fetchone()
        if public_beta:
            from .budget import COMMERCIAL_SCOPES, ISOLATED_SCOPES, policy_for, require_worker_authority
            from .release import require_delivery_evidence

            policy = policy_for(db)
            if (
                policy.scope not in COMMERCIAL_SCOPES
                or (policy.scope in ISOLATED_SCOPES and commercial_case is None)
                or db.execute("SELECT delivery_hold FROM controls").fetchone()[0]
            ):
                raise Conflict("public_delivery_hold")
            require_worker_authority(store, db, policy, case=commercial_case,
                                     recipient=row["recipient"] if row else None)
            if (
                not row
                or not db.execute(
                    "SELECT 1 FROM decisions WHERE report_id=? AND action='APPROVE'",
                    (row["report_id"],),
                ).fetchone()
            ):
                raise Conflict("approval_required")
            require_delivery_evidence(store, db, row["report_id"], auto_required=False,
                                      restricted_allowed=commercial_case is not None)
        if (
            not row
            or row["state"] != "READY"
            or (not public_beta and row["recipient"] != config["user_id"])
        ):
            raise Conflict("permit_scope")
        from .delivery import BLOCKING_ATTEMPT, READY_REPORT
        from .commercial import case_filter

        if db.execute(f"SELECT 1 FROM outbox o WHERE o.id=? AND EXISTS({BLOCKING_ATTEMPT})",
                      (outbox_id,)).fetchone():
            raise Conflict("delivery_attempt_already_started")
        if not db.execute(
            READY_REPORT + case_filter(db, "r.case_id", commercial_case is not None)
            + " AND o.id=? AND (? IS NULL OR r.case_id=?)",
            (int(access.mode() == "open_beta"), store.now(), outbox_id, commercial_case, commercial_case),
        ).fetchone():
            raise Conflict("delivery_gate_closed")
        prior = db.execute(
            "SELECT p.* FROM max_delivery_permits p WHERE p.outbox_id=? AND p.expires>? "
            "AND NOT EXISTS(SELECT 1 FROM max_delivery_use u WHERE u.permit_id=p.id) ORDER BY p.expires DESC LIMIT 1",
            (outbox_id, store.now()),
        ).fetchone()
        if prior:
            if (prior["recipient"], prior["digest"], prior["bot_id"]) != (
                row["recipient"], row["digest"], config["bot_id"]
            ):
                raise Conflict("permit_scope")
            return prior["id"]
        ident = secrets.token_hex(16)
        db.execute(
            "INSERT INTO max_delivery_permits VALUES(?,?,?,?,?,?,?)",
            (
                ident,
                outbox_id,
                row["recipient"],
                row["digest"],
                config["bot_id"],
                expires,
                actor.name,
            ),
        )
        return ident


def app(receiver, *, forward_v66=None):
    """Unregistered isolated endpoint; optional existing handler for future routing.

    Foreign events are NOT acknowledged unless the existing handler commits them.
    Never configure this endpoint as a second subscription on the same bot.
    """
    from fastapi import FastAPI, Request
    from fastapi.responses import JSONResponse

    api = FastAPI()

    @api.post("/webhook")
    async def webhook(request: Request):
        raw = bytearray()
        async for chunk in request.stream():
            raw.extend(chunk)
            if len(raw) > 100_000:
                return JSONResponse({"error": "too_large"}, status_code=413)
        try:
            result = receiver.accept(bytes(raw), dict(request.headers))
            if result.get("route") == "v66":
                if forward_v66 is None:
                    return JSONResponse(
                        {"error": "production_route_not_connected"}, status_code=503
                    )

                # Reconstruct the consumed ASGI body for the untouched legacy handler.
                async def replay_body():
                    return {
                        "type": "http.request",
                        "body": bytes(raw),
                        "more_body": False,
                    }

                return await forward_v66(
                    Request(request.scope, replay_body), bytes(raw)
                )
            return result
        except Conflict as e:
            if str(e) == "crm_unavailable":
                return JSONResponse({"error": "commercial_service_unavailable"}, status_code=503)
            return JSONResponse({"error": str(e)}, status_code=403)
        except Exception:
            return JSONResponse({"error": "storage_unavailable"}, status_code=503)

    return api
