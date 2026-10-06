from __future__ import annotations

import importlib.util
import json
import sqlite3
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from server_boundary.durable_store import SQLiteBJobStore
from server_boundary.errors import ProtocolError
from server_boundary.manage_keys import generate_pair, validate_environment
from server_boundary.contracts import RemoteLLMJobV1
from server_boundary.release import PROTOCOL_VERSIONS, load_release_identity
from server_boundary.security import verify_envelope, verify_job_integrity
from server_boundary.server_a import ServerAClient
from server_boundary.tls_preflight import (
    inspect_certificate,
    local_mtls_handshake,
    validate_key_pair,
)


ROOT = Path(__file__).resolve().parent.parent


def _load(relative: str, name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


release_tool = _load("deploy/server-b/release_tool.py", "server_b_release_tool")
pki_tool = _load("deploy/server-b/create_staging_pki.py", "server_b_pki_tool")
firewall_tool = _load("deploy/server-b/render_firewall.py", "server_b_firewall_tool")
acceptance_tool = _load("deploy/server-b/p1_1_acceptance.py", "server_b_acceptance_tool")


@pytest.fixture(scope="module")
def staging_pki(tmp_path_factory):
    root = tmp_path_factory.mktemp("p1-pre-d-pki")
    pki_tool.create(root, "server-b.staging.internal", "127.0.0.1", 30)
    return root


@pytest.mark.integration
def test_tls_semantics_and_real_local_mtls_handshake(staging_pki):
    server = staging_pki / "server-b"
    client = staging_pki / "server-a"
    status = inspect_certificate(
        server / "server.crt",
        ca_certificate=server / "server-ca.crt",
        purpose="server",
        expected_identity="server-b.staging.internal",
        critical_days=1,
    )
    assert "DNS:server-b.staging.internal" in status.sans
    inspect_certificate(
        client / "a-client.crt",
        ca_certificate=server / "client-ca.crt",
        purpose="client",
        critical_days=1,
    )
    validate_key_pair(server / "server.crt", server / "server.key")
    local_mtls_handshake(
        server_certificate=server / "server.crt",
        server_private_key=server / "server.key",
        server_ca_certificate=server / "server-ca.crt",
        client_ca_certificate=server / "client-ca.crt",
        client_certificate=client / "a-client.crt",
        client_private_key=client / "a-client.key",
        server_name="server-b.staging.internal",
    )


@pytest.mark.fast
def test_tls_invalid_san_eku_validity_ca_and_key_fail_closed(staging_pki):
    server = staging_pki / "server-b"
    client = staging_pki / "server-a"
    with pytest.raises(RuntimeError, match="SAN"):
        inspect_certificate(
            server / "server.crt",
            ca_certificate=server / "server-ca.crt",
            purpose="server",
            expected_identity="wrong.staging.internal",
            critical_days=1,
        )
    with pytest.raises(RuntimeError, match="serverAuth"):
        inspect_certificate(
            client / "a-client.crt",
            ca_certificate=server / "server-ca.crt",
            purpose="server",
            expected_identity=None,
            critical_days=1,
        )
    with pytest.raises(RuntimeError, match="clientAuth"):
        inspect_certificate(
            server / "server.crt",
            ca_certificate=server / "client-ca.crt",
            purpose="client",
            critical_days=1,
        )
    with pytest.raises(RuntimeError, match="not yet valid"):
        inspect_certificate(
            server / "server.crt",
            ca_certificate=server / "server-ca.crt",
            purpose="server",
            now=datetime(2000, 1, 1, tzinfo=timezone.utc),
            critical_days=1,
        )
    with pytest.raises(RuntimeError, match="expired"):
        inspect_certificate(
            server / "server.crt",
            ca_certificate=server / "server-ca.crt",
            purpose="server",
            now=datetime(2100, 1, 1, tzinfo=timezone.utc),
            critical_days=1,
        )
    with pytest.raises(RuntimeError, match="OpenSSL"):
        inspect_certificate(
            server / "server.crt",
            ca_certificate=client / "a-client.crt",
            purpose="server",
            critical_days=1,
        )
    with pytest.raises(RuntimeError, match="do not match"):
        validate_key_pair(server / "server.crt", client / "a-client.key")


@pytest.mark.fast
def test_directional_hmac_generator_writes_two_private_distinct_files(tmp_path):
    a_file = tmp_path / "a.env"
    b_file = tmp_path / "b.env"
    identifiers = generate_pair(a_file, b_file)
    assert identifiers["a_key_id"] != identifiers["b_key_id"]
    assert a_file.stat().st_mode & 0o777 == 0o600
    assert b_file.stat().st_mode & 0o777 == 0o600
    status = validate_environment(b_file)
    assert status["a_to_b_key_ids"] == [identifiers["a_key_id"]]
    assert status["b_to_a_key_id"] == identifiers["b_key_id"]
    a_values = a_file.read_text(encoding="utf-8")
    b_values = b_file.read_text(encoding="utf-8")
    assert "AGROPIPE_A_SIGNING_SECRET_HEX" in a_values
    assert "AGROPIPE_A_HMAC_KEYS" in b_values
    with pytest.raises(RuntimeError, match="already exists"):
        generate_pair(a_file, b_file)


@pytest.mark.fast
def test_release_manifest_rejects_wrong_expected_commit(tmp_path):
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps({
            "schema": "agro.server-b.release/v1.0",
            "release_id": "test",
            "commit_sha": "a" * 40,
            "built_at": "2026-09-08T00:00:00+00:00",
            "archive_sha256": "sha256:" + "b" * 64,
            "requirements_profile": "requirements-server-b.txt",
            "requirements_sha256": "sha256:" + "c" * 64,
            "python_version": "3.12",
            "protocols": PROTOCOL_VERSIONS,
        }),
        encoding="utf-8",
    )
    assert load_release_identity(manifest, "a" * 40).commit_sha == "a" * 40
    with pytest.raises(RuntimeError, match="does not match"):
        load_release_identity(manifest, "d" * 40)


