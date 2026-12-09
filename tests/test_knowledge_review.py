"""Адресная проверка записей справочника (R10-KNOWLEDGE-P1).

Проверяется то, ради чего пакет делался:

- проверка адресуется **записью**: проверенная запись не делает проверенными ни
  соседнюю, ни раздел, ни файл;
- наследуется только запрет: открытый `needs_review` на предке закрывает
  запись, и добавление `item_id` этот запрет не обходит;
- закрытое поведение по каждому случаю: нет проверки, нет источника, пустой
  локатор, расхождение дайджеста, истёкший срок, две проверки на запись,
  неразрешённое использование, отказ проверяющего;
- ссылка не проверка, проверка не диагноз и не назначение: перечень допусков
  физически не содержит препаратов, норм и порогов;
- `src: refbook` требует названной, проверенной записи своей культуры;
  `src: memory` ссылок не несёт;
- обратная совместимость: действующие справочники не содержат ни одной записи
  о проверке, и ни одна запись не становится проверенной сама.

Манифесты и реестр источников в тестах синтетические: выдуманных решений о
проверке в репозиторий не кладём, поэтому настоящие `refbook/review/*.yaml`
пусты, а наполненные варианты собираются во временном каталоге.
"""
from __future__ import annotations

import shutil
from datetime import date
from pathlib import Path

import pytest
import yaml

import knowledge_review as kr
from artifact_contracts import (
    APPROVED_USES,
    ArtifactContractError,
    validate_knowledge_review,
    validate_knowledge_sources,
    validate_reasoning,
)
from reasoning.CHECK_REASONING import check as check_reasoning

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"
CORN_SET = "refbook:corn"
ITEM = "corn-phase-milk-wax"          # запись фазы: `needs_review` её не касается
FLAGGED_ITEM = "corn-maturity-mid"     # внутри раздела с открытым пунктом проверки
SOURCE = "stage-source-01"


# --------------------------------------------------------------- материалы

def _refbook_dir(tmp_path: Path) -> Path:
    """Копия действующих справочников плюс место под манифесты."""
    directory = tmp_path / "refbook"
    (directory / "review").mkdir(parents=True)
    for name in ("corn.yaml", "sunflower.yaml"):
        shutil.copy2(ROOT / "refbook" / name, directory / name)
    return directory


def _sources(directory: Path, *, source_id: str = SOURCE) -> None:
    (directory / "sources.yaml").write_text(yaml.safe_dump({
        "source_schema": "agro.knowledge_source/v1.0",
        "sources": [{
            "source_id": source_id,
            "kind": "standard",
            "title": "Стендовый документ приёмки",
            "publisher": "стенд",
            "edition": "2026",
            "locator_scheme": "table_row",
            "access_note": "синтетический источник только для тестов",
        }],
    }, allow_unicode=True), encoding="utf-8")


def _record(directory: Path, item_id: str = ITEM, **overrides) -> dict:
    """Запись о проверке, по умолчанию годная, с настоящим дайджестом записи."""
    refbook = yaml.safe_load((directory / "corn.yaml").read_text(encoding="utf-8"))
    located = kr._find_item(refbook, item_id)
    assert located is not None, item_id
    row = {
        "item_id": item_id,
        "record_sha256": kr.canonical_record_digest(located[1]),
        "source_id": SOURCE,
        "locator": "таблица 4, строка «молочно-восковая»",
        "reviewed_claim": "положение молочной линии как наблюдаемый признак фазы",
        "reviewer": "agronomist-01",
        "reviewed_at": "2026-10-16",
        "decision": "approved",
        "approved_uses": ["phase_reference"],
        "rationale": "сверено со стендовым документом приёмки",
    }
    row.update(overrides)
    return row


def _manifest(directory: Path, *records: dict, knowledge_set: str = CORN_SET) -> None:
    (directory / "review" / "corn.yaml").write_text(yaml.safe_dump({
        "review_schema": "agro.knowledge_review/v1.0",
        "knowledge_set": knowledge_set,
        "records": list(records),
    }, allow_unicode=True), encoding="utf-8")


