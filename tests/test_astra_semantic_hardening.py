from __future__ import annotations

import json
from pathlib import Path

import pytest

from extraction.CHECK_EXTRACTION import check as check_extraction
from reasoning.CHECK_REASONING import check as check_reasoning


ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"


def _extraction_case(tmp_path: Path) -> tuple[Path, dict]:
    case = tmp_path / "case"
    photos = case / "photos"
    photos.mkdir(parents=True)
    payload = json.loads((FIXTURES / "extraction_kukuruza_zerno.json").read_text())
    for frame in payload["frames"]:
        (photos / Path(frame["file"]).name).write_bytes(b"synthetic-jpeg")
    target = case / "extraction.json"
    target.write_text(json.dumps(payload, ensure_ascii=False))
    return target, payload


@pytest.mark.fast
def test_photos_present_requires_at_least_one_manifest_frame(tmp_path):
    target, payload = _extraction_case(tmp_path)
    payload["frames"] = []
    payload["observations"] = []
    payload["raw_tensions"] = []
    target.write_text(json.dumps(payload, ensure_ascii=False))
    problems = check_extraction(str(target))
    assert any("photos_present=true" in item for item in problems)


@pytest.mark.fast
def test_counts_provided_requires_meaningful_count(tmp_path):
    target, payload = _extraction_case(tmp_path)
    payload["counts"] = []
    target.write_text(json.dumps(payload, ensure_ascii=False))
    problems = check_extraction(str(target))
    assert any("counts_provided=true" in item for item in problems)


@pytest.mark.fast
def test_frame_must_belong_to_materialized_media_manifest(tmp_path):
    target, payload = _extraction_case(tmp_path)
    payload["frames"][0]["file"] = "media_999.jpg"
    target.write_text(json.dumps(payload, ensure_ascii=False))
    problems = check_extraction(str(target))
    assert any("media manifest" in item for item in problems)


def _reasoning_inputs():
    reasoning = json.loads((FIXTURES / "reasoning_kukuruza_zerno.json").read_text())
    score = json.loads((FIXTURES / "r09/score_kukuruza_zerno.json").read_text())
    extraction = json.loads((FIXTURES / "extraction_kukuruza_zerno.json").read_text())
    cropcalc = json.loads((FIXTURES / "cropcalc_kukuruza_zerno.json").read_text())
    return reasoning, score, extraction, cropcalc


@pytest.mark.fast
@pytest.mark.parametrize("claim, expected", [
    ("Лаборатория подтвердила хорошее качество зерна.", "лаборатория/анализ"),
    ("Вчера заморозков не было.", "заморозков"),
    ("Полевой осмотр подтвердил отсутствие токсичных грибов.", "грибах/патогенах"),
])
def test_unavailable_qualitative_evidence_is_rejected(claim, expected):
    reasoning, score, extraction, cropcalc = _reasoning_inputs()
    reasoning["verdict"]["action"] = claim
    problems = check_reasoning(reasoning, score, extraction, cropcalc)
    assert any(expected in item for item in problems)


@pytest.mark.fast
def test_lab_instruction_is_not_misread_as_invented_lab_result():
    reasoning, score, extraction, cropcalc = _reasoning_inputs()
    assert not any(
        "лаборатория/анализ" in item
        for item in check_reasoning(reasoning, score, extraction, cropcalc)
    )


@pytest.mark.fast
@pytest.mark.parametrize(
    ("text", "unexpected"),
    (
        (
            "Нужен лабораторный анализ, чтобы подтвердить качество зерна.",
            "лаборатория/анализ",
        ),
        (
            "Полевой осмотр нужен, чтобы подтвердить отсутствие токсичных грибов.",
            "грибах/патогенах",
        ),
        (
            "Заморозки: отсутствие не установлено.",
            "заморозков",
        ),
    ),
    ids=("lab-recommendation", "field-recommendation", "frost-uncertainty"),
)
def test_evidence_recommendations_and_explicit_uncertainty_are_not_assertions(
    text,
    unexpected,
):
    reasoning, score, extraction, cropcalc = _reasoning_inputs()
    reasoning["verdict"]["action"] = text
    assert not any(
        unexpected in item
        for item in check_reasoning(reasoning, score, extraction, cropcalc)
    )


@pytest.mark.fast
def test_benign_agronomic_morozostoykost_word_is_not_a_frost_observation():
    reasoning, score, extraction, cropcalc = _reasoning_inputs()
    reasoning["verdict"]["action"] = "Морозостойкость сорта была указана в справочнике."
    assert not any(
        "заморозков" in item
        for item in check_reasoning(reasoning, score, extraction, cropcalc)
    )
