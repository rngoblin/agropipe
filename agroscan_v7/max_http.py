"""Prepared MAX wire transport. Not enabled by adapter/delivery live-HOLD gates.

No subscriptions, retries or import-time I/O. Tests supply httpx.MockTransport.
A future scoped pilot must explicitly wire this into admission/delivery gates.
"""

import hashlib
import math
import re
import time
from urllib.parse import urlsplit
import httpx
from . import navigation
from .store import Conflict

API = "https://platform-api2.max.ru"
# MAX documents this exact media origin. It is allowed only for photo downloads.
IMAGE_CDN = "i.oneme.ru"
FILE_UPLOAD_CDN = "fu.oneme.ru"
AUDIO_MIME = frozenset(("audio/ogg", "audio/opus", "application/ogg", "audio/mpeg",
                        "audio/mp4", "audio/x-m4a", "audio/wav", "audio/x-wav"))


def valid_message_id(value):
    return (isinstance(value, str) and len(value) <= 160
            and re.fullmatch(r"(?:mid\.)?[A-Za-z0-9_-]+", value) is not None)


class MAXHTTPTransport:
    def __init__(
        self,
        token,
        *,
        client,
        media_hosts,
        recipient,
        settle_seconds=10.0,
        readiness_timeout=30.0,
        initial_backoff=1.0,
        max_backoff=5.0,
        clock=None,
        sleep=None,
    ):
        if not token or not str(recipient).isdigit() or not media_hosts:
            raise Conflict("invalid_max_configuration")
        if client.auth is not None or any(
            k in client.headers for k in ("authorization", "cookie")
        ):
            raise Conflict("dedicated_max_client_required")
        bounds = (settle_seconds, readiness_timeout, initial_backoff, max_backoff)
        if any(
            type(x) not in (int, float) or not math.isfinite(x) or x <= 0
            for x in bounds
        ):
            raise Conflict("invalid_readiness_configuration")
        if (
            not settle_seconds < readiness_timeout <= 45
            or initial_backoff > max_backoff
        ):
            raise Conflict("invalid_readiness_configuration")
        self.settle_seconds, self.readiness_timeout = settle_seconds, readiness_timeout
        self.initial_backoff, self.max_backoff = initial_backoff, max_backoff
        self.clock, self.sleep = clock or time.monotonic, sleep or time.sleep
        self._token = token
        self.client = client
        self.media_hosts = frozenset(media_hosts)
        self.recipient = str(recipient)
        self.on_upload = None
        self.on_event = None
        self._operation = None
        self._phase = "preflight"
        self._receipts = {}
        self._attempted = set()

    def _media_url(self, url, *, photo=False, upload=False):
        try:
            p = urlsplit(url)
            if (
                p.scheme != "https"
                or (p.hostname not in self.media_hosts and not (photo and p.hostname == IMAGE_CDN)
                    and not (upload and p.hostname == FILE_UPLOAD_CDN))
                or p.port not in (None, 443)
                or p.username
                or p.password
                or p.fragment
            ):
                raise ValueError()
        except (ValueError, TypeError):
            raise Conflict("max_media_origin_denied") from None
        return url

    def _event(self, category, *, response=None, started=None, message_id=None):
        event = {"phase": self._phase, "category": category}
        if message_id is not None:
            event["message_id"] = message_id
        if started is not None:
            event["elapsed_seconds"] = round(time.monotonic() - started, 4)
        if response is not None:
            event["http_status"] = response.status_code
            event["body_sha256"] = hashlib.sha256(response.content).hexdigest()
            # Provider text, URLs, arbitrary codes and headers never enter diagnostics.
            try:
                code = response.json().get("code")
            except (ValueError, AttributeError):
                code = None
            if code in (
                "attachment.not.ready",
                "access.denied",
                "invalid.token",
                "attachment.not.found",
            ):
                event["provider_code"] = code
        if self.on_event is not None and self._operation is not None:
            self.on_event(self._operation, event)

    def _json(self, method, path, *, timeout=10, **kwargs):
        started = time.monotonic()
        try:
            response = self.client.request(
                method,
                API + path,
                headers={"Authorization": self._token},
                timeout=timeout,
                follow_redirects=False,
                **kwargs,
            )
        except httpx.HTTPError:
            self._event("network_uncertain", started=started)
            raise Conflict("max_transport_uncertain") from None
        self._event("http_response", response=response, started=started)
        if not 200 <= response.status_code < 300:
            raise Conflict("max_http_rejected")
        try:
            return response.json()
        except ValueError:
            self._event("invalid_json")
            raise Conflict("max_response_invalid") from None

    def contact_message(self, mid):
        if not valid_message_id(mid):
            raise Conflict("max_contact_invalid")
        try:
            result = self._json("GET", "/messages/" + mid, timeout=3)
            if not isinstance(result, dict):
                raise Conflict("max_response_invalid")
            return result.get("message", result)
        except Conflict:
            raise Conflict("max_contact_unavailable") from None

    def verify_contact(self, vcard, signature):
        from .max_contact import signed_phone

        return signed_phone(vcard, signature, self._token)

    def attachment(self, url):
        return self._download(url, {"image/jpeg", "image/png", "image/webp"}, 2_000_000, photo=True)

    def send_notice(self, recipient, text, *, finish_button=False, buttons=None, markdown=False):
        if recipient != self.recipient:
            raise Conflict("max_recipient_mismatch")
        body = {"text": text}
        if finish_button and buttons is None:
            buttons = navigation.options(navigation.CASE)["buttons"]
        if markdown:
            body["format"] = "markdown"
        if buttons:
            body["attachments"] = [{"type": "inline_keyboard", "payload": {
                "buttons": buttons,
            }}]
        return self._json("POST", "/messages", params={"user_id": recipient}, json=body)

    def audio(self, url):
        from .voice import MAX_BYTES

        return self._download(url, AUDIO_MIME, MAX_BYTES)

    def _download(self, url, formats, limit, *, photo=False):
        url = self._media_url(url, photo=photo)
        try:
            with self.client.stream(
                "GET", url, timeout=10, follow_redirects=False, headers={"Accept-Encoding": "identity"},
            ) as r:
                if r.status_code != 200:
                    raise Conflict("max_attachment_unavailable")
                media = r.headers.get("content-type", "").split(";")[0].lower()
                if media not in formats or r.headers.get("content-encoding", "identity") != "identity":
                    raise Conflict("max_attachment_type")
                data = bytearray()
                for chunk in r.iter_bytes():
                    data.extend(chunk)
                    if len(data) > limit:
                        raise Conflict("max_attachment_too_large")
            return bytes(data), media
        except httpx.HTTPError:
            raise Conflict("max_attachment_unavailable") from None

    def _wait_for_processing(self):
        """MAX documents a pause, not a file-status endpoint. Never claim READY.

        https://dev.max.ru/docs-api/methods/POST/uploads/
        Backoff divides the local wait into bounded checkpoints, NOT send retries.
        The deadline also catches a suspended worker before it can send late.
        """
        self._phase = "attachment_readiness"
        started = self.clock()
        delay = self.initial_backoff
        self._event("processing_wait_started")
        while True:
            elapsed = self.clock() - started
            if elapsed >= self.readiness_timeout:
                self._event("processing_wait_timeout")
                raise Conflict("max_readiness_timeout")
            if elapsed >= self.settle_seconds:
                self._event("processing_wait_complete_unverified")
                # Persisting the checkpoint can block; check the deadline again.
                if self.clock() - started >= self.readiness_timeout:
                    self._event("processing_wait_timeout")
                    raise Conflict("max_readiness_timeout")
                return
            self.sleep(min(delay, self.settle_seconds - elapsed))
            delay = min(delay * 2, self.max_backoff)

    def send_pdf(self, operation, recipient, pdf):
        if str(recipient) != self.recipient or operation in self._attempted:
            raise Conflict("max_dispatch_scope")
        if (
            not isinstance(pdf, bytes)
            or not pdf.startswith(b"%PDF-")
            or len(pdf) > 5_000_000
        ):
            raise Conflict("invalid_pdf")
        self._attempted.add(operation)
        self._operation = operation
        self._phase = "upload_url"
        try:
            upload = self._json("POST", "/uploads", params={"type": "file"})
            url = self._media_url(upload["url"], upload=True)
            # Upload URL is a capability; do not forward the bot's Authorization.
            self._phase = "upload_bytes"
            started = time.monotonic()
            response = self.client.post(
                url,
                files={"data": ("agroscan.pdf", pdf, "application/pdf")},
                timeout=10,
                follow_redirects=False,
            )
            self._event("http_response", response=response, started=started)
            if response.status_code != 200:
                raise Conflict("max_upload_failed")
            token = response.json()["token"]
            if not isinstance(token, str) or not token:
                raise ValueError()
            if self.on_upload is not None:
                self.on_upload(operation, token, hashlib.sha256(pdf).hexdigest())
            self._wait_for_processing()
            self._phase = "send_message"
            self._event("send_started")
            ack = self._json(
                "POST",
                "/messages",
                params={"user_id": self.recipient},
                json={"attachments": [{"type": "file", "payload": {"token": token}}]},
            )
            self._phase = "validate_ack"
            message = ack["message"]
            mid = message["body"]["mid"]
            if (
                not isinstance(mid, str)
                or not 1 <= len(mid) <= 256
                or any(ord(c) < 33 for c in mid)
            ):
                raise ValueError()
            # Preserve the candidate ID even when subsequent ACK validation fails.
            self._event("message_identified", message_id=mid)
            if str(message["recipient"]["user_id"]) != self.recipient:
                raise ValueError()
            attachments = message["body"].get("attachments")
            if not isinstance(attachments, list) or len(attachments) != 1:
                raise ValueError()
            attachment = attachments[0]
            if not isinstance(attachment, dict) or attachment.get("type") != "file":
                raise ValueError()
            payload = attachment.get("payload")
            if not isinstance(payload, dict):
                raise ValueError()
            # MAX's processed FileAttachment can have a new download token.
            # Bind that observed response shape to this request's filename/size;
            # token equality is only valid for the older echo-shaped response.
            if payload.get("token") != token:
                url = urlsplit(payload.get("url", ""))
                if (
                    attachment.get("filename") != "agroscan.pdf"
                    or type(attachment.get("size")) is not int
                    or attachment["size"] != len(pdf)
                    or not isinstance(payload.get("token"), str)
                    or not payload["token"]
                    or url.scheme != "https"
                    or url.hostname not in self.media_hosts | {"fd.oneme.ru"}
                    or url.username
                    or url.password
                    or url.port not in (None, 443)
                ):
                    raise ValueError()
            self._event("ack_validated")
            self._receipts[operation] = {
                "mid": mid,
                "recipient": self.recipient,
                "digest": hashlib.sha256(pdf).hexdigest(),
            }
            return ack
        except Conflict:
            raise
        except httpx.HTTPError:
            self._event("network_uncertain")
            raise Conflict("max_transport_uncertain") from None
        except (KeyError, TypeError, ValueError):
            self._event("response_validation_failed")
            raise Conflict("max_response_invalid") from None

    def receipt(self, operation):
        # Receipt means accepted message, NOT human reading or remote byte verification.
        if operation not in self._receipts:
            raise Conflict("receipt_unresolved")
        return dict(self._receipts[operation])
