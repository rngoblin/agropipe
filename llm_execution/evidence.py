"""Content-minimized execution evidence, separate from legacy result wire data."""
import copy
import hashlib
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal, get_args

from pydantic import Field, model_validator
from .contracts import FrozenModel, HashValue, StageName, RequestId, AttemptId
from .storage import canonical_json_bytes
from .usage import CanonicalUsage, ServiceTier


def digest(value):
    return 'sha256:' + hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def text_digest(value):
    return 'sha256:' + hashlib.sha256(value.encode('utf-8')).hexdigest()


class ExecutionProfile(FrozenModel):
    schema_id: Literal['agro.llm.execution_profile/v1.0'] = 'agro.llm.execution_profile/v1.0'
    profile_id: str
    provider: str
    stage: StageName
    requested_model: str | None = None  # A has no model override.
    configured_model: str
    sdk_name: str | None
    sdk_version: str | None
    sdk_installed_version: str | None = None
    client_mode: Literal['native', 'injected', 'none'] = 'none'
    adapter_sha256: HashValue
    requested_max_output_tokens: int | None = Field(gt=0)
    configured_max_output_tokens: int | None = Field(gt=0)
    effective_max_output_tokens: int | None = Field(gt=0)
    requested_timeout_seconds: float = Field(gt=0, allow_inf_nan=False)
    configured_timeout_seconds: float | None
    effective_timeout_seconds: float = Field(gt=0, allow_inf_nan=False)
    sdk_timeout_seconds: float | None
    retry_max_attempts: int = Field(ge=1, le=5)
    retryable_dispositions: tuple[str, ...]
    sdk_max_retries: Literal[0] = 0
    reasoning_mode: str | None = None
    reasoning_effort: str | None = None
    requested_temperature: float | None
    effective_temperature: float | None = None
    temperature_policy: Literal['legacy_zero_unspecified/v1'] = 'legacy_zero_unspecified/v1'
    output_schema_id: str
    output_schema_sha256: HashValue
    output_schema_mode: str
    prompt_id: str
    prompt_version: str
    prompt_sha256: HashValue
    image_detail: str | None = None
    store: bool | None = None
    stream: bool = False
    truncation: str | None = None

    @property
    def sha256(self):
        return digest(self.model_dump(mode='json', by_alias=True))


@dataclass(frozen=True)
class PreparedExecution:
    profile: ExecutionProfile
    provider: object
    request: object
    inputs: object

    def execute(self):
        return self.provider.execute(self.request, self.inputs)


def prepare_execution(provider, request, inputs, retry_policy, *, profile_id=None):
    # Copy the configuration, not SDK clients/locks/capacity pools. Config drift
    # on the long-lived provider cannot alter this attempt after binding.
    bound = copy.copy(provider) if hasattr(provider, "config") else provider
    if hasattr(provider, 'config'):
        bound.config = copy.deepcopy(provider.config)
    settings = bound.execution_settings(request, inputs) if hasattr(bound, 'execution_settings') else {}
    from artifact_contracts import ExtractionV2, ReasoningV2
    schema = (ExtractionV2 if request.stage == StageName.EXTRACTION else ReasoningV2).model_json_schema(by_alias=True)
    profile = ExecutionProfile(
        profile_id=profile_id or provider.provider_name + ':' + request.stage.value + ':v1',
        provider=provider.provider_name, stage=request.stage, configured_model=bound.model_name,
        sdk_name=None, sdk_version=None,
        adapter_sha256=text_digest(Path(__import__(type(provider).__module__, fromlist=['']).__file__).read_text()),
        requested_max_output_tokens=request.generation.max_output_tokens,
        configured_max_output_tokens=None, effective_max_output_tokens=None,
        requested_timeout_seconds=request.generation.timeout_seconds,
        configured_timeout_seconds=None, effective_timeout_seconds=request.generation.timeout_seconds,
        sdk_timeout_seconds=None, retry_max_attempts=retry_policy.max_attempts,
        retryable_dispositions=tuple(x.value for x in retry_policy.retryable_dispositions),
        requested_temperature=request.generation.temperature,
        output_schema_id=request.expected_output_schema, output_schema_sha256=digest(schema),
        output_schema_mode='local_validation', prompt_id=request.prompt_id,
        prompt_version=request.prompt_version, prompt_sha256=request.prompt_hash,
    )
    if settings.get('sdk_name'):
        from importlib.metadata import version, PackageNotFoundError
        try:
            settings['sdk_installed_version'] = version(settings['sdk_name'])
        except PackageNotFoundError:
            settings['sdk_installed_version'] = None
    profile = ExecutionProfile.model_validate({**profile.model_dump(), **settings})
    return PreparedExecution(profile, bound, request, inputs)


class Transformation(FrozenModel):
    transformation_id: Literal['STRIP_MARKDOWN_FENCE', 'STABLE_HYPOTHESIS_ORDER']
    version: str
    before_sha256: HashValue
    after_sha256: HashValue
    semantic_values_changed: Literal[False] = False


