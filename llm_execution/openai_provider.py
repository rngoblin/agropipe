"""Server B-only OpenAI Responses API adapter.

The OpenAI SDK is imported lazily so the base Mock-only Server B profile does
not need the optional dependency.  No SDK object crosses this module boundary.
"""
from __future__ import annotations

from .usage import CanonicalUsage, ProviderTokenUsage

import base64
import json
import math
import re
import time
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Mapping

from artifact_contracts import ExtractionV2, ReasoningV2

from .deadlines import BoundedCalls, AttemptCapacityExceeded
from .contracts import ExecutionDisposition, LLMRequest, StageName, TokenUsage
from .providers import ProviderInputs, ProviderResponse, ProviderStatus
from .stages import STAGES


OPENAI_SDK_VERSION = "3.8.0"
_SAFE_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_SAFE_PROVIDER_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
_CANONICAL_MEDIA_NAME = re.compile(
    r"^(?:paper|field|row|plant|close|back|split|ruler|frame|img_[0-9]{2}|media_[0-9]{3})\.jpg$"
)
_REASONING_EFFORTS = frozenset(
    {"none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"}
)
_QUOTA_ERROR_CODES = frozenset(
    {
        "billing_hard_limit_reached",
        "credit_balance_exhausted",
        "insufficient_quota",
        "organization_spend_limit_exceeded",
        "organization_usage_limit_exceeded",
        "project_spend_limit_exceeded",
    }
)
_POLICY_ERROR_CODES = frozenset(
    {
        "bio_policy",
        "content_filter",
        "content_policy_violation",
        "image_content_policy_violation",
        "misalignment_policy_violation",
        "safety_block",
    }
)
_SCHEMA_MODELS = {
    StageName.EXTRACTION: ExtractionV2,
    StageName.REASONING: ReasoningV2,
}


class OpenAIProviderInputError(ValueError):
    """The provider-neutral input cannot safely form an OpenAI request."""


@dataclass(frozen=True)
class StageGeneration:
    """Потолок вывода и усилие одного прохода."""

    max_output_tokens: int
    reasoning_effort: str | None = None

    def __post_init__(self) -> None:
        if type(self.max_output_tokens) is not int or self.max_output_tokens < 16:
            raise ValueError("stage max output tokens must be at least 16")
        if (
            self.reasoning_effort is not None
            and self.reasoning_effort not in _REASONING_EFFORTS
        ):
            raise ValueError("stage reasoning effort is invalid")


@dataclass(frozen=True)
class OpenAIProviderConfig:
    api_key: str | None
    model: str
    timeout_seconds: float
    max_output_tokens: int
    sdk_margin_seconds: float = 0.0
    max_concurrent_calls: int = 2
    reasoning_effort: str | None = None
    temperature: float | None = None
    image_detail: str = "auto"
    # Потолок и усилие задаются на каждый проход отдельно: у извлечения и
    # рассуждения разные аппетиты (замер 2026-09-16). Пусто – оба прохода
    # идут на общих значениях выше.
    stage_generation: Mapping[str, StageGeneration] | None = None

    def for_stage(self, stage: StageName | str) -> StageGeneration:
        if self.stage_generation:
            configured = self.stage_generation.get(StageName(stage).value)
            if configured is not None:
                return configured
        return StageGeneration(
            max_output_tokens=self.max_output_tokens,
            reasoning_effort=self.reasoning_effort,
        )

    def __post_init__(self) -> None:
        if self.image_detail not in {"auto", "low", "high"}:
            raise ValueError("invalid image detail")
        if type(self.max_concurrent_calls) is not int or not 1 <= self.max_concurrent_calls <= 2:
            raise ValueError("provider concurrency must be one or two")
        if self.api_key is not None and not self.api_key.strip():
            raise ValueError("OpenAI API key cannot be blank")
        if not _SAFE_IDENTIFIER.fullmatch(self.model):
            raise ValueError("OpenAI model identifier is invalid")
        if not math.isfinite(self.timeout_seconds) or self.timeout_seconds <= 0:
            raise ValueError("OpenAI timeout must be finite and positive")
        if not math.isfinite(self.sdk_margin_seconds) or not 0 <= self.sdk_margin_seconds < self.timeout_seconds:
            raise ValueError("SDK margin must fit inside provider timeout")
        if self.max_output_tokens < 16:
            raise ValueError("OpenAI max output tokens must be at least 16")
        if (
            self.reasoning_effort is not None
            and self.reasoning_effort not in _REASONING_EFFORTS
        ):
            raise ValueError("OpenAI reasoning effort is invalid")
        if self.temperature is not None and (
            not math.isfinite(self.temperature) or not 0 <= self.temperature <= 2
        ):
            raise ValueError("OpenAI temperature must be between 0 and 2")


