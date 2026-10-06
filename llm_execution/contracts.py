"""Serializable application-owned contracts for LLM execution.

The models deliberately contain no provider SDK objects. Frozen Pydantic
envelopes make every persisted request, attempt and result an immutable
snapshot. Nested JSON output is copied into the snapshot before persistence.
"""
from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)


HashValue = Annotated[str, StringConstraints(pattern=r"^sha256:[0-9a-f]{64}$")]
RequestId = Annotated[str, StringConstraints(pattern=r"^req_[0-9a-f]{32}$")]
AttemptId = Annotated[str, StringConstraints(pattern=r"^att_[0-9a-f]{32}$")]
CorrectionId = Annotated[str, StringConstraints(pattern=r"^cor_[0-9a-f]{32}$")]


class FrozenModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        validate_default=True,
        populate_by_name=True,
    )


class StageName(str, Enum):
    EXTRACTION = "extraction"
    REASONING = "reasoning"


class ExecutionStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCESS = "success"
    TIMEOUT = "timeout"
    RATE_LIMITED = "rate_limited"
    PROVIDER_ERROR = "provider_error"
    INVALID_OUTPUT = "invalid_output"
    REFUSAL = "refusal"
    TRUNCATED = "truncated"
    CANCELLED = "cancelled"
    AMBIGUOUS = "ambiguous"


class ExecutionDisposition(str, Enum):
    SUCCESS = "success"
    SAFE_RETRYABLE = "safe_retryable"
    AMBIGUOUS = "ambiguous"
    TERMINAL = "terminal"


class ValidationState(str, Enum):
    NOT_RUN = "not_run"
    PASSED = "passed"
    FAILED = "failed"


class ArtifactScope(str, Enum):
    CASE = "case"
    REPOSITORY = "repository"


class InputArtifact(FrozenModel):
    role: str
    scope: ArtifactScope
    relative_path: str
    media_type: str
    size_bytes: int = Field(ge=0)
    sha256: HashValue
    revision: HashValue

    @field_validator("relative_path")
    @classmethod
    def relative_safe_path(cls, value: str) -> str:
        parts = value.replace("\\", "/").split("/")
        if not value or value.startswith("/") or ".." in parts:
            raise ValueError("relative_path must stay inside its declared scope")
        return value


class OrderedMedia(FrozenModel):
    position: int = Field(ge=1)
    relative_path: str
    media_type: str
    size_bytes: int = Field(ge=0)
    sha256: HashValue
    revision: HashValue

    @field_validator("relative_path")
    @classmethod
    def relative_safe_path(cls, value: str) -> str:
        parts = value.replace("\\", "/").split("/")
        if not value or value.startswith("/") or ".." in parts:
            raise ValueError("relative_path must stay inside the case")
        return value


class GenerationRequirements(FrozenModel):
    response_format: Literal["json_object"] = "json_object"
    temperature: float | None = Field(
        default=0.0, ge=0, le=2,
        description="Legacy v1 zero/None means no override (execution-profile policy "
                    "legacy_zero_unspecified/v1). Nonzero overrides must match a supported "
                    "configured provider value or be rejected before dispatch.",
    )
    max_output_tokens: int | None = Field(default=None, gt=0)
    timeout_seconds: float = Field(default=120.0, gt=0)


class LLMRequest(FrozenModel):
    schema_id: Literal["agro.llm.request/v1.0"] = Field(
        default="agro.llm.request/v1.0", alias="schema"
    )
    request_id: RequestId
    idempotency_key: Annotated[
        str, StringConstraints(pattern=r"^idem_[0-9a-f]{64}$")
    ]
    case_id: str
    case_revision: HashValue
    stage: StageName
    prompt_id: str
    prompt_version: str
    prompt_path: str
    prompt_hash: HashValue
    input_artifacts: tuple[InputArtifact, ...]
    ordered_media: tuple[OrderedMedia, ...]
    input_manifest_hash: HashValue
    expected_output_schema: str
    generation: GenerationRequirements
    attempt_number: int = Field(ge=1)
    created_at: datetime

    @field_validator("created_at")
    @classmethod
    def timestamp_has_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("created_at must include timezone")
        return value

    @model_validator(mode="after")
    def media_positions_are_contiguous(self):
        positions = [item.position for item in self.ordered_media]
        if positions != list(range(1, len(positions) + 1)):
            raise ValueError("ordered_media positions must be contiguous and start at one")
        return self


