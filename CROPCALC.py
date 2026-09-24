#!/usr/bin/env python3
"""Ориентир урожайности. Считает код, не модель.

    python CROPCALC.py extraction.json cropcalc.json

Класс B (SPEC_full_diagnostics.md, §5). Формула одна для всех культур после
приведения к общему виду: масса зерна с растения = число_зёрен_на_растение
× масса_1000 / 1000 (г); масса с гектара = масса с растения × густоту
(раст/м²) × 10000 (м²/га) / 1000 (г->кг). После сокращения:

    урожайность (кг/га) = густота × число_зёрен_на_растение × масса_1000 / 100

"число зёрен на растение" – один подсчёт (подсолнечник: озернённость корзинки;
колосовые: зёрен в колосе) либо произведение двух (кукуруза: рядов зерна
× зёрен в ряду). Единственная культура без прямого подсчёта густоты –
колосовые, там вместо неё продуктивных стеблей/м² – тот же множитель по
смыслу и по месту в формуле.

Не подсчитан хоть один обязательный компонент – протокол недостающих
подсчётов, а не число (SPEC §5, §8). Компоненты ищутся в extraction.counts[]
по machine-readable metric; для counts с metric == "иное" – резервный
словарь подстрок по человеческому what (FALLBACK_KEYWORDS).

Масса 1000 – отдельный случай, единственный компонент, который нельзя ни
сфотографировать, ни измерить линейкой. Три источника по приоритету:
  1. counts[] с metric == "масса_1000" и source == "photo" – взвешена и
     показана на кадре, никакой оговорки не требует.
  2. counts[] с metric == "масса_1000" и source in (voice, text) – названа
     со слов, оговорка "принята по паспорту, не взвешена".
  3. refbook/mass_1000.json по культуре и гибриду, если справочник вообще
     существует (пока нет – см. TAILS.md, очередь 3) – та же оговорка.
Не нашлась ни в одном из трёх – компонент отсутствует, расчёт не выполняется.

Диапазон ±15% – условная пометка, не выведена из погрешностей компонентов.
У нас нет эмпирических данных о дисперсии ни одного из измерений, а вывести
диапазон из "предполагаемых" погрешностей компонентов – то же угадывание
с видом расчёта, от которого предостерегает SPEC §1, только применённое
к границам, а не к самому числу. Единственная неопределённость, которую
можно назвать не гадая – измерение сделано в одной точке поля, а не по
сетке проб, и это первой строкой уходит в assumptions.
"""
import json
import sys
from datetime import date, timedelta
from pathlib import Path

import yaml

from artifact_contracts import (
    ArtifactContractError,
    load_extraction,
    load_geo,
    load_weather,
    validate_cropcalc,
    validate_extraction,
    validate_geo,
    validate_refbook,
    validate_weather,
)
from crop_domain import REFBOOK_FILES, crop_family
from cultivars import load_cultivars, lookup_cultivar
import weather as weather_mod
from survey_timing import survey_timing_from_mapping
from state_atomicity import atomic_write_json

HERE = Path(__file__).resolve().parent

# метрики, которые формула берёт напрямую из counts[]; масса_1000 обрабатывается
# отдельно через mass_1000() из-за собственной трёхуровневой логики источников
REQUIRED = {
    "подсолнечник": ["густота", "озернённость"],
    "кукуруза":     ["густота", "рядов_зерна", "зёрен_в_ряду"],
    "колосовые":    ["продуктивных_стеблей", "зёрен_в_колосе"],
}

FORMULA_TEXT = {
    "подсолнечник": "густота × озернённость корзинки × масса 1000 / 100",
    "кукуруза":     "густота × рядов зерна × зёрен в ряду × масса 1000 / 100",
    "колосовые":    "продуктивных стеблей × зёрен в колосе × масса 1000 / 100",
}

MISSING_LABELS = {
    "густота": "густота стояния",
    "озернённость": "озернённость корзинки",
    "рядов_зерна": "число рядов зерна",
    "зёрен_в_ряду": "зёрен в ряду",
    "продуктивных_стеблей": "продуктивных стеблей на м²",
    "зёрен_в_колосе": "зёрен в колосе",
    "масса_1000": "масса 1000 зёрен/семян",
}

# резервный путь только для counts с metric == "иное" – закрытый словарь
# в extraction.counts[].metric первичен, подстроки подстраховывают то, что
# первый проход не смог классифицировать (EXTRACTION_2.0.md, §11, п.9)
FALLBACK_KEYWORDS = {
    "густота": ["густот"],
    "озернённость": ["озернённост", "семянок"],
    "рядов_зерна": ["ряд"],       # проверяется после исключения "в ряду"
    "зёрен_в_ряду": ["в ряду"],
    "продуктивных_стеблей": ["продуктивных стебл", "стеблей"],
    "зёрен_в_колосе": ["в колосе"],
    "масса_1000": ["масса", "1000", "тысяч"],
}

