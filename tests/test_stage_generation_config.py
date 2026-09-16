"""Лимит токенов и усилие задаются конфигом отдельно на каждый проход.

У проходов разные аппетиты: извлечению хватает 16 000, рассуждению нужно
48 000 (замерено на разведке Anthropic 2026-09-16, где рассуждение оборвалось
на 16 000). Общее значение на оба прохода – дефект, а не настройка.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from llm_execution.contracts import StageName
from llm_execution.openai_provider import OpenAIProvider
from llm_execution.stages import build_request, hydrate_request
from server_boundary import b_service
from server_boundary.limits import BoundaryLimits

from test_openai_provider import (
    _FakeClient,
    _extraction_case,
    _payload,
    _reasoning_case,
    _success,
)


STAGE_ENV = {
    "AGROPIPE_B_OPENAI_MAX_OUTPUT_TOKENS_EXTRACTION": "16000",
    "AGROPIPE_B_OPENAI_MAX_OUTPUT_TOKENS_REASONING": "48000",
    "AGROPIPE_B_OPENAI_REASONING_EFFORT_EXTRACTION": "low",
    "AGROPIPE_B_OPENAI_REASONING_EFFORT_REASONING": "high",
}


def _environment(monkeypatch, **overrides) -> None:
    values = {
        "OPENAI_API_KEY": "test-sentinel",
        "AGROPIPE_B_OPENAI_MODEL": "configured-model",
        "AGROPIPE_B_OPENAI_SDK_MARGIN_SECONDS": "10",
        "AGROPIPE_B_OPENAI_MAX_CONCURRENT_CALLS": "1",
        **STAGE_ENV,
        **overrides,
    }
    for name, value in values.items():
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    monkeypatch.delenv("AGROPIPE_B_OPENAI_TEMPERATURE", raising=False)


def _limits() -> BoundaryLimits:
    return BoundaryLimits(
        max_provider_timeout_seconds=180,
        execution_timeout_seconds=195,
        max_concurrent_jobs=1,
        max_pending_jobs=0,
    )


def _outgoing(tmp_path, monkeypatch, stage: StageName) -> dict:
    config = b_service._openai_provider_config("openai", _limits())
    client = _FakeClient(_success(_payload("extraction_kukuruza_zerno.json")))
    provider = OpenAIProvider(config, client=client)
    case_dir = (
        _extraction_case(tmp_path)
        if stage == StageName.EXTRACTION
        else _reasoning_case(tmp_path)
    )
    request = build_request(stage, case_dir)
    provider.execute(request, hydrate_request(request, case_dir))
    return client.responses.calls[0]


@pytest.mark.fast
@pytest.mark.parametrize(
    ("stage", "expected_tokens", "expected_effort"),
    [
        (StageName.EXTRACTION, 16_000, "low"),
        (StageName.REASONING, 48_000, "high"),
    ],
)
def test_each_stage_sends_its_own_limit_and_effort(
    tmp_path, monkeypatch, stage, expected_tokens, expected_effort
):
    _environment(monkeypatch)
    outgoing = _outgoing(tmp_path, monkeypatch, stage)
    assert outgoing["max_output_tokens"] == expected_tokens
    assert outgoing["reasoning"] == {"effort": expected_effort}


@pytest.mark.fast
def test_stages_move_independently(tmp_path, monkeypatch):
    _environment(
        monkeypatch,
        AGROPIPE_B_OPENAI_MAX_OUTPUT_TOKENS_REASONING="64000",
        AGROPIPE_B_OPENAI_REASONING_EFFORT_REASONING="medium",
    )
    reasoning = _outgoing(tmp_path / "r", monkeypatch, StageName.REASONING)
    extraction = _outgoing(tmp_path / "e", monkeypatch, StageName.EXTRACTION)

    assert reasoning["max_output_tokens"] == 64_000
    assert reasoning["reasoning"] == {"effort": "medium"}
    assert extraction["max_output_tokens"] == 16_000
    assert extraction["reasoning"] == {"effort": "low"}


@pytest.mark.fast
@pytest.mark.parametrize("name", sorted(STAGE_ENV))
def test_no_code_default_for_stage_generation(monkeypatch, name):
    _environment(monkeypatch, **{name: None})
    with pytest.raises(RuntimeError, match=name):
        b_service._openai_provider_config("openai", _limits())


@pytest.mark.fast
def test_stage_values_are_not_shared(monkeypatch):
    _environment(monkeypatch)
    config = b_service._openai_provider_config("openai", _limits())
    extraction = config.for_stage(StageName.EXTRACTION)
    reasoning = config.for_stage(StageName.REASONING)
    assert (extraction.max_output_tokens, extraction.reasoning_effort) == (16_000, "low")
    assert (reasoning.max_output_tokens, reasoning.reasoning_effort) == (48_000, "high")


@pytest.mark.fast
def test_deploy_example_carries_current_openai_values():
    example = (
        Path(__file__).resolve().parents[1]
        / "deploy/server-b/openai-test.env.example"
    ).read_text(encoding="utf-8")
    # Значения OpenAI не меняются: сейчас оба прохода идут на 16 000 и medium.
    assert "AGROPIPE_B_OPENAI_MAX_OUTPUT_TOKENS_EXTRACTION=16000" in example
    assert "AGROPIPE_B_OPENAI_MAX_OUTPUT_TOKENS_REASONING=16000" in example
    assert "AGROPIPE_B_OPENAI_REASONING_EFFORT_EXTRACTION=medium" in example
    assert "AGROPIPE_B_OPENAI_REASONING_EFFORT_REASONING=medium" in example
    # Общих значений на оба прохода в примере не остаётся.
    assert "AGROPIPE_B_OPENAI_MAX_OUTPUT_TOKENS=" not in example
    assert "AGROPIPE_B_OPENAI_REASONING_EFFORT=" not in example
