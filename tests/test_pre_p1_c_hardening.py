from __future__ import annotations

import base64
import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image

from intake_case_builder import build_intake_case, solid_jpeg
import audio_safety
import case_state
import intake
from audio_safety import AudioLimits, AudioSafetyError, probe_audio
from dashboard.audit import AuditLog
from llm_execution import MockLLMProvider, build_request
from path_safety import PathContainmentError, open_case_file, safe_case_path
from safe_errors import redact_sensitive_text, sanitize_log_record
from server_boundary.bundle import OutboundBundleStore
from server_boundary.contracts import RemoteJobStatus
from server_boundary.errors import CorrelationError, IntegrityError, PrivacyError, ProtocolError
from server_boundary.privacy import (
    IMAGE_SANITIZER_VERSION,
    assert_json_safe,
    encode_content,
    sanitize_image,
    sanitize_intake,
    verify_sanitized_media,
)
from server_boundary.security import (
    calculate_clearance_hash,
    calculate_job_checksum,
    calculate_job_payload_hash,
    calculate_outbound_bundle_hash,
    canonical_json_bytes,
    sha256_bytes,
    sign_payload,
)
from server_boundary.server_a import ServerAClient
from server_boundary.server_b import ServerBService


A_SECRET = b"a" * 32
B_SECRET = b"b" * 32


def _case(tmp_path: Path, name: str = "private_case") -> Path:
    """Кейс через настоящую сборку приёма (intake_case_builder, AUDIT.md К3 Б)."""
    return build_intake_case(
        tmp_path / "cases",
        name,
        photos=[
            (name_, solid_jpeg((32, 24), (index * 20, 40, 60)))
            for index, name_ in enumerate(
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
                "отправитель: Иван Петров\n"
                "хозяйство: ООО Ромашка\n"
                "поле: Северное\n\n"
                "Материал от Иван Петров на участке Северное организации ООО Ромашка.\n"
            ),
            "voice.txt": "Ивaн Пeтров сообщил о сухих междурядьях.\n",
        },
    )


def _components(tmp_path: Path):
    client = ServerAClient(
        signing_key_id="a-current",
        signing_secret=A_SECRET,
        b_verification_keys={"b-current": B_SECRET},
    )
    service = ServerBService(
        a_verification_keys={"a-current": A_SECRET},
        signing_key_id="b-current",
        signing_secret=B_SECRET,
        temporary_root=tmp_path / "server_b_temp",
        provider=MockLLMProvider(),
    )
    return client, service


def _create_cleared_job(client, request, case_dir, **kwargs):
    clearance = client.approve_privacy_clearance(
        request,
        case_dir,
        actor="hermetic-test-operator",
    )
    return client.create_job(
        request,
        case_dir,
        privacy_clearance_id=clearance.clearance_id,
        **kwargs,
    )


@pytest.mark.privacy
@pytest.mark.parametrize(
    "leak",
    (
        "Иван Петров осмотрел растения",
        "Ивaн Пeтров осмотрел растения",
        "ООО Ромашка",
        "КФХ Иванова",
        "agronom@example.org",
        "agronom @ example.org",
        "agronom (at) example dot org",
        "+7 (912) 345-67-89",
        "8 912 345 67 89",
        "55.7558, 37.6173",
        "-55.7558, +37.6173",
        "5.57558e1, 3.76173e1",
        "https://host/upload?id=client@example.org&token=SECRET",
        "file:///Users/client/private.json",
        r"C:\\Clients\\Rassvet\\case.json",
    ),
)
def test_privacy_text_adversarial_corpus_fails_closed(leak):
    with pytest.raises(PrivacyError):
        assert_json_safe({"level1": {"level2": [{"level3": {"level4": {"note": leak}}}]}})


