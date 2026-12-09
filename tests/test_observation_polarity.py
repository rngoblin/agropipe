"""Полярность наблюдения, тождество локуса и сопоставление компонента (R10-H5-E).

Проверяется то, ради чего пакет делался:

- полярность объявляет первый проход, который видит кадры; код её не выводит;
- происхождение свидетельства не смешивается: фото – увидено, голос и текст –
  заявлено, `inferred` не устанавливает отклонения вовсе;
- сосуществование (отклонение на одном локусе, норма на другом) отличается от
  противоречия (противоположные прочтения одного локуса);
- настоящее противоречие не разрешается автоматически в пользу отклонения и при
  этом ни одна сторона не удаляется;
- принадлежность наблюдения компоненту растения проверяется совпадением двух
  артефактов и детерминированной таблицей, а не ключевыми словами;
- отсутствующий локус не устанавливает статус компонента;
- «отклонений нет» и подтверждённые статусы остаются недостижимыми;
- старые артефакты читаются без миграции.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

import field_condition as fc
import plant_components as pc
from artifact_contracts import (
    COMPARISON_KINDS,
    OBSERVATION_LOCI,
    PLANT_HEALTH_COMPONENTS,
    POLARITY_VALUES,
    ArtifactContractError,
    load_extraction,
    validate_extraction,
    validate_reasoning,
)
from extraction.CHECK_EXTRACTION import check as check_extraction
from llm_execution.evidence import digest
from llm_execution.openai_provider import structured_output_schema
from reasoning.CHECK_REASONING import check as check_reasoning

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"
EXTRACTION_FIXTURES = (
    "extraction_kukuruza_zerno.json",
    "extraction_kukuruza_silos.json",
    "extraction_nut_saratov.json",
)
# Пин схемы второго прохода. Пакет R10-H5-E её не менял (все правила
# согласованности живут в CHECK_REASONING), а R10-KNOWLEDGE-P1 изменил
# намеренно: в `Hypothesis` и `AgronomicRecommendation` добавлено
# необязательное поле `knowledge_refs`, плюс узел `KnowledgeRef` в `$defs`.
# Пин остаётся, чтобы следующее изменение схемы снова было решением, а не
# побочным эффектом; при изменении обновлять вместе с причиной.
#   3bde9ba (до H5-E):      sha256:e31b3d5729a94abe…
#   c414a3b (после H5-E7):  sha256:e31b3d5729a94abe… – тот же
REASONING_SCHEMA_SHA256 = (
    "sha256:13422da772cf2d42ddead87aba32d8a07682f3f22bbaa07c190c5ec41a1ec4db"
)


# --------------------------------------------------------------- материалы

def _extraction(**overrides) -> dict:
    data = json.loads((FIXTURES / "extraction_kukuruza_zerno.json").read_text(encoding="utf-8"))
    data.update(overrides)
    return data


def _reasoning(**overrides) -> dict:
    data = json.loads((FIXTURES / "reasoning_kukuruza_zerno.json").read_text(encoding="utf-8"))
    data.update(overrides)
    return data


def _score() -> dict:
    return json.loads((FIXTURES / "r09/score_kukuruza_zerno.json").read_text(encoding="utf-8"))


def _polarity(value="отклонение", kind="соседние_объекты_в_кадре", **overrides) -> dict:
    row = {
        "value": value,
        "feature": "жёлтая полоса вдоль центральной жилки листа среднего яруса",
        "comparison_kind": kind,
        "comparison": "на листьях того же яруса соседних растений в кадре полосы нет",
    }
    row.update(overrides)
    return row


def _norm_polarity(**overrides) -> dict:
    row = _polarity(
        value="норма",
        kind="ожидаемый_вид",
        feature="окраска листа среднего яруса ровная, осветления нет",
        comparison="совпадает с ожидаемым видом листа этого яруса в заявленной фазе",
    )
    row.update(overrides)
    return row


def _marked(polarities: dict[str, dict], loci: dict[str, str] | None = None,
            **overrides) -> dict:
    """Фикстура с объявленной полярностью и локусами на существующих наблюдениях."""
    data = _extraction(**overrides)
    default_loci = {"obs_01": "генеративный_орган", "obs_02": "рядок_массив"}
    loci = {**default_loci, **(loci or {})}
    for observation in data["observations"]:
        observation["locus"] = loci.get(observation["id"])
        observation["polarity"] = polarities.get(observation["id"])
    return data


def _reported(data: dict, source: str, polarity: dict | None = None,
              locus: str = "лист", observation_id: str = "obs_03") -> dict:
    """Добавляет заявленное хозяйством наблюдение без кадра."""
    data["observations"].append({
        "id": observation_id,
        "morphotype": "пятно_хлороз",
        "what": "осветление листьев",
        "appearance": "жёлтая полоса вдоль жилки",
        "location": "средний ярус, со слов представителя хозяйства",
        "size": {"value": None, "scale_reference": None},
        "count": {"value": None, "unit": None, "note": "учёта не было"},
        "freshness": None,
        "frames": [],
        "confidence": 0.5,
        "source": source,
        "note": "передано на словах",
        "locus": locus,
        "polarity": polarity if polarity is not None else _polarity(),
    })
    return data


def _gate(tmp_path: Path, payload: dict) -> list[str]:
    """Полная проверка первого прохода на разложенном кейсе."""
    photos = tmp_path / "photos"
    photos.mkdir(exist_ok=True)
    for frame in payload.get("frames", []):
        (photos / frame["file"]).write_bytes(b"")
    path = tmp_path / "extraction.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return check_extraction(str(path))


def _health(**overrides) -> dict:
    row = {"component": "рост_и_развитие", "status": "DEVIATION_OBSERVED",
           "refs": ["obs_01"], "uncertainty": "осмотрен разлом одного початка",
           "missing": ""}
    row.update(overrides)
    return row


# ------------------------------------------------------- шаг 1: контракт

@pytest.mark.parametrize("name", EXTRACTION_FIXTURES)
def test_old_artifacts_remain_valid_without_the_new_fields(name):
    payload = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    loaded = validate_extraction(payload)
    for observation in loaded["observations"]:
        for key in ("polarity", "locus", "same_locus_as"):
            assert key not in observation


def test_loader_does_not_inject_the_new_keys():
    """Признак старого артефакта – отсутствие ключа, поэтому загрузчик обязан
    возвращать исходную полезную нагрузку без подстановки значений по умолчанию.
    Если загрузчик однажды начнёт отдавать model_dump(), детектор сломается молча."""
    loaded = load_extraction(FIXTURES / "extraction_kukuruza_zerno.json")
    assert all("locus" not in o for o in loaded["observations"])
    assert all("polarity" not in o for o in loaded["observations"])


@pytest.mark.parametrize("missing", ["value", "feature", "comparison_kind", "comparison"])
def test_polarity_requires_every_field(missing):
    polarity = _polarity()
    polarity.pop(missing)
    with pytest.raises(ArtifactContractError):
        validate_extraction(_marked({"obs_01": polarity}))


@pytest.mark.parametrize("payload", [
    {"obs_01": _polarity(value="подтверждённое_отклонение")},
    {"obs_01": _polarity(kind="интуиция")},
])
def test_polarity_vocabularies_are_closed(payload):
    with pytest.raises(ArtifactContractError):
        validate_extraction(_marked(payload))


def test_locus_vocabulary_is_closed():
    with pytest.raises(ArtifactContractError):
        validate_extraction(_marked({}, loci={"obs_01": "урожайность"}))


def test_numeric_polarity_assessment_is_not_expressible():
    polarity = _polarity()
    polarity["severity"] = 40
    with pytest.raises(ArtifactContractError):
        validate_extraction(_marked({"obs_01": polarity}))


def test_same_locus_as_uses_the_existing_observation_vocabulary():
    schema = structured_output_schema("extraction")
    observation = schema["$defs"]["Observation"]["properties"]
    assert {"$ref": "#/$defs/ObservationRef"} in observation["same_locus_as"]["anyOf"]


def test_provider_extraction_schema_requires_the_new_fields():
    schema = structured_output_schema("extraction")
    observation = schema["$defs"]["Observation"]
    for key in ("polarity", "locus", "same_locus_as"):
        assert key in observation["required"]
    polarity = schema["$defs"]["ObservationPolarity"]
    assert polarity["required"] == ["value", "feature", "comparison_kind", "comparison"]
    assert polarity["properties"]["value"]["enum"] == [
        "отклонение", "норма", "неоднозначно"]


def test_provider_reasoning_schema_matches_the_pin():
    assert digest(structured_output_schema("reasoning")) == REASONING_SCHEMA_SHA256


# ------------------------------------------------- шаг 2: таблица локусов

def test_mapping_covers_every_locus_and_every_component():
    assert tuple(pc.COMPONENTS_BY_LOCUS) == OBSERVATION_LOCI
    covered = set().union(*pc.COMPONENTS_BY_LOCUS.values())
    assert covered == set(PLANT_HEALTH_COMPONENTS)


def test_soil_surface_carries_no_plant_component():
    assert pc.components_for("почва_поверхность") == frozenset()


def test_missing_locus_supports_no_component():
    assert pc.components_for(None) == frozenset()
    for component in PLANT_HEALTH_COMPONENTS:
        assert not pc.supports(component, None)


def test_mapping_only_permits_references():
    """Таблица разрешает ссылку и ничего не выводит: ни диагноза, ни тяжести,
    ни причины, ни назначения. Поэтому своей логики в модуле ровно две функции,
    и обе отвечают на один вопрос – вправе ли компонент опереться на локус."""
    own = {name for name, value in vars(pc).items()
           if callable(value) and getattr(value, "__module__", None) == "plant_components"}
    assert own == {"components_for", "supports"}
    for allowed in pc.COMPONENTS_BY_LOCUS.values():
        assert allowed <= set(PLANT_HEALTH_COMPONENTS)


# ------------------------------------------- шаг 3: вход, CHECK_EXTRACTION

def test_photo_deviation_with_usable_evidence_passes(tmp_path):
    assert _gate(tmp_path, _marked({"obs_01": _polarity()})) == []


@pytest.mark.parametrize("source", ["voice", "text"])
def test_reported_deviation_passes_the_gate(tmp_path, source):
    assert _gate(tmp_path, _reported(_marked({}), source)) == []


def test_inferred_deviation_is_rejected(tmp_path):
    issues = _gate(tmp_path, _reported(_marked({}), "inferred"))
    assert any("inferred" in issue for issue in issues), issues


def test_zero_confidence_deviation_is_rejected(tmp_path):
    data = _marked({"obs_01": _polarity()})
    data["observations"][0]["confidence"] = 0
    issues = _gate(tmp_path, data)
    assert any("confidence" in issue for issue in issues), issues


def test_photo_deviation_without_a_usable_frame_is_rejected(tmp_path):
    data = _marked({"obs_01": _polarity()})
    for frame in data["frames"]:
        if frame["slot"] == "РАЗЛОМ":
            frame["usable"] = False
            frame["quality_note"] = "смазан"
    issues = _gate(tmp_path, data)
    assert any("пригодн" in issue for issue in issues), issues


def test_polarity_without_a_locus_is_rejected(tmp_path):
    data = _marked({"obs_01": _polarity()}, loci={"obs_01": None})
    issues = _gate(tmp_path, data)
    assert any("локус" in issue for issue in issues), issues


@pytest.mark.parametrize("overrides", [
    {"feature": "   "},
    {"comparison": ""},
    {"comparison": "отклонение от нормы"},
    {"feature": "ненормально"},
    {"comparison": "не соответствует норме."},
])
def test_vacuous_justification_is_rejected(tmp_path, overrides):
    data = _marked({"obs_01": _polarity(**overrides)})
    issues = _gate(tmp_path, data)
    assert any("обоснование" in issue for issue in issues), issues


def test_restated_comparison_is_rejected(tmp_path):
    data = _marked({"obs_01": _polarity()})
    observation = data["observations"][0]
    observation["polarity"]["comparison"] = observation["appearance"]
    issues = _gate(tmp_path, data)
    assert any("пересказ" in issue for issue in issues), issues


@pytest.mark.parametrize("text", ["по всему полю полоса на листьях",
                                   "на всей площади посева окраска ровная"])
def test_field_wide_claim_inside_polarity_is_rejected(tmp_path, text):
    data = _marked({"obs_01": _polarity(comparison=text)})
    issues = _gate(tmp_path, data)
    assert any("поле" in issue for issue in issues), issues


def test_impossible_comparison_belongs_only_to_the_indeterminate_value(tmp_path):
    bad = _marked({"obs_01": _polarity(kind="сравнение_невозможно")})
    assert any("сравнение_невозможно" in issue for issue in _gate(tmp_path, bad))
    good = _marked({"obs_01": _polarity(
        value="неоднозначно", kind="сравнение_невозможно",
        feature="осветление вдоль жилки на одном листе",
        comparison="соседних листьев того же яруса в кадре нет, сравнить не с чем")})
    assert _gate(tmp_path, good) == []


def test_same_locus_as_must_point_at_an_existing_other_observation(tmp_path):
    dangling = _marked({})
    dangling["observations"][0]["same_locus_as"] = "obs_77"
    assert any("obs_77" in issue for issue in _gate(tmp_path, dangling))
    itself = _marked({})
    itself["observations"][0]["same_locus_as"] = "obs_01"
    assert any("само с собой" in issue for issue in _gate(tmp_path, itself))


def test_one_locus_class_declares_one_locus(tmp_path):
    data = _marked({})
    data["observations"][1]["same_locus_as"] = "obs_01"
    issues = _gate(tmp_path, data)
    assert any("один локус" in issue for issue in issues), issues


def test_contradiction_inside_a_locus_class_must_be_declared(tmp_path):
    data = _marked({"obs_01": _polarity(), "obs_02": _norm_polarity()},
                   loci={"obs_02": "генеративный_орган"})
    data["observations"][1]["same_locus_as"] = "obs_01"
    issues = _gate(tmp_path, data)
    assert any("raw_tensions" in issue for issue in issues), issues

    data["raw_tensions"] = [{"a": "obs_01", "b": "obs_02",
                             "fact": "один и тот же срез прочитан двумя способами",
                             "note": "сохранено как противоречие"}]
    assert _gate(tmp_path, data) == []


@pytest.mark.parametrize("value", ["отклонение", "норма", "неоднозначно"])
def test_morphotype_and_polarity_are_independent(value):
    """Решение владельца: запрета на пару «признак спелости плюс отклонение» нет.
    Контракт принимает любой морфотип с любой полярностью; допуск даёт обоснование."""
    from artifact_contracts import Observation

    for morphotype in Observation.model_fields["morphotype"].annotation.__args__:
        data = _marked({"obs_01": _polarity(value=value)})
        data["observations"][0]["morphotype"] = morphotype
        validate_extraction(data)


@pytest.mark.parametrize("text, fragment", [
    ("вероятно, осветление вдоль жилки", "хедж"),
    ("признаки фузариоз на листе среднего яруса", "видовое название"),
])
def test_existing_document_bans_reach_the_new_fields(tmp_path, text, fragment):
    data = _marked({"obs_01": _polarity(feature=text)})
    issues = _gate(tmp_path, data)
    assert any(fragment in issue for issue in issues), issues


# -------------------------------------- шаг 4: статус, field_condition

def test_photo_deviation_gives_deviations_detected():
    condition = fc.field_condition(_marked({"obs_01": _polarity()}), _score())
    assert condition["status"] == fc.DEVIATIONS_DETECTED
    assert condition["deviation_refs"] == ["obs_01"]
    assert condition["observed_deviation_refs"] == ["obs_01"]
    assert condition["reported_deviation_refs"] == []
    assert condition["scope"] == fc.SCOPE_SELECTED_FRAMES


@pytest.mark.parametrize("source", ["voice", "text"])
def test_reported_deviation_is_not_visual_detection(source):
    """Решение владельца 3: голос и текст – заявленное свидетельство. Оно не
    сливается с увиденным и не выдаёт статус обнаружения."""
    condition = fc.field_condition(_reported(_marked({}), source), _score())
    assert condition["status"] == fc.INSUFFICIENT_EVIDENCE
    assert fc.DEVIATION_REPORTED_NOT_CONFIRMED in condition["basis_codes"]
    assert condition["reported_deviation_refs"] == ["obs_03"]
    assert condition["observed_deviation_refs"] == []
    assert condition["deviation_refs"] == ["obs_03"]


def test_inferred_deviation_never_reaches_the_status():
    condition = fc.field_condition(_reported(_marked({}), "inferred"), _score())
    assert condition["status"] == fc.INSUFFICIENT_EVIDENCE
    assert condition["deviation_refs"] == []
    assert fc.DEVIATION_REPORTED_NOT_CONFIRMED not in condition["basis_codes"]


def test_coexistence_across_distinct_loci_keeps_the_deviation():
    data = _marked({"obs_01": _polarity(), "obs_02": _norm_polarity()})
    condition = fc.field_condition(data, _score())
    assert condition["status"] == fc.DEVIATIONS_DETECTED
    assert condition["deviation_refs"] == ["obs_01"]
    assert condition["contradicted_refs"] == []


def test_contradiction_on_one_locus_resolves_to_neither_side():
    """Решение владельца 5: настоящее противоречие не разрешается в пользу
    отклонения. И не удаляется: обе записи остаются видимыми."""
    data = _marked({"obs_01": _polarity(), "obs_02": _norm_polarity()},
                   loci={"obs_02": "генеративный_орган"})
    data["observations"][1]["same_locus_as"] = "obs_01"
    condition = fc.field_condition(data, _score())
    assert condition["status"] == fc.INSUFFICIENT_EVIDENCE
    assert fc.POLARITY_CONTRADICTION in condition["basis_codes"]
    assert condition["deviation_refs"] == []
    assert condition["contradicted_refs"] == ["obs_01", "obs_02"]
    assert set(condition["observation_refs"]) >= {"obs_01", "obs_02"}


def test_uncontradicted_deviation_survives_a_contradiction_elsewhere():
    data = _marked({"obs_01": _polarity(), "obs_02": _norm_polarity()},
                   loci={"obs_02": "генеративный_орган"})
    data["observations"][1]["same_locus_as"] = "obs_01"
    data = _reported(data, "photo", locus="лист", observation_id="obs_03")
    data["observations"][-1]["frames"] = ["ВПЛОТНУЮ"]
    data["frames"].append({"slot": "ВПЛОТНУЮ", "file": "close.jpg", "usable": True,
                           "quality_note": "резкий", "scale_reference": None,
                           "persons_in_frame": False, "contains": ["obs_03"]})
    condition = fc.field_condition(data, _score())
    assert condition["status"] == fc.DEVIATIONS_DETECTED
    assert condition["deviation_refs"] == ["obs_03"]
    assert condition["contradicted_refs"] == ["obs_01", "obs_02"]


def test_norms_only_never_claim_health():
    data = _marked({"obs_01": _norm_polarity(), "obs_02": _norm_polarity()})
    condition = fc.field_condition(data, _score())
    assert condition["status"] == fc.INSUFFICIENT_EVIDENCE
    assert fc.SURVEY_COMPLETENESS_CONTRACT_MISSING in condition["basis_codes"]
    assert condition["status"] != fc.NO_DEVIATIONS_DETECTED


def test_indeterminate_only_is_insufficient():
    polarity = _polarity(value="неоднозначно", kind="сравнение_невозможно",
                         comparison="сравнить не с чем: соседних листьев в кадре нет")
    condition = fc.field_condition(_marked({"obs_01": polarity}), _score())
    assert condition["status"] == fc.INSUFFICIENT_EVIDENCE
    assert condition["deviation_refs"] == []


def test_old_artifact_status_and_codes_are_unchanged():
    condition = fc.field_condition(_extraction(), _score())
    assert condition["status"] == fc.INSUFFICIENT_EVIDENCE
    assert fc.DEVIATION_CONTRACT_MISSING in condition["basis_codes"]
    assert condition["observation_refs"] == ["obs_01", "obs_02"]
    assert condition["deviation_refs"] == []


@pytest.mark.parametrize("polarities", [
    {},
    {"obs_01": _polarity()},
    {"obs_01": _norm_polarity(), "obs_02": _norm_polarity()},
    {"obs_01": _polarity(), "obs_02": _norm_polarity()},
])
def test_health_and_confirmed_statuses_stay_unreachable(polarities):
    status = fc.field_condition(_marked(polarities), _score())["status"]
    assert status not in (fc.NO_DEVIATIONS_DETECTED, fc.SIGNIFICANT_PROBLEM_CONFIRMED)


def test_polarity_changes_neither_score_nor_diagnostic_admission():
    """Решение владельца 5: сопоставление ничего не выводит о диагнозе и тяжести.
    Полярность не трогает достоверность, режим и признак установленного диагноза."""
    from diagnostic_policy import diagnostic_mode
    from diagnostic_presentation import diagnostic_status
    from reasoning.SCORE import score as compute_score

    plain, marked = _extraction(), _marked({"obs_01": _polarity()})
    assert compute_score(marked) == compute_score(plain)
    assert diagnostic_mode(marked, _score()).mode == diagnostic_mode(plain, _score()).mode
    assert diagnostic_status(_reasoning()).established is False


# --------------------------------- шаг 5: согласованность, CHECK_REASONING

def _check(reasoning_rows: list[dict], extraction: dict) -> list[str]:
    return check_reasoning(_reasoning(plant_health=reasoning_rows), _score(), extraction)


def test_deviation_observed_requires_a_marked_deviation():
    marked = _marked({"obs_01": _norm_polarity()})
    issues = _check([_health()], marked)
    assert any("не отмечено отклонением" in issue for issue in issues), issues


def test_deviation_observed_passes_on_a_marked_deviation():
    marked = _marked({"obs_01": _polarity()})
    assert not any(i.startswith("plant_health[") for i in _check([_health()], marked))


def test_component_must_match_the_declared_locus():
    marked = _marked({"obs_01": _polarity()})
    issues = _check([_health(component="лист")], marked)
    assert any("локус" in issue for issue in issues), issues


def test_reference_without_a_locus_cannot_establish_a_component():
    marked = _marked({"obs_01": _polarity()}, loci={"obs_01": None})
    issues = _check([_health()], marked)
    assert any("локус" in issue for issue in issues), issues


def test_soil_surface_reference_cannot_establish_a_component():
    marked = _marked({"obs_01": _polarity()}, loci={"obs_01": "почва_поверхность"})
    issues = _check([_health()], marked)
    assert any("локус" in issue for issue in issues), issues


def test_no_deviation_observed_requires_a_marked_norm():
    marked = _marked({"obs_01": _norm_polarity()})
    row = _health(status="NO_DEVIATION_OBSERVED")
    assert not any(i.startswith("plant_health[") for i in _check([row], marked))
    empty = _health(status="NO_DEVIATION_OBSERVED", refs=[])
    assert any("осмотренной нормы" in i for i in _check([empty], marked))


def test_no_deviation_observed_is_rejected_when_a_deviation_is_referenced():
    marked = _marked({"obs_01": _polarity(), "obs_02": _norm_polarity()},
                     loci={"obs_02": "генеративный_орган"})
    row = _health(status="NO_DEVIATION_OBSERVED", refs=["obs_01", "obs_02"])
    issues = _check([row], marked)
    assert any("отклонение" in issue for issue in issues), issues


def test_not_assessed_may_reference_but_must_explain():
    """Решение владельца 1: ссылки допускаются, объяснение обязательно."""
    polarity = _polarity(value="неоднозначно", kind="сравнение_невозможно",
                         comparison="сравнить не с чем: в кадре один орган")
    marked = _marked({"obs_01": polarity})
    good = _health(status="NOT_ASSESSED", refs=["obs_01"],
                   missing="нет кадра второго растения для сравнения")
    assert not any(i.startswith("plant_health[") for i in _check([good], marked))
    silent = _health(status="NOT_ASSESSED", refs=["obs_01"], missing="  ")
    assert any("чего не хватило" in i for i in _check([silent], marked))


def test_not_assessed_cannot_demote_a_standing_deviation():
    marked = _marked({"obs_01": _polarity()})
    row = _health(status="NOT_ASSESSED", refs=["obs_01"], missing="нет второго кадра")
    issues = _check([row], marked)
    assert any("не понижается" in issue for issue in issues), issues


def test_contradicted_evidence_forces_not_assessed():
    """Решение владельца 5 на уровне компонента: ни одна сторона не выигрывает."""
    marked = _marked({"obs_01": _polarity(), "obs_02": _norm_polarity()},
                     loci={"obs_02": "генеративный_орган"})
    marked["observations"][1]["same_locus_as"] = "obs_01"
    marked["raw_tensions"] = [{"a": "obs_01", "b": "obs_02",
                               "fact": "один срез прочитан двумя способами",
                               "note": "сохранено"}]
    refs = ["obs_01", "obs_02"]
    assert any("не отмечено отклонением" in i
               for i in _check([_health(refs=refs)], marked))
    assert any("осмотренной нормы" in i
               for i in _check([_health(status="NO_DEVIATION_OBSERVED", refs=refs)], marked))
    rescued = _health(status="NOT_ASSESSED", refs=refs,
                      missing="прочтение среза противоречиво, нужен повторный кадр")
    assert not any(i.startswith("plant_health[") for i in _check([rescued], marked))


# ------------------------------------------- промпты против контракта (E7)

EXTRACTION_PROMPT = ROOT / "extraction/EXTRACTION_2.0.md"
REASONING_PROMPT = ROOT / "reasoning/REASONING_2.0.md"


def _enumeration(heading: str) -> str:
    """Абзац-перечисление вида «`a` · `b` · `c`» из нужного раздела промпта.

    Проверять вхождение значения в файл целиком недостаточно: значение может
    упоминаться в пояснении рядом, а из самого перечня выпасть. Поймано на
    намеренной поломке: `почва_поверхность` исчез из списка и остался в тексте.
    """
    text = EXTRACTION_PROMPT.read_text(encoding="utf-8")
    start = text.index(heading) + len(heading)
    end = text.find("\n###", start)
    section = text[start:end if end != -1 else None]
    listing = [block for block in section.split("\n\n") if " · " in block]
    assert listing, f"в разделе {heading} нет перечисления"
    return listing[0]


@pytest.mark.parametrize("value", OBSERVATION_LOCI)
def test_extraction_prompt_enumerates_every_locus(value):
    """Словарь локусов в промпте и в контракте – один и тот же. Промпт, который
    не называет значение, заставляет первый проход его выдумывать, а промпт,
    называющий лишнее, валит ответ на схеме."""
    assert f"`{value}`" in _enumeration("### Локус")


@pytest.mark.parametrize("value", COMPARISON_KINDS)
def test_extraction_prompt_enumerates_every_comparison_kind(value):
    assert f"`{value}`" in _enumeration("### Обоснование: два поля, не одно")


@pytest.mark.parametrize("value", POLARITY_VALUES)
def test_extraction_prompt_tabulates_every_polarity_value(value):
    text = EXTRACTION_PROMPT.read_text(encoding="utf-8")
    start = text.index("### Полярность")
    table = text[start:text.index("###", start + 1)]
    assert f"| `{value}` |" in table


@pytest.mark.parametrize("field", ["locus", "same_locus_as", "polarity",
                                    "comparison_kind", "feature", "comparison"])
def test_extraction_prompt_names_every_new_field(field):
    assert field in EXTRACTION_PROMPT.read_text(encoding="utf-8")


def test_reasoning_prompt_describes_the_inherited_polarity():
    """Второй проход обязан знать, что полярность приходит из первого прохода и
    не пересматривается, иначе §7.1 снова начнёт учить отменённым правилам."""
    text = REASONING_PROMPT.read_text(encoding="utf-8")
    for fragment in ("polarity", "locus", "same_locus_as", "не пересматрива"):
        assert fragment in text


def test_reasoning_prompt_no_longer_requires_empty_refs_for_not_assessed():
    """Решение владельца 1 отменило прежнее правило. Промпт не должен его
    сохранять: он учил бы тому, что код теперь отвергает."""
    text = REASONING_PROMPT.read_text(encoding="utf-8")
    assert "`refs` пуст" not in text


def test_legacy_reasoning_rules_are_unchanged_without_polarity():
    plain = _extraction()
    assert not any(i.startswith("plant_health[")
                   for i in _check([_health(component="лист")], plain))
    assert any("отклонение требует ссылки" in i
               for i in _check([_health(refs=[])], plain))
