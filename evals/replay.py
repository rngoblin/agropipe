"""Evaluator-side replay provider for normalized, recorded fixture responses."""
from __future__ import annotations

import json
import time
from pathlib import Path

from llm_execution.contracts import ExecutionDisposition, LLMRequest, TokenUsage
from llm_execution.providers import ProviderInputs, ProviderResponse, ProviderStatus


class ReplayProvider:
    """Replay one local response without network access or provider SDKs."""

    def __init__(
        self,
        response_path: Path,
        *,
        provider: str,
        model: str,
        usage: TokenUsage | None = None,
    ):
        self._response_path = response_path.resolve()
        self.provider_name = provider
        self.model_name = model
        self._usage = usage
        self.provider_durations_ms: list[float] = []

    def execute(self, request: LLMRequest, inputs: ProviderInputs) -> ProviderResponse:
        started = time.perf_counter()
        try:
            payload = json.loads(self._response_path.read_text(encoding="utf-8"))
            output_text = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        finally:
            self.provider_durations_ms.append((time.perf_counter() - started) * 1000)
        return ProviderResponse(
            status=ProviderStatus.SUCCESS,
            provider=self.provider_name,
            model=self.model_name,
            execution_disposition=ExecutionDisposition.SUCCESS,
            output_text=output_text,
            usage=self._usage,
            sanitized_response={
                "source": "recorded_normalized_fixture",
                "case_id": request.case_id,
                "stage": request.stage.value,
            },
        )


class ArchivedProviderResponseReplay:
    """Replay one immutable persisted ``ProviderResponse`` without a network call."""

    def __init__(self, response_path: Path):
        self._response_path = response_path.resolve()
        if self._response_path.is_symlink() or not self._response_path.is_file():
            raise ValueError("archived provider response is missing or is a symlink")
        self._response = ProviderResponse.model_validate_json(
            self._response_path.read_text(encoding="utf-8")
        )
        self.provider_name = self._response.provider
        self.model_name = self._response.model
        self.provider_durations_ms: list[float] = []
        self.calls = 0

    def execute(self, request: LLMRequest, inputs: ProviderInputs) -> ProviderResponse:
        started = time.perf_counter()
        self.calls += 1
        self.provider_durations_ms.append((time.perf_counter() - started) * 1000)
        return self._response
