"""Opt-in hook for the existing authenticated ingress; never a second webhook."""

import hashlib
import hmac
import re
import httpx

from . import access, max_contact, max_start, navigation
from .store import Conflict, canonical
from .provider import strict_json


def _route_key(bot, message_id):
    return hashlib.sha256(canonical([bot, message_id]).encode()).hexdigest()


class IngressBridge:
    def __init__(self, store, *, secret, pilot_user, enabled=False, legacy_users=(),
                 v7_users=(), bot_id=None, legacy_new_events=True, exclusive_v7=False,
                 admission_mode="allowlist", dashboard_admission=False):
        if not secret or len(secret) < 24:
            raise Conflict("bridge_secret_required")
        if admission_mode not in ("allowlist", "crm") or (
            admission_mode == "crm" and (
                not exclusive_v7 or legacy_new_events or not bot_id
                or pilot_user is not None or v7_users or legacy_users
            )
        ):
            raise Conflict("invalid_local_route_profile")
        self.store, self.secret = store, secret
        self.crm_admission = admission_mode == "crm"
        self.dashboard_admission = dashboard_admission
        self.enabled = enabled
        self.cutover_users = {str(user) for user in v7_users}
        self.v7_users = self.cutover_users.copy()
        if pilot_user is not None:
            self.v7_users.add(str(pilot_user))
        self.bot_id = str(bot_id) if bot_id is not None else None
        self.legacy_users = {str(x) for x in legacy_users}
        self.legacy_new_events = legacy_new_events
        self.exclusive_v7 = exclusive_v7
        with store.db(write=True) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS bridge_routes(event_id TEXT PRIMARY KEY,digest TEXT NOT NULL,route TEXT NOT NULL CHECK(route IN ('v7','v66')))"
            )
            for verb in ("UPDATE", "DELETE"):
                db.execute(
                    f"CREATE TRIGGER IF NOT EXISTS bridge_routes_no_{verb.lower()} BEFORE {verb} ON bridge_routes BEGIN SELECT RAISE(ABORT,'immutable route'); END"
                )

    def owns_user(self, subject):
        if subject in self.v7_users:
            return True
        if not self.dashboard_admission:
            return False
        from .dashboard_routes import contains

        with self.store.db() as db:
            return contains(db, subject)

    def _needs_selective_routing(self, event_type, subject, message_id):
        if subject not in self.legacy_users and self.owns_user(subject):
            return True
        if event_type != "message_created" or not message_id:
            return False
        # A previous V7 owner must survive allowlist changes and altered retries.
        with self.store.db() as db:
            return db.execute(
                "SELECT 1 FROM bridge_routes WHERE event_id=? AND route='v7'",
                (_route_key(self.bot_id, message_id),),
            ).fetchone() is not None

    def route(self, raw, headers, *, legacy_owned=False, legacy_event_type=None,
              legacy_subject=None, legacy_message_id=None, onboarding=False):
        supplied = next(
            (v for k, v in headers.items() if k.lower() == "x-max-bot-api-secret"), ""
        )
        if not isinstance(supplied, str) or not hmac.compare_digest(
            supplied.encode(), self.secret.encode()
        ):
            raise Conflict("webhook_unauthenticated")
        if (self.legacy_new_events and not self.exclusive_v7 and not self.crm_admission
                and self.bot_id is not None and legacy_event_type is not None
                and legacy_event_type != "bot_started" and not onboarding
                and not self._needs_selective_routing(legacy_event_type, legacy_subject, legacy_message_id)):
            # The authenticated webhook has already normalized the legacy event.
            # Preserve its format and size contract for clients outside the pilot.
            return "v66"
        if not isinstance(raw, bytes) or len(raw) > 100_000:
            raise Conflict("invalid_message")
        event = strict_json(raw)
        if not isinstance(event, dict):
            raise Conflict("invalid_message")
        actor = event.get("user")
        started = (
            event.get("update_type") == "bot_started" and self.bot_id
            and isinstance(actor, dict) and actor.get("is_bot") is False
        )
        if event.get("update_type") != "message_created" and not started:
            if self.crm_admission and not legacy_owned:
                # No V7 handler. A retry or a legacy fallback cannot handle it in this scope.
                return "ignored"
            if legacy_owned or self.legacy_new_events:
                return "v66"
            raise Conflict("legacy_ingress_paused")
        try:
            if started:
                user, mid = max_start.identify(event)
                bot, private = self.bot_id, True
            else:
                message = event["message"]
                user = str(message["sender"]["user_id"])
                mid = message["body"]["mid"]
                bot = str(message["recipient"]["user_id"])
                private = (message["sender"].get("is_bot") is False
                           and message["recipient"].get("chat_type") == "dialog")
            if self.crm_admission and not legacy_owned and not private:
                return "ignored"
            if not isinstance(mid, str) or not 1 <= len(mid) <= 160:
                raise ValueError()
            if self.crm_admission:
                access.identity(user)
        except (AttributeError, KeyError, TypeError, ValueError):
            raise Conflict("invalid_message") from None
        if self.bot_id is not None and bot != self.bot_id:
            raise Conflict("wrong_bot")
        phone_event = (self.dashboard_admission or self.crm_admission) and max_contact.is_contact(event)
        key = _route_key(bot, mid)
        digest = hashlib.sha256(canonical(event).encode()).hexdigest()
        with self.store.db(write=True) as db:
            old = db.execute(
                "SELECT digest,route FROM bridge_routes WHERE event_id=?", (key,)
            ).fetchone()
            if old:
                if old["digest"] != digest:
                    raise Conflict("event_content_conflict")
                return old["route"]
            from .dashboard_routes import contains

            enrolled = self.dashboard_admission and contains(db, user)
            eligible = (
                (self.crm_admission or user in self.v7_users or enrolled or phone_event) and user not in self.legacy_users
                and private
            )
            linked_menu = (self.dashboard_admission and (enrolled or user in self.v7_users)
                           and navigation.linked_control(event, bot) is not None)
            if legacy_owned:
                route = "v66"
            elif eligible and (self.enabled or phone_event or linked_menu):
                route = "v7"
            elif user in self.cutover_users or enrolled or not self.legacy_new_events:
                # Pause new work without transferring ownership or acknowledging it.
                raise Conflict("v7_ingress_paused" if eligible else "legacy_ingress_paused")
            else:
                route = "v66"
            db.execute("INSERT INTO bridge_routes VALUES(?,?,?)", (key, digest, route))
        return route

    async def dispatch(self, raw, headers, *, forward_v7, forward_v66):
        # An ambiguous v7 acceptance never falls back to v6 (which would duplicate work).
        route = self.route(raw, headers)
        if route == "ignored":
            return route
        if route == "v7":
            return await forward_v7(raw, headers)
        if self.exclusive_v7:
            raise Conflict("legacy_ingress_paused")
        return await forward_v66(raw, headers)


