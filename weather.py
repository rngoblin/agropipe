#!/usr/bin/env python3
"""Погодные данные: посуточные Tmax/Tmin от даты сева до даты съёмки.
Класс B, считает код, не модель.

    python weather.py cases/<id> <lat> <lon> <start_date> <end_date>

Источник – Open-Meteo, датасет ERA5-Land явно через `models=era5_land`
(0,1° ~ 11 км, а не 25 км у ERA5 по умолчанию – для одного поля разница
существенна). Архив (`archive-api.open-meteo.com/v1/archive`) отстаёт от
реального времени; документация называет "5 days delay"
(open-meteo.com/en/docs/historical-weather-api, раздел про модели), но
фактическая задержка для конкретной точки и даты бывает больше – проверено
запросом, дыра доходила до 12 суток. Поэтому граница между архивом и хвостом
не фиксированное число дней, а то, что реально вернул архив: где архив отдал
`null`, туда встаёт Historical Forecast API
(`historical-forecast-api.open-meteo.com/v1/forecast`) – другой продукт,
операционные прогонные модели, а не реанализ. Источник и модель пишутся
у каждого дня отдельно, дни двух продуктов не смешиваются молча ни в одной
записи.

Климатическая норма (CROPCALC.py, погодная часть, задача 4) использует
только архив: Historical Forecast API туда не подмешивается ни при каких
обстоятельствах – для нормы важна однородность продукта год к году,
а не свежесть последних дней.

Лицензия: данные Open-Meteo – CC BY 4.0 (open-meteo.com/en/license).
Бесплатный эндпоинт, которым пользуется этот модуль, по условиям
использования (open-meteo.com/en/terms) разрешён только для
некоммерческого использования – документ, в который эти данные попадают,
продаётся клиенту. Это вопрос бизнес-уровня, не технический, зафиксирован
в TAILS.md, а не решён здесь молча. Атрибуция обязательна в любом случае
и пишется в подвал документа (шаблон, задача 6).

Сеть недоступна или данные неполные – `complete: false`, дырки видны
в `errors`. Ни один вызывающий код не имеет права достраивать недостающие
дни по памяти или соседнему году.

Кэш – `cases/<id>/weather.json`, по ключу «координаты плюс диапазон дат»:
если файл уже есть, совпадает по параметрам и получен полным (`complete`),
повторный прогон кейса не ходит в сеть вообще.
"""
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import httpx

from artifact_contracts import (
    ArtifactContractError,
    load_extraction,
    load_geo,
    load_weather,
    validate_weather,
)
from httpx_body import raise_with_body
from survey_timing import survey_timing_from_mapping
from state_atomicity import atomic_write_json

ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
FORECAST_URL = "https://historical-forecast-api.open-meteo.com/v1/forecast"
MODEL = "era5_land"

ATTRIBUTION = "Погодные данные: Open-Meteo.com, датасет ERA5-Land, лицензия CC BY 4.0"
LICENSE_NOTE = ("Бесплатный эндпоинт Open-Meteo по условиям использования (open-meteo.com/"
                 "en/terms) разрешён только для некоммерческого использования – документ "
                 "с этими данными выпускается платно, вопрос вынесен в TAILS.md")


def _fetch(url: str, lat: float, lon: float, start: date, end: date, model: str | None) -> dict:
    params = {
        "latitude": lat, "longitude": lon,
        "start_date": start.isoformat(), "end_date": end.isoformat(),
        "daily": "temperature_2m_max,temperature_2m_min",
        "timezone": "auto",
    }
    if model:
        params["models"] = model
    resp = httpx.get(url, params=params, timeout=20)
    raise_with_body(resp)
    return resp.json()


def _days_from_response(data: dict, source: str, model: str) -> list[dict]:
    daily = data.get("daily", {})
    times = daily.get("time", [])
    tmax = daily.get("temperature_2m_max", [])
    tmin = daily.get("temperature_2m_min", [])
    out = []
    for d, mx, mn in zip(times, tmax, tmin):
        if mx is None or mn is None:
            continue
        out.append({"date": d, "tmax_c": mx, "tmin_c": mn, "source": source, "model": model})
    return out