def _state(directory: Path, item_id: str = ITEM, use: str = "phase_reference",
           today: date | None = None) -> kr.ItemState:
    return kr.item_state(CORN_SET, item_id, use, refbook_dir=directory,
                         today=today or date(2026, 10, 16))


# ------------------------------------------------- положительный путь

def test_reviewed_item_is_verified_for_the_approved_use(tmp_path):
    directory = _refbook_dir(tmp_path)
    _sources(directory)
    _manifest(directory, _record(directory))

    state = _state(directory)

    assert state.state == kr.VERIFIED and state.verified
    assert state.item_path == "phases.2"
    assert state.source_id == SOURCE and "таблица 4" in state.locator


def test_verification_does_not_spread_to_siblings_section_or_file(tmp_path):
    """Критическое требование: проверка одной записи не проверяет ничего рядом."""
    directory = _refbook_dir(tmp_path)
    _sources(directory)
    _manifest(directory, _record(directory))

    assert _state(directory).verified
    for neighbour in ("corn-phase-milk", "corn-phase-wax-full", "corn-threshold-grain",
                       "corn-quality-starch", "corn-pest-stem-borer"):
        assert _state(directory, neighbour).state == kr.NOT_REVIEWED, neighbour
    # и ни одна запись другого набора
    assert kr.item_state("refbook:sunflower", "sunflower-phase-filling",
                         "phase_reference", refbook_dir=directory).state == kr.NOT_REVIEWED


# ------------------------------------------------------ закрытое поведение

def test_missing_review_manifest_is_not_reviewed(tmp_path):
    directory = _refbook_dir(tmp_path)
    _sources(directory)
    assert _state(directory).state == kr.NOT_REVIEWED


def test_manifest_without_the_record_is_not_reviewed(tmp_path):
    directory = _refbook_dir(tmp_path)
    _sources(directory)
    _manifest(directory)
    assert _state(directory).state == kr.NOT_REVIEWED


def test_unknown_item_is_rejected(tmp_path):
    directory = _refbook_dir(tmp_path)
    _sources(directory)
    _manifest(directory, _record(directory))
    assert _state(directory, "corn-no-such-record").state == kr.ITEM_UNKNOWN


def test_unknown_knowledge_set_is_rejected(tmp_path):
    directory = _refbook_dir(tmp_path)
    assert kr.item_state("refbook:wheat_winter", ITEM, "phase_reference",
                         refbook_dir=directory).state == kr.KNOWLEDGE_SET_UNKNOWN


def test_missing_source_registry_is_rejected(tmp_path):
    directory = _refbook_dir(tmp_path)
    _manifest(directory, _record(directory))
    assert _state(directory).state == kr.SOURCE_MISSING


def test_source_absent_from_registry_is_rejected(tmp_path):
    directory = _refbook_dir(tmp_path)
    _sources(directory, source_id="other-source-01")
    _manifest(directory, _record(directory))
    state = _state(directory)
    assert state.state == kr.SOURCE_MISSING and SOURCE in state.reason


@pytest.mark.parametrize("field, expected", [
    ("locator", kr.LOCATOR_MISSING),
    ("reviewed_claim", kr.CLAIM_MISSING),
])
def test_empty_binding_fields_are_rejected(tmp_path, field, expected):
    directory = _refbook_dir(tmp_path)
    _sources(directory)
    _manifest(directory, _record(directory, **{field: "   "}))
    assert _state(directory).state == expected


def test_digest_mismatch_after_record_edit_is_rejected(tmp_path):
    """Правка записи снимает проверку: дайджест считается по записи целиком."""
    directory = _refbook_dir(tmp_path)
    _sources(directory)
    _manifest(directory, _record(directory))
    assert _state(directory).verified

    path = directory / "corn.yaml"
    text = path.read_text(encoding="utf-8").replace(
        "means: окно силосования", "means: окно силосования, уточнено")
    path.write_text(text, encoding="utf-8")

    assert _state(directory).state == kr.DIGEST_MISMATCH


