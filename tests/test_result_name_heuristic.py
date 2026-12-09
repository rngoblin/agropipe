"""Грубая эвристика «имя собственное рядом с полем» в ответе модели.

Первый прогон owner-test 17.09 (кейс 2026-09-17_001): B отверг ответ
извлечения, `result_privacy_rejected_identity_like` в
`$.frames[1].quality_note`. Регулярка `_GENITIVE_NEAR_FIELD_RE` была
скомпилирована с IGNORECASE, и класс заглавной буквы у имени ничего не значил:
«середины поля» выглядело как «поле Иванова».

Решение владельца 17.09: у регулярки только слова «поле»/«участок» без учёта
регистра; для ответа модели эвристика не отказ, а предупреждение, которое A
пишет в timeline; жёсткие правила – отказ, как было; вход A не меняется.
"""
from __future__ import annotations

import json

import pytest

from llm_execution.contracts import StageName
from outbound import find_review_reasons
from server_boundary import privacy
from server_boundary.errors import PrivacyError
from server_boundary.privacy import (
    ResultPrivacyError,
    assert_json_safe,
    assert_result_privacy,
    result_privacy_evidence,
)

NAME_REASON = "имя собственное"

ORDINARY = (
    "Общий план середины поля, резкость достаточная",
    "Верхних ярусов поля нет в кадре",
)
# Обычные слова с заглавной в начале фразы: регулярка по регистру их не
# отличит от фамилии, поэтому для ответа модели – предупреждение, не отказ.
CAPITALIZED_ORDINARY = (
    "Середины поля не видно",
    "Центрального участка не видно",
)
NAMED_FIELD = (
    "поле Иванова",
    "Иванова поля",
)


def _payload(text: str) -> dict:
    return {"frames": [{"file": "field.jpg", "quality_note": "резкий"}, {"quality_note": text}]}


def _warnings(text: str):
    # getattr, а не импорт: без функции падает этот тест, а не весь модуль.
    return privacy.result_privacy_warnings(StageName.EXTRACTION, _payload(text))


@pytest.mark.fast
@pytest.mark.parametrize("text", ORDINARY)
def test_ordinary_lowercase_words_near_field_are_not_a_name(text):
    assert not [r for r in find_review_reasons(text) if r.startswith(NAME_REASON)]
    assert result_privacy_evidence(StageName.EXTRACTION, _payload(text)) is None
    assert _warnings(text) == ()


@pytest.mark.fast
@pytest.mark.parametrize("text", CAPITALIZED_ORDINARY + NAMED_FIELD)
def test_name_heuristic_never_rejects_a_model_result(text):
    # Ровно то, что делают B (server_b.py) и повторная проверка A (server_a.py).
    assert result_privacy_evidence(StageName.EXTRACTION, _payload(text)) is None
    assert_result_privacy(StageName.EXTRACTION, _payload(text))


@pytest.mark.fast
@pytest.mark.parametrize("text", CAPITALIZED_ORDINARY + NAMED_FIELD)
def test_name_heuristic_in_a_model_result_is_a_content_free_warning(text):
    warnings = _warnings(text)
    assert len(warnings) == 1
    finding = warnings[0]
    assert finding.json_path == "$.frames[1].quality_note"
    assert finding.schema_field == "quality_note"
    assert finding.rule == "name_near_field_heuristic"
    assert finding.stage == StageName.EXTRACTION
    assert finding.value_type == "string"
    assert finding.value_length == len(text)
    assert finding.value_sha256.startswith("sha256:")
    assert text not in json.dumps(finding.model_dump(mode="json"), ensure_ascii=False)


@pytest.mark.fast
@pytest.mark.parametrize(
    ("text", "category"),
    (
        ("Звонить 8 912 345 67 89", "phone_or_tax_id"),
        ("Материал подготовило ООО Ромашка.", "organization"),
        ("Поле у Кетовского района", "address"),
    ),
)
def test_hard_rules_still_reject_a_model_result(text, category):
    evidence = result_privacy_evidence(StageName.EXTRACTION, _payload(text))
    assert evidence is not None
    assert any(row.category == category for row in evidence.findings)
    with pytest.raises(ResultPrivacyError):
        assert_result_privacy(StageName.EXTRACTION, _payload(text))


@pytest.mark.fast
@pytest.mark.parametrize("text", CAPITALIZED_ORDINARY + NAMED_FIELD)
def test_a_input_still_rejects_on_the_name_heuristic(text):
    # Вход A (assert_json_safe) не меняется: там за эвристикой стоит человек.
    with pytest.raises(PrivacyError, match="identity-like"):
        assert_json_safe({"note": text})


