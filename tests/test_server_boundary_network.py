from __future__ import annotations

import concurrent.futures
import json
import os
import socket
import sqlite3
import ssl
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from intake_case_builder import build_intake_case, solid_jpeg
from llm_execution import MockLLMProvider, build_request
from llm_execution.contracts import GenerationRequirements
from llm_execution.providers import ProviderInputs, ProviderResponse
from server_boundary.b_service import _cleanup_stale_temporary
from server_boundary.durable_store import BJobState, SQLiteBJobStore
from server_boundary.errors import (
    CapacityError,
    CorrelationError,
    MalformedNetworkResponse,
    NetworkAuthenticationError,
    NetworkTimeoutError,
    NetworkTransportError,
    ProtocolError,
    RemoteJobPending,
    RemoteServiceError,
    UnknownRemoteJob,
)
from server_boundary.limits import BoundaryLimits
from server_boundary.network_client import HTTPSRemoteTransport, NetworkTimeouts
from server_boundary.network_server import (
    BoundaryApplication,
    create_mtls_server,
)
from server_boundary.release import PROTOCOL_VERSIONS
from server_boundary.server_a import ServerAClient
from server_boundary.server_b import ServerBService
from server_boundary.store import AJobStore


REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
FIXTURES = REPOSITORY_ROOT / "fixtures"
A_SECRET = b"a" * 32
B_SECRET = b"b" * 32
A_KEY_ID = "a-current"
B_KEY_ID = "b-current"


@dataclass(frozen=True)
class TLSMaterial:
    ca: Path
    server_cert: Path
    server_key: Path
    client_cert: Path
    client_key: Path


def _openssl(arguments: list[str], cwd: Path) -> None:
    subprocess.run(
        ["openssl", *arguments],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )


@pytest.fixture(scope="session")
def mtls_material(service_runtime_factory) -> TLSMaterial:
    # ключ и сертификаты сервера служба проверяет вместе с цепочкой предков –
    # корень от service_runtime_factory (tests/conftest.py), права выставляются явно
    root = service_runtime_factory("agro-mtls")
    ca_key = root / "ca.key"
    ca = root / "ca.crt"
    server_key = root / "server.key"
    server_csr = root / "server.csr"
    server_cert = root / "server.crt"
    client_key = root / "client.key"
    client_csr = root / "client.csr"
    client_cert = root / "client.crt"
    server_ext = root / "server.ext"
    client_ext = root / "client.ext"
    server_ext.write_text(
        "subjectAltName=DNS:localhost,IP:127.0.0.1\nextendedKeyUsage=serverAuth\n",
        encoding="utf-8",
    )
    client_ext.write_text("extendedKeyUsage=clientAuth\n", encoding="utf-8")
    _openssl(
        [
            "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
            "-keyout", str(ca_key), "-out", str(ca), "-subj", "/CN=Agro Test CA",
        ],
        root,
    )
    _openssl(
        [
            "req", "-newkey", "rsa:2048", "-nodes", "-keyout", str(server_key),
            "-out", str(server_csr), "-subj", "/CN=localhost",
        ],
        root,
    )
    _openssl(
        [
            "x509", "-req", "-in", str(server_csr), "-CA", str(ca),
            "-CAkey", str(ca_key), "-CAcreateserial", "-out", str(server_cert),
            "-days", "2", "-sha256", "-extfile", str(server_ext),
        ],
        root,
    )
    _openssl(
        [
            "req", "-newkey", "rsa:2048", "-nodes", "-keyout", str(client_key),
            "-out", str(client_csr), "-subj", "/CN=server-a-test",
        ],
        root,
    )
    _openssl(
        [
            "x509", "-req", "-in", str(client_csr), "-CA", str(ca),
            "-CAkey", str(ca_key), "-CAserial", str(root / "ca.srl"),
            "-out", str(client_cert), "-days", "2", "-sha256",
            "-extfile", str(client_ext),
        ],
        root,
    )
    for key in (ca_key, server_key, client_key):
        key.chmod(0o600)
    for certificate in (ca, server_cert, client_cert):
        certificate.chmod(0o644)
    return TLSMaterial(ca, server_cert, server_key, client_cert, client_key)


def _extraction_case(
    tmp_path: Path,
    name: str = "network_local_case",
    filenames: tuple[str, ...] = ("paper.jpg", "field.jpg", "row.jpg", "split.jpg", "ruler.jpg", "frame.jpg"),
) -> Path:
    """Кейс через настоящую сборку приёма (intake_case_builder): граница
    пропускает только кадры, учтённые приёмом (AUDIT.md, К3, задача Б)."""
    return build_intake_case(
        tmp_path / "cases",
        name,
        photos=[
            (filename, solid_jpeg((32, 32), (index * 20, index * 15, index * 10)))
            for index, filename in enumerate(filenames, start=1)
        ],
        files={
            "intake.md": (
                "съёмка: 10.09.2026\n"
                "обращение: 10.09.2026\n"
                "тип: оценка_состояния\n"
                "культура: кукуруза\n"
            ),
            "voice.txt": "Цель уборки – зерно.\n",
        },
    )


def _reasoning_case(tmp_path: Path, name: str = "network_reasoning_case") -> Path:
    return build_intake_case(
        tmp_path / "cases",
        name,
        files={
            target: (FIXTURES / source).read_bytes()
            for source, target in (
                ("extraction_kukuruza_zerno.json", "extraction.json"),
                ("r09/score_kukuruza_zerno.json", "score.json"),
                ("cropcalc_kukuruza_zerno.json", "cropcalc.json"),
            )
        },
    )


def _a_client() -> ServerAClient:
    return ServerAClient(
        signing_key_id=A_KEY_ID,
        signing_secret=A_SECRET,
        b_verification_keys={B_KEY_ID: B_SECRET},
    )


