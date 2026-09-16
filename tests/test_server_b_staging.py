from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from server_boundary import b_service
from server_boundary.release import PROTOCOL_VERSIONS, ReleaseIdentity
from server_boundary.tls_preflight import CertificateStatus


ROOT = Path(__file__).resolve().parent.parent


class _FakeTLSContext:
    minimum_version = None

    def load_cert_chain(self, certificate, private_key):
        return None

    def load_verify_locations(self, *, cafile):
        return None


def _safe_runtime_config(tmp_path, monkeypatch):
    environment_file = tmp_path / "server-b.env"
    hmac_file = tmp_path / "hmac.env"
    certificate = tmp_path / "server.crt"
    private_key = tmp_path / "server.key"
    client_ca = tmp_path / "client-ca.crt"
    release_manifest = tmp_path / "release-manifest.json"
    for path in (environment_file, hmac_file, certificate, private_key, client_ca):
        path.write_text("hermetic-test\n", encoding="utf-8")
    release_manifest.write_text("{}\n", encoding="utf-8")
    environment_file.chmod(0o600)
    hmac_file.chmod(0o600)
    private_key.chmod(0o600)
    certificate.chmod(0o644)
    client_ca.chmod(0o644)
    release_manifest.chmod(0o644)
    temporary_root = tmp_path / "temporary"
    database_root = tmp_path / "database"
    temporary_root.mkdir(mode=0o700)
    database_root.mkdir(mode=0o700)
    temporary_root.chmod(0o700)  # явно: umask раннера не должен решать права
    database_root.chmod(0o700)
    monkeypatch.setattr(
        b_service.ssl,
        "SSLContext",
        lambda protocol: _FakeTLSContext(),
    )
    monkeypatch.setattr(b_service, "validate_key_pair", lambda *args: None)
    monkeypatch.setattr(
        b_service,
        "inspect_certificate",
        lambda *args, **kwargs: CertificateStatus(
            subject="commonName=localhost",
            sans=("DNS:localhost",),
            not_before="2026-01-01T00:00:00+00:00",
            not_after="2027-01-01T00:00:00+00:00",
            days_remaining=120,
            expiry_state="ok",
            purpose="server",
        ),
    )
    monkeypatch.setattr(
        b_service,
        "load_release_identity",
        lambda *args: ReleaseIdentity(
            release_id="test-release",
            commit_sha="a" * 40,
            built_at="2026-09-08T00:00:00+00:00",
            archive_sha256="sha256:" + "b" * 64,
            requirements_profile="requirements-server-b.txt",
            requirements_sha256="sha256:" + "c" * 64,
            python_version="3.12",
            protocols=dict(PROTOCOL_VERSIONS),
        ),
    )
    monkeypatch.setattr(b_service, "_validate_bind_is_assigned", lambda host: None)
    return b_service.RuntimeConfig(
        limits=b_service.BoundaryLimits(),
        environment_file=environment_file,
        hmac_file=hmac_file,
        temporary_root=temporary_root,
        database_path=database_root / "jobs.sqlite3",
        tls_certificate=certificate,
        tls_private_key=private_key,
        tls_server_ca=client_ca,
        tls_client_ca=client_ca,
        tls_server_name="localhost",
        a_verification_keys={"a-test": b"a" * 32},
        signing_key_id="b-test",
        signing_secret=b"b" * 32,
        provider_name="mock",
        mock_delay_seconds=0,
        host="127.0.0.1",
        port=8443,
        release_manifest=release_manifest,
        expected_release_sha="a" * 40,
        minimum_free_bytes=1,
        require_ntp_sync=False,
        certificate_warning_days=30,
        certificate_critical_days=7,
    )


@pytest.mark.fast
def test_server_b_provider_selection_is_explicit_and_fail_closed(monkeypatch):
    monkeypatch.setenv("AGROPIPE_B_PROVIDER", "mock")
    assert b_service._provider_name() == "mock"

    monkeypatch.setenv("AGROPIPE_B_PROVIDER", "openai")
    assert b_service._provider_name() == "openai"

    monkeypatch.setenv("AGROPIPE_B_PROVIDER", "automatic")
    with pytest.raises(RuntimeError, match="unsupported Server B provider"):
        b_service._provider_name()


@pytest.mark.fast
@pytest.mark.parametrize("value", ["-0.01", "30.01", "nan", "inf", "not-a-number"])
def test_p1_1_mock_delay_is_fail_closed(monkeypatch, value):
    monkeypatch.setenv("AGROPIPE_B_MOCK_DELAY_SECONDS", value)
    with pytest.raises(RuntimeError, match="MOCK_DELAY_SECONDS"):
        b_service._mock_delay_seconds()


@pytest.mark.fast
@pytest.mark.parametrize("value,expected", [("0", 0.0), ("0.25", 0.25), ("30", 30.0)])
def test_p1_1_mock_delay_accepts_bounded_staging_values(monkeypatch, value, expected):
    monkeypatch.setenv("AGROPIPE_B_MOCK_DELAY_SECONDS", value)
    assert b_service._mock_delay_seconds() == expected


