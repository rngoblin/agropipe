"""Строка «не определено» в ряду версий (AUDIT.md, В2; CLAUDE.md, правило 4).

Решение владельца:
- «не определено» всегда последняя строка ряда, при любом весе;
- сортировка по убыванию – только среди настоящих версий;
- ведущая версия и разрыв V1/V2 считаются без строки «не определено»;
- вес «не определено» не меньше веса ведущей – диагноз не установлен.

Одно и то же правило проверяется в двух местах, которые обязаны совпадать:
reasoning/CHECK_REASONING.py (JSON второго прохода) и
template/render.py::_lead_established (лист решения и полное заключение).
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

import template.render as render
from llm_execution.contracts import StageName
from llm_execution.normalization import normalize_stage_output
from reasoning.CHECK_REASONING import check as check_reasoning


ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "fixtures" / "reasoning_nut_saratov.json"
UNDETERMINED = "Не определено"


def _fixture() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _row(template: dict, name: str, p: int) -> dict:
    row = copy.deepcopy(template)
    row["name"] = name
    row["p"] = p
    return row


def _object_with(reasoning: dict, rows: list[tuple[str, int]]) -> dict:
    """Первый объект эталона с заданным рядом (имя, вес). Поля версий
    копируются из эталона, чтобы структурный контракт оставался целым."""
    obj = copy.deepcopy(reasoning["objects"][0])
    real_template = obj["versions"][0]
    und_template = next(v for v in obj["versions"] if v["name"].lower().startswith("не определ"))
    obj["versions"] = [
        _row(und_template if name == UNDETERMINED else real_template, name, p)
        for name, p in rows
    ]
    obj["note"] = ""
    return obj


def _problems_for(reasoning: dict, label: str) -> list[str]:
    return [item for item in check_reasoning(reasoning) if item.startswith(label)]


def _versions(rows: list[tuple[str, int]]) -> list[dict]:
    return [{"name": name, "p": p} for name, p in rows]


# ---------------------------------------------------------------- CHECK_REASONING


@pytest.mark.fast
def test_undetermined_row_must_be_last():
    reasoning = _fixture()
    label = reasoning["objects"][1]["label"]
    obj = reasoning["objects"][1]
    # строка ставится в середину ряда независимо от того, где она в эталоне
    und = next(v for v in obj["versions"] if v["name"] == UNDETERMINED)
    obj["versions"] = [v for v in obj["versions"] if v is not und]
    obj["versions"].insert(2, und)
    problems = _problems_for(reasoning, label)
    assert any("не последняя" in item for item in problems), problems


@pytest.mark.fast
def test_sorting_ignores_undetermined_row():
    reasoning = _fixture()
    obj = _object_with(reasoning, [("Версия A", 33), ("Версия B", 22), ("Версия C", 15),
                                   ("Версия D", 10), (UNDETERMINED, 20)])
    obj["note"] = "разрыв V1/V2 = 11 п.п., основная версия не выделяется"
    reasoning["objects"] = [obj]
    problems = _problems_for(reasoning, obj["label"])
    assert not any("не отсортирован" in item for item in problems), problems


@pytest.mark.fast
def test_real_versions_still_must_be_sorted():
    reasoning = _fixture()
    obj = _object_with(reasoning, [("Версия A", 22), ("Версия B", 33), ("Версия C", 15),
                                   ("Версия D", 10), (UNDETERMINED, 20)])
    reasoning["objects"] = [obj]
    problems = _problems_for(reasoning, obj["label"])
    assert any("не отсортирован" in item for item in problems), problems


@pytest.mark.fast
def test_gap_ignores_undetermined_row():
    reasoning = _fixture()
    obj = _object_with(reasoning, [("Версия A", 55), (UNDETERMINED, 45)])
    reasoning["objects"] = [obj]
    problems = _problems_for(reasoning, obj["label"])
    assert not any("разрыв" in item for item in problems), problems


@pytest.mark.fast
def test_undetermined_weight_equal_to_lead_means_not_established():
    reasoning = _fixture()
    obj = _object_with(reasoning, [("Версия A", 50), (UNDETERMINED, 50)])
    reasoning["objects"] = [obj]
    reasoning["verdict"]["diagnosis"] = "Версия A."
    problems = check_reasoning(reasoning)
    assert any("не помечен как неустановленный" in item for item in problems), problems


@pytest.mark.fast
def test_established_lead_does_not_require_not_established_mark():
    reasoning = _fixture()
    obj = _object_with(reasoning, [("Версия A", 55), ("Версия B", 30), (UNDETERMINED, 15)])
    reasoning["objects"] = [obj]
    reasoning["verdict"]["diagnosis"] = "Версия A."
    problems = check_reasoning(reasoning)
    assert not any("не помечен как неустановленный" in item for item in problems), problems


# ---------------------------------------------------------------- normalization.py


@pytest.mark.fast
def test_normalizer_keeps_undetermined_last_when_heavier_than_real_version():
    reasoning = _fixture()
    obj = _object_with(reasoning, [("Версия A", 33), ("Версия B", 22), ("Версия C", 15),
                                   ("Версия D", 10), (UNDETERMINED, 20)])
    reasoning["objects"] = [obj]
    normalized, provenance = normalize_stage_output(StageName.REASONING, reasoning)
    names = [row["name"] for row in normalized["objects"][0]["versions"]]
    assert names == ["Версия A", "Версия B", "Версия C", "Версия D", UNDETERMINED], names
    assert provenance is not None and not provenance.changed


@pytest.mark.fast
def test_normalizer_sorts_real_versions_and_moves_undetermined_to_end():
    reasoning = _fixture()
    obj = _object_with(reasoning, [("Версия B", 22), (UNDETERMINED, 20), ("Версия A", 33),
                                   ("Версия D", 10), ("Версия C", 15)])
    reasoning["objects"] = [obj]
    normalized, provenance = normalize_stage_output(StageName.REASONING, reasoning)
    rows = normalized["objects"][0]["versions"]
    assert [(row["name"], row["p"]) for row in rows] == [
        ("Версия A", 33), ("Версия B", 22), ("Версия C", 15), ("Версия D", 10), (UNDETERMINED, 20),
    ]
    assert provenance is not None and provenance.changed
    assert provenance.transformation_version == "2.0"
    assert provenance.undetermined_position == "last"
    problems = check_reasoning(normalized)
    assert not any("не последняя" in item or "не отсортирован" in item for item in problems), problems


# ---------------------------------------------------------------- render.py


@pytest.mark.fast
@pytest.mark.parametrize("rows, expected", [
    # единственная настоящая версия: разрыв к «не определено» не считается
    ([("Версия A", 55), (UNDETERMINED, 45)], True),
    # вес «не определено» равен весу ведущей – не установлен
    ([("Версия A", 50), (UNDETERMINED, 50)], False),
    # «не определено» тяжелее второй версии, разрыв считается к ней
    ([("Версия A", 50), ("Версия B", 20), (UNDETERMINED, 30)], True),
    ([("Версия A", 50), ("Версия B", 40), (UNDETERMINED, 10)], False),
    ([("Версия A", 45), ("Версия B", 20), (UNDETERMINED, 35)], False),
])
def test_lead_established_ignores_undetermined_row(rows, expected):
    from version_rows import lead_is_distinct
    assert lead_is_distinct(_versions(rows)) is expected
    assert render._lead_established(_versions(rows)) is False