@pytest.mark.privacy
@pytest.mark.parametrize(
    "benign",
    (
        "NPK 16-16-16, норма 150 кг/га",
        "Влажность 37.6 %, pH 5.5",
        "Температура +18 °C, сумма GDD 1240",
        "Zea mays L., фаза BBCH 83",
        "Осмотр 10.09.2026, междурядья 70 см",
    ),
)
def test_privacy_benign_agronomy_corpus_passes(benign):
    assert_json_safe({"observation": benign})


@pytest.mark.privacy
def test_known_identity_redaction_handles_nfkc_spaces_and_basic_homoglyphs(tmp_path):
    raw = (
        "съёмка: 10.09.2026\n"
        "обращение: 10.09.2026\n"
        "тип: оценка_состояния\n"
        "отправитель: Иван Петров\n\n"
        "Связался Ивaн\u00a0Пeтров.\n"
    ).encode("utf-8")
    sanitized, _ = sanitize_intake(raw, "private_case")
    text = sanitized.decode("utf-8")
    assert "Иван" not in text
    assert "Ивaн" not in text
    assert "[CLIENT]" in text


@pytest.mark.privacy
def test_bundle_clearance_is_durable_exact_and_actor_stays_on_a(tmp_path):
    case_dir = _case(tmp_path)
    client, _ = _components(tmp_path)
    request = build_request("extraction", case_dir)
    preview = client.prepare_privacy_preview(request, case_dir)
    clearance = client.approve_privacy_clearance(
        request, case_dir, actor="operator-nikita", note="frames reviewed"
    )
    job = client.create_job(
        request, case_dir, privacy_clearance_id=clearance.clearance_id
    )
    wire = client.serialize_job(job).decode("utf-8")

    assert preview["bundle_sha256"] == clearance.bundle_sha256
    assert job.outbound_bundle.bundle_sha256 == clearance.bundle_sha256
    assert job.privacy_clearance.media_hashes == tuple(
        item.sha256 for item in job.ordered_media
    )
    assert "operator-nikita" not in wire
    record = OutboundBundleStore(case_dir).load_clearance(clearance.bundle_sha256)
    assert record.actor == "operator-nikita"


@pytest.mark.privacy
def test_client_media_rejects_legacy_boolean_and_requires_named_clearance(tmp_path):
    case_dir = _case(tmp_path)
    (case_dir / "operator_metadata.json").write_text(json.dumps({
        "schema": "agro.operator-metadata/v1.0",
        "classification": "client",
        "classified_at": "2026-09-10T10:00:00+00:00",
        "classified_by": "operator",
    }), encoding="utf-8")
    client, _ = _components(tmp_path)
    request = build_request("extraction", case_dir)
    with pytest.raises(PrivacyError, match="legacy boolean"):
        client.create_job(request, case_dir, media_privacy_approved=True)
    clearance = client.approve_privacy_clearance(request, case_dir, actor="operator")
    job = client.create_job(
        request, case_dir, privacy_clearance_id=clearance.clearance_id
    )
    assert job.privacy_clearance.review_type == "human-reviewed"


@pytest.mark.privacy
def test_owner_test_auto_clearance_requires_isolated_a_key_and_is_accepted_by_b(tmp_path):
    case_dir = _case(tmp_path)
    request = build_request("extraction", case_dir)
    owner_client = ServerAClient(
        signing_key_id="a-owner-test-example",
        signing_secret=A_SECRET,
        b_verification_keys={"b-current": B_SECRET},
    )
    service = ServerBService(
        a_verification_keys={"a-owner-test-example": A_SECRET},
        signing_key_id="b-current",
        signing_secret=B_SECRET,
        temporary_root=tmp_path / "server_b_owner_test_temp",
        provider=MockLLMProvider(),
    )

    clearance = owner_client.approve_owner_test_automated_clearance(
        request,
        case_dir,
        actor="owner-test-automated-privacy-gate",
    )
    job = owner_client.create_job(
        request,
        case_dir,
        privacy_clearance_id=clearance.clearance_id,
    )
    response = service.handle(owner_client.serialize_job(job))

    assert response
    assert clearance.review_type == "owner-test-automated"
    assert service.provider.calls == 1


