"""Хедж ищется по границе слова, а не подстрокой.

Оба случая взяты с разведки Anthropic 2026-09-16: ответ Opus 5 по эталону
reason-multiple-hypotheses держал слабую версию оборотом «версия удерживается
при низкой вероятности» и был отвергнут как хедж «вероятно», хотя веса
в нём численные.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from reasoning.CHECK_REASONING import HEDGE, check as check_reasoning


ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"

HONEST = "практические последствия противоположны: версия удерживается при низкой вероятности"
REAL_HEDGE = "вероятно, это хлопковая совка"


def _inputs():
    return (
        json.loads((FIXTURES / "reasoning_nut_saratov.json").read_text(encoding="utf-8")),
        json.loads((FIXTURES / "score_nut_saratov.json").read_text(encoding="utf-8")),
        json.loads((FIXTURES / "extraction_nut_saratov.json").read_text(encoding="utf-8")),
    )


def _hedge_problems(text: str) -> list[str]:
    reasoning, score, extraction = _inputs()
    reasoning["objects"][0]["versions"][0]["hold_reason"] = text
    return [item for item in check_reasoning(reasoning, score, extraction) if "хедж" in item]


@pytest.mark.fast
def test_probability_noun_is_not_a_hedge():
    assert _hedge_problems(HONEST) == []


@pytest.mark.fast
@pytest.mark.parametrize("word", HEDGE)
def test_every_listed_hedge_is_still_rejected(word):
    assert _hedge_problems(f"{word}, это хлопковая совка") == [
        f"хедж вместо вероятности: «{word}»"
    ]


@pytest.mark.fast
def test_real_hedge_is_rejected_in_context():
    assert _hedge_problems(REAL_HEDGE) == ["хедж вместо вероятности: «вероятно»"]


@pytest.mark.fast
@pytest.mark.parametrize(
    "text",
    [
        "оценка вероятности объекта опирается на численные веса",
        "вероятность версии пересчитана по кадрам",
        "предположительность вывода снята численным весом",
    ],
)
def test_words_that_merely_contain_a_hedge_pass(text):
    assert _hedge_problems(text) == []