def test_rejected_review_is_not_verification(tmp_path):
    directory = _refbook_dir(tmp_path)
    _sources(directory)
    _manifest(directory, _record(directory, decision="rejected"))
    assert _state(directory).state == kr.REVIEW_REJECTED


def test_two_reviews_on_one_item_are_conflicting(tmp_path):
    directory = _refbook_dir(tmp_path)
    _sources(directory)
    _manifest(directory, _record(directory), _record(directory, reviewer="agronomist-02"))
    assert _state(directory).state == kr.CONFLICTING_REVIEWS


def test_expired_review_is_rejected(tmp_path):
    directory = _refbook_dir(tmp_path)
    _sources(directory)
    _manifest(directory, _record(directory, expires_at="2026-10-15"))
    assert _state(directory, today=date(2026, 10, 16)).state == kr.REVIEW_EXPIRED
    assert _state(directory, today=date(2026, 10, 14)).verified


def test_use_outside_approved_uses_is_rejected(tmp_path):
    directory = _refbook_dir(tmp_path)
    _sources(directory)
    _manifest(directory, _record(directory, approved_uses=["phase_reference"]))
    assert _state(directory, use="nutrition_recommendation").state == kr.SCOPE_MISMATCH
    assert _state(directory, use="phase_reference").verified


def test_unreadable_manifest_is_rejected(tmp_path):
    directory = _refbook_dir(tmp_path)
    _sources(directory)
    (directory / "review" / "corn.yaml").write_text("review_schema: что-то не то\n",
                                                     encoding="utf-8")
    assert _state(directory).state == kr.REVIEW_UNREADABLE


def test_manifest_declaring_another_set_is_rejected(tmp_path):
    """Состязательный случай: манифест кукурузы объявляет набор подсолнечника."""
    directory = _refbook_dir(tmp_path)
    _sources(directory)
    _manifest(directory, _record(directory), knowledge_set="refbook:sunflower")
    assert _state(directory).state == kr.REVIEW_UNREADABLE


def test_unknown_use_is_rejected(tmp_path):
    directory = _refbook_dir(tmp_path)
    assert kr.item_state(CORN_SET, ITEM, "pesticide_selection",
                         refbook_dir=directory).state == kr.USE_UNKNOWN


# --------------------------------------- открытые пункты проверки сильнее

def test_open_needs_review_on_ancestor_blocks_the_item(tmp_path):
    """Требование 7: `item_id` не обходит нерешённый пункт проверки.

    `corn-maturity-mid` лежит в разделе `maturity_groups`, а он целиком стоит
    в `needs_review` действующего справочника."""
    directory = _refbook_dir(tmp_path)
    _sources(directory)
    _manifest(directory, _record(directory, item_id=FLAGGED_ITEM,
                                  approved_uses=["calculation"]))
    state = _state(directory, FLAGGED_ITEM, use="calculation")
    assert state.state == kr.NEEDS_REVIEW_OPEN
    assert "maturity_groups" in state.reason


def test_dotted_needs_review_path_blocks_exactly_its_item(tmp_path):
    """`yield_components.typical_tkw_g` закрывает свою запись и не закрывает фазу."""
    directory = _refbook_dir(tmp_path)
    _sources(directory)
    _manifest(directory,
              _record(directory, item_id="corn-tkw-corridor", approved_uses=["calculation"]),
              _record(directory))
    assert _state(directory, "corn-tkw-corridor", use="calculation").state == kr.NEEDS_REVIEW_OPEN
    assert _state(directory).verified