@pytest.mark.privacy
def test_production_a_key_cannot_create_owner_test_auto_clearance(tmp_path):
    case_dir = _case(tmp_path)
    client, _ = _components(tmp_path)
    request = build_request("extraction", case_dir)

    with pytest.raises(PrivacyError, match="isolated owner-test signing"):
        client.approve_owner_test_automated_clearance(
            request,
            case_dir,
            actor="automated-privacy-gate",
        )


@pytest.mark.privacy
def test_b_rejects_owner_test_auto_clearance_under_non_owner_envelope_key(tmp_path):
    case_dir = _case(tmp_path)
    request = build_request("extraction", case_dir)
    owner_client = ServerAClient(
        signing_key_id="a-owner-test-example",
        signing_secret=A_SECRET,
        b_verification_keys={"b-current": B_SECRET},
    )
    clearance = owner_client.approve_owner_test_automated_clearance(
        request,
        case_dir,
        actor="owner-test-automated-privacy-gate",
    )
    job = owner_client.create_job(
        request,
        case_dir,
        privacy_clearance_id=clearance.clearance_id,
    )
    service = ServerBService(
        a_verification_keys={"a-current": A_SECRET},
        signing_key_id="b-current",
        signing_secret=B_SECRET,
        temporary_root=tmp_path / "server_b_wrong_route_temp",
        provider=MockLLMProvider(),
    )
    serialized = sign_payload(
        job.model_dump(mode="json", by_alias=True),
        direction="a_to_b",
        payload_type="remote_job",
        key_id="a-current",
        secret=A_SECRET,
    )

    with pytest.raises(PrivacyError, match="isolated owner-test HMAC"):
        service.handle(serialized)
    assert service.provider.calls == 0


@pytest.mark.privacy
def test_bundle_mutation_invalidates_clearance_and_prevents_send(tmp_path):
    case_dir = _case(tmp_path)
    client, service = _components(tmp_path)
    request = build_request("extraction", case_dir)
    clearance = client.approve_privacy_clearance(request, case_dir, actor="operator")
    job = client.create_job(request, case_dir, privacy_clearance_id=clearance.clearance_id)
    with (case_dir / "voice.txt").open("a", encoding="utf-8") as stream:
        stream.write("Дополнительный осмотр нижнего яруса.\n")

    with pytest.raises(CorrelationError, match="changed after bundle clearance"):
        client.run_remote(job, case_dir, service)
    revised = build_request("extraction", case_dir)
    with pytest.raises(PrivacyError, match="clearance.*missing"):
        client.create_job(
            revised, case_dir, privacy_clearance_id=clearance.clearance_id
        )
    assert service.provider.calls == 0


@pytest.mark.privacy
def test_b_rejects_clearance_or_bundle_tampering_before_provider(tmp_path):
    case_dir = _case(tmp_path)
    client, service = _components(tmp_path)
    request = build_request("extraction", case_dir)
    job = _create_cleared_job(client, request, case_dir)
    payload = job.model_dump(mode="json", by_alias=True)
    payload["privacy_clearance"]["review_type"] = "automated-only"
    payload["payload_sha256"] = calculate_job_payload_hash(payload)
    payload["request_checksum"] = calculate_job_checksum(payload)
    serialized = sign_payload(
        payload,
        direction="a_to_b",
        payload_type="remote_job",
        key_id="a-current",
        secret=A_SECRET,
    )
    with pytest.raises(ProtocolError):
        service.handle(serialized)
    assert service.provider.calls == 0


