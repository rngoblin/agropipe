"""Provider-neutral orchestration, validation and provenance persistence."""
from __future__ import annotations

import json
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from artifact_contracts import ArtifactContractError, ExtractionV2, ReasoningV2, UnsupportedArtifactVersion
from pydantic import ValidationError

from .contracts import (
    StageName,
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
from .evidence import prepare_execution, Telemetry, Transformation, text_digest, validator_digest, KNOWN_FAILURE_CATEGORIES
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


def _safe_structural_errors(stage, error: ArtifactContractError) -> tuple[str, ...]:
    """Retain validator paths/types without persisting provider-authored values."""
    if isinstance(error, UnsupportedArtifactVersion):
        return ("schema: unsupported_version",)
    cause = error.__cause__
    if not isinstance(cause, ValidationError):
        return ("<root>: structural_validation",)
    model = ExtractionV2 if stage == "extraction" else ReasoningV2
    fields: set[str] = set()

    def collect(node):
        if isinstance(node, dict):
            fields.update(node.get("properties", {}))
            for value in node.values():
                collect(value)
        elif isinstance(node, list):
            for value in node:
                collect(value)

    collect(model.model_json_schema())
    diagnostics = []
    for item in cause.errors(include_url=False)[:64]:
        path = ".".join(
            str(part) for part in item["loc"]
            if isinstance(part, int) or part in fields
        ) or "<root>"
        category = item["type"]
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", category):
            category = "validation_error"
        diagnostics.append(f"{path}: {category}")
    return tuple(diagnostics) or ("<root>: structural_validation",)


class LLMExecutor:
    def __init__(self, provider: LLMProvider, retry_policy: RetryPolicy | None = None, *, telemetry_sink=None, job_id=None, profile_id=None, prepared_plan=None, route_id=None, rejected_reasoning_sink=None, memory_outputs=False, reasoning_validator=None):
        self.reasoning_validator = reasoning_validator
        self.memory_outputs = memory_outputs
        self.rejected_reasoning_sink = rejected_reasoning_sink
        self.telemetry_sink = telemetry_sink
        self.job_id = job_id
        self.profile_id = profile_id
        self.prepared_plan = prepared_plan
        self.route_id = route_id
        self.provider = provider
        self.retry_policy = retry_policy or RetryPolicy()

    def _telemetry(self, **values):
        if self.route_id is not None:
            from .evidence import RoutedTelemetry
            return RoutedTelemetry(route_id=self.route_id, **values)
        return Telemetry(**values)

    def execute(self, request: LLMRequest, case_dir: Path | str) -> LLMResult:
        case_dir = Path(case_dir).resolve()
        from .storage import MemoryOutputStorage
        storage = MemoryOutputStorage(case_dir) if self.memory_outputs else ExecutionStorage(case_dir)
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
        plan = None
        dispatched_at = None
        provider_ms = None
        evidence = None
        try:
            assert_request_fresh(request, case_dir)
            inputs = hydrate_request(request, case_dir)
            plan = self.prepared_plan or prepare_execution(self.provider, request, inputs, self.retry_policy, profile_id=self.profile_id)
            if self.prepared_plan and (plan.request != request or plan.inputs != inputs):
                raise ValueError("prepared route execution request changed")
            dispatched_at = datetime.now(timezone.utc)
            evidence = self._telemetry(
                job_id=self.job_id, request_id=request.request_id, attempt_id=attempt_id,
                attempt_number=request.attempt_number, stage=request.stage, profile=plan.profile,
                execution_profile_sha256=plan.profile.sha256,
                input_manifest_sha256=request.input_manifest_hash, validator_sha256=validator_digest(),
                created_at=started_at, dispatched_at=dispatched_at, phase='running', status='running', disposition='ambiguous')
            write_json_exclusive(attempt_dir / 'telemetry_started.json', evidence)
            if self.telemetry_sink is not None:
                self.telemetry_sink(evidence)
            def late_response(late):
                # A late response is accounting evidence, never permission to
                # publish output or retry a call already marked ambiguous.
                metadata = late.sanitized_response or {}
                import re
                def identifier(key):
                    value = metadata.get(key)
                    return value if isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', value) else None
                late_evidence = evidence.model_copy(update={
                    'phase': 'late', 'status': 'ambiguous', 'disposition': 'ambiguous',
                    'failure_category': 'ambiguous_provider_timeout', 'failure_layer': 'provider',
                    'completed_at': datetime.now(timezone.utc),
                    'usage': getattr(late.usage, 'canonical', None),
                    'requested_service_tier': late.requested_service_tier,
                    'actual_service_tier': late.actual_service_tier,
                    'provider_http_request_id': identifier('provider_request_id'),
                    'provider_response_id': identifier('provider_response_id'),
                    'returned_model': identifier('returned_model'),
                    'provider_status': identifier('response_status') or identifier('stop_reason'),
                    'raw_sha256': text_digest(late.output_text) if late.output_text is not None else None,
                    'normalized_sha256': text_digest(late.output_text) if late.output_text is not None else None,
                    'provider_ms': (time.monotonic()-provider_timer)*1000,
                    'total_ms': (time.monotonic()-timer)*1000,
                })
                if self.telemetry_sink is not None:
                    self.telemetry_sink(late_evidence)
                elif attempt_dir.is_dir():
                    write_json_exclusive(attempt_dir / 'telemetry_late.json', late_evidence)
            # The callback captures no input content; durable storage works even
            # after the temporary directory has been removed.
            if hasattr(plan.provider, 'config'):
                plan.provider._late_callback = late_response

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
                provider_timer = time.monotonic()
                response = plan.execute()
                provider_ms = (time.monotonic() - provider_timer) * 1000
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

        validation_timer = time.monotonic()
        transformations = []
        raw_text = response.output_text
        raw_hash = text_digest(raw_text) if raw_text is not None else None
        raw_byte_length = len(raw_text.encode('utf-8')) if raw_text is not None else None
        normalized_hash = raw_hash
        if raw_text is not None:
            stripped = strip_code_fence(raw_text)
            if stripped != raw_text:
                normalized_hash = text_digest(stripped)
                transformations.append(Transformation(transformation_id='STRIP_MARKDOWN_FENCE',
                    version='1.0', before_sha256=raw_hash, after_sha256=normalized_hash))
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
                    safe_errors = _safe_structural_errors(request.stage, exc)
                    error_message = "; ".join(safe_errors)
                    validation = ValidationResult(
                        structural=ValidationState.FAILED,
                        semantic=ValidationState.NOT_RUN,
                        errors=safe_errors,
                    )
                else:
                    normalization_failed = False
                    try:
                        validated, normalization = normalize_stage_output(
                            request.stage, validated
                        )
                        if normalization is not None and normalization.changed:
                            transformations.append(Transformation(
                                transformation_id='STABLE_HYPOTHESIS_ORDER', version='2.0',
                                before_sha256=normalization.input_sha256,
                                after_sha256=normalization.output_sha256))
                            normalized_hash = text_digest(canonical_json_bytes(validated).decode('utf-8'))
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
                            semantic_problems = (self.reasoning_validator(response.output_text or "", validated, response, inputs)
                                if request.stage == StageName.REASONING and self.reasoning_validator is not None
                                else validate_semantics(request.stage, validated, inputs))
                        except Exception as exc:
                            semantic_problems = [f"semantic checker failed: {type(exc).__name__}: {exc}"]
                    else:
                        semantic_problems = None
                    if normalization_failed:
                        pass
                    elif semantic_problems:
                        if request.stage == StageName.REASONING and self.rejected_reasoning_sink is not None:
                            # Privacy gate and bounded storage live in the B sink. Never
                            # turn a rejected paid result into success or retry it.
                            try:
                                self.rejected_reasoning_sink(response.output_text or "", validated,
                                                             semantic_problems, response, inputs)
                            except Exception:
                                pass  # Original signed failure remains authoritative.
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

        validation_ms = (time.monotonic() - validation_timer) * 1000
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
        # Allowlisted statuses and identifiers only, never exception text or
        # validator messages (which can contain rejected user content).
        metadata = response.sanitized_response or {}
        import re
        def safe_id(key):
            value = metadata.get(key)
            return value if isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', value) else None
        safe_rules = {'invalid_json', 'structural_validation', 'semantic_validation', 'normalization',
                      'stale_case_revision', 'artifact_conflict', 'local_preflight_failure'}
        failure_category = error_category if error_category in KNOWN_FAILURE_CATEGORIES else None
        failure_layer = {
            'invalid_json': 'parse', 'structural_validation': 'structural',
            'semantic_validation': 'semantic', 'normalization': 'normalization',
            'local_preflight_failure': 'preflight', 'artifact_conflict': 'publication',
            'stale_case_revision': 'preflight' if inputs is None else 'publication',
        }.get(error_category, 'provider' if failure_category is not None else None)
        final_evidence = self._telemetry(
            job_id=self.job_id, request_id=request.request_id, attempt_id=attempt_id,
            attempt_number=request.attempt_number, stage=request.stage,
            profile=plan.profile if plan else None,
            execution_profile_sha256=plan.profile.sha256 if plan else None,
            input_manifest_sha256=request.input_manifest_hash,
            validator_sha256=evidence.validator_sha256 if evidence else validator_digest(),
            created_at=started_at, dispatched_at=dispatched_at, completed_at=finished_at,
            status=status.value, disposition=disposition.value,
            failure_category=failure_category, failure_layer=failure_layer,
            provider_http_request_id=safe_id('provider_request_id'),
            provider_response_id=safe_id('provider_response_id'), returned_model=safe_id('returned_model'),
            provider_status=safe_id('response_status') or safe_id('stop_reason'),
            requested_service_tier=response.requested_service_tier,
            actual_service_tier=response.actual_service_tier,
            provider_ms=provider_ms, validation_ms=validation_ms,
            total_ms=latency_ms, raw_sha256=raw_hash, raw_byte_length=raw_byte_length,
            normalized_sha256=normalized_hash,
            normalization_changed=bool(transformations), transformations=tuple(transformations),
            structural=validation.structural.value, semantic=validation.semantic.value,
            rule_ids=(error_category,) if error_category in safe_rules else (),
            usage=getattr(response.usage, 'canonical', None))
        write_json_exclusive(attempt_dir / 'telemetry.json', final_evidence)
        if self.telemetry_sink is not None:
            self.telemetry_sink(final_evidence)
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
