"""Provider-neutral orchestration, validation and provenance persistence."""
from __future__ import annotations

import json
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from artifact_contracts import ArtifactContractError

from .contracts import (
    AttemptProvenance,
    ExecutionDisposition,
    ExecutionStatus,
    HumanCorrection,
    LLMAttempt,
    LLMRequest,
    LLMResult,
    ResultProvenance,
    RetryPolicy,
    ValidationResult,
    ValidationState,
)
from .prompts import sha256_bytes
from .normalization import (
    NormalizationError,
    normalize_stage_output,
    strip_code_fence,
)
from .providers import LLMProvider, ProviderResponse, ProviderStatus
from .stages import (
    STAGES,
    StaleCaseRevision,
    assert_request_fresh,
    hydrate_request,
    validate_semantics,
    validate_structure,
)
from .storage import (
    ExecutionStorage,
    StorageConflict,
    canonical_json_bytes,
    relative_reference,
    write_json_exclusive,
)


PROVIDER_STATUS_MAP = {
    ProviderStatus.SUCCESS: ExecutionStatus.SUCCESS,
    ProviderStatus.TIMEOUT: ExecutionStatus.TIMEOUT,
    ProviderStatus.RATE_LIMITED: ExecutionStatus.RATE_LIMITED,
    ProviderStatus.PROVIDER_ERROR: ExecutionStatus.PROVIDER_ERROR,
    ProviderStatus.REFUSAL: ExecutionStatus.REFUSAL,
    ProviderStatus.TRUNCATED: ExecutionStatus.TRUNCATED,
    ProviderStatus.CANCELLED: ExecutionStatus.CANCELLED,
}


