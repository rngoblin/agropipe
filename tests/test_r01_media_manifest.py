"""New-output media bijection and immutable accepted-output compatibility."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from artifact_contracts import load_extraction
from extraction.CHECK_EXTRACTION import check
from llm_execution import ExecutionStatus, LLMExecutor, MockLLMProvider, RetryPolicy
from llm_execution.contracts import StageName, ValidationState
from llm_execution.normalization import normalize_stage_output
from llm_execution.stages import build_request, hydrate_request, validate_semantics
from server_boundary.contracts import RemoteLLMResultV1
from server_boundary.errors import ProtocolError
from server_boundary.security import (
    calculate_result_checksum, canonical_json_bytes, sha256_bytes, sign_payload,
    verify_and_open_envelope,
)
from server_boundary.store import AJobStore
from server_boundary.transport import SerializedInProcessTransport
from test_boundary_astra_fixes import (
    B_KEY_ID, B_SECRET, _case, _cleared_job, _client, _service,
)
from test_openai_provider import _extraction_case, _payload, _write_jpeg
import test_openai_provider as openai_fake
import test_anthropic_provider as anthropic_fake


pytestmark = pytest.mark.integration


class OutputMock(MockLLMProvider):
    """Inject an adversarial response after Mock's ordinary wire construction."""

    def __init__(self, payload):
        super().__init__()
        self.payload = payload

    def execute(self, request, inputs):
        response = super().execute(request, inputs)
        return response.model_copy(update={"output_text": json.dumps(self.payload)})


def _provider(name, payload):
    if name == "mock":
        return OutputMock(payload)
    fake = openai_fake if name == "openai" else anthropic_fake
    adapter = fake.OpenAIProvider if name == "openai" else fake.AnthropicProvider
    return adapter(fake._config(api_key=None), client=fake._FakeClient(fake._success(payload)))


def _mutate(payload, variant):
    if variant.startswith("missing_"):
        filename = variant.removeprefix("missing_") + ".jpg"
        payload["frames"] = [f for f in payload["frames"] if f["file"] != filename]
    elif variant == "duplicate":
        payload["frames"].append(copy.deepcopy(payload["frames"][-2]))
    elif variant == "unknown":
        extra = copy.deepcopy(payload["frames"][-2])
        extra["file"] = "media_099.jpg"
        payload["frames"].append(extra)
    elif variant == "unusable":
        payload["frames"][-2]["usable"] = False
    elif variant == "permutation":
        payload["frames"].reverse()


@pytest.mark.parametrize("provider_name", ["mock", "openai", "anthropic"])
@pytest.mark.parametrize("variant", [
    "baseline", "missing_ruler", "missing_frame", "duplicate", "unknown",
    "unusable", "same_slot", "permutation",
])
def test_t1_t7_provider_manifest_contract(tmp_path, provider_name, variant):
    case = _extraction_case(tmp_path)
    payload = _payload("extraction_kukuruza_zerno.json")
    _mutate(payload, variant)
    if variant == "same_slot":
        _write_jpeg(case / "photos/media_007.jpg", (90, 10, 20))
        extra = copy.deepcopy(payload["frames"][-2])
        extra["file"] = "media_007.jpg"
        payload["frames"].append(extra)
    before = copy.deepcopy(payload)
    request = build_request("extraction", case)
    inputs = hydrate_request(request, case)
    media_hashes = [sha256_bytes(item.content) for item in inputs.ordered_media]
    provider = _provider(provider_name, payload)
    result = LLMExecutor(provider, RetryPolicy(max_attempts=3)).execute(request, case)
    assert provider.calls == 1  # Never repair invalid output with another LLM call.
    assert payload == before
    assert media_hashes == [sha256_bytes(item.content) for item in inputs.ordered_media]
    rejected = variant in {"missing_ruler", "missing_frame", "duplicate", "unknown"}
    if rejected:
        assert result.status == ExecutionStatus.INVALID_OUTPUT
        assert result.error_category == "semantic_validation"
        assert result.validation.structural == ValidationState.PASSED
        assert result.validation.semantic == ValidationState.FAILED
        assert not (case / "extraction.json").exists()
    else:
        assert result.status == ExecutionStatus.SUCCESS
        saved = json.loads((case / "extraction.json").read_text())
        assert saved == before  # Identity, refs, usable and order are not repaired.
        normalized, evidence = normalize_stage_output(StageName.EXTRACTION, before)
        assert normalized == before
        assert evidence is None  # No extraction reordering/transformation occurs.
        assert {f["file"] for f in saved["frames"]} == {
            Path(m.relative_path).name for m in inputs.ordered_media
        }


