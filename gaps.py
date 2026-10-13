#!/usr/bin/env python3
"""Лестница достоверности без модели (TASK_screening.md, задача 1).

    from gaps import ladder
    ladder(extraction["evidence_flags"])

Один источник правды: веса и то, как они зачитываются (полностью/частично/
никак), импортируются из reasoning/SCORE.py, а не дублируются – иначе
лестница рано или поздно разойдётся с самим расчётом достоверности, а это
ровно та рассинхронизация, которую CLAUDE.md запрещает правилом 1
("достоверность считает код, не модель") распространить и на прогноз.
"""
import sys
from pathlib import Path

from artifact_contracts import load_extraction
from diagnostic_evidence import flags_from_score

sys.path.insert(0, str(Path(__file__).resolve().parent / "reasoning"))
from SCORE import WEIGHTS, PARTIAL_ALLOWED, confidence  # noqa: E402

# Трудозатраты закрытия признака – конфиг, не догадка кода (задача 1: "поле
# в конфиге, не догадка кода"). Ровно четыре категории, порядок возрастания
# реальной стоимости: звонок (минуты, не выходя из кабинета) дешевле кадра
# (нужно быть в поле с камерой), кадр дешевле замера (замер – это протокол
# по точкам, не один снимок), замер дешевле лаборатории (лаборатория – дни).
EFFORT = {
    "photos_present": "кадр",
    "angles_count": "кадр",
    "closeup_of_affected_organ": "кадр",
    "overview_for_distribution": "кадр",
    "comment_present": "звонок",
    "crop_identified": "звонок",
    "phase_identified": "кадр",
    "geo_present": "звонок",
    "farm_field_identified": "звонок",
    "survey_date_known": "звонок",
    "counts_provided": "замер в поле",
    "field_history_provided": "звонок",
    "underside_examined": "кадр",
    "lab_confirmation": "лаборатория",
}

# Условная стоимость категории – только чтобы отсортировать вес/трудозатраты,
# минуты реальной работы не изображает. Соотношение между категориями важнее
# абсолютных чисел: лаборатория на порядок дороже звонка.
EFFORT_COST = {"звонок": 1, "кадр": 2, "замер в поле": 4, "лаборатория": 8}

MAX_STEPS = 4


def _full_value(flag: str):
    """Значение evidence_flags, дающее этому признаку полный вес – для
    angles_count это число (порог зачёта смотри в SCORE._got: >=3), для
    признаков с частичным зачётом – "full", для остальных – True."""
    if flag == "angles_count":
        return 3
    if flag in PARTIAL_ALLOWED:
        return "full"
    return True


def ladder(evidence_flags: dict, *, score: dict | None = None) -> list[dict]:
    """До четырёх ступеней – какой признак закрыть, каким действием, на
    сколько вырастет итоговый балл – отсортированных по отношению веса
    признака к стоимости его закрытия, не по одному весу (задача 1: дата
    сева весит 8 и закрывается звонком, лабораторное подтверждение весит 4
    и требует лаборатории – первое выше).

    Полностью закрытые признаки (got == weight) в лестницу не попадают.
    Итоговый балл на каждой ступени считает confidence() из SCORE.py на
    гипотетически обновлённых flags – потолки (культура/фаза не определены)
    соблюдаются автоматически, потому что их считает та же функция, что
    и в основном расчёте, а не отдельная копия формулы.

    Ранжирование – по реальному приросту при закрытии признака в одиночку,
    не по номинальному весу: если культура не определена, весь балл прижат
    к 40, и закрытие геопривязки (вес 8) в одиночку не даёт вообще ничего –
    потолок съедает прирост. crop_identified в этот момент выигрывает не
    только свой вес 6, но и раскрывает то, что уже было накоплено под
    потолком, – реальный прирост честно больше номинального веса, и это
    и должно определять порядок, иначе первые ступени лестницы – пустышки."""
    evidence_flags = flags_from_score(evidence_flags, score)
    current = confidence(evidence_flags)
    got_by_flag = {r["flag"]: r["got"] for r in current["rows"]}
    baseline = current["score"]

    candidates = []
    for flag, (weight, _name) in WEIGHTS.items():
        got = got_by_flag[flag]
        if got >= weight:
            continue
        effort = EFFORT[flag]
        solo_flags = dict(evidence_flags)
        solo_flags[flag] = _full_value(flag)
        solo_gain = confidence(solo_flags)["score"] - baseline
        ratio = solo_gain / EFFORT_COST[effort]
        candidates.append((ratio, flag, effort))

    candidates.sort(key=lambda c: c[0], reverse=True)
    candidates = candidates[:MAX_STEPS]

    steps = []
    running_flags = dict(evidence_flags)
    running_total = current["score"]
    for _ratio, flag, effort in candidates:
        running_flags[flag] = _full_value(flag)
        new_total = confidence(running_flags)["score"]
        steps.append({
            "flag": flag,
            "effort": effort,
            "gain": new_total - running_total,
            "total_after": new_total,
        })
        running_total = new_total

    return steps


if __name__ == "__main__":
    src = sys.argv[1] if len(sys.argv) > 1 else "fixtures/extraction_nut_saratov.json"
    extraction = load_extraction(src)
    flags = extraction.get("evidence_flags", {})
    current = confidence(flags)
    print(f"сейчас {current['score']}/100")
    for s in ladder(flags):
        print(f"+ {s['flag']} ({s['effort']}, +{s['gain']}) -> {s['total_after']}")