class LLMExecutor:
    def __init__(self, provider: LLMProvider, retry_policy: RetryPolicy | None = None):
        self.provider = provider
        self.retry_policy = retry_policy or RetryPolicy()

    def execute(self, request: LLMRequest, case_dir: Path | str) -> LLMResult:
        case_dir = Path(case_dir).resolve()
        storage = ExecutionStorage(case_dir)
        storage.save_request(request)
        existing = storage.latest_result(request.request_id)
        if existing is not None:
            return existing
        result: LLMResult | None = None

        last_attempt = request.attempt_number + self.retry_policy.max_attempts - 1
        for attempt_number in range(request.attempt_number, last_attempt + 1):
            attempt_request = request.model_copy(update={"attempt_number": attempt_number})
            result = self._execute_once(attempt_request, case_dir, storage)
            attempts_used = attempt_number - request.attempt_number + 1
            if not self.retry_policy.allows(result.execution_disposition, attempts_used):
                return result

        if result is None:
            raise RuntimeError("executor did not create an attempt")
        return result

    def _execute_once(
        self,
        request: LLMRequest,
        case_dir: Path,
        storage: ExecutionStorage,
    ) -> LLMResult:
        attempt_id = "att_" + uuid.uuid4().hex
        attempt_dir = storage.create_attempt_dir(
            request.request_id,
            request.attempt_number,
            attempt_id,
        )
        attempt_request_path = storage.save_attempt_request(attempt_dir, request)
        attempt_provenance = AttemptProvenance(
            prompt_id=request.prompt_id,
            prompt_version=request.prompt_version,
            prompt_hash=request.prompt_hash,
            input_manifest_hash=request.input_manifest_hash,
            case_revision=request.case_revision,
            request_snapshot_reference=relative_reference(attempt_request_path, case_dir),
        )
        started_at = datetime.now(timezone.utc)
        timer = time.monotonic()
        storage.save_attempt_started(
            attempt_dir,
            LLMAttempt(
                attempt_id=attempt_id,
                request_id=request.request_id,
                attempt_number=request.attempt_number,
                status=ExecutionStatus.RUNNING,
                execution_disposition=ExecutionDisposition.AMBIGUOUS,
                provider=self.provider.provider_name,
                model=self.provider.model_name,
                started_at=started_at,
                validation=ValidationResult(),
                provenance=attempt_provenance,
            ),
        )

        inputs = None
        try:
            assert_request_fresh(request, case_dir)
            inputs = hydrate_request(request, case_dir)
        except StaleCaseRevision as exc:
            response = ProviderResponse(
                status=ProviderStatus.CANCELLED,
                provider=self.provider.provider_name,
                model=self.provider.model_name,
                execution_disposition=ExecutionDisposition.TERMINAL,
                error_category="stale_case_revision",
                error_message=str(exc),
                sanitized_response={"executor": "input freshness check"},
            )
        except Exception as exc:
            response = ProviderResponse(
                status=ProviderStatus.CANCELLED,
                provider=self.provider.provider_name,
                model=self.provider.model_name,
                execution_disposition=ExecutionDisposition.TERMINAL,
                error_category="local_preflight_failure",
                error_message=f"{type(exc).__name__}: {exc}",
                sanitized_response={"executor": "provider was not called"},
            )
        else:
            try:
                response = self.provider.execute(request, inputs)
            except TimeoutError as exc:
                response = ProviderResponse(
                    status=ProviderStatus.TIMEOUT,
                    provider=self.provider.provider_name,
                    model=self.provider.model_name,
                    execution_disposition=ExecutionDisposition.AMBIGUOUS,
                    error_category="ambiguous_timeout_after_provider_call",
                    error_message=str(exc) or "provider timeout",
                    sanitized_response={"executor": "ambiguous provider exception"},
                )
            except Exception as exc:
                response = ProviderResponse(
                    status=ProviderStatus.PROVIDER_ERROR,
                    provider=self.provider.provider_name,
                    model=self.provider.model_name,
                    execution_disposition=ExecutionDisposition.AMBIGUOUS,
                    error_category="ambiguous_provider_exception",
                    error_message=f"{type(exc).__name__}: {exc}",
                    sanitized_response={"executor": "ambiguous provider exception"},
                )

        response_path = storage.save_provider_response(attempt_dir, response)
        raw_reference = relative_reference(response_path, case_dir)
        status = (
            ExecutionStatus.AMBIGUOUS
            if response.execution_disposition == ExecutionDisposition.AMBIGUOUS
            else PROVIDER_STATUS_MAP[response.status]
        )
        disposition = response.execution_disposition
        validation = ValidationResult()
        error_category = response.error_category
        error_message = response.error_message
        validated: dict[str, Any] | None = None
        output_hash: str | None = None
        output_reference: str | None = None
        accepted_reference: str | None = None
        raw_structured_reference: str | None = None
        normalized_reference: str | None = None
        normalization_reference: str | None = None

        if response.status == ProviderStatus.SUCCESS:
            try:
                parsed = json.loads(strip_code_fence(response.output_text or ""))
                if not isinstance(parsed, dict):
                    raise ValueError("provider output must be a JSON object")
            except (json.JSONDecodeError, ValueError) as exc:
                status = ExecutionStatus.INVALID_OUTPUT
                disposition = ExecutionDisposition.TERMINAL
                error_category = "invalid_json"
                error_message = str(exc)
                validation = ValidationResult(
                    structural=ValidationState.FAILED,
                    semantic=ValidationState.NOT_RUN,
                    errors=(str(exc),),
                )
            else:
                raw_structured_path = storage.save_raw_structured_output(attempt_dir, parsed)
                raw_structured_reference = relative_reference(raw_structured_path, case_dir)
                try:
                    validated = validate_structure(
                        request.stage,
                        parsed,
                        f"provider response {attempt_id}",
                    )
                except ArtifactContractError as exc:
                    status = ExecutionStatus.INVALID_OUTPUT
                    disposition = ExecutionDisposition.TERMINAL
                    error_category = "structural_validation"
                    error_message = str(exc)
                    validation = ValidationResult(
                        structural=ValidationState.FAILED,
                        semantic=ValidationState.NOT_RUN,
                        errors=(str(exc),),
                    )
                else:
                    normalization_failed = False
                    try:
                        validated, normalization = normalize_stage_output(
                            request.stage, validated
                        )
                        if normalization is not None:
                            normalized_path = storage.save_normalized_output(
                                attempt_dir, validated
                            )
                            normalization_path = storage.save_normalization_provenance(
                                attempt_dir, normalization
                            )
                            normalized_reference = relative_reference(
                                normalized_path, case_dir
                            )
                            normalization_reference = relative_reference(
                                normalization_path, case_dir
                            )
                    except NormalizationError as exc:
                        status = ExecutionStatus.INVALID_OUTPUT
                        disposition = ExecutionDisposition.TERMINAL
                        error_category = "normalization"
                        error_message = str(exc)
                        validation = ValidationResult(
                            structural=ValidationState.PASSED,
                            semantic=ValidationState.NOT_RUN,
                            errors=(str(exc),),
                        )
                        validated = None
                        normalization_failed = True
                    if not normalization_failed:
                        try:
                            semantic_problems = validate_semantics(request.stage, validated, inputs)
                        except Exception as exc:
                            semantic_problems = [f"semantic checker failed: {type(exc).__name__}: {exc}"]
                    else:
                        semantic_problems = None
                    if normalization_failed:
                        pass
                    elif semantic_problems:
                        status = ExecutionStatus.INVALID_OUTPUT
                        disposition = ExecutionDisposition.TERMINAL
                        error_category = "semantic_validation"
                        error_message = "; ".join(semantic_problems)
                        validation = ValidationResult(
                            structural=ValidationState.PASSED,
                            semantic=ValidationState.FAILED,
                            errors=tuple(semantic_problems),
                        )
                    else:
                        validation = ValidationResult(
                            structural=ValidationState.PASSED,
                            semantic=ValidationState.PASSED,
                        )
                        output_hash = sha256_bytes(canonical_json_bytes(validated))
                        versioned_output = storage.save_validated_output(attempt_dir, validated)
                        output_reference = relative_reference(versioned_output, case_dir)
                        try:
                            assert_request_fresh(request, case_dir)
                            published = storage.publish_new_artifact(
                                STAGES[request.stage].output_filename,
                                validated,
                            )
                        except StaleCaseRevision as exc:
                            status = ExecutionStatus.CANCELLED
                            disposition = ExecutionDisposition.TERMINAL
                            error_category = "stale_case_revision"
                            error_message = str(exc)
                            validated = None
                            output_hash = None
                        except StorageConflict as exc:
                            status = ExecutionStatus.CANCELLED
                            disposition = ExecutionDisposition.TERMINAL
                            error_category = "artifact_conflict"
                            error_message = str(exc)
                            validated = None
                            output_hash = None
                        else:
                            status = ExecutionStatus.SUCCESS
                            disposition = ExecutionDisposition.SUCCESS
                            accepted_reference = relative_reference(published, case_dir)

        finished_at = datetime.now(timezone.utc)
        latency_ms = (time.monotonic() - timer) * 1000
        provider_request_id = None
        if response.sanitized_response is not None:
            candidate = response.sanitized_response.get("provider_request_id")
            if isinstance(candidate, str):
                provider_request_id = candidate
        provenance = ResultProvenance(
            provider=response.provider,
            model=response.model,
            provider_request_id=provider_request_id,
            usage=response.usage,
            prompt_id=request.prompt_id,
            prompt_version=request.prompt_version,
            prompt_hash=request.prompt_hash,
            input_manifest_hash=request.input_manifest_hash,
            case_revision=request.case_revision,
            attempt_number=request.attempt_number,
            completed_at=finished_at,
        )
        result = LLMResult(
            request_id=request.request_id,
            attempt_id=attempt_id,
            status=status,
            execution_disposition=disposition,
            output_schema_id=request.expected_output_schema,
            validated_structured_output=validated if status == ExecutionStatus.SUCCESS else None,
            output_sha256=output_hash if status == ExecutionStatus.SUCCESS else None,
            output_artifact_reference=output_reference if status == ExecutionStatus.SUCCESS else None,
            accepted_artifact_reference=accepted_reference if status == ExecutionStatus.SUCCESS else None,
            raw_structured_output_reference=raw_structured_reference,
            normalized_output_reference=normalized_reference,
            normalization_provenance_reference=normalization_reference,
            validation=validation,
            error_category=error_category,
            error_message=error_message,
            provenance=provenance,
        )
        attempt = LLMAttempt(
            attempt_id=attempt_id,
            request_id=request.request_id,
            attempt_number=request.attempt_number,
            status=status,
            execution_disposition=disposition,
            provider=response.provider,
            model=response.model,
            started_at=started_at,
            finished_at=finished_at,
            latency_ms=latency_ms,
            usage=response.usage,
            error_category=error_category,
            error_message=error_message,
            raw_provider_response_reference=raw_reference,
            raw_structured_output_reference=raw_structured_reference,
            normalized_output_reference=normalized_reference,
            normalization_provenance_reference=normalization_reference,
            output_artifact_reference=output_reference,
            accepted_artifact_reference=accepted_reference,
            validation=validation,
            provenance=attempt_provenance,
        )
        storage.save_result(attempt_dir, result)
        storage.save_attempt(attempt_dir, attempt)
        return result