def _create_cleared_job(client, request, case_dir, **kwargs):
    if request.ordered_media:
        clearance = client.approve_privacy_clearance(
            request,
            case_dir,
            actor="hermetic-test-operator",
        )
        kwargs["privacy_clearance_id"] = clearance.clearance_id
    return client.create_job(request, case_dir, **kwargs)


def _b_service(
    root: Path,
    store: SQLiteBJobStore,
    *,
    provider=None,
    limits: BoundaryLimits | None = None,
) -> ServerBService:
    return ServerBService(
        a_verification_keys={A_KEY_ID: A_SECRET},
        signing_key_id=B_KEY_ID,
        signing_secret=B_SECRET,
        temporary_root=root / "b-temporary",
        provider=provider or MockLLMProvider(),
        state_store=store,
        limits=limits,
    )


def _job(case_dir: Path, stage: str = "extraction"):
    client = _a_client()
    request = build_request(stage, case_dir)
    job = _create_cleared_job(client, request, case_dir)
    return client, job, client.serialize_job(job)


class SimulatedCrash(RuntimeError):
    pass


class CrashAtCheckpoint(ServerBService):
    def __init__(self, *args, checkpoint: str, **kwargs):
        super().__init__(*args, **kwargs)
        self.checkpoint = checkpoint

    def _checkpoint(self, name, job):
        if name == self.checkpoint:
            raise SimulatedCrash(name)


def _crashing_service(root: Path, store: SQLiteBJobStore, checkpoint: str, provider=None):
    return CrashAtCheckpoint(
        a_verification_keys={A_KEY_ID: A_SECRET},
        signing_key_id=B_KEY_ID,
        signing_secret=B_SECRET,
        temporary_root=root / "b-temporary",
        provider=provider or MockLLMProvider(),
        state_store=store,
        checkpoint=checkpoint,
    )


@pytest.mark.integration
def test_sqlite_completed_job_survives_b_restart_without_second_execution(tmp_path):
    case_dir = _extraction_case(tmp_path)
    client, job, serialized = _job(case_dir)
    store = SQLiteBJobStore(tmp_path / "b-state.sqlite3")
    first_provider = MockLLMProvider()
    first_service = _b_service(tmp_path, store, provider=first_provider)

    first = first_service.handle(serialized)
    restarted_store = SQLiteBJobStore(store.path)
    assert restarted_store.recover_running(time_now()) == 0
    second_provider = MockLLMProvider()
    restarted_service = _b_service(tmp_path, restarted_store, provider=second_provider)
    second = restarted_service.handle(serialized)

    assert second == first
    assert first_provider.calls == 1
    assert second_provider.calls == 0
    assert restarted_store.get(job.job_id).state == BJobState.SUCCEEDED
    assert client.accept_result(second, case_dir).is_file()


def time_now():
    from datetime import datetime, timezone

    return datetime.now(timezone.utc)


@pytest.mark.integration
def test_restart_after_accept_resumes_once_from_accepted(tmp_path):
    case_dir = _extraction_case(tmp_path)
    _, job, serialized = _job(case_dir)
    store = SQLiteBJobStore(tmp_path / "b-state.sqlite3")
    first_provider = MockLLMProvider()
    service = _crashing_service(tmp_path, store, "after_accepted", first_provider)

    with pytest.raises(SimulatedCrash):
        service.handle(serialized)
    assert store.get(job.job_id).state == BJobState.ACCEPTED
    assert first_provider.calls == 0

    restarted_provider = MockLLMProvider()
    restarted = _b_service(tmp_path, SQLiteBJobStore(store.path), provider=restarted_provider)
    response = restarted.handle(serialized)
    assert restarted_provider.calls == 1
    assert SQLiteBJobStore(store.path).get(job.job_id).state == BJobState.SUCCEEDED
    assert response


@pytest.mark.integration
def test_restart_during_execution_becomes_ambiguous_and_is_not_retried(tmp_path):
    case_dir = _extraction_case(tmp_path)
    _, job, serialized = _job(case_dir)
    store = SQLiteBJobStore(tmp_path / "b-state.sqlite3")
    provider = MockLLMProvider()
    service = _crashing_service(tmp_path, store, "after_running", provider)

    with pytest.raises(SimulatedCrash):
        service.handle(serialized)
    assert store.get(job.job_id).state == BJobState.RUNNING
    assert provider.calls == 0

    restarted_store = SQLiteBJobStore(store.path)
    assert restarted_store.recover_running(time_now()) == 1
    restarted_provider = MockLLMProvider()
    restarted = _b_service(tmp_path, restarted_store, provider=restarted_provider)
    with pytest.raises(RemoteJobPending) as exc:
        restarted.handle(serialized)
    assert exc.value.state == "ambiguous"
    assert restarted_provider.calls == 0


@pytest.mark.integration
def test_restart_after_durable_result_returns_it_without_execution(tmp_path):
    case_dir = _extraction_case(tmp_path)
    _, job, serialized = _job(case_dir)
    store = SQLiteBJobStore(tmp_path / "b-state.sqlite3")
    first_provider = MockLLMProvider()
    service = _crashing_service(tmp_path, store, "after_durable_result", first_provider)

    with pytest.raises(SimulatedCrash):
        service.handle(serialized)
    durable = store.get(job.job_id)
    assert durable.state == BJobState.SUCCEEDED
    assert durable.signed_result
    assert first_provider.calls == 1

    restarted_provider = MockLLMProvider()
    restarted = _b_service(tmp_path, SQLiteBJobStore(store.path), provider=restarted_provider)
    assert restarted.handle(serialized) == durable.signed_result
    assert restarted_provider.calls == 0


class DropAfterSendTransport:
    def __init__(self, service: ServerBService):
        self.service = service
        self.response: bytes | None = None

    def send(self, serialized: bytes) -> bytes:
        self.response = self.service.handle(serialized)
        raise NetworkTransportError("simulated lost response")

    def reconcile(self, serialized: bytes) -> bytes:
        return self.service.reconcile(serialized)

    def cancel(self, serialized: bytes) -> str:
        return self.service.cancel_pending(serialized)