def test_resolved_flag_unblocks_only_after_the_entry_is_removed(tmp_path):
    directory = _refbook_dir(tmp_path)
    _sources(directory)
    path = directory / "corn.yaml"
    refbook = yaml.safe_load(path.read_text(encoding="utf-8"))
    refbook["needs_review"] = [row for row in refbook["needs_review"]
                               if row["field"] != "maturity_groups"]
    path.write_text(yaml.safe_dump(refbook, allow_unicode=True, sort_keys=False),
                    encoding="utf-8")
    located = kr._find_item(yaml.safe_load(path.read_text(encoding="utf-8")), FLAGGED_ITEM)
    _manifest(directory, _record(directory, item_id=FLAGGED_ITEM,
                                  record_sha256=kr.canonical_record_digest(located[1]),
                                  approved_uses=["calculation"]))
    assert _state(directory, FLAGGED_ITEM, use="calculation").verified


# ------------------------------------------- что проверка не разрешает

def test_approved_uses_cannot_express_pesticides_doses_or_thresholds(tmp_path):
    """Требование 11: проверенный факт не становится назначением."""
    for forbidden in ("protection", "pesticide", "dose", "rate", "threshold", "treatment"):
        assert not any(forbidden in use for use in APPROVED_USES), forbidden
    directory = _refbook_dir(tmp_path)
    _sources(directory)
    with pytest.raises(ArtifactContractError):
        validate_knowledge_review({
            "review_schema": "agro.knowledge_review/v1.0",
            "knowledge_set": CORN_SET,
            "records": [_record(directory, approved_uses=["pesticide_selection"])],
        }, "стенд")


def test_source_registry_rejects_snapshot_without_digest():
    with pytest.raises(ArtifactContractError):
        validate_knowledge_sources({
            "source_schema": "agro.knowledge_source/v1.0",
            "sources": [{
                "source_id": "s-01", "kind": "standard", "title": "t",
                "publisher": "p", "edition": "2026", "locator_scheme": "page",
                "local_snapshot_uri": "refbook/sources/snapshots/s-01.pdf",
            }],
        }, "стенд")


# ------------------------------------ допуск в CHECK_REASONING

def _reasoning(**overrides) -> dict:
    import json
    data = json.loads((FIXTURES / "reasoning_kukuruza_zerno.json").read_text(encoding="utf-8"))
    data.update(overrides)
    return data


def _extraction() -> dict:
    import json
    return json.loads((FIXTURES / "extraction_kukuruza_zerno.json").read_text(encoding="utf-8"))


def _score() -> dict:
    import json
    return json.loads((FIXTURES / "r09/score_kukuruza_zerno.json").read_text(encoding="utf-8"))


def _nutrition(**overrides) -> dict:
    row = {"domain": "питание", "objective": "уточнить обеспеченность азотом",
           "action": "отобрать почвенные пробы и сдать на анализ",
           "evidence_refs": ["obs_01"], "timing": "до ухода в зиму",
           "prerequisites": "", "limitations": "данных об обеспеченности нет",
           "status": "INVESTIGATE", "src": "memory"}
    row.update(overrides)
    return row


def test_memory_source_cannot_carry_knowledge_refs():
    row = _nutrition(src="memory",
                     knowledge_refs=[{"knowledge_set": CORN_SET, "item_id": ITEM}])
    issues = check_reasoning(_reasoning(nutrition=[row]), _score(), _extraction())
    assert any("допустимы только при src «refbook»" in issue for issue in issues), issues


def test_refbook_source_without_knowledge_refs_keeps_the_previous_refusal():
    """Обратная совместимость сообщений: причина прежняя, допуска по-прежнему нет."""
    issues = check_reasoning(_reasoning(nutrition=[_nutrition(src="refbook")]),
                              _score(), _extraction())
    assert any("источник остаётся памятью" in issue for issue in issues), issues
    assert any("открытые пункты проверки" in issue for issue in issues), issues


