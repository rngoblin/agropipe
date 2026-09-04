#!/usr/bin/env python3
"""Разрешение координат поля. Считает код, не модель.

    python geo.py cases/<id>

Приоритет источников (QUEUE3_refbook_weather.md, задача 2):
  1. EXIF кадра из cases/<id>/photos/*.jpg – точность "точная".
  2. Геометка вложением, cases/<id>/geo_attachment.json {"lat":.., "lon":..} –
     "точная". Файл кладёт человек/бот на приёме кейса, если хозяйство
     прислало геолокацию отдельным вложением (шеринг местоположения из
     мессенджера) – EXIF её не несёт.
  3. Геокодирование названия региона из extraction.identification.region
     через геокодер Open-Meteo – "район". Проверено по документации
     (https://open-meteo.com/en/docs/geocoding-api) 2026-08-24: без ключа,
     без лимита запросов для некоммерческого использования, эндпоинт
     https://geocoding-api.open-meteo.com/v1/search, параметры name/count/
     language, поля ответа latitude/longitude/name/admin1..4/country.
  4. Ничего не найдено – "нет".

Уровень "район" – координаты центра населённого пункта или района, не поля;
отклонение до тридцати километров. Метка precision обязательна и уходит
в допущения всех расчётов, которые от координат зависят (weather.py,
CROPCALC.py – погодная часть).

Уровень "нет" – раздел вегетации не формируется вовсе. Не додумывается,
не берётся из соседнего кейса и не оценивается "на глаз".

Кеш геокодирования – geo_cache.json в корне репозитория, коммитится
и растёт со временем: одно и то же название не запрашивается дважды.
"""
import json
import sys
from pathlib import Path

import httpx
from PIL import Image

from httpx_body import raise_with_body

HERE = Path(__file__).resolve().parent
CACHE_PATH = HERE / "geo_cache.json"
GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
GPS_IFD_TAG = 0x8825


def _dms_to_decimal(dms, ref) -> float:
    degrees, minutes, seconds = dms
    value = float(degrees) + float(minutes) / 60 + float(seconds) / 3600
    if ref in ("S", "W"):
        value = -value
    return value


def from_exif(photos_dir: Path) -> dict | None:
    if not photos_dir.is_dir():
        return None
    patterns = ("*.jpg", "*.jpeg", "*.JPG", "*.JPEG", "*.png", "*.PNG")
    photos = sorted({p for pat in patterns for p in photos_dir.glob(pat)})
    for photo in photos:
        try:
            gps = Image.open(photo).getexif().get_ifd(GPS_IFD_TAG)
        except Exception:
            continue
        if not gps:
            continue
        lat, lat_ref = gps.get(2), gps.get(1)
        lon, lon_ref = gps.get(4), gps.get(3)
        if not (lat and lat_ref and lon and lon_ref):
            continue
        return {
            "lat": round(_dms_to_decimal(lat, lat_ref), 6),
            "lon": round(_dms_to_decimal(lon, lon_ref), 6),
            "precision": "точная",
            "source": "exif",
            "note": f"из EXIF кадра {photo.name}",
        }
    return None


def from_attachment(case_dir: Path) -> dict | None:
    p = case_dir / "geo_attachment.json"
    if not p.is_file():
        return None
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        lat, lon = float(d["lat"]), float(d["lon"])
    except (KeyError, ValueError, TypeError, json.JSONDecodeError):
        return None
    return {
        "lat": lat, "lon": lon,
        "precision": "точная",
        "source": "geo_attachment",
        "note": "из геометки, приложенной к кейсу",
    }


def _load_cache() -> dict:
    if CACHE_PATH.is_file():
        return json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    return {}


def _save_cache(cache: dict) -> None:
    CACHE_PATH.write_text(json.dumps(cache, ensure_ascii=False, indent=2, sort_keys=True),
                           encoding="utf-8")


# Проверено на живом геокодере (2026-08-24): составное "Республика Башкортостан,
# село Байрамгулово" не резолвится вовсе, "Байрамгулово" тоже (село слишком
# мелкое для базы), "Республика Башкортостан" – тоже мимо, а "Башкортостан" без
# слова "Республика" и "Курганская" без "область" – резолвятся. Не догадка,
# три прямых запроса к API. Отсюда каскад: сначала строка целиком, затем каждый
# сегмент по запятой от более точного (населённый пункт) к более общему
# (регион), для каждого сегмента – и как есть, и без административного слова.
_STRIP_PREFIXES = ["республика ", "село ", "с. ", "деревня ", "д. ", "посёлок ",
                    "пос. ", "город ", "г. ", "станица ", "хутор "]