# Existing adapter/executor categories only; never provider error prose.
FailureCategory = Literal[
    'ambiguous_connection_failure',
    'ambiguous_provider_5xx',
    'ambiguous_provider_timeout',
    'ambiguous_rate_limit_after_generation',
    'ambiguous_unexpected_provider_error',
    'ambiguous_unexpected_response_status',
    'ambiguous_unexpected_stop_reason',
    'ambiguous_provider_failed_response',
    'authentication_failure',
    'connect_failure_before_send',
    'content_policy_block',
    'invalid_structured_output_schema',
    'malformed_provider_response',
    'output_incomplete',
    'permission_or_model_unavailable',
    'provider_cancelled',
    'provider_capacity_exhausted',
    'provider_input_rejected',
    'provider_model_mismatch',
    'provider_quota_unavailable',
    'provider_refusal',
    'provider_request_rejected',
    'rate_limit_before_inference',
    'stale_case_revision',
    'artifact_conflict',
    'local_preflight_failure',
    'invalid_json',
    'structural_validation',
    'semantic_validation',
    'normalization',
    'ambiguous_timeout_after_provider_call',
    'ambiguous_provider_exception',
    'timeout',
    'output_truncated',
    'rate_limit_before_execution',
    'provider_failure',
]
KNOWN_FAILURE_CATEGORIES = frozenset(get_args(FailureCategory))


class Telemetry(FrozenModel):
    schema_id: Literal['agro.llm.telemetry/v1.0'] = 'agro.llm.telemetry/v1.0'
    job_id: str | None = Field(default=None, pattern=r'^job_[0-9a-f]{32}$')
    request_id: RequestId
    attempt_id: AttemptId
    attempt_number: int = Field(ge=1)
    stage: StageName
    profile: ExecutionProfile | None
    execution_profile_sha256: HashValue | None
    input_manifest_sha256: HashValue
    validator_sha256: HashValue
    created_at: datetime
    dispatched_at: datetime | None
    completed_at: datetime | None = None
    phase: Literal['running', 'completed', 'late'] = 'completed'
    status: Literal['running', 'success', 'timeout', 'rate_limited', 'provider_error',
                    'invalid_output', 'refusal', 'truncated', 'cancelled', 'ambiguous']
    disposition: Literal['success', 'safe_retryable', 'ambiguous', 'terminal']
    failure_category: FailureCategory | None = None
    failure_layer: Literal['preflight', 'provider', 'parse', 'structural', 'normalization', 'semantic', 'publication'] | None = None
    client_request_id: str | None = None
    provider_http_request_id: str | None = None
    provider_response_id: str | None = None
    returned_model: str | None = None
    provider_status: str | None = None
    requested_service_tier: ServiceTier | None = None
    actual_service_tier: ServiceTier | None = None
    queue_ms: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    provider_ms: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    validation_ms: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    total_ms: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    raw_sha256: HashValue | None = None
    raw_byte_length: int | None = Field(default=None, ge=0)
    normalized_sha256: HashValue | None = None
    normalization_changed: bool = False
    transformations: tuple[Transformation, ...] = Field(default=(), max_length=2)
    structural: Literal['not_run', 'passed', 'failed'] = 'not_run'
    semantic: Literal['not_run', 'passed', 'failed'] = 'not_run'
    rule_ids: tuple[str, ...] = Field(default=(), max_length=1)
    usage: CanonicalUsage | None = None

    @model_validator(mode='after')
    def consistent_binding(self):
        expected = self.profile.sha256 if self.profile is not None else None
        if self.execution_profile_sha256 != expected:
            raise ValueError('telemetry profile digest mismatch')
        if self.profile is not None and self.profile.stage != self.stage:
            raise ValueError('telemetry profile stage mismatch')
        if not self.transformations and self.raw_sha256 != self.normalized_sha256:
            raise ValueError('output changed without transformation evidence')
        if self.normalization_changed != bool(self.transformations):
            raise ValueError('telemetry normalization evidence mismatch')
        return self


def validator_digest():
    root = Path(__file__).resolve().parent.parent
    files = ('artifact_contracts.py', 'llm_execution/stages.py', 'llm_execution/normalization.py',
             'extraction/CHECK_EXTRACTION.py', 'reasoning/CHECK_REASONING.py', 'version_rows.py')
    return digest({name: text_digest((root/name).read_text()) for name in files})


class RoutedTelemetry(Telemetry):
    schema_id: Literal['agro.llm.telemetry/v1.1'] = 'agro.llm.telemetry/v1.1'
    route_id: str = Field(pattern=r'^[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,63}$')


def parse_telemetry(value):
    if isinstance(value, (bytes, str)):
        import json
        value = json.loads(value)
    cls = RoutedTelemetry if value.get('schema_id') == 'agro.llm.telemetry/v1.1' else Telemetry
    return cls.model_validate(value)
