from __future__ import annotations

import ast
import base64
import concurrent.futures
import io
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from PIL import Image

from intake_case_builder import build_intake_case, solid_jpeg
from llm_execution import MockLLMProvider, MockScenario, build_request
from llm_execution.stages import hydrate_request
from server_boundary.contracts import RemoteJobStatus
from server_boundary.errors import (
    AuthenticationError,
    CorrelationError,
    IntegrityError,
    PrivacyError,
    ProtocolError,
    ReplayRejected,
)
from server_boundary.privacy import decode_content, sanitize_image
from server_boundary.privacy_evidence import AUTO_CLEAR, PRIVACY_REVIEW_REQUIRED, PrivacyEvidenceStore
from server_boundary.security import (
    calculate_job_checksum,
    calculate_job_payload_hash,
    calculate_result_checksum,
    canonical_json_bytes,
    sha256_bytes,
    sign_payload,
    verify_and_open_envelope,
)
from server_boundary.server_a import ServerAClient
import server_boundary.server_a as server_a_module
from server_boundary.server_b import ServerBService
from server_boundary.store import AJobStore
from server_boundary.transport import SerializedInProcessTransport


REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
FIXTURES = REPOSITORY_ROOT / "fixtures"
A_SECRET = b"a" * 32
B_SECRET = b"b" * 32
A_KEY_ID = "a-current"
B_KEY_ID = "b-current"


