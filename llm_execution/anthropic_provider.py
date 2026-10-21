"""Server B-only Anthropic Messages API adapter.

The Anthropic SDK is imported lazily so the base Mock-only Server B profile does
not need the optional dependency.  No SDK object crosses this module boundary.

Structured output is deliberately not used: the extraction and reasoning schemas
do not compile into a provider grammar at their current size (owner decision,
2026-09-16).  The contract is held by the structural validators that run on the
returned text (``llm_execution/stages.py``), exactly as it is for the Mock.

The helpers below deliberately mirror ``openai_provider`` rather than import it.
Two adapters that share a sanitizing helper share its bugs and its release
schedule; keeping them parallel is what lets either one be replaced alone.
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

from .deadlines import BoundedCalls, AttemptCapacityExceeded
from .contracts import ExecutionDisposition, LLMRequest, StageName, TokenUsage
from .providers import ProviderInputs, ProviderResponse, ProviderStatus
from .stages import STAGES


ANTHROPIC_SDK_VERSION = "1.6.0"
_SAFE_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_SAFE_PROVIDER_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
_CANONICAL_MEDIA_NAME = re.compile(
    r"^(?:paper|field|row|plant|close|back|split|ruler|frame|img_[0-9]{2}|media_[0-9]{3})\.jpg$"
)
# Усилие у Anthropic – собственный закрытый набор в output_config.effort.
# Значений OpenAI ("minimal", "none", "ultra") здесь нет, и подставлять
# ближайшее по смыслу нельзя: провайдер ответит отказом на весь запрос.
_EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max"})
_QUOTA_ERROR_TYPES = frozenset({"billing_error"})
_TERMINAL_ERROR_TYPES = frozenset(
    {"invalid_request_error", "request_too_large"}
)
_UNAVAILABLE_ERROR_TYPES = frozenset({"permission_error", "not_found_error"})
_OVERLOAD_ERROR_TYPES = frozenset({"api_error", "overloaded_error"})


class AnthropicProviderInputError(ValueError):
    """The provider-neutral input cannot safely form an Anthropic request."""


@dataclass(frozen=True)
class AnthropicStageGeneration:
    """Потолок вывода и усилие одного прохода."""

    max_output_tokens: int
    effort: str | None = None

    def __post_init__(self) -> None:
        if type(self.max_output_tokens) is not int or self.max_output_tokens < 16:
            raise ValueError("stage max output tokens must be at least 16")
        if self.effort is not None and self.effort not in _EFFORTS:
            raise ValueError("stage effort is invalid")


@dataclass(frozen=True)
class AnthropicProviderConfig:
    api_key: str | None
    model: str
    timeout_seconds: float
    max_output_tokens: int
    sdk_margin_seconds: float = 0.0
    max_concurrent_calls: int = 2
    effort: str | None = None
    # Потолок и усилие задаются на каждый проход отдельно: у извлечения и
    # рассуждения разные аппетиты (замер 2026-09-16). Пусто – оба прохода
    # идут на общих значениях выше.
    stage_generation: Mapping[str, AnthropicStageGeneration] | None = None

    # Полей temperature/top_p/top_k здесь нет намеренно: на текущих моделях
    # Anthropic любое из них возвращает 400 на весь запрос.

    def for_stage(self, stage: StageName | str) -> AnthropicStageGeneration:
        if self.stage_generation:
            configured = self.stage_generation.get(StageName(stage).value)
            if configured is not None:
                return configured
        return AnthropicStageGeneration(
            max_output_tokens=self.max_output_tokens,
            effort=self.effort,
        )

    def __post_init__(self) -> None:
        if type(self.max_concurrent_calls) is not int or not 1 <= self.max_concurrent_calls <= 2:
            raise ValueError("provider concurrency must be one or two")
        if self.api_key is not None and not self.api_key.strip():
            raise ValueError("Anthropic API key cannot be blank")
        if not _SAFE_IDENTIFIER.fullmatch(self.model):
            raise ValueError("Anthropic model identifier is invalid")
        if not math.isfinite(self.timeout_seconds) or self.timeout_seconds <= 0:
            raise ValueError("Anthropic timeout must be finite and positive")
        if (
            not math.isfinite(self.sdk_margin_seconds)
            or not 0 <= self.sdk_margin_seconds < self.timeout_seconds
        ):
            raise ValueError("SDK margin must fit inside provider timeout")
        if self.max_output_tokens < 16:
            raise ValueError("Anthropic max output tokens must be at least 16")
        if self.effort is not None and self.effort not in _EFFORTS:
            raise ValueError("Anthropic effort is invalid")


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


def _safe_model_id(value: Any) -> str | None:
    """Return a persistable provider model identifier without substituting it."""
    if isinstance(value, str) and _SAFE_IDENTIFIER.fullmatch(value):
        return value
    return None


def _exception_type(exc: BaseException) -> str | None:
    """Anthropic classifies failures by error type, not by an error code."""
    direct = _safe_code(getattr(exc, "type", None))
    if direct:
        return direct
    body = getattr(exc, "body", None)
    error = _value(body, "error", body)
    return _safe_code(_value(error, "type"))


def _exception_status(exc: BaseException) -> int | None:
    value = getattr(exc, "status_code", None)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _generation_evidence(value: Any, *, depth: int = 0) -> bool:
    """Detect usage or generated output without persisting provider content."""
    if value is None or depth > 3:
        return False
    if isinstance(value, dict):
        if value.get("usage") is not None:
            return True
        if value.get("content"):
            return True
        return any(
            _generation_evidence(value.get(key), depth=depth + 1)
            for key in ("error", "message", "body")
            if key in value
        )
    if _value(value, "usage") is not None:
        return True
    if _value(value, "content", ()):
        return True
    return any(
        _generation_evidence(_value(value, key), depth=depth + 1)
        for key in ("error", "message", "body")
        if _value(value, key) is not None
    )


def _usage(response: Any) -> TokenUsage | None:
    raw = _value(response, "usage")
    if raw is None:
        return None

    def token(name: str) -> int | None:
        value = _value(raw, name)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return None
        return value

    # Общего числа Anthropic не возвращает, и вывести его сложением нельзя:
    # input_tokens не включает прочитанное из кеша. Правило 7 – не достраивать.
    values = {
        "input_tokens": token("input_tokens"),
        "output_tokens": token("output_tokens"),
        "total_tokens": None,
        "cached_input_tokens": token("cache_read_input_tokens"),
    }
    uncached, read, write = token("input_tokens"), token("cache_read_input_tokens"), token("cache_creation_input_tokens")
    canonical = dict(input_total_tokens=uncached+read+write if all(x is not None for x in (uncached,read,write)) else None,
        input_uncached_tokens=uncached, input_cache_read_tokens=read, input_cache_write_tokens=write,
        output_total_tokens=token("output_tokens"), input_partition="uncached_plus_read_plus_write")
    try:
        return ProviderTokenUsage(**values, canonical=CanonicalUsage(**canonical))
    except ValueError:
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
        "api": "messages",
        "image_count": image_count,
        "requested_model": requested_model,
        "returned_model": returned_model,
        "model_match": returned_model == requested_model,
        "stop_reason": _safe_code(_value(response, "stop_reason")) or "unknown",
    }
    if provider_response_id:
        metadata["provider_response_id"] = provider_response_id
    if provider_request_id:
        metadata["provider_request_id"] = provider_request_id
    return metadata


def _output_text(response: Any) -> str | None:
    """Join the answer text only.

    Thinking blocks travel in the same list and are not the answer; a
    concatenation that swallowed them would hand prose to the JSON parser.
    """
    parts = []
    for block in _value(response, "content", ()) or ():
        if _value(block, "type") == "text":
            text = _value(block, "text")
            if isinstance(text, str):
                parts.append(text)
    joined = "".join(parts)
    return joined or None


def _stop_category(response: Any) -> str | None:
    details = _value(response, "stop_details")
    if details is None:
        return None
    # Только категория: explanation – проза провайдера, она не сохраняется.
    return _safe_code(_value(details, "category"))


class AnthropicProvider:
    provider_name = "anthropic"

    def __init__(self, config: AnthropicProviderConfig, *, client: Any | None = None):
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
                raise RuntimeError("Anthropic API key is missing")
            # Optional dependency: deliberately absent from the base Mock profile.
            from anthropic import Anthropic

            client = Anthropic(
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
            raise AnthropicProviderInputError("unsupported sanitized artifact media type")
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise AnthropicProviderInputError("sanitized artifact must be UTF-8") from exc
        if "\x00" in text:
            raise AnthropicProviderInputError("sanitized artifact contains a NUL byte")
        if media_type == "application/json":
            try:
                if not isinstance(json.loads(text), dict):
                    raise ValueError
            except (json.JSONDecodeError, ValueError) as exc:
                raise AnthropicProviderInputError(
                    "sanitized JSON artifact must be an object"
                ) from exc
        return {
            "type": "text",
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
            raise AnthropicProviderInputError(
                "Anthropic adapter accepts canonical sanitized media names only"
            )
        return {
            "type": "text",
            "text": f'<image position="{position}" file="{path.name}">',
        }

    def _request_payload(
        self,
        request: LLMRequest,
        inputs: ProviderInputs,
    ) -> tuple[dict[str, Any], float]:
        definition = STAGES[request.stage]
        if request.expected_output_schema != definition.expected_output_schema:
            raise AnthropicProviderInputError("request output schema does not match its stage")
        if not inputs.prompt_text:
            raise AnthropicProviderInputError("canonical prompt is empty")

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
            raise AnthropicProviderInputError(
                "sanitized artifact roles do not match the stage"
            )

        content: list[dict[str, Any]] = [
            self._artifact_block(item.role, item.media_type, item.content)
            for item in inputs.artifacts
        ]
        positions = [item.position for item in inputs.ordered_media]
        if positions != list(range(1, len(positions) + 1)):
            raise AnthropicProviderInputError("sanitized media order is not canonical")
        for media in inputs.ordered_media:
            if media.media_type != "image/jpeg":
                raise AnthropicProviderInputError(
                    "Anthropic adapter accepts sanitized JPEG only"
                )
            if (
                not media.content.startswith(b"\xff\xd8")
                or not media.content.endswith(b"\xff\xd9")
                or b"Exif\x00\x00" in media.content
            ):
                raise AnthropicProviderInputError(
                    "Anthropic adapter accepts re-encoded JPEG only"
                )
            content.append(self._media_reference(media.position, media.relative_path))
            content.append(
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": "image/jpeg",
                        "data": base64.b64encode(media.content).decode("ascii"),
                    },
                }
            )

        if request.generation.temperature not in (None, 0.0):
            raise AnthropicProviderInputError("unsupported temperature override")
        timeout_seconds = min(
            self.config.timeout_seconds,
            request.generation.timeout_seconds,
        )
        stage_generation = self.config.for_stage(request.stage)
        max_tokens = min(
            stage_generation.max_output_tokens,
            request.generation.max_output_tokens or stage_generation.max_output_tokens,
        )
        payload: dict[str, Any] = {
            "model": self.config.model,
            "system": inputs.prompt_text,
            "messages": [{"role": "user", "content": content}],
            "max_tokens": max_tokens,
            # Рассуждение включается явно: на части моделей пропуск параметра
            # означает «не думать вовсе», и это зависит от выбранной оператором
            # модели. Глубину задаёт усилие из конфига, не этот параметр.
            "thinking": {"type": "adaptive"},
        }
        if stage_generation.effort is not None:
            payload["output_config"] = {"effort": stage_generation.effort}
        return payload, timeout_seconds

    def execution_settings(self, request, inputs):
        from .evidence import digest
        payload, timeout = self._request_payload(request, inputs)
        return dict(sdk_name="anthropic", sdk_version=ANTHROPIC_SDK_VERSION,
            client_mode="injected" if self._client_injected else "native",
            configured_max_output_tokens=self.config.for_stage(request.stage).max_output_tokens,
            effective_max_output_tokens=payload["max_tokens"],
            configured_timeout_seconds=self.config.timeout_seconds, effective_timeout_seconds=timeout,
            sdk_timeout_seconds=timeout-min(self.config.sdk_margin_seconds, timeout/2),
            reasoning_mode="adaptive", reasoning_effort=payload.get("output_config", {}).get("effort"),
            output_schema_mode="local_validation", stream=False)

    def validate_inputs(self, request: LLMRequest, inputs: ProviderInputs) -> None:
        """Run the complete local request preflight without contacting Anthropic."""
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
        error_type = _exception_type(exc)
        request_id = _safe_provider_id(
            getattr(exc, "request_id", None) or getattr(exc, "_request_id", None)
        )
        # Ничего из текста провайдера сюда не попадает: сообщение исключения
        # может содержать отправленный промпт, а с ним и содержимое кейса.
        metadata: dict[str, Any] = {
            "api": "messages",
            "exception_type": name if _SAFE_IDENTIFIER.fullmatch(name) else "provider_exception",
            "image_count": image_count,
            "requested_model": self.model_name,
            "returned_model": None,
            "model_match": None,
        }
        if status_code is not None:
            metadata["http_status"] = status_code
        if error_type is not None:
            metadata["provider_error_type"] = error_type
        if request_id is not None:
            metadata["provider_request_id"] = request_id
        generation_evidence = _generation_evidence(exc)
        metadata["generation_evidence"] = generation_evidence

        if getattr(exc, "request_not_sent", False) is True and not generation_evidence:
            return self._failure(
                status=ProviderStatus.PROVIDER_ERROR,
                disposition=ExecutionDisposition.SAFE_RETRYABLE,
                category="connect_failure_before_send",
                metadata=metadata,
                usage=_usage(getattr(exc, "body", None)),
                message="provider connection failed before request bytes were sent",
            )
        if isinstance(exc, TimeoutError) or "timeout" in folded:
            return self._failure(
                status=ProviderStatus.TIMEOUT,
                disposition=ExecutionDisposition.AMBIGUOUS,
                category="ambiguous_provider_timeout",
                metadata=metadata,
                usage=_usage(getattr(exc, "body", None)),
                message="provider request timed out after dispatch may have begun",
            )
        if error_type == "authentication_error" or status_code == 401 or "authentication" in folded:
            return self._failure(
                status=ProviderStatus.PROVIDER_ERROR,
                disposition=ExecutionDisposition.TERMINAL,
                category="authentication_failure",
                metadata=metadata,
                usage=_usage(getattr(exc, "body", None)),
                message="provider authentication failed",
            )
        if (
            error_type in _UNAVAILABLE_ERROR_TYPES
            or status_code in {403, 404}
            or "permissiondenied" in folded
            or "notfound" in folded
        ):
            return self._failure(
                status=ProviderStatus.PROVIDER_ERROR,
                disposition=ExecutionDisposition.TERMINAL,
                category="permission_or_model_unavailable",
                metadata=metadata,
                usage=_usage(getattr(exc, "body", None)),
                message="provider permission or configured model is unavailable",
            )
        if error_type in _QUOTA_ERROR_TYPES or status_code == 402:
            return self._failure(
                status=ProviderStatus.PROVIDER_ERROR,
                disposition=ExecutionDisposition.TERMINAL,
                category="provider_quota_unavailable",
                metadata=metadata,
                usage=_usage(getattr(exc, "body", None)),
                message="provider quota or billing state is unavailable",
            )
        if error_type == "rate_limit_error" or status_code == 429 or "ratelimit" in folded:
            if generation_evidence:
                return self._failure(
                    status=ProviderStatus.RATE_LIMITED,
                    disposition=ExecutionDisposition.AMBIGUOUS,
                    category="ambiguous_rate_limit_after_generation",
                    metadata=metadata,
                    usage=_usage(getattr(exc, "body", None)),
                    message="rate-limited provider failure contains generation evidence",
                )
            return self._failure(
                status=ProviderStatus.RATE_LIMITED,
                disposition=ExecutionDisposition.SAFE_RETRYABLE,
                category="rate_limit_before_inference",
                metadata=metadata,
                usage=_usage(getattr(exc, "body", None)),
                message="provider rejected the request before inference due to rate limits",
            )
        if error_type in _OVERLOAD_ERROR_TYPES or (
            status_code is not None and status_code >= 500
        ):
            return self._failure(
                status=ProviderStatus.PROVIDER_ERROR,
                disposition=ExecutionDisposition.AMBIGUOUS,
                category="ambiguous_provider_5xx",
                metadata=metadata,
                usage=_usage(getattr(exc, "body", None)),
                message="provider server error occurred after dispatch may have begun",
            )
        if error_type in _TERMINAL_ERROR_TYPES or (
            status_code is not None and 400 <= status_code < 500
        ):
            return self._failure(
                status=ProviderStatus.PROVIDER_ERROR,
                disposition=ExecutionDisposition.TERMINAL,
                category="provider_request_rejected",
                metadata=metadata,
                usage=_usage(getattr(exc, "body", None)),
                message="provider rejected the request",
            )
        if isinstance(exc, ConnectionError) or "connection" in folded:
            return self._failure(
                status=ProviderStatus.PROVIDER_ERROR,
                disposition=ExecutionDisposition.AMBIGUOUS,
                category="ambiguous_connection_failure",
                metadata=metadata,
                usage=_usage(getattr(exc, "body", None)),
                message="provider connection failed after dispatch may have begun",
            )
        return self._failure(
            status=ProviderStatus.PROVIDER_ERROR,
            disposition=ExecutionDisposition.AMBIGUOUS,
            category="ambiguous_unexpected_provider_error",
            metadata=metadata,
            usage=_usage(getattr(exc, "body", None)),
            message="unexpected provider failure after dispatch may have begun",
        )

    def _normalize_response(self, response: Any, image_count: int) -> ProviderResponse:
        usage = _usage(response)
        metadata = _response_metadata(
            response,
            image_count,
            requested_model=self.model_name,
        )
        returned_model = metadata["returned_model"]
        model = returned_model or "unavailable"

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

        stop_reason = _safe_code(_value(response, "stop_reason"))
        if stop_reason == "refusal":
            category = _stop_category(response)
            return ProviderResponse(
                status=ProviderStatus.REFUSAL,
                provider=self.provider_name,
                model=model,
                execution_disposition=ExecutionDisposition.TERMINAL,
                usage=usage,
                error_category="provider_refusal",
                error_message="provider refused the request",
                sanitized_response={**metadata, "stop_category": category or "unknown"},
            )
        if stop_reason == "max_tokens":
            return ProviderResponse(
                status=ProviderStatus.TRUNCATED,
                provider=self.provider_name,
                model=model,
                execution_disposition=ExecutionDisposition.TERMINAL,
                usage=usage,
                error_category="output_incomplete",
                error_message="provider response hit the configured output ceiling",
                sanitized_response=metadata,
            )
        if stop_reason != "end_turn":
            # Ни инструментов, ни стоп-последовательностей мы не посылаем,
            # поэтому любая другая причина – состояние, которого не должно быть.
            return ProviderResponse(
                status=ProviderStatus.PROVIDER_ERROR,
                provider=self.provider_name,
                model=model,
                execution_disposition=ExecutionDisposition.AMBIGUOUS,
                usage=usage,
                error_category="ambiguous_unexpected_stop_reason",
                error_message="provider returned an unexpected stop reason",
                sanitized_response=metadata,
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
        except AnthropicProviderInputError:
            return self._failure(
                status=ProviderStatus.PROVIDER_ERROR,
                disposition=ExecutionDisposition.TERMINAL,
                category="provider_input_rejected",
                metadata={"api": "messages"},
                message="provider input failed local safety validation",
            )

        started = time.perf_counter()
        try:
            sdk_seconds = timeout_seconds - min(
                self.config.sdk_margin_seconds, timeout_seconds / 2
            )

            def dispatch():
                client = self._client_for_request(sdk_seconds)
                self.calls += 1
                return client.messages.create(**payload)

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