class TokenUsage(FrozenModel):
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)
    cached_input_tokens: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def total_is_consistent_when_complete(self):
        if (
            self.input_tokens is not None
            and self.output_tokens is not None
            and self.total_tokens is not None
            and self.total_tokens < self.input_tokens + self.output_tokens
        ):
            raise ValueError("total_tokens cannot be less than input plus output")
        return self


class ValidationResult(FrozenModel):
    structural: ValidationState = ValidationState.NOT_RUN
    semantic: ValidationState = ValidationState.NOT_RUN
    errors: tuple[str, ...] = ()


class NormalizedHypothesisRow(FrozenModel):
    original_index: int = Field(ge=0)
    name: str
    probability: int = Field(ge=0, le=100)
    row_sha256: HashValue


class HypothesisOrderEvidence(FrozenModel):
    object_index: int = Field(ge=0)
    object_label: str
    before: tuple[NormalizedHypothesisRow, ...]
    after: tuple[NormalizedHypothesisRow, ...]


class NormalizationProvenance(FrozenModel):
    schema_id: Literal["agro.llm.normalization/v1.0"] = Field(
        default="agro.llm.normalization/v1.0", alias="schema"
    )
    stage: Literal[StageName.REASONING]
    transformation_type: Literal["hypothesis_probability_ordering"] = (
        "hypothesis_probability_ordering"
    )
    # 2.0: «не определено» – последняя строка при любом весе, сортируются
    # только настоящие версии (CLAUDE.md, правило 4; AUDIT.md, В2).
    transformation_version: Literal["2.0"] = "2.0"
    target_field: Literal["objects[].versions"] = "objects[].versions"
    sort_key: Literal["p"] = "p"
    sort_direction: Literal["descending"] = "descending"
    undetermined_position: Literal["last"] = "last"
    tie_breaker: Literal["stable_provider_order"] = "stable_provider_order"
    changed: bool
    semantic_values_changed: Literal[False] = False
    input_sha256: HashValue
    output_sha256: HashValue
    objects: tuple[HypothesisOrderEvidence, ...]


class AttemptProvenance(FrozenModel):
    prompt_id: str
    prompt_version: str
    prompt_hash: HashValue
    input_manifest_hash: HashValue
    case_revision: HashValue
    request_snapshot_reference: str


class LLMAttempt(FrozenModel):
    schema_id: Literal["agro.llm.attempt/v1.0"] = Field(
        default="agro.llm.attempt/v1.0", alias="schema"
    )
    attempt_id: AttemptId
    request_id: RequestId
    attempt_number: int = Field(ge=1)
    status: ExecutionStatus
    execution_disposition: ExecutionDisposition
    provider: str
    model: str
    started_at: datetime | None = None
    finished_at: datetime | None = None
    latency_ms: float | None = Field(default=None, ge=0)
    usage: TokenUsage | None = None
    error_category: str | None = None
    error_message: str | None = None
    raw_provider_response_reference: str | None = None
    raw_structured_output_reference: str | None = None
    normalized_output_reference: str | None = None
    normalization_provenance_reference: str | None = None
    output_artifact_reference: str | None = None
    accepted_artifact_reference: str | None = None
    validation: ValidationResult
    provenance: AttemptProvenance

    @model_validator(mode="after")
    def lifecycle_fields_match_status(self):
        if self.status == ExecutionStatus.PENDING:
            if self.started_at is not None or self.finished_at is not None or self.latency_ms is not None:
                raise ValueError("pending attempt cannot have timing values")
            return self
        if self.started_at is None or self.started_at.tzinfo is None:
            raise ValueError("started attempt requires a timezone-aware started_at")
        if self.status == ExecutionStatus.RUNNING:
            if self.finished_at is not None or self.latency_ms is not None:
                raise ValueError("running attempt cannot have completion timing")
            return self
        if self.finished_at is None or self.finished_at.tzinfo is None or self.latency_ms is None:
            raise ValueError("finished attempt requires completion timing")
        if self.finished_at < self.started_at:
            raise ValueError("finished_at cannot precede started_at")
        return self


