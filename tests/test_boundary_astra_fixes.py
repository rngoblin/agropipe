from __future__ import annotations

import base64
import copy
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import case_state
from intake_case_builder import build_intake_case, solid_jpeg
from llm_execution import MockLLMProvider, build_request
from llm_execution.contracts import ExecutionDisposition
from llm_execution.providers import ProviderInputs, ProviderResponse, ProviderStatus
from server_boundary.contracts import AJobMappingV1, RemoteJobStatus
from server_boundary.durable_store import BJobState, SQLiteBJobStore
from server_boundary.errors import (
    CorrelationError,
    PrivacyError,
    ProtocolError,
    RemoteJobPending,
)
from server_boundary.privacy import assert_json_safe, verify_remote_job_privacy
from server_boundary.security import (
    calculate_clearance_hash,
    calculate_job_checksum,
    calculate_job_payload_hash,
    calculate_outbound_bundle_hash,
    calculate_result_checksum,
    canonical_json_bytes,
    sha256_bytes,
    sign_payload,
    verify_and_open_envelope,
)
from server_boundary.server_a import ServerAClient
from server_boundary.server_b import ServerBService
from server_boundary.store import AJobStore
from server_boundary.transport import SerializedInProcessTransport


ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"
A_SECRET = b"a" * 32
B_SECRET = b"b" * 32
A_KEY_ID = "a-current"
B_KEY_ID = "b-current"


def _client() -> ServerAClient:
    return ServerAClient(
        signing_key_id=A_KEY_ID,
        signing_secret=A_SECRET,
        b_verification_keys={B_KEY_ID: B_SECRET},
    )