RANGE_PCT = 0.15


def _by_metric(counts: list, metric: str) -> dict | None:
    for c in counts:
        if c.get("metric") == metric and c.get("value") is not None:
            return c
    return None


def _by_keyword_fallback(counts: list, metric: str) -> dict | None:
    for c in counts:
        if c.get("metric") != "иное" or c.get("value") is None:
            continue
        what = (c.get("what") or "").lower()
        if metric == "рядов_зерна" and "в ряду" in what:
            continue  # это зёрен_в_ряду, не рядов_зерна – проверяем первым
        if any(k in what for k in FALLBACK_KEYWORDS.get(metric, [])):
            return c
    return None


def find_component(counts: list, metric: str) -> dict | None:
    return _by_metric(counts, metric) or _by_keyword_fallback(counts, metric)


def mass_1000(extraction: dict) -> tuple:
    """Три источника по приоритету. Возвращает (value, assumption | None)."""
    counts = extraction.get("counts", [])
    c = find_component(counts, "масса_1000")
    if c is not None:
        if c.get("source") == "photo":
            return float(c["value"]), None
        return float(c["value"]), "масса 1000 принята по паспорту, не взвешена"

    cultivar = extraction.get("identification", {}).get("cultivar", {}).get("value")
    fam = crop_family(extraction.get("identification", {}).get("crop", {}).get("value"))
    refbook_path = HERE / "refbook" / "mass_1000.json"
    if cultivar and fam and refbook_path.is_file():
        table = json.loads(refbook_path.read_text(encoding="utf-8"))
        v = table.get(fam, {}).get(cultivar)
        if v is not None:
            return float(v), f"масса 1000 принята по паспорту гибрида «{cultivar}», не взвешена"

    return None, None


def calc(extraction: dict) -> dict:
    extraction = validate_extraction(extraction)
    crop_id = extraction.get("identification", {}).get("crop", {})
    fam = crop_family(crop_id.get("value"))
    counts = extraction.get("counts", [])

    if fam is None:
        return {
            "schema": "agro.cropcalc/v1.0",
            "crop_family": None,
            "yield": {
                "status": "не_построено",
                "range_kg_ha": None,
                "components": [],
                "missing": [],
                "assumptions": [],
                "formula": None,
                "note": (f"формула урожайности для культуры «{crop_id.get('value')}» "
                         f"не построена: SPEC_full_diagnostics.md §5 определяет её только "
                         f"для подсолнечника, кукурузы и колосовых"),
            },
        }

    found = {m: find_component(counts, m) for m in REQUIRED[fam]}
    missing_metrics = [m for m, c in found.items() if c is None]

    mass, mass_assumption = mass_1000(extraction)
    if mass is None:
        missing_metrics.append("масса_1000")

    components = [
        {"metric": m, "what": c["what"], "value": c["value"], "unit": c.get("unit"), "source": c.get("source")}
        for m, c in found.items() if c is not None
    ]

    if missing_metrics:
        return {
            "schema": "agro.cropcalc/v1.0",
            "crop_family": fam,
            "yield": {
                "status": "протокол",
                "range_kg_ha": None,
                "components": components,
                "missing": [MISSING_LABELS[m] for m in missing_metrics],
                "assumptions": [],
                "formula": FORMULA_TEXT[fam],
                "note": ("не хватает подсчётов: " + ", ".join(MISSING_LABELS[m] for m in missing_metrics)
                          + " – без них ориентир урожайности не считается"),
            },
        }

    density = float(found["густота"]["value"]) if fam != "колосовые" \
        else float(found["продуктивных_стеблей"]["value"])
    if fam == "подсолнечник":
        per_plant = float(found["озернённость"]["value"])
    elif fam == "кукуруза":
        per_plant = float(found["рядов_зерна"]["value"]) * float(found["зёрен_в_ряду"]["value"])
    else:
        per_plant = float(found["зёрен_в_колосе"]["value"])

    y = density * per_plant * mass / 100
    low, high = round(y * (1 - RANGE_PCT)), round(y * (1 + RANGE_PCT))

    assumptions = [
        "замер сделан в одной точке поля, не по сетке проб",
        "протокол сужения: пять рамок по диагонали поля вместо одной снизят разброс",
        f"диапазон ±{int(RANGE_PCT * 100)}% – условный ориентир, не выведен из погрешностей "
        f"компонентов, требует калибровки по фактическим уборкам",
    ]
    if mass_assumption:
        assumptions.append(mass_assumption)

    components.append({"metric": "масса_1000", "what": "масса 1000", "value": mass,
                        "unit": "г", "source": "cropcalc"})

    return {
        "schema": "agro.cropcalc/v1.0",
        "crop_family": fam,
        "yield": {
            "status": "рассчитан",
            "range_kg_ha": [low, high],
            "components": components,
            "missing": [],
            "assumptions": assumptions,
            "formula": FORMULA_TEXT[fam],
            "note": "",
        },
    }