def read_route_profile(path):
    from .private_files import private_read

    try:
        config = strict_json(private_read(path, 8192))
        required = {"schema", "accept_new_v7", "route_db", "bot", "v7_users",
                    "legacy_users", "internal_secret_file"}
        if (not isinstance(config, dict)
                or set(config) - {"legacy_new_events", "exclusive_v7", "admission_mode", "dashboard_admission"} != required
                or config["schema"] != "agro.v7.max-route/v1"
                or type(config["accept_new_v7"]) is not bool
                or type(config.get("legacy_new_events", True)) is not bool
                or type(config.get("exclusive_v7", False)) is not bool
                or type(config.get("dashboard_admission", False)) is not bool
                or not isinstance(config["v7_users"], list)
                or not isinstance(config["legacy_users"], list)):
            raise ValueError()
        config["legacy_new_events"] = config.get("legacy_new_events", True)
        config["exclusive_v7"] = config.get("exclusive_v7", False)
        config["admission_mode"] = config.get("admission_mode", "allowlist")
        config["bot"] = access.identity(config["bot"])
        users = [access.identity(item) for item in config["v7_users"]]
        legacy = [access.identity(item) for item in config["legacy_users"]]
        if (config["admission_mode"] not in ("allowlist", "crm")
                or (config["admission_mode"] == "allowlist" and config["accept_new_v7"]
                    and not (users or config.get("dashboard_admission", False)))
                or (config["admission_mode"] == "crm" and (
                    not config["exclusive_v7"] or users or legacy
                ))
                or set(users) & set(legacy)
                or (config["exclusive_v7"] and config["legacy_new_events"])
                or (config.get("dashboard_admission", False)
                    and (config["admission_mode"] != "allowlist" or legacy))):
            raise ValueError()
        token = private_read(config["internal_secret_file"], 257).decode("ascii").removesuffix("\n")
        if not re.fullmatch(r"[a-zA-Z0-9_-]{24,256}", token):
            raise ValueError()
        return config, token
    except (OSError, ValueError, TypeError, KeyError):
        raise Conflict("invalid_local_route_profile") from None


