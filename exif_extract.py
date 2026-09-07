#!/usr/bin/env python3
"""Читает дату съёмки и GPS-координаты из EXIF исходного кадра.

TASK_exif_extract.md: читать нужно из необработанных байт, до
`resize_photos.resize_one` – тот теперь полностью вычищает метаданные
(п.1 задачи, "сама очистка не ослабляется"), после него EXIF уже не
осталось бы что читать.

Отсутствие или нечитаемость EXIF – штатная ситуация, не ошибка (п.1
задачи): ни одна функция здесь не бросает исключение, все поля просто
остаются `None`. Вызывающий код (intake.py) сам решает, писать ли строку
в лог "EXIF пуст".

Модель устройства, ориентация, выдержка и прочее из EXIF не читаются
вовсе – задача называет ровно два поля (дата съёмки, GPS), "больше ничего
не берём" (п.2).
"""
import json
from datetime import date, datetime
from math import asin, cos, radians, sin, sqrt
from pathlib import Path

from PIL import ExifTags, Image
from state_atomicity import atomic_update_json

PHOTO_EXIF_FILENAME = "photo_exif.json"

_GPS_IFD = ExifTags.IFD.GPSInfo
_EXIF_IFD = ExifTags.IFD.Exif
_DATETIME_ORIGINAL = 0x9003   # Exif-подIFD
_DATETIME_MAIN = 0x0132       # основной IFD, запасной вариант


def _dms_to_decimal(dms, ref) -> float | None:
    try:
        degrees, minutes, seconds = dms
        value = float(degrees) + float(minutes) / 60 + float(seconds) / 3600
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    if ref in ("S", "W"):
        value = -value
    return round(value, 6)


def _parse_datetime(raw) -> datetime | None:
    if not raw:
        return None
    try:
        return datetime.strptime(str(raw), "%Y:%m:%d %H:%M:%S")
    except ValueError:
        return None


def read_one(path: Path) -> dict:
    """{"date": "YYYY-MM-DD"|None, "lat": float|None, "lon": float|None}.
    Дата – только календарный день (время съёмки нигде дальше не нужно,
    п.2 задачи: "дата и время съёмки" -> date_survey, поле кейса – просто
    дата). Раздельные "нет EXIF вовсе" и "EXIF есть, но без нужных тегов"
    неразличимы для вызывающего кода намеренно – оба ведут к тем же
    пустым полям, разница не влияет ни на одно решение пайплайна."""
    result = {"date": None, "lat": None, "lon": None}
    try:
        img = Image.open(path)
        exif = img.getexif()
    except Exception:
        return result
    if not len(exif):
        return result

    try:
        exif_ifd = exif.get_ifd(_EXIF_IFD)
    except Exception:
        exif_ifd = {}
    raw_dt = exif_ifd.get(_DATETIME_ORIGINAL) or exif.get(_DATETIME_MAIN)
    dt = _parse_datetime(raw_dt)
    if dt:
        result["date"] = dt.date().isoformat()

    try:
        gps = exif.get_ifd(_GPS_IFD)
    except Exception:
        gps = {}
    if gps:
        lat = _dms_to_decimal(gps.get(2), gps.get(1))
        lon = _dms_to_decimal(gps.get(4), gps.get(3))
        if lat is not None and lon is not None:
            result["lat"], result["lon"] = lat, lon

    return result


def _haversine_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1 = a
    lat2, lon2 = b
    r = 6371.0  # средний радиус Земли, км – та же точность, что нужна для
    #             порога в 1 км из задачи, эллипсоид тут не оправдан
    dlat, dlon = radians(lat2 - lat1), radians(lon2 - lon1)
    h = sin(dlat / 2) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(dlon / 2) ** 2
    return 2 * r * asin(sqrt(h))


def summarize(photos: dict) -> dict:
    """photos: {имя файла: {"date":.., "lat":.., "lon":..}}. TASK_exif_extract.md,
    п.3: разброс дат и координат между кадрами – пометка, не молчаливый
    выбор/усреднение. date_survey – самая поздняя дата среди кадров, где
    она вообще есть (п.3: "она определяет актуальность материала")."""
    dates = sorted({p["date"] for p in photos.values() if p.get("date")})
    date_survey = dates[-1] if dates else None
    date_spread_days = 0
    if len(dates) > 1:
        date_spread_days = (date.fromisoformat(dates[-1]) - date.fromisoformat(dates[0])).days

    coords = [(p["lat"], p["lon"]) for p in photos.values()
              if p.get("lat") is not None and p.get("lon") is not None]
    geo_spread_km = 0.0
    if len(coords) > 1:
        geo_spread_km = max(_haversine_km(a, b)
                             for i, a in enumerate(coords) for b in coords[i + 1:])

    return {
        "photos": photos,
        "date_survey": date_survey,
        "date_spread_days": date_spread_days,
        "coords": {"lat": coords[0][0], "lon": coords[0][1]} if coords else None,
        "geo_spread_km": round(geo_spread_km, 3),
    }


def update_case_file(case_dir: Path, new_entries: dict) -> dict:
    """Сливает new_entries (кадры, добавленные в этом вызове) с уже
    записанным cases/<id>/photo_exif.json – так один и тот же код
    обслуживает и первичную сборку (весь черновик разом), и дослание
    (новый кадр, старые не должны потеряться), не два разных пути
    подсчёта, которые могут разойтись. Возвращает записанный словарь."""
    path = case_dir / PHOTO_EXIF_FILENAME
    def merge(current):
        if not isinstance(current, dict):
            raise TypeError("photo_exif.json должен содержать JSON object")
        photos = current.get("photos", {})
        if not isinstance(photos, dict):
            raise TypeError("photo_exif.json.photos должен содержать JSON object")
        return summarize({**photos, **new_entries})

    return atomic_update_json(path, merge, default={})