@pytest.mark.fast
@pytest.mark.parametrize("address", ["0.0.0.0", "::", "8.8.8.8", "169.254.1.1"])
def test_p1_0_rejects_nonprivate_bind(monkeypatch, address):
    monkeypatch.setenv("AGROPIPE_B_HOST", address)
    with pytest.raises(RuntimeError):
        b_service._private_bind_host()


@pytest.mark.fast
@pytest.mark.parametrize("address", ["127.0.0.1", "10.8.0.2", "172.20.1.2", "192.168.50.2"])
def test_p1_0_accepts_loopback_and_private_bind(monkeypatch, address):
    monkeypatch.setenv("AGROPIPE_B_HOST", address)
    monkeypatch.setenv("AGROPIPE_B_ALLOW_LOOPBACK", "1")
    assert b_service._private_bind_host() == address


@pytest.mark.fast
@pytest.mark.parametrize("address", ["::1", "fd00::2", "2001:db8::2"])
def test_p1_1_rejects_ipv6_until_runtime_support_exists(monkeypatch, address):
    monkeypatch.setenv("AGROPIPE_B_HOST", address)
    with pytest.raises(RuntimeError, match="IPv6 bind is not supported"):
        b_service._private_bind_host()


@pytest.mark.fast
def test_p1_1_loopback_requires_explicit_staging_approval(monkeypatch):
    monkeypatch.setenv("AGROPIPE_B_HOST", "127.0.0.1")
    monkeypatch.delenv("AGROPIPE_B_ALLOW_LOOPBACK", raising=False)
    with pytest.raises(RuntimeError, match="explicit staging approval"):
        b_service._private_bind_host()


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
        "RestrictAddressFamilies=AF_UNIX AF_INET",
        "RuntimeDirectory=agropipe-server-b",
    ):
        assert required in unit
    assert "AF_INET6" not in unit
    assert "EnvironmentFile=/etc/agropipe/server-b/server-b.env" in unit
    assert "EnvironmentFile=/etc/agropipe/server-b/hmac.env" in unit
    assert "OPENAI_API_KEY" not in unit


@pytest.mark.fast
def test_server_b_env_example_contains_no_usable_secret():
    example = (ROOT / "deploy/server-b/server-b.env.example").read_text(encoding="utf-8")
    assert "AGROPIPE_B_PROVIDER=mock" in example
    assert "AGROPIPE_B_MOCK_DELAY_SECONDS=0" in example
    assert "AGROPIPE_B_ENV_FILE=/etc/agropipe/server-b/server-b.env" in example
    assert "AGROPIPE_B_HOST=127.0.0.1" in example
    assert "AGROPIPE_B_ALLOW_LOOPBACK=0" in example
    assert "REPLACE_WITH_FULL_40_CHARACTER_COMMIT_SHA" in example
    assert not re.search(r"(?m)^AGROPIPE_B_SIGNING_SECRET_HEX=[0-9a-fA-F]{64,}$", example)
    assert "OPENAI_API_KEY" not in example


@pytest.mark.fast
def test_check_config_accepts_private_secrets_and_public_read_only_certificates(
    service_runtime_root, monkeypatch
):
    config = _safe_runtime_config(service_runtime_root, monkeypatch)
    b_service._validate_runtime_paths(config)


@pytest.mark.fast
@pytest.mark.parametrize("unsafe_mode", [0o660, 0o604, 0o620, 0o602])
def test_check_config_rejects_group_or_world_access_to_environment_file(
    service_runtime_root, monkeypatch, unsafe_mode
):
    config = _safe_runtime_config(service_runtime_root, monkeypatch)
    config.environment_file.chmod(unsafe_mode)
    with pytest.raises(RuntimeError, match="permissions are unsafe"):
        b_service._validate_runtime_paths(config)


@pytest.mark.fast
def test_check_config_accepts_group_read_for_tls_private_key(service_runtime_root, monkeypatch):
    config = _safe_runtime_config(service_runtime_root, monkeypatch)
    config.tls_private_key.chmod(0o640)
    b_service._validate_runtime_paths(config)


@pytest.mark.fast
def test_check_config_rejects_group_write_to_tls_private_key(service_runtime_root, monkeypatch):
    config = _safe_runtime_config(service_runtime_root, monkeypatch)
    config.tls_private_key.chmod(0o660)
    with pytest.raises(RuntimeError, match="permissions are unsafe"):
        b_service._validate_runtime_paths(config)


@pytest.mark.fast
@pytest.mark.parametrize("attribute", ["tls_certificate", "tls_client_ca"])
@pytest.mark.parametrize("unsafe_mode", [0o664, 0o646])
def test_check_config_rejects_writable_public_tls_material(
    service_runtime_root, monkeypatch, attribute, unsafe_mode
):
    config = _safe_runtime_config(service_runtime_root, monkeypatch)
    getattr(config, attribute).chmod(unsafe_mode)
    with pytest.raises(RuntimeError, match="must not be group/world writable"):
        b_service._validate_runtime_paths(config)