@pytest.mark.parametrize("numeric", [False, True])
def test_t8_local_canonical_local_roundtrip_and_recovery(tmp_path, numeric):
    case = _case(tmp_path, numeric=numeric)
    client = _client()
    provider = MockLLMProvider()
    transport = SerializedInProcessTransport(_service(tmp_path, provider))
    request, job = _cleared_job(client, case)
    target = client.run_remote(job, case, transport)
    before = target.read_bytes()
    store = AJobStore(case)
    mapping = store.load_mapping(job.job_id)
    accepted = store.accepted_result(job.job_id)
    canonical = accepted.validated_structured_output
    local = json.loads(before)
    for remote_frame, local_frame, binding, media in zip(
        canonical["frames"], local["frames"], mapping.media_bindings,
        request.ordered_media, strict=True,
    ):
        assert remote_frame["file"] == binding.canonical_filename
        assert local_frame["file"] == Path(binding.local_relative_path).name
        assert binding.local_sha256 == media.sha256
        assert {k: v for k, v in remote_frame.items() if k != "file"} == {
            k: v for k, v in local_frame.items() if k != "file"
        }
    assert store.authoritative_output_binding(job.job_id).media_binding_sha256 == mapping.media_binding_sha256
    assert _client().accept_result(transport.last_response, case) == target
    assert target.read_bytes() == before
    assert provider.calls == 1


@pytest.mark.parametrize("photos_present", [True, False])
def test_additional_transmitted_image_cannot_be_hidden_by_evidence_flag(tmp_path, photos_present):
    case = _extraction_case(tmp_path)
    _write_jpeg(case / "photos/media_007.jpg", (90, 10, 20))
    payload = _payload("extraction_kukuruza_zerno.json")
    payload["evidence_flags"]["photos_present"] = photos_present
    provider = OutputMock(payload)
    result = LLMExecutor(provider).execute(build_request("extraction", case), case)
    assert result.status == ExecutionStatus.INVALID_OUTPUT
    assert result.error_category == "semantic_validation"
    assert "media_007.jpg" in result.error_message
    assert not (case / "extraction.json").exists()
    assert provider.calls == 1


def _signed_candidate(tmp_path, variant):
    case = _case(tmp_path)
    client = _client()
    request, job = _cleared_job(client, case)
    service = _service(tmp_path, MockLLMProvider())
    wire = service.handle(client.serialize_job(job))
    result = verify_and_open_envelope(
        wire, expected_direction="b_to_a", expected_payload_type="remote_result",
        keyring={B_KEY_ID: B_SECRET},
    )
    _mutate(result["validated_structured_output"], variant)
    result["output_sha256"] = sha256_bytes(canonical_json_bytes(result["validated_structured_output"]))
    result["result_checksum"] = calculate_result_checksum(result)
    signed = sign_payload(result, direction="b_to_a", payload_type="remote_result",
                          key_id=B_KEY_ID, secret=B_SECRET)
    return case, client, request, job, result, signed


@pytest.mark.parametrize("variant", ["missing_ruler", "missing_frame", "duplicate"])
def test_a_rejects_new_signed_incomplete_or_duplicate_result(tmp_path, variant):
    case, client, _, job, _, signed = _signed_candidate(tmp_path, variant)
    with pytest.raises(ProtocolError, match="semantic validation"):
        client.accept_result(signed, case)
    assert AJobStore(case).accepted_result(job.job_id) is None
    assert not (case / "extraction.json").exists()


@pytest.mark.parametrize("variant", ["missing_ruler", "duplicate"])
def test_preexisting_accepted_artifact_recovers_without_new_policy(tmp_path, variant):
    case, client, request, job, result, signed = _signed_candidate(tmp_path, variant)
    # Simulate a durable acceptance written by the pre-R01 code, not new ingress.
    store = AJobStore(case)
    store.save_accepted_result(RemoteLLMResultV1.model_validate(result))
    accepted_before = store.accepted_result(job.job_id).model_dump_json()
    target = client.accept_result(signed, case)
    before = target.read_bytes()
    assert load_extraction(target) == result["validated_structured_output"]
    assert check(str(target)) == []  # Historical file reader retains its policy.
    assert validate_semantics(StageName.EXTRACTION, json.loads(before), hydrate_request(request, case))
    assert _client().accept_result(signed, case) == target
    assert target.read_bytes() == before
    assert store.accepted_result(job.job_id).model_dump_json() == accepted_before
