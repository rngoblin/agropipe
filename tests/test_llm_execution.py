from __future__ import annotations

import json
import hashlib
import copy
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError
from artifact_contracts import ArtifactContractError, validate_provider_extraction

from llm_execution import (
    ExecutionDisposition,
    ExecutionStatus,
    LLMExecutor,
    MockLLMProvider,
    MockScenario,
    RetryPolicy,
    apply_human_correction,
    build_request,
)
from llm_execution.contracts import LLMRequest, ValidationState
from llm_execution.executor import _safe_structural_errors
from llm_execution.providers import ProviderInputs, ProviderResponse


REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
FIXTURES = REPOSITORY_ROOT / "fixtures"


def _copy(path: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, destination)


def _extraction_case(tmp_path: Path, name: str = "sanitized_extraction") -> Path:
    case_dir = tmp_path / name
    photos = case_dir / "photos"
    photos.mkdir(parents=True)
    (case_dir / "intake.md").write_text(
        "съёмка: 10.09.2026\nобращение: 10.09.2026\nтип: оценка_состояния\n",
        encoding="utf-8",
    )
    (case_dir / "voice.txt").write_text("Цель уборки – зерно.\n", encoding="utf-8")
    # Match this Mock's corn fixture, not unrelated chickpea images sharing
    # fixtures/photos. A success case must contain the exact returned manifest.
    extraction = json.loads((FIXTURES / "extraction_kukuruza_zerno.json").read_text())
    for frame in extraction["frames"]:
        source = FIXTURES / "photos" / frame["file"]
        _copy(source, photos / source.name)
    return case_dir


def _reasoning_case(tmp_path: Path, name: str = "sanitized_reasoning") -> Path:
    case_dir = tmp_path / name
    case_dir.mkdir(parents=True)
    for filename in (
        "extraction_kukuruza_zerno.json",
        "r09/score_kukuruza_zerno.json",
        "cropcalc_kukuruza_zerno.json",
    ):
        target = {
            "extraction_kukuruza_zerno.json": "extraction.json",
            "r09/score_kukuruza_zerno.json": "score.json",
            "cropcalc_kukuruza_zerno.json": "cropcalc.json",
        }[filename]
        _copy(FIXTURES / filename, case_dir / target)
    return case_dir


@pytest.mark.fast
def test_request_manifest_is_deterministic_and_media_order_is_explicit(tmp_path):
    case_dir = _extraction_case(tmp_path)
    first = build_request("extraction", case_dir)
    second = build_request("extraction", case_dir)

    assert first.case_revision == second.case_revision
    assert first.input_manifest_hash == second.input_manifest_hash
    assert first.input_artifacts == second.input_artifacts
    assert first.ordered_media == second.ordered_media
    assert first.prompt_id == "extraction.v2"
    assert first.prompt_hash.startswith("sha256:")
    assert first.expected_output_schema == "agro.extraction/v2.0"
    assert [Path(item.relative_path).name for item in first.ordered_media[:6]] == [
        "paper.jpg",
        "field.jpg",
        "row.jpg",
        "split.jpg",
        "ruler.jpg",
        "frame.jpg",
    ]
    assert [item.position for item in first.ordered_media] == list(
        range(1, len(first.ordered_media) + 1)
    )


@pytest.mark.fast
def test_request_contract_is_frozen_and_serializable(tmp_path):
    request = build_request("extraction", _extraction_case(tmp_path))
    restored = LLMRequest.model_validate_json(request.model_dump_json(by_alias=True))
    assert restored == request
    with pytest.raises(ValidationError):
        request.case_id = "changed"