@pytest.mark.fast
@pytest.mark.parametrize("attribute", ["environment_file", "tls_private_key"])
def test_check_config_rejects_secret_symlinks(service_runtime_root, monkeypatch, attribute):
    config = _safe_runtime_config(service_runtime_root, monkeypatch)
    original = getattr(config, attribute)
    linked = service_runtime_root / f"linked-{original.name}"
    linked.symlink_to(original)
    with pytest.raises(RuntimeError, match="must not be a symlink"):
        b_service._validate_runtime_paths(replace(config, **{attribute: linked}))


@pytest.mark.fast
def test_check_config_rejects_world_writable_or_symlinked_state_paths(
    service_runtime_root, monkeypatch
):
    """Пути состояния Server B: каталог temp открыт на запись – отказ именно по
    AGROPIPE_B_TEMP; база – символическая ссылка – отказ именно по AGROPIPE_B_DB.
    Исходная и восстановленная конфигурация проходят проверку целиком, так что
    отказ вызван порчей пути состояния, а не более ранней проверкой (на раннере
    с /tmp 1777 тест раньше получал отказ по предку AGROPIPE_B_ENV_FILE).

    Проверка создаёт jobs.sqlite3 с правами от umask процесса; служба работает
    с UMask=0077 (deploy/server-b/agropipe-server-b.service), тест – так же,
    иначе повторная проверка упала бы на правах базы, а не на пути состояния."""
    previous_umask = os.umask(0o077)
    try:
        _check_state_paths(service_runtime_root, monkeypatch)
    finally:
        os.umask(previous_umask)


def _check_state_paths(service_runtime_root, monkeypatch):
    config = _safe_runtime_config(service_runtime_root, monkeypatch)
    b_service._validate_runtime_paths(config)

    config.temporary_root.chmod(0o777)
    with pytest.raises(
        RuntimeError, match=r"^runtime directory must be private mode 0700: AGROPIPE_B_TEMP$"
    ):
        b_service._validate_runtime_paths(config)

    config.temporary_root.chmod(0o700)
    b_service._validate_runtime_paths(config)

    real_database = config.database_path.parent / "real.sqlite3"
    real_database.write_text("state", encoding="utf-8")
    real_database.chmod(0o600)
    # база уже создана исходной проверкой – подменяется ссылкой на месте
    config.database_path.unlink()
    config.database_path.symlink_to(real_database)
    with pytest.raises(RuntimeError, match=r"^AGROPIPE_B_DB must not be a symlink$"):
        b_service._validate_runtime_paths(config)


@pytest.mark.fast
def test_check_config_rejects_world_writable_parent_chain(service_runtime_root, monkeypatch):
    config = _safe_runtime_config(service_runtime_root, monkeypatch)
    unsafe_parent = service_runtime_root / "unsafe-parent"
    unsafe_parent.mkdir(mode=0o700)
    unsafe_environment = unsafe_parent / "server-b.env"
    unsafe_environment.write_text("test\n", encoding="utf-8")
    unsafe_environment.chmod(0o600)
    unsafe_parent.chmod(0o777)
    with pytest.raises(RuntimeError, match="parent directory is group/world writable"):
        b_service._validate_runtime_paths(
            replace(config, environment_file=unsafe_environment)
        )


@pytest.mark.fast
def test_check_config_rejects_unassigned_private_interface(monkeypatch):
    class UnassignedSocket:
        def bind(self, address):
            raise OSError("not assigned")

        def close(self):
            return None

    monkeypatch.setattr(b_service.socket, "socket", lambda *args: UnassignedSocket())
    with pytest.raises(RuntimeError, match="not assigned"):
        b_service._validate_bind_is_assigned("10.77.0.2")


@pytest.mark.fast
def test_server_b_base_runtime_keeps_mock_profile_sdk_free():
    runtime_files = (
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
    assert "MockLLMProvider(delay_seconds=config.mock_delay_seconds)" in service_source
    # Провайдеры описаны таблицей, а не развилками: раньше здесь проверялось
    # наличие if config.provider_name == "mock"/"openai". Смысл проверки тот же –
    # выбор провайдера остаётся в коде службы и не уезжает в конфигурацию.
    assert "PROVIDERS: dict[str, ProviderPlugin] = {" in service_source
    for name in ("mock", "openai"):
        assert f'ProviderPlugin(\n        name="{name}"' in service_source
    assert "PROVIDERS[config.provider_name].build(config)" in service_source


@pytest.mark.fast
def test_server_b_runtime_import_does_not_require_server_a_network_stack():
    script = """
import builtins
original_import = builtins.__import__
def guarded_import(name, *args, **kwargs):
    if name.split('.', 1)[0] in {'openai', 'anthropic', 'httpx', 'requests'}:
        raise AssertionError(f'forbidden Server B dependency imported: {name}')
    return original_import(name, *args, **kwargs)
builtins.__import__ = guarded_import
import server_boundary.b_service
"""
    subprocess.run(
        [sys.executable, "-c", script],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