# ---------------------------------------------------------------- правило person на ответе модели
# Решение владельца 21.09 (AUDIT_fable_2026-09-21.md, §1.4, §1.6; TAILS.md Ф4):
# на ответе модели (проверка на B и повторное сканирование на A) «два слова с
# заглавной» – предупреждение в timeline A по образцу эвристики имён; на входе
# A и в пакетах обоих проходов – жёсткий отказ, как был. Имя от сорта не
# отличаем: правило одно.

PERSON_PHRASES = (
    "Сорт Скороспелка Уральская",
    "Гибрид Краснодарский 291 АМВ",
    "Джон Дир",
    "Фаза Цветение Корзинки",
    "Иван Петров",
    "Поля Иванова не видно",
)
PERSON_RULE = "obvious_person_heuristic"


@pytest.mark.fast
@pytest.mark.parametrize("text", PERSON_PHRASES)
def test_person_rule_never_rejects_a_model_result(text):
    # Ровно то, что делают B (server_b.py) и повторная проверка A (server_a.py).
    assert result_privacy_evidence(StageName.EXTRACTION, _payload(text)) is None
    assert_result_privacy(StageName.EXTRACTION, _payload(text))
    assert result_privacy_evidence(StageName.REASONING, {"objects": [{"note": text}]}) is None


@pytest.mark.fast
@pytest.mark.parametrize("text", PERSON_PHRASES)
def test_person_in_a_model_result_is_a_content_free_warning(text):
    warnings = [w for w in _warnings(text) if w.rule == PERSON_RULE]
    assert len(warnings) == 1
    finding = warnings[0]
    assert finding.json_path == "$.frames[1].quality_note"
    assert finding.schema_field == "quality_note"
    assert finding.category == "person"
    assert finding.stage == StageName.EXTRACTION
    assert finding.value_type == "string"
    assert finding.value_length == len(text)
    assert finding.value_sha256.startswith("sha256:")
    assert text not in json.dumps(finding.model_dump(mode="json"), ensure_ascii=False)


@pytest.mark.fast
@pytest.mark.parametrize("text", PERSON_PHRASES)
def test_a_input_still_rejects_person(text):
    with pytest.raises(PrivacyError, match="obvious identity"):
        assert_json_safe({"note": text})


@pytest.mark.fast
@pytest.mark.parametrize("text", PERSON_PHRASES)
def test_reasoning_package_still_rejects_person(text):
    # Пакет второго прохода на A: sanitize_json_artifact, роли extraction/score/cropcalc.
    payload = json.dumps({"schema": "agro.extraction/v2.0", "observations": [{"what": text}]},
                         ensure_ascii=False).encode("utf-8")
    with pytest.raises(PrivacyError, match="obvious identity"):
        privacy.sanitize_json_artifact(payload, "extraction", "local_case")
    with pytest.raises(PrivacyError, match="obvious identity"):
        privacy.sanitize_json_artifact(payload, "score", "local_case")


@pytest.mark.fast
def test_verified_republic_region_passes_reasoning_package_on_a():
    payload = json.dumps({
        "schema": "agro.extraction/v2.0",
        "identification": {"region": {"value": "Республика Башкортостан, село Байрамгулово",
                                       "confidence": 0.9, "source": "text"}},
    }, ensure_ascii=False).encode("utf-8")
    sanitized = json.loads(privacy.sanitize_json_artifact(payload, "extraction", "local_case"))
    assert sanitized["identification"]["region"]["value"] == "Республика Башкортостан"


@pytest.mark.fast
@pytest.mark.parametrize("region", (
    "Республика Иван Петров",
    "Республика Башкортостан Иван Петров",
))
def test_region_field_rejects_unverified_person_name(region):
    payload = json.dumps({"identification": {"region": {"value": region}}},
                         ensure_ascii=False).encode("utf-8")
    with pytest.raises(PrivacyError):
        privacy.sanitize_json_artifact(payload, "extraction", "local_case")


@pytest.mark.fast
def test_person_after_verified_region_is_rejected_before_coarsening():
    payload = json.dumps({"identification": {"region": {
        "value": "Республика Башкортостан, Иван Петров"}}},
        ensure_ascii=False).encode("utf-8")
    with pytest.raises(PrivacyError, match="region field contains an obvious identity"):
        privacy.sanitize_json_artifact(payload, "extraction", "local_case")


@pytest.mark.fast
def test_verified_region_name_remains_rejected_in_other_fields():
    with pytest.raises(PrivacyError, match="obvious identity"):
        assert_json_safe({"note": "Республика Башкортостан"})
    with pytest.raises(PrivacyError, match="obvious identity"):
        assert_json_safe({"identification": {"region": {"source": "Республика Башкортостан"}}})