def fetch_range(lat: float, lon: float, start_date: date, end_date: date) -> dict:
    """Дневной ряд Tmax/Tmin, склеенный из архива и хвоста прогонных данных.
    Граница между ними – не угаданное число дней задержки, а то, что архив
    реально вернул: где он отдал null или дату вообще не прислал, туда
    подставляется Historical Forecast API. Каждый день несёт свой source/
    model – ничего не смешивается без следа."""
    days: list[dict] = []
    errors: list[str] = []

    try:
        data = _fetch(ARCHIVE_URL, lat, lon, start_date, end_date, MODEL)
        days += _days_from_response(data, "archive", MODEL)
    except (httpx.HTTPError, ValueError) as e:
        errors.append(f"архив ({start_date}..{end_date}): {e}")

    covered = {d["date"] for d in days}
    all_dates = [start_date + timedelta(n) for n in range((end_date - start_date).days + 1)]
    missing = [d for d in all_dates if d.isoformat() not in covered]

    if missing:
        tail_start, tail_end = min(missing), max(missing)
        try:
            data = _fetch(FORECAST_URL, lat, lon, tail_start, tail_end, None)
            tail_by_date = {d["date"]: d for d in _days_from_response(data, "forecast_tail", "best_match")}
            for m in missing:
                if m.isoformat() in tail_by_date:
                    days.append(tail_by_date[m.isoformat()])
        except (httpx.HTTPError, ValueError) as e:
            errors.append(f"хвост прогонных данных ({tail_start}..{tail_end}): {e}")

    days.sort(key=lambda d: d["date"])
    expected_days = (end_date - start_date).days + 1
    complete = len(days) == expected_days and not errors

    result = {
        "schema": "agro.weather/v1.0",
        "lat": lat, "lon": lon,
        "start_date": start_date.isoformat(), "end_date": end_date.isoformat(),
        "complete": complete,
        "days": days,
        "days_by_source": {
            "archive": sum(1 for d in days if d["source"] == "archive"),
            "forecast_tail": sum(1 for d in days if d["source"] == "forecast_tail"),
        },
        "errors": errors,
        "attribution": ATTRIBUTION,
        "license_note": LICENSE_NOTE,
        "requested_at": datetime.now().isoformat(timespec="seconds"),
    }
    return validate_weather(result, "weather.fetch_range")


def resolve(case_dir: Path, lat: float, lon: float, start_date: date, end_date: date) -> dict:
    cache_path = case_dir / "weather.json"
    if cache_path.is_file():
        cached = load_weather(cache_path)
        same_params = (cached.get("lat") == lat and cached.get("lon") == lon
                        and cached.get("start_date") == start_date.isoformat()
                        and cached.get("end_date") == end_date.isoformat())
        if same_params and cached.get("complete"):
            return cached

    result = validate_weather(fetch_range(lat, lon, start_date, end_date), str(cache_path))
    atomic_write_json(cache_path, result, payload_validator=validate_weather)
    return result


def _auto_params(case_dir: Path) -> tuple[float, float, date, date] | None:
    """TASK_exif_extract.md, п.5: координаты и даты берутся из файлов
    кейса вместо ручного ввода глазами (RUNBOOK, шаг 5, читал geo.json
    через cat и печатал числа в командную строку). Дата съёмки –
    geo.json.date_survey (уже разрешённая с приоритетом EXIF, см.
    geo.resolve_date()), не сырое extraction.timing.date_survey. Чего-то
    одного не хватает – None: вызывающий код (RUNBOOK) обязан пропустить
    вызов, не подставляя ничего по памяти, то же правило, что и раньше."""
    geo_path = case_dir / "geo.json"
    extraction_path = case_dir / "extraction.json"
    if not geo_path.is_file() or not extraction_path.is_file():
        return None
    geo = load_geo(geo_path)
    if geo.get("precision") == "нет" or geo.get("lat") is None:
        return None
    extraction = load_extraction(extraction_path)
    sowing = extraction.get("field_context", {}).get("sowing_date", {}).get("value")
    survey = survey_timing_from_mapping(geo).resolved_iso
    if not sowing or not survey:
        return None
    try:
        start = date.fromisoformat(sowing)
        end = date.fromisoformat(survey)
    except ValueError:
        return None  # sowing_date не гарантирован ISO схемой (RUNBOOK §5) – не подставляем сами
    return geo["lat"], geo["lon"], start, end


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("python weather.py cases/<id> [lat lon дата_сева(YYYY-MM-DD) дата_съёмки(YYYY-MM-DD)]")
    case_dir_ = Path(sys.argv[1])
    if len(sys.argv) >= 6:
        lat_, lon_ = float(sys.argv[2]), float(sys.argv[3])
        start_ = date.fromisoformat(sys.argv[4])
        end_ = date.fromisoformat(sys.argv[5])
        # Явная форма CLI остаётся для старых кейсов без geo.json, но при
        # наличии canonical date не позволяет незаметно подменить её другой.
        geo_path_ = case_dir_ / "geo.json"
        if geo_path_.is_file():
            try:
                geo_doc_ = load_geo(geo_path_)
            except ArtifactContractError as exc:
                sys.exit(f"geo contract error: {exc}")
            canonical_end_ = survey_timing_from_mapping(geo_doc_).resolved_iso
            if canonical_end_ and end_.isoformat() != canonical_end_:
                sys.exit(f"явная дата съёмки {end_.isoformat()} расходится с canonical "
                         f"geo.json.date_survey {canonical_end_}")
    else:
        try:
            auto = _auto_params(case_dir_)
        except ArtifactContractError as exc:
            sys.exit(f"weather input contract error: {exc}")
        if auto is None:
            sys.exit("нет координат или дат в кейсе (geo.json/extraction.json) – "
                      "передайте их явно: python weather.py cases/<id> lat lon сев съёмка")
        lat_, lon_, start_, end_ = auto
    try:
        result_ = resolve(case_dir_, lat_, lon_, start_, end_)
    except ArtifactContractError as exc:
        sys.exit(f"weather contract error: {exc}")
    print(json.dumps(result_, ensure_ascii=False, indent=2))
