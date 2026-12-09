from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

os.environ.setdefault("MAX_BOT_TOKEN", "owner-e2e-test-token")
os.environ.setdefault("MAX_WEBHOOK_SECRET", "owner-e2e-test-secret")

import bot
from intake_case_builder import build_intake_case, solid_jpeg
import case_state
import dashboard.config
import intake
import media_retention
import owner_test_e2e
import owner_workflow
import owner_workflow_state
from dashboard.audit import AuditLog
from dashboard.lifecycle import derive_case_lifecycle
from dashboard.services import CaseCommandService, observe_case
from llm_execution import MockLLMProvider
from llm_execution.openai_provider import (
    OpenAIProvider,
    OpenAIProviderConfig,
    StageGeneration,
)
from llm_execution.stages import build_request, hydrate_request
from server_boundary import b_service
from server_boundary.limits import BoundaryLimits
from server_boundary.manage_keys import generate_pair
from server_boundary.network_server import BoundaryApplication
from server_boundary.security import canonical_json_bytes
from server_boundary.server_a import ServerAClient
from server_boundary.server_b import ServerBService
from server_boundary.transport import SerializedInProcessTransport
from test_openai_provider import _FakeClient, _extraction_case, _payload, _success


RELEASE = "a" * 40
OPERATOR = "owner-admin"
OWNER = 4242

_P1_SPEC = importlib.util.spec_from_file_location(
    "p1_1_acceptance",
    Path(__file__).parents[1] / "deploy" / "server-b" / "p1_1_acceptance.py",
)
assert _P1_SPEC is not None and _P1_SPEC.loader is not None
p1_1_acceptance = importlib.util.module_from_spec(_P1_SPEC)
_P1_SPEC.loader.exec_module(p1_1_acceptance)


def _case(
    tmp_path: Path, *, classification: str | None = "test", owner: int = OWNER
) -> Path:
    # кейс через настоящую сборку приёма (intake_case_builder, AUDIT.md К3 Б):
    # assembly.json, учёт медиа и копия манифеста в .state пишет сама сборка
    case = build_intake_case(
        tmp_path / "cases",
        "2026-09-15_001",
        photos=[("field.jpg", solid_jpeg((32, 32), (20, 80, 40)))],
        files={
            "intake.md": f"max_user_id: {owner}\nкультура: кукуруза\nдата съёмки: 2026-09-13\n",
        },
        user_id=str(owner),
    )
    if classification is not None:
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


# Профиль, усилие рассуждения и store, которые B отдаёт в готовности у каждого
# провайдера. Входные данные тестов, а не ожидания кода.
_PROVIDER_PROFILES = {
    "openai": {"profile": "owner-test-openai", "effort": "medium", "store": "false"},
    "anthropic": {"profile": "owner-test-anthropic", "effort": "high", "store": "none"},
}
_STORE_VALUES = {"false": False, "none": None}
_ROUTE_NUMBERS = {
    "AGROPIPE_OWNER_TEST_TIMEOUT_EXTRACTION": "120",
    "AGROPIPE_OWNER_TEST_TIMEOUT_REASONING": "600",
    "AGROPIPE_OWNER_TEST_RESPONSE_TIMEOUT": "630",
    "AGROPIPE_OWNER_TEST_JOB_TTL": "900",
    "AGROPIPE_OWNER_TEST_MAX_OUTPUT_TOKENS_EXTRACTION": "16000",
    "AGROPIPE_OWNER_TEST_MAX_OUTPUT_TOKENS_REASONING": "48000",
}


def _configuration(
    tmp_path: Path,
    *,
    provider: str = "openai",
    model: str = "gpt-5.6-sol",
    overrides: dict[str, str] | None = None,
) -> tuple[Path, Path]:
    root = tmp_path / "config"
    root.mkdir()
    route = {**_ROUTE_NUMBERS, **(overrides or {})}
    try:
        projection = _test_route(provider,route)
    except ValueError:
        projection = _test_route(provider)
    from server_boundary.routes import RouteStore
    store = RouteStore(root/'routes.sqlite')
    store.install(projection)
    store.switch(projection.route_id,readiness=lambda r:r.readiness(),release=RELEASE)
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
            f"AGROPIPE_OWNER_TEST_ROUTE_STORE={store.path}",
            *(f"{name}={value}" for name, value in route.items()),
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
@pytest.mark.parametrize("case_id", sorted(owner_test_e2e.FORBIDDEN_CASE_IDS))
def test_owner_test_forbids_historical_physical_cases(tmp_path, monkeypatch, case_id):
    cases = tmp_path / "cases"
    (cases / case_id).mkdir(parents=True)
    monkeypatch.setattr(owner_test_e2e, "CASES_ROOT", cases)
    with pytest.raises(owner_test_e2e.OwnerTestE2EError, match="historical case"):
        owner_test_e2e._case_dir(case_id)
    monkeypatch.setattr(
        owner_test_e2e.dashboard_config,
        "AUDIT_LOG_PATH",
        cases.parent / "state" / "dashboard_audit.jsonl",
    )


