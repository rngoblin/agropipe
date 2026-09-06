#!/usr/bin/env python3
"""Проверка выхода CROPCALC.py.

    python CHECK_CROPCALC.py cropcalc.json extraction.json [geo.json] [weather.json]

Девять проверок (QUEUE3_refbook_weather.md, задача 5; P0.2 date resolution).
Первые шесть и последние две – FAIL, седьмая (масса 1000 вне
typical_tkw_g) – WARN: справочник задаёт коридор
как проверку правдоподобия, а не источник истины, реальный гибрид может
из него выбиваться и без ошибки в замере.
"""
import json
import sys
from pathlib import Path

import CROPCALC as cropcalc_mod
from artifact_contracts import (
    ArtifactContractError,
    load_cropcalc,
    load_extraction,
    load_geo,
    load_weather,
    validate_cropcalc,
    validate_extraction,
    validate_geo,
    validate_weather,
)
from survey_timing import survey_timing_from_mapping

HERE = Path(__file__).resolve().parent


def check(cropcalc: dict, extraction: dict | None = None, geo: dict | None = None,
          weather: dict | None = None, refbook: dict | None = None) -> tuple[list[str], list[str]]:
    cropcalc = validate_cropcalc(cropcalc)
    if extraction is not None:
        extraction = validate_extraction(extraction)
    if geo is not None:
        geo = validate_geo(geo)
    if weather is not None:
        weather = validate_weather(weather)
    bad: list[str] = []
    warn: list[str] = []
    veg = cropcalc.get("vegetation", {})

    # 1. GDD не посчитан при отсутствии даты сева, координат или погодных данных
    if extraction is not None:
        sowing = extraction.get("field_context", {}).get("sowing_date", {}).get("value")
        has_geo = geo is not None and geo.get("precision") != "нет"
        has_weather = weather is not None and weather.get("complete")
        preconditions_met = bool(sowing) and has_geo and has_weather
        if not preconditions_met:
            if veg.get("gdd") is not None:
                bad.append("GDD посчитан при отсутствии даты сева, координат или погодных данных")
            if veg.get("status") == "рассчитан":
                bad.append("vegetation.status = рассчитан без всех обязательных входов "
                            "(дата сева / координаты / полные погодные данные)")

    # 2. Дни до спелости не посчитаны при неизвестной группе спелости
    if veg.get("maturity_group") is None and veg.get("days_to_maturity_range") is not None:
        bad.append("days_to_maturity_range посчитан без известной группы спелости")

    # 3. Дни до спелости выведены диапазоном, не точкой
    dtm = veg.get("days_to_maturity_range")
    if dtm is not None and not (isinstance(dtm, list) and len(dtm) == 2):
        bad.append(f"days_to_maturity_range не диапазон [lo, hi]: {dtm!r}")

    # 4. Температурное ограничение помечено как климатическая норма,
    #    указано число лет усреднения
    limit = veg.get("temperature_limit") or {}
    if limit.get("date") and not limit.get("years_used"):
        bad.append("temperature_limit.date указан без years_used – не похоже на "
                    "климатическую норму, усреднение не заявлено")

    # 5. Метка точности координат присутствует и протянута в допущения
    if veg.get("status") == "рассчитан":
        if geo is None or "precision" not in geo:
            bad.append("vegetation.status = рассчитан без метки точности координат (geo.precision)")
        elif geo["precision"] == "район":
            assumptions = " ".join(veg.get("assumptions", [])).lower()
            if "район" not in assumptions:
                bad.append("precision «район» не протянута в assumptions вегетации")

    # 6. Ни одно значение с hint_class: C из справочника не вышло числом
    #    в cropcalc.json – calc_vegetation() не читает refbook.phases вовсе,
    #    это регрессионная защита на случай, если кто-то это добавит
    veg_blob = json.dumps(veg, ensure_ascii=False)
    if "grain_moisture_hint" in veg_blob or "hint_class" in veg_blob:
        bad.append("в vegetation просочилось поле класса C из справочника (grain_moisture_hint "
                    "/ hint_class) – эти значения только для модели, не для вывода числом")

    # 7. Масса тысячи в пределах typical_tkw_g – предупреждение, не ошибка
    y = cropcalc.get("yield", {})
    if y.get("status") == "рассчитан" and refbook:
        tkw = (refbook.get("yield_components") or {}).get("typical_tkw_g") or {}
        mass_component = next((c for c in y.get("components", []) if c.get("metric") == "масса_1000"), None)
        if mass_component and tkw.get("min") is not None and tkw.get("max") is not None:
            v = mass_component["value"]
            if not (tkw["min"] <= v <= tkw["max"]):
                warn.append(f"масса 1000 = {v} г вне справочного коридора "
                            f"{tkw['min']}-{tkw['max']} г – проверить замер")

    # 8. Погодный диапазон заканчивается на canonical resolved date.
    timing = survey_timing_from_mapping(geo) if geo is not None else None
    resolved_date = timing.resolved_iso if timing is not None else None
    if weather and weather.get("complete") and resolved_date:
        if weather.get("end_date") != resolved_date:
            bad.append(f"weather.end_date ({weather.get('end_date')}) не совпадает с "
                       f"canonical geo.date_survey ({resolved_date})")

    # 9. Harvest-window воспроизводится от resolved date, а не claimed extraction date.
    if veg.get("status") == "рассчитан" and extraction is not None and timing is not None:
        harvest_target = extraction.get("field_context", {}).get("harvest_target", {}).get("value")
        expected_window, expected_limited = cropcalc_mod.harvest_window_note(
            harvest_target,
            tuple(veg["days_to_maturity_range"]) if veg.get("days_to_maturity_range") else None,
            veg.get("temperature_limit") or {},
            resolved_date,
        )
        if veg.get("harvest_window") != expected_window:
            bad.append("vegetation.harvest_window не воспроизводится от canonical geo.date_survey")
        if bool(veg.get("limited")) != expected_limited:
            bad.append("vegetation.limited не воспроизводится от canonical geo.date_survey")

    return bad, warn


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("python CHECK_CROPCALC.py cropcalc.json [extraction.json] [geo.json] [weather.json]")
    try:
        cropcalc_ = load_cropcalc(sys.argv[1])
        extraction_ = load_extraction(sys.argv[2]) if len(sys.argv) > 2 else None
        geo_ = load_geo(sys.argv[3]) if len(sys.argv) > 3 else None
        weather_ = load_weather(sys.argv[4]) if len(sys.argv) > 4 else None
    except ArtifactContractError as exc:
        sys.exit(f"structural contract error: {exc}")

    refbook_ = None
    fam = cropcalc_.get("crop_family")
    if fam:
        sys.path.insert(0, str(HERE))
        refbook_ = cropcalc_mod.load_refbook(fam)

    bad_, warn_ = check(cropcalc_, extraction_, geo_, weather_, refbook_)
    for w in warn_:
        print("WARN  " + w)
    if bad_:
        print("\n".join("FAIL  " + p for p in bad_))
        sys.exit(1)
    print("OK")