def _case(tmp_path: Path, *, numeric: bool = False) -> Path:
    """Кейс через настоящую сборку приёма (intake_case_builder, AUDIT.md К3 Б)."""
    names = (
        tuple(f"{index:03d}.jpg" for index in range(1, 7))
        if numeric
        else ("paper.jpg", "field.jpg", "row.jpg", "split.jpg", "ruler.jpg", "frame.jpg")
    )
    return build_intake_case(
        tmp_path / "cases",
        "synthetic_normal_ingress",
        photos=[
            (name, solid_jpeg((24, 24), (index * 20, index * 15, index * 10)))
            for index, name in enumerate(names, start=1)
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


def _reasoning_case(tmp_path: Path) -> Path:
    return build_intake_case(
        tmp_path / "cases",
        "synthetic_reasoning",
        files={
            target: (FIXTURES / source).read_bytes()
            for source, target in (
                ("extraction_kukuruza_zerno.json", "extraction.json"),
                ("r09/score_kukuruza_zerno.json", "score.json"),
                ("cropcalc_kukuruza_zerno.json", "cropcalc.json"),
            )
        },
    )


def _cleared_job(client: ServerAClient, case_dir: Path, stage: str = "extraction", **kwargs):
    request = build_request(stage, case_dir, created_at=kwargs.get("now"))
    clearance = None
    if request.ordered_media:
        clearance = client.approve_privacy_clearance(
            request, case_dir, actor="test-operator", now=kwargs.get("now")
        )
    job = client.create_job(
        request,
        case_dir,
        privacy_clearance_id=clearance.clearance_id if clearance else None,
        **kwargs,
    )
    return request, job


def _service(tmp_path: Path, provider, store=None) -> ServerBService:
    return ServerBService(
        a_verification_keys={A_KEY_ID: A_SECRET},
        signing_key_id=B_KEY_ID,
        signing_secret=B_SECRET,
        temporary_root=tmp_path / "server-b-temp",
        provider=provider,
        state_store=store,
    )


@pytest.mark.privacy
@pytest.mark.parametrize(
    "payload",
    (
        {"note": "field.jpg copied from client_rassvet_field42.jpg"},
        {"note": "client_first.jpg then client_second.png"},
        {"a": {"b": {"c": {"d": {"e": "field.jpg, private_plot.webp"}}}}},
        {"safe": {"client_rassvet_field42.jpg": "observation"}},
        {"note": "https://example.invalid/view?source=client_field42.jpg"},
        {"note": "сlient_поле42.jpg"},
        {"note": "field.jpg then ｃｌｉｅｎｔ_field42.jpg"},
    ),
    ids=(
        "safe-then-unsafe",
        "two-unsafe",
        "five-level-nesting",
        "filename-as-json-key",
        "url-query",
        "mixed-script",
        "nfkc-after-safe",
    ),
)
def test_privacy_scans_every_filename_and_nested_key(payload):
    with pytest.raises(PrivacyError):
        assert_json_safe(payload)


@pytest.mark.privacy
def test_benign_repeated_canonical_media_names_remain_allowed():
    assert_json_safe({
        "note": "field.jpg сопоставлен с media_006.jpg; повторно field.jpg",
        "nested": {"frames": [{"file": "paper.jpg"}]},
    })


@pytest.mark.integration
@pytest.mark.privacy
def test_full_a_bundle_b_privacy_path_and_multimatch_rejection(tmp_path):
    client = _client()
    case_dir = _reasoning_case(tmp_path)
    request, job = _cleared_job(client, case_dir, "reasoning")

    artifacts, media = verify_remote_job_privacy(job)
    assert len(artifacts) >= 3
    assert media == ()

    cropcalc = json.loads((case_dir / "cropcalc.json").read_text(encoding="utf-8"))
    cropcalc["yield"]["note"] = "field.jpg copied from client_rassvet_field42.jpg"
    (case_dir / "cropcalc.json").write_text(
        json.dumps(cropcalc, ensure_ascii=False), encoding="utf-8"
    )
    unsafe = build_request("reasoning", case_dir)
    with pytest.raises(PrivacyError, match="source filename"):
        client.create_job(unsafe, case_dir)


@pytest.mark.integration
@pytest.mark.privacy
@pytest.mark.parametrize(
    "leak",
    (
        "field.jpg copied from client_rassvet_field42.jpg",
        "client_first.jpg then client_second.png",
        {"a": {"b": {"c": {"d": {"private_plot.webp": "observation"}}}}},
        "https://example.invalid/view?source=client_field42.jpg",
        "field.jpg then ｃｌｉｅｎｔ_field42.jpg",
    ),
    ids=("safe-then-unsafe", "two-unsafe", "deep-key", "url-query", "unicode"),
)
def test_b_rechecks_coherently_signed_adversarial_filename_payloads(tmp_path, leak):
    """B must not trust A clearance even when every surrounding hash is coherent."""
    case_dir = _reasoning_case(tmp_path)
    client = _client()
    provider = MockLLMProvider()
    service = _service(tmp_path, provider)
    _, job = _cleared_job(client, case_dir, "reasoning")
    payload = job.model_dump(mode="json", by_alias=True)

    artifact = next(row for row in payload["input_artifacts"] if row["role"] == "cropcalc")
    document = json.loads(base64.b64decode(artifact["content_base64"]))
    document["privacy_adversarial_probe"] = leak
    content = canonical_json_bytes(document)
    artifact.update({
        "content_base64": base64.b64encode(content).decode("ascii"),
        "size_bytes": len(content),
        "sha256": sha256_bytes(content),
    })
    manifest = payload["outbound_bundle"]
    manifest["text_artifact_hashes"] = [
        row["sha256"] for row in payload["input_artifacts"]
    ]
    manifest["bundle_sha256"] = calculate_outbound_bundle_hash(
        manifest, payload["input_artifacts"], payload["ordered_media"]
    )
    proof = payload["privacy_clearance"]
    proof["bundle_sha256"] = manifest["bundle_sha256"]
    proof["text_artifact_hashes"] = manifest["text_artifact_hashes"]
    proof["clearance_sha256"] = calculate_clearance_hash(proof)
    payload["payload_sha256"] = calculate_job_payload_hash(payload)
    payload["request_checksum"] = calculate_job_checksum(payload)
    signed = sign_payload(
        payload,
        direction="a_to_b",
        payload_type="remote_job",
        key_id=A_KEY_ID,
        secret=A_SECRET,
    )

    with pytest.raises(PrivacyError):
        service.handle(signed)
    assert provider.calls == 0


class CanonicalNumericProvider:
    provider_name = "mock"
    model_name = "canonical-numeric-fixture-v1"

    def __init__(self):
        self.calls = 0

    def execute(self, request, inputs: ProviderInputs) -> ProviderResponse:
        self.calls += 1
        payload = json.loads(
            (FIXTURES / "extraction_kukuruza_zerno.json").read_text(encoding="utf-8")
        )
        assert len(payload["frames"]) == len(inputs.ordered_media)
        for frame, media in zip(payload["frames"], inputs.ordered_media, strict=True):
            frame["file"] = Path(media.relative_path).name
        return ProviderResponse(
            status=ProviderStatus.SUCCESS,
            provider=self.provider_name,
            model=self.model_name,
            execution_disposition=ExecutionDisposition.SUCCESS,
            output_text=json.dumps(payload, ensure_ascii=False),
            sanitized_response={"provider_request_id": "req_synthetic_numeric"},
        )


@pytest.mark.integration
def test_numeric_ingress_roundtrip_uses_immutable_a_only_media_mapping(tmp_path):
    case_dir = _case(tmp_path, numeric=True)
    client = _client()
    provider = MockLLMProvider()
    service = _service(tmp_path, provider)
    transport = SerializedInProcessTransport(service)
    request, job = _cleared_job(client, case_dir)

    target = client.run_remote(job, case_dir, transport)

    assert provider.calls == 1
    assert target == case_dir / "extraction.json"
    authoritative = json.loads(target.read_text(encoding="utf-8"))
    assert [row["file"] for row in authoritative["frames"]] == [
        f"{index:03d}.jpg" for index in range(1, 7)
    ]
    store = AJobStore(case_dir)
    mapping = store.load_mapping(job.job_id)
    assert [row.canonical_filename for row in mapping.media_bindings] == [
        f"media_{index:03d}.jpg" for index in range(1, 7)
    ]
    assert mapping.media_binding_sha256
    accepted = store.accepted_result(job.job_id)
    output_binding = store.authoritative_output_binding(job.job_id)
    assert accepted is not None and output_binding is not None
    assert [row["file"] for row in accepted.validated_structured_output["frames"]] == [
        f"media_{index:03d}.jpg" for index in range(1, 7)
    ]
    assert output_binding.canonical_output_sha256 == accepted.output_sha256
    assert output_binding.authoritative_output_sha256 == sha256_bytes(
        canonical_json_bytes(authoritative)
    )
    assert output_binding.authoritative_output_sha256 != accepted.output_sha256
    wire = transport.last_request.decode("utf-8")
    assert "photos/001.jpg" not in wire
    restarted = _client()
    assert restarted.accept_result(transport.last_response, case_dir) == target


@pytest.mark.fast
def test_mapping_contract_rejects_duplicate_local_basenames(tmp_path):
    case_dir = _case(tmp_path, numeric=True)
    client = _client()
    _, job = _cleared_job(client, case_dir)
    payload = AJobStore(case_dir).load_mapping(job.job_id).model_dump(
        mode="json", by_alias=True
    )
    payload["media_bindings"][0]["local_relative_path"] = "photos/a/shared.jpg"
    payload["media_bindings"][1]["local_relative_path"] = "photos/b/shared.jpg"

    with pytest.raises(ValueError, match="basenames must be unique"):
        AJobMappingV1.model_validate(payload)


def _legacy_job_id(case_dir: Path, request, job) -> str:
    identity = AJobStore(case_dir).case_operation_identity()
    logical_material = {
        "stage": request.stage.value,
        "opaque_case_operation_identity": identity,
        "case_revision": request.case_revision,
        "outbound_bundle_sha256": job.outbound_bundle.bundle_sha256,
        "prompt_id": request.prompt_id,
        "prompt_version": request.prompt_version,
        "prompt_hash": request.prompt_hash,
        "sanitized_artifacts": [
            {
                "role": item.role,
                "media_type": item.media_type,
                "sha256": item.sha256,
                "sanitizer_version": item.sanitizer_version,
            }
            for item in job.input_artifacts
        ],
        "sanitized_media": [
            {
                "position": item.position,
                "slot": item.slot.value,
                "sha256": item.sha256,
                "sanitizer_version": item.sanitizer_version,
            }
            for item in job.ordered_media
        ],
        "expected_output_schema": request.expected_output_schema,
        "generation": request.generation.model_dump(mode="json"),
        "attempt_number": request.attempt_number,
    }
    digest = sha256_bytes(canonical_json_bytes(logical_material)).split(":", 1)[1]
    return "job_" + digest[:32]


@pytest.mark.integration
def test_mapping_hardening_preserves_legacy_job_identity_and_fails_old_mapping_closed(
    tmp_path,
):
    case_dir = _case(tmp_path, numeric=True)
    client = _client()
    request, job = _cleared_job(client, case_dir)
    assert job.job_id == _legacy_job_id(case_dir, request, job)

    mapping_path = AJobStore(case_dir).job_dir(job.job_id) / "mapping.json"
    legacy = json.loads(mapping_path.read_text(encoding="utf-8"))
    legacy.pop("expected_b_input_manifest_hash")
    legacy.pop("media_bindings")
    legacy.pop("media_binding_sha256")
    mapping_path.write_text(json.dumps(legacy, sort_keys=True), encoding="utf-8")
    legacy_bytes = mapping_path.read_bytes()

    repeated = client.create_job(
        request,
        case_dir,
        privacy_clearance_id=job.privacy_clearance.clearance_id,
    )
    assert repeated == job
    assert mapping_path.read_bytes() == legacy_bytes
    provider = MockLLMProvider()
    with pytest.raises(CorrelationError, match="lacks the B input manifest binding"):
        client.run_remote(
            repeated,
            case_dir,
            SerializedInProcessTransport(_service(tmp_path, provider)),
        )
    assert provider.calls == 0
    assert len([p for p in (case_dir / "remote_jobs").iterdir() if p.name.startswith("job_")]) == 1


@pytest.mark.integration
def test_case_scanner_treats_nested_boundary_identity_as_generic_json(tmp_path):
    case_dir = _case(tmp_path)
    client = _client()
    _cleared_job(client, case_dir)

    issues = case_state.validate_case_state(case_dir)

    assert not [issue for issue in issues if issue.severity == "CRITICAL"]
    assert not [
        issue for issue in issues
        if issue.artifact == "case_operation_identity.json"
    ]


@pytest.mark.fast
def test_case_scanner_still_rejects_corrupt_authoritative_case_json(tmp_path):
    case_dir = tmp_path / "corrupt-case"
    case_dir.mkdir()
    (case_dir / "case.json").write_text("{", encoding="utf-8")

    issues = case_state.validate_case_state(case_dir)

    assert any(
        issue.severity == "CRITICAL"
        and issue.code == "corrupt_json"
        and issue.artifact == "case.json"
        for issue in issues
    )


@pytest.mark.integration
def test_a_rejects_corrupt_persisted_media_mapping_before_publication(tmp_path):
    case_dir = _case(tmp_path, numeric=True)
    client = _client()
    service = _service(tmp_path, CanonicalNumericProvider())
    _, job = _cleared_job(client, case_dir)
    response = service.handle(client.serialize_job(job))
    mapping_path = AJobStore(case_dir).job_dir(job.job_id) / "mapping.json"
    mapping = json.loads(mapping_path.read_text(encoding="utf-8"))
    mapping["media_bindings"][0]["local_sha256"] = "sha256:" + "f" * 64
    mapping_path.write_text(json.dumps(mapping), encoding="utf-8")

    with pytest.raises(CorrelationError, match="binding"):
        client.accept_result(response, case_dir)
    assert not (case_dir / "extraction.json").exists()


class RaisingProvider:
    provider_name = "mock"
    model_name = "raising-fixture-v1"

    def __init__(self, failure):
        self.failure = failure
        self.calls = 0

    def execute(self, request, inputs):
        self.calls += 1
        if isinstance(self.failure, BaseException):
            raise self.failure
        return ProviderResponse(
            status=ProviderStatus.PROVIDER_ERROR,
            provider=self.provider_name,
            model=self.model_name,
            execution_disposition=ExecutionDisposition.AMBIGUOUS,
            error_category=self.failure,
        )


class ReconcileTransport(SerializedInProcessTransport):
    def reconcile(self, serialized: bytes) -> bytes:
        return self.service.reconcile(serialized)

    def cancel(self, serialized: bytes) -> str:
        return self.service.cancel_pending(serialized)


class DropAfterAmbiguousResultTransport(ReconcileTransport):
    """Persist B's result, then emulate loss before A receives any bytes."""

    def send(self, serialized: bytes) -> bytes:
        super().send(serialized)
        raise ConnectionResetError("synthetic reset after B durable result")


class _SyntheticProcessDeath(BaseException):
    pass


class _KillDuringInferenceProvider:
    provider_name = "mock"
    model_name = "kill-during-inference-v1"

    def __init__(self):
        self.calls = 0

    def execute(self, request, inputs):
        self.calls += 1
        raise _SyntheticProcessDeath()


class _ProcessBoundaryTransport(ReconcileTransport):
    """Turn an uncatchable worker death into the reset observed by Server A."""

    def send(self, serialized: bytes) -> bytes:
        try:
            return super().send(serialized)
        except _SyntheticProcessDeath as exc:
            raise ConnectionResetError("synthetic B process died") from exc


@pytest.mark.integration
@pytest.mark.parametrize(
    "failure",
    (
        TimeoutError("synthetic timeout"),
        ConnectionResetError("synthetic reset"),
        "ambiguous_provider_5xx",
    ),
    ids=("timeout", "reset", "5xx"),
)
def test_provider_uncertainty_remains_ambiguous_on_b_wire_and_a(tmp_path, failure):
    case_dir = _case(tmp_path)
    client = _client()
    provider = RaisingProvider(failure)
    store = SQLiteBJobStore(tmp_path / "jobs.sqlite3")
    service = _service(tmp_path, provider, store)
    transport = ReconcileTransport(service)
    _, job = _cleared_job(client, case_dir)

    assert client.run_remote(job, case_dir, transport) is None
    assert provider.calls == 1
    assert store.get(job.job_id).state == BJobState.AMBIGUOUS
    assert AJobStore(case_dir).status(job.job_id) == RemoteJobStatus.UNKNOWN_AMBIGUOUS
    response = verify_and_open_envelope(
        transport.last_response,
        expected_direction="b_to_a",
        expected_payload_type="remote_result",
        keyring={B_KEY_ID: B_SECRET},
    )
    assert response["status"] == "unknown_ambiguous"
    assert response["attempt_status"] == "ambiguous"
    assert client.reconcile_remote(job, case_dir, transport) is None
    assert provider.calls == 1
    assert store.cleanup_terminal(
        datetime.now(timezone.utc) + timedelta(days=365),
        terminal_retention_days=1,
        tombstone_retention_days=90,
    )["jobs_removed"] == 0
    assert store.get(job.job_id).state == BJobState.AMBIGUOUS


@pytest.mark.integration
def test_reconciled_ambiguity_enriches_prior_unknown_a_event_without_overwrite(tmp_path):
    case_dir = _case(tmp_path)
    client = _client()
    provider = RaisingProvider("ambiguous_provider_5xx")
    service = _service(tmp_path, provider, SQLiteBJobStore(tmp_path / "amb.sqlite3"))
    transport = DropAfterAmbiguousResultTransport(service)
    _, job = _cleared_job(client, case_dir)

    with pytest.raises(ConnectionResetError):
        client.run_remote(job, case_dir, transport)
    before = AJobStore(case_dir).events(job.job_id)
    assert before[-1].status == RemoteJobStatus.UNKNOWN_AMBIGUOUS
    assert before[-1].result_checksum is None

    assert client.reconcile_remote(job, case_dir, transport) is None
    after = AJobStore(case_dir).events(job.job_id)
    assert after[-2].status == after[-1].status == RemoteJobStatus.UNKNOWN_AMBIGUOUS
    assert after[-2].result_checksum is None
    assert after[-1].result_checksum is not None
    assert provider.calls == 1

    # A second reconciliation is idempotent and cannot append another event.
    event_count = len(after)
    assert client.reconcile_remote(job, case_dir, transport) is None
    assert len(AJobStore(case_dir).events(job.job_id)) == event_count
    assert provider.calls == 1


@pytest.mark.integration
def test_remote_cancel_refuses_recovered_b_ambiguity_without_cancelling_a(tmp_path):
    case_dir = _case(tmp_path)
    client = _client()
    provider = RaisingProvider("ambiguous_provider_5xx")
    service = _service(tmp_path, provider, SQLiteBJobStore(tmp_path / "cancel.sqlite3"))
    transport = ReconcileTransport(service)
    _, job = _cleared_job(client, case_dir)

    assert client.run_remote(job, case_dir, transport) is None
    before = AJobStore(case_dir).events(job.job_id)
    with pytest.raises(ProtocolError, match="did not confirm cancellation"):
        client.cancel_remote(job, case_dir, transport)
    after = AJobStore(case_dir).events(job.job_id)

    assert after == before
    assert after[-1].status == RemoteJobStatus.UNKNOWN_AMBIGUOUS
    assert service.state_store.get(job.job_id).state == BJobState.AMBIGUOUS
    assert provider.calls == 1


@pytest.mark.integration
def test_initial_result_envelope_is_issued_after_provider_completion(tmp_path):
    case_dir = _case(tmp_path)
    client = _client()
    provider = MockLLMProvider(delay_seconds=0.08)
    service = _service(tmp_path, provider)
    _, job = _cleared_job(client, case_dir)
    before = datetime.now(timezone.utc)
    monotonic_before = time.monotonic()

    response = service.handle(client.serialize_job(job))

    elapsed = time.monotonic() - monotonic_before
    issued_at = datetime.fromisoformat(json.loads(response)["issued_at"])
    assert elapsed >= 0.06
    assert issued_at >= before + timedelta(seconds=0.06)
    assert json.loads(response)["payload"]["status"] == "succeeded"


@pytest.mark.integration
def test_process_death_during_inference_stays_ambiguous_after_b_restart_and_a_reconcile(
    tmp_path,
):
    case_dir = _case(tmp_path)
    client = _client()
    killed_provider = _KillDuringInferenceProvider()
    database = tmp_path / "killed.sqlite3"
    first_store = SQLiteBJobStore(database)
    first = _service(tmp_path, killed_provider, first_store)
    _, job = _cleared_job(client, case_dir)

    with pytest.raises(ConnectionResetError):
        client.run_remote(job, case_dir, _ProcessBoundaryTransport(first))
    assert killed_provider.calls == 1
    assert first_store.get(job.job_id).state == BJobState.RUNNING
    assert AJobStore(case_dir).status(job.job_id) == RemoteJobStatus.UNKNOWN_AMBIGUOUS

    restarted_store = SQLiteBJobStore(database)
    assert restarted_store.recover_running(datetime.now(timezone.utc)) == 1
    restarted_provider = MockLLMProvider()
    restarted = _service(tmp_path, restarted_provider, restarted_store)
    with pytest.raises(RemoteJobPending, match="ambiguous"):
        client.reconcile_remote(job, case_dir, ReconcileTransport(restarted))
    assert restarted_provider.calls == 0
    assert restarted_store.get(job.job_id).state == BJobState.AMBIGUOUS
    assert AJobStore(case_dir).status(job.job_id) == RemoteJobStatus.UNKNOWN_AMBIGUOUS


@pytest.mark.integration
def test_late_reconciliation_gets_fresh_envelope_without_provider_rerun(tmp_path):
    moment = datetime.now(timezone.utc)
    late = moment + timedelta(seconds=301)
    case_dir = _case(tmp_path)
    client = _client()
    provider = MockLLMProvider()
    service = _service(tmp_path, provider, SQLiteBJobStore(tmp_path / "late.sqlite3"))
    _, job = _cleared_job(client, case_dir, now=moment, ttl_seconds=600)
    first = service.handle(client.serialize_job(job, now=moment), now=moment)

    fresh_request = client.serialize_job(job, now=late)
    second = service.reconcile(fresh_request, now=late)

    assert provider.calls == 1
    first_envelope = json.loads(first)
    second_envelope = json.loads(second)
    assert first_envelope["nonce"] != second_envelope["nonce"]
    assert first_envelope["payload"] == second_envelope["payload"]
    assert first_envelope["payload"]["result_checksum"] == second_envelope["payload"]["result_checksum"]
    assert datetime.fromisoformat(second_envelope["issued_at"]) == late
    assert client.accept_result(second, case_dir, now=late).is_file()
    assert provider.calls == 1


def _resign_result(payload: dict) -> bytes:
    payload["result_checksum"] = calculate_result_checksum(payload)
    return sign_payload(
        payload,
        direction="b_to_a",
        payload_type="remote_result",
        key_id=B_KEY_ID,
        secret=B_SECRET,
    )


@pytest.mark.integration
@pytest.mark.parametrize(
    ("path", "value"),
    (
        (("provenance", "prompt_id"), "foreign.prompt"),
        (("provenance", "prompt_version"), "999"),
        (("provenance", "prompt_hash"), "sha256:" + "f" * 64),
        (("provenance", "b_input_manifest_hash"), "sha256:" + "e" * 64),
        (("provenance", "attempt_number"), 2),
        (("output_schema_id",), "agro.foreign/v9"),
    ),
)
def test_a_rejects_signed_result_provenance_not_bound_to_durable_request(
    tmp_path, path, value
):
    case_dir = _case(tmp_path)
    client = _client()
    provider = MockLLMProvider()
    service = _service(tmp_path, provider)
    _, job = _cleared_job(client, case_dir)
    response = service.handle(client.serialize_job(job))
    payload = verify_and_open_envelope(
        response,
        expected_direction="b_to_a",
        expected_payload_type="remote_result",
        keyring={B_KEY_ID: B_SECRET},
    )
    modified = copy.deepcopy(payload)
    target = modified
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value

    with pytest.raises(CorrelationError):
        client.accept_result(_resign_result(modified), case_dir)
    assert not (case_dir / "extraction.json").exists()
