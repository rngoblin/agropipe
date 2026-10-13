"""Состояние посева – вопрос 1 продукта (R10-H5-B, исправлено в R10-H5-D1).

Статус считает код, а не модель. Это то же правило, что и для достоверности
(CLAUDE.md, правило 1): произвольной строке второго прохода здесь доверять
нельзя, иначе статус документа становится ещё одним свободным текстом.

## Почему все статусы, кроме INSUFFICIENT_EVIDENCE, недостижимы

`DEVIATIONS_DETECTED` требует свидетельства, что наблюдение описывает именно
отклонение. В контракте наблюдения (`artifact_contracts.Observation`) такого
признака нет: там `id`, `morphotype`, `what`, `appearance`, `location`,
`size`, `count`, `freshness`, `frames`, `confidence`, `source`, `note`.

- `morphotype` – закрытый список **форм**, а не полярности: промпт первого
  прохода прямо называет его «описание формы, а не таксон». Значение
  `признак_спелости` вообще объявлено не вредным объектом, а `иное`
  полярности не несёт вовсе. Отнести двадцать два значения из двадцати
  четырёх к отклонениям – это моя классификация, а не контракт.
- `evidence_flags.closeup_of_affected_organ` – признак полноты материалов для
  весов достоверности, а не утверждение, что орган действительно поражён.

Поэтому наличие наблюдений отклонением не считается, ключевые слова не
применяются, а новой модельной классификации без отдельного решения по
контракту здесь не заводится. Наблюдения сохраняются наблюдениями: их
идентификаторы переносятся в `observation_refs`, и документ показывает их как
описание, а не как доказанное отклонение.

`NO_DEVIATIONS_DETECTED` отдельно недостижим и по второй причине: для него
нужен контракт полноты осмотра – проверяемое утверждение, что компоненты
растения и массив действительно осмотрены и признак искали.

`SIGNIFICANT_PROBLEM_CONFIRMED` недостижим по решению владельца B1:
подтверждения причины контракт не несёт.

Все четыре значения перечислены, чтобы потребитель знал полный словарь и не
выдумывал своего. Когда появится признак отклонения, он подключается здесь,
в одном месте, рядом с остальными.
"""
from __future__ import annotations

from diagnostic_evidence import usable_observations
from diagnostic_policy import Mode, diagnostic_mode

INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"
# Недостижим (R10-H5-D1): признака «это отклонение» в контракте наблюдения нет.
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

# Машинные коды оснований. `deviation_evidence_contract_missing` – не дефект
# конкретного кейса, а отсутствующий контракт: наблюдения есть, признака их
# полярности в схеме нет.
MISSING_EXTRACTION = "missing_extraction"
NO_USABLE_OBSERVATIONS = "no_usable_observations"
DEVIATION_CONTRACT_MISSING = "deviation_evidence_contract_missing"


def field_condition(extraction: dict | None, score: dict | None = None,
                    reasoning: dict | None = None) -> dict:
    """Детерминированный статус посева из уже проверенных артефактов.

    `reasoning` принимается только ради ссылок на противоречия: ни одно поле
    второго прохода на статус не влияет. Версии и их веса статусом не
    становятся – гипотеза не является отклонением.
    """
    decision = diagnostic_mode(extraction, score)
    observations = usable_observations(extraction or {})
    refs = [o["id"] for o in observations if o.get("id")]

    basis = []
    if extraction is None:
        basis.append(MISSING_EXTRACTION)
    elif not observations:
        basis.append(NO_USABLE_OBSERVATIONS)
    else:
        basis.append(DEVIATION_CONTRACT_MISSING)
    if decision.mode == Mode.OBSERVATION_ONLY:
        basis.extend(decision.reasons)

    conflict_refs = []
    for row in (reasoning or {}).get("conflicts", []):
        conflict_refs.extend(ref for ref in row.get("refs", []) if ref)

    return {
        "status": INSUFFICIENT_EVIDENCE,
        "scope": SCOPE_SELECTED_FRAMES,
        "mode": decision.mode.value,
        "basis_codes": list(dict.fromkeys(basis)),
        "observation_refs": refs,
        "conflict_refs": list(dict.fromkeys(conflict_refs)),
    }
