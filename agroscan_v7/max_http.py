"""Prepared MAX wire transport. Not enabled by adapter/delivery live-HOLD gates.

No subscriptions, retries or import-time I/O. Tests supply httpx.MockTransport.
A future scoped pilot must explicitly wire this into admission/delivery gates.
"""

import hashlib
from urllib.parse import urlsplit
import httpx
from .store import Conflict

API = "https://platform-api2.max.ru"


class MAXHTTPTransport:
    def __init__(self, token, *, client, media_hosts, recipient):
        if not token or not str(recipient).isdigit() or not media_hosts:
            raise Conflict("invalid_max_configuration")
        if client.auth is not None or any(
            k in client.headers for k in ("authorization", "cookie")
        ):
            raise Conflict("dedicated_max_client_required")
        self._token = token
        self.client = client
        self.media_hosts = frozenset(media_hosts)
        self.recipient = str(recipient)
        self.on_upload = None
        self._receipts = {}
        self._attempted = set()

    def _media_url(self, url):
        try:
            p = urlsplit(url)
            if (
                p.scheme != "https"
                or p.hostname not in self.media_hosts
                or p.port not in (None, 443)
                or p.username
                or p.password
                or p.fragment
            ):
                raise ValueError()
        except (ValueError, TypeError):
            raise Conflict("max_media_origin_denied") from None
        return url

    def _json(self, method, path, **kwargs):
        try:
            response = self.client.request(
                method,
                API + path,
                headers={"Authorization": self._token},
                timeout=10,
                follow_redirects=False,
                **kwargs,
            )
            if not 200 <= response.status_code < 300:
                raise Conflict("max_http_rejected")
            return response.json()
        except (httpx.HTTPError, ValueError):
            # Never surface headers, signed URLs, response content or request objects.
            raise Conflict("max_transport_uncertain") from None

    def attachment(self, url):
        url = self._media_url(url)
        try:
            with self.client.stream(
                "GET", url, timeout=10, follow_redirects=False
            ) as r:
                if r.status_code != 200:
                    raise Conflict("max_attachment_unavailable")
                media = r.headers.get("content-type", "").split(";")[0].lower()
                if media not in ("image/jpeg", "image/png", "image/webp"):
                    raise Conflict("max_attachment_type")
                data = bytearray()
                for chunk in r.iter_bytes():
                    data.extend(chunk)
                    if len(data) > 2_000_000:
                        raise Conflict("max_attachment_too_large")
            return bytes(data), media
        except httpx.HTTPError:
            raise Conflict("max_attachment_unavailable") from None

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
        try:
            upload = self._json("POST", "/uploads", params={"type": "file"})
            url = self._media_url(upload["url"])
            # Upload URL is a capability; do not forward the bot's Authorization.
            response = self.client.post(
                url,
                files={"data": ("agroscan.pdf", pdf, "application/pdf")},
                timeout=10,
                follow_redirects=False,
            )
            if response.status_code != 200:
                raise Conflict("max_upload_failed")
            token = response.json()["token"]
            if not isinstance(token, str) or not token:
                raise ValueError()
            if self.on_upload is not None:
                self.on_upload(operation, token, hashlib.sha256(pdf).hexdigest())
            ack = self._json(
                "POST",
                "/messages",
                params={"user_id": self.recipient},
                json={"attachments": [{"type": "file", "payload": {"token": token}}]},
            )
            message = ack["message"]
            mid = message["body"]["mid"]
            if (
                not isinstance(mid, str)
                or not mid
                or str(message["recipient"]["user_id"]) != self.recipient
            ):
                raise ValueError()
            if not any(
                a.get("type") == "file" and a.get("payload", {}).get("token") == token
                for a in message["body"].get("attachments", [])
            ):
                raise ValueError()
            self._receipts[operation] = {
                "mid": mid,
                "recipient": self.recipient,
                "digest": hashlib.sha256(pdf).hexdigest(),
            }
            return ack
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            raise Conflict("max_transport_uncertain") from None

    def receipt(self, operation):
        # Receipt means accepted message, NOT human reading or remote byte verification.
        if operation not in self._receipts:
            raise Conflict("receipt_unresolved")
        return dict(self._receipts[operation])