@pytest.mark.integration
def test_a_restart_reconciles_lost_response_and_duplicate_result(tmp_path):
    case_dir = _extraction_case(tmp_path)
    client, job, _ = _job(case_dir)
    store = SQLiteBJobStore(tmp_path / "b-state.sqlite3")
    provider = MockLLMProvider()
    service = _b_service(tmp_path, store, provider=provider)
    transport = DropAfterSendTransport(service)

    with pytest.raises(NetworkTransportError):
        client.run_remote(job, case_dir, transport)
    assert AJobStore(case_dir).status(job.job_id).value == "unknown_ambiguous"
    assert provider.calls == 1

    restarted_a = _a_client()
    restored_job = restarted_a.resume_job(case_dir, job.job_id)
    target = restarted_a.reconcile_remote(restored_job, case_dir, transport)
    assert target.is_file()
    assert provider.calls == 1
    assert restarted_a.accept_result(transport.response, case_dir) == target
    assert provider.calls == 1


@pytest.mark.integration
def test_cancelled_accepted_job_does_not_start(tmp_path):
    case_dir = _extraction_case(tmp_path)
    client, job, serialized = _job(case_dir)
    store = SQLiteBJobStore(tmp_path / "b-state.sqlite3")
    crashing = _crashing_service(tmp_path, store, "after_accepted")
    with pytest.raises(SimulatedCrash):
        crashing.handle(serialized)
    service = _b_service(tmp_path, SQLiteBJobStore(store.path))

    assert service.cancel_pending(serialized) == "cancelled"
    with pytest.raises(RemoteJobPending) as exc:
        service.handle(serialized)
    assert exc.value.state == "cancelled"
    assert service.provider.calls == 0
    client.cancel_job(case_dir, job.job_id)


@pytest.mark.integration
def test_worker_failure_after_claim_becomes_ambiguous(tmp_path):
    case_dir = _extraction_case(tmp_path)
    _, job, serialized = _job(case_dir)
    store = SQLiteBJobStore(tmp_path / "b-state.sqlite3")
    service = _crashing_service(tmp_path, store, "after_running")
    application = BoundaryApplication(service, BoundaryLimits())

    with pytest.raises(SimulatedCrash):
        application.execute(serialized)
    assert store.get(job.job_id).state == BJobState.AMBIGUOUS
    application.close()


@pytest.mark.fast
def test_b_startup_cleanup_removes_only_stale_remote_directories(tmp_path):
    root = tmp_path / "b-temporary"
    stale = root / "remote_job_dead_attempt"
    unrelated = root / "operator_note"
    stale.mkdir(parents=True)
    unrelated.mkdir()
    (stale / "sanitized.txt").write_text("temporary", encoding="utf-8")
    (unrelated / "keep.txt").write_text("keep", encoding="utf-8")

    assert _cleanup_stale_temporary(root) == 1
    assert not stale.exists()
    assert (unrelated / "keep.txt").read_text(encoding="utf-8") == "keep"


@pytest.mark.integration
@pytest.mark.parametrize(
    ("limit_name", "limit_value", "message"),
    (
        ("max_request_bytes", 100, "serialized request"),
        ("max_images", 5, "too many images"),
        ("max_single_image_bytes", 100, "image exceeds"),
        ("max_text_artifact_bytes", 10, "text artifact"),
    ),
)
def test_payload_limits_reject_before_execution(limit_name, limit_value, message, tmp_path):
    case_dir = _extraction_case(tmp_path)
    _, _, serialized = _job(case_dir)
    values = BoundaryLimits().__dict__ | {limit_name: limit_value}
    limits = BoundaryLimits(**values)
    provider = MockLLMProvider()
    service = _b_service(
        tmp_path,
        SQLiteBJobStore(tmp_path / "b-state.sqlite3"),
        provider=provider,
        limits=limits,
    )

    with pytest.raises(ProtocolError, match=message):
        service.handle(serialized)
    assert provider.calls == 0


def _free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def _network_transport(material: TLSMaterial, port: int, attempts: int = 2):
    return HTTPSRemoteTransport(
        host="127.0.0.1",
        port=port,
        ca_certificate=material.ca,
        client_certificate=material.client_cert,
        client_private_key=material.client_key,
        max_delivery_attempts=attempts,
    )


@dataclass
class RunningThreadB:
    server: object
    thread: threading.Thread
    transport: HTTPSRemoteTransport

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