_STRIP_SUFFIXES = [" область", " край", " район", " республика"]


def _strip_admin_words(s: str) -> str:
    t = s.strip()
    low = t.lower()
    for pre in _STRIP_PREFIXES:
        if low.startswith(pre):
            t, low = t[len(pre):].strip(), t[len(pre):].strip().lower()
    for suf in _STRIP_SUFFIXES:
        if low.endswith(suf):
            t, low = t[:-len(suf)].strip(), t[:-len(suf)].strip().lower()
    return t


def _query_variants(place_name: str) -> list[str]:
    segments = [s.strip() for s in place_name.split(",") if s.strip()]
    variants: list[str] = []
    seen: set[str] = set()

    def add(v: str) -> None:
        v = v.strip()
        if v and v.lower() not in seen:
            seen.add(v.lower())
            variants.append(v)

    add(place_name)
    for seg in reversed(segments):  # населённый пункт (последний в строке) раньше региона
        add(seg)
        add(_strip_admin_words(seg))
    return variants


def _geocode_query(query: str) -> dict | None:
    """Один запрос к геокодеру для конкретной строки, с кешем по этой строке –
    так регион, общий для многих кейсов, запрашивается один раз на всех.

    Кешируется только настоящее «не найдено» (пустой results от геокодера).
    Сетевая ошибка или битый ответ – не то же самое, что отсутствие места
    в базе: кеш не пишется, следующий кейс с тем же названием получит ещё
    одну попытку, а не унаследует чужой сбой сети (AUDIT4, дефект 10)."""
    key = query.strip().lower()
    cache = _load_cache()
    if key in cache:
        return cache[key]

    try:
        resp = httpx.get(GEOCODE_URL, params={"name": query, "count": 1, "language": "ru"},
                          timeout=10)
        raise_with_body(resp)
        data = resp.json()
    except (httpx.HTTPError, ValueError) as e:
        # TASK_polish_queue.md, блок A3: раньше ошибка терялась молча – geo.json
        # печатается в stdout (RUNBOOK, шаг 5, `> geo.json`), поэтому диагностика
        # только в stderr, не портит перенаправленный вывод.
        print(f"! geocode({query!r}): {e}", file=sys.stderr)
        return None

    results = data.get("results") or []
    if not results:
        cache[key] = None
        _save_cache(cache)
        return None

    r = results[0]
    hit = {"lat": r["latitude"], "lon": r["longitude"], "matched_name": r.get("name")}
    cache[key] = hit
    _save_cache(cache)
    return hit


def geocode(place_name: str) -> dict | None:
    """place_name – например "Республика Башкортостан, село Байрамгулово"."""
    if not place_name:
        return None
    for query in _query_variants(place_name):
        hit = _geocode_query(query)
        if not hit:
            continue
        note = f"геокодировано по «{query}», найдено «{hit['matched_name']}»"
        if query.strip().lower() != place_name.strip().lower():
            note += f" – из вводных «{place_name}» полностью не резолвится"
        return {
            "lat": hit["lat"], "lon": hit["lon"],
            "precision": "район",
            "source": "geocode",
            "matched_name": hit.get("matched_name"),
            "note": note,
        }
    return None


def resolve(case_dir: Path) -> dict:
    hit = from_exif(case_dir / "photos")
    if hit:
        return hit
    hit = from_attachment(case_dir)
    if hit:
        return hit

    extraction_path = case_dir / "extraction.json"
    place_name = None
    if extraction_path.is_file():
        extraction = json.loads(extraction_path.read_text(encoding="utf-8"))
        place_name = extraction.get("identification", {}).get("region", {}).get("value")
    if place_name:
        hit = geocode(place_name)
        if hit:
            return hit

    return {"lat": None, "lon": None, "precision": "нет", "source": None,
            "note": "координаты не определены ни одним из источников"}


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("python geo.py cases/<id>")
    print(json.dumps(resolve(Path(sys.argv[1])), ensure_ascii=False, indent=2))