@pytest.mark.integration
def test_mock_extraction_passes_both_validators_and_writes_artifact(tmp_path):
    case_dir = _extraction_case(tmp_path)
    request = build_request("extraction", case_dir)
    result = LLMExecutor(MockLLMProvider()).execute(request, case_dir)

    assert result.status == ExecutionStatus.SUCCESS
    assert result.validation.structural == ValidationState.PASSED
    assert result.validation.semantic == ValidationState.PASSED
    assert result.request_id == request.request_id
    assert result.attempt_id.startswith("att_")
    assert result.provenance.provider == "mock"
    assert result.provenance.model == "sanitized-fixture-v1"
    assert result.provenance.prompt_hash == request.prompt_hash
    assert result.provenance.input_manifest_hash == request.input_manifest_hash
    assert result.provenance.case_revision == request.case_revision
    assert result.output_artifact_reference.endswith("/validated_output.json")
    assert result.accepted_artifact_reference == "extraction.json"
    assert json.loads((case_dir / "extraction.json").read_text(encoding="utf-8"))["schema"] \
        == "agro.extraction/v2.0"
    attempt_dirs = list((case_dir / "llm_attempts" / request.request_id / "attempts").iterdir())
    assert len(attempt_dirs) == 1
    assert json.loads((attempt_dirs[0] / "attempt_started.json").read_text(encoding="utf-8"))[
        "status"
    ] == "running"
    assert (attempt_dirs[0] / "attempt.json").is_file()
    assert (attempt_dirs[0] / "provider_response.json").is_file()
    assert (attempt_dirs[0] / "validated_output.json").is_file()


@pytest.mark.fast
def test_mock_provider_optional_staging_delay_preserves_output(tmp_path, monkeypatch):
    delays = []
    monkeypatch.setattr("llm_execution.providers.time.sleep", delays.append)
    case_dir = _extraction_case(tmp_path)
    request = build_request("extraction", case_dir)

    result = LLMExecutor(MockLLMProvider(delay_seconds=0.25)).execute(request, case_dir)

    assert result.status == ExecutionStatus.SUCCESS
    assert delays == [0.25]


@pytest.mark.integration
def test_mock_reasoning_passes_both_validators_and_writes_artifact(tmp_path):
    case_dir = _reasoning_case(tmp_path)
    request = build_request("reasoning", case_dir)
    result = LLMExecutor(MockLLMProvider()).execute(request, case_dir)

    assert result.status == ExecutionStatus.SUCCESS
    assert result.output_schema_id == "agro.reasoning/v2.0"
    assert result.output_artifact_reference.endswith("/validated_output.json")
    assert result.accepted_artifact_reference == "reasoning.json"
    assert json.loads((case_dir / "reasoning.json").read_text(encoding="utf-8"))["schema"] \
        == "agro.reasoning/v2.0"
    assert [item.role for item in request.input_artifacts] == [
        "extraction",
        "score",
        "cropcalc",
        "refbook",
    ]
    assert request.ordered_media == ()


@pytest.mark.integration
@pytest.mark.parametrize("stage", ["extraction", "reasoning"])
def test_structurally_invalid_output_is_not_accepted(stage, tmp_path):
    case_dir = _extraction_case(tmp_path) if stage == "extraction" else _reasoning_case(tmp_path)
    request = build_request(stage, case_dir)
    result = LLMExecutor(MockLLMProvider(MockScenario.INVALID_SCHEMA)).execute(
        request,
        case_dir,
    )

    assert result.status == ExecutionStatus.INVALID_OUTPUT
    assert result.error_category == "structural_validation"
    assert result.validation.structural == ValidationState.FAILED
    target = case_dir / ("extraction.json" if stage == "extraction" else "reasoning.json")
    assert not target.is_file()


