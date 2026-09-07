from __future__ import annotations

import ast
import re
from dataclasses import replace
from pathlib import Path

import pytest

from server_boundary import b_service


ROOT = Path(__file__).resolve().parent.parent


class _FakeTLSContext:
    minimum_version = None

    def load_cert_chain(self, certificate, private_key):
        return None

    def load_verify_locations(self, *, cafile):
        return None


def _safe_runtime_config(tmp_path, monkeypatch):
    environment_file = tmp_path / "server-b.env"
    certificate = tmp_path / "server.crt"
    private_key = tmp_path / "server.key"
    client_ca = tmp_path / "client-ca.crt"
    for path in (environment_file, certificate, private_key, client_ca):
        path.write_text("hermetic-test\n", encoding="utf-8")
    environment_file.chmod(0o600)
    private_key.chmod(0o600)
    certificate.chmod(0o644)
    client_ca.chmod(0o644)
    temporary_root = tmp_path / "temporary"
    database_root = tmp_path / "database"
    temporary_root.mkdir(mode=0o700)
    database_root.mkdir(mode=0o700)
    monkeypatch.setattr(
        b_service.ssl,
        "SSLContext",
        lambda protocol: _FakeTLSContext(),
    )
    return b_service.RuntimeConfig(
        limits=b_service.BoundaryLimits(),
        environment_file=environment_file,
        temporary_root=temporary_root,
        database_path=database_root / "jobs.sqlite3",
        tls_certificate=certificate,
        tls_private_key=private_key,
        tls_client_ca=client_ca,
        a_verification_keys={"a-test": b"a" * 32},
        signing_key_id="b-test",
        signing_secret=b"b" * 32,
        provider_name="mock",
        host="127.0.0.1",
        port=8443,
    )


@pytest.mark.fast
def test_p1_0_accepts_only_mock_provider(monkeypatch):
    monkeypatch.setenv("AGROPIPE_B_PROVIDER", "mock")
    assert b_service._provider_name() == "mock"

    monkeypatch.setenv("AGROPIPE_B_PROVIDER", "openai")
    with pytest.raises(RuntimeError, match="permits only the mock provider"):
        b_service._provider_name()


@pytest.mark.fast
@pytest.mark.parametrize("address", ["0.0.0.0", "::", "8.8.8.8", "169.254.1.1"])
def test_p1_0_rejects_nonprivate_bind(monkeypatch, address):
    monkeypatch.setenv("AGROPIPE_B_HOST", address)
    with pytest.raises(RuntimeError):
        b_service._private_bind_host()


@pytest.mark.fast
@pytest.mark.parametrize("address", ["127.0.0.1", "10.8.0.2", "172.20.1.2", "192.168.50.2", "fd00::2"])
def test_p1_0_accepts_loopback_and_private_bind(monkeypatch, address):
    monkeypatch.setenv("AGROPIPE_B_HOST", address)
    assert b_service._private_bind_host() == address


@pytest.mark.fast
def test_server_b_unit_has_required_hardening_and_preflight():
    unit = (ROOT / "deploy/server-b/agropipe-server-b.service").read_text(encoding="utf-8")
    for required in (
        "User=agropipe-b",
        "UMask=0077",
        "check-config",
        "NoNewPrivileges=true",
        "PrivateTmp=true",
        "PrivateDevices=true",
        "ProtectSystem=strict",
        "ProtectHome=true",
        "CapabilityBoundingSet=",
        "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6",
    ):
        assert required in unit
    assert "Environment=AGROPIPE_B_ENV_FILE=/etc/agropipe/server-b.env" in unit
    assert "EnvironmentFile=/etc/agropipe/server-b.env" in unit
    assert "OPENAI_API_KEY" not in unit


@pytest.mark.fast
def test_server_b_env_example_contains_no_usable_secret():
    example = (ROOT / "deploy/server-b/server-b.env.example").read_text(encoding="utf-8")
    assert "AGROPIPE_B_PROVIDER=mock" in example
    assert "AGROPIPE_B_ENV_FILE=/etc/agropipe/server-b.env" in example
    assert "AGROPIPE_B_HOST=127.0.0.1" in example
    assert "REPLACE_WITH_64_HEX_CHARACTERS" in example
    assert not re.search(r"(?m)^AGROPIPE_B_SIGNING_SECRET_HEX=[0-9a-fA-F]{64,}$", example)
    assert "OPENAI_API_KEY" not in example