def _extraction_case(
    tmp_path: Path, name: str = "local_customer_case", photos: list | None = None
) -> Path:
    """Кейс через настоящую сборку приёма (intake_case_builder): граница
    пропускает только кадры, учтённые приёмом (AUDIT.md, К3, задача Б)."""
    return build_intake_case(
        tmp_path / "cases",
        name,
        photos=photos if photos is not None else [
            (filename, solid_jpeg((24, 24), (index * 20, index * 15, index * 10)))
            for index, filename in enumerate(
                ("paper.jpg", "field.jpg", "row.jpg", "split.jpg", "ruler.jpg", "frame.jpg"),
                start=1,
            )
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


def _reasoning_case(tmp_path: Path, name: str = "local_reasoning_case") -> Path:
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


def _components(tmp_path: Path, provider=None):
    client = ServerAClient(
        signing_key_id=A_KEY_ID,
        signing_secret=A_SECRET,
        b_verification_keys={B_KEY_ID: B_SECRET},
    )
    service = ServerBService(
        a_verification_keys={A_KEY_ID: A_SECRET},
        signing_key_id=B_KEY_ID,
        signing_secret=B_SECRET,
        temporary_root=tmp_path / "server_b_temporary",
        provider=provider or MockLLMProvider(),
    )
    return client, service, SerializedInProcessTransport(service)


def _create_cleared_job(client, request, case_dir, **kwargs):
    if request.ordered_media:
        clearance = client.approve_privacy_clearance(
            request,
            case_dir,
            actor="hermetic-test-operator",
        )
        kwargs["privacy_clearance_id"] = clearance.clearance_id
    return client.create_job(request, case_dir, **kwargs)


def test_preview_job_id_matches_one_actual_job_without_dispatch(tmp_path):
    case_dir = _extraction_case(tmp_path)
    client, _, _ = _components(tmp_path)
    request = build_request('extraction', case_dir)
    AJobStore(case_dir).case_operation_identity()
    preview = client.prepare_privacy_preview(request, case_dir)
    clearance = client.approve_privacy_clearance(request, case_dir, actor='test-operator')
    predicted = client.preview_job_id(request, case_dir, preview['bundle_sha256'])
    job = client.create_job(request, case_dir,
                            privacy_clearance_id=clearance.clearance_id)
    assert predicted == job.job_id
    assert AJobStore(case_dir).status(job.job_id) == RemoteJobStatus.CREATED


def test_preview_job_id_uses_canonical_bundle_after_created_at_changes(tmp_path):
    case_dir = _extraction_case(tmp_path)
    client, _, _ = _components(tmp_path)
    AJobStore(case_dir).case_operation_identity()
    first = build_request('extraction', case_dir,
                          created_at=datetime.now(timezone.utc) - timedelta(minutes=1))
    preview = client.prepare_privacy_preview(first, case_dir)
    clearance = client.approve_privacy_clearance(first, case_dir, actor='test-operator')
    bundle_path = (case_dir / 'remote_bundles' /
                   preview['bundle_sha256'].removeprefix('sha256:') / 'bundle.json')
    clearance_path = bundle_path.with_name('privacy_clearance.json')
    historical = (bundle_path.read_bytes(), clearance_path.read_bytes())
    second = build_request('extraction', case_dir,
                           created_at=datetime.now(timezone.utc))
    assert second.case_revision == first.case_revision
    predicted = client.preview_job_id(second, case_dir, preview['bundle_sha256'])
    assert (bundle_path.read_bytes(), clearance_path.read_bytes()) == historical
    job = client.create_job(second, case_dir,
                            privacy_clearance_id=clearance.clearance_id)
    assert predicted == job.job_id


def test_preview_job_id_rejects_changed_material_and_wrong_sha(tmp_path):
    case_dir = _extraction_case(tmp_path)
    client, _, _ = _components(tmp_path)
    AJobStore(case_dir).case_operation_identity()
    first = build_request('extraction', case_dir)
    preview = client.prepare_privacy_preview(first, case_dir)
    client.approve_privacy_clearance(first, case_dir, actor='test-operator')
    with pytest.raises(CorrelationError, match='prepared privacy bundle'):
        client.preview_job_id(first, case_dir, 'sha256:' + '0' * 64)
    with (case_dir / 'intake.md').open('a', encoding='utf-8') as stream:
        stream.write('дополнительное наблюдение: пожелтение листьев\n')
    changed = build_request('extraction', case_dir)
    with pytest.raises(CorrelationError, match='prepared privacy bundle'):
        client.preview_job_id(changed, case_dir, preview['bundle_sha256'])


def test_preview_job_id_rejects_changed_clearance_and_wrong_case(tmp_path):
    case_dir = _extraction_case(tmp_path)
    client, _, _ = _components(tmp_path)
    AJobStore(case_dir).case_operation_identity()
    request = build_request('extraction', case_dir)
    preview = client.prepare_privacy_preview(request, case_dir)
    client.approve_privacy_clearance(request, case_dir, actor='test-operator')
    with pytest.raises(CorrelationError, match='request differs from case'):
        client.preview_job_id(request.model_copy(update={'case_id': 'another_case'}),
                              case_dir, preview['bundle_sha256'])
    clearance_path = (case_dir / 'remote_bundles' /
                      preview['bundle_sha256'].removeprefix('sha256:') /
                      'privacy_clearance.json')
    altered = json.loads(clearance_path.read_text(encoding='utf-8'))
    altered['text_artifact_hashes'] = ['sha256:' + '0' * 64]
    clearance_path.write_text(json.dumps(altered), encoding='utf-8')
    with pytest.raises(CorrelationError, match='prepared privacy bundle'):
        client.preview_job_id(request, case_dir, preview['bundle_sha256'])


def _job_and_response(tmp_path: Path, stage: str = "extraction"):
    case_dir = _extraction_case(tmp_path) if stage == "extraction" else _reasoning_case(tmp_path)
    client, service, transport = _components(tmp_path)
    request = build_request(stage, case_dir)
    job = _create_cleared_job(client, request, case_dir)
    response = transport.send(client.serialize_job(job))
    return case_dir, client, service, job, response


def _open_result(serialized: bytes) -> dict:
    return verify_and_open_envelope(
        serialized,
        expected_direction="b_to_a",
        expected_payload_type="remote_result",
        keyring={B_KEY_ID: B_SECRET},
    )


def _sign_job(payload: dict) -> bytes:
    payload["payload_sha256"] = calculate_job_payload_hash(payload)
    payload["request_checksum"] = calculate_job_checksum(payload)
    return sign_payload(
        payload,
        direction="a_to_b",
        payload_type="remote_job",
        key_id=A_KEY_ID,
        secret=A_SECRET,
    )


def _sign_result(payload: dict) -> bytes:
    payload["result_checksum"] = calculate_result_checksum(payload)
    return sign_payload(
        payload,
        direction="b_to_a",
        payload_type="remote_result",
        key_id=B_KEY_ID,
        secret=B_SECRET,
    )


@pytest.mark.integration
@pytest.mark.parametrize("stage", ["extraction", "reasoning"])
def test_two_boundary_mock_e2e_publishes_authoritative_artifact(stage, tmp_path):
    case_dir = _extraction_case(tmp_path) if stage == "extraction" else _reasoning_case(tmp_path)
    client, service, transport = _components(tmp_path)
    request = build_request(stage, case_dir)
    job = _create_cleared_job(client, request, case_dir)

    target = client.run_remote(job, case_dir, transport)

    assert isinstance(transport.last_request, bytes)
    assert isinstance(transport.last_response, bytes)
    assert target == case_dir / f"{stage}.json"
    assert target.is_file()
    assert json.loads(target.read_text(encoding="utf-8"))["schema"] == (
        "agro.extraction/v2.0" if stage == "extraction" else "agro.reasoning/v2.0"
    )
    assert service.provider.calls == 1
    assert list(service.temporary_root.iterdir()) == []
    assert AJobStore(case_dir).status(job.job_id) == RemoteJobStatus.SUCCEEDED


@pytest.mark.integration
def test_failed_extraction_retains_diagnostics_but_not_raw_b_content(tmp_path):
    case_dir = _extraction_case(tmp_path)
    provider = MockLLMProvider(MockScenario.INVALID_SCHEMA)
    client, service, transport = _components(tmp_path, provider)
    request = build_request("extraction", case_dir)
    job = _create_cleared_job(client, request, case_dir)

    result = _open_result(transport.send(client.serialize_job(job)))

    assert result["status"] == "failed"
    assert result["job_id"] == job.job_id
    assert result["error_category"] == "structural_validation"
    assert result["validation"]["structural"] == "failed"
    assert result["validation"]["errors"] == ["schema: unsupported_version"]
    assert result["validated_structured_output"] is None
    assert provider.calls == 1
    assert list(service.temporary_root.iterdir()) == []


@pytest.mark.privacy
def test_wire_has_opaque_identity_and_no_local_metadata(tmp_path):
    case_dir = _extraction_case(tmp_path, "client_case_secret_name")
    (case_dir / "intake.md").write_text(
        "съёмка: 10.09.2026\n"
        "обращение: 10.09.2026\n"
        "тип: оценка_состояния\n"
        "хозяйство: ООО Рассвет\n"
        "поле: Северное\n"
        "регион: Оренбургская область, Бугуруслан\n\n"
        "Материал ООО Рассвет из Бугуруслан.\n",
        encoding="utf-8",
    )
    (case_dir / "voice.txt").write_text("Осмотрено поле Северное.\n", encoding="utf-8")
    client, _, _ = _components(tmp_path)
    request = build_request("extraction", case_dir)
    job = _create_cleared_job(client, request, case_dir)
    wire = client.serialize_job(job).decode("utf-8")
    decoded_text = "\n".join(
        decode_content(item.content_base64).decode("utf-8")
        for item in job.input_artifacts
    )

    assert job.job_id.startswith("job_")
    assert job.correlation_id.startswith("corr_")
    for forbidden in (
        case_dir.name,
        request.request_id,
        request.prompt_path,
        str(case_dir),
        "ООО Рассвет",
        "Северное",
        "Бугуруслан",
    ):
        assert forbidden not in wire + decoded_text
    assert "Оренбургская область" in decoded_text
    assert AJobStore(case_dir).raw_mapping_contains(job.job_id, case_dir.name)


def _jpeg_with_exif() -> bytes:
    image = Image.new("RGB", (24, 24), color="red")
    exif = Image.Exif()
    exif[0x9003] = "2026:09:10 10:00:00"
    exif[0x010E] = "GPS: 55.751, 37.617"
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", exif=exif)
    return buffer.getvalue()


@pytest.mark.privacy
def test_image_is_reencoded_and_exif_is_removed_before_job_creation(tmp_path):
    """Функциональная вычистка: санитайзер границы перекодирует JPEG и
    снимает EXIF; кадр с EXIF, пришедший через приём, уходит в задание без
    метаданных."""
    exif_bytes = _jpeg_with_exif()
    with Image.open(io.BytesIO(exif_bytes)) as source:
        assert len(source.getexif()) > 0
    sanitized_bytes = sanitize_image(exif_bytes)
    with Image.open(io.BytesIO(sanitized_bytes)) as sanitized:
        assert sanitized.format == "JPEG"
        assert len(sanitized.getexif()) == 0

    case_dir = _extraction_case(tmp_path, photos=[("paper.jpg", exif_bytes)])
    client, _, _ = _components(tmp_path)
    request = build_request("extraction", case_dir)
    job = _create_cleared_job(client, request, case_dir)
    content = decode_content(job.ordered_media[0].content_base64)

    with Image.open(io.BytesIO(content)) as sanitized:
        assert sanitized.format == "JPEG"
        assert len(sanitized.getexif()) == 0
    assert job.ordered_media[0].sanitizer_version == "pillow-jpeg-reencode-v2"
    assert job.ordered_media[0].sha256 == sha256_bytes(content)


@pytest.mark.privacy
def test_frame_substituted_after_intake_rejects_whole_bundle(tmp_path):
    """Кадр, подменённый после сборки кейса (здесь – с EXIF), не учтён
    приёмом: граница отвергает весь пакет, задание не создаётся."""
    case_dir = _extraction_case(tmp_path)
    (case_dir / "photos" / "paper.jpg").write_bytes(_jpeg_with_exif())
    client, _, _ = _components(tmp_path)
    request = build_request("extraction", case_dir)
    with pytest.raises(PrivacyError):
        _create_cleared_job(client, request, case_dir)
    assert not (case_dir / "remote_jobs").exists()
    reasons = {code for row in PrivacyEvidenceStore(case_dir).list() for code in row["reason_codes"]}
    assert "outbound_media_not_admissible" in reasons


@pytest.mark.integration
def test_duplicate_job_returns_same_result_without_second_execution(tmp_path):
    case_dir = _extraction_case(tmp_path)
    provider = MockLLMProvider()
    client, service, _ = _components(tmp_path, provider)
    request = build_request("extraction", case_dir)
    job = _create_cleared_job(client, request, case_dir)
    serialized = client.serialize_job(job)

    first = service.handle(serialized)
    second = service.handle(serialized)

    assert first == second
    assert provider.calls == 1
    assert service.logs[-1]["failure_category"] == "duplicate_delivery"


@pytest.mark.integration
def test_reused_idempotency_key_with_different_request_is_rejected(tmp_path):
    case_dir = _extraction_case(tmp_path)
    client, service, _ = _components(tmp_path)
    request = build_request("extraction", case_dir)
    job = _create_cleared_job(client, request, case_dir)
    service.handle(client.serialize_job(job))
    payload = job.model_dump(mode="json", by_alias=True)
    payload["job_id"] = "job_" + "e" * 32
    payload["correlation_id"] = "corr_" + "e" * 32

    with pytest.raises(IntegrityError, match="idempotency key"):
        service.handle(_sign_job(payload))
    assert service.provider.calls == 1


@pytest.mark.integration
def test_duplicate_result_is_accepted_once_and_not_republished(tmp_path):
    case_dir, client, _, job, response = _job_and_response(tmp_path)

    first = client.accept_result(response, case_dir)
    before = first.read_bytes()
    restarted_client = ServerAClient(
        signing_key_id=A_KEY_ID,
        signing_secret=A_SECRET,
        b_verification_keys={B_KEY_ID: B_SECRET},
    )
    second = restarted_client.accept_result(response, case_dir)

    assert first == second
    assert second.read_bytes() == before
    succeeded = [
        event for event in AJobStore(case_dir).events(job.job_id)
        if event.status == RemoteJobStatus.SUCCEEDED
    ]
    assert len(succeeded) == 1


def _interrupt_after_accepted_result(tmp_path, monkeypatch):
    case_dir, client, _, job, response = _job_and_response(tmp_path)
    original = AJobStore.publish_output

    def fail_publish(self, job_id, filename, value):
        raise OSError("injected crash after durable acceptance")

    monkeypatch.setattr(AJobStore, "publish_output", fail_publish)
    with pytest.raises(OSError, match="injected crash"):
        client.accept_result(response, case_dir)
    monkeypatch.setattr(AJobStore, "publish_output", original)
    accepted = AJobStore(case_dir).accepted_result(job.job_id)
    assert accepted is not None
    assert not (case_dir / "extraction.json").exists()
    return case_dir, client, job, response, accepted


@pytest.mark.integration
def test_accepted_result_without_target_recovers_after_restart(tmp_path, monkeypatch):
    case_dir, client, _, response, accepted = _interrupt_after_accepted_result(
        tmp_path, monkeypatch
    )

    target = client.accept_result(response, case_dir)

    assert target == case_dir / "extraction.json"
    assert sha256_bytes(canonical_json_bytes(json.loads(target.read_text()))) == accepted.output_sha256


@pytest.mark.integration
def test_accepted_result_with_exact_existing_target_is_idempotent(tmp_path, monkeypatch):
    case_dir, client, job, response, accepted = _interrupt_after_accepted_result(
        tmp_path, monkeypatch
    )
    (case_dir / "extraction.json").write_bytes(
        canonical_json_bytes(accepted.validated_structured_output)
    )

    target = client.accept_result(response, case_dir)

    assert target == case_dir / "extraction.json"
    assert not (
        AJobStore(case_dir).job_dir(job.job_id) / "publication_conflict"
    ).exists()


@pytest.mark.integration
@pytest.mark.parametrize("foreign", [{"schema": "invalid"}, "not-json"])
def test_accepted_result_conflicting_or_malformed_target_is_quarantined(
    tmp_path, monkeypatch, foreign
):
    case_dir, client, job, response, _ = _interrupt_after_accepted_result(
        tmp_path, monkeypatch
    )
    target = case_dir / "extraction.json"
    if isinstance(foreign, dict):
        target.write_bytes(canonical_json_bytes(foreign))
    else:
        target.write_text(foreign, encoding="utf-8")
    original = target.read_bytes()

    with pytest.raises(CorrelationError, match="conflicts"):
        client.accept_result(response, case_dir)

    assert target.read_bytes() == original
    conflict = AJobStore(case_dir).job_dir(job.job_id) / "publication_conflict"
    assert (conflict / "existing_target.bin").read_bytes() == original
    assert (conflict / "record.json").is_file()


@pytest.mark.integration
def test_accepted_result_recovery_rejects_stale_case_revision(tmp_path, monkeypatch):
    case_dir, client, _, response, _ = _interrupt_after_accepted_result(
        tmp_path, monkeypatch
    )
    (case_dir / "intake.md").write_text("changed after acceptance\n", encoding="utf-8")

    with pytest.raises(CorrelationError, match="revision changed"):
        client.accept_result(response, case_dir)

    assert not (case_dir / "extraction.json").exists()


@pytest.mark.integration
def test_concurrent_writer_between_accept_and_publish_fails_closed(tmp_path, monkeypatch):
    case_dir, client, _, job, response = _job_and_response(tmp_path)
    original = AJobStore.publish_output
    foreign = b'{"schema":"foreign"}\n'

    def race_publish(self, job_id, filename, value):
        (self.case_dir / filename).write_bytes(foreign)
        raise ProtocolError("authoritative artifact already exists")

    monkeypatch.setattr(AJobStore, "publish_output", race_publish)
    with pytest.raises(CorrelationError, match="conflicts"):
        client.accept_result(response, case_dir)
    monkeypatch.setattr(AJobStore, "publish_output", original)

    assert (case_dir / "extraction.json").read_bytes() == foreign
    conflict = AJobStore(case_dir).job_dir(job.job_id) / "publication_conflict"
    assert (conflict / "existing_target.bin").read_bytes() == foreign


@pytest.mark.integration
def test_same_nonce_with_modified_job_is_replay_rejected(tmp_path):
    case_dir = _extraction_case(tmp_path, "nonce_conflict")
    client, service, _ = _components(tmp_path)
    request = build_request("extraction", case_dir)
    job = _create_cleared_job(client, request, case_dir)
    nonce = "nonce_" + "1" * 32
    original = sign_payload(
        job.model_dump(mode="json", by_alias=True),
        direction="a_to_b",
        payload_type="remote_job",
        key_id=A_KEY_ID,
        secret=A_SECRET,
        nonce=nonce,
    )
    service.handle(original)
    modified = job.model_dump(mode="json", by_alias=True)
    modified["generation"]["temperature"] = 0.5
    modified["payload_sha256"] = calculate_job_payload_hash(modified)
    modified["request_checksum"] = calculate_job_checksum(modified)
    conflicting = sign_payload(
        modified,
        direction="a_to_b",
        payload_type="remote_job",
        key_id=A_KEY_ID,
        secret=A_SECRET,
        nonce=nonce,
    )
    with pytest.raises(ReplayRejected, match="REPLAY_REJECTED"):
        service.handle(conflicting)
    assert service.provider.calls == 1


@pytest.mark.integration
def test_tampered_job_is_rejected_before_execution(tmp_path):
    case_dir = _extraction_case(tmp_path)
    provider = MockLLMProvider()
    client, service, _ = _components(tmp_path, provider)
    request = build_request("extraction", case_dir)
    job = _create_cleared_job(client, request, case_dir)
    envelope = json.loads(client.serialize_job(job))
    envelope["payload"]["prompt_id"] = "changed"

    with pytest.raises(AuthenticationError):
        service.handle(canonical_json_bytes(envelope))
    assert provider.calls == 0


@pytest.mark.integration
def test_tampered_result_is_rejected_without_publication(tmp_path):
    case_dir, client, _, _, response = _job_and_response(tmp_path)
    envelope = json.loads(response)
    envelope["payload"]["output_schema_id"] = "agro.unknown/v9"

    with pytest.raises(AuthenticationError):
        client.accept_result(canonical_json_bytes(envelope), case_dir)
    assert not (case_dir / "extraction.json").exists()


@pytest.mark.integration
def test_wrong_machine_auth_is_rejected(tmp_path):
    case_dir = _extraction_case(tmp_path)
    client, service, _ = _components(tmp_path)
    request = build_request("extraction", case_dir)
    job = _create_cleared_job(client, request, case_dir)
    wrong = sign_payload(
        job.model_dump(mode="json", by_alias=True),
        direction="a_to_b",
        payload_type="remote_job",
        key_id=A_KEY_ID,
        secret=b"x" * 32,
    )

    with pytest.raises(AuthenticationError):
        service.handle(wrong)


@pytest.mark.integration
def test_wrong_result_auth_is_rejected(tmp_path):
    case_dir, client, _, _, response = _job_and_response(tmp_path)
    payload = _open_result(response)
    wrong = sign_payload(
        payload,
        direction="b_to_a",
        payload_type="remote_result",
        key_id=B_KEY_ID,
        secret=b"x" * 32,
    )

    with pytest.raises(AuthenticationError):
        client.accept_result(wrong, case_dir)
    assert not (case_dir / "extraction.json").exists()


@pytest.mark.integration
@pytest.mark.parametrize("target", ["job", "result"])
def test_valid_signature_does_not_bypass_inner_checksum(target, tmp_path):
    case_dir, client, service, job, response = _job_and_response(tmp_path)
    if target == "job":
        payload = job.model_dump(mode="json", by_alias=True)
        payload["request_checksum"] = "sha256:" + "f" * 64
        serialized = sign_payload(
            payload,
            direction="a_to_b",
            payload_type="remote_job",
            key_id=A_KEY_ID,
            secret=A_SECRET,
        )
        with pytest.raises(IntegrityError, match="job checksum"):
            service.handle(serialized)
    else:
        payload = _open_result(response)
        payload["result_checksum"] = "sha256:" + "f" * 64
        serialized = sign_payload(
            payload,
            direction="b_to_a",
            payload_type="remote_result",
            key_id=B_KEY_ID,
            secret=B_SECRET,
        )
        with pytest.raises(IntegrityError, match="result checksum"):
            client.accept_result(serialized, case_dir)


@pytest.mark.integration
def test_stale_local_revision_rejects_result(tmp_path):
    case_dir, client, _, _, response = _job_and_response(tmp_path)
    with (case_dir / "intake.md").open("a", encoding="utf-8") as stream:
        stream.write("фаза: изменена после отправки\n")

    with pytest.raises(CorrelationError, match="revision changed"):
        client.accept_result(response, case_dir)
    assert not (case_dir / "extraction.json").exists()


@pytest.mark.integration
@pytest.mark.parametrize("field", ["job_id", "request_checksum"])
def test_wrong_job_or_request_identity_is_rejected(field, tmp_path):
    case_dir, client, _, _, response = _job_and_response(tmp_path)
    payload = _open_result(response)
    payload[field] = (
        "job_" + "f" * 32 if field == "job_id" else "sha256:" + "f" * 64
    )
    forged = _sign_result(payload)

    with pytest.raises(CorrelationError):
        client.accept_result(forged, case_dir)
    assert not (case_dir / "extraction.json").exists()


@pytest.mark.integration
def test_unknown_output_schema_is_rejected(tmp_path):
    case_dir, client, _, _, response = _job_and_response(tmp_path)
    payload = _open_result(response)
    payload["output_schema_id"] = "agro.unknown/v9"

    with pytest.raises(CorrelationError, match="unexpected output schema"):
        client.accept_result(_sign_result(payload), case_dir)


@pytest.mark.integration
def test_unknown_requested_schema_is_rejected_by_b(tmp_path):
    case_dir = _extraction_case(tmp_path)
    client, service, _ = _components(tmp_path)
    request = build_request("extraction", case_dir)
    job = _create_cleared_job(client, request, case_dir)
    payload = job.model_dump(mode="json", by_alias=True)
    payload["expected_output_schema"] = "agro.unknown/v9"

    with pytest.raises(ProtocolError, match="unsupported output schema"):
        service.handle(_sign_job(payload))
    assert service.provider.calls == 0


@pytest.mark.integration
def test_prompt_revision_mismatch_is_rejected_by_b(tmp_path):
    case_dir = _extraction_case(tmp_path)
    client, service, _ = _components(tmp_path)
    request = build_request("extraction", case_dir)
    job = _create_cleared_job(client, request, case_dir)
    payload = job.model_dump(mode="json", by_alias=True)
    payload["prompt_hash"] = "sha256:" + "e" * 64

    with pytest.raises(ProtocolError, match="exact declared prompt revision"):
        service.handle(_sign_job(payload))
    assert service.provider.calls == 0


@pytest.mark.integration
@pytest.mark.parametrize("target", ["job", "result"])
def test_unsupported_protocol_version_is_rejected(target, tmp_path):
    case_dir, client, service, job, response = _job_and_response(tmp_path)
    if target == "job":
        payload = job.model_dump(mode="json", by_alias=True)
        payload["protocol_version"] = "9.0"
        serialized = _sign_job(payload)
        with pytest.raises(ProtocolError):
            service.handle(serialized)
    else:
        payload = _open_result(response)
        payload["protocol_version"] = "9.0"
        serialized = _sign_result(payload)
        with pytest.raises(ProtocolError):
            client.accept_result(serialized, case_dir)


@pytest.mark.privacy
def test_validly_signed_media_with_exif_is_rejected_by_b(tmp_path):
    case_dir = _extraction_case(tmp_path)
    client, service, _ = _components(tmp_path)
    request = build_request("extraction", case_dir)
    job = _create_cleared_job(client, request, case_dir)
    payload = job.model_dump(mode="json", by_alias=True)
    image = Image.new("RGB", (8, 8), color="blue")
    exif = Image.Exif()
    exif[0x9003] = "2026:09:10 10:00:00"
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", exif=exif)
    bad_bytes = buffer.getvalue()
    media = payload["ordered_media"][0]
    media["content_base64"] = base64.b64encode(bad_bytes).decode("ascii")
    media["size_bytes"] = len(bad_bytes)
    media["sha256"] = sha256_bytes(bad_bytes)

    with pytest.raises(ProtocolError, match="malformed remote job"):
        service.handle(_sign_job(payload))
    assert service.provider.calls == 0


@pytest.mark.privacy
def test_b_rechecks_signed_text_for_private_metadata(tmp_path):
    case_dir = _extraction_case(tmp_path)
    client, service, _ = _components(tmp_path)
    request = build_request("extraction", case_dir)
    job = _create_cleared_job(client, request, case_dir)
    payload = job.model_dump(mode="json", by_alias=True)
    bad_bytes = b"max_user_id: 900123\n"
    artifact = payload["input_artifacts"][0]
    artifact["content_base64"] = base64.b64encode(bad_bytes).decode("ascii")
    artifact["size_bytes"] = len(bad_bytes)
    artifact["sha256"] = sha256_bytes(bad_bytes)

    with pytest.raises(ProtocolError, match="malformed remote job"):
        service.handle(_sign_job(payload))
    assert service.provider.calls == 0


@pytest.mark.privacy
def test_a_rejects_private_identity_in_validly_signed_result(tmp_path):
    case_dir, client, _, _, response = _job_and_response(tmp_path)
    payload = _open_result(response)
    output = payload["validated_structured_output"]
    output["field_context"]["farm"] = {
        "value": "ООО Секрет",
        "confidence": 1.0,
        "source": "text",
    }
    payload["output_sha256"] = sha256_bytes(canonical_json_bytes(output))

    with pytest.raises(PrivacyError, match="farm_identity"):
        client.accept_result(_sign_result(payload), case_dir)
    assert not (case_dir / "extraction.json").exists()


@pytest.mark.privacy
@pytest.mark.parametrize(
    "leak",
    (
        "max_user_id: 900123",
        "Напишите agronom@example.org",
        "GPS: 55.751, 37.617",
        "/Users/customer/private/case.json",
        "local_customer_case",
    ),
)
def test_a_privacy_stage_redacts_classifiable_identity_before_job_creation(leak, tmp_path):
    case_dir = _extraction_case(tmp_path)
    (case_dir / "voice.txt").write_text(leak + "\n", encoding="utf-8")
    client, _, _ = _components(tmp_path)
    request = build_request("extraction", case_dir)

    clearance = client.approve_privacy_clearance(
        request,
        case_dir,
        actor="hermetic-test-operator",
    )
    job = client.create_job(
        request,
        case_dir,
        privacy_clearance_id=clearance.clearance_id,
    )
    wire = client.serialize_job(job).decode("utf-8")
    assert leak not in wire
    assert all(
        row["disposition"] == AUTO_CLEAR
        for row in PrivacyEvidenceStore(case_dir).list()
    )


@pytest.mark.privacy
def test_a_privacy_gate_blocks_unresolved_secret_job_creation(tmp_path):
    case_dir = _extraction_case(tmp_path)
    sensitive = "api_key: secret-value"
    (case_dir / "voice.txt").write_text(sensitive + "\n", encoding="utf-8")
    client, _, _ = _components(tmp_path)
    request = build_request("extraction", case_dir)

    with pytest.raises(PrivacyError):
        client.approve_privacy_clearance(
            request,
            case_dir,
            actor="hermetic-test-operator",
        )
    assert not (case_dir / "remote_jobs").exists()
    assert not (case_dir / "remote_bundles").exists()
    records = PrivacyEvidenceStore(case_dir).list()
    assert any(row["disposition"] == PRIVACY_REVIEW_REQUIRED for row in records)
    assert sensitive not in (case_dir / "privacy_timeline.jsonl").read_text(encoding="utf-8")


@pytest.mark.privacy
def test_a_requires_explicit_media_privacy_approval(tmp_path):
    case_dir = _extraction_case(tmp_path)
    client, _, _ = _components(tmp_path)

    with pytest.raises(PrivacyError, match="pre-existing exact privacy clearance"):
        client.create_job(build_request("extraction", case_dir), case_dir)
    assert not (case_dir / "remote_jobs").exists()


@pytest.mark.integration
def test_result_after_cancellation_is_rejected(tmp_path):
    case_dir, client, _, job, response = _job_and_response(tmp_path)
    client.cancel_job(case_dir, job.job_id)

    with pytest.raises(CorrelationError, match="terminal state cancelled"):
        client.accept_result(response, case_dir)


@pytest.mark.integration
def test_result_after_expiry_is_rejected(tmp_path):
    moment = datetime.now(timezone.utc)
    case_dir = _extraction_case(tmp_path)
    client, service, _ = _components(tmp_path)
    request = build_request("extraction", case_dir)
    job = _create_cleared_job(
        client,
        request,
        case_dir,
        now=moment,
        ttl_seconds=30,
    )
    response = service.handle(client.serialize_job(job, now=moment), now=moment)

    with pytest.raises(CorrelationError, match="local job expiry"):
        client.accept_result(response, case_dir, now=moment + timedelta(seconds=31))


@pytest.mark.integration
def test_expired_job_is_rejected_by_b_before_execution(tmp_path):
    moment = datetime.now(timezone.utc)
    case_dir = _extraction_case(tmp_path)
    client, service, _ = _components(tmp_path)
    request = build_request("extraction", case_dir)
    job = _create_cleared_job(
        client,
        request,
        case_dir,
        now=moment,
        ttl_seconds=1,
    )
    serialized = client.serialize_job(job, now=moment)

    with pytest.raises(ProtocolError, match="expired"):
        service.handle(serialized, now=moment + timedelta(seconds=2))
    assert service.provider.calls == 0


@pytest.mark.privacy
def test_b_logs_contain_metadata_only(tmp_path):
    case_dir = _extraction_case(tmp_path)
    client, service, _ = _components(tmp_path)
    request = build_request("extraction", case_dir)
    job = _create_cleared_job(client, request, case_dir)
    service.handle(client.serialize_job(job))
    logs = json.dumps(service.logs, ensure_ascii=False)

    assert job.job_id in logs
    for forbidden in ("Цель уборки", "культура", "content_base64", case_dir.name):
        assert forbidden not in logs


@pytest.mark.fast
def test_remote_status_contract_is_not_boolean():
    assert {item.value for item in RemoteJobStatus} == {
        "created",
        "sent",
        "accepted_by_b",
        "running",
        "succeeded",
        "failed",
        "expired",
        "rejected",
        "cancelled",
        "unknown_ambiguous",
    }


@pytest.mark.fast
def test_server_a_dependency_boundary_has_no_provider_or_network_runtime():
    a_files = (
        "server_boundary/__init__.py",
        "server_boundary/bundle.py",
        "server_boundary/contracts.py",
        "server_boundary/errors.py",
        "server_boundary/privacy.py",
        "server_boundary/replay.py",
        "server_boundary/security.py",
        "server_boundary/server_a.py",
        "server_boundary/store.py",
        "server_boundary/transport.py",
    )
    forbidden_imports = {"openai", "anthropic", "httpx", "requests", "urllib", "socket"}
    for relative in a_files:
        source = (REPOSITORY_ROOT / relative).read_text(encoding="utf-8")
        tree = ast.parse(source)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".", 1)[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".", 1)[0])
        assert not imported.intersection(forbidden_imports), relative
        assert "api.openai.com" not in source
        assert "api.anthropic.com" not in source
        assert "OPENAI_API_KEY" not in source
        assert "ANTHROPIC_API_KEY" not in source

    runtime_requirements = (REPOSITORY_ROOT / "requirements.txt").read_text(encoding="utf-8")
    package_names = {
        line.split("=", 1)[0].strip().casefold()
        for line in runtime_requirements.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }
    assert "openai" not in package_names
    assert "anthropic" not in package_names