class ResultProvenance(FrozenModel):
    provider: str
    model: str
    provider_request_id: str | None = None
    usage: TokenUsage | None = None
    prompt_id: str
    prompt_version: str
    prompt_hash: HashValue
    input_manifest_hash: HashValue
    case_revision: HashValue
    attempt_number: int = Field(ge=1)
    completed_at: datetime


class LLMResult(FrozenModel):
    schema_id: Literal["agro.llm.result/v1.0"] = Field(
        default="agro.llm.result/v1.0", alias="schema"
    )
    request_id: RequestId
    attempt_id: AttemptId
    status: ExecutionStatus
    execution_disposition: ExecutionDisposition
    output_schema_id: str
    validated_structured_output: dict[str, Any] | None = None
    output_sha256: HashValue | None = None
    output_artifact_reference: str | None = None
    accepted_artifact_reference: str | None = None
    raw_structured_output_reference: str | None = None
    normalized_output_reference: str | None = None
    normalization_provenance_reference: str | None = None
    validation: ValidationResult
    error_category: str | None = None
    error_message: str | None = None
    provenance: ResultProvenance

    @model_validator(mode="after")
    def successful_result_has_validated_output(self):
        if self.status == ExecutionStatus.SUCCESS:
            if self.execution_disposition != ExecutionDisposition.SUCCESS:
                raise ValueError("success requires successful execution disposition")
            if self.validated_structured_output is None or self.output_sha256 is None:
                raise ValueError("success requires validated output and its hash")
            if self.output_artifact_reference is None or self.accepted_artifact_reference is None:
                raise ValueError("success requires immutable and accepted artifact references")
            if self.validation.structural != ValidationState.PASSED:
                raise ValueError("success requires structural validation")
            if self.validation.semantic != ValidationState.PASSED:
                raise ValueError("success requires semantic validation")
        return self


class RetryPolicy(FrozenModel):
    max_attempts: int = Field(default=1, ge=1, le=5)
    retryable_dispositions: tuple[ExecutionDisposition, ...] = (
        ExecutionDisposition.SAFE_RETRYABLE,
    )

    @model_validator(mode="after")
    def retry_set_has_only_failures(self):
        forbidden = {
            ExecutionDisposition.SUCCESS,
            ExecutionDisposition.AMBIGUOUS,
            ExecutionDisposition.TERMINAL,
        }
        if forbidden.intersection(self.retryable_dispositions):
            raise ValueError("only definitely-not-executed outcomes may be retried")
        return self

    def allows(self, disposition: ExecutionDisposition, attempts_used: int) -> bool:
        return (
            attempts_used < self.max_attempts
            and disposition in self.retryable_dispositions
        )


class HumanCorrection(FrozenModel):
    schema_id: Literal["agro.llm.human_correction/v1.0"] = Field(
        default="agro.llm.human_correction/v1.0", alias="schema"
    )
    correction_id: CorrectionId
    case_id: str
    stage: StageName
    source_request_id: RequestId
    source_attempt_id: AttemptId
    actor: str = Field(min_length=1)
    note: str | None = None
    created_at: datetime
    source_artifact_sha256: HashValue
    corrected_artifact_sha256: HashValue
    source_artifact_reference: str
    corrected_artifact_reference: str
    active_artifact_reference: str


def model_payload(model: BaseModel) -> dict[str, Any]:
    """Return the canonical JSON-ready representation used by storage."""
    return model.model_dump(mode="json", by_alias=True)