def test_refbook_source_with_unverified_reference_is_rejected():
    row = _nutrition(src="refbook",
                     knowledge_refs=[{"knowledge_set": CORN_SET, "item_id": ITEM}])
    issues = check_reasoning(_reasoning(nutrition=[row]), _score(), _extraction())
    assert any("не проверено для «nutrition_recommendation»" in issue for issue in issues), issues
    assert any("not_reviewed" in issue for issue in issues), issues


def test_reference_to_another_crop_is_rejected():
    """Состязательный случай: кейс кукурузы ссылается на запись подсолнечника."""
    row = _nutrition(src="refbook", knowledge_refs=[
        {"knowledge_set": "refbook:sunflower", "item_id": "sunflower-phase-filling"}])
    issues = check_reasoning(_reasoning(nutrition=[row]), _score(), _extraction())
    assert any("не набор культуры кейса" in issue for issue in issues), issues


def test_hypothesis_with_refbook_source_requires_named_records():
    """Версия объекта проходит тот же допуск, что строка питания.

    Эталон кукурузы объектов не содержит (`objects: []`), поэтому путь версии
    проверяется напрямую своей функцией, а не через подделку диагностического
    раздела, где сработали бы десятки посторонних правил."""
    from reasoning.CHECK_REASONING import _knowledge_admission

    version = {"name": "версия", "src": "refbook", "knowledge_refs": []}
    issues = _knowledge_admission("объект / версия", version, "кукуруза",
                                   "diagnostic_reasoning")
    assert any("записи знания не названы" in issue for issue in issues), issues

    named = {"name": "версия", "src": "refbook",
             "knowledge_refs": [{"knowledge_set": CORN_SET, "item_id": ITEM}]}
    issues = _knowledge_admission("объект / версия", named, "кукуруза",
                                   "diagnostic_reasoning")
    assert any("не проверено для «diagnostic_reasoning»" in issue for issue in issues), issues


def test_knowledge_ref_syntax_is_closed():
    data = _reasoning(nutrition=[_nutrition(src="refbook", knowledge_refs=[
        {"knowledge_set": "refbook:corn", "item_id": "ПРОПИСНЫЕ БУКВЫ"}])])
    with pytest.raises(ArtifactContractError):
        validate_reasoning(data)


def test_knowledge_set_syntax_is_closed():
    data = _reasoning(nutrition=[_nutrition(src="refbook", knowledge_refs=[
        {"knowledge_set": "profile:wheat_winter", "item_id": ITEM}])])
    with pytest.raises(ArtifactContractError):
        validate_reasoning(data)


# ------------------------------------------- обратная совместимость

def test_shipped_refbooks_carry_no_verified_record():
    """Ни одна действующая запись не проверена: манифесты в репозитории пусты."""
    for slug in ("corn", "sunflower"):
        manifest = yaml.safe_load(
            (ROOT / "refbook" / "review" / f"{slug}.yaml").read_text(encoding="utf-8"))
        assert validate_knowledge_review(manifest, slug)["records"] == []
    registry = yaml.safe_load((ROOT / "refbook" / "sources.yaml").read_text(encoding="utf-8"))
    assert validate_knowledge_sources(registry, "sources.yaml")["sources"] == []
    assert kr.item_state(CORN_SET, ITEM, "phase_reference").state == kr.NOT_REVIEWED


def test_legacy_reasoning_without_knowledge_refs_still_loads():
    import json
    data = _reasoning()
    for obj in data["objects"]:
        for version in obj["versions"]:
            version.pop("knowledge_refs", None)
    loaded = validate_reasoning(data)
    assert "knowledge_refs" not in json.dumps(loaded, ensure_ascii=False)


def test_knowledge_set_for_crop_matches_the_refbook_file():
    assert kr.knowledge_set_for_crop("кукуруза") == CORN_SET
    assert kr.knowledge_set_for_crop("подсолнечник") == "refbook:sunflower"
    assert kr.knowledge_set_for_crop("озимая пшеница") is None