@pytest.mark.integration
def test_logical_duplicate_create_job_returns_one_durable_job(tmp_path):
    case_dir = _extraction_case(tmp_path, "logical_duplicate")
    client, _, _ = _components(tmp_path)
    first_request = build_request("extraction", case_dir)
    second_request = build_request("extraction", case_dir)
    assert first_request.request_id != second_request.request_id
    assert first_request.idempotency_key == second_request.idempotency_key

    first = _create_cleared_job(client, first_request, case_dir)
    second = _create_cleared_job(client, second_request, case_dir)
    assert second == first
    jobs = [
        path
        for path in AJobStore(case_dir).root.iterdir()
        if path.is_dir() and path.name.startswith("job_")
    ]
    assert len(jobs) == 1
    assert AJobStore(case_dir).load_request(first.job_id).request_id == first_request.request_id


@pytest.mark.integration
def test_logical_job_changes_for_revision_prompt_and_sanitized_payload(
    tmp_path, monkeypatch
):
    case_dir = _extraction_case(tmp_path, "logical_revisions")
    client, _, _ = _components(tmp_path)
    first_request = build_request("extraction", case_dir)
    first = _create_cleared_job(client, first_request, case_dir)

    with (case_dir / "intake.md").open("a", encoding="utf-8") as stream:
        stream.write("комментарий: междурядья сухие\n")
    revised_request = build_request("extraction", case_dir)
    revised = _create_cleared_job(client, revised_request, case_dir)
    assert revised.job_id != first.job_id
    assert revised.idempotency_key != first.idempotency_key
    assert revised_request.case_revision != first_request.case_revision

    inputs = hydrate_request(revised_request, case_dir)
    changed_prompt_request = revised_request.model_copy(
        update={"prompt_hash": "sha256:" + "f" * 64}
    )
    monkeypatch.setattr(server_a_module, "assert_request_fresh", lambda *args: None)
    monkeypatch.setattr(server_a_module, "hydrate_request", lambda *args: inputs)
    changed_prompt = _create_cleared_job(
        client,
        changed_prompt_request,
        case_dir,
    )
    assert changed_prompt.job_id != revised.job_id
    assert changed_prompt.idempotency_key != revised.idempotency_key


