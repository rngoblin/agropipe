"""Два правила, которые до сих пор держались только схемой провайдера.

Образцы нарушений – настоящие ответы Opus 5 по эталону ext-conflicting-dates,
снятые на замере 2026-09-16 без структурированного вывода. Без схемы оба
правила нарушались: ссылки в raw_tensions уходили на имя поля или на свободный
текст (4 отказа из 9), count.note пропадал.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from artifact_contracts import ArtifactContractError
from extraction.CHECK_EXTRACTION import check as check_extraction


ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"
REGRESSIONS = FIXTURES / "eval" / "regressions"
PROMPT = ROOT / "extraction" / "EXTRACTION_2.0.md"


def _case(tmp_path: Path, payload: dict) -> Path:
    case = tmp_path / "case"
    photos = case / "photos"
    photos.mkdir(parents=True)
    for frame in payload["frames"]:
        (photos / Path(frame["file"]).name).write_bytes(b"synthetic-jpeg")
    target = case / "extraction.json"
    target.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return target


def _sample(name: str) -> dict:
    return json.loads((REGRESSIONS / name).read_text(encoding="utf-8"))


@pytest.mark.fast
@pytest.mark.parametrize(
    ("sample", "expected"),
    [
        ("a_20260916_ext_count_note_missing.json", "count.note"),
        ("a_20260916_ext_tension_ref_timing.json", "raw_tensions"),
        ("a_20260916_ext_tension_ref_free_text.json", "raw_tensions"),
    ],
)
def test_recorded_violations_are_rejected(tmp_path, sample, expected):
    target = _case(tmp_path, _sample(sample))
    with pytest.raises(ArtifactContractError, match=expected):
        check_extraction(str(target))


@pytest.mark.fast
def test_tension_reference_must_exist_among_observations(tmp_path):
    """Две половины правила ловятся разными уровнями и обе должны ловиться.

    Ссылка не вида obs_NN не проходит контракт, ссылка на несуществующее
    наблюдение – содержательную проверку.
    """
    payload = _sample("a_20260916_ext_tension_ref_timing.json")
    identifiers = [item["id"] for item in payload["observations"]]
    for tension in payload["raw_tensions"]:
        tension["a"], tension["b"] = identifiers[0], identifiers[1]
    assert check_extraction(str(_case(tmp_path, payload))) == []

    payload["raw_tensions"][0]["b"] = "obs_99"
    problems = check_extraction(str(_case(tmp_path / "second", payload)))
    assert problems == ["raw_tensions ссылается на несуществующее obs_99"]


@pytest.mark.fast
def test_count_note_may_be_empty_but_must_be_present(tmp_path):
    payload = _sample("a_20260916_ext_count_note_missing.json")
    for observation in payload["observations"]:
        observation["count"].setdefault("note", "")
    assert check_extraction(str(_case(tmp_path, payload))) == []

    del payload["observations"][0]["count"]["note"]
    with pytest.raises(ArtifactContractError, match="count.note"):
        check_extraction(str(_case(tmp_path / "second", payload)))


@pytest.mark.fast
def test_prompt_states_both_rules():
    prompt = PROMPT.read_text(encoding="utf-8")
    assert "только идентификаторы наблюдений вида `obs_NN`" in prompt
    assert "`count.note` заполняется всегда" in prompt
    # Оба правила продублированы в самопроверке перед выдачей.
    tail = prompt.split("## 12. Самопроверка перед выдачей", 1)[1]
    assert "`obs_NN`, и оба есть в `observations`" in tail
    assert "заполненного `count` заполнен и `note`" in tail
