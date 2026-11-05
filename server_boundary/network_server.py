"""Bounded mTLS HTTP service around the existing Server B boundary."""
from __future__ import annotations

import json
import os
import socket
import ssl
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from socketserver import ThreadingMixIn
from typing import Any, Callable

from .errors import (
    AuthenticationError,
    BoundaryError,
    CapacityError,
    ReplayRejected,
    ReplayAmbiguous,
    RemoteJobPending,
    UnknownRemoteJob,
)
from .limits import BoundaryLimits
from .security import canonical_json_bytes
from .server_b import ServerBService


class ExecutionDeadlineExceeded(BoundaryError):
    pass


class BoundaryApplication:
    def __init__(
        self,
        service: ServerBService,
        limits: BoundaryLimits,
        *,
        diagnostics: dict[str, Any] | None = None,
        readiness_check: Callable[[], dict[str, Any]] | None = None,
    ):
        self.service = service
        self.limits = limits
        self.diagnostics = dict(diagnostics or {})
        self.readiness_check = readiness_check
        self._executor = ThreadPoolExecutor(
            max_workers=limits.max_concurrent_jobs,
            thread_name_prefix="agro_b_worker",
        )
        self._job_capacity = threading.BoundedSemaphore(
            limits.max_concurrent_jobs + limits.max_pending_jobs
        )

    def execute(self, serialized: bytes) -> bytes:
        if not self._job_capacity.acquire(blocking=False):
            raise CapacityError("Server B job capacity is exhausted")
        owner = "network_" + uuid.uuid4().hex
        future = self._executor.submit(
            self.service.handle,
            serialized,
            execution_owner=owner,
        )
        future.add_done_callback(lambda _: self._job_capacity.release())
        try:
            return future.result(timeout=self.limits.execution_timeout_seconds)
        except FutureTimeout as exc:
            self.service.state_store.mark_owner_ambiguous(owner, datetime.now(timezone.utc))
            future.cancel()
            raise ExecutionDeadlineExceeded("Server B execution deadline exceeded") from exc
        except Exception:
            self.service.state_store.mark_owner_ambiguous(owner, datetime.now(timezone.utc))
            raise

    def ready(self) -> bool:
        return bool(self.readiness()["ok"])

    def readiness(self) -> dict[str, Any]:
        details: dict[str, Any] = {
            "ok": self.service.state_store.ready() and self.limits.max_concurrent_jobs > 0,
            "provider": self.service.provider.provider_name,
            # Пределы B отдаются, чтобы A сверил порядок цепочки таймаутов
            # до отправки задачи (owner_test_e2e.timeout_chain_violations).
            "provider_timeout_seconds": self.limits.max_provider_timeout_seconds,
            "execution_timeout_seconds": self.limits.execution_timeout_seconds,
        }
        if self.readiness_check is not None:
            runtime = self.readiness_check()
            details["ok"] = bool(details["ok"] and runtime.get("ok"))
            details.update(runtime)
        if getattr(self.service, 'routes', None):
            details.pop('provider', None)
        return details

    def close(self) -> None:
        self._executor.shutdown(wait=True, cancel_futures=True)


class BoundedThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        address,
        handler,
        application: BoundaryApplication,
        *,
        bind_and_activate: bool = True,
    ):
        self.application = application
        self._activity_lock = threading.Lock()
        self._last_activity = time.monotonic()
        self._active_requests = 0
        self._connection_capacity = threading.BoundedSemaphore(
            application.limits.max_concurrent_jobs
            + application.limits.max_pending_jobs
            + 2
        )
        self.request_queue_size = (
            application.limits.max_concurrent_jobs
            + application.limits.max_pending_jobs
            + 2
        )
        super().__init__(address, handler, bind_and_activate=bind_and_activate)

    @property
    def active_requests(self) -> int:
        with self._activity_lock:
            return self._active_requests

    @property
    def idle_seconds(self) -> float:
        with self._activity_lock:
            return max(0.0, time.monotonic() - self._last_activity)

    def _request_started(self) -> None:
        with self._activity_lock:
            self._active_requests += 1
            self._last_activity = time.monotonic()

    def _request_finished(self) -> None:
        with self._activity_lock:
            self._active_requests = max(0, self._active_requests - 1)
            self._last_activity = time.monotonic()

    def process_request(self, request, client_address):
        if not self._connection_capacity.acquire(blocking=False):
            try:
                request.sendall(
                    b"HTTP/1.1 503 Service Unavailable\r\n"
                    b"Content-Length: 0\r\nConnection: close\r\n\r\n"
                )
            finally:
                self.shutdown_request(request)
            return
        self._request_started()
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._request_finished()
            self._connection_capacity.release()

    def server_close(self):
        self.application.close()
        super().server_close()


class BoundaryRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "AgroBoundary/1"

    @property
    def application(self) -> BoundaryApplication:
        return self.server.application

    def log_message(self, format: str, *args: Any) -> None:
        return None

    def do_GET(self) -> None:
        if self.path == "/health/live":
            self._send_json(200, {"status": "live", **self.application.diagnostics})
            return
        if self.path == "/health/deployment":
            from .deployment_readiness import STATE
            details = self.application.readiness()
            details.pop('ok', None)
            allowed = details.get('deployment', {}).get('state') == STATE
            self._send_json(200 if allowed else 503, {
                **self.application.diagnostics, **details,
                'status': STATE if allowed else 'not_deployable'})
            return
        if self.path == "/health/ready":
            details = self.application.readiness()
            ready = bool(details.pop("ok"))
            self._send_json(
                200 if ready else 503,
                {
                    "status": "ready" if ready else "not_ready",
                    **self.application.diagnostics,
                    **details,
                },
            )
            return
        self._send_error(404, "not_found")

    def do_POST(self) -> None:
        content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip()
        if content_type != "application/agro+json":
            self._send_error(415, "unsupported_content_type")
            return
        declared = self.headers.get("Content-Length")
        if declared is None or not declared.isdigit():
            self._send_error(411, "content_length_required")
            return
        size = int(declared)
        if size > self.application.limits.max_request_bytes:
            self._send_error(413, "request_too_large")
            return
        self.connection.settimeout(10.0)
        body = self.rfile.read(size)
        if len(body) != size:
            self._send_error(400, "truncated_request")
            return
        try:
            if self.path == "/v1/jobs/execute":
                response = self.application.execute(body)
                self._send_bytes(200, response, "application/agro+json")
                return
            if self.path == "/v1/jobs/reconcile":
                response = self.application.service.reconcile(body)
                self._send_bytes(200, response, "application/agro+json")
                return
            if self.path == "/v1/jobs/reasoning-review":
                response = self.application.service.reasoning_review(body)
                self._send_bytes(200, response, "application/agro+json")
                return
            if self.path == "/v1/jobs/cancel":
                state = self.application.service.cancel_pending(body)
                self._send_bytes(204, b"", "application/json", state=state)
                return
            self._send_error(404, "not_found")
        except UnknownRemoteJob:
            self._send_error(404, "unknown_job")
        except RemoteJobPending as exc:
            self._send_json(202, {"state": exc.state}, state=exc.state)
        except CapacityError:
            self._send_error(503, "capacity_exhausted")
        except ExecutionDeadlineExceeded:
            self._send_error(504, "execution_timeout", state="unknown_ambiguous")
        except AuthenticationError:
            self._send_error(401, "authentication_rejected")
        except ReplayRejected:
            self._send_error(409, "REPLAY_REJECTED")
        except ReplayAmbiguous:
            self._send_error(409, "REPLAY_AMBIGUOUS")
        except BoundaryError:
            self._send_error(400, "boundary_rejected")
        except Exception:
            self._send_error(500, "internal_failure")

    def _send_error(self, status: int, category: str, state: str | None = None) -> None:
        self._send_json(status, {"error": category}, state=state)

    def _send_json(self, status: int, payload: dict[str, Any], state: str | None = None) -> None:
        self._send_bytes(status, canonical_json_bytes(payload), "application/json", state=state)

    def _send_bytes(
        self,
        status: int,
        body: bytes,
        content_type: str,
        *,
        state: str | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if state is not None:
            self.send_header("X-Agro-State", state)
        self.end_headers()
        if body:
            self.wfile.write(body)


def create_mtls_server(
    *,
    host: str,
    port: int,
    application: BoundaryApplication,
    server_certificate: Path | str,
    server_private_key: Path | str,
    client_ca_certificate: Path | str,
    inherited_socket: socket.socket | None = None,
) -> BoundedThreadingHTTPServer:
    activated = inherited_socket or systemd_activation_socket(host=host, port=port)
    server = BoundedThreadingHTTPServer(
        (host, port),
        BoundaryRequestHandler,
        application,
        bind_and_activate=activated is None,
    )
    if activated is not None:
        server.socket.close()
        server.socket = activated
        server.server_address = activated.getsockname()
        server.server_name = host
        server.server_port = port
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.verify_mode = ssl.CERT_REQUIRED
    context.load_cert_chain(str(server_certificate), str(server_private_key))
    context.load_verify_locations(cafile=str(client_ca_certificate))
    server.socket = context.wrap_socket(server.socket, server_side=True)
    return server


def systemd_activation_socket(*, host: str, port: int) -> socket.socket | None:
    """Take fd 3 only when systemd explicitly passed exactly one listener."""
    raw_fds = os.environ.get("LISTEN_FDS")
    raw_pid = os.environ.get("LISTEN_PID")
    if raw_fds is None and raw_pid is None:
        return None
    if raw_fds != "1" or raw_pid != str(os.getpid()):
        raise RuntimeError("invalid systemd socket activation context")
    listener = socket.socket(fileno=3)
    if (
        listener.family != socket.AF_INET
        or (listener.type & socket.SOCK_STREAM) != socket.SOCK_STREAM
    ):
        listener.close()
        raise RuntimeError("systemd activation socket type is invalid")
    address = listener.getsockname()
    if address[0] != host or address[1] != port:
        listener.close()
        raise RuntimeError("systemd activation socket address is invalid")
    return listener


def serve_until_idle(
    server: BoundedThreadingHTTPServer,
    *,
    idle_timeout_seconds: float,
    poll_seconds: float = 0.5,
) -> None:
    """Serve queued work and exit only after a quiet interval with no requests."""
    if idle_timeout_seconds <= 0:
        server.serve_forever(poll_interval=0.1)
        return
    server.timeout = max(0.05, min(poll_seconds, idle_timeout_seconds))
    while True:
        server.handle_request()
        if server.active_requests == 0 and server.idle_seconds >= idle_timeout_seconds:
            return