@pytest.mark.fast
def test_check_config_accepts_private_secrets_and_public_read_only_certificates(
    tmp_path, monkeypatch
):
    config = _safe_runtime_config(tmp_path, monkeypatch)
    b_service._validate_runtime_paths(config)


@pytest.mark.fast
@pytest.mark.parametrize("unsafe_mode", [0o640, 0o604, 0o620, 0o602])
def test_check_config_rejects_group_or_world_access_to_environment_file(
    tmp_path, monkeypatch, unsafe_mode
):
    config = _safe_runtime_config(tmp_path, monkeypatch)
    config.environment_file.chmod(unsafe_mode)
    with pytest.raises(RuntimeError, match="must not be accessible"):
        b_service._validate_runtime_paths(config)


@pytest.mark.fast
def test_check_config_rejects_group_access_to_tls_private_key(tmp_path, monkeypatch):
    config = _safe_runtime_config(tmp_path, monkeypatch)
    config.tls_private_key.chmod(0o640)
    with pytest.raises(RuntimeError, match="must not be accessible"):
        b_service._validate_runtime_paths(config)


@pytest.mark.fast
@pytest.mark.parametrize("attribute", ["tls_certificate", "tls_client_ca"])
@pytest.mark.parametrize("unsafe_mode", [0o664, 0o646])
def test_check_config_rejects_writable_public_tls_material(
    tmp_path, monkeypatch, attribute, unsafe_mode
):
    config = _safe_runtime_config(tmp_path, monkeypatch)
    getattr(config, attribute).chmod(unsafe_mode)
    with pytest.raises(RuntimeError, match="must not be group/world writable"):
        b_service._validate_runtime_paths(config)


@pytest.mark.fast
@pytest.mark.parametrize("attribute", ["environment_file", "tls_private_key"])
def test_check_config_rejects_secret_symlinks(tmp_path, monkeypatch, attribute):
    config = _safe_runtime_config(tmp_path, monkeypatch)
    original = getattr(config, attribute)
    linked = tmp_path / f"linked-{original.name}"
    linked.symlink_to(original)
    with pytest.raises(RuntimeError, match="must not be a symlink"):
        b_service._validate_runtime_paths(replace(config, **{attribute: linked}))


@pytest.mark.fast
def test_check_config_rejects_world_writable_or_symlinked_state_paths(
    tmp_path, monkeypatch
):
    config = _safe_runtime_config(tmp_path, monkeypatch)
    config.temporary_root.chmod(0o777)
    with pytest.raises(RuntimeError, match="private mode 0700"):
        b_service._validate_runtime_paths(config)

    config.temporary_root.chmod(0o700)
    real_database = config.database_path.parent / "real.sqlite3"
    real_database.write_text("state", encoding="utf-8")
    real_database.chmod(0o600)
    config.database_path.symlink_to(real_database)
    with pytest.raises(RuntimeError, match="must not be a symlink"):
        b_service._validate_runtime_paths(config)


@pytest.mark.fast
def test_server_b_runtime_has_no_external_provider_adapter_or_api_call():
    runtime_files = (
        "server_boundary/b_service.py",
        "server_boundary/server_b.py",
        "server_boundary/network_server.py",
        "llm_execution/executor.py",
        "llm_execution/providers.py",
    )
    forbidden_packages = {
        "openai",
        "anthropic",
        "huggingface_hub",
        "httpx",
        "requests",
    }
    forbidden_runtime_text = (
        "OPENAI_API_KEY",
        "api.openai.com",
        "AsyncOpenAI",
        "OpenAI(",
        "responses.create",
        "chat.completions",
    )
    for relative in runtime_files:
        source = (ROOT / relative).read_text(encoding="utf-8")
        tree = ast.parse(source)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".", 1)[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".", 1)[0])
        assert not imported.intersection(forbidden_packages), relative
        for marker in forbidden_runtime_text:
            assert marker not in source, (relative, marker)

    requirements = (ROOT / "requirements-server-b.txt").read_text(
        encoding="utf-8"
    ).casefold()
    assert not re.search(
        r"(?m)^\s*(openai|anthropic|huggingface_hub|httpx|requests)(?:\W|$)",
        requirements,
    )
    service_source = (ROOT / "server_boundary/b_service.py").read_text(encoding="utf-8")
    assert "MockLLMProvider()" in service_source
    assert 'if value != "mock"' in service_source