@pytest.mark.integration
def test_release_build_verify_install_and_tamper_rejection(tmp_path):
    repository = tmp_path / "repository"
    (repository / "server_boundary").mkdir(parents=True)
    (repository / "server_boundary/b_service.py").write_text("pass\n", encoding="utf-8")
    (repository / "requirements-server-b.txt").write_text("pydantic==2.13.5\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=repository, check=True)
    subprocess.run(["git", "config", "user.name", "P1 Test"], cwd=repository, check=True)
    subprocess.run(["git", "config", "user.email", "p1@example.invalid"], cwd=repository, check=True)
    subprocess.run(["git", "add", "."], cwd=repository, check=True)
    subprocess.run(["git", "commit", "-qm", "fixture"], cwd=repository, check=True)
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repository, check=True, capture_output=True, text=True
    ).stdout.strip()
    output = tmp_path / "output"
    archive, manifest = release_tool.build(repository, output, commit)
    assert release_tool.verify(archive, manifest, commit)["ok"] is True
    target = release_tool.install(archive, manifest, commit, tmp_path / "releases")
    assert (target / "server_boundary/b_service.py").is_file()
    assert json.loads((target / "release-manifest.json").read_text())["commit_sha"] == commit
    tampered = tmp_path / "tampered.tar.gz"
    tampered.write_bytes(archive.read_bytes() + b"tamper")
    with pytest.raises(RuntimeError, match="hash"):
        release_tool.verify(tampered, manifest, commit)


@pytest.mark.fast
def test_sqlite_schema_health_and_future_version_guard(tmp_path):
    path = tmp_path / "jobs.sqlite3"
    store = SQLiteBJobStore(path)
    store.initialize()
    assert store.health() == {
        "ok": True,
        "quick_check": "ok",
        "journal_mode": "wal",
        "synchronous": "FULL",
        "schema_version": 2,
    }
    with sqlite3.connect(path) as connection:
        connection.execute("PRAGMA user_version=99")
    with pytest.raises(ProtocolError, match="incompatible"):
        store.initialize()


@pytest.mark.fast
def test_firewall_renderer_is_ipv4_scoped_and_does_not_expose_service():
    rendered = firewall_tool.render(
        b_address="10.77.0.2",
        a_source="10.77.0.1/32",
        admin_source="198.51.100.10/32",
        wireguard_source="203.0.113.20/32",
        service_port=8443,
        ssh_port=22,
    )
    assert "destroy table inet agropipe_server_b" in rendered
    assert "flush table inet agropipe_server_b" not in rendered
    assert "policy drop" in rendered
    assert "ip saddr 203.0.113.20/32 udp dport 51820 accept" in rendered
    assert "ip saddr 10.77.0.1/32 ip daddr 10.77.0.2 tcp dport 8443 accept" in rendered
    assert "tcp dport 8443 accept" not in rendered.replace(
        "ip saddr 10.77.0.1/32 ip daddr 10.77.0.2 tcp dport 8443 accept", ""
    )
    with pytest.raises(RuntimeError, match="private IPv4"):
        firewall_tool.render(
            b_address="8.8.8.8",
            a_source="10.77.0.1/32",
            admin_source="198.51.100.10/32",
            wireguard_source="203.0.113.20/32",
            service_port=8443,
            ssh_port=22,
        )


@pytest.mark.fast
def test_physical_harness_refuses_production_cases_path(tmp_path):
    with pytest.raises(RuntimeError, match="production cases"):
        acceptance_tool._prepare_work_root(ROOT / "cases/p1-test", ROOT)
    safe = acceptance_tool._prepare_work_root(tmp_path / "synthetic", ROOT)
    assert safe.is_dir()


@pytest.mark.fast
def test_physical_harness_expired_fixture_preserves_wire_integrity(tmp_path):
    a_secret = b"a" * 32
    b_secret = b"b" * 32
    client = ServerAClient(
        signing_key_id="a-current",
        signing_secret=a_secret,
        b_verification_keys={"b-current": b_secret},
    )
    case = acceptance_tool._extraction_case(tmp_path)
    job = acceptance_tool._cleared_job(client, "extraction", case)
    serialized = acceptance_tool._expired_job(job, client)
    envelope = verify_envelope(
        serialized,
        expected_direction="a_to_b",
        expected_payload_type="remote_job",
        keyring={"a-current": a_secret},
    )
    expired = RemoteLLMJobV1.model_validate(envelope.payload)
    verify_job_integrity(expired)
    assert expired.expires_at < datetime.now(timezone.utc)
