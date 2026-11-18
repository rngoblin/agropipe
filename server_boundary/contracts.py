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
ClearanceId = Annotated[str, StringConstraints(pattern=r"^clearance_[0-9a-f]{32}$")]
SafePrivacyCode = Annotated[
    str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")
]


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
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    decoded_pixels: int = Field(gt=0)
    decoded_memory_bytes: int = Field(gt=0)
    sanitized: Literal[True] = True
    sanitizer_version: Literal["pillow-jpeg-reencode-v2"] = "pillow-jpeg-reencode-v2"


class OutboundBundleManifestV1(FrozenModel):
    schema_id: Literal["agro.outbound-bundle/v1.0"] = Field(
        default="agro.outbound-bundle/v1.0", alias="schema"
    )
    stage: StageName
    source_revision_hash: HashValue
    privacy_policy_version: Literal["agro.privacy/v1.0"] = "agro.privacy/v1.0"
    sanitizer_versions: tuple[str, ...] = Field(min_length=1)
    text_artifact_hashes: tuple[HashValue, ...]
    media_hashes: tuple[HashValue, ...]
    created_at: datetime
    bundle_sha256: HashValue

    @field_validator("created_at")
    @classmethod
    def bundle_timestamp_has_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("bundle timestamp must include timezone")
        return value


class PrivacyClearanceProofV1(FrozenModel):
    schema_id: Literal["agro.privacy-clearance-proof/v1.0"] = Field(
        default="agro.privacy-clearance-proof/v1.0", alias="schema"
    )
    clearance_id: ClearanceId
    bundle_sha256: HashValue
    policy_version: Literal["agro.privacy/v1.0"] = "agro.privacy/v1.0"
    result: Literal["cleared"] = "cleared"
    review_type: Literal["automated-only", "human-reviewed", "owner-test-automated", "client-policy-automated"]
    text_artifact_hashes: tuple[HashValue, ...]
    media_hashes: tuple[HashValue, ...]
    clearance_sha256: HashValue


class OutboundBundleV1(FrozenModel):
    manifest: OutboundBundleManifestV1
    input_artifacts: tuple[SanitizedArtifactV1, ...]
    ordered_media: tuple[SanitizedMediaV1, ...]


class PrivacyClearanceRecordV1(FrozenModel):
    schema_id: Literal["agro.privacy-clearance/v1.0"] = Field(
        default="agro.privacy-clearance/v1.0", alias="schema"
    )
    clearance_id: ClearanceId
    bundle_sha256: HashValue
    policy_version: Literal["agro.privacy/v1.0"] = "agro.privacy/v1.0"
    actor: str = Field(min_length=1, max_length=160)
    cleared_at: datetime
    result: Literal["cleared"] = "cleared"
    review_type: Literal["automated-only", "human-reviewed", "owner-test-automated", "client-policy-automated"]
    text_artifact_hashes: tuple[HashValue, ...]
    media_hashes: tuple[HashValue, ...]
    note: str | None = Field(default=None, max_length=1000)
    public_proof: PrivacyClearanceProofV1

    @field_validator("cleared_at")
    @classmethod
    def clearance_timestamp_has_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("clearance timestamp must include timezone")
        return value


class RemoteLLMJobV1(FrozenModel):
    schema_id: Literal["agro.remote_llm.job/v1.1"] = Field(
        default="agro.remote_llm.job/v1.1", alias="schema"
    )
    protocol_version: Literal["1.1"] = "1.1"
    job_id: JobId
    correlation_id: CorrelationId
    stage: StageName
    prompt_id: str = Field(min_length=1)
    prompt_version: str = Field(min_length=1)
    prompt_hash: HashValue
    expected_output_schema: str = Field(min_length=1)
    outbound_bundle: OutboundBundleManifestV1
    privacy_clearance: PrivacyClearanceProofV1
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
        if tuple(item.sha256 for item in self.input_artifacts) != self.outbound_bundle.text_artifact_hashes:
            raise ValueError("bundle text artifact manifest does not match job content")
        if tuple(item.sha256 for item in self.ordered_media) != self.outbound_bundle.media_hashes:
            raise ValueError("bundle media manifest does not match job content")
        if self.privacy_clearance.bundle_sha256 != self.outbound_bundle.bundle_sha256:
            raise ValueError("privacy clearance does not bind the outbound bundle")
        if self.privacy_clearance.policy_version != self.outbound_bundle.privacy_policy_version:
            raise ValueError("privacy clearance policy does not match the outbound bundle")
        if self.privacy_clearance.text_artifact_hashes != self.outbound_bundle.text_artifact_hashes:
            raise ValueError("privacy clearance does not bind text artifacts")
        if self.privacy_clearance.media_hashes != self.outbound_bundle.media_hashes:
            raise ValueError("privacy clearance does not bind media")
        if self.ordered_media and self.privacy_clearance.review_type not in {
            "human-reviewed", "owner-test-automated", "client-policy-automated"
        }:
            raise ValueError("media requires human or scoped owner-test privacy clearance")
        if self.stage == StageName.EXTRACTION:
            if roles not in (["intake"], ["intake", "transcript"]):
                raise ValueError("extraction accepts intake and optional transcript only")
            if not self.ordered_media:
                raise ValueError("extraction requires sanitized media")
        else:
            allowed = ["extraction", "score", "cropcalc"]
            if roles not in (
                allowed, allowed + ["refbook"],
                allowed + ["treatment_history"],
                allowed + ["treatment_history", "refbook"],
            ):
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


