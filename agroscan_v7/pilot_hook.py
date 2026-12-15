"""Private invitation routing in the existing authenticated MAX webhook."""

import hashlib
import hmac
import os
import re
import time
from pathlib import Path

from . import max_contact, navigation
from .ingress_bridge import MAXForwarder, _route_key
from .max_start import identify
from .private_files import private_read
from .provider import strict_json
from .store import Conflict, canonical


class Pilot:
    def __init__(self, path, webhook_secret, *, closed_pilot=None, dashboard_finance=None):
        if closed_pilot is None:
            closed_pilot = os.environ.get("AGROSCAN_V7_CLOSED_PILOT_EDGE") == "1"
        if dashboard_finance is None:
            dashboard_finance = os.environ.get("AGROSCAN_V7_DASHBOARD_FINANCE_EDGE") == "1"
        self.target = MAXForwarder.from_file(path, webhook_secret)
        bridge = self.target.bridge
        if dashboard_finance and not (closed_pilot and bridge.dashboard_admission):
            raise Conflict("dashboard_finance_edge_scope_required")
        self.dashboard_finance = dashboard_finance
        size = len(bridge.cutover_users)
        if not (bridge.bot_id and not bridge.exclusive_v7 and not bridge.crm_admission
                and bridge.legacy_new_events
                and (bridge.dashboard_admission or 1 <= size <= (30 if closed_pilot else 1))
                and not bridge.legacy_users and not bridge.enabled
                and (closed_pilot or not bridge.dashboard_admission)):
            raise Conflict("invalid_guarded_webhook_profile")
        directory = Path(path).parent
        self.maximum_window = 7 * 86400 if closed_pilot else 2700
        self.arm = directory / ("pilot-until" if closed_pilot else "arm-until")
        history = strict_json(private_read(directory / "historical-v7-routes.json", 256_000))
        if (not isinstance(history, dict) or set(history) != {"bot", "routes"}
                or history["bot"] != bridge.bot_id or not isinstance(history["routes"], dict)):
            raise Conflict("invalid_e2e_route_history")
        self.history = history["routes"]
        for key, entry in self.history.items():
            if (not re.fullmatch(r"[a-f0-9]{64}", key) or not isinstance(entry, dict)
                    or set(entry) != {"digest", "accepted"}
                    or not isinstance(entry["digest"], str)
                    or not re.fullmatch(r"[a-f0-9]{64}", entry["digest"])
                    or type(entry["accepted"]) is not bool):
                raise Conflict("invalid_e2e_route_history")
        with bridge.store.db() as db:
            self.claimed = {row[0] for row in db.execute("SELECT event_id FROM bridge_routes WHERE route='v7'")}

    def _open(self):
        try:
            expires = int(private_read(self.arm, 20).strip())
            now = time.time()
            return now < expires <= now + self.maximum_window
        except (OSError, ValueError):
            return False

    def _key(self, normalized, body):
        if normalized.event_type == "bot_started":
            try:
                _, mid = identify(body)
            except (Conflict, KeyError, TypeError, ValueError):
                return None
        elif normalized.event_type == "message_created":
            mid = normalized.source_event_id
        else:
            return None
        return _route_key(self.target.bridge.bot_id, mid)

    def _claimed(self, key):
        if key is None:
            return False
        with self.target.bridge.store.db() as db:
            if not db.execute("SELECT 1 FROM bridge_routes WHERE event_id=? AND route='v7'", (key,)).fetchone():
                return False
        self.claimed.add(key)
        return True

    @property
    def public_menu_bot(self):
        bridge = self.target.bridge
        return bridge.bot_id if bridge.dashboard_admission else None

    def _linked_command(self, normalized, body):
        bridge = self.target.bridge
        if bridge.dashboard_admission and bridge.owns_user(normalized.serialization_key):
            return navigation.linked_control(body, bridge.bot_id)
        return None

    def linked_menu(self, normalized, body):
        return self._linked_command(normalized, body) is not None

    def owns_event(self, normalized, body):
        key = self._key(normalized, body)
        return key in self.history or key in self.claimed or self._claimed(key)

    def match(self, normalized, body):
        key = self._key(normalized, body)
        if key in self.history or key in self.claimed:
            return True
        bridge = self.target.bridge
        onboarding = bridge.dashboard_admission and max_contact.is_contact(body)
        if not onboarding and not bridge.owns_user(normalized.serialization_key):
            return False
        if normalized.event_type in ("bot_started", "message_callback"):
            return True
        message = body.get("message", {})
        recipient = message.get("recipient", {})
        return (normalized.event_type == "message_created" and recipient.get("chat_type") == "dialog"
                and str(recipient.get("user_id")) == bridge.bot_id
                and message.get("sender", {}).get("is_bot") is False)

    async def forward(self, raw, headers, event, legacy):
        bridge = self.target.bridge
        supplied = next((v for k, v in headers.items() if k.lower() == "x-max-bot-api-secret"), "")
        if not isinstance(supplied, str) or not hmac.compare_digest(supplied, bridge.secret):
            raise Conflict("webhook_unauthenticated")
        payload = strict_json(raw)
        key = self._key(event, payload)
        if historical := self.history.get(key):
            digest = hashlib.sha256(canonical(payload).encode()).hexdigest()
            if legacy is not None or digest != historical["digest"] or not historical["accepted"]:
                raise Conflict("historical_v7_event_unresolved")
            return "historical_duplicate"
        claimed = self._claimed(key)
        if legacy is not None:
            if claimed:
                raise Conflict("max_ingress_ownership_conflict")
            return "legacy_duplicate"
        if event.event_type == "message_callback":
            return "ignored"
        onboarding = bridge.dashboard_admission and max_contact.is_contact(payload)
        command = self._linked_command(event, payload)
        if self.dashboard_finance:
            # Trust only the current state from the loopback managed worker.
            needs_intake = not onboarding and command in (None, "начать диагностику")
            active = needs_intake and await self.target.dashboard_intake_open()
        else:
            active = self._open()
        if not active and not claimed and not onboarding and command is None:
            # Keep ownership with V7 through watchdog pauses and the end of the window.
            # The webhook returns a retryable response without inserting anything into legacy.
            raise Conflict("v7_ingress_paused")
        bridge.enabled = active
        try:
            result = await self.target.forward(raw, headers, legacy_subject=event.serialization_key,
                                               legacy_event_type=event.event_type,
                                               legacy_message_id=event.source_event_id, onboarding=onboarding,
                                               intake_paused=not active)
        finally:
            self._claimed(key)
        if result is None:
            raise Conflict("v7_ingress_ownership_required")
        return result