@pytest.mark.integration
def test_concurrent_logical_create_has_one_job_and_recovers_after_restart(tmp_path):
    case_dir = _extraction_case(tmp_path, "logical_concurrent")
    request = build_request("extraction", case_dir)

    def create(_):
        client = ServerAClient(
            signing_key_id=A_KEY_ID,
            signing_secret=A_SECRET,
            b_verification_keys={B_KEY_ID: B_SECRET},
        )
        return _create_cleared_job(client, request, case_dir)

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        jobs = list(pool.map(create, (1, 2)))
    assert jobs[0] == jobs[1]
    restarted = ServerAClient(
        signing_key_id=A_KEY_ID,
        signing_secret=A_SECRET,
        b_verification_keys={B_KEY_ID: B_SECRET},
    )
    recovered = _create_cleared_job(restarted, request, case_dir)
    assert recovered == jobs[0]
    assert case_dir.name not in recovered.idempotency_key


# ---------------------------------------------------------------- правило person на ответе: A принимает
# Решение владельца 21.09 (AUDIT_fable_2026-09-21.md, §1.4; TAILS.md Ф4). B и
# повторное сканирование A – одна функция, но правка на A ломается отдельно
# (например, входной assert_json_safe вместо assert_result_privacy) – этот
# тест держит именно A.

PERSON_PHRASE = "Сорт Скороспелка Уральская"


class _PersonPhraseProvider:
    provider_name = "mock"

    def __init__(self):
        self.inner = MockLLMProvider()

    @property
    def model_name(self):
        return self.inner.model_name

    def execute(self, request, inputs):
        response = self.inner.execute(request, inputs)
        payload = json.loads(response.output_text)
        payload["frames"][1]["quality_note"] = PERSON_PHRASE
        return response.model_copy(update={"output_text": json.dumps(payload, ensure_ascii=False)})


@pytest.mark.integration
def test_person_rule_in_model_output_is_accepted_by_b_and_a(tmp_path):
    case_dir = _extraction_case(tmp_path, "person_phrase_case")
    client, service, transport = _components(tmp_path, provider=_PersonPhraseProvider())
    request = build_request("extraction", case_dir)
    job = _create_cleared_job(client, request, case_dir)
    response = transport.send(client.serialize_job(job))
    assert _open_result(response)["status"] == "succeeded", "B отверг ответ с person"
    target = client.accept_result(response, case_dir)
    assert target == case_dir / "extraction.json"
    stored = json.loads(target.read_text(encoding="utf-8"))
    assert stored["frames"][1]["quality_note"] == PERSON_PHRASE