class PrivacyFailureFindingV1(FrozenModel):
    """Content-free location of one rejected result privacy finding."""

    json_path: str = Field(pattern=r"^\$(?:\.[a-zA-Z_][a-zA-Z0-9_]*|\[\d+\]|\.\<key\>)*$")
    schema_field: str = Field(pattern=r"^(?:[a-zA-Z_][a-zA-Z0-9_]*|<key>)$")
    rule: SafePrivacyCode
    category: SafePrivacyCode
    stage: StageName
    value_type: Literal["string", "number", "boolean", "null", "array", "object"]
    value_length: int | None = Field(default=None, ge=0)
    value_sha256: HashValue


class PrivacyFailureEvidenceV1(FrozenModel):
    """Signed, durable diagnostics that can never contain the rejected text."""

    schema_id: Literal["agro.result-privacy-failure/v1.0"] = Field(
        default="agro.result-privacy-failure/v1.0", alias="schema"
    )
    stage: StageName
    output_schema_id: str = Field(min_length=1, max_length=120)
    finding_count: int = Field(ge=1)
    findings: tuple[PrivacyFailureFindingV1, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def count_matches_findings(self):
        if self.finding_count != len(self.findings):
            raise ValueError("privacy finding_count must match findings")
        return self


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
    privacy_failure: PrivacyFailureEvidenceV1 | None = None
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
        if self.status == RemoteJobStatus.UNKNOWN_AMBIGUOUS:
            if self.attempt_status != ExecutionStatus.AMBIGUOUS:
                raise ValueError("ambiguous result requires an ambiguous attempt")
        elif self.attempt_status == ExecutionStatus.AMBIGUOUS:
            raise ValueError("ambiguous attempt requires an ambiguous result status")
        if self.privacy_failure is not None:
            if self.status != RemoteJobStatus.FAILED:
                raise ValueError("privacy failure evidence requires a failed result")
            if not (self.error_category or "").startswith("result_privacy_rejected_"):
                raise ValueError("privacy failure evidence requires a privacy rejection")
            if self.privacy_failure.stage.value not in self.output_schema_id:
                raise ValueError("privacy failure stage does not match output schema")
        return self


class ALocalMediaBindingV1(FrozenModel):
    """A-only link between immutable local media and its provider-safe name."""

    position: int = Field(ge=1)
    canonical_filename: str = Field(
        pattern=r"^(?:paper|field|row|plant|close|back|split|ruler|frame|media_\d{3})\.jpg$"
    )
    local_relative_path: str = Field(min_length=1)
    local_sha256: HashValue
    sanitized_sha256: HashValue

    @field_validator("local_relative_path")
    @classmethod
    def local_path_stays_relative(cls, value: str) -> str:
        parts = value.replace("\\", "/").split("/")
        if value.startswith("/") or ".." in parts:
            raise ValueError("local media binding must stay inside the case")
        return value


class AAuthoritativeOutputBindingV1(FrozenModel):
    """Hashes both forms without confusing provider evidence with A output."""

    schema_id: Literal["agro.remote_llm.a_output_binding/v1.0"] = Field(
        default="agro.remote_llm.a_output_binding/v1.0", alias="schema"
    )
    job_id: JobId
    result_checksum: HashValue
    canonical_output_sha256: HashValue
    authoritative_output_sha256: HashValue
    media_binding_sha256: HashValue | None = None


class SignedEnvelopeV1(FrozenModel):
    schema_id: Literal["agro.remote_llm.signed_envelope/v1.0"] = Field(
        default="agro.remote_llm.signed_envelope/v1.0", alias="schema"
    )
    protocol_version: Literal["1.0"] = "1.0"
    direction: Literal["a_to_b", "b_to_a"]
    payload_type: Literal["remote_job", "remote_result", "reasoning_review"]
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
    expected_b_input_manifest_hash: HashValue | None = None
    media_bindings: tuple[ALocalMediaBindingV1, ...] = ()
    media_binding_sha256: HashValue | None = None
    stage: StageName
    expected_output_schema: str
    remote_request_checksum: HashValue
    outbound_bundle_sha256: HashValue
    privacy_clearance_id: ClearanceId
    idempotency_key: IdempotencyKey
    created_at: datetime
    expires_at: datetime

    @model_validator(mode="after")
    def media_bindings_are_ordered_and_complete(self):
        if not self.media_bindings:
            if self.media_binding_sha256 is not None:
                raise ValueError("empty media binding cannot declare a hash")
            return self
        positions = [item.position for item in self.media_bindings]
        if positions != list(range(1, len(positions) + 1)):
            raise ValueError("media binding positions must be contiguous")
        if len({item.canonical_filename for item in self.media_bindings}) != len(positions):
            raise ValueError("canonical media binding names must be unique")
        if len({item.local_relative_path for item in self.media_bindings}) != len(positions):
            raise ValueError("local media binding paths must be unique")
        local_basenames = [
            item.local_relative_path.replace("\\", "/").rsplit("/", 1)[-1]
            for item in self.media_bindings
        ]
        if len(set(local_basenames)) != len(positions):
            raise ValueError("local media binding basenames must be unique")
        if self.media_binding_sha256 is None:
            raise ValueError("media bindings require an immutable hash")
        return self


class AJobEventV1(FrozenModel):
    schema_id: Literal["agro.remote_llm.a_event/v1.0"] = Field(
        default="agro.remote_llm.a_event/v1.0", alias="schema"
    )
    sequence: int = Field(ge=1)
    job_id: JobId
    status: RemoteJobStatus
    occurred_at: datetime
    result_checksum: HashValue | None = None


# Explicit new wire versions. Legacy models remain byte-compatible readers.
from .route_contracts import RouteBinding

class RoutedJobV1(RemoteLLMJobV1):
    schema_id: Literal['agro.remote_llm.job/v1.2'] = Field(default='agro.remote_llm.job/v1.2', alias='schema')
    protocol_version: Literal['1.2'] = '1.2'
    route: RouteBinding

    @model_validator(mode='after')
    def route_stage_matches(self):
        if self.route.stage != self.stage:
            raise ValueError('route stage mismatch')
        return self


class PilotRoutedJobV1(RoutedJobV1):
    """Signed pilot identity; historical routed jobs remain byte-compatible."""
    schema_id: Literal['agro.remote_llm.job/v1.3'] = Field(default='agro.remote_llm.job/v1.3', alias='schema')
    protocol_version: Literal['1.3'] = '1.3'
    pilot_case_id: str = Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$')
    pilot_sender_commitment: HashValue

    @model_validator(mode='after')
    def pilot_identity_matches(self):
        from .first_case_budget import PROTECTED_CASE_ID, case_correlation
        if (self.pilot_case_id == PROTECTED_CASE_ID
                or self.correlation_id != case_correlation(self.pilot_case_id)
                or self.route.compatibility.job_protocol != '1.3'
                or self.attempt_number != 1):
            raise ValueError('pilot case/correlation/route identity mismatch')
        return self

class RoutedResultV1(RemoteLLMResultV1):
    schema_id: Literal['agro.remote_llm.result/v1.1'] = Field(default='agro.remote_llm.result/v1.1', alias='schema')
    protocol_version: Literal['1.1'] = '1.1'
    route: RouteBinding


def parse_remote_job(value):
    if isinstance(value, (str, bytes)):
        import json
        value = json.loads(value)
    schema = value.get('schema', value.get('schema_id'))
    cls = (PilotRoutedJobV1 if schema == 'agro.remote_llm.job/v1.3'
           else RoutedJobV1 if schema == 'agro.remote_llm.job/v1.2'
           else RemoteLLMJobV1)
    return cls.model_validate(value)


def parse_remote_result(value):
    if isinstance(value, (str, bytes)):
        import json
        value = json.loads(value)
    cls = RoutedResultV1 if value.get('schema',value.get('schema_id')) == 'agro.remote_llm.result/v1.1' else RemoteLLMResultV1
    return cls.model_validate(value)