class MAXForwarder:
    """Hook for the one authenticated legacy webhook. No independent subscription."""

    URL = "http://127.0.0.1:8077/internal/max"
    HEALTH_URL = "http://127.0.0.1:8077/health"

    def __init__(self, bridge, target_secret, *, transport=None):
        if (not re.fullmatch(r"[a-zA-Z0-9_-]{24,256}", target_secret)
                or (transport is not None and type(transport) is not httpx.MockTransport)):
            raise Conflict("invalid_local_forwarder")
        self.bridge, self.target_secret, self.transport = bridge, target_secret, transport

    @classmethod
    def from_file(cls, path, webhook_secret):
        from .store import Store

        config, token = read_route_profile(path)
        return cls(IngressBridge(
            Store(config["route_db"]), secret=webhook_secret, pilot_user=None,
            enabled=config["accept_new_v7"], v7_users=config["v7_users"],
            legacy_users=config["legacy_users"], bot_id=config["bot"],
            legacy_new_events=config["legacy_new_events"],
            exclusive_v7=config["exclusive_v7"],
            admission_mode=config["admission_mode"],
            dashboard_admission=config.get("dashboard_admission", False),
        ), token)

    async def dashboard_intake_open(self):
        try:
            async with httpx.AsyncClient(
                transport=self.transport, trust_env=False, follow_redirects=False, timeout=2,
            ) as client:
                response = await client.get(self.HEALTH_URL)
            if response.status_code == 200 and len(response.content) <= 8192:
                status = response.json()
                return isinstance(status, dict) and status.get("dashboard_intake_open") is True
        except (httpx.HTTPError, ValueError):
            pass
        return False

    async def forward(self, raw, headers, *, legacy_owned=False, legacy_completed=False,
                      legacy_subject=None, legacy_event_type=None, legacy_message_id=None, onboarding=False,
                      intake_paused=False):
        route = self.bridge.route(
            raw, headers, legacy_owned=legacy_owned, legacy_event_type=legacy_event_type,
            legacy_subject=legacy_subject, legacy_message_id=legacy_message_id, onboarding=onboarding,
        )
        if route == "ignored":
            return route
        if route != "v7":
            if self.bridge.exclusive_v7:
                if self.bridge.crm_admission and legacy_owned and legacy_completed:
                    return "legacy_duplicate"
                raise Conflict("legacy_ingress_paused")
            if (legacy_event_type not in (None, "message_created") and not legacy_owned
                    and self.bridge.enabled and legacy_subject in self.bridge.v7_users
                    and legacy_subject not in self.bridge.legacy_users):
                # This update has no V7 handler. Do not start a parallel legacy session.
                return "ignored"
            return None
        if legacy_owned:
            raise Conflict("max_ingress_ownership_conflict")
        try:
            event = strict_json(raw)
            if event["update_type"] == "bot_started":
                _, mid = max_start.identify(event)
                expected_key = _route_key(self.bridge.bot_id, mid)
            else:
                message = event["message"]
                expected_key = _route_key(str(message["recipient"]["user_id"]), message["body"]["mid"])
            menu = self.bridge.dashboard_admission and navigation.linked_control(event, self.bridge.bot_id)
            async with httpx.AsyncClient(
                transport=self.transport, trust_env=False, follow_redirects=False,
                timeout=18 if onboarding or max_contact.is_contact(event) or menu else 5,
            ) as client:
                reply = await client.post(self.URL, content=raw, headers={
                    "Content-Type": "application/json", "X-Max-Bot-Api-Secret": self.target_secret,
                    "X-Agroscan-Intake-Paused": "1" if intake_paused else "0",
                })
            data = reply.json() if reply.status_code == 200 and len(reply.content) <= 8192 else {}
            statuses = ("persisted", "duplicate")
            if self.bridge.crm_admission or self.bridge.exclusive_v7 or self.bridge.owns_user(legacy_subject):
                statuses += ("denied",)
            if (data.get("route") != "v7" or data.get("status") not in statuses
                    or data.get("event_id") != expected_key):
                raise ValueError()
        except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
            raise Conflict("v7_ingress_retry_required") from None
        return "denied" if data["status"] == "denied" else "persisted"
