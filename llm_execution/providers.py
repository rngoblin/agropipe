"""Provider boundary and a hermetic mock implementation."""
from __future__ import annotations

import copy
import json
import math
import time
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from pydantic import model_validator

from .contracts import ExecutionDisposition, FrozenModel, LLMRequest, TokenUsage
from .usage import ServiceTier


class ProviderStatus(str, Enum):
    SUCCESS = "success"
    TIMEOUT = "timeout"
    RATE_LIMITED = "rate_limited"
    PROVIDER_ERROR = "provider_error"
    REFUSAL = "refusal"
    TRUNCATED = "truncated"
    CANCELLED = "cancelled"


class ProviderResponse(FrozenModel):
    status: ProviderStatus
    provider: str
    model: str
    execution_disposition: ExecutionDisposition
    output_text: str | None = None
    usage: TokenUsage | None = None
    error_category: str | None = None
    error_message: str | None = None
    sanitized_response: dict[str, Any] | None = None
    requested_service_tier: ServiceTier | None = None
    actual_service_tier: ServiceTier | None = None

    @model_validator(mode="after")
    def successful_response_has_text(self):
        if self.status == ProviderStatus.SUCCESS and self.output_text is None:
            raise ValueError("successful provider response requires output_text")
        if (
            self.status == ProviderStatus.SUCCESS
            and self.execution_disposition != ExecutionDisposition.SUCCESS
        ):
            raise ValueError("successful provider response requires success disposition")
        if (
            self.status != ProviderStatus.SUCCESS
            and self.execution_disposition == ExecutionDisposition.SUCCESS
        ):
            raise ValueError("failed provider response cannot use success disposition")
        return self


@dataclass(frozen=True)
class HydratedArtifact:
    role: str
    media_type: str
    content: bytes


@dataclass(frozen=True)
class HydratedMedia:
    position: int
    relative_path: str
    media_type: str
    content: bytes


@dataclass(frozen=True)
class ProviderInputs:
    prompt_text: str
    artifacts: tuple[HydratedArtifact, ...]
    ordered_media: tuple[HydratedMedia, ...]


@runtime_checkable
class LLMProvider(Protocol):
    @property
    def provider_name(self) -> str: ...

    @property
    def model_name(self) -> str: ...

    def execute(self, request: LLMRequest, inputs: ProviderInputs) -> ProviderResponse: ...


class MockScenario(str, Enum):
    SUCCESS = "success"
    INVALID_JSON = "invalid_json"
    INVALID_SCHEMA = "invalid_schema"
    SEMANTIC_INVALID = "semantic_invalid"
    TIMEOUT = "timeout"
    REFUSAL = "refusal"
    TRUNCATION = "truncation"
    RATE_LIMIT = "rate_limit"
    PROVIDER_ERROR = "provider_error"


class MockLLMProvider:
    """Return sanitized repository fixtures or normalized simulated failures."""

    provider_name = "mock"
    model_name = "sanitized-fixture-v1"

    def __init__(
        self,
        scenarios: MockScenario | list[MockScenario] = MockScenario.SUCCESS,
        *,
        delay_seconds: float = 0.0,
    ):
        if isinstance(scenarios, MockScenario):
            scenarios = [scenarios]
        if not scenarios:
            raise ValueError("at least one mock scenario is required")
        if not math.isfinite(delay_seconds) or not 0 <= delay_seconds <= 30:
            raise ValueError("mock delay must be between 0 and 30 seconds")
        self._scenarios = list(scenarios)
        self.delay_seconds = delay_seconds
        self.calls = 0

    def _next_scenario(self) -> MockScenario:
        index = min(self.calls, len(self._scenarios) - 1)
        scenario = self._scenarios[index]
        self.calls += 1
        return scenario

    @staticmethod
    def _fixture(request: LLMRequest) -> dict[str, Any]:
        fixture_name = (
            "extraction_kukuruza_zerno.json"
            if request.stage.value == "extraction"
            else "reasoning_kukuruza_zerno.json"
        )
        path = Path(__file__).resolve().parent.parent / "fixtures" / fixture_name
        return json.loads(path.read_text(encoding="utf-8"))

    def execute(self, request: LLMRequest, inputs: ProviderInputs) -> ProviderResponse:
        if self.delay_seconds:
            time.sleep(self.delay_seconds)
        scenario = self._next_scenario()
        raw = {
            "mock_scenario": scenario.value,
            "input_artifacts": len(inputs.artifacts),
            "ordered_media": len(inputs.ordered_media),
        }
        usage = TokenUsage(input_tokens=100, output_tokens=200, total_tokens=300)

        failures = {
            MockScenario.TIMEOUT: (
                ProviderStatus.TIMEOUT,
                "timeout",
                ExecutionDisposition.AMBIGUOUS,
            ),
            MockScenario.REFUSAL: (
                ProviderStatus.REFUSAL,
                "provider_refusal",
                ExecutionDisposition.TERMINAL,
            ),
            MockScenario.TRUNCATION: (
                ProviderStatus.TRUNCATED,
                "output_truncated",
                ExecutionDisposition.TERMINAL,
            ),
            MockScenario.RATE_LIMIT: (
                ProviderStatus.RATE_LIMITED,
                "rate_limit_before_execution",
                ExecutionDisposition.SAFE_RETRYABLE,
            ),
            MockScenario.PROVIDER_ERROR: (
                ProviderStatus.PROVIDER_ERROR,
                "provider_failure",
                ExecutionDisposition.AMBIGUOUS,
            ),
        }
        if scenario in failures:
            status, category, disposition = failures[scenario]
            return ProviderResponse(
                status=status,
                provider=self.provider_name,
                model=self.model_name,
                execution_disposition=disposition,
                output_text="{\"partial\":" if scenario == MockScenario.TRUNCATION else None,
                usage=None,
                error_category=category,
                error_message=f"simulated {scenario.value}",
                sanitized_response=raw,
            )

        if scenario == MockScenario.INVALID_JSON:
            output = "{invalid json"
        else:
            payload = copy.deepcopy(self._fixture(request))
            if request.stage.value == "extraction":
                frames = payload.get("frames")
                if isinstance(frames, list) and len(frames) == len(inputs.ordered_media):
                    # The Mock provider must obey the same provider-facing media
                    # identity contract as a real structured-output provider.
                    # On B, numeric/local A names have already become canonical
                    # media_NNN.jpg names; bind the fixture references to those
                    # exact inputs without changing any observation semantics.
                    for frame, media in zip(frames, inputs.ordered_media, strict=True):
                        if isinstance(frame, dict):
                            frame["file"] = Path(media.relative_path).name
            if scenario == MockScenario.INVALID_SCHEMA:
                payload.pop("schema", None)
            elif scenario == MockScenario.SEMANTIC_INVALID:
                if request.stage.value == "extraction":
                    payload["followup_question"] = "Уточните данные " + "очень " * 35 + "?"
                else:
                    payload["client_note"] = []
            output = json.dumps(payload, ensure_ascii=False)

        return ProviderResponse(
            status=ProviderStatus.SUCCESS,
            provider=self.provider_name,
            model=self.model_name,
            execution_disposition=ExecutionDisposition.SUCCESS,
            output_text=output,
            usage=usage,
            sanitized_response=raw,
        )