def apply_human_correction(
    case_dir: Path | str,
    source_result: LLMResult,
    corrected_payload: dict[str, Any],
    *,
    actor: str,
    note: str | None = None,
) -> HumanCorrection:
    """Validate and publish a correction while preserving the machine attempt."""
    if source_result.status != ExecutionStatus.SUCCESS:
        raise ValueError("human correction requires a successful source result")
    case_dir = Path(case_dir).resolve()
    storage = ExecutionStorage(case_dir)
    request_path = storage.request_dir(source_result.request_id) / "request.json"
    request = LLMRequest.model_validate(json.loads(request_path.read_text(encoding="utf-8")))
    inputs = hydrate_request(request, case_dir)
    validated = validate_structure(request.stage, corrected_payload, "human correction")
    semantic_problems = validate_semantics(request.stage, validated, inputs)
    if semantic_problems:
        raise ValueError("human correction failed semantic validation: " + "; ".join(semantic_problems))

    filename = STAGES[request.stage].output_filename
    active_path = case_dir / filename
    active_content = active_path.read_bytes()
    active_hash = sha256_bytes(active_content)
    if active_hash != source_result.output_sha256:
        raise StorageConflict("active artifact no longer matches the machine result")

    correction_id = "cor_" + uuid.uuid4().hex
    correction_dir = storage.create_correction_dir(request.stage.value, correction_id)
    source_path = correction_dir / "machine_source.json"
    corrected_path = correction_dir / "corrected_output.json"
    write_json_exclusive(source_path, json.loads(active_content.decode("utf-8")))
    write_json_exclusive(corrected_path, validated)
    corrected_hash = sha256_bytes(canonical_json_bytes(validated))
    correction = HumanCorrection(
        correction_id=correction_id,
        case_id=request.case_id,
        stage=request.stage,
        source_request_id=source_result.request_id,
        source_attempt_id=source_result.attempt_id,
        actor=actor,
        note=note,
        created_at=datetime.now(timezone.utc),
        source_artifact_sha256=active_hash,
        corrected_artifact_sha256=corrected_hash,
        source_artifact_reference=relative_reference(source_path, case_dir),
        corrected_artifact_reference=relative_reference(corrected_path, case_dir),
        active_artifact_reference=filename,
    )
    storage.publish_corrected_artifact(filename, active_hash, validated)
    write_json_exclusive(correction_dir / "correction.json", correction)
    return correction
