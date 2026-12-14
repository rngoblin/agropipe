"""MAX event contract with isolated commercial intake. No subscriptions."""

import base64
import hashlib
import hmac
import re
import secrets
import os
import sqlite3
from pathlib import Path
from . import access, commercial, conversation, intake, max_contact, max_start, pilot_technical, texts
from .images import normalize_images
from .store import Conflict, canonical
from .provider import strict_json


ERRORS = {"access_denied": texts.TEXT["access"], "invalid_message": texts.TEXT["invalid"],
          "accepted": texts.TEXT["queue"]}
ATTACHMENT_NOTICE = texts.TEXT["photo_error"]


def acceptance_message(store):
    if access.mode() == "open_beta":
        from .budget import summary

        if summary(store)["live_hold"]:
            return texts.TEXT["paused_processing"]
    return ERRORS["accepted"]


class MockMAX:
    """Persistent fake remote service. A repeat send creates a DUPLICATE, like an
    API without idempotency support. Outbox logic must prevent those calls."""

    def __init__(self, path, attachments=None):
        self.path = Path(path)
        self.attachments = attachments or {}
        self.mode = "success"
        if (
            not self.path.is_absolute()
            or self.path.is_symlink()
            or self.path.parent.stat().st_mode & 0o077
        ):
            raise Conflict("private_mock_storage_required")
        if not self.path.exists():
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
            with sqlite3.connect(self.path) as db:
                db.execute(
                    "CREATE TABLE messages(mid TEXT PRIMARY KEY,operation TEXT,recipient TEXT,digest TEXT)"
                )
                db.execute("PRAGMA application_id=1095193165")
        with sqlite3.connect(self.path) as db:
            if db.execute("PRAGMA application_id").fetchone()[0] != 1095193165:
                raise Conflict("foreign_mock_database")
        if self.path.stat().st_mode & 0o077 or any(
            p.is_symlink() for p in self.path.parents
        ):
            raise Conflict("private_mock_storage_required")

    def attachment(self, url):
        if url not in self.attachments:
            raise Conflict("attachment_unavailable")
        return self.attachments[url]

    def audio(self, url):
        from .max_http import AUDIO_MIME
        from .voice import MAX_BYTES

        data, mime = self.attachment(url)
        if mime not in AUDIO_MIME or len(data) > MAX_BYTES:
            raise Conflict("voice_unusable")
        return data, mime

    def send_pdf(self, operation, recipient, pdf):
        if self.mode == "fail_before_send":
            raise TimeoutError("mock_transport_failure")
        mid = "mock-" + secrets.token_hex(12)
        with sqlite3.connect(self.path) as db:
            db.execute(
                "INSERT INTO messages VALUES(?,?,?,?)",
                (mid, operation, recipient, hashlib.sha256(pdf).hexdigest()),
            )
        if self.mode == "crash_after_send":
            raise SystemExit("simulated_process_crash")
        if self.mode == "lose_ack":
            raise TimeoutError("ambiguous_confirmation")
        return {
            "message": {"body": {"mid": mid}, "recipient": {"user_id": int(recipient)}}
        }

    def receipt(self, operation):
        with sqlite3.connect(self.path) as db:
            rows = db.execute(
                "SELECT mid,recipient,digest FROM messages WHERE operation=?",
                (operation,),
            ).fetchall()
        if len(rows) != 1:
            raise Conflict("receipt_unresolved")
        return dict(zip(("mid", "recipient", "digest"), rows[0]))

    def count(self):
        with sqlite3.connect(self.path) as db:
            return db.execute("SELECT count(*) FROM messages").fetchone()[0]


