from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

import owner_test_e2e
from llm_execution.openai_provider import OpenAIProviderConfig
from server_boundary import b_service
from server_boundary.limits import BoundaryLimits
from server_boundary.manage_keys import generate_pair


RELEASE = "a" * 40
OPERATOR = "owner-admin"
OWNER = 4242


def _case(tmp_path: Path, *, classification: str = "test", owner: int = OWNER) -> Path:
    cases = tmp_path / "cases"
    case = cases / "2026-09-13_001"
    photos = case / "photos"
    photos.mkdir(parents=True)
    Image.new("RGB", (32, 32), color=(20, 80, 40)).save(photos / "field.jpg", "JPEG")
    (case / "intake.md").write_text(
        f"max_user_id: {owner}\nкультура: кукуруза\nдата съёмки: 2026-09-13\n",
        encoding="utf-8",
    )
    (case / "assembly.json").write_text(
        json.dumps({
            "schema": "agro.case-assembly/v1.0",
            "assembly_id": "assembly_" + "1" * 64,
            "case_id": case.name,
            "user_id": str(owner),
            "status": "committed",
            "committed_at": "2026-09-13T12:00:00+00:00",
        }),
        encoding="utf-8",
    )
    (case / "operator_metadata.json").write_text(
        json.dumps({
            "schema": "agro.operator-metadata/v1.0",
            "classification": classification,
            "classified_at": "2026-09-13T12:01:00+00:00",
            "classified_by": OPERATOR,
        }),
        encoding="utf-8",
    )
    return case


def _configuration(tmp_path: Path) -> tuple[Path, Path]:
    root = tmp_path / "config"
    root.mkdir()
    a_hmac = root / "hmac.env"
    b_hmac = root / "b-hmac.env"
    generate_pair(a_hmac, b_hmac, namespace="owner-test")
    config = root / "owner-test.env"
    config.write_text(
        "\n".join((
            f"AGROPIPE_OWNER_TEST_HMAC_FILE={a_hmac}",
            "AGROPIPE_OWNER_TEST_B_HOST=10.77.0.2",
            "AGROPIPE_OWNER_TEST_B_PORT=8444",
            "AGROPIPE_OWNER_TEST_B_SERVER_NAME=server-b.staging.internal",
            f"AGROPIPE_OWNER_TEST_B_CA={root / 'ca.crt'}",
            f"AGROPIPE_OWNER_TEST_A_CERT={root / 'a.crt'}",
            f"AGROPIPE_OWNER_TEST_A_KEY={root / 'a.key'}",
            f"AGROPIPE_OWNER_TEST_EXPECTED_RELEASE={RELEASE}",
            "AGROPIPE_OWNER_TEST_EXECUTION_PROFILE=owner-test-openai",
            "",
        )),
        encoding="utf-8",
    )
    config.chmod(0o600)
    return config, a_hmac


def _trust(monkeypatch, cases: Path) -> None:
    monkeypatch.setattr(owner_test_e2e, "CASES_ROOT", cases)
    monkeypatch.setattr(owner_test_e2e, "OWNER_USER_ID", OWNER)
    monkeypatch.setattr(
        owner_test_e2e,
        "load_auth_settings",
        lambda: SimpleNamespace(configured=True, username=OPERATOR),
    )
    monkeypatch.setattr(owner_test_e2e, "_release_head", lambda: RELEASE)


@pytest.mark.fast
def test_owner_test_authorization_binds_real_ingress_revision_bundle_and_hmac(tmp_path, monkeypatch):
    case = _case(tmp_path)
    config, hmac_file = _configuration(tmp_path)
    _trust(monkeypatch, case.parent)

    prepared = owner_test_e2e.prepare(case.name, OPERATOR, config)
    signing = owner_test_e2e.load_signing_material(hmac_file)
    request = owner_test_e2e._request(owner_test_e2e.StageName.EXTRACTION, case)
    client = owner_test_e2e._client(signing)
    clearance = client.approve_privacy_clearance(
        request,
        case,
        actor=OPERATOR,
    )
    authorized = owner_test_e2e.authorize(
        case.name,
        OPERATOR,
        expected_case_revision=prepared["case_revision"],
        expected_bundle_sha256=prepared["bundle_sha256"],
        config_path=config,
    )

    assert authorized["case_revision"] == prepared["case_revision"]
    assert authorized["bundle_sha256"] == prepared["bundle_sha256"]
    record = json.loads((case / owner_test_e2e.AUTHORIZATION_FILENAME).read_text())
    owner_test_e2e._validate_authorization(case, record, signing)
    assert record["classification"] == "test"
    assert record["owner_bound"] is True
    assert record["a_signing_key_id"].startswith("a-owner-test-")
    assert "max_user_id:4242" not in json.dumps(record)

    job = client.create_job(
        request,
        case,
        privacy_clearance_id=clearance.clearance_id,
    )
    binding = owner_test_e2e._bind_job(case, record, job, signing)
    assert binding["job_id"] == job.job_id
    assert binding["request_checksum"] == job.request_checksum
    assert binding["authorization_sha256"] == record["authorization_sha256"]
    assert binding["a_signing_key_id"].startswith("a-owner-test-")

    tampered = {**record, "case_revision": "sha256:" + "f" * 64}
    with pytest.raises(owner_test_e2e.OwnerTestE2EError, match="hash"):
        owner_test_e2e._validate_authorization(case, tampered, signing)


