"""Frozen, provider neutral wire contracts for the A to B boundary."""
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

from llm_execution.contracts import (
    ExecutionStatus,
    GenerationRequirements,
    StageName,
    TokenUsage,
    ValidationResult,
)


HashValue = Annotated[str, StringConstraints(pattern=r"^sha256:[0-9a-f]{64}$")]
JobId = Annotated[str, StringConstraints(pattern=r"^job_[0-9a-f]{32}$")]
CorrelationId = Annotated[str, StringConstraints(pattern=r"^corr_[0-9a-f]{32}$")]
Nonce = Annotated[str, StringConstraints(pattern=r"^nonce_[0-9a-f]{32}$")]
IdempotencyKey = Annotated[str, StringConstraints(pattern=r"^idem_[0-9a-f]{64}$")]
Signature = Annotated[str, StringConstraints(pattern=r"^hmac-sha256:[0-9a-f]{64}$")]


class FrozenModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        validate_default=True,
        populate_by_name=True,
    )


class RemoteJobStatus(str, Enum):
    CREATED = "created"
    SENT = "sent"
    ACCEPTED_BY_B = "accepted_by_b"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    EXPIRED = "expired"
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    UNKNOWN_AMBIGUOUS = "unknown_ambiguous"


class MediaSlot(str, Enum):
    PAPER = "paper"
    FIELD = "field"
    ROW = "row"
    PLANT = "plant"
    CLOSE = "close"
    BACK = "back"
    SPLIT = "split"
    RULER = "ruler"
    FRAME = "frame"
    OTHER = "other"


class SanitizedArtifactV1(FrozenModel):
    position: int = Field(ge=1)
    role: str = Field(min_length=1, max_length=40)
    media_type: Literal["text/plain", "application/json"]
    content_base64: str = Field(min_length=1)
    size_bytes: int = Field(ge=0)
    sha256: HashValue
    sanitized: Literal[True] = True
    sanitizer_version: str = Field(min_length=1, max_length=80)


class SanitizedMediaV1(FrozenModel):
    position: int = Field(ge=1)
    slot: MediaSlot
    media_type: Literal["image/jpeg"]
    content_base64: str = Field(min_length=1)
    size_bytes: int = Field(gt=0)
    sha256: HashValue
    sanitized: Literal[True] = True
    sanitizer_version: Literal["pillow-reencode-v1"] = "pillow-reencode-v1"


class RemoteLLMJobV1(FrozenModel):
    schema_id: Literal["agro.remote_llm.job/v1.0"] = Field(
        default="agro.remote_llm.job/v1.0", alias="schema"
    )
    protocol_version: Literal["1.0"] = "1.0"
    job_id: JobId
    correlation_id: CorrelationId
    stage: StageName
    prompt_id: str = Field(min_length=1)
    prompt_version: str = Field(min_length=1)
    prompt_hash: HashValue
    expected_output_schema: str = Field(min_length=1)
    input_artifacts: tuple[SanitizedArtifactV1, ...]
    ordered_media: tuple[SanitizedMediaV1, ...]
    generation: GenerationRequirements
    attempt_number: int = Field(default=1, ge=1)
    created_at: datetime
    expires_at: datetime
    idempotency_key: IdempotencyKey
    payload_sha256: HashValue
    request_checksum: HashValue

    @field_validator("created_at", "expires_at")
    @classmethod
    def timestamps_have_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("wire timestamps must include timezone")
        return value

    @model_validator(mode="after")
    def manifest_and_lifetime_are_consistent(self):
        if self.expires_at <= self.created_at:
            raise ValueError("expires_at must be later than created_at")
        artifact_positions = [item.position for item in self.input_artifacts]
        if artifact_positions != list(range(1, len(artifact_positions) + 1)):
            raise ValueError("artifact positions must be contiguous and start at one")
        media_positions = [item.position for item in self.ordered_media]
        if media_positions != list(range(1, len(media_positions) + 1)):
            raise ValueError("media positions must be contiguous and start at one")
        roles = [item.role for item in self.input_artifacts]
        if self.stage == StageName.EXTRACTION:
            if roles not in (["intake"], ["intake", "transcript"]):
                raise ValueError("extraction accepts intake and optional transcript only")
            if not self.ordered_media:
                raise ValueError("extraction requires sanitized media")
        else:
            allowed = ["extraction", "score", "cropcalc"]
            if roles not in (allowed, allowed + ["refbook"]):
                raise ValueError("reasoning input roles or order are invalid")
            if self.ordered_media:
                raise ValueError("reasoning must not receive media")
        return self