@pytest.mark.fast
def test_owner_test_authorization_binds_real_ingress_revision_bundle_and_hmac(tmp_path, monkeypatch):
    case = _case(tmp_path)
    config, hmac_file = _configuration(tmp_path)
    _trust(monkeypatch, case.parent)

    prepared = owner_test_e2e.prepare(case.name, OPERATOR, config)
    signing = owner_test_e2e.load_signing_material(hmac_file)
    route = owner_test_e2e.load_route_config(config)
    request = owner_test_e2e._request(route, owner_test_e2e.StageName.EXTRACTION, case)
    client = owner_test_e2e._client(signing)
    clearance = client.approve_owner_test_automated_clearance(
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
    assert clearance.review_type == "owner-test-automated"
    record = json.loads((case / owner_test_e2e.AUTHORIZATION_FILENAME).read_text())
    owner_test_e2e._validate_authorization(
        case, record, signing, execution_profile=route.execution_profile
    )
    assert record["classification"] == "test"
    assert record["owner_bound"] is True
    assert record["a_signing_key_id"].startswith("a-owner-test-")
    assert "max_user_id:4242" not in json.dumps(record)

    from server_boundary.routes import RouteStore, ExecutionRoute
    client.route_store = RouteStore(route.route_store_path)
    client.authorized_routes = tuple(ExecutionRoute.model_validate(r) for r in record['authorized_routes'])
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
    assert owner_test_e2e._bind_job(case, record, job, signing) == binding

    tampered = {**record, "case_revision": "sha256:" + "f" * 64}
    with pytest.raises(owner_test_e2e.OwnerTestE2EError, match="hash"):
        owner_test_e2e._validate_authorization(
            case, tampered, signing, execution_profile=route.execution_profile
        )

    reused = owner_test_e2e.authorize(
        case.name,
        OPERATOR,
        expected_case_revision=prepared["case_revision"],
        expected_bundle_sha256=prepared["bundle_sha256"],
        config_path=config,
    )
    assert reused["authorization_id"] == authorized["authorization_id"]
    assert reused["idempotent"] is True


@pytest.mark.fast
def test_owner_test_process_classifies_and_auto_clears_real_owner_case(
    tmp_path, monkeypatch
):
    case = _case(tmp_path, classification=None)
    config, _ = _configuration(tmp_path)
    _trust(monkeypatch, case.parent)
    monkeypatch.setattr(
        owner_test_e2e,
        "run",
        lambda case_id, operator, config_path: {
            "case_id": case_id,
            "release": RELEASE,
            "publication": {"revision": "sha256:" + "1" * 64},
        },
    )

    completed = owner_test_e2e.process(
        case.name,
        OPERATOR,
        config,
        authorize_live_openai=True,
    )

    metadata = json.loads((case / "operator_metadata.json").read_text())
    assert metadata["classification"] == "test"
    assert completed["classification"]["classification"] == "test"
    assert completed["privacy_clearance"]["review_type"] == "owner-test-automated"
    assert completed["authorization"]["case_revision"].startswith("sha256:")


@pytest.mark.fast
def test_automatic_owner_policy_is_explicitly_versioned_and_case_bound(
    tmp_path, monkeypatch
):
    case = _case(tmp_path, classification=None)
    config, hmac_file = _configuration(tmp_path)
    _trust(monkeypatch, case.parent)
    monkeypatch.setattr(
        owner_test_e2e,
        "run",
        lambda case_id, operator, config_path: {
            "case_id": case_id,
            "release": RELEASE,
            "publication": {"revision": "sha256:" + "1" * 64},
        },
    )

    owner_test_e2e.process_automated(
        case.name,
        OPERATOR,
        policy_version="owner-bound-test-auto/v1.0",
        config_path=config,
    )

    signing = owner_test_e2e.load_signing_material(hmac_file)
    record = json.loads((case / owner_test_e2e.AUTHORIZATION_FILENAME).read_text())
    owner_test_e2e._validate_authorization(
        case,
        record,
        signing,
        execution_profile=owner_test_e2e.load_route_config(config).execution_profile,
    )
    assert record["authorization_mode"] == "trusted-owner-policy"
    assert record["policy_version"] == "owner-bound-test-auto/v1.0"
    assert record["case_id"] == case.name
    classification_event = json.loads(
        (case / owner_test_e2e.AUTO_CLASSIFICATION_FILENAME).read_text()
    )
    assert classification_event["event"] == "AUTO_CLASSIFIED_TEST_OWNER"
    assert classification_event["policy_version"] == "owner-bound-test-auto/v1.0"
    assert "max_user_id:4242" not in json.dumps(classification_event)

    with pytest.raises(owner_test_e2e.OwnerTestE2EError, match="policy version"):
        owner_test_e2e.process_automated(
            case.name,
            OPERATOR,
            policy_version="manual",
            config_path=config,
        )


@pytest.mark.fast
def test_owner_test_process_requires_explicit_live_guard_and_never_relabels_client(
    tmp_path, monkeypatch
):
    case = _case(tmp_path, classification="client")
    config, _ = _configuration(tmp_path)
    _trust(monkeypatch, case.parent)

    with pytest.raises(owner_test_e2e.OwnerTestE2EError, match="explicit"):
        owner_test_e2e.process(case.name, OPERATOR, config)
    with pytest.raises(owner_test_e2e.OwnerTestE2EError, match="CLIENT"):
        owner_test_e2e.process(
            case.name,
            OPERATOR,
            config,
            authorize_live_openai=True,
        )
    assert json.loads((case / "operator_metadata.json").read_text())[
        "classification"
    ] == "client"


@pytest.mark.fast
def test_scoped_owner_clearance_satisfies_lifecycle_only_for_owner_bound_test(
    tmp_path, monkeypatch
):
    case = _case(tmp_path)
    monkeypatch.setattr(dashboard.config, "OWNER_USER_ID", OWNER)
    config_path, _ = _configuration(tmp_path)
    request = owner_test_e2e._request(
        owner_test_e2e.load_route_config(config_path),
        owner_test_e2e.StageName.EXTRACTION,
        case,
    )
    client = ServerAClient(
        signing_key_id="a-owner-test-example",
        signing_secret=b"a" * 32,
        b_verification_keys={"b-owner-test-example": b"b" * 32},
    )
    clearance = client.approve_owner_test_automated_clearance(
        request,
        case,
        actor="owner-test-automated-privacy-gate",
    )
    assert clearance.review_type == "owner-test-automated"

    case_payload = json.loads(
        (
            Path(__file__).parents[1]
            / "experiments/visual-v2/fixtures/buguruslan_corn.json"
        ).read_text(encoding="utf-8")
    )
    case_payload["meta"]["case_id"] = case.name
    case_payload["photos"] = []
    (case / "case.json").write_text(json.dumps(case_payload), encoding="utf-8")
    conclusion = case / "conclusion.pdf"
    decision = case / "decision.pdf"
    conclusion.write_bytes(b"%PDF-1.4\nconclusion\n")
    decision.write_bytes(b"%PDF-1.4\ndecision\n")
    report = case / "report.pdf"
    report.write_bytes(b"%PDF-1.4\nreport\n")
    case_state.write_publication_manifest(
        case,
        case / "case.json",
        [("report_pdf", report), ("zakluchenie_pdf", conclusion), ("list_pdf", decision)],
    )

    owner_lifecycle = derive_case_lifecycle(case)
    assert owner_lifecycle.privacy_state == "CLEARED"
    assert owner_lifecycle.technical_stage == "APPROVAL_REQUIRED"
    assert next(
        item for item in owner_lifecycle.readiness if item.code == "privacy_clear"
    ).satisfied is True

    metadata = json.loads((case / "operator_metadata.json").read_text())
    metadata["classification"] = "client"
    (case / "operator_metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
    client_lifecycle = derive_case_lifecycle(case)
    assert client_lifecycle.privacy_state == "REVIEW_REQUIRED"
    assert next(
        item for item in client_lifecycle.readiness if item.code == "privacy_clear"
    ).satisfied is False


@pytest.mark.integration
def test_production_shaped_mock_pipeline_reaches_exact_pdf_publication(tmp_path):
    case = p1_1_acceptance._extraction_case(tmp_path)
    client = ServerAClient(
        signing_key_id="a-current",
        signing_secret=b"a" * 32,
        b_verification_keys={"b-current": b"b" * 32},
    )
    service = ServerBService(
        a_verification_keys={"a-current": b"a" * 32},
        signing_key_id="b-current",
        signing_secret=b"b" * 32,
        temporary_root=tmp_path / "b-temp",
        provider=MockLLMProvider(),
    )
    transport = SerializedInProcessTransport(service)

    extraction = p1_1_acceptance._cleared_job(client, "extraction", case)
    assert client.run_remote(extraction, case, transport) == case / "extraction.json"
    p1_1_acceptance._deterministic_publication(case, Path(__file__).parents[1])
    reasoning = p1_1_acceptance._cleared_job(client, "reasoning", case)
    assert client.run_remote(reasoning, case, transport) == case / "reasoning.json"
    publication = p1_1_acceptance._render_publication(
        case, Path(__file__).parents[1]
    )

    assert service.provider.calls == 2
    assert len(publication["revision"]) == 64
    assert all(char in "0123456789abcdef" for char in publication["revision"])
    assert all((case / item["filename"]).is_file() for item in publication["artifacts"])
    assert media_retention.validate_media_invariants(
        case, expected_photos=6, expected_voice=0
    )["original_references"] == 6
    provenance = media_retention.load_media_provenance(case)
    assert all(item["outbound_derivatives"] for item in provenance["items"])


@pytest.mark.integration
def test_autonomous_owner_workflow_mock_replay_reaches_dashboard_delivery_sent(
    tmp_path, monkeypatch, reasoning_keys
):
    case = p1_1_acceptance._extraction_case(tmp_path / "cases")
    intake_text = (case / "intake.md").read_text(encoding="utf-8")
    (case / "intake.md").write_text(
        f"max_user_id: {OWNER}\n" + intake_text,
        encoding="utf-8",
    )
    assembly = json.loads((case / "assembly.json").read_text())
    assembly["user_id"] = str(OWNER)
    (case / "assembly.json").write_text(json.dumps(assembly), encoding="utf-8")
    config, hmac_file = _configuration(tmp_path)
    _trust(monkeypatch, case.parent)
    signing = owner_test_e2e.load_signing_material(hmac_file)
    b_key_id, b_secret = next(iter(signing.b_keys.items()))
    provider = MockLLMProvider()
    limits = BoundaryLimits(
        max_provider_timeout_seconds=600,
        execution_timeout_seconds=615,
        max_concurrent_jobs=1,
        max_pending_jobs=0,
    )
    service = ServerBService(
        a_verification_keys={signing.key_id: signing.secret},
        signing_key_id=b_key_id,
        signing_secret=b_secret,
        temporary_root=tmp_path / "server-b",
        provider=provider,
        limits=limits,
    )
    from server_boundary.b_routes import BoundRoute
    route = _test_route()
    service.routes = {route.route_id:BoundRoute(route,provider,True)}
    service.release = RELEASE
    delegate = SerializedInProcessTransport(service)

    class MockPhysicalTransport:
        def send(self, serialized):
            return delegate.send(serialized)

        def reconcile(self, serialized):
            return delegate.reconcile(serialized)

        def cancel(self, serialized):
            return delegate.cancel(serialized)

        def health_status(self, endpoint):
            assert endpoint == "ready"
            # Пределы – те же, что у B в процессе: готовность не выдумывает их.
            return _ready(
                "gpt-5.6-sol",
                provider_timeout_seconds=delegate.service.limits.max_provider_timeout_seconds,
                execution_timeout_seconds=delegate.service.limits.execution_timeout_seconds,
            )

    monkeypatch.setattr(owner_test_e2e, "_transport", lambda _: MockPhysicalTransport())
    owner_workflow_state.initialize(
        case,
        policy_version="owner-bound-test-auto/v1.0",
        release=RELEASE,
    )

    completed = owner_test_e2e.process_automated(
        case.name,
        OPERATOR,
        policy_version="owner-bound-test-auto/v1.0",
        config_path=config,
    )
    replay = owner_test_e2e.process_automated(
        case.name,
        OPERATOR,
        policy_version="owner-bound-test-auto/v1.0",
        config_path=config,
    )

    publication = case_state.load_publication(case, verify_files=True)
    workflow = owner_workflow_state.load(case)
    assert completed["next_state"] == "manual-dashboard-review"
    assert replay["recovered"] is True
    assert publication is not None
    assert workflow["status"] == "APPROVAL_REQUIRED"
    assert workflow["provider_calls_accepted"] == 2
    assert provider.calls == 2

    monkeypatch.setattr(dashboard.config, "OWNER_USER_ID", OWNER)
    monkeypatch.setattr(intake, "CASES_DIR", case.parent)
    monkeypatch.setattr(intake, "OWNER_USER_ID", str(OWNER))
    monkeypatch.setattr(intake.backup_cases, "run_once", lambda: None)
    intake._last_attempt.clear()
    dashboard_service = CaseCommandService(
        case.parent,
        AuditLog(tmp_path / "dashboard_audit.jsonl"),
        trusted_admin_operator=OPERATOR,
        trusted_owner_max_user_id=OWNER,
    )
    before = observe_case(case)
    command = dashboard_service.approve_and_request_test_owner_send(
        operator=OPERATOR,
        case_id=case.name,
        expected_state_token=before.state_token,
        expected_revision=before.revision or "",
        expected_artifact_sha256=before.artifact_sha256 or "",
    )

    class MockMAX:
        def __init__(self):
            self.payload = None

        async def upload_file(self, path):
            self.payload = Path(path).read_bytes()
            return "upload-token"

        async def send_file(self, user_id, token, text=""):
            assert user_id == OWNER
            assert token == "upload-token"
            return {"message": {"body": {"mid": "mid-autonomous-owner"}}}

        async def send_text(self, user_id, text, buttons=None):
            raise AssertionError("delivery must not send an extra text message")

    api = MockMAX()
    asyncio.run(intake._deliver_once(api, lambda kind, payload: None))
    sent = case_state.load_workflow_marker(case / "SENT", "sent")
    approval = case_state.load_workflow_marker(case / "APPROVED", "approved")
    assert command.code == "test_owner_approved_and_send_requested"
    assert sent["delivery_policy"] == case_state.TEST_OWNER_ONLY_POLICY
    assert sent["recipient_reference"] == f"max_user_id:{OWNER}"
    assert sent["artifact_sha256"] == approval["artifact_sha256"]
    assert api.payload is not None
    assert "mid-autonomous-owner" in json.dumps(sent)


@pytest.mark.integration
def test_max_shaped_intake_runs_autonomously_to_ready_and_mocked_sent(
    tmp_path, monkeypatch, reasoning_keys
):
    cases = tmp_path / "cases"
    cases.mkdir()
    # Keep the real historical guard intact while forcing this fresh fixture
    # onto an ID that has never been used by physical acceptance.
    (cases / f"{intake.datetime.now().strftime('%Y-%m-%d')}_001").mkdir()
    config, hmac_file = _configuration(tmp_path)
    _trust(monkeypatch, cases)
    monkeypatch.setattr(intake, "CASES_DIR", cases)
    monkeypatch.setattr(intake, "OWNER_USER_ID", str(OWNER))
    monkeypatch.setattr(bot, "LOG", tmp_path / "webhook.log")
    monkeypatch.setattr(dashboard.config, "OWNER_USER_ID", OWNER)
    monkeypatch.setattr(intake.backup_cases, "run_once", lambda: None)
    monkeypatch.setattr(
        owner_workflow,
        "load_auth_settings",
        lambda: SimpleNamespace(configured=True, username=OPERATOR),
    )
    intake._user_locks.clear()
    intake._last_attempt.clear()
    policy = owner_workflow.OwnerWorkflowPolicy(
        enabled=True,
        version="owner-bound-test-auto/v1.0",
        route_config=config,
        poll_seconds=0.01,
        cases_root=cases,
        state_dir=tmp_path / "state",
    )
    activation = owner_workflow.ensure_activation(policy, release=RELEASE)

    signing = owner_test_e2e.load_signing_material(hmac_file)
    b_key_id, b_secret = next(iter(signing.b_keys.items()))
    provider = MockLLMProvider()
    # The resolved intake date can make the material non-current. The happy
    # path must return a safe limited report, not unconditional harvest readiness.
    original_fixture = provider._fixture
    limited = json.loads((Path(__file__).resolve().parents[1] /
                          "fixtures/r09/reasoning_corn_limited.json").read_text())
    monkeypatch.setattr(provider, "_fixture", lambda request:
                        limited if request.stage.value == "reasoning" else original_fixture(request))
    b_service_instance = ServerBService(
        a_verification_keys={signing.key_id: signing.secret},
        signing_key_id=b_key_id,
        signing_secret=b_secret,
        temporary_root=tmp_path / "server-b",
        provider=provider,
        limits=BoundaryLimits(
            max_provider_timeout_seconds=600,
            execution_timeout_seconds=615,
            max_concurrent_jobs=1,
            max_pending_jobs=0,
        ),
    )
    from server_boundary.b_routes import BoundRoute
    route = _test_route()
    b_service_instance.routes = {route.route_id:BoundRoute(route,provider,True)}
    b_service_instance.release = RELEASE
    delegate = SerializedInProcessTransport(b_service_instance)

    class MockPhysicalTransport:
        def send(self, serialized):
            return delegate.send(serialized)

        def reconcile(self, serialized):
            return delegate.reconcile(serialized)

        def cancel(self, serialized):
            return delegate.cancel(serialized)

        def health_status(self, endpoint):
            assert endpoint == "ready"
            # Пределы – те же, что у B в процессе: готовность не выдумывает их.
            return _ready(
                "gpt-5.6-sol",
                provider_timeout_seconds=delegate.service.limits.max_provider_timeout_seconds,
                execution_timeout_seconds=delegate.service.limits.execution_timeout_seconds,
            )

    monkeypatch.setattr(owner_test_e2e, "_transport", lambda _: MockPhysicalTransport())

    class MockMAX:
        def __init__(self):
            self.texts = []
            self.answers = []
            self.sent_payload = None

        async def download(self, url, max_bytes=None):
            color = tuple(hashlib.sha256(url.encode()).digest()[:3])
            buffer = io.BytesIO()
            Image.new("RGB", (32, 24), color=color).save(buffer, "JPEG")
            return buffer.getvalue(), "image/jpeg"

        async def send_text(self, user_id, text, buttons=None):
            self.texts.append((user_id, text, buttons))
            return {"message_id": f"note-{len(self.texts)}"}

        async def answer_callback(self, callback_id, text):
            self.answers.append((callback_id, text))

        async def upload_file(self, path):
            self.sent_payload = Path(path).read_bytes()
            return "upload-token"

        async def send_file(self, user_id, token, text=""):
            assert user_id == OWNER and token == "upload-token"
            return {"message": {"body": {"mid": "mid-max-shaped"}}}

    api = MockMAX()
    message = {
        "message": {
            "sender": {"user_id": OWNER, "name": "Owner"},
            "body": {
                "text": (
                    "культура: кукуруза; регион: Курганская область; "
                    "хозяйство: ООО Ромашка; дата съёмки: 14.09.2026; "
                    "фаза: BBCH 83; обработки сезона: гербицид 20 мая, 1,2 л/га; "
                    "описание: нижние листья желтеют"
                ),
                "attachments": [
                    {"type": "image", "payload": {"url": f"https://invalid/{index}"}}
                    for index in range(6)
                ],
            },
        }
    }
    callback = {
        "callback": {
            "callback_id": "submit-owner",
            "payload": bot.SUBMIT_PAYLOAD,
            "user": {"user_id": OWNER},
        }
    }
    asyncio.run(bot.handle_message_created(message, api))
    asyncio.run(bot.handle_message_callback(callback, api))
    case = next(
        path
        for path in cases.iterdir()
        if (path / "assembly.json").is_file()
    )

    assert json.loads((case / "assembly.json").read_text())["status"] == "committed"
    assert media_retention.validate_media_invariants(
        case, expected_photos=6, expected_voice=0
    )["original_references"] == 6
    processed = asyncio.run(owner_workflow.run_owner_workflow_once(
        api,
        policy=policy,
        activation=activation,
        owner_user_id=OWNER,
        release=RELEASE,
    ))
    assert processed is True
    assert provider.calls == 2
    notification = json.loads((case / owner_workflow.READY_MARKER).read_text())
    assert notification["state"] == "SENT"
    assert "готово к проверке" in api.texts[-1][1]

    dashboard_service = CaseCommandService(
        cases,
        AuditLog(tmp_path / "dashboard-audit.jsonl"),
        trusted_admin_operator=OPERATOR,
        trusted_owner_max_user_id=OWNER,
    )
    before = observe_case(case)
    dashboard_service.approve_and_request_test_owner_send(
        operator=OPERATOR,
        case_id=case.name,
        expected_state_token=before.state_token,
        expected_revision=before.revision or "",
        expected_artifact_sha256=before.artifact_sha256 or "",
    )
    asyncio.run(intake._deliver_once(api, lambda kind, payload: None))

    sent = case_state.load_workflow_marker(case / "SENT", "sent")
    approval = case_state.load_workflow_marker(case / "APPROVED", "approved")
    assert sent["recipient_reference"] == f"max_user_id:{OWNER}"
    assert sent["artifact_sha256"] == approval["artifact_sha256"]
    assert api.sent_payload is not None
    assert "mid-max-shaped" in json.dumps(sent)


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
        provider_config=OpenAIProviderConfig(
            api_key="test-sentinel",
            model="gpt-5.6-sol",
            timeout_seconds=180,
            max_output_tokens=16_000,
            sdk_margin_seconds=10,
            max_concurrent_calls=1,
            reasoning_effort="medium",
            temperature=None,
            stage_generation={
                "extraction": StageGeneration(
                    max_output_tokens=16_000, reasoning_effort="medium"
                ),
                "reasoning": StageGeneration(
                    max_output_tokens=16_000, reasoning_effort="medium"
                ),
            },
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
@pytest.mark.parametrize("model", ["gpt-5.6-sol", "reserve-model-from-config"])
def test_owner_test_b_sends_the_model_from_its_config(tmp_path, monkeypatch, model):
    for name, value in {
        "OPENAI_API_KEY": "test-sentinel",
        "AGROPIPE_B_OPENAI_MODEL": model,
        "AGROPIPE_B_OPENAI_REASONING_EFFORT_EXTRACTION": "medium",
        "AGROPIPE_B_OPENAI_REASONING_EFFORT_REASONING": "medium",
        "AGROPIPE_B_OPENAI_MAX_OUTPUT_TOKENS_EXTRACTION": "16000",
        "AGROPIPE_B_OPENAI_MAX_OUTPUT_TOKENS_REASONING": "16000",
        "AGROPIPE_B_OPENAI_SDK_MARGIN_SECONDS": "10",
        "AGROPIPE_B_OPENAI_MAX_CONCURRENT_CALLS": "1",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("AGROPIPE_B_OPENAI_TEMPERATURE", raising=False)
    base = _openai_runtime_config()
    config = b_service.RuntimeConfig(**{
        **base.__dict__,
        "provider_config": b_service.PROVIDERS["openai"].load_config(base.limits),
    })
    b_service._validate_execution_profile(config)

    client = _FakeClient(_success(_payload("extraction_kukuruza_zerno.json")))
    monkeypatch.setattr(
        b_service,
        "OpenAIProvider",
        lambda provider_config: OpenAIProvider(provider_config, client=client),
    )
    provider = b_service._build_provider(config)
    case_dir = _extraction_case(tmp_path)
    request = build_request("extraction", case_dir)
    provider.execute(request, hydrate_request(request, case_dir))

    assert provider.provider_name == "openai"
    assert provider.model_name == model
    assert client.responses.calls[0]["model"] == model


def _test_route(provider='openai', numbers=None):
    from server_boundary.b_routes import describe_route, profile_examples
    from llm_execution.contracts import GenerationRequirements
    numbers = numbers or _ROUTE_NUMBERS
    # The profile model is Mock in these hermetic workflow tests.
    generations = {stage:GenerationRequirements(temperature=None,
        max_output_tokens=int(numbers['AGROPIPE_OWNER_TEST_MAX_OUTPUT_TOKENS_'+stage.upper()]),
        timeout_seconds=float(numbers['AGROPIPE_OWNER_TEST_TIMEOUT_'+stage.upper()])) for stage in ['extraction','reasoning']}
    return describe_route('route-primary' if provider=='openai' else 'route-reserve',
        _PROVIDER_PROFILES[provider]['profile'],MockLLMProvider(),profile_examples(generations),release=RELEASE)


def _ready(model='', provider='openai', **changes):
    route = _test_route(provider)
    return {'status':'ready','release':RELEASE,'routes':{route.route_id:route.readiness()},
            'provider_timeout_seconds':600.0,'execution_timeout_seconds':615.0,**changes}


@pytest.mark.fast
def test_owner_test_a_expects_opaque_route_from_its_config(tmp_path):
    config_path,_ = _configuration(tmp_path)
    config = owner_test_e2e.load_route_config(config_path)
    assert owner_test_e2e._verify_readiness(config,_ready(),RELEASE)['route_id'] == config.route.route_id
    for readiness in [_ready(provider='anthropic'),_ready(routes={})]:
        with pytest.raises(owner_test_e2e.OwnerTestE2EError,match='readiness does not match'):
            owner_test_e2e._verify_readiness(config,readiness,RELEASE)


_ROUTE_KEYS = ('AGROPIPE_OWNER_TEST_ROUTE_STORE', *_ROUTE_NUMBERS)


@pytest.mark.fast
@pytest.mark.parametrize("name", _ROUTE_KEYS)
def test_owner_test_a_has_no_code_default_for_route_values(tmp_path, name):
    config_path, _ = _configuration(tmp_path)
    rows = config_path.read_text(encoding="utf-8").splitlines()
    config_path.write_text(
        "\n".join(row for row in rows if not row.startswith(f"{name}=")) + "\n",
        encoding="utf-8",
    )
    with pytest.raises(owner_test_e2e.OwnerTestE2EError, match=name):
        owner_test_e2e.load_route_config(config_path)


@pytest.mark.fast
@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("AGROPIPE_OWNER_TEST_TIMEOUT_REASONING", "0"),
        ("AGROPIPE_OWNER_TEST_JOB_TTL", "inf"),
        ("AGROPIPE_OWNER_TEST_MAX_OUTPUT_TOKENS_REASONING", "48000.5"),
        ("AGROPIPE_OWNER_TEST_MAX_OUTPUT_TOKENS_EXTRACTION", "-1"),
    ],
)
def test_owner_test_a_refuses_invalid_route_values(tmp_path, name, value):
    config_path, _ = _configuration(tmp_path, overrides={name: value})
    with pytest.raises(owner_test_e2e.OwnerTestE2EError, match=name):
        owner_test_e2e.load_route_config(config_path)


@pytest.mark.fast
def test_owner_test_a_accepts_reserve_route_without_provider_knobs(tmp_path):
    config_path,_ = _configuration(tmp_path,provider='anthropic')
    config = owner_test_e2e.load_route_config(config_path)
    expected = owner_test_e2e._verify_readiness(config,_ready(provider='anthropic'),RELEASE)
    assert expected['route_sha256'] == config.route.sha256
    for field in ['route_sha256','release','available','authorized','compatible']:
        ready = _ready(provider='anthropic')
        ready['routes'][config.route.route_id][field] = False
        with pytest.raises(owner_test_e2e.OwnerTestE2EError,match='readiness does not match'):
            owner_test_e2e._verify_readiness(config,ready,RELEASE)


@pytest.mark.fast
def test_owner_test_a_generation_transport_and_ttl_come_from_its_config(tmp_path, monkeypatch):
    numbers = {
        "AGROPIPE_OWNER_TEST_TIMEOUT_EXTRACTION": "111",
        "AGROPIPE_OWNER_TEST_TIMEOUT_REASONING": "555",
        "AGROPIPE_OWNER_TEST_RESPONSE_TIMEOUT": "777",
        "AGROPIPE_OWNER_TEST_JOB_TTL": "888",
        "AGROPIPE_OWNER_TEST_MAX_OUTPUT_TOKENS_EXTRACTION": "12345",
        "AGROPIPE_OWNER_TEST_MAX_OUTPUT_TOKENS_REASONING": "54321",
    }
    config_path, _ = _configuration(tmp_path, overrides=numbers)
    config = owner_test_e2e.load_route_config(config_path)
    stage = owner_test_e2e.StageName
    extraction = owner_test_e2e._generation(config, stage.EXTRACTION)
    reasoning = owner_test_e2e._generation(config, stage.REASONING)
    assert extraction.timeout_seconds == float(numbers["AGROPIPE_OWNER_TEST_TIMEOUT_EXTRACTION"])
    assert reasoning.timeout_seconds == float(numbers["AGROPIPE_OWNER_TEST_TIMEOUT_REASONING"])
    assert extraction.max_output_tokens == int(numbers["AGROPIPE_OWNER_TEST_MAX_OUTPUT_TOKENS_EXTRACTION"])
    assert reasoning.max_output_tokens == int(numbers["AGROPIPE_OWNER_TEST_MAX_OUTPUT_TOKENS_REASONING"])
    monkeypatch.setattr(owner_test_e2e, "HTTPSRemoteTransport", SimpleNamespace)
    transport = owner_test_e2e._transport(config)
    assert transport.timeouts.response_seconds == float(numbers["AGROPIPE_OWNER_TEST_RESPONSE_TIMEOUT"])

    class TTLProbe(Exception):
        pass

    class ProbeClient:
        def create_job(self, request, case_dir, *, privacy_clearance_id, ttl_seconds):
            assert request.generation == extraction
            raise TTLProbe(ttl_seconds)

    with pytest.raises(TTLProbe) as probe:
        owner_test_e2e._remote_stage(
            config=config,
            case_dir=_case(tmp_path),
            stage=stage.EXTRACTION,
            authorization={},
            client=ProbeClient(),
            signing=None,
            transport=None,
            privacy_clearance_id=None,
        )
    assert probe.value.args[0] == int(numbers["AGROPIPE_OWNER_TEST_JOB_TTL"])


def _succeeded_stage(tmp_path, monkeypatch, output: dict) -> tuple[Path, list[dict]]:
    """_remote_stage на подделках клиента и хранилища A: принятый ответ модели
    с заданным содержимым, дальше – настоящий код записи timeline."""
    config_path, _ = _configuration(tmp_path, provider="anthropic", model="claude-opus-5")
    config = owner_test_e2e.load_route_config(config_path)
    case = _case(tmp_path)
    job = SimpleNamespace(
        job_id="job_" + "a" * 32,
        request_checksum="sha256:" + "1" * 64,
        outbound_bundle=SimpleNamespace(bundle_sha256="sha256:" + "2" * 64),
        privacy_clearance=SimpleNamespace(clearance_id="clearance_" + "3" * 32),
    )
    accepted = SimpleNamespace(
        status=SimpleNamespace(value="succeeded"),
        result_checksum="sha256:" + "4" * 64,
        output_sha256="sha256:" + "5" * 64,
        validated_structured_output=output,
        provenance=SimpleNamespace(
            provider="anthropic",
            model="claude-opus-5",
            provider_request_id="req_probe",
            prompt_hash="sha256:" + "6" * 64,
            b_input_manifest_hash="sha256:" + "7" * 64,
            usage=None,
            attempt_number=1,
        ),
        validation=SimpleNamespace(model_dump=lambda mode: {"structural": "passed"}),
    )

    class Client:
        def create_job(self, request, case_dir, *, privacy_clearance_id, ttl_seconds):
            return job

        def run_remote(self, job_arg, case_dir, transport):
            return case_dir / "extraction.json"

    class Store:
        def __init__(self, case_dir):
            pass

        def status(self, job_id):
            return SimpleNamespace(value="running")

        def accepted_result(self, job_id):
            return accepted

    monkeypatch.setattr(owner_test_e2e, "AJobStore", Store)
    monkeypatch.setattr(
        owner_test_e2e, "_bind_job", lambda *args: {"binding_sha256": "sha256:" + "8" * 64}
    )
    owner_test_e2e._remote_stage(
        config=config,
        case_dir=case,
        stage=owner_test_e2e.StageName.EXTRACTION,
        authorization={},
        client=Client(),
        signing=None,
        transport=None,
        privacy_clearance_id=None,
    )
    rows = [
        json.loads(line)
        for line in (case / owner_test_e2e.TIMELINE_FILENAME).read_text(encoding="utf-8").splitlines()
    ]
    return case, rows


@pytest.mark.fast
def test_owner_test_a_records_name_heuristic_in_result_as_timeline_warning(tmp_path, monkeypatch):
    # Первый прогон 17.09: «…поля…» в quality_note отверг ответ извлечения.
    # Теперь ответ принят, а A пишет предупреждение без самого текста.
    text = "Середины поля не видно"
    _, rows = _succeeded_stage(
        tmp_path, monkeypatch, {"frames": [{"quality_note": "резкий"}, {"quality_note": text}]}
    )
    events = [row["event"] for row in rows]
    assert "extraction_privacy_warning" in events
    assert events.index("extraction_privacy_warning") < events.index("extraction_succeeded")
    warning = next(row for row in rows if row["event"] == "extraction_privacy_warning")
    (finding,) = warning["details"]["findings"]
    assert finding["json_path"] == "$.frames[1].quality_note"
    assert finding["schema_field"] == "quality_note"
    assert finding["rule"] == "name_near_field_heuristic"
    assert finding["value_length"] == len(text)
    assert finding["value_sha256"].startswith("sha256:")
    assert warning["details"]["job_id"] == "job_" + "a" * 32
    assert text not in json.dumps(rows, ensure_ascii=False)


@pytest.mark.fast
@pytest.mark.parametrize("text", ("Сорт Скороспелка Уральская", "Иван Петров"))
def test_owner_test_a_records_person_rule_in_result_as_timeline_warning(tmp_path, monkeypatch, text):
    # Решение владельца 21.09 (AUDIT_fable_2026-09-21.md, §1.4; TAILS.md Ф4):
    # два слова с заглавной в ответе модели – предупреждение без текста, не отказ.
    _, rows = _succeeded_stage(
        tmp_path, monkeypatch, {"frames": [{"quality_note": "резкий"}, {"quality_note": text}]}
    )
    events = [row["event"] for row in rows]
    assert "extraction_succeeded" in events
    assert "extraction_privacy_warning" in events
    warning = next(row for row in rows if row["event"] == "extraction_privacy_warning")
    (finding,) = [f for f in warning["details"]["findings"] if f["rule"] == "obvious_person_heuristic"]
    assert finding["json_path"] == "$.frames[1].quality_note"
    assert finding["category"] == "person"
    assert finding["value_length"] == len(text)
    assert finding["value_sha256"].startswith("sha256:")
    assert text not in json.dumps(rows, ensure_ascii=False)


@pytest.mark.fast
def test_owner_test_a_records_visible_output_size_in_succeeded_event(tmp_path, monkeypatch):
    # Находка 7 первого прогона: время рассуждения растёт с токенами вывода,
    # а доля видимого ответа в них не видна. A пишет размер принятого ответа
    # модели в байтах канонического JSON – не зависит от отступов файла.
    output = {"frames": [{"quality_note": "резкий"}], "gaps": ["ярус"]}
    _, rows = _succeeded_stage(tmp_path, monkeypatch, output)
    succeeded = next(row for row in rows if row["event"] == "extraction_succeeded")
    assert succeeded["details"]["output_bytes"] == len(canonical_json_bytes(output))


@pytest.mark.fast
def test_owner_test_a_writes_no_privacy_warning_for_a_clean_result(tmp_path, monkeypatch):
    _, rows = _succeeded_stage(
        tmp_path, monkeypatch, {"frames": [{"quality_note": "Общий план середины поля"}]}
    )
    assert "extraction_privacy_warning" not in [row["event"] for row in rows]


@pytest.mark.fast
def test_owner_test_authorization_is_bound_to_the_profile_of_its_config(tmp_path, monkeypatch):
    case = _case(tmp_path)
    config_path, hmac_file = _configuration(tmp_path, provider="anthropic", model="claude-opus-5")
    config = owner_test_e2e.load_route_config(config_path)
    _trust(monkeypatch, case.parent)

    prepared = owner_test_e2e.prepare(case.name, OPERATOR, config_path)
    assert prepared["execution_profile"] == config.execution_profile
    signing = owner_test_e2e.load_signing_material(hmac_file)
    request = owner_test_e2e._request(config, owner_test_e2e.StageName.EXTRACTION, case)
    owner_test_e2e._client(signing).approve_owner_test_automated_clearance(
        request, case, actor=OPERATOR
    )
    owner_test_e2e.authorize(
        case.name,
        OPERATOR,
        expected_case_revision=prepared["case_revision"],
        expected_bundle_sha256=prepared["bundle_sha256"],
        config_path=config_path,
    )
    record = json.loads((case / owner_test_e2e.AUTHORIZATION_FILENAME).read_text())
    assert record["execution_profile"] == config.execution_profile
    owner_test_e2e._validate_authorization(
        case, record, signing, execution_profile=config.execution_profile
    )
    with pytest.raises(owner_test_e2e.OwnerTestE2EError, match="context does not match"):
        owner_test_e2e._validate_authorization(
            case,
            record,
            signing,
            execution_profile=_PROVIDER_PROFILES["openai"]["profile"],
        )


_DEPLOY = Path(__file__).parents[1] / "deploy"
_A_EXAMPLE = _DEPLOY / "server-a" / "owner-test.env.example"
_B_EXAMPLES = (
    _DEPLOY / "server-b" / "openai-test.env.example",
    _DEPLOY / "server-b" / "anthropic-test.env.example",
)
# Звенья цепочки по порядку: каждое число должно укладываться в следующее.
_CHAIN = (
    "extraction_timeout",
    "reasoning_timeout",
    "provider_timeout",
    "execution_timeout",
    "response_timeout",
    "job_ttl",
)


def _example_values(path: Path) -> dict[str, str]:
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line and not line.lstrip().startswith("#") and "=" in line:
            name, _, value = line.partition("=")
            values[name] = value
    return values


def _example_chain(b_example: Path) -> dict[str, float]:
    a = _example_values(_A_EXAMPLE)
    b = _example_values(b_example)
    return {
        "extraction_timeout": float(a["AGROPIPE_OWNER_TEST_TIMEOUT_EXTRACTION"]),
        "reasoning_timeout": float(a["AGROPIPE_OWNER_TEST_TIMEOUT_REASONING"]),
        "provider_timeout": float(b["AGROPIPE_B_PROVIDER_TIMEOUT"]),
        "execution_timeout": float(b["AGROPIPE_B_EXECUTION_TIMEOUT"]),
        "response_timeout": float(a["AGROPIPE_OWNER_TEST_RESPONSE_TIMEOUT"]),
        "job_ttl": float(a["AGROPIPE_OWNER_TEST_JOB_TTL"]),
    }


def _overtaken(chain: dict[str, float], link: str) -> dict[str, float]:
    # Поднять одно число так, чтобы оно обогнало ближайшее следующее звено.
    # Таймаут извлечения следующим звеном считает предел B, а не таймаут
    # рассуждения: проходы между собой не упорядочены.
    position = _CHAIN.index(link)
    following = "provider_timeout" if link == "extraction_timeout" else _CHAIN[position + 1]
    return {**chain, link: chain[following] + 1}


@pytest.mark.fast
@pytest.mark.parametrize("b_example", _B_EXAMPLES, ids=lambda path: path.name)
def test_owner_test_timeout_examples_of_both_sides_keep_order(b_example):
    assert owner_test_e2e.timeout_chain_violations(**_example_chain(b_example)) == []


# Первый полный прогон 18.09: рассуждение 32 634 токена за 506,5 с – 64 ток/с
# (С1 – 67, извлечение – 68). Скорость для расчёта берётся ниже замера на
# 16 %, чтобы потолок вывода срабатывал раньше таймаута и на медленном
# вызове: переполнение тогда – output_incomplete с известным числом токенов,
# а не неоднозначный таймаут без usage (TAILS.md, находка 3 и запись 7).
_PLANNING_TOKENS_PER_SECOND = 54


def _ceiling_budget(stage: str) -> tuple[int, float]:
    """(потолок вывода прохода, секунды SDK) по примерам A и профиля Anthropic."""
    a = _example_values(_A_EXAMPLE)
    b = _example_values(_B_EXAMPLES[1])
    ceiling = min(
        int(a[f"AGROPIPE_OWNER_TEST_MAX_OUTPUT_TOKENS_{stage}"]),
        int(b[f"AGROPIPE_B_ANTHROPIC_MAX_OUTPUT_TOKENS_{stage}"]),
    )
    timeout = min(
        float(a[f"AGROPIPE_OWNER_TEST_TIMEOUT_{stage}"]),
        float(b["AGROPIPE_B_PROVIDER_TIMEOUT"]),
    )
    sdk_margin = float(b["AGROPIPE_B_ANTHROPIC_SDK_MARGIN_SECONDS"])
    return ceiling, timeout - sdk_margin


@pytest.mark.fast
@pytest.mark.parametrize("stage", ("EXTRACTION", "REASONING"))
def test_owner_test_anthropic_output_ceiling_fires_before_the_time_limit(stage):
    ceiling, sdk_seconds = _ceiling_budget(stage)
    assert ceiling <= sdk_seconds * _PLANNING_TOKENS_PER_SECOND, (
        f"{stage}: потолок {ceiling} токенов при {_PLANNING_TOKENS_PER_SECOND} ток/с "
        f"требует {ceiling / _PLANNING_TOKENS_PER_SECOND:.0f} с, у SDK {sdk_seconds:g} с"
    )


@pytest.mark.fast
@pytest.mark.parametrize("link", _CHAIN[:-1])
def test_owner_test_timeout_chain_catches_a_link_overtaking_the_next(link):
    chain = _example_chain(_B_EXAMPLES[1])
    assert owner_test_e2e.timeout_chain_violations(**chain) == []
    assert owner_test_e2e.timeout_chain_violations(**_overtaken(chain, link))


def _configuration_with_chain(tmp_path: Path, chain: dict[str, float]) -> Path:
    config_path, _ = _configuration(tmp_path, overrides={
        "AGROPIPE_OWNER_TEST_TIMEOUT_EXTRACTION": f"{chain['extraction_timeout']:g}",
        "AGROPIPE_OWNER_TEST_TIMEOUT_REASONING": f"{chain['reasoning_timeout']:g}",
        "AGROPIPE_OWNER_TEST_RESPONSE_TIMEOUT": f"{chain['response_timeout']:g}",
        "AGROPIPE_OWNER_TEST_JOB_TTL": f"{chain['job_ttl']:g}",
    })
    return config_path


@pytest.mark.fast
@pytest.mark.parametrize("link", _CHAIN[:-1])
def test_owner_test_a_refuses_readiness_when_timeout_chain_is_out_of_order(tmp_path, link):
    chain = _example_chain(_B_EXAMPLES[1])
    broken = _overtaken(chain, link)
    config = owner_test_e2e.load_route_config(_configuration_with_chain(tmp_path, broken))
    readiness = {
        **_ready("gpt-5.6-sol"),
        "routes": {config.route.route_id:config.route.readiness()},
        "provider_timeout_seconds": broken["provider_timeout"],
        "execution_timeout_seconds": broken["execution_timeout"],
    }
    with pytest.raises(owner_test_e2e.OwnerTestE2EError, match="timeout chain"):
        owner_test_e2e._verify_readiness(config, readiness, RELEASE)


@pytest.mark.fast
def test_owner_test_b_readiness_reports_its_timeout_limits():
    limits = BoundaryLimits(
        max_provider_timeout_seconds=600,
        execution_timeout_seconds=615,
        max_concurrent_jobs=1,
        max_pending_jobs=0,
    )
    service = SimpleNamespace(
        state_store=SimpleNamespace(ready=lambda: True),
        provider=SimpleNamespace(provider_name="anthropic"),
    )
    application = BoundaryApplication(service, limits)
    try:
        readiness = application.readiness()
    finally:
        application.close()
    assert readiness["provider_timeout_seconds"] == limits.max_provider_timeout_seconds
    assert readiness["execution_timeout_seconds"] == limits.execution_timeout_seconds


@pytest.mark.fast
def test_owner_test_unit_scopes_key_process_state_and_runtime():
    root = Path(__file__).resolve().parents[1]
    unit = (root / "deploy/server-b/agropipe-server-b-openai-test.service").read_text()
    assert "EnvironmentFile=/etc/agropipe/server-b/openai-eval.env" in unit
    assert ".venv-openai/bin/python" in unit
    assert "StateDirectory=agropipe-server-b-openai-test" in unit
    assert "RuntimeDirectory=agropipe-server-b-openai-test" in unit
    assert "Restart=no" in unit
    assert "AGROPIPE_B_IDLE_SHUTDOWN_SECONDS=120" in unit
    socket_unit = (
        root / "deploy/server-b/agropipe-server-b-openai-test.socket"
    ).read_text()
    assert "ListenStream=10.77.0.2:8444" in socket_unit
    assert "Accept=no" in socket_unit
    installer = (root / "deploy/server-b/install_openai_test_profile.sh").read_text()
    assert "enable --now agropipe-server-b-openai-test.socket" in installer
    assert "is-active --quiet agropipe-server-b-openai-test.service" in installer
    # Транзакция релиза (окружение профиля, SHA, пробный запуск, откат)
    # проверяется исполнением скрипта в tests/test_install_release.py.
    release_installer = (root / "deploy/server-b/install_release.sh").read_text()
    assert 'chmod 0644 "$release/release-manifest.json"' in release_installer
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
