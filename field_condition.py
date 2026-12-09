"""Состояние посева – вопрос 1 продукта (R10-H5-B, D1; контракт полярности R10-H5-E).

Статус считает код, а не модель. Это то же правило, что и для достоверности
(CLAUDE.md, правило 1): произвольной строке второго прохода здесь доверять
нельзя, иначе статус документа становится ещё одним свободным текстом.

## Что даёт статус «обнаружены отклонения»

`DEVIATIONS_DETECTED` опирается на полярность наблюдения
(`artifact_contracts.ObservationPolarity`): её объявляет первый проход, который
видит кадры, и только там, где обоснование привязано к свидетельству
(`CHECK_EXTRACTION._check_polarity`). Код полярность не выводит: ни из
`morphotype` (закрытый список форм, а не полярности), ни из ключевых слов, ни
из `evidence_flags.closeup_of_affected_organ` (признак полноты материалов, а не
утверждение о поражении).

Статус говорит ровно одно: на отобранных кадрах видно отличие. Он не называет
причину, не подтверждает патологию, не оценивает тяжесть и не распространяется
на поле – `scope` всегда `selected_frames`.

## Происхождение свидетельства не смешивается

- `photo` – увидено в кадре, и только оно даёт `DEVIATIONS_DETECTED`;
- `voice`/`text` – заявлено хозяйством. Это свидетельство сохраняется в
  `reported_deviation_refs`, но визуальным обнаружением не является: статус
  остаётся недостаточным с кодом `deviation_reported_not_confirmed`;
- `inferred` – не устанавливает отклонения вовсе и в счёт не идёт.

## Сосуществование против противоречия

Отклонение на одном локусе и норма на другом – законное сосуществование двух
объектов, а не противоречие (правило 6: противоречие не пересматривает
наблюдение, а предполагает второй объект). Отклонение при этом остаётся в силе.

Противоположные прочтения **одного** локуса (класс эквивалентности по
`same_locus_as`) – настоящее противоречие. Оно не разрешается автоматически в
пользу отклонения: такое отклонение не даёт статуса и при этом не удаляется –
обе записи остаются в `contradicted_refs` и в `observation_refs`, а основание
названо кодом `polarity_contradiction`.

## Почему два статуса по-прежнему недостижимы

`NO_DEVIATIONS_DETECTED` требует контракта полноты осмотра – проверяемого
утверждения, что компоненты растения и массив действительно осмотрены и признак
искали. Набор из одних норм означает «отклонений не записано», а не «отклонений
нет», и даёт `survey_completeness_contract_missing`.

`SIGNIFICANT_PROBLEM_CONFIRMED` недостижим по решению владельца B1:
подтверждения причины контракт не несёт.
"""
from __future__ import annotations

from diagnostic_evidence import (
    OBSERVED,
    REPORTED,
    contradicted_loci,
    polarity,
    usable_observations,
)
from diagnostic_policy import Mode, diagnostic_mode

INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"
DEVIATIONS_DETECTED = "DEVIATIONS_DETECTED"
# Недостижим (R10-H5-B.1): нет контракта полноты осмотра.
NO_DEVIATIONS_DETECTED = "NO_DEVIATIONS_DETECTED"
# Недостижим (решение B1): нет привязанного к источнику подтверждения причины.
SIGNIFICANT_PROBLEM_CONFIRMED = "SIGNIFICANT_PROBLEM_CONFIRMED"

STATUSES = (
    INSUFFICIENT_EVIDENCE,
    DEVIATIONS_DETECTED,
    NO_DEVIATIONS_DETECTED,
    SIGNIFICANT_PROBLEM_CONFIRMED,
)

# Что именно осмотрено: отобранные кадры, не поле целиком.
SCOPE_SELECTED_FRAMES = "selected_frames"

# Машинные коды оснований.
MISSING_EXTRACTION = "missing_extraction"
NO_USABLE_OBSERVATIONS = "no_usable_observations"
# Артефакт до R10-H5-E: признака полярности в нём нет вовсе.
DEVIATION_CONTRACT_MISSING = "deviation_evidence_contract_missing"
# Полярность объявлена, отклонений не записано: это не справка о здоровье.
SURVEY_COMPLETENESS_CONTRACT_MISSING = "survey_completeness_contract_missing"
# Один локус прочитан двумя способами: ни одна сторона не выигрывает.
POLARITY_CONTRADICTION = "polarity_contradiction"
# Отклонение заявлено хозяйством, но в кадре не увидено.
DEVIATION_REPORTED_NOT_CONFIRMED = "deviation_reported_not_confirmed"


def _polarity_value(observation: dict) -> str | None:
    return polarity(observation).get("value")


def field_condition(extraction: dict | None, score: dict | None = None,
                    reasoning: dict | None = None) -> dict:
    """Детерминированный статус посева из уже проверенных артефактов.

    `reasoning` принимается только ради ссылок на противоречия: ни одно поле
    второго прохода на статус не влияет. Версии и их веса статусом не
    становятся – гипотеза не является отклонением.
    """
    decision = diagnostic_mode(extraction, score)
    observations = (extraction or {}).get("observations", [])
    usable = usable_observations(extraction or {})
    refs = [o["id"] for o in usable if o.get("id")]

    declared = any("polarity" in o for o in observations)
    contradicted = contradicted_loci(extraction or {}, usable)
    deviations = [o for o in usable
                  if _polarity_value(o) == "отклонение" and o["id"] not in contradicted]
    observed = [o["id"] for o in deviations if o.get("source") in OBSERVED]
    reported = [o["id"] for o in deviations if o.get("source") in REPORTED]

    status = DEVIATIONS_DETECTED if observed else INSUFFICIENT_EVIDENCE

    basis: list[str] = []
    if extraction is None:
        basis.append(MISSING_EXTRACTION)
    elif not usable:
        basis.append(NO_USABLE_OBSERVATIONS)
    elif not declared:
        basis.append(DEVIATION_CONTRACT_MISSING)
    else:
        if contradicted:
            basis.append(POLARITY_CONTRADICTION)
        if status != DEVIATIONS_DETECTED:
            if reported:
                basis.append(DEVIATION_REPORTED_NOT_CONFIRMED)
            if not deviations and not contradicted:
                basis.append(SURVEY_COMPLETENESS_CONTRACT_MISSING)
    if decision.mode == Mode.OBSERVATION_ONLY:
        basis.extend(decision.reasons)

    conflict_refs = []
    for row in (reasoning or {}).get("conflicts", []):
        conflict_refs.extend(ref for ref in row.get("refs", []) if ref)

    return {
        "status": status,
        "scope": SCOPE_SELECTED_FRAMES,
        "mode": decision.mode.value,
        "basis_codes": list(dict.fromkeys(basis)),
        "observation_refs": refs,
        # Отклонения, которые ничем не оспорены. Происхождение разделено
        # намеренно: заявленное хозяйством не становится увиденным.
        "deviation_refs": [o["id"] for o in deviations],
        "observed_deviation_refs": observed,
        "reported_deviation_refs": reported,
        # Противоречивые прочтения одного локуса: видимы, в счёт не идут.
        "contradicted_refs": list(dict.fromkeys(contradicted)),
        "conflict_refs": list(dict.fromkeys(conflict_refs)),
    }