class RemoteResultProvenanceV1(FrozenModel):
    provider: str = Field(min_length=1)
    model: str = Field(min_length=1)
    provider_request_id: str | None = None
    prompt_id: str = Field(min_length=1)
    prompt_version: str = Field(min_length=1)
    prompt_hash: HashValue
    b_input_manifest_hash: HashValue
    attempt_number: int = Field(ge=1)
    completed_at: datetime
    usage: TokenUsage | None = None


class RemoteLLMResultV1(FrozenModel):
    schema_id: Literal["agro.remote_llm.result/v1.0"] = Field(
        default="agro.remote_llm.result/v1.0", alias="schema"
    )
    protocol_version: Literal["1.0"] = "1.0"
    job_id: JobId
    correlation_id: CorrelationId
    request_checksum: HashValue
    status: RemoteJobStatus
    attempt_status: ExecutionStatus
    output_schema_id: str = Field(min_length=1)
    validated_structured_output: dict[str, Any] | None = None
    output_sha256: HashValue | None = None
    validation: ValidationResult
    error_category: str | None = None
    provenance: RemoteResultProvenanceV1
    started_at: datetime
    finished_at: datetime
    result_checksum: HashValue

    @model_validator(mode="after")
    def success_has_validated_output(self):
        if self.finished_at < self.started_at:
            raise ValueError("finished_at cannot precede started_at")
        if self.status == RemoteJobStatus.SUCCEEDED:
            if self.attempt_status != ExecutionStatus.SUCCESS:
                raise ValueError("succeeded result requires a successful attempt")
            if self.validated_structured_output is None or self.output_sha256 is None:
                raise ValueError("succeeded result requires validated output and hash")
        elif self.validated_structured_output is not None:
            raise ValueError("non-success result cannot carry structured output")
        return self


class SignedEnvelopeV1(FrozenModel):
    schema_id: Literal["agro.remote_llm.signed_envelope/v1.0"] = Field(
        default="agro.remote_llm.signed_envelope/v1.0", alias="schema"
    )
    protocol_version: Literal["1.0"] = "1.0"
    direction: Literal["a_to_b", "b_to_a"]
    payload_type: Literal["remote_job", "remote_result"]
    key_id: str = Field(pattern=r"^[A-Za-z0-9_.:-]{1,64}$")
    nonce: Nonce
    issued_at: datetime
    expires_at: datetime
    payload_sha256: HashValue
    payload: dict[str, Any]
    signature: Signature

    @model_validator(mode="after")
    def envelope_lifetime_is_valid(self):
        if self.expires_at <= self.issued_at:
            raise ValueError("envelope expires_at must be later than issued_at")
        return self


class AJobMappingV1(FrozenModel):
    schema_id: Literal["agro.remote_llm.a_mapping/v1.0"] = Field(
        default="agro.remote_llm.a_mapping/v1.0", alias="schema"
    )
    job_id: JobId
    correlation_id: CorrelationId
    local_case_id: str = Field(min_length=1)
    local_case_revision: HashValue
    local_request_id: str = Field(pattern=r"^req_[0-9a-f]{32}$")
    local_input_manifest_hash: HashValue
    stage: StageName
    expected_output_schema: str
    remote_request_checksum: HashValue
    idempotency_key: IdempotencyKey
    created_at: datetime
    expires_at: datetime


class AJobEventV1(FrozenModel):
    schema_id: Literal["agro.remote_llm.a_event/v1.0"] = Field(
        default="agro.remote_llm.a_event/v1.0", alias="schema"
    )
    sequence: int = Field(ge=1)
    job_id: JobId
    status: RemoteJobStatus
    occurred_at: datetime
    result_checksum: HashValue | None = None
