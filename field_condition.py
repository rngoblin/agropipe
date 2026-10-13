"""Состояние посева – вопрос 1 продукта (R10-H5-B).

Статус считает код, а не модель. Это то же правило, что и для достоверности
(CLAUDE.md, правило 1): произвольной строке второго прохода здесь доверять
нельзя, иначе статус документа становится ещё одним свободным текстом.

Четыре статуса закрыты списком. Пятый, `SIGNIFICANT_PROBLEM_CONFIRMED`,
объявлен, но **никогда не возвращается**: в действующем контракте нет
привязанного к источнику признака подтверждённой причины, а R09.1 держит
`established = false` именно поэтому. Решение владельца B1 – подтверждённые
диагнозы не вводить. Константа оставлена, чтобы потребитель знал полный
перечень и не выдумывал своего.

Область наблюдения всегда `selected_frames`: отсутствие замеченных отклонений
на отобранных кадрах не доказывает, что осмотрено поле целиком.
"""
from __future__ import annotations

from diagnostic_evidence import usable_observations
from diagnostic_policy import Mode, diagnostic_mode

INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"
DEVIATIONS_DETECTED = "DEVIATIONS_DETECTED"
# Недостижим (R10-H5-B.1): отсутствие записанных наблюдений означает, что
# отклонений не записано, а не что их нет. Чтобы сказать «отклонений нет»,
# нужен контракт полноты осмотра – проверяемое утверждение о том, что
# компоненты растения и массив действительно осмотрены и признак искали.
# Ни пустой список наблюдений, ни пригодные кадры, ни определённая культура,
# ни причина режима такого утверждения не образуют: это вывод из отсутствия
# данных, то есть ровно то, что конвейер запрещает.
NO_DEVIATIONS_DETECTED = "NO_DEVIATIONS_DETECTED"
# Недостижим по решению B1: подтверждения причины контракт не несёт.
SIGNIFICANT_PROBLEM_CONFIRMED = "SIGNIFICANT_PROBLEM_CONFIRMED"

STATUSES = (
    INSUFFICIENT_EVIDENCE,
    DEVIATIONS_DETECTED,
    NO_DEVIATIONS_DETECTED,
    SIGNIFICANT_PROBLEM_CONFIRMED,
)

# Что именно осмотрено: отобранные кадры, не поле целиком.
SCOPE_SELECTED_FRAMES = "selected_frames"


def field_condition(extraction: dict | None, score: dict | None = None,
                    reasoning: dict | None = None) -> dict:
    """Детерминированный статус посева из уже проверенных артефактов.

    `reasoning` принимается только ради ссылок на противоречия: ни одно поле
    второго прохода на сам статус не влияет.
    """
    decision = diagnostic_mode(extraction, score)
    observations = usable_observations(extraction or {})
    refs = [o["id"] for o in observations if o.get("id")]

    if observations:
        status = DEVIATIONS_DETECTED
        basis = ["usable_observations_present"]
    else:
        # Кадры могут быть пригодны, культура определена, а наблюдений нет –
        # это всё равно недостаток свидетельств, а не отсутствие отклонений.
        # Пока нет контракта полноты осмотра, вывода «всё в порядке» здесь
        # не делается ни при каких признаках (R10-H5-B.1).
        status = INSUFFICIENT_EVIDENCE
        basis = ["observation_only_mode", *decision.reasons]

    conflict_refs = []
    for row in (reasoning or {}).get("conflicts", []):
        conflict_refs.extend(ref for ref in row.get("refs", []) if ref)

    return {
        "status": status,
        "scope": SCOPE_SELECTED_FRAMES,
        "mode": decision.mode.value,
        "basis_codes": list(dict.fromkeys(basis)),
        "deviation_refs": refs,
        "conflict_refs": list(dict.fromkeys(conflict_refs)),
    }
