"""Ответ, обёрнутый в ```json, разбирается, а не отвергается.

Без структурированного вывода провайдер иногда возвращает JSON внутри
ограждения: на замере 2026-09-16 так пришёл один ответ из девяти. Само
содержание при этом годное, поэтому отвергать такой ответ и платить за
повтор вызова незачем – обёртка снимается перед разбором.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from llm_execution import ExecutionStatus, LLMExecutor, MockLLMProvider
from llm_execution.contracts import ValidationState
from llm_execution.normalization import strip_code_fence
from llm_execution.stages import build_request

from test_llm_execution import _extraction_case


ROOT = Path(__file__).resolve().parent.parent
SAMPLE = ROOT / "fixtures/eval/regressions/a_20260916_ext_tension_ref_free_text.json"


def _sample_text() -> str:
    return SAMPLE.read_text(encoding="utf-8").strip()


@pytest.mark.fast
@pytest.mark.parametrize("opener", ["```json", "```JSON", "```"])
def test_fenced_provider_answer_is_unwrapped(opener):
    body = _sample_text()
    text = f"{opener}\n{body}\n```"
    assert json.loads(strip_code_fence(text)) == json.loads(body)


@pytest.mark.fast
def test_clean_answer_is_returned_untouched():
    body = _sample_text()
    assert strip_code_fence(body) == body
    assert strip_code_fence(f"  {body}\n") == f"  {body}\n"


@pytest.mark.fast
def test_backticks_inside_strings_survive():
    payload = {"note": "оператор написал ```json в комментарии", "value": "a ` b"}
    body = json.dumps(payload, ensure_ascii=False)
    assert json.loads(strip_code_fence(body)) == payload
    assert json.loads(strip_code_fence(f"```json\n{body}\n```")) == payload


@pytest.mark.fast
@pytest.mark.parametrize(
    "text",
    [
        '```json\n{"a": 1}',           # ограждение не закрыто
        '{"a": 1}\n```',               # закрыто, но не открыто
        '```json{"a": 1}```',          # ограждение без перевода строки
        '```питон\n{"a": 1}\n```',     # не тот язык
        '```json\n\n```',              # пустое тело
    ],
)
def test_suspicious_shapes_are_left_to_the_parser(text):
    assert strip_code_fence(text) == text


class _FencingProvider:
    """Провайдер, который отдаёт годный ответ внутри ограждения."""

    provider_name = "mock"
    model_name = "fencing-fixture-v1"

    def __init__(self, fenced: bool = True):
        self.fenced = fenced
        self.mock = MockLLMProvider()

    def execute(self, request, inputs):
        response = self.mock.execute(request, inputs)
        text = response.output_text
        if self.fenced:
            text = f"```json\n{text}\n```"
        return response.model_copy(update={"output_text": text, "model": self.model_name})


@pytest.mark.integration
@pytest.mark.parametrize("fenced", [True, False])
def test_executor_accepts_fenced_and_clean_answers(tmp_path, fenced):
    case_dir = _extraction_case(tmp_path)
    request = build_request("extraction", case_dir)

    result = LLMExecutor(_FencingProvider(fenced=fenced)).execute(request, case_dir)

    assert result.status == ExecutionStatus.SUCCESS
    assert result.validation.structural == ValidationState.PASSED
    assert result.error_category is None
