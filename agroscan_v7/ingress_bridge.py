"""Opt-in hook for the existing authenticated ingress; never a second webhook."""

import hashlib
import hmac
from .store import Conflict, canonical
from .provider import strict_json


class IngressBridge:
    def __init__(self, store, *, secret, pilot_user, enabled=False, legacy_users=()):
        if not secret or len(secret) < 24:
            raise Conflict("bridge_secret_required")
        self.store, self.secret = store, secret
        self.pilot_user, self.enabled = str(pilot_user), enabled
        self.legacy_users = {str(x) for x in legacy_users}
        with store.db(write=True) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS bridge_routes(event_id TEXT PRIMARY KEY,digest TEXT NOT NULL,route TEXT NOT NULL CHECK(route IN ('v7','v66')))"
            )
            for verb in ("UPDATE", "DELETE"):
                db.execute(
                    f"CREATE TRIGGER IF NOT EXISTS bridge_routes_no_{verb.lower()} BEFORE {verb} ON bridge_routes BEGIN SELECT RAISE(ABORT,'immutable route'); END"
                )

    def route(self, raw, headers):
        supplied = next(
            (v for k, v in headers.items() if k.lower() == "x-max-bot-api-secret"), ""
        )
        if not isinstance(supplied, str) or not hmac.compare_digest(
            supplied.encode(), self.secret.encode()
        ):
            raise Conflict("webhook_unauthenticated")
        if not isinstance(raw, bytes) or len(raw) > 100_000:
            raise Conflict("invalid_message")
        event = strict_json(raw)
        if not isinstance(event, dict):
            raise Conflict("invalid_message")
        # Callback/legacy assembly semantics remain owned by v6 until a reviewed cutover.
        if event.get("update_type") != "message_created":
            return "v66"
        try:
            message = event["message"]
            user = str(message["sender"]["user_id"])
            mid = message["body"]["mid"]
            bot = str(message["recipient"]["user_id"])
            if not isinstance(mid, str) or not 1 <= len(mid) <= 160:
                raise ValueError()
        except (KeyError, TypeError, ValueError):
            raise Conflict("invalid_message") from None
        key = hashlib.sha256(canonical([bot, mid]).encode()).hexdigest()
        digest = hashlib.sha256(canonical(event).encode()).hexdigest()
        with self.store.db(write=True) as db:
            old = db.execute(
                "SELECT digest,route FROM bridge_routes WHERE event_id=?", (key,)
            ).fetchone()
            if old:
                if old["digest"] != digest:
                    raise Conflict("event_content_conflict")
                return old["route"]
            route = (
                "v7"
                if self.enabled
                and user == self.pilot_user
                and user not in self.legacy_users
                else "v66"
            )
            db.execute("INSERT INTO bridge_routes VALUES(?,?,?)", (key, digest, route))
        return route

    async def dispatch(self, raw, headers, *, forward_v7, forward_v66):
        # An ambiguous v7 acceptance never falls back to v6 (which would duplicate work).
        target = forward_v7 if self.route(raw, headers) == "v7" else forward_v66
        return await target(raw, headers)
