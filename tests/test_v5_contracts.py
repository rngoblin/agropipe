"""Контракты V5: состояние посева, здоровье растений, питание и управление (R10-H5-B).

Проверяется то, ради чего пакет и делался:

- статус посева считает код, а не модель, и никогда не утверждает, что
  осмотрено поле целиком;
- подтверждённых статусов в контракте нет вовсе – их нельзя выдать ни промптом,
  ни правкой JSON, потому что схема их не принимает;
- компоненты растения закрыты списком и ссылаются на наблюдения;
- числового индекса здоровья нет;
- питание, управление посевом, диагностика и защита разделены;
- безусловного назначения в питании нет, пока нет проверенных знаний;
- старые кейсы и старые reasoning.json читаются без миграции.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

import build_case
import field_condition as fc
from artifact_contracts import ArtifactContractError, validate_reasoning
from reasoning.CHECK_REASONING import check as check_reasoning
from template.case_schema import Case

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"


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


# --------------------------------------------------------- состояние посева

def test_observations_are_preserved_but_are_not_deviation_evidence():
    """R10-H5-D1, случаи B и D: наблюдение может описывать и отклонение, и норму.
    Признака полярности в контракте нет, поэтому сам факт наличия наблюдений
    отклонением не делает – ссылки сохраняются, статус остаётся недостаточным."""
    condition = fc.field_condition(_extraction(), _score())
    assert condition["status"] == fc.INSUFFICIENT_EVIDENCE
    assert condition["observation_refs"], "ссылки на наблюдения обязаны сохраняться"
    assert fc.DEVIATION_CONTRACT_MISSING in condition["basis_codes"]
    assert condition["scope"] == fc.SCOPE_SELECTED_FRAMES


def test_normal_looking_observation_never_becomes_a_deviation():
    """Случай D: наблюдение морфотипа, который прямо объявлен не вредным объектом."""
    extraction = _extraction()
    for observation in extraction["observations"]:
        observation["morphotype"] = "признак_спелости"
    condition = fc.field_condition(extraction, _score())
    assert condition["status"] != fc.DEVIATIONS_DETECTED


def test_insufficient_evidence_when_nothing_usable_was_recorded():
    """Случай A: наблюдений нет вовсе."""
    condition = fc.field_condition(_extraction(observations=[], frames=[]), _score())
    assert condition["status"] == fc.INSUFFICIENT_EVIDENCE
    assert fc.NO_USABLE_OBSERVATIONS in condition["basis_codes"]
    assert condition["observation_refs"] == []


def test_deviation_status_is_declared_but_unreachable_without_a_contract():
    """Случай C: контракт не несёт признака отклонения, поэтому статус не выдаётся."""
    assert fc.DEVIATIONS_DETECTED in fc.STATUSES
    for payload in (None, _extraction(), _extraction(observations=[], frames=[])):
        assert fc.field_condition(payload, _score())["status"] != fc.DEVIATIONS_DETECTED


def test_usable_frames_without_observations_are_not_health():
    """R10-H5-B.1: пустые наблюдения при пригодных кадрах и известной культуре
    не дают права сказать «отклонений нет» – это отсутствие данных."""
    extraction = _extraction(observations=[])
    for frame in extraction["frames"]:
        frame["contains"] = []
    condition = fc.field_condition(extraction, _score())
    assert condition["status"] == fc.INSUFFICIENT_EVIDENCE
    assert condition["observation_refs"] == []
    # граница осмотра стоит всегда и не зависит от статуса
    assert condition["scope"] == fc.SCOPE_SELECTED_FRAMES


def test_no_deviations_status_is_declared_but_never_returned():
    assert fc.NO_DEVIATIONS_DETECTED in fc.STATUSES
    extraction = _extraction(observations=[])
    for frame in extraction["frames"]:
        frame["contains"] = []
    for payload in (None, _extraction(), extraction, _extraction(observations=[], frames=[])):
        assert fc.field_condition(payload, _score())["status"] != fc.NO_DEVIATIONS_DETECTED


def test_missing_extraction_is_insufficient_evidence_not_health():
    condition = fc.field_condition(None, None)
    assert condition["status"] == fc.INSUFFICIENT_EVIDENCE
    assert fc.MISSING_EXTRACTION in condition["basis_codes"]


def test_confirmed_status_is_declared_but_never_returned():
    assert fc.SIGNIFICANT_PROBLEM_CONFIRMED in fc.STATUSES
    for extraction in (None, _extraction(), _extraction(observations=[], frames=[])):
        assert fc.field_condition(extraction, _score())["status"] != fc.SIGNIFICANT_PROBLEM_CONFIRMED


# ------------------------------------------------------- здоровье растений

def _health(**overrides) -> dict:
    row = {"component": "лист", "status": "DEVIATION_OBSERVED", "refs": ["obs_01"],
           "uncertainty": "осмотрены обращённые к камере стороны", "missing": ""}
    row.update(overrides)
    return row


def test_plant_health_schema_rejects_a_confirmed_component_status():
    data = _reasoning(plant_health=[_health(status="CONFIRMED_PROBLEM")])
    with pytest.raises(ArtifactContractError):
        validate_reasoning(data)


def test_plant_health_schema_rejects_an_unknown_component():
    data = _reasoning(plant_health=[_health(component="урожайность")])
    with pytest.raises(ArtifactContractError):
        validate_reasoning(data)


@pytest.mark.parametrize("row, fragment", [
    (_health(refs=[]), "отклонение требует ссылки"),
    # R10-H5-E, решение владельца: неоценённый компонент вправе ссылаться на
    # наблюдения, но ссылка не освобождает от объяснения, чего не хватило.
    (_health(status="NOT_ASSESSED", refs=["obs_01"], missing="   "), "чего не хватило"),
    (_health(status="NOT_ASSESSED", refs=[], missing=""), "чего не хватило"),
    (_health(status="NO_DEVIATION_OBSERVED", refs=[], uncertainty=""), "граница осмотра"),
    (_health(uncertainty="состояние 8 из 10"), "числовой индекс"),
    (_health(missing="поражено 40%"), "числовой индекс"),
])
def test_plant_health_rules(row, fragment):
    issues = check_reasoning(_reasoning(plant_health=[row]), _score(), _extraction())
    assert any(fragment in issue for issue in issues), issues


def test_plant_health_component_cannot_repeat():
    issues = check_reasoning(
        _reasoning(plant_health=[_health(), _health(refs=["obs_02"])]), _score(), _extraction())
    assert any("компонент повторяется" in issue for issue in issues), issues


def test_plant_health_refs_must_exist_in_extraction():
    issues = check_reasoning(
        _reasoning(plant_health=[_health(refs=["obs_99"])]), _score(), _extraction())
    assert any("obs_99" in issue for issue in issues), issues


# -------------------------------------------- питание и управление посевом

def _item(domain="питание", **overrides) -> dict:
    row = {"domain": domain, "objective": "уточнить обеспеченность азотом",
           "action": "отобрать почвенные пробы и сдать на анализ",
           "evidence_refs": ["obs_01"], "timing": "до ухода в зиму",
           "prerequisites": "", "limitations": "данных об обеспеченности нет",
           "status": "INVESTIGATE", "src": "memory"}
    row.update(overrides)
    return row


def test_unconditional_prescription_is_absent_from_the_contract():
    data = _reasoning(nutrition=[_item(status="ACTIONABLE")])
    with pytest.raises(ArtifactContractError):
        validate_reasoning(data)


def test_nutrition_and_management_are_separate_domains():
    issues = check_reasoning(
        _reasoning(nutrition=[_item(domain="управление_посевом")]), _score(), _extraction())
    assert any("domain" in issue for issue in issues), issues


@pytest.mark.parametrize("row, fragment", [
    (_item(status="CONDITIONAL", prerequisites=""), "без условий"),
    (_item(status="INSUFFICIENT_EVIDENCE", prerequisites="", limitations=""), "недостающие входные"),
    (_item(status="INVESTIGATE", objective=""), "вопрос, который закрывается"),

    (_item(evidence_refs=["obs_77"]), "obs_77"),
])
def test_nutrition_admission_rules(row, fragment):
    issues = check_reasoning(_reasoning(nutrition=[row]), _score(), _extraction())
    assert any(fragment in issue for issue in issues), issues


@pytest.mark.parametrize("crop, fragment", [
    ("озимая пшеница", "справочник не приложен"),
    ("кукуруза", "открытые пункты проверки"),
])
def test_attached_refbook_does_not_authorize_a_stronger_source(crop, fragment):
    """Приложен и проверен – разные вещи. Кукуруза приложена, но её справочник
    несёт открытые пункты needs_review, то есть проверенным источником не является.
    Состояние проверки читается из самого справочника, а не из флага в score."""
    extraction = _extraction()
    extraction["identification"]["crop"]["value"] = crop
    issues = check_reasoning(_reasoning(nutrition=[_item(src="refbook")]), _score(), extraction)
    assert any(fragment in issue for issue in issues), issues
    assert any("источник остаётся памятью" in issue for issue in issues), issues


def test_missing_review_record_is_not_a_review(tmp_path, monkeypatch):
    """Пустой needs_review – отсутствие замечаний, а не выполненная проверка."""
    import crop_domain
    refbook = tmp_path / "refbook"
    refbook.mkdir()
    (refbook / "corn.yaml").write_text("crop: кукуруза\nneeds_review: []\n", encoding="utf-8")
    monkeypatch.setattr(crop_domain, "REFBOOK_DIR", refbook)
    assert crop_domain.refbook_review_state("кукуруза") == crop_domain.REVIEW_NO_RECORD
    issues = check_reasoning(_reasoning(nutrition=[_item(src="refbook")]), _score(), _extraction())
    assert any("записи о проверке" in issue for issue in issues), issues


def test_memory_source_is_the_only_admissible_one_for_nutrition():
    issues = check_reasoning(_reasoning(nutrition=[_item(src="memory")]), _score(), _extraction())
    assert not any(issue.startswith("nutrition[") for issue in issues), issues


def test_conditional_autumn_feeding_passes_with_explicit_conditions():
    row = _item(
        status="CONDITIONAL",
        objective="оценить осеннюю подкормку",
        action="рассмотреть подкормку по листу",
        prerequisites="только после подтверждения причины осветления, подтверждения фазы, "
                      "повторного осмотра и проверки регламента и источника",
        limitations="данных об обеспеченности элементами нет, окно по температуре не установлено",
    )
    issues = check_reasoning(_reasoning(nutrition=[row]), _score(), _extraction())
    assert not any(issue.startswith("nutrition[") for issue in issues), issues


def test_invented_fertilizer_rate_is_rejected_in_the_nutrition_domain():
    row = _item(action="внести карбамид 10 кг/га по листу")
    issues = check_reasoning(_reasoning(nutrition=[row]), _score(), _extraction())
    assert any("кг/га" in issue for issue in issues), issues


# ---------------------------------------------- сборка и совместимость

def test_case_assembly_carries_the_new_nodes(tmp_path):
    case_dir = tmp_path / "case"
    case_dir.mkdir()
    (case_dir / "intake.md").write_text("представитель: Тест\nполе: поле 12\n", encoding="utf-8")
    for name, payload in (("extraction.json", _extraction()), ("score.json", _score())):
        (case_dir / name).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    reasoning = _reasoning(plant_health=[_health()], nutrition=[_item()],
                           agronomy=[_item(domain="управление_посевом")])
    data = build_case.build(reasoning, _score(), case_dir)

    assert data["field_condition"]["status"] == fc.INSUFFICIENT_EVIDENCE
    assert data["field_condition"]["observation_refs"]
    assert data["field_ref"] == {"value": "поле 12", "source": "intake",
                                 "provenance": "declared_by_sender_server_a"}
    assert data["plant_health"] and data["nutrition"] and data["agronomy"]
    Case.model_validate(data)


def test_declared_field_identifier_never_reaches_the_model_artifacts(tmp_path):
    case_dir = tmp_path / "case"
    case_dir.mkdir()
    (case_dir / "intake.md").write_text("поле: поле 12\n", encoding="utf-8")
    extraction = _extraction()
    assert extraction["field_context"]["field"]["value"] is None
    assert "поле 12" not in json.dumps(extraction, ensure_ascii=False)
    assert build_case.read_field_ref(case_dir)["value"] == "поле 12"


@pytest.mark.parametrize("line", ["поле: не заявлено\n", "представитель: Тест\n", ""])
def test_undeclared_field_identifier_is_absent_not_invented(tmp_path, line):
    case_dir = tmp_path / "case"
    case_dir.mkdir()
    (case_dir / "intake.md").write_text(line, encoding="utf-8")
    assert build_case.read_field_ref(case_dir) is None


def test_legacy_case_without_v5_nodes_still_validates():
    legacy = json.loads(
        (ROOT / "experiments/visual-v2/fixtures/buguruslan_corn.json").read_text(encoding="utf-8"))
    for key in ("field_condition", "field_ref", "plant_health", "nutrition", "agronomy"):
        assert key not in legacy
    case = Case.model_validate(legacy)
    assert case.field_condition is None
    assert case.plant_health == []


def test_legacy_reasoning_without_v5_sections_still_loads():
    legacy = _reasoning()
    for key in ("plant_health", "nutrition", "agronomy"):
        legacy.pop(key, None)
    # валидатор возвращает исходную полезную нагрузку как есть: старый артефакт
    # не обрастает новыми ключами, а потребитель получает пустые разделы
    loaded = validate_reasoning(legacy)
    for key in ("plant_health", "nutrition", "agronomy"):
        assert key not in loaded
        assert loaded.get(key, []) == []


def test_case_schema_rejects_an_unknown_v5_field():
    legacy = json.loads(
        (ROOT / "experiments/visual-v2/fixtures/buguruslan_corn.json").read_text(encoding="utf-8"))
    legacy["health_index"] = 72
    with pytest.raises(ValidationError):
        Case.model_validate(legacy)