# ---------------------------------------------------------------- погодная часть
# QUEUE3_refbook_weather.md, задача 4. Три расчёта класса B, все требуют дат сева
# и координат; нет одного из входов – расчёт не выполняется, а не оценивается.

CLIMATE_YEARS = 10
CLIMATE_WINDOW = ((8, 1), (12, 15))  # окно поиска перехода: 1 августа – 15 декабря


def load_refbook(fam: str) -> dict | None:
    """Справочник семьи культуры либо None, если его нет.

    "Нет справочника" – штатное состояние (культура вне REFBOOK_FILES или
    файла нет на диске), вегетация становится протоколом. А вот справочник,
    который есть, но не проходит структурный контракт, – отказ на загрузке:
    иначе отсутствующий ключ всплывает через сто строк голым KeyError без
    имени файла (TASK_crop_expansion.md, находки 1 и 2).
    """
    fname = REFBOOK_FILES.get(fam)
    if not fname:
        return None
    path = HERE / "refbook" / fname
    if not path.is_file():
        return None
    return validate_refbook(yaml.safe_load(path.read_text(encoding="utf-8")), str(path))


def maturity_group_for(extraction: dict, refbook: dict,
                        cultivars_table: dict | None = None) -> tuple:
    """(имя_группы, диапазон {gdd_min, gdd_max}, допущение) или (None, None, None).

    Название позиции ищется в **таблице сортов** (`cultivars/<слаг>.yaml`), а не
    в справочнике: раздела `cultivars` в справочнике больше нет, потому что он
    уходит модели в пакет целиком, а таблицу читает только код на стороне A
    (решение владельца 24.09).

    Границы суммы температур по-прежнему берутся из справочника: таблица даёт
    только имя группы, числа остаются агрономией и живут в `maturity_groups`.

    Источник 1 (анкета со слов) пока не заведён структурно – см. TAILS.md.
    """
    cultivar = extraction.get("identification", {}).get("cultivar", {}).get("value")
    found = lookup_cultivar(cultivars_table, cultivar)
    if found.found:
        group_name = (found.entry or {}).get("maturity_group")
        group = (refbook.get("maturity_groups") or {}).get(group_name)
        if group:
            return (group_name, group,
                    f"группа спелости «{group_name}» принята по таблице сортов "
                    f"для позиции «{found.name}» (в материалах названа «{found.searched}»)")
    return None, None, None


def _daily_mean(d: dict) -> float:
    return (d["tmax_c"] + d["tmin_c"]) / 2


def gdd_accumulated(weather: dict, base_temp_c: float) -> float | None:
    if not weather.get("complete"):
        return None
    return round(sum(max(0.0, _daily_mean(d) - base_temp_c) for d in weather["days"]), 1)


def last_decade_rate(weather: dict, base_temp_c: float) -> float | None:
    days = sorted(weather.get("days", []), key=lambda d: d["date"])[-10:]
    if len(days) < 10:
        return None
    return round(sum(max(0.0, _daily_mean(d) - base_temp_c) for d in days) / 10, 2)


def days_to_maturity_range(gdd_now: float, group: dict, daily_rate: float) -> tuple | None:
    if daily_rate <= 0:
        return None
    lo = max(0, round((group["gdd_min"] - gdd_now) / daily_rate))
    hi = max(0, round((group["gdd_max"] - gdd_now) / daily_rate))
    return (min(lo, hi), max(lo, hi))


def _find_transition(days: list, base_temp_c: float) -> str | None:
    """Первый день, после которого скользящее пятидневное среднее суточной
    средней температуры остаётся ниже base_temp_c непрерывно следующие пять
    дней. Собственное определение "устойчивого перехода" – документация
    Open-Meteo его не даёт, это не заимствовано и не общепринятая формула."""
    days = sorted(days, key=lambda d: d["date"])
    means = [_daily_mean(d) for d in days]
    for i in range(len(means) - 9):
        if sum(means[i:i + 5]) / 5 < base_temp_c and sum(means[i + 5:i + 10]) / 5 < base_temp_c:
            return days[i]["date"]
    return None