@pytest.mark.privacy
def test_b_independently_rejects_coherently_signed_media_with_metadata(tmp_path):
    case_dir = _case(tmp_path)
    client, service = _components(tmp_path)
    request = build_request("extraction", case_dir)
    job = _create_cleared_job(client, request, case_dir)
    payload = job.model_dump(mode="json", by_alias=True)
    unsafe = _jpeg_with_metadata()
    media = payload["ordered_media"][0]
    media.update({
        "content_base64": base64.b64encode(unsafe).decode("ascii"),
        "size_bytes": len(unsafe),
        "sha256": sha256_bytes(unsafe),
        "width": 20,
        "height": 10,
        "decoded_pixels": 200,
        "decoded_memory_bytes": 800,
    })
    manifest = payload["outbound_bundle"]
    manifest["media_hashes"] = [item["sha256"] for item in payload["ordered_media"]]
    manifest["bundle_sha256"] = calculate_outbound_bundle_hash(
        manifest, payload["input_artifacts"], payload["ordered_media"]
    )
    proof = payload["privacy_clearance"]
    proof["bundle_sha256"] = manifest["bundle_sha256"]
    proof["media_hashes"] = manifest["media_hashes"]
    proof["clearance_sha256"] = calculate_clearance_hash(proof)
    payload["payload_sha256"] = calculate_job_payload_hash(payload)
    payload["request_checksum"] = calculate_job_checksum(payload)
    serialized = sign_payload(
        payload,
        direction="a_to_b",
        payload_type="remote_job",
        key_id="a-current",
        secret=A_SECRET,
    )
    with pytest.raises(PrivacyError, match="metadata"):
        service.handle(serialized)
    assert service.provider.calls == 0


def _jpeg_with_metadata() -> bytes:
    output = io.BytesIO()
    image = Image.new("RGB", (20, 10), color="green")
    exif = Image.Exif()
    exif[0x010E] = "client@example.org"
    image.save(
        output,
        "JPEG",
        exif=exif,
        icc_profile=b"arbitrary-client-icc-profile",
        comment=b"signed-url-token",
        xmp=b"<x:xmpmeta>client-xmp-identity</x:xmpmeta>",
    )
    encoded = output.getvalue()
    iptc = b"Photoshop 3.0\x00client-iptc-identity"
    app13 = b"\xff\xed" + (len(iptc) + 2).to_bytes(2, "big") + iptc
    return encoded[:2] + app13 + encoded[2:]


@pytest.mark.privacy
def test_image_reencode_strips_all_ancillary_metadata():
    sanitized = sanitize_image(_jpeg_with_metadata())
    assert b"client" not in sanitized
    assert b"arbitrary" not in sanitized
    assert b"signed-url-token" not in sanitized
    with Image.open(io.BytesIO(sanitized)) as image:
        image.load()
        assert image.format == "JPEG"
        assert len(image.getexif()) == 0
        forbidden = {"exif", "xmp", "icc_profile", "comment", "photoshop"}
        assert not any(
            key.casefold() in forbidden and bool(value)
            for key, value in image.info.items()
        )


@pytest.mark.privacy
def test_image_corruption_pixel_budget_and_hash_mismatch_fail_closed(tmp_path):
    with pytest.raises(PrivacyError):
        sanitize_image(b"truncated-jpeg")
    huge = io.BytesIO()
    Image.new("RGB", (4097, 1), color="black").save(huge, "PNG")
    with pytest.raises(PrivacyError, match="dimensions"):
        sanitize_image(huge.getvalue())

    case_dir = _case(tmp_path)
    client, _ = _components(tmp_path)
    request = build_request("extraction", case_dir)
    media = _create_cleared_job(client, request, case_dir).ordered_media[0]
    changed = media.model_copy(update={"content_base64": encode_content(b"different")})
    with pytest.raises(IntegrityError, match="hash or size"):
        verify_sanitized_media(changed)
    assert media.sanitizer_version == IMAGE_SANITIZER_VERSION