def _schema_node(node: Any) -> Any:
    """Convert Pydantic JSON Schema to the strict Responses API dialect."""
    if isinstance(node, list):
        return [_schema_node(item) for item in node]
    if not isinstance(node, dict):
        return node

    converted: dict[str, Any] = {}
    for key, value in node.items():
        if key == "default":
            continue
        if key == "ge":
            converted["minimum"] = value
            continue
        if key == "le":
            converted["maximum"] = value
            continue
        converted[key] = _schema_node(value)

    properties = converted.get("properties")
    if isinstance(properties, dict):
        converted["required"] = list(properties)
        converted["additionalProperties"] = False
    return converted


def structured_output_schema(stage: StageName | str) -> dict[str, Any]:
    """Return the current domain model expressed in OpenAI's strict dialect."""
    stage = StageName(stage)
    schema = _schema_node(_SCHEMA_MODELS[stage].model_json_schema(by_alias=True))
    if schema.get("type") != "object" or "anyOf" in schema:
        raise RuntimeError("OpenAI structured output root must be a plain object")
    return schema


def _value(value: Any, name: str, default: Any = None) -> Any:
    if isinstance(value, dict):
        return value.get(name, default)
    return getattr(value, name, default)


def _safe_provider_id(value: Any) -> str | None:
    if isinstance(value, str) and _SAFE_PROVIDER_ID.fullmatch(value):
        return value
    return None