def temperature_limit(lat: float, lon: float, base_temp_c: float,
                       years: int = CLIMATE_YEARS, current_year: int | None = None) -> dict:
    """Климатическая норма, только архив – ни один год этого расчёта не
    заходит в Historical Forecast API, даже если диапазон случайно пересечётся
    с текущим годом (окно всегда полностью в прошлом)."""
    cy = current_year or date.today().year
    transitions: list[str] = []
    incomplete_years: list[str] = []

    for y in range(cy - years, cy):
        start = date(y, *CLIMATE_WINDOW[0])
        end = date(y, *CLIMATE_WINDOW[1])
        w = weather_mod.fetch_range(lat, lon, start, end)
        if not w.get("complete"):
            incomplete_years.append(str(y))
            continue
        t = _find_transition(w["days"], base_temp_c)
        if t:
            transitions.append(t)
        else:
            incomplete_years.append(f"{y} (переход не найден в окне)")

    if not transitions:
        return {"date": None, "years_used": 0, "years_requested": years,
                "incomplete_years": incomplete_years,
                "note": "климатическая норма не посчитана: ни в одном году переход не найден"}

    doys = [date.fromisoformat(t).timetuple().tm_yday for t in transitions]
    avg_doy = round(sum(doys) / len(doys))
    ref_date = date(cy, 1, 1) + timedelta(days=avg_doy - 1)

    return {
        "date": ref_date.strftime("%d.%m"),
        "years_used": len(transitions),
        "years_requested": years,
        "incomplete_years": incomplete_years,
        "note": f"климатическая норма по {len(transitions)} из {years} лет",
    }


def _days_until_limit(survey_date_iso: str, limit_md: str) -> int | None:
    """Дней от даты съёмки до даты ограничения (ДД.ММ) в текущем сезоне.
    Ограничение уже прошло относительно даты съёмки – вегетация уже
    остановлена, возвращает 0."""
    try:
        survey = date.fromisoformat(survey_date_iso)
        dd, mm = limit_md.split(".")
        limit_this_year = date(survey.year, int(mm), int(dd))
    except (ValueError, TypeError, AttributeError):
        return None
    return 0 if limit_this_year < survey else (limit_this_year - survey).days


def harvest_window_note(harvest_target: str | None, days_range: tuple | None,
                         limit: dict, survey_date_iso: str | None) -> tuple:
    """Возвращает (текст, ограничена_ли_вегетация). Если нижняя граница
    дней-до-спелости превышает остаток дней до температурного ограничения –
    это главный вывод документа (QUEUE3, задача 4), а не число суток."""
    if not harvest_target:
        return "цель уборки не заявлена, окно не формулируется", False
    if days_range is None:
        return "не считается: нет данных для дней до спелости", False

    lo, hi = days_range
    if lo == 0:
        limit_txt = f" (вегетация ограничена {limit['date']})" if limit.get("date") else ""
        return f"порог по норме группы спелости уже достигнут{limit_txt}", False

    if limit.get("date") and survey_date_iso:
        days_left = _days_until_limit(survey_date_iso, limit["date"])
        if days_left is not None and lo > days_left:
            return (f"вегетация ограничена {limit['date']}, остаток суммы температур не "
                     f"набирается за {days_left} сут. до этой даты – налив не завершится "
                     f"(норма по {limit['years_used']} годам)"), True
        limit_txt = f"; вегетация ограничена {limit['date']} (норма по {limit['years_used']} годам)"
    else:
        limit_txt = ""
    return f"через {lo}-{hi} суток при сохранении темпа последней декады{limit_txt}", False