@pytest.mark.fast
@pytest.mark.parametrize(
    ("classification", "owner", "message"),
    (("client", OWNER, "TEST classification"), ("test", 9999, "owner")),
)
def test_owner_test_preparation_rejects_client_and_non_owner(
    tmp_path, monkeypatch, classification, owner, message
):
    case = _case(tmp_path, classification=classification, owner=owner)
    config, _ = _configuration(tmp_path)
    _trust(monkeypatch, case.parent)
    with pytest.raises(owner_test_e2e.OwnerTestE2EError, match=message):
        owner_test_e2e.prepare(case.name, OPERATOR, config)


@pytest.mark.fast
def test_owner_test_preparation_rejects_untrusted_operator(tmp_path, monkeypatch):
    case = _case(tmp_path)
    config, _ = _configuration(tmp_path)
    _trust(monkeypatch, case.parent)
    with pytest.raises(owner_test_e2e.OwnerTestE2EError, match="authenticated"):
        owner_test_e2e.prepare(case.name, "someone-else", config)


def _openai_runtime_config() -> b_service.RuntimeConfig:
    return b_service.RuntimeConfig(
        limits=BoundaryLimits(
            max_provider_timeout_seconds=180,
            execution_timeout_seconds=195,
            max_concurrent_jobs=1,
            max_pending_jobs=0,
        ),
        environment_file=Path("/etc/agropipe/server-b/openai-test.env"),
        hmac_file=Path("/etc/agropipe/server-b/openai-test-hmac.env"),
        temporary_root=Path("/run/agropipe-server-b-openai-test/jobs"),
        database_path=Path("/var/lib/agropipe-server-b-openai-test/jobs.sqlite3"),
        tls_certificate=Path("/etc/agropipe/server-b/tls/server.crt"),
        tls_private_key=Path("/etc/agropipe/server-b/tls/server.key"),
        tls_server_ca=Path("/etc/agropipe/server-b/tls/server-ca.crt"),
        tls_client_ca=Path("/etc/agropipe/server-b/tls/client-ca.crt"),
        tls_server_name="server-b.staging.internal",
        a_verification_keys={"a-owner-test-example": b"a" * 32},
        signing_key_id="b-owner-test-example",
        signing_secret=b"b" * 32,
        provider_name="openai",
        mock_delay_seconds=0,
        host="10.77.0.2",
        port=8444,
        release_manifest=Path("/opt/agropipe/server-b/current/release-manifest.json"),
        expected_release_sha=RELEASE,
        minimum_free_bytes=1,
        require_ntp_sync=True,
        certificate_warning_days=30,
        certificate_critical_days=7,
        openai_config=OpenAIProviderConfig(
            api_key="test-sentinel",
            model="gpt-5.6-sol",
            timeout_seconds=180,
            max_output_tokens=16_000,
            sdk_margin_seconds=10,
            max_concurrent_calls=1,
            reasoning_effort="medium",
            temperature=None,
        ),
        execution_profile="owner-test-openai",
    )


@pytest.mark.fast
def test_owner_test_b_profile_is_exact_and_default_port_is_forbidden():
    config = _openai_runtime_config()
    b_service._validate_execution_profile(config)
    with pytest.raises(RuntimeError, match="default Mock port"):
        b_service._validate_execution_profile(
            b_service.RuntimeConfig(**{**config.__dict__, "port": 8443})
        )
    with pytest.raises(RuntimeError, match="isolated A HMAC"):
        b_service._validate_execution_profile(
            b_service.RuntimeConfig(**{
                **config.__dict__,
                "a_verification_keys": {"a-production": b"a" * 32},
            })
        )


@pytest.mark.fast
def test_owner_test_unit_scopes_key_process_state_and_runtime():
    root = Path(__file__).resolve().parents[1]
    unit = (root / "deploy/server-b/agropipe-server-b-openai-test.service").read_text()
    assert "EnvironmentFile=/etc/agropipe/server-b/openai-eval.env" in unit
    assert ".venv-openai/bin/python" in unit
    assert "StateDirectory=agropipe-server-b-openai-test" in unit
    assert "RuntimeDirectory=agropipe-server-b-openai-test" in unit
    assert "Restart=no" in unit
    default_unit = (root / "deploy/server-b/agropipe-server-b.service").read_text()
    assert "openai-eval.env" not in default_unit
    assert ".venv-openai" not in default_unit


@pytest.mark.fast
def test_firewall_can_add_owner_test_port_only_for_a_private_peer():
    import importlib.util

    path = Path(__file__).resolve().parents[1] / "deploy/server-b/render_firewall.py"
    spec = importlib.util.spec_from_file_location("owner_test_firewall", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    rendered = module.render(
        b_address="10.77.0.2",
        a_source="10.77.0.1/32",
        admin_source="192.0.2.10/32",
        wireguard_source="192.0.2.20/32",
        service_port=8443,
        owner_test_port=8444,
        ssh_port=22,
    )
    assert "ip saddr 10.77.0.1/32 ip daddr 10.77.0.2 tcp dport 8444 accept" in rendered
    assert rendered.count("tcp dport 8444 accept") == 1