def _start_thread_b(
    service: ServerBService,
    material: TLSMaterial,
    limits: BoundaryLimits | None = None,
) -> RunningThreadB:
    limits = limits or BoundaryLimits()
    application = BoundaryApplication(service, limits)
    server = create_mtls_server(
        host="127.0.0.1",
        port=0,
        application=application,
        server_certificate=material.server_cert,
        server_private_key=material.server_key,
        client_ca_certificate=material.ca,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return RunningThreadB(
        server,
        thread,
        _network_transport(material, server.server_address[1], attempts=1),
    )


@pytest.mark.integration
def test_mtls_server_accepts_systemd_owned_listener(tmp_path, mtls_material):
    store = SQLiteBJobStore(tmp_path / "socket-activated.sqlite3")
    service = _b_service(tmp_path, store)
    application = BoundaryApplication(service, BoundaryLimits())
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    port = listener.getsockname()[1]
    server = create_mtls_server(
        host="127.0.0.1",
        port=port,
        application=application,
        server_certificate=mtls_material.server_cert,
        server_private_key=mtls_material.server_key,
        client_ca_certificate=mtls_material.ca,
        inherited_socket=listener,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        ready = _network_transport(mtls_material, port, attempts=1).health_status("ready")
        assert ready["status"] == "ready"
        assert ready["provider"] == "mock"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@dataclass
class RunningB:
    process: subprocess.Popen
    transport: HTTPSRemoteTransport
    database: Path
    temporary_root: Path
    log_path: Path
    log_stream: object

    def stop(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
        self.log_stream.close()


def _start_b_process(
    tmp_path: Path,
    material: TLSMaterial,
    *,
    port: int | None = None,
) -> RunningB:
    port = port or _free_port()
    database = tmp_path / "process-b.sqlite3"
    temporary = tmp_path / "process-b-temporary"
    log_path = tmp_path / "process-b.log"
    environment_file = tmp_path / "server-b.env"
    environment_file.write_text("# hermetic process test\n", encoding="utf-8")
    environment_file.chmod(0o600)
    hmac_file = tmp_path / "hmac.env"
    hmac_file.write_text("# hermetic HMAC test\n", encoding="utf-8")
    hmac_file.chmod(0o600)
    release_sha = "a" * 40
    release_manifest = tmp_path / "release-manifest.json"
    release_manifest.write_text(
        json.dumps({
            "schema": "agro.server-b.release/v1.0",
            "release_id": "hermetic-network-test",
            "commit_sha": release_sha,
            "built_at": "2026-09-08T00:00:00+00:00",
            "archive_sha256": "sha256:" + "b" * 64,
            "requirements_profile": "requirements-server-b.txt",
            "requirements_sha256": "sha256:" + "c" * 64,
            "python_version": "3.12",
            "protocols": PROTOCOL_VERSIONS,
        }),
        encoding="utf-8",
    )
    release_manifest.chmod(0o644)
    log_stream = log_path.open("wb")
    environment = os.environ.copy()
    environment.update({
        "PYTHONDONTWRITEBYTECODE": "1",
            "AGROPIPE_B_ENV_FILE": str(environment_file),
            "AGROPIPE_B_HMAC_FILE": str(hmac_file),
            "AGROPIPE_B_HOST": "127.0.0.1",
            "AGROPIPE_B_ALLOW_LOOPBACK": "1",
        "AGROPIPE_B_PORT": str(port),
        "AGROPIPE_B_DB": str(database),
        "AGROPIPE_B_TEMP": str(temporary),
        "AGROPIPE_B_TLS_CERT": str(material.server_cert),
            "AGROPIPE_B_TLS_KEY": str(material.server_key),
            "AGROPIPE_B_TLS_SERVER_CA": str(material.ca),
            "AGROPIPE_B_TLS_CLIENT_CA": str(material.ca),
            "AGROPIPE_B_TLS_SERVER_NAME": "localhost",
            "AGROPIPE_B_RELEASE_MANIFEST": str(release_manifest),
            "AGROPIPE_B_EXPECTED_RELEASE_SHA": release_sha,
            "AGROPIPE_B_MIN_FREE_MIB": "1",
            "AGROPIPE_B_REQUIRE_NTP_SYNC": "0",
            "AGROPIPE_B_CERT_WARNING_DAYS": "1",
            "AGROPIPE_B_CERT_CRITICAL_DAYS": "1",
        "AGROPIPE_A_HMAC_KEYS": json.dumps({A_KEY_ID: A_SECRET.hex()}),
        "AGROPIPE_B_SIGNING_KEY_ID": B_KEY_ID,
        "AGROPIPE_B_SIGNING_SECRET_HEX": B_SECRET.hex(),
    })
    process = subprocess.Popen(
        [sys.executable, "-m", "server_boundary.b_service"],
        cwd=REPOSITORY_ROOT,
        env=environment,
        stdout=subprocess.DEVNULL,
        stderr=log_stream,
    )
    transport = _network_transport(material, port)
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        if process.poll() is not None:
            log_stream.flush()
            raise RuntimeError(log_path.read_text(encoding="utf-8"))
        try:
            if transport.liveness():
                return RunningB(process, transport, database, temporary, log_path, log_stream)
        except Exception:
            time.sleep(0.05)
    process.terminate()
    process.wait(timeout=5)
    log_stream.close()
    raise RuntimeError("Server B process did not become live")


@pytest.mark.integration
@pytest.mark.parametrize("stage", ["extraction", "reasoning"])
def test_real_mtls_process_e2e(service_runtime_root, stage, tmp_path, mtls_material):
    running = _start_b_process(service_runtime_root, mtls_material)
    try:
        assert running.transport.liveness()
        assert running.transport.readiness()
        case_dir = (
            _extraction_case(tmp_path / "a-root")
            if stage == "extraction"
            else _reasoning_case(tmp_path / "a-root")
        )
        environment = os.environ.copy()
        environment.update({
            "PYTHONDONTWRITEBYTECODE": "1",
            "AGROPIPE_A_CASE": str(case_dir),
            "AGROPIPE_A_STAGE": stage,
            "AGROPIPE_A_SIGNING_KEY_ID": A_KEY_ID,
            "AGROPIPE_A_SIGNING_SECRET_HEX": A_SECRET.hex(),
            "AGROPIPE_B_VERIFY_KEY_ID": B_KEY_ID,
            "AGROPIPE_B_VERIFY_SECRET_HEX": B_SECRET.hex(),
            "AGROPIPE_B_HOST": "127.0.0.1",
            "AGROPIPE_B_PORT": str(running.transport.port),
            "AGROPIPE_A_TLS_CA": str(mtls_material.ca),
            "AGROPIPE_A_TLS_CERT": str(mtls_material.client_cert),
            "AGROPIPE_A_TLS_KEY": str(mtls_material.client_key),
        })
        completed = subprocess.run(
            [sys.executable, str(REPOSITORY_ROOT / "tests" / "process_a_runner.py")],
            cwd=REPOSITORY_ROOT,
            env=environment,
            capture_output=True,
            text=True,
            check=True,
        )
        outcome = json.loads(completed.stdout)
        job_id = outcome["job_id"]
        target = case_dir / f"{stage}.json"

        assert outcome["published"] is True
        assert target.is_file()
        with sqlite3.connect(running.database) as connection:
            row = connection.execute(
                "SELECT state, result_checksum FROM jobs WHERE job_id = ?",
                (job_id,),
            ).fetchone()
        assert row[0] == "succeeded"
        assert row[1].startswith("sha256:")
        assert list(running.temporary_root.iterdir()) == []
    finally:
        running.stop()

    logs = running.log_path.read_text(encoding="utf-8")
    assert job_id in logs
    for forbidden in (case_dir.name, "content_base64", "Цель уборки", A_SECRET.hex()):
        assert forbidden not in logs


@pytest.mark.integration
def test_real_b_process_restart_returns_same_durable_result(service_runtime_root, tmp_path, mtls_material):
    case_dir = _extraction_case(tmp_path / "a-root")
    client, job, serialized = _job(case_dir)
    first_b = _start_b_process(service_runtime_root, mtls_material)
    try:
        first_response = first_b.transport.send(serialized)
    finally:
        first_b.stop()

    second_b = _start_b_process(service_runtime_root, mtls_material)
    try:
        reconciled = second_b.transport.reconcile(serialized)
        second_response = second_b.transport.send(serialized)
        assert reconciled != first_response
        assert json.loads(reconciled)["payload"] == json.loads(first_response)["payload"]
        assert second_response == first_response
        assert client.accept_result(second_response, case_dir).is_file()
        with sqlite3.connect(second_b.database) as connection:
            attempts = connection.execute(
                "SELECT COUNT(*) FROM attempts WHERE job_id = ?",
                (job.job_id,),
            ).fetchone()[0]
        assert attempts == 1
    finally:
        second_b.stop()


@pytest.mark.integration
def test_real_network_rejects_malformed_envelope(service_runtime_root, tmp_path, mtls_material):
    running = _start_b_process(service_runtime_root, mtls_material)
    try:
        with pytest.raises(RemoteServiceError) as exc:
            running.transport.send(b"{}")
        assert (exc.value.status_code, exc.value.category) == (400, "boundary_rejected")
    finally:
        running.stop()


@pytest.mark.integration
def test_real_network_rejects_invalid_hmac(service_runtime_root, tmp_path, mtls_material):
    running = _start_b_process(service_runtime_root, mtls_material)
    try:
        case_dir = _extraction_case(tmp_path / "a-root")
        _, job, _ = _job(case_dir)
        invalid_signer = ServerAClient(
            signing_key_id=A_KEY_ID,
            signing_secret=b"x" * 32,
            b_verification_keys={B_KEY_ID: B_SECRET},
        )
        with pytest.raises(NetworkAuthenticationError):
            running.transport.send(invalid_signer.serialize_job(job))
        with sqlite3.connect(running.database) as connection:
            count = connection.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
        assert count == 0
    finally:
        running.stop()


@pytest.mark.integration
def test_real_network_cancels_a_durable_accepted_job(tmp_path, mtls_material):
    case_dir = _extraction_case(tmp_path / "a-root")
    _, job, serialized = _job(case_dir)
    store = SQLiteBJobStore(tmp_path / "cancel.sqlite3")
    service = _b_service(tmp_path, store)
    running = _start_thread_b(service, mtls_material)
    try:
        assert running.transport.cancel(serialized) == "cancelled"
        with pytest.raises(RemoteJobPending) as exc:
            running.transport.send(serialized)
        assert exc.value.state == "cancelled"
        assert service.provider.calls == 0
    finally:
        running.stop()


@pytest.mark.integration
def test_mtls_rejects_client_without_certificate(service_runtime_root, tmp_path, mtls_material):
    running = _start_b_process(service_runtime_root, mtls_material)
    try:
        import http.client

        context = ssl.create_default_context(cafile=str(mtls_material.ca))
        connection = http.client.HTTPSConnection(
            "127.0.0.1",
            running.transport.port,
            context=context,
            timeout=2,
        )
        with pytest.raises((ssl.SSLError, OSError, http.client.HTTPException)):
            connection.request("GET", "/health/live")
            connection.getresponse()
    finally:
        running.stop()


class SlowProvider:
    provider_name = "mock"
    model_name = "bounded-slow-mock"

    def __init__(self):
        self.mock = MockLLMProvider()
        self.lock = threading.Lock()
        self.calls = 0
        self.active = 0
        self.maximum_active = 0

    def execute(self, request, inputs: ProviderInputs) -> ProviderResponse:
        with self.lock:
            self.calls += 1
            self.active += 1
            self.maximum_active = max(self.maximum_active, self.active)
        try:
            time.sleep(0.12)
            return self.mock.execute(request, inputs).model_copy(update={"model": self.model_name})
        finally:
            with self.lock:
                self.active -= 1


class PrivacyLeakingReasoningProvider:
    provider_name = "mock"
    model_name = "deterministic-fixture"

    def __init__(self):
        self.mock = MockLLMProvider()
        self.calls = 0

    def execute(self, request, inputs: ProviderInputs) -> ProviderResponse:
        self.calls += 1
        response = self.mock.execute(request, inputs)
        payload = json.loads(response.output_text)
        payload["client_note"][0] = "Материал подготовило ООО Ромашка."
        return response.model_copy(
            update={
                "output_text": json.dumps(payload, ensure_ascii=False),
            }
        )


@pytest.mark.integration
def test_b_returns_safe_privacy_rule_code_without_rejected_output(tmp_path):
    case_dir = _reasoning_case(tmp_path)
    client, job, serialized = _job(case_dir, stage="reasoning")
    store = SQLiteBJobStore(tmp_path / "privacy-result.sqlite3")
    provider = PrivacyLeakingReasoningProvider()
    service = _b_service(tmp_path, store, provider=provider)

    response = service.handle(serialized)
    assert client.accept_result(response, case_dir) is None
    accepted = AJobStore(case_dir).accepted_result(job.job_id)

    assert provider.calls == 1
    assert accepted.status.value == "failed"
    assert accepted.error_category == "result_privacy_rejected_organization"
    assert accepted.privacy_failure is not None
    assert accepted.privacy_failure.finding_count == 1
    finding = accepted.privacy_failure.findings[0]
    assert finding.json_path == "$.client_note[0]"
    assert finding.schema_field == "client_note"
    assert finding.stage.value == "reasoning"
    assert finding.value_type == "string"
    assert finding.value_length > 0
    safe_evidence = json.dumps(
        accepted.privacy_failure.model_dump(mode="json", by_alias=True),
        ensure_ascii=False,
    )
    assert "ООО" not in safe_evidence
    assert "Ромашка" not in safe_evidence
    assert accepted.validated_structured_output is None
    assert accepted.output_sha256 is None
    assert not (case_dir / "reasoning.json").exists()


@pytest.mark.integration
def test_real_network_execution_timeout_becomes_ambiguous(tmp_path, mtls_material):
    limits = BoundaryLimits(
        max_provider_timeout_seconds=0.02,
        execution_timeout_seconds=0.05,
    )
    store = SQLiteBJobStore(tmp_path / "timeout.sqlite3")
    service = _b_service(tmp_path, store, provider=SlowProvider(), limits=limits)
    running = _start_thread_b(service, mtls_material, limits)
    case_dir = _extraction_case(tmp_path / "a-root")
    client = _a_client()
    request = build_request(
        "extraction",
        case_dir,
        generation=GenerationRequirements(timeout_seconds=0.02),
    )
    job = _create_cleared_job(client, request, case_dir)
    serialized = client.serialize_job(job)
    try:
        with pytest.raises(RemoteServiceError) as exc:
            running.transport.send(serialized)
        assert (exc.value.status_code, exc.value.category) == (504, "execution_timeout")
        assert store.get(job.job_id).state == BJobState.AMBIGUOUS
    finally:
        running.stop()
    assert store.get(job.job_id).state == BJobState.AMBIGUOUS


@pytest.mark.integration
def test_concurrency_is_bounded_and_store_isolated(tmp_path, mtls_material):
    limits = BoundaryLimits(max_concurrent_jobs=2, max_pending_jobs=2)
    store = SQLiteBJobStore(tmp_path / "concurrency.sqlite3")
    provider = SlowProvider()
    service = _b_service(tmp_path, store, provider=provider, limits=limits)
    application = BoundaryApplication(service, limits)
    server = create_mtls_server(
        host="127.0.0.1",
        port=0,
        application=application,
        server_certificate=mtls_material.server_cert,
        server_private_key=mtls_material.server_key,
        client_ca_certificate=mtls_material.ca,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    cases = [_extraction_case(tmp_path / "a", f"case_{index}") for index in range(6)]
    rows = [_job(case) for case in cases]
    deliveries = [(index, row) for index, row in enumerate(rows)] + [(0, rows[0])]

    def deliver(item):
        index, (_, _, serialized) = item
        transport = _network_transport(mtls_material, port, attempts=1)
        try:
            return index, transport.send(serialized), None
        except Exception as exc:
            return index, None, exc

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=7) as pool:
            outcomes = list(pool.map(deliver, deliveries))
        assert any(isinstance(error, (CapacityError, RemoteJobPending)) for _, _, error in outcomes)

        for case_dir, (client, job, serialized) in zip(cases, rows, strict=True):
            transport = _network_transport(mtls_material, port, attempts=1)
            response = None
            for _ in range(30):
                try:
                    response = transport.reconcile(serialized)
                    break
                except UnknownRemoteJob:
                    try:
                        response = transport.send(serialized)
                        break
                    except CapacityError:
                        time.sleep(0.02)
                except RemoteJobPending:
                    time.sleep(0.02)
            assert response is not None
            target = client.accept_result(response, case_dir)
            assert target.is_file()
            assert target.parent == case_dir
        assert provider.maximum_active <= 2
        assert provider.calls == 6
        with sqlite3.connect(store.path) as connection:
            count, unique_count = connection.execute(
                "SELECT COUNT(*), COUNT(DISTINCT idempotency_key) FROM jobs"
            ).fetchone()
        assert count == unique_count == 6
        assert list(service.temporary_root.iterdir()) == []
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


class StubSocket:
    def __init__(self):
        self.timeout = None

    def settimeout(self, value):
        self.timeout = value


class StubResponse:
    def __init__(self, status=200, body=b"response", declared=None, state=None):
        self.status = status
        self.body = body
        self.declared = str(len(body) if declared is None else declared)
        self.state = state

    def getheader(self, name):
        if name == "Content-Length":
            return self.declared
        if name == "X-Agro-State":
            return self.state
        return None

    def read(self, size):
        return self.body


class ScriptedHTTPSConnection:
    scripts = []
    instances = []

    def __init__(self, host, port, context, timeout):
        self.host = host
        self.port = port
        self.context = context
        self.connect_timeout = timeout
        self.sock = None
        self.request_row = None
        self.script = self.scripts.pop(0)
        self.instances.append(self)

    def connect(self):
        error = self.script.get("connect_error")
        if error is not None:
            raise error
        self.sock = StubSocket()

    def request(self, method, path, body=None, headers=None):
        self.request_row = (method, path, body, dict(headers or {}))

    def getresponse(self):
        error = self.script.get("response_error")
        if error is not None:
            raise error
        return self.script["response"]

    def close(self):
        return None


def _script_transport(monkeypatch, mtls_material, scripts, *, attempts=1, timeouts=None):
    ScriptedHTTPSConnection.scripts = list(scripts)
    ScriptedHTTPSConnection.instances = []
    monkeypatch.setattr(
        "server_boundary.network_client.http.client.HTTPSConnection",
        ScriptedHTTPSConnection,
    )
    return HTTPSRemoteTransport(
        host="server-b.invalid",
        port=443,
        ca_certificate=mtls_material.ca,
        client_certificate=mtls_material.client_cert,
        client_private_key=mtls_material.client_key,
        max_delivery_attempts=attempts,
        retry_delay_seconds=0.001,
        timeouts=timeouts,
    )


@pytest.mark.integration
def test_connection_refused_is_normalized(mtls_material):
    port = _free_port()
    transport = _network_transport(mtls_material, port, attempts=1)
    transport.timeouts = NetworkTimeouts(connect_seconds=0.2, response_seconds=0.2)

    with pytest.raises(NetworkTransportError):
        transport.send(b"{}")


@pytest.mark.fast
def test_connect_timeout_uses_its_own_deadline(monkeypatch, mtls_material):
    transport = _script_transport(
        monkeypatch,
        mtls_material,
        [{"connect_error": socket.timeout("connect") }],
        timeouts=NetworkTimeouts(connect_seconds=0.125, response_seconds=0.25),
    )

    with pytest.raises(NetworkTimeoutError):
        transport.send(b"{}")
    assert ScriptedHTTPSConnection.instances[0].connect_timeout == 0.125


@pytest.mark.fast
def test_response_timeout_uses_its_own_deadline(monkeypatch, mtls_material):
    transport = _script_transport(
        monkeypatch,
        mtls_material,
        [{"response_error": socket.timeout("response") }],
        timeouts=NetworkTimeouts(connect_seconds=0.125, response_seconds=0.25),
    )

    with pytest.raises(NetworkTimeoutError):
        transport.send(b"{}")
    assert ScriptedHTTPSConnection.instances[0].sock.timeout == 0.25


@pytest.mark.fast
def test_truncated_http_body_is_rejected(monkeypatch, mtls_material):
    transport = _script_transport(
        monkeypatch,
        mtls_material,
        [{"response": StubResponse(body=b"short", declared=20)}],
    )

    with pytest.raises(MalformedNetworkResponse, match="truncated"):
        transport.send(b"{}")


@pytest.mark.fast
def test_http_5xx_is_normalized(monkeypatch, mtls_material):
    transport = _script_transport(
        monkeypatch,
        mtls_material,
        [{"response": StubResponse(status=500, body=b'{"error":"internal_failure"}')}],
    )

    with pytest.raises(RemoteServiceError) as exc:
        transport.send(b"{}")
    assert (exc.value.status_code, exc.value.category) == (500, "internal_failure")


@pytest.mark.fast
def test_temporary_unavailability_retries_identical_bytes(monkeypatch, mtls_material):
    response = b"durable signed response"
    transport = _script_transport(
        monkeypatch,
        mtls_material,
        [
            {"connect_error": ConnectionRefusedError("temporary")},
            {"response": StubResponse(body=response)},
        ],
        attempts=2,
    )
    request = b"exact signed job"

    assert transport.send(request) == response
    assert len(ScriptedHTTPSConnection.instances) == 2
    assert ScriptedHTTPSConnection.instances[1].request_row[2] == request


@pytest.mark.fast
def test_malformed_result_envelope_is_rejected_after_network(monkeypatch, mtls_material, tmp_path):
    transport = _script_transport(
        monkeypatch,
        mtls_material,
        [{"response": StubResponse(body=b"{}")}],
    )
    case_dir = _extraction_case(tmp_path)
    client, job, serialized = _job(case_dir)

    malformed = transport.send(serialized)
    with pytest.raises(ProtocolError):
        client.accept_result(malformed, case_dir)


@pytest.mark.fast
def test_declared_oversized_response_is_rejected(monkeypatch, mtls_material):
    transport = _script_transport(
        monkeypatch,
        mtls_material,
        [{"response": StubResponse(body=b"x", declared=1024)}],
    )
    transport.limits = BoundaryLimits(max_response_bytes=100)

    with pytest.raises(MalformedNetworkResponse, match="exceeds"):
        transport.send(b"{}")


@pytest.mark.integration
def test_network_response_for_wrong_job_is_not_published(tmp_path, mtls_material):
    store = SQLiteBJobStore(tmp_path / "wrong-job.sqlite3")
    service = _b_service(tmp_path, store)
    application = BoundaryApplication(service, BoundaryLimits())
    server = create_mtls_server(
        host="127.0.0.1",
        port=0,
        application=application,
        server_certificate=mtls_material.server_cert,
        server_private_key=mtls_material.server_key,
        client_ca_certificate=mtls_material.ca,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    first_case = _extraction_case(tmp_path / "a", "first_case")
    second_case = _extraction_case(tmp_path / "a", "second_case")
    first_client, _, first_serialized = _job(first_case)
    second_client, _, _ = _job(second_case)
    try:
        response = _network_transport(
            mtls_material,
            server.server_address[1],
            attempts=1,
        ).send(first_serialized)
        assert first_client.accept_result(response, first_case).is_file()
        with pytest.raises(CorrelationError):
            second_client.accept_result(response, second_case)
        assert not (second_case / "extraction.json").exists()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.mark.integration
def test_hmac_key_overlap_accepts_old_and_new_a_keys(tmp_path):
    old_secret = b"o" * 32
    new_secret = b"n" * 32
    service = ServerBService(
        a_verification_keys={"a-old": old_secret, "a-new": new_secret},
        signing_key_id=B_KEY_ID,
        signing_secret=B_SECRET,
        temporary_root=tmp_path / "b-temporary",
        state_store=SQLiteBJobStore(tmp_path / "rotation.sqlite3"),
    )
    for key_id, secret in (("a-old", old_secret), ("a-new", new_secret)):
        case_dir = _extraction_case(tmp_path, key_id)
        client = ServerAClient(
            signing_key_id=key_id,
            signing_secret=secret,
            b_verification_keys={B_KEY_ID: B_SECRET},
        )
        request = build_request("extraction", case_dir)
        job = _create_cleared_job(client, request, case_dir)
        assert client.accept_result(service.handle(client.serialize_job(job)), case_dir).is_file()


class CaptureHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    captured = []

    def do_POST(self):
        size = int(self.headers["Content-Length"])
        body = self.rfile.read(size)
        self.captured.append((self.path, dict(self.headers.items()), body))
        response = b"captured"
        self.send_response(200)
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)

    def log_message(self, format, *args):
        return None


@pytest.mark.integration
@pytest.mark.privacy
def test_real_https_outbound_has_no_a_identity_or_unwanted_headers(tmp_path, mtls_material):
    private_source = "customer_alpha_plot_7.jpg"
    # приватное локальное имя кадра приходит через приём, а не переименованием
    # учтённого кадра (такой кадр граница отвергла бы как не учтённый приёмом)
    case_dir = _extraction_case(
        tmp_path,
        "private_local_case_987",
        (private_source, "field.jpg", "row.jpg", "split.jpg", "ruler.jpg", "frame.jpg"),
    )
    client, _, serialized = _job(case_dir)
    CaptureHandler.captured = []
    server = HTTPServer(("127.0.0.1", 0), CaptureHandler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.verify_mode = ssl.CERT_REQUIRED
    context.load_cert_chain(str(mtls_material.server_cert), str(mtls_material.server_key))
    context.load_verify_locations(cafile=str(mtls_material.ca))
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        transport = _network_transport(mtls_material, server.server_address[1], attempts=1)
        assert transport.send(serialized) == b"captured"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    path, headers, captured = CaptureHandler.captured[0]
    assert path == "/v1/jobs/execute"
    assert captured == serialized
    wire_text = captured.decode("utf-8")
    for forbidden in (
        case_dir.name,
        str(case_dir),
        private_source,
        A_SECRET.hex(),
        "MAX_USER_ID",
        "latitude",
        "longitude",
    ):
        assert forbidden not in wire_text
    lowered_headers = {name.casefold() for name in headers}
    assert not lowered_headers.intersection({
        "authorization",
        "cookie",
        "user-agent",
        "x-api-key",
        "x-case-id",
    })


@pytest.mark.fast
def test_deployment_profiles_keep_provider_sdk_off_server_a():
    a_profile = (REPOSITORY_ROOT / "requirements-server-a.txt").read_text(encoding="utf-8")
    base_profile = (REPOSITORY_ROOT / "requirements.txt").read_text(encoding="utf-8")
    b_profile = (REPOSITORY_ROOT / "requirements-server-b.txt").read_text(encoding="utf-8")
    forbidden_packages = {"openai", "anthropic"}

    def package_names(text):
        rows = set()
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or line.startswith("-r "):
                continue
            name = line
            for separator in ("==", ">=", "<=", "~=", "!=", "["):
                name = name.split(separator, 1)[0]
            rows.add(name.strip().casefold())
        return rows

    assert not package_names(a_profile + "\n" + base_profile).intersection(forbidden_packages)
    assert not package_names(b_profile).intersection(forbidden_packages)
    assert a_profile != b_profile

    script = """
import builtins
original_import = builtins.__import__
def guarded_import(name, *args, **kwargs):
    if name.split('.', 1)[0] in {'openai', 'anthropic'}:
        raise AssertionError('provider SDK imported on Server A')
    return original_import(name, *args, **kwargs)
builtins.__import__ = guarded_import
import server_boundary.network_client
import server_boundary.server_a
"""
    subprocess.run(
        [sys.executable, "-c", script],
        cwd=REPOSITORY_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )

    a_sources = "\n".join(
        (REPOSITORY_ROOT / relative).read_text(encoding="utf-8")
        for relative in (
            "server_boundary/network_client.py",
            "server_boundary/server_a.py",
            "server_boundary/store.py",
        )
    )
    for marker in (
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "api.openai.com",
        "api.anthropic.com",
    ):
        assert marker not in a_sources


@pytest.mark.integration
def test_routed_readiness_restart_and_idle_do_not_dispatch(tmp_path, mtls_material):
    from server_boundary.network_server import serve_until_idle
    for cycle in range(2):
        store = SQLiteBJobStore(tmp_path / 'readiness-only.sqlite3')
        service = _b_service(tmp_path, store)
        server = create_mtls_server(
            host='127.0.0.1', port=0,
            application=BoundaryApplication(service, BoundaryLimits()),
            server_certificate=mtls_material.server_cert,
            server_private_key=mtls_material.server_key,
            client_ca_certificate=mtls_material.ca,
        )
        thread = threading.Thread(
            target=serve_until_idle, args=(server,),
            kwargs={'idle_timeout_seconds':0.3,'poll_seconds':0.05}, daemon=True,
        )
        thread.start()
        try:
            transport = _network_transport(mtls_material, server.server_address[1], attempts=1)
            assert transport.timeouts.connect_seconds == 3.0
            assert transport.health_status('ready')['status'] == 'ready'
            assert transport.health_status('ready')['status'] == 'ready'
            assert service.provider.calls == 0
            thread.join(timeout=3)
            assert not thread.is_alive(), 'idle lifecycle did not finish'
        finally:
            server.server_close()


@pytest.mark.integration
def test_unavailable_tls_activation_is_bounded_without_retry(mtls_material):
    # Listening activation socket, but no process ever performs the TLS handshake.
    with socket.socket() as listener:
        listener.bind(('127.0.0.1',0)); listener.listen()
        transport = _network_transport(mtls_material,listener.getsockname()[1],attempts=1)
        assert transport.timeouts.connect_seconds == 3.0
        start=time.monotonic()
        with pytest.raises(NetworkTimeoutError):transport.health_status('ready')
        assert time.monotonic()-start < 4.5
