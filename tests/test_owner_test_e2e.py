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
from llm_execution.openai_provider import OpenAIProviderConfig
from server_boundary import b_service
from server_boundary.limits import BoundaryLimits
from server_boundary.manage_keys import generate_pair
from server_boundary.server_a import ServerAClient
from server_boundary.server_b import ServerBService
from server_boundary.transport import SerializedInProcessTransport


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
    cases = tmp_path / "cases"
    case = cases / "2026-09-15_001"
    photos = case / "photos"
    photos.mkdir(parents=True)
    buffer = io.BytesIO()
    Image.new("RGB", (32, 32), color=(20, 80, 40)).save(buffer, "JPEG")
    original_bytes = buffer.getvalue()
    original = media_retention.preserve_original(case, original_bytes, "photo")
    (photos / "field.jpg").write_bytes(original_bytes)
    media_retention.record_working_derivative(
        case,
        kind="photo",
        position=1,
        original=original,
        working_path=photos / "field.jpg",
    )
    (case / "photo_hashes.json").write_text(
        json.dumps([hashlib.sha256(original_bytes).hexdigest()]), encoding="utf-8"
    )
    (case / "voice_hashes.json").write_text("[]", encoding="utf-8")
    (case / "intake.md").write_text(
        f"max_user_id: {owner}\nкультура: кукуруза\nдата съёмки: 2026-09-13\n",
        encoding="utf-8",
    )
    media_invariants = media_retention.validate_media_invariants(
        case, expected_photos=1, expected_voice=0
    )
    (case / "assembly.json").write_text(
        json.dumps({
            "schema": "agro.case-assembly/v1.0",
            "assembly_id": "assembly_" + "1" * 64,
            "case_id": case.name,
            "user_id": str(owner),
            "status": "committed",
            "committed_at": "2026-09-13T12:00:00+00:00",
            "photos": 1,
            "voice": 0,
            "media_invariants": media_invariants,
        }),
        encoding="utf-8",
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
    request = owner_test_e2e._request(owner_test_e2e.StageName.EXTRACTION, case)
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
    assert owner_test_e2e._bind_job(case, record, job, signing) == binding

    tampered = {**record, "case_revision": "sha256:" + "f" * 64}
    with pytest.raises(owner_test_e2e.OwnerTestE2EError, match="hash"):
        owner_test_e2e._validate_authorization(case, tampered, signing)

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
    owner_test_e2e._validate_authorization(case, record, signing)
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
    request = owner_test_e2e._request(owner_test_e2e.StageName.EXTRACTION, case)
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
    case_state.write_publication_manifest(
        case,
        case / "case.json",
        [("zakluchenie_pdf", conclusion), ("list_pdf", decision)],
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
    tmp_path, monkeypatch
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
        max_provider_timeout_seconds=180,
        execution_timeout_seconds=195,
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
            return {
                "status": "ready",
                "provider": "openai",
                "model": "gpt-5.6-sol",
                "reasoning_effort": "medium",
                "execution_profile": owner_test_e2e.PROFILE,
                "release": RELEASE,
                "store": False,
            }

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
    tmp_path, monkeypatch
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
    b_service_instance = ServerBService(
        a_verification_keys={signing.key_id: signing.secret},
        signing_key_id=b_key_id,
        signing_secret=b_secret,
        temporary_root=tmp_path / "server-b",
        provider=provider,
        limits=BoundaryLimits(
            max_provider_timeout_seconds=180,
            execution_timeout_seconds=195,
            max_concurrent_jobs=1,
            max_pending_jobs=0,
        ),
    )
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
            return {
                "status": "ready",
                "provider": "openai",
                "model": "gpt-5.6-sol",
                "reasoning_effort": "medium",
                "execution_profile": owner_test_e2e.PROFILE,
                "release": RELEASE,
                "store": False,
            }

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
    assert "AGROPIPE_B_IDLE_SHUTDOWN_SECONDS=120" in unit
    socket_unit = (
        root / "deploy/server-b/agropipe-server-b-openai-test.socket"
    ).read_text()
    assert "ListenStream=10.77.0.2:8444" in socket_unit
    assert "Accept=no" in socket_unit
    installer = (root / "deploy/server-b/install_openai_test_profile.sh").read_text()
    assert "enable --now agropipe-server-b-openai-test.socket" in installer
    assert "is-active --quiet agropipe-server-b-openai-test.service" in installer
    release_installer = (root / "deploy/server-b/install_release.sh").read_text()
    assert 'chmod 0644 "$release/release-manifest.json"' in release_installer
    assert '"$release/.venv-openai/bin/python" -m pip check' in release_installer
    assert "set_expected_release /etc/agropipe/server-b/server-b.env" in release_installer
    assert "set_expected_release /etc/agropipe/server-b/openai-test.env" in release_installer
    assert "systemctl start agropipe-server-b-openai-test.service" in release_installer
    assert "systemctl stop agropipe-server-b-openai-test.service" in release_installer
    assert "rollback_activation" in release_installer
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