@pytest.mark.integration
def test_failed_extraction_telemetry_records_bounded_metadata_without_response(tmp_path):
    case_dir = _extraction_case(tmp_path)
    request = build_request("extraction", case_dir)
    provider = MockLLMProvider([MockScenario.INVALID_SCHEMA, MockScenario.SUCCESS])
    telemetry = []
    job_id = "job_" + "a" * 32
    result = LLMExecutor(
        provider, RetryPolicy(max_attempts=2),
        telemetry_sink=telemetry.append, job_id=job_id,
    ).execute(request, case_dir)

    assert result.error_category == "structural_validation"
    assert provider.calls == 1
    completed = next(row for row in telemetry if row.phase == "completed")
    attempt_dir = next((case_dir / "llm_attempts" / request.request_id / "attempts").iterdir())
    raw_text = json.loads((attempt_dir / "provider_response.json").read_text())["output_text"]
    raw_bytes = raw_text.encode("utf-8")
    assert completed.job_id == job_id
    assert completed.attempt_id == result.attempt_id
    assert completed.raw_sha256 == "sha256:" + hashlib.sha256(raw_bytes).hexdigest()
    assert completed.raw_byte_length == len(raw_bytes)
    assert completed.rule_ids == ("structural_validation",)
    assert raw_text not in completed.model_dump_json()


@pytest.mark.fast
def test_structural_diagnostics_keep_only_schema_paths_and_error_types():
    payload = json.loads((FIXTURES / "extraction_kukuruza_zerno.json").read_text())
    payload["field_context"]["treatments"] = [{
        "what": "PRIVATE_PRODUCT_VALUE", "value": "0.5", "source": "text",
    }]
    payload["evidence_flags"]["field_history_provided"] = "false"
    with pytest.raises(ArtifactContractError) as captured:
        validate_provider_extraction(payload)
    diagnostics = _safe_structural_errors("extraction", captured.value)
    assert "field_context.treatments.0.confidence: missing" in diagnostics
    assert "evidence_flags.field_history_provided: bool_type" in diagnostics
    assert "PRIVATE_PRODUCT_VALUE" not in repr(diagnostics)

    changed = copy.deepcopy(payload)
    changed["schema"] = "PRIVATE_PERSON_VALUE"
    with pytest.raises(ArtifactContractError) as captured:
        validate_provider_extraction(changed)
    assert _safe_structural_errors("extraction", captured.value) == (
        "schema: unsupported_version",
    )


@pytest.mark.integration
@pytest.mark.parametrize("stage", ["extraction", "reasoning"])
def test_semantically_invalid_output_is_not_accepted(stage, tmp_path):
    case_dir = _extraction_case(tmp_path) if stage == "extraction" else _reasoning_case(tmp_path)
    request = build_request(stage, case_dir)
    result = LLMExecutor(MockLLMProvider(MockScenario.SEMANTIC_INVALID)).execute(
        request,
        case_dir,
    )

    assert result.status == ExecutionStatus.INVALID_OUTPUT
    assert result.error_category == "semantic_validation"
    assert result.validation.structural == ValidationState.PASSED
    assert result.validation.semantic == ValidationState.FAILED
    target = case_dir / ("extraction.json" if stage == "extraction" else "reasoning.json")
    assert not target.exists()


@pytest.mark.integration
@pytest.mark.parametrize(
    ("scenario", "expected", "disposition"),
    (
        (MockScenario.INVALID_JSON, ExecutionStatus.INVALID_OUTPUT, ExecutionDisposition.TERMINAL),
        (MockScenario.TIMEOUT, ExecutionStatus.AMBIGUOUS, ExecutionDisposition.AMBIGUOUS),
        (MockScenario.RATE_LIMIT, ExecutionStatus.RATE_LIMITED, ExecutionDisposition.SAFE_RETRYABLE),
        (MockScenario.REFUSAL, ExecutionStatus.REFUSAL, ExecutionDisposition.TERMINAL),
        (MockScenario.TRUNCATION, ExecutionStatus.TRUNCATED, ExecutionDisposition.TERMINAL),
        (MockScenario.PROVIDER_ERROR, ExecutionStatus.AMBIGUOUS, ExecutionDisposition.AMBIGUOUS),
    ),
)
def test_provider_failures_are_normalized_and_not_published(
    scenario, expected, disposition, tmp_path
):
    case_dir = _extraction_case(tmp_path)
    request = build_request("extraction", case_dir)
    result = LLMExecutor(MockLLMProvider(scenario)).execute(request, case_dir)

    assert result.status == expected
    assert result.execution_disposition == disposition
    assert not (case_dir / "extraction.json").exists()
    assert result.provenance.provider == "mock"
    assert result.provenance.model == "sanitized-fixture-v1"