def _safe_code(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip().casefold().replace("-", "_")
    return normalized if re.fullmatch(r"[a-z][a-z0-9_]{0,63}", normalized) else None


def _exception_code(exc: BaseException) -> str | None:
    direct = _safe_code(getattr(exc, "code", None))
    if direct:
        return direct
    body = getattr(exc, "body", None)
    error = _value(body, "error", body)
    return _safe_code(_value(error, "code"))


def _exception_status(exc: BaseException) -> int | None:
    value = getattr(exc, "status_code", None)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _exception_payload(exc: BaseException) -> Any:
    # Native SDK status errors expose only the nested `error` as exc.body.
    # The already-read HTTP response can also contain usage/output evidence.
    # Inspect it locally; never persist the body or provider error prose.
    response = getattr(exc, "response", None)
    try:
        payload = response.json() if response is not None else None
    except (AttributeError, TypeError, ValueError):
        payload = None
    return payload if isinstance(payload, dict) else getattr(exc, "body", None)


def _generation_evidence(value: Any, *, depth: int = 0) -> bool:
    """Detect usage or generated output without persisting provider content."""
    if value is None or depth > 3:
        return False
    if isinstance(value, dict):
        if value.get("usage") is not None:
            return True
        if isinstance(value.get("output_text"), str) and value["output_text"]:
            return True
        if value.get("output"):
            return True
        return any(
            _generation_evidence(value.get(key), depth=depth + 1)
            for key in ("error", "response", "body")
            if key in value
        )
    if _value(value, "usage") is not None:
        return True
    output_text = _value(value, "output_text")
    if isinstance(output_text, str) and output_text:
        return True
    if _value(value, "output", ()):
        return True
    return any(
        _generation_evidence(_value(value, key), depth=depth + 1)
        for key in ("error", "response", "body")
        if _value(value, key) is not None
    )


def _usage(response: Any) -> TokenUsage | None:
    raw = _value(response, "usage")
    if raw is None:
        return None

    def token(name: str, source: Any = raw) -> int | None:
        value = _value(source, name)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return None
        return value

    details = _value(raw, "input_tokens_details")
    values = {
        "input_tokens": token("input_tokens"),
        "output_tokens": token("output_tokens"),
        "total_tokens": token("total_tokens"),
        "cached_input_tokens": token("cached_tokens", details),
    }
    total = token("input_tokens")
    cached = token("cached_tokens", details)
    output = token("output_tokens")
    reasoning = token("reasoning_tokens", _value(raw, "output_tokens_details"))
    canonical = dict(input_total_tokens=total,
        input_uncached_tokens=total-cached if total is not None and cached is not None else None,
        input_cache_read_tokens=cached,
        input_cache_write_tokens=token("cache_write_tokens", details),
        output_total_tokens=output, output_reasoning_tokens=reasoning,
        output_visible_tokens=output-reasoning if output is not None and reasoning is not None else None,
        input_partition="uncached_plus_read")
    try:
        return ProviderTokenUsage(**values, canonical=CanonicalUsage(**canonical))
    except ValueError:
        return None


def _safe_model_id(value: Any) -> str | None:
    """Return a persistable provider model identifier without substituting it."""
    if isinstance(value, str) and _SAFE_IDENTIFIER.fullmatch(value):
        return value
    return None


def _response_metadata(
    response: Any,
    image_count: int,
    *,
    requested_model: str,
) -> dict[str, Any]:
    provider_response_id = _safe_provider_id(_value(response, "id"))
    provider_request_id = _safe_provider_id(
        _value(response, "_request_id") or _value(response, "request_id")
    )
    returned_model = _safe_model_id(_value(response, "model"))
    metadata: dict[str, Any] = {
        "api": "responses",
        "image_count": image_count,
        "requested_model": requested_model,
        "returned_model": returned_model,
        "model_match": returned_model == requested_model,
        "response_status": _safe_code(_value(response, "status")) or "unknown",
        "store": False,
    }
    if provider_response_id:
        metadata["provider_response_id"] = provider_response_id
    if provider_request_id:
        metadata["provider_request_id"] = provider_request_id
    return metadata


def _refusal_present(response: Any) -> bool:
    for output in _value(response, "output", ()) or ():
        for content in _value(output, "content", ()) or ():
            if _value(content, "type") == "refusal":
                return True
    return False


def _output_text(response: Any) -> str | None:
    direct = _value(response, "output_text")
    if isinstance(direct, str) and direct:
        return direct
    parts = []
    for output in _value(response, "output", ()) or ():
        for content in _value(output, "content", ()) or ():
            if _value(content, "type") == "output_text":
                text = _value(content, "text")
                if isinstance(text, str):
                    parts.append(text)
    joined = "".join(parts)
    return joined or None


def _response_error_code(response: Any) -> str | None:
    return _safe_code(_value(_value(response, "error"), "code"))


def _incomplete_reason(response: Any) -> str | None:
    return _safe_code(_value(_value(response, "incomplete_details"), "reason"))


class OpenAIProvider:
    provider_name = "openai"

    def __init__(self, config: OpenAIProviderConfig, *, client: Any | None = None):
        self.config = config
        self._client_holder = [client]
        self._client_injected = client is not None
        self._bounded_calls = BoundedCalls(config.max_concurrent_calls)
        self._call_counter = [0]
        self.provider_durations_ms: list[float] = []

    @property
    def _client(self):
        return self._client_holder[0]

    @_client.setter
    def _client(self, value):
        self._client_holder[0] = value

    @property
    def calls(self):
        return self._call_counter[0]

    @calls.setter
    def calls(self, value):
        self._call_counter[0] = value

    @property
    def model_name(self) -> str:
        return self.config.model

    def _client_for_request(self, timeout_seconds: float) -> Any:
        client = self._client
        if client is None:
            if self.config.api_key is None:
                raise RuntimeError("OpenAI API key is missing")
            # Optional dependency: deliberately absent from the base Mock profile.
            from openai import OpenAI

            client = OpenAI(
                api_key=self.config.api_key,
                timeout=timeout_seconds,
                max_retries=0,
            )
            self._client = client
        with_options = getattr(client, "with_options", None)
        if callable(with_options):
            return with_options(timeout=timeout_seconds, max_retries=0)
        return client

    @staticmethod
    def _artifact_block(role: str, media_type: str, content: bytes) -> dict[str, str]:
        if media_type not in {"application/json", "text/plain"}:
            raise OpenAIProviderInputError("unsupported sanitized artifact media type")
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise OpenAIProviderInputError("sanitized artifact must be UTF-8") from exc
        if "\x00" in text:
            raise OpenAIProviderInputError("sanitized artifact contains a NUL byte")
        if media_type == "application/json":
            try:
                if not isinstance(json.loads(text), dict):
                    raise ValueError
            except (json.JSONDecodeError, ValueError) as exc:
                raise OpenAIProviderInputError(
                    "sanitized JSON artifact must be an object"
                ) from exc
        return {
            "type": "input_text",
            "text": f"<artifact role=\"{role}\" media_type=\"{media_type}\">\n{text}\n</artifact>",
        }

    @staticmethod
    def _media_reference(position: int, relative_path: str) -> dict[str, str]:
        path = PurePosixPath(relative_path)
        if (
            len(path.parts) != 2
            or path.parts[0] != "photos"
            or not _CANONICAL_MEDIA_NAME.fullmatch(path.name)
        ):
            raise OpenAIProviderInputError(
                "OpenAI adapter accepts canonical sanitized media names only"
            )
        return {
            "type": "input_text",
            "text": f'<image position="{position}" file="{path.name}">',
        }

    def _request_payload(
        self,
        request: LLMRequest,
        inputs: ProviderInputs,
    ) -> tuple[dict[str, Any], float]:
        definition = STAGES[request.stage]
        if request.expected_output_schema != definition.expected_output_schema:
            raise OpenAIProviderInputError("request output schema does not match its stage")
        if not inputs.prompt_text:
            raise OpenAIProviderInputError("canonical prompt is empty")

        roles = tuple(item.role for item in inputs.artifacts)
        allowed_roles = (
            {("intake",), ("intake", "transcript")}
            if request.stage == StageName.EXTRACTION
            else {
                ("extraction", "score", "cropcalc"),
                ("extraction", "score", "cropcalc", "refbook"),
                ("extraction", "score", "cropcalc", "treatment_history"),
                ("extraction", "score", "cropcalc", "treatment_history", "refbook"),
            }
        )
        if roles not in allowed_roles:
            raise OpenAIProviderInputError("sanitized artifact roles do not match the stage")

        content: list[dict[str, str]] = [
            self._artifact_block(item.role, item.media_type, item.content)
            for item in inputs.artifacts
        ]
        positions = [item.position for item in inputs.ordered_media]
        if positions != list(range(1, len(positions) + 1)):
            raise OpenAIProviderInputError("sanitized media order is not canonical")
        for media in inputs.ordered_media:
            if media.media_type != "image/jpeg":
                raise OpenAIProviderInputError("OpenAI adapter accepts sanitized JPEG only")
            if (
                not media.content.startswith(b"\xff\xd8")
                or not media.content.endswith(b"\xff\xd9")
                or b"Exif\x00\x00" in media.content
            ):
                raise OpenAIProviderInputError("OpenAI adapter accepts re-encoded JPEG only")
            encoded = base64.b64encode(media.content).decode("ascii")
            content.append(self._media_reference(media.position, media.relative_path))
            content.append(
                {
                    "type": "input_image",
                    "image_url": "data:image/jpeg;base64," + encoded,
                    "detail": self.config.image_detail,
                }
            )

        if request.generation.temperature not in (None, 0.0, self.config.temperature):
            raise OpenAIProviderInputError("unsupported temperature override")
        timeout_seconds = min(
            self.config.timeout_seconds,
            request.generation.timeout_seconds,
        )
        stage_generation = self.config.for_stage(request.stage)
        max_output_tokens = min(
            stage_generation.max_output_tokens,
            request.generation.max_output_tokens or stage_generation.max_output_tokens,
        )
        payload: dict[str, Any] = {
            "model": self.config.model,
            "instructions": inputs.prompt_text,
            "input": [{"role": "user", "content": content}],
            "max_output_tokens": max_output_tokens,
            "store": False,
            "stream": False,
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": request.stage.value + "_v2",
                    "strict": True,
                    "schema": structured_output_schema(request.stage),
                }
            },
            "truncation": "disabled",
        }
        if stage_generation.reasoning_effort is not None:
            payload["reasoning"] = {"effort": stage_generation.reasoning_effort}
        if self.config.temperature is not None:
            payload["temperature"] = self.config.temperature
        if payload.get("store") is not False:
            raise AssertionError("OpenAI Responses requests must set store=false")
        return payload, timeout_seconds

    def execution_settings(self, request, inputs):
        from .evidence import digest
        payload, timeout = self._request_payload(request, inputs)
        return dict(sdk_name="openai", sdk_version=OPENAI_SDK_VERSION,
            client_mode="injected" if self._client_injected else "native",
            configured_max_output_tokens=self.config.for_stage(request.stage).max_output_tokens,
            effective_max_output_tokens=payload["max_output_tokens"],
            configured_timeout_seconds=self.config.timeout_seconds, effective_timeout_seconds=timeout,
            sdk_timeout_seconds=timeout-min(self.config.sdk_margin_seconds, timeout/2),
            reasoning_mode="effort" if "reasoning" in payload else None,
            reasoning_effort=payload.get("reasoning", {}).get("effort"),
            effective_temperature=payload.get("temperature"),
            output_schema_sha256=digest(payload["text"]["format"]["schema"]),
            output_schema_mode="json_schema_strict", image_detail=self.config.image_detail, store=False,
            stream=False, truncation="disabled")

    def validate_inputs(self, request: LLMRequest, inputs: ProviderInputs) -> None:
        """Run the complete local request preflight without contacting OpenAI."""
        self._request_payload(request, inputs)

    def _failure(
        self,
        *,
        status: ProviderStatus,
        disposition: ExecutionDisposition,
        category: str,
        metadata: dict[str, Any],
        usage: TokenUsage | None = None,
        message: str,
    ) -> ProviderResponse:
        return ProviderResponse(
            status=status,
            provider=self.provider_name,
            model=self.model_name,
            execution_disposition=disposition,
            usage=usage,
            error_category=category,
            error_message=message,
            sanitized_response=metadata,
        )

    def _normalize_exception(self, exc: BaseException, image_count: int) -> ProviderResponse:
        name = type(exc).__name__
        folded = name.casefold()
        status_code = _exception_status(exc)
        code = _exception_code(exc)
        request_id = _safe_provider_id(
            getattr(exc, "request_id", None) or getattr(exc, "_request_id", None)
        )
        metadata: dict[str, Any] = {
            "api": "responses",
            "exception_type": name if _SAFE_IDENTIFIER.fullmatch(name) else "provider_exception",
            "image_count": image_count,
            "requested_model": self.model_name,
            "returned_model": None,
            "model_match": None,
            "store": False,
        }
        if status_code is not None:
            metadata["http_status"] = status_code
        if code is not None:
            metadata["provider_error_code"] = code
        if request_id is not None:
            metadata["provider_request_id"] = request_id
        payload = _exception_payload(exc)
        generation_evidence = _generation_evidence(exc) or _generation_evidence(payload)
        usage = _usage(payload) or _usage(getattr(exc, "body", None))
        metadata["generation_evidence"] = generation_evidence

        if (
            getattr(exc, "request_not_sent", False) is True
            and not generation_evidence
        ):
            return self._failure(
                status=ProviderStatus.PROVIDER_ERROR,
                disposition=ExecutionDisposition.SAFE_RETRYABLE,
                category="connect_failure_before_send",
                metadata=metadata,
                usage=usage,
                message="provider connection failed before request bytes were sent",
            )
        if isinstance(exc, TimeoutError) or "timeout" in folded:
            return self._failure(
                status=ProviderStatus.TIMEOUT,
                disposition=ExecutionDisposition.AMBIGUOUS,
                category="ambiguous_provider_timeout",
                metadata=metadata,
                usage=usage,
                message="provider request timed out after dispatch may have begun",
            )
        if status_code == 401 or "authentication" in folded:
            return self._failure(
                status=ProviderStatus.PROVIDER_ERROR,
                disposition=ExecutionDisposition.TERMINAL,
                category="authentication_failure",
                metadata=metadata,
                usage=usage,
                message="provider authentication failed",
            )
        if status_code in {403, 404} or "permissiondenied" in folded or "notfound" in folded:
            return self._failure(
                status=ProviderStatus.PROVIDER_ERROR,
                disposition=ExecutionDisposition.TERMINAL,
                category="permission_or_model_unavailable",
                metadata=metadata,
                usage=usage,
                message="provider permission or configured model is unavailable",
            )
        if status_code == 429 or "ratelimit" in folded:
            if generation_evidence:
                return self._failure(
                    status=ProviderStatus.RATE_LIMITED,
                    disposition=ExecutionDisposition.AMBIGUOUS,
                    category="ambiguous_rate_limit_after_generation",
                    metadata=metadata,
                    usage=usage,
                    message="rate-limited provider failure contains generation evidence",
                )
            if code in _QUOTA_ERROR_CODES:
                return self._failure(
                    status=ProviderStatus.PROVIDER_ERROR,
                    disposition=ExecutionDisposition.TERMINAL,
                    category="provider_quota_unavailable",
                    metadata=metadata,
                    usage=usage,
                    message="provider quota or spend limit is unavailable",
                )
            return self._failure(
                status=ProviderStatus.RATE_LIMITED,
                disposition=ExecutionDisposition.SAFE_RETRYABLE,
                category="rate_limit_before_inference",
                metadata=metadata,
                usage=usage,
                message="provider rejected the request before inference due to rate limits",
            )
        if code in _POLICY_ERROR_CODES:
            return self._failure(
                status=ProviderStatus.PROVIDER_ERROR,
                disposition=ExecutionDisposition.TERMINAL,
                category="content_policy_block",
                metadata=metadata,
                usage=usage,
                message="provider content policy blocked the request",
            )
        if code in {"invalid_json_schema", "invalid_schema"}:
            return self._failure(
                status=ProviderStatus.PROVIDER_ERROR,
                disposition=ExecutionDisposition.TERMINAL,
                category="invalid_structured_output_schema",
                metadata=metadata,
                usage=usage,
                message="provider rejected the structured output schema",
            )
        if status_code is not None and status_code >= 500:
            return self._failure(
                status=ProviderStatus.PROVIDER_ERROR,
                disposition=ExecutionDisposition.AMBIGUOUS,
                category="ambiguous_provider_5xx",
                metadata=metadata,
                usage=usage,
                message="provider server error occurred after dispatch may have begun",
            )
        if isinstance(exc, ConnectionError) or "connection" in folded:
            return self._failure(
                status=ProviderStatus.PROVIDER_ERROR,
                disposition=ExecutionDisposition.AMBIGUOUS,
                category="ambiguous_connection_failure",
                metadata=metadata,
                usage=usage,
                message="provider connection failed after dispatch may have begun",
            )
        if status_code is not None and 400 <= status_code < 500:
            return self._failure(
                status=ProviderStatus.PROVIDER_ERROR,
                disposition=ExecutionDisposition.TERMINAL,
                category="provider_request_rejected",
                metadata=metadata,
                usage=usage,
                message="provider rejected the request",
            )
        return self._failure(
            status=ProviderStatus.PROVIDER_ERROR,
            disposition=ExecutionDisposition.AMBIGUOUS,
            category="ambiguous_unexpected_provider_error",
            metadata=metadata,
            usage=usage,
            message="unexpected provider failure after dispatch may have begun",
        )

    def _normalize_response(self, response: Any, image_count: int) -> ProviderResponse:
        from .usage import safe_service_tier
        normalized = self._normalize_response_body(response, image_count)
        # The accepted request omits service_tier; do not fabricate actual=default.
        return normalized.model_copy(update={
            'requested_service_tier': None,
            'actual_service_tier': safe_service_tier(_value(response, 'service_tier')),
        })

    def _normalize_response_body(self, response: Any, image_count: int) -> ProviderResponse:
        usage = _usage(response)
        metadata = _response_metadata(
            response,
            image_count,
            requested_model=self.model_name,
        )
        returned_model = metadata["returned_model"]
        model = returned_model or "unavailable"
        status = _value(response, "status")

        # The returned envelope, not local configuration, is authoritative
        # about which model executed the request. Missing, malformed, or
        # substituted provenance must fail before any JSON can be accepted.
        if metadata["model_match"] is not True:
            return ProviderResponse(
                status=ProviderStatus.PROVIDER_ERROR,
                provider=self.provider_name,
                model=model,
                execution_disposition=ExecutionDisposition.TERMINAL,
                usage=usage,
                error_category="provider_model_mismatch",
                error_message="provider returned missing or unexpected model provenance",
                sanitized_response=metadata,
            )

        if status == "incomplete":
            reason = _incomplete_reason(response)
            if reason in {"content_filter", "steered"}:
                return ProviderResponse(
                    status=ProviderStatus.PROVIDER_ERROR,
                    provider=self.provider_name,
                    model=model,
                    execution_disposition=ExecutionDisposition.TERMINAL,
                    usage=usage,
                    error_category="content_policy_block",
                    error_message="provider ended the response at a safety boundary",
                    sanitized_response={**metadata, "incomplete_reason": reason},
                )
            return ProviderResponse(
                status=ProviderStatus.TRUNCATED,
                provider=self.provider_name,
                model=model,
                execution_disposition=ExecutionDisposition.TERMINAL,
                usage=usage,
                error_category="output_incomplete",
                error_message="provider response was incomplete",
                sanitized_response={**metadata, "incomplete_reason": reason or "unknown"},
            )

        error_code = _response_error_code(response)
        if status == "failed" or error_code is not None:
            if error_code in _POLICY_ERROR_CODES:
                disposition = ExecutionDisposition.TERMINAL
                category = "content_policy_block"
            elif error_code == "rate_limit_exceeded":
                generation_evidence = _generation_evidence(response)
                disposition = (
                    ExecutionDisposition.AMBIGUOUS
                    if generation_evidence
                    else ExecutionDisposition.SAFE_RETRYABLE
                )
                category = (
                    "ambiguous_rate_limit_after_generation"
                    if generation_evidence
                    else "rate_limit_before_inference"
                )
            elif error_code == "server_error":
                disposition = ExecutionDisposition.AMBIGUOUS
                category = "ambiguous_provider_5xx"
            else:
                disposition = ExecutionDisposition.AMBIGUOUS
                category = "ambiguous_provider_failed_response"
            return ProviderResponse(
                status=(
                    ProviderStatus.RATE_LIMITED
                    if error_code == "rate_limit_exceeded"
                    else ProviderStatus.PROVIDER_ERROR
                ),
                provider=self.provider_name,
                model=model,
                execution_disposition=disposition,
                usage=usage,
                error_category=category,
                error_message="provider returned a failed response",
                sanitized_response={
                    **metadata,
                    "provider_error_code": error_code or "unknown",
                    "generation_evidence": (
                        _generation_evidence(response)
                        if error_code == "rate_limit_exceeded"
                        else False
                    ),
                },
            )

        if status == "cancelled":
            return ProviderResponse(
                status=ProviderStatus.CANCELLED,
                provider=self.provider_name,
                model=model,
                execution_disposition=ExecutionDisposition.TERMINAL,
                usage=usage,
                error_category="provider_cancelled",
                error_message="provider cancelled the response",
                sanitized_response=metadata,
            )
        if status != "completed":
            return ProviderResponse(
                status=ProviderStatus.PROVIDER_ERROR,
                provider=self.provider_name,
                model=model,
                execution_disposition=ExecutionDisposition.AMBIGUOUS,
                usage=usage,
                error_category="ambiguous_unexpected_response_status",
                error_message="provider returned an unexpected response status",
                sanitized_response=metadata,
            )
        if _refusal_present(response):
            return ProviderResponse(
                status=ProviderStatus.REFUSAL,
                provider=self.provider_name,
                model=model,
                execution_disposition=ExecutionDisposition.TERMINAL,
                usage=usage,
                error_category="provider_refusal",
                error_message="provider refused the request",
                sanitized_response={**metadata, "refusal": True},
            )

        output_text = _output_text(response)
        if output_text is None:
            return ProviderResponse(
                status=ProviderStatus.PROVIDER_ERROR,
                provider=self.provider_name,
                model=model,
                execution_disposition=ExecutionDisposition.TERMINAL,
                usage=usage,
                error_category="malformed_provider_response",
                error_message="completed provider response has no output text",
                sanitized_response=metadata,
            )
        return ProviderResponse(
            status=ProviderStatus.SUCCESS,
            provider=self.provider_name,
            model=model,
            execution_disposition=ExecutionDisposition.SUCCESS,
            output_text=output_text,
            usage=usage,
            sanitized_response=metadata,
        )

    def execute(self, request: LLMRequest, inputs: ProviderInputs) -> ProviderResponse:
        try:
            payload, timeout_seconds = self._request_payload(request, inputs)
        except OpenAIProviderInputError:
            return self._failure(
                status=ProviderStatus.PROVIDER_ERROR,
                disposition=ExecutionDisposition.TERMINAL,
                category="provider_input_rejected",
                metadata={"api": "responses", "store": False},
                message="provider input failed local safety validation",
            )

        started = time.perf_counter()
        try:
            sdk_seconds = timeout_seconds - min(self.config.sdk_margin_seconds, timeout_seconds / 2)
            def dispatch():
                client = self._client_for_request(sdk_seconds)
                self.calls += 1
                return client.responses.create(**payload)
            response = self._bounded_calls.run(
                dispatch, timeout_seconds,
                on_late=(lambda value, error: self._late_callback(
                    self._normalize_exception(error, len(inputs.ordered_media)) if error
                    else self._normalize_response(value, len(inputs.ordered_media))))
                if getattr(self, '_late_callback', None) is not None else None,
            )
        except AttemptCapacityExceeded:
            return self._failure(
                status=ProviderStatus.PROVIDER_ERROR,
                disposition=ExecutionDisposition.TERMINAL,
                category="provider_capacity_exhausted",
                metadata={"provider_dispatched": False},
                message="provider capacity occupied by unfinished calls",
            )
        except Exception as exc:
            return self._normalize_exception(exc, len(inputs.ordered_media))
        finally:
            self.provider_durations_ms.append((time.perf_counter() - started) * 1000)
        return self._normalize_response(response, len(inputs.ordered_media))