@pytest.mark.fast
def test_audio_probe_enforces_duration_channels_rate_and_source_bytes(tmp_path, monkeypatch):
    source = tmp_path / "voice.ogg"
    source.write_bytes(b"audio")

    def result(duration="12.5", channels=1, sample_rate="16000"):
        return json.dumps({
            "streams": [{"channels": channels, "sample_rate": sample_rate}],
            "format": {"duration": duration},
        }).encode("utf-8"), b""

    monkeypatch.setattr(audio_safety, "_bounded_process", lambda *args, **kwargs: result())
    assert probe_audio(source)["duration_seconds"] == 12.5
    monkeypatch.setattr(
        audio_safety, "_bounded_process", lambda *args, **kwargs: result(duration="601")
    )
    with pytest.raises(AudioSafetyError, match="duration"):
        probe_audio(source)
    with pytest.raises(AudioSafetyError, match="byte size"):
        probe_audio(source, AudioLimits(max_source_bytes=1))


@pytest.mark.fast
def test_audio_subprocess_timeout_is_hard_and_bounded():
    with pytest.raises(AudioSafetyError, match="hard timeout"):
        audio_safety._bounded_process(
            [sys.executable, "-c", "import time; time.sleep(5)"],
            timeout_seconds=0.05,
            max_output_bytes=32,
        )


@pytest.mark.integration
def test_failed_audio_conversion_quarantines_raw_and_cleans_temp(tmp_path, monkeypatch):
    case_dir = tmp_path / "case"
    case_dir.mkdir()
    monkeypatch.setattr(
        intake,
        "_ensure_mp3",
        lambda *args, **kwargs: (_ for _ in ()).throw(AudioSafetyError("timeout")),
    )
    with pytest.raises(AudioSafetyError):
        intake.append_voice_to_case(case_dir, b"private audio", "ogg")
    assert not list(case_dir.glob("_raw_voice*"))
    assert not (case_dir / "voice.mp3").exists()
    assert len(list((case_dir / "_quarantine" / "audio").glob("failed_audio_*.ogg"))) == 1


@pytest.mark.privacy
def test_case_path_rejects_traversal_absolute_and_symlink_escapes(tmp_path):
    case_dir = tmp_path / "case"
    case_dir.mkdir()
    normal = case_dir / "normal.pdf"
    normal.write_bytes(b"ok")
    outside = tmp_path / "outside.pdf"
    outside.write_bytes(b"private")
    (case_dir / "direct.pdf").symlink_to(outside)
    nested = case_dir / "nested"
    nested.symlink_to(tmp_path, target_is_directory=True)

    assert safe_case_path(case_dir, "normal.pdf") == normal
    for candidate in (
        "../outside.pdf",
        "%2e%2e/outside.pdf",
        str(outside),
        "direct.pdf",
        "nested/outside.pdf",
        r"..\\outside.pdf",
    ):
        with pytest.raises(PathContainmentError):
            safe_case_path(case_dir, candidate)


@pytest.mark.privacy
def test_fd_open_blocks_symlink_swap_after_validation(tmp_path):
    case_dir = tmp_path / "case"
    case_dir.mkdir()
    target = case_dir / "photo.jpg"
    target.write_bytes(b"safe")
    outside = tmp_path / "secret"
    outside.write_bytes(b"private")
    safe_case_path(case_dir, "photo.jpg")
    target.unlink()
    target.symlink_to(outside)
    with pytest.raises(PathContainmentError):
        with open_case_file(case_dir, "photo.jpg"):
            pass


@pytest.mark.privacy
def test_error_and_log_redaction_removes_queries_bodies_contacts_and_paths():
    hostile = (
        "POST https://user:pass@host/upload?id=client@example.org&token=SECRET#frag "
        "Bearer abc.def.ghi +7 (912) 345-67-89 /Users/client/private.json"
    )
    safe = redact_sensitive_text(hostile)
    for forbidden in (
        "user:pass", "id=", "SECRET", "frag", "client@example.org",
        "912", "/Users/client", "abc.def.ghi",
    ):
        assert forbidden not in safe
    record = sanitize_log_record({
        "response_body": {"email": "client@example.org"},
        "authorization": "Bearer secret",
        "url": hostile,
        "max_user_id": "900123456",
    })
    serialized = json.dumps(record)
    assert "client@example.org" not in serialized
    assert "Bearer secret" not in serialized
    assert "900123456" not in serialized