@pytest.mark.integration
def test_retry_creates_a_new_attempt_and_preserves_the_old_one(tmp_path):
    case_dir = _extraction_case(tmp_path)
    request = build_request("extraction", case_dir)
    provider = MockLLMProvider([MockScenario.RATE_LIMIT, MockScenario.SUCCESS])
    result = LLMExecutor(provider, RetryPolicy(max_attempts=2)).execute(request, case_dir)

    assert result.status == ExecutionStatus.SUCCESS
    attempts_root = case_dir / "llm_attempts" / request.request_id / "attempts"
    attempt_dirs = sorted(attempts_root.iterdir())
    assert len(attempt_dirs) == 2
    first = json.loads((attempt_dirs[0] / "attempt.json").read_text(encoding="utf-8"))
    second = json.loads((attempt_dirs[1] / "attempt.json").read_text(encoding="utf-8"))
    assert first["status"] == "rate_limited"
    assert first["execution_disposition"] == "safe_retryable"
    assert first["attempt_id"] != second["attempt_id"]
    assert [first["attempt_number"], second["attempt_number"]] == [1, 2]
    assert second["provider"] == "mock"
    assert second["model"] == "sanitized-fixture-v1"
    assert second["provenance"]["prompt_hash"] == request.prompt_hash
    assert second["provenance"]["input_manifest_hash"] == request.input_manifest_hash
    assert second["provenance"]["case_revision"] == request.case_revision
    assert second["provenance"]["request_snapshot_reference"].endswith("/request.json")
    assert second["raw_provider_response_reference"]


@pytest.mark.integration
def test_ambiguous_provider_outcome_never_auto_retries_even_after_restart(tmp_path):
    case_dir = _extraction_case(tmp_path)
    request = build_request("extraction", case_dir)
    provider = MockLLMProvider([MockScenario.TIMEOUT, MockScenario.SUCCESS])
    policy = RetryPolicy(max_attempts=2)

    first = LLMExecutor(provider, policy).execute(request, case_dir)
    assert first.status == ExecutionStatus.AMBIGUOUS
    assert first.execution_disposition == ExecutionDisposition.AMBIGUOUS
    assert provider.calls == 1

    restarted = LLMExecutor(provider, policy).execute(request, case_dir)
    assert restarted == first
    assert provider.calls == 1
    attempts = case_dir / "llm_attempts" / request.request_id / "attempts"
    assert len(list(attempts.iterdir())) == 1


@pytest.mark.integration
def test_terminal_provider_outcome_never_retries(tmp_path):
    case_dir = _extraction_case(tmp_path)
    request = build_request("extraction", case_dir)
    provider = MockLLMProvider([MockScenario.REFUSAL, MockScenario.SUCCESS])
    result = LLMExecutor(provider, RetryPolicy(max_attempts=2)).execute(request, case_dir)
    assert result.execution_disposition == ExecutionDisposition.TERMINAL
    assert provider.calls == 1


@pytest.mark.integration
def test_provider_receives_stable_idempotency_key(tmp_path):
    case_dir = _extraction_case(tmp_path)
    request = build_request("extraction", case_dir)

    class CapturingProvider:
        provider_name = "mock"
        model_name = "capturing-mock"

        def __init__(self):
            self.key = None
            self.mock = MockLLMProvider()

        def execute(self, provider_request, inputs):
            self.key = provider_request.idempotency_key
            return self.mock.execute(provider_request, inputs).model_copy(
                update={"model": self.model_name}
            )

    provider = CapturingProvider()
    result = LLMExecutor(provider).execute(request, case_dir)
    assert result.status == ExecutionStatus.SUCCESS
    assert provider.key == request.idempotency_key
    assert request.case_id not in request.idempotency_key


