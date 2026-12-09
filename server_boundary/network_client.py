"""Provider-neutral mTLS client for serialized remote job envelopes."""
from __future__ import annotations

import http.client
import json
import socket
import ssl
import time
from dataclasses import dataclass
from pathlib import Path

from safe_errors import safe_error_category

from .errors import (
    CapacityError,
    MalformedNetworkResponse,
    NetworkAuthenticationError,
    NetworkTimeoutError,
    NetworkTransportError,
    RemoteJobPending,
    RemoteServiceError,
    UnknownRemoteJob,
)
from .limits import BoundaryLimits


@dataclass(frozen=True)
class NetworkTimeouts:
    connect_seconds: float = 3.0
    response_seconds: float = 150.0

    def __post_init__(self):
        if self.connect_seconds <= 0 or self.response_seconds <= 0:
            raise ValueError("network timeouts must be positive")


class HTTPSRemoteTransport:
    """Send exact P0.5 bytes over bounded mutually authenticated TLS."""

    def __init__(
        self,
        *,
        host: str,
        port: int,
        ca_certificate: Path | str,
        client_certificate: Path | str,
        client_private_key: Path | str,
        server_name: str | None = None,
        timeouts: NetworkTimeouts | None = None,
        limits: BoundaryLimits | None = None,
        max_delivery_attempts: int = 2,
        retry_delay_seconds: float = 0.05,
    ):
        if not 1 <= port <= 65535:
            raise ValueError("network port is invalid")
        if not 1 <= max_delivery_attempts <= 3:
            raise ValueError("transport delivery attempts must be between one and three")
        self.host = host
        self.server_name = server_name or host
        self.port = port
        self.timeouts = timeouts or NetworkTimeouts()
        self.limits = limits or BoundaryLimits()
        self.max_delivery_attempts = max_delivery_attempts
        self.retry_delay_seconds = retry_delay_seconds
        context = ssl.create_default_context(ssl.Purpose.SERVER_AUTH, cafile=str(ca_certificate))
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(str(client_certificate), str(client_private_key))
        self._context = context

    def send(self, serialized: bytes) -> bytes:
        self.limits.validate_request_bytes(serialized)
        return self._post_with_retry("/v1/jobs/execute", serialized)

    def reconcile(self, serialized: bytes) -> bytes:
        self.limits.validate_request_bytes(serialized)
        return self._post_with_retry("/v1/jobs/reconcile", serialized)

    def reasoning_review(self, serialized: bytes) -> bytes:
        self.limits.validate_request_bytes(serialized)
        return self._post_with_retry("/v1/jobs/reasoning-review", serialized)

    def cancel(self, serialized: bytes) -> str:
        self.limits.validate_request_bytes(serialized)
        _, state = self._request_once("POST", "/v1/jobs/cancel", serialized)
        if state is None:
            raise MalformedNetworkResponse("cancellation response did not include job state")
        return state

    def liveness(self) -> bool:
        return self.health_status("live")["status"] == "live"

    def readiness(self) -> bool:
        try:
            return self.health_status("ready")["status"] == "ready"
        except RemoteServiceError:
            return False

    def health_status(self, kind: str = "ready") -> dict:
        if kind not in {"live", "ready", "deployment"}:
            raise ValueError("health kind must be live, ready or deployment")
        body, _ = self._request_once("GET", f"/health/{kind}", None)
        value = json.loads(body)
        if not isinstance(value, dict):
            raise MalformedNetworkResponse("health response is not an object")
        return value

    def admission_status(self) -> dict:
        """Read authenticated 503 diagnostics; never reinterpret them as READY."""
        body, _ = self._request_once("GET", "/health/ready", None, inspect_not_ready=True)
        value = json.loads(body)
        if not isinstance(value, dict):
            raise MalformedNetworkResponse("health response is not an object")
        return value

    def _post_with_retry(self, path: str, serialized: bytes) -> bytes:
        last_error: Exception | None = None
        for attempt in range(1, self.max_delivery_attempts + 1):
            try:
                body, _ = self._request_once("POST", path, serialized)
                return body
            except (NetworkTimeoutError, CapacityError) as exc:
                last_error = exc
            except RemoteServiceError as exc:
                if exc.status_code not in {502, 503, 504}:
                    raise
                last_error = exc
            except NetworkTransportError as exc:
                last_error = exc
            if attempt < self.max_delivery_attempts:
                time.sleep(self.retry_delay_seconds)
        if last_error is None:
            raise NetworkTransportError("network transport ended without a result")
        raise last_error

    def _request_once(
        self,
        method: str,
        path: str,
        serialized: bytes | None,
        *, inspect_not_ready: bool = False,
    ) -> tuple[bytes, str | None]:
        connection = http.client.HTTPSConnection(
            self.server_name,
            self.port,
            context=self._context,
            timeout=self.timeouts.connect_seconds,
        )
        if self.host != self.server_name:
            connection._create_connection = lambda address, timeout, source_address: (  # type: ignore[attr-defined]
                socket.create_connection((self.host, self.port), timeout, source_address)
            )
        headers = {"Accept": "application/agro+json"}
        if serialized is not None:
            headers["Content-Type"] = "application/agro+json"
            headers["Content-Length"] = str(len(serialized))
        try:
            connection.connect()
            if connection.sock is None:
                raise NetworkTransportError("TLS connection has no socket")
            connection.sock.settimeout(self.timeouts.response_seconds)
            connection.request(method, path, body=serialized, headers=headers)
            response = connection.getresponse()
            declared = response.getheader("Content-Length")
            if declared is None or not declared.isdigit():
                raise MalformedNetworkResponse("response has no valid Content-Length")
            expected = int(declared)
            if expected > self.limits.max_response_bytes:
                raise MalformedNetworkResponse("response exceeds the configured byte limit")
            body = response.read(expected + 1)
            if len(body) != expected:
                raise MalformedNetworkResponse("HTTP response body is truncated")
            state = response.getheader("X-Agro-State")
            if (inspect_not_ready and method == "GET" and path == "/health/ready"
                    and serialized is None and response.status == 503):
                self.limits.validate_response_bytes(body)
                return body, state
            if response.status == 200:
                self.limits.validate_response_bytes(body)
                return body, state
            # Health 503 is an observation, never paid admission. Preserve the
            # bounded body so callers can see HOLD and reconcile existing jobs.
            if method == "GET" and path in {"/health/ready", "/health/deployment"} and response.status == 503:
                self.limits.validate_response_bytes(body)
                value = json.loads(body)
                expected = "not_ready" if path == "/health/ready" else "not_deployable"
                if not isinstance(value, dict) or value.get("status") != expected:
                    raise MalformedNetworkResponse("invalid unavailable health response")
                return body, state
            if response.status == 204:
                return body, state
            if response.status == 202:
                raise RemoteJobPending(state or "unknown_ambiguous")
            if response.status == 404:
                raise UnknownRemoteJob("Server B has no durable record for this job")
            if response.status in {401, 403}:
                raise NetworkAuthenticationError("Server B rejected machine authentication")
            if response.status in {429, 503}:
                raise CapacityError("Server B capacity is exhausted")
            category = "remote_failure"
            try:
                parsed = json.loads(body)
                if isinstance(parsed, dict) and isinstance(parsed.get("error"), str):
                    category = safe_error_category(parsed["error"], "remote_failure")
            except (UnicodeDecodeError, json.JSONDecodeError):
                category = "malformed_error_response"
            raise RemoteServiceError(response.status, category)
        except ssl.SSLError as exc:
            raise NetworkAuthenticationError("TLS authentication failed") from exc
        except (socket.timeout, TimeoutError) as exc:
            raise NetworkTimeoutError("network operation timed out") from exc
        except (ConnectionRefusedError, ConnectionResetError, http.client.HTTPException) as exc:
            raise NetworkTransportError("Server B connection failed") from exc
        except OSError as exc:
            raise NetworkTransportError("Server B network operation failed") from exc
        finally:
            connection.close()