class MAXAdapter:
    def __init__(
        self,
        store,
        transport,
        *,
        webhook_secret,
        bot_scope="offline-bot",
        pilot_user=None,
        public_beta=False,
        crm=None,
        commercial_profile=None,
        voice=None,
        dialogue=False,
        recovery_config=None,
        technical_profile=None,
        release='',
        onboarding_only=False,
        finance_bootstrap=False,
    ):
        from .commercial_profile import CommercialProfile
        from .max_http import MAXHTTPTransport

        if onboarding_only and (commercial_profile is None or not dialogue):
            raise Conflict("phone_onboarding_requires_commercial_profile")
        if finance_bootstrap and (onboarding_only or commercial_profile is None):
            raise Conflict("finance_closed_pilot_required")
        if commercial_profile is not None:
            if (type(commercial_profile) is not CommercialProfile or type(crm) is not commercial.CRM
                    or not crm.live or type(transport) is not MAXHTTPTransport or not public_beta
                    or bot_scope != commercial_profile.bot or pilot_user is not None):
                raise Conflict("commercial_live_transport_disabled")
            commercial_profile.require_runtime(store, crm=crm, onboarding_only=onboarding_only,
                                               finance_bootstrap=finance_bootstrap)
        elif crm is not None and (type(crm) is not commercial.CRM or crm.live or type(transport) is not MockMAX):
            raise Conflict("commercial_live_transport_disabled")
        if technical_profile is not None and (commercial_profile is None
                or commercial_profile.budget_scope != "closed_pilot" or not dialogue):
            raise Conflict("technical_profile_outside_pilot")
        self.technical_profile, self.release = technical_profile, release
        self.recovery_config = recovery_config
        self.crm = crm
        self.commercial_profile = commercial_profile
        self.voice = voice
        self.dialogue = dialogue and commercial_profile is not None
        self.public_beta = public_beta
        self.onboarding_only = onboarding_only
        if public_beta and not onboarding_only and not finance_bootstrap:
            from .budget import policy_for, require_worker_authority

            with store.db() as db:
                policy = policy_for(db)
                expected = commercial_profile.budget_scope if commercial_profile else "public_beta"
                if policy.scope != expected:
                    raise Conflict("public_authority_required")
                require_worker_authority(store, db, policy)

        if type(transport) is not MockMAX:
            if type(transport) is not MAXHTTPTransport or (
                not public_beta and pilot_user != transport.recipient
            ):
                raise Conflict("live_max_hold")
            with store.db() as db:
                config = db.execute("SELECT * FROM max_pilot_config").fetchone()
            if (not public_beta and config["user_id"] != pilot_user) or config[
                "bot_id"
            ] != bot_scope:
                raise Conflict("pilot_identity_changed")
        self.pilot_user = pilot_user
        if not isinstance(webhook_secret, str) or not re.fullmatch(
            r"[A-Za-z0-9_-]{24,256}", webhook_secret
        ):
            raise Conflict("weak_webhook_secret")
        self.store = store
        self.transport = transport
        self.secret = webhook_secret
        self.scope = bot_scope

    def require_commercial_event(self, event, user, mid):
        if self.commercial_profile is not None:
            if self.commercial_profile.isolated:
                self.commercial_profile.require_runtime(self.store)
            if self.commercial_profile.budget_scope == "closed_pilot":
                with self.store.db() as db:
                    if any(db.execute("SELECT inference_hold,delivery_hold FROM controls").fetchone()):
                        raise Conflict("pilot_paused")
            key = hashlib.sha256(canonical([self.scope, mid]).encode()).hexdigest()
            digest = hashlib.sha256(canonical(event).encode()).hexdigest()
            self.commercial_profile.require_event(user, key, digest)

    def _materials(self, body, payload, *, guided, beta):
        try:
            # Explicit lightweight intake syntax; no crop inferred from arbitrary text.
            if not guided and payload["crop"] == "UNKNOWN" and not beta:
                raise ValueError()
            if len(payload["text"]) > 8000:
                raise ValueError()
            attachments = body.get("attachments", [])
            if not isinstance(attachments, list) or not (0 if guided else 1) <= len(attachments) <= (
                5 if self.voice is not None else 4
            ):
                raise ValueError()
            if any(not isinstance(item, dict) for item in attachments):
                raise ValueError()
            audio = [item for item in attachments if item.get("type") == "audio"]
            if audio:
                if self.voice is None or len(audio) != 1:
                    raise Conflict("voice_unusable")
                source = self.transport.audio(audio[0]["payload"]["url"])
                if self.dialogue:
                    from .privacy import minimize_text
                    from .voice import LocalVoice, VoiceTranscript

                    if isinstance(self.voice, LocalVoice):
                        speech = self.voice.analyze(*source)
                    else:
                        value = minimize_text(self.voice(*source))
                        speech = VoiceTranscript(value, value, "")
                    transcript, spoken, note = conversation.voice_materials(speech)
                    payload["context"] = {**spoken["context"], **payload["context"]}
                    if payload["crop"] == "UNKNOWN":
                        payload["crop"] = spoken["crop"]
                    payload["voice_notes"] = [note]
                else:
                    transcript = self.voice(*source)
                payload["text"] = "\n\n".join(filter(None, (payload["text"], transcript)))
                if len(payload["text"]) > 8000:
                    raise Conflict("voice_unusable")
            if sum(item.get("type") == "image" for item in attachments) > 4:
                raise ValueError()
            photos = []
            for index, item in enumerate(attachments):
                if item["type"] != "image":
                    if guided:
                        continue
                    raise ValueError()
                try:
                    content, media = self.transport.attachment(item["payload"]["url"])
                except (Conflict, KeyError, TypeError):
                    return {"status": "attachment_unavailable", "message": ATTACHMENT_NOTICE}
                if len(content) > 2_000_000:
                    raise ValueError()
                photos.append(
                    {
                        "id": f"photo-{index + 1}",
                        "media_type": media,
                        "base64": base64.b64encode(content).decode(),
                    }
                )
            if not guided:
                normalize_images(photos)
            payload["photos"] = photos
        except (KeyError, TypeError, ValueError) as error:
            if isinstance(error, Conflict) and str(error) == "voice_unusable":
                return {"status": "invalid_message", "message": texts.TEXT["voice_error"]}
            return {
                "status": "invalid_message",
                "message": texts.TEXT["invalid"],
            }
        return None

    def _receive_dialogue(self, event, client, mid, body, text):
        key = hashlib.sha256(canonical([self.scope, mid]).encode()).hexdigest()
        digest = hashlib.sha256(canonical(event).encode()).hexdigest()
        command = conversation.control(text)
        attachments = body.get("attachments") or []
        mixed = isinstance(attachments, list) and any(
            isinstance(item, dict) and item.get("type") not in ("image", "audio")
            for item in attachments
        )
        if attachments and not text.startswith("/") and command != "start_new":
            command = None
        with self.store.db() as db:
            access.require_active(db, client)
        entitlement = self.crm.resolve(self.scope, client, self.store.now())
        self.commercial_profile.require_company(self.store, client, entitlement)
        with self.store.db() as db:
            self.commercial_profile.require_membership(db, key, entitlement)
            if saved := conversation.saved_reply(db, key):
                return saved
        if (self.technical_profile is not None and not attachments
                and text.strip().casefold() == pilot_technical.COMMAND):
            with self.store.db(write=True) as db:
                access.require_active(db, client)
                self.commercial_profile.require_membership(db, key, entitlement)
                if saved := conversation.saved_reply(db, key):
                    return saved
                if pilot_technical.is_recipient(self.technical_profile, client):
                    result = {"case_id": None, "status": pilot_technical.REPLY,
                              "message": pilot_technical.status(db, bot=self.scope, identity=client,
                                                                entitlement=entitlement, release=self.release)}
                else:
                    result = {"case_id": None, "status": "invalid_message", "message": texts.TEXT["invalid"]}
                conversation.enqueue(db, key, client, entitlement, result)
                return result
        payload = target = None
        error = None
        if command in (None, "start_new"):
            try:
                _, target, payload = intake.parse(text if command is None else "")
            except ValueError:
                error = {"status": "invalid_message", "message": texts.TEXT["invalid"]}
            if payload is not None:
                error = self._materials(body, payload, guided=True, beta=True)
                conversation.mark_finalization(payload, text)
                for note in payload.get("voice_notes", ()):
                    note["id"] = key
        with self.store.db(write=True) as db:
            access.require_active(db, client)
            self.commercial_profile.require_membership(db, key, entitlement)
            if saved := conversation.saved_reply(db, key):
                return saved
            if error:
                result = {**error, "case_id": None}
                conversation.enqueue(db, key, client, entitlement, result)
                return result
            return conversation.handle(self.store, db, bot=self.scope, client=client, entitlement=entitlement,
                                       key=key, digest=digest, raw=text, payload=payload, target=target,
                                       command=command, mixed_media=mixed, recovery_config=self.recovery_config)

    def receive(self, raw, headers):
        if self.onboarding_only:
            raise Conflict("onboarding_only")
        secret = next(
            (v for k, v in headers.items() if k.lower() == "x-max-bot-api-secret"), ""
        )
        if not isinstance(secret, str) or not hmac.compare_digest(
            secret.encode(), self.secret.encode()
        ):
            raise Conflict("webhook_unauthenticated")
        if not isinstance(raw, bytes) or len(raw) > 100_000:
            raise Conflict("invalid_message")
        event = strict_json(raw)
        if not isinstance(event, dict):
            raise Conflict("invalid_message")
        if max_contact.is_contact(event):
            raise Conflict("max_contact_requires_onboarding")
        if self.dialogue and event.get("update_type") == "bot_started":
            try:
                client, mid = max_start.identify(event)
            except (AttributeError, KeyError, TypeError, ValueError):
                raise Conflict("invalid_message") from None
            self.require_commercial_event(event, client, mid)
            return self._receive_dialogue(event, client, mid, {}, "/start")
        if self.crm is None and access.mode() == "open_beta" and event.get("update_type") == "bot_started":
            try:
                client = access.identity(str(event["user"]["user_id"]))
                if event["user"].get("is_bot") is not False:
                    raise ValueError()
                if self.pilot_user is not None and client != self.pilot_user:
                    raise ValueError()
            except (KeyError, TypeError, ValueError):
                raise Conflict("invalid_message") from None
            with self.store.db(write=True) as db:
                access.register_beta(self.store, db, client)
            return {"status": "open_beta", "message": access.WELCOME}
        try:
            if event["update_type"] != "message_created":
                raise ValueError()
            message = event["message"]
            client = access.identity(str(message["sender"]["user_id"]))
            if message["sender"].get("is_bot") is not False:
                raise ValueError()
            if message["recipient"].get("chat_type") != "dialog":
                raise ValueError()
            if self.crm is not None and str(message["recipient"].get("user_id")) != self.scope:
                raise ValueError()
            body = message["body"]
            mid = body["mid"]
            text = body.get("text", "")
            if text is None and (self.voice is not None or self.dialogue):
                text = ""
            if (
                not isinstance(mid, str)
                or not re.fullmatch(r"[A-Za-z0-9:._-]{1,160}", mid)
                or not isinstance(text, str)
            ):
                raise ValueError()
        except (KeyError, TypeError, ValueError):
            raise Conflict("invalid_message") from None
        if self.pilot_user is not None and client != self.pilot_user:
            raise Conflict("pilot_user_denied")
        self.require_commercial_event(event, client, mid)
        if self.dialogue:
            return self._receive_dialogue(event, client, mid, body, text)
        beta = access.mode() == "open_beta"
        if self.crm is not None and text.split(maxsplit=1)[:1] in (["/start"], ["/activate"]):
            raise Conflict("commercial_identity_required")
        if self.crm is None and beta and (
            text.split(maxsplit=1)[:1] == ["/start"] or text.startswith("/activate")
        ):
            with self.store.db(write=True) as db:
                access.register_beta(self.store, db, client)
            return {"status": "open_beta", "message": access.WELCOME}
        # Tokens never reach durable ingress, case payload, logs or model prompts.
        if self.crm is None and text.startswith("/activate "):
            try:
                access.activate(
                    self.store, text.removeprefix("/activate ").strip(), client
                )
            except Conflict:
                return {"status": "access_denied", "message": ERRORS["access_denied"]}
            return {"status": "activated", "message": texts.TEXT["registered"]}
        key = hashlib.sha256(canonical([self.scope, mid]).encode()).hexdigest()
        digest = hashlib.sha256(canonical(event).encode()).hexdigest()
        try:
            guided, target, payload = intake.parse(text)
            guided = guided or type(self.transport) is not MockMAX or self.crm is not None or self.voice is not None
        except ValueError:
            return {"status": "invalid_message", "message": ERRORS["invalid_message"]}
        if self.crm:
            with self.store.db() as db:
                access.require_active(db, client)
        entitlement = self.crm.resolve(self.scope, client, self.store.now()) if self.crm else None
        with self.store.db(write=True) as db:
            access.require_active(db, client)
            if self.commercial_profile is not None and self.commercial_profile.crm_admission:
                self.commercial_profile.require_membership(db, key, entitlement)
            if guided and (saved := intake.replay(db, key, digest)):
                if entitlement:
                    commercial.require_binding(db, saved["case_id"], entitlement, self.scope, client)
                elif commercial.is_bound(db, saved["case_id"]):
                    raise Conflict("intake_case_unavailable")
                return saved
            old = db.execute(
                "SELECT * FROM ingress WHERE event_id=?", (key,)
            ).fetchone()
            if old:
                if old["digest"] != digest:
                    raise Conflict("event_content_conflict")
                return {
                    "status": "accepted",
                    "case_id": old["case_id"],
                    "message": acceptance_message(self.store),
                }
            try:
                if target:
                    if entitlement:
                        commercial.require_binding(db, target, entitlement, self.scope, client)
                    intake.owned_case(db, target, client, commercial=entitlement is not None)
                else:
                    if entitlement and not entitlement.can_start:
                        raise Conflict("crm_quota_exhausted")
                    access.grant_for(self.store, db, client)
            except Conflict:
                return {"status": "access_denied", "message": ERRORS["access_denied"]}
        error = self._materials(body, payload, guided=guided, beta=beta)
        if error:
            return error
        with self.store.db(write=True) as db:
            access.require_active(db, client)
            if (self.commercial_profile and self.commercial_profile.isolated
                    and target is None and not intake.replay(db, key, digest)):
                from .closed_e2e import limit_new_case

                limit_new_case(self.store, db, client)
            if guided:
                result = intake.record(
                    self.store, db, client, key, digest, payload, target, commercial=entitlement is not None,
                )
                if entitlement:
                    commercial.bind(db, result["case_id"], entitlement, self.scope, client)
                return result
            old = db.execute(
                "SELECT * FROM ingress WHERE event_id=?", (key,)
            ).fetchone()
            if old:
                if old["digest"] != digest:
                    raise Conflict("event_content_conflict")
                return {
                    "status": "accepted",
                    "case_id": old["case_id"],
                    "message": acceptance_message(self.store),
                }
            grant = access.grant_for(self.store, db, client)
            raw_payload = canonical(payload)
            case = self.store._accept(
                db, key, hashlib.sha256(raw_payload.encode()).hexdigest(), raw_payload
            )
            db.execute("INSERT INTO admissions VALUES(?,?,?)", (case, grant, client))
            db.execute("INSERT INTO ingress VALUES(?,?,?)", (key, digest, case))
            self.store._audit(db, case, "ACCESS_RESERVED", grant)
        return {
            "status": "accepted",
            "case_id": case,
            "message": acceptance_message(self.store),
        }