class _MutatingProvider:
    provider_name = "mock"
    model_name = "mutating-fixture-v1"

    def __init__(self, case_dir: Path):
        self.case_dir = case_dir
        self.mock = MockLLMProvider()

    def execute(self, request: LLMRequest, inputs: ProviderInputs) -> ProviderResponse:
        response = self.mock.execute(request, inputs)
        with (self.case_dir / "intake.md").open("a", encoding="utf-8") as stream:
            stream.write("изменение после старта: да\n")
        return response.model_copy(update={"model": self.model_name})


@pytest.mark.integration
def test_old_case_revision_cannot_publish_into_changed_case(tmp_path):
    case_dir = _extraction_case(tmp_path)
    request = build_request("extraction", case_dir)
    result = LLMExecutor(_MutatingProvider(case_dir)).execute(request, case_dir)

    assert result.status == ExecutionStatus.CANCELLED
    assert result.error_category == "stale_case_revision"
    assert not (case_dir / "extraction.json").exists()


@pytest.mark.integration
def test_existing_active_artifact_is_never_silently_overwritten(tmp_path):
    case_dir = _extraction_case(tmp_path)
    original = b'{"manual":"artifact"}\n'
    (case_dir / "extraction.json").write_bytes(original)
    request = build_request("extraction", case_dir)
    result = LLMExecutor(MockLLMProvider()).execute(request, case_dir)

    assert result.status == ExecutionStatus.CANCELLED
    assert result.error_category == "artifact_conflict"
    assert (case_dir / "extraction.json").read_bytes() == original


@pytest.mark.integration
def test_human_correction_is_a_new_revision_and_keeps_machine_attempt(tmp_path):
    case_dir = _extraction_case(tmp_path)
    request = build_request("extraction", case_dir)
    result = LLMExecutor(MockLLMProvider()).execute(request, case_dir)
    machine_output = json.loads((case_dir / "extraction.json").read_text(encoding="utf-8"))
    corrected = json.loads(json.dumps(machine_output, ensure_ascii=False))
    corrected["followup_question"] = "Уточните площадь поля одной строкой?"

    correction = apply_human_correction(
        case_dir,
        result,
        corrected,
        actor="agronomist:test",
        note="sanitized correction",
    )

    active = json.loads((case_dir / "extraction.json").read_text(encoding="utf-8"))
    assert active["followup_question"] == corrected["followup_question"]
    correction_dir = case_dir / "llm_attempts" / "corrections" / "extraction" \
        / correction.correction_id
    preserved = json.loads((correction_dir / "machine_source.json").read_text(encoding="utf-8"))
    metadata = json.loads((correction_dir / "correction.json").read_text(encoding="utf-8"))
    assert preserved["followup_question"] == machine_output["followup_question"]
    assert metadata["source_attempt_id"] == result.attempt_id
    assert metadata["actor"] == "agronomist:test"
    attempt_outputs = list(
        (case_dir / "llm_attempts" / request.request_id / "attempts").glob("*/validated_output.json")
    )
    assert len(attempt_outputs) == 1


@pytest.mark.integration
def test_cli_success_and_failure_exit_codes(tmp_path):
    success_case = _extraction_case(tmp_path, "cli_success")
    success = subprocess.run(
        [sys.executable, "-m", "llm_execution", "extraction", str(success_case)],
        cwd=REPOSITORY_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert success.returncode == 0, success.stderr
    assert json.loads(success.stdout)["status"] == "success"

    failure_case = _extraction_case(tmp_path, "cli_failure")
    failure = subprocess.run(
        [
            sys.executable,
            "-m",
            "llm_execution",
            "extraction",
            str(failure_case),
            "mock",
            "refusal",
        ],
        cwd=REPOSITORY_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert failure.returncode == 1, failure.stderr
    assert json.loads(failure.stdout)["status"] == "refusal"