def calc_vegetation(extraction: dict, weather: dict | None, geo: dict | None) -> dict:
    """Класс B, погодная часть: сумма эффективных температур, дни до спелости,
    температурное ограничение, окно уборки. Возвращает status: рассчитан |
    протокол, никогда не заполняет числа при недостающем входе."""
    extraction = validate_extraction(extraction)
    if weather is not None:
        weather = validate_weather(weather)
    if geo is not None:
        geo = validate_geo(geo)

    crop_id = extraction.get("identification", {}).get("crop", {})
    fam = crop_family(crop_id.get("value"))
    sowing = extraction.get("field_context", {}).get("sowing_date", {}).get("value")
    harvest_target = extraction.get("field_context", {}).get("harvest_target", {}).get("value")
    survey_date = (survey_timing_from_mapping(geo).resolved_iso
                   if geo is not None else None)

    base = {"schema": "agro.vegetation/v1.0", "status": "протокол", "gdd": None,
            "maturity_group": None, "days_to_maturity_range": None,
            "temperature_limit": None, "harvest_window": None, "limited": False,
            "assumptions": [], "missing": [], "note": ""}

    refbook = load_refbook(fam) if fam else None
    if refbook is None:
        base["note"] = (f"справочник для «{fam or crop_id.get('value')}» не построен – "
                         f"вегетация не считается")
        return base

    missing = []
    if not sowing:
        missing.append("дата сева")
    if not geo or geo.get("precision") == "нет":
        missing.append("координаты поля")
    if not weather or not weather.get("complete"):
        missing.append("полные погодные данные от даты сева до даты съёмки")

    cultivars_table = load_cultivars(crop_id.get("value"))
    group_name, group, group_assumption = maturity_group_for(
        extraction, refbook, cultivars_table)
    if not group:
        missing.append("группа спелости гибрида (со слов либо по таблице сортов)")

    if missing:
        base["missing"] = missing
        base["note"] = "не хватает для расчёта: " + ", ".join(missing)
        return base

    base_temp_c = refbook["base_temp_c"]
    gdd = gdd_accumulated(weather, base_temp_c)
    rate = last_decade_rate(weather, base_temp_c)
    days_range = days_to_maturity_range(gdd, group, rate) if (gdd is not None and rate) else None
    limit = temperature_limit(geo["lat"], geo["lon"], base_temp_c)
    window_text, limited = harvest_window_note(harvest_target, days_range, limit, survey_date)

    assumptions = [group_assumption]
    if geo["precision"] == "район":
        assumptions.append("координаты по центру района/населённого пункта, не по полю – "
                            "расчёт может отличаться от фактического поля")
    if limit.get("incomplete_years"):
        assumptions.append(f"климатическая норма не учла годы: {', '.join(limit['incomplete_years'])}")

    base.update({
        "status": "рассчитан",
        "gdd": gdd,
        "maturity_group": group_name,
        "days_to_maturity_range": list(days_range) if days_range else None,
        "temperature_limit": limit,
        "harvest_window": window_text,
        "limited": limited,
        "assumptions": assumptions,
        "note": "",
    })
    return base


def _load_optional(path_str: str | None, loader) -> dict | None:
    """weather.json не создаётся вовсе, если координат не было (RUNBOOK.md,
    шаг 5) – путь до него в команде тем не менее фиксированный, чтобы шаг
    не менялся от кейса к кейсу. Отсутствующий файл – не ошибка вызова,
    а тот же "нет данных", что calc_vegetation() и так обрабатывает через
    None (AUDIT4, дефект 4: раньше эти аргументы не передавались вовсе)."""
    if not path_str:
        return None
    p = Path(path_str)
    if not p.is_file():
        print(f"нет файла {p}, соответствующий вход в вегетацию – None", file=sys.stderr)
        return None
    return loader(p)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("python CROPCALC.py extraction.json [cropcalc.json] [weather.json] [geo.json]")
    try:
        extraction_ = load_extraction(sys.argv[1])
        result = calc(extraction_)
        weather_ = _load_optional(
            sys.argv[3] if len(sys.argv) > 3 else None, load_weather
        )
        geo_ = _load_optional(sys.argv[4] if len(sys.argv) > 4 else None, load_geo)
        result["vegetation"] = calc_vegetation(extraction_, weather_, geo_)
        result = validate_cropcalc(result, sys.argv[2] if len(sys.argv) > 2 else "<stdout>")
    except ArtifactContractError as exc:
        sys.exit(f"cropcalc contract error: {exc}")
    y = result["yield"]
    if y["status"] == "рассчитан":
        print(f"урожайность  {y['range_kg_ha'][0]}-{y['range_kg_ha'][1]} кг/га · {result['crop_family']}",
              file=sys.stderr)
    else:
        print(f"урожайность  {y['status']} · {y.get('note', '')}", file=sys.stderr)
    v = result["vegetation"]
    if v["status"] == "рассчитан":
        print(f"вегетация    GDD {v['gdd']}, до спелости {v['days_to_maturity_range']} сут., "
              f"ограничение {v['temperature_limit']['date']}", file=sys.stderr)
    else:
        print(f"вегетация    {v['status']} · {v.get('note', '')}", file=sys.stderr)
    if len(sys.argv) > 2:
        atomic_write_json(Path(sys.argv[2]), result, payload_validator=validate_cropcalc)
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