@pytest.mark.privacy
def test_durable_audit_and_b_metadata_logs_redact_injected_error_data(tmp_path):
    hostile = (
        "https://host/upload?id=client@example.org&token=SECRET "
        "+7 912 345-67-89 /Users/client/private.json"
    )
    audit = AuditLog(tmp_path / "audit.jsonl")
    audit.append(
        action_id="action_912opaque",
        operator="operator",
        action="test_failure",
        result="failed",
        details={"response_body": hostile, "url": hostile},
    )
    audit_bytes = (tmp_path / "audit.jsonl").read_text(encoding="utf-8")
    for forbidden in (
        "client@example.org", "token=", "SECRET", "/Users/client",
        "+7 912 345-67-89", "345-67-89",
    ):
        assert forbidden not in audit_bytes
    assert "action_912opaque" in audit_bytes

    case_dir = _case(tmp_path / "boundary")
    client, service = _components(tmp_path / "boundary")
    request = build_request("extraction", case_dir)
    job = _create_cleared_job(client, request, case_dir)
    service._log(
        job,
        RemoteJobStatus.REJECTED,
        failure_category=hostile,
        attempt_reference=hostile,
    )
    service._log(
        job,
        RemoteJobStatus.REJECTED,
        failure_category="synthetic_safe_category",
        attempt_reference="batt_abc912def",
    )
    logged = json.dumps(service.logs, ensure_ascii=False)
    for forbidden in (
        "client@example.org", "token=", "SECRET", "/Users/client",
        "+7 912 345-67-89", "345-67-89",
    ):
        assert forbidden not in logged
    assert "batt_abc912def" in logged


@pytest.mark.integration
def test_scanner_reports_missing_bundle_without_repair(tmp_path):
    case_dir = _case(tmp_path)
    client, _ = _components(tmp_path)
    request = build_request("extraction", case_dir)
    job = _create_cleared_job(client, request, case_dir)
    bundle_dir = OutboundBundleStore(case_dir).bundle_dir(
        job.outbound_bundle.bundle_sha256
    )
    shutil.move(bundle_dir / "bundle.json", tmp_path / "preserved_bundle.json")
    issues = case_state.validate_case_state(case_dir)
    assert any(issue.code == "BUNDLE_MISSING" for issue in issues)
    assert not (bundle_dir / "bundle.json").exists()


@pytest.mark.integration
@pytest.mark.parametrize(
    ("mutation", "expected_code"),
    (
        ("policy", "CLEARANCE_POLICY_MISMATCH"),
        ("bundle", "STALE_OR_INVALID_CLEARANCE"),
    ),
)
def test_scanner_reports_stale_clearance_evidence(tmp_path, mutation, expected_code):
    case_dir = _case(tmp_path)
    client, _ = _components(tmp_path)
    request = build_request("extraction", case_dir)
    job = _create_cleared_job(client, request, case_dir)
    path = (
        OutboundBundleStore(case_dir).bundle_dir(job.outbound_bundle.bundle_sha256)
        / "privacy_clearance.json"
    )
    payload = json.loads(path.read_text(encoding="utf-8"))
    if mutation == "policy":
        payload["policy_version"] = "agro.privacy/v9.0"
    else:
        payload["bundle_sha256"] = "sha256:" + "f" * 64
    path.write_text(json.dumps(payload), encoding="utf-8")
    issues = case_state.validate_case_state(case_dir)
    assert any(issue.code == expected_code for issue in issues)


@pytest.mark.fast
def test_server_b_materialization_names_are_not_wire_controlled():
    source = Path(__file__).resolve().parents[1] / "server_boundary" / "server_b.py"
    text = source.read_text(encoding="utf-8")
    assert "artifact.role" in text
    assert "media.slot" in text
    assert "relative_path" not in text
