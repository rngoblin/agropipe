#!/usr/bin/env python3
"""Разрешение координат поля и даты съёмки. Считает код, не модель.

    python geo.py cases/<id>

Приоритет источников координат (QUEUE3_refbook_weather.md, задача 2;
TASK_exif_extract.md добавил источник 0):
  0. cases/<id>/photo_exif.json – EXIF, извлечённый intake.py при приёме,
     до того, как resize_photos.resize_one вычистил метаданные из самого
     файла (TASK_exif_extract.md). Точность "точная". В кейсах из MAX пуст
     всегда: мессенджер снимает EXIF и у фото, и у файлов (TAILS.md,
     запись 19) – источник для материала, переданного мимо MAX.
  1. EXIF кадра из cases/<id>/photos/*.jpg напрямую – точность "точная".
     Резервный путь для кейсов без photo_exif.json (собраны до этой
     задачи, либо кадры положены в photos/ вручную, не через intake.py) –
     после TASK_exif_extract.md рабочий источник координат только для них,
     обычный кейс к этому моменту уже лишился EXIF в самом файле.
  2. Геометка вложением, cases/<id>/geo_attachment.json {"lat":.., "lon":..} –
     "заявленная": место телефона при отправке, не метаданные снимка
     (решение владельца 19.09). Файл кладёт бот, приняв вложение location
     MAX (intake.save_draft_geo_attachment), или человек при ручном
     переносе. Для кейса из MAX – единственный источник точки.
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

Дата съёмки (TASK_exif_extract.md, п.4-5) резолвится здесь же, не в
отдельном модуле: тот же источник (photo_exif.json), та же причина
("объективный факт из материалов, а не из текста обращения"), тот же
момент пайплайна (до reasoning/SCORE.py, который должен увидеть уже
исправленный лаг материала, а не заявленный). resolve_date() смотрит
и на заявленную дату из extraction.json ("со слов обращения") – приоритет
у извлечённого, заявленная остаётся в timing contract для provenance.
При расхождении больше суток ставится отдельный mismatch-флаг
(п.4: "не выбирать молча").
"""
import json
import sys
from datetime import date as _date
from pathlib import Path

import httpx
from PIL import Image

import exif_extract
from artifact_contracts import (
    ArtifactContractError,
    GEO_SCHEMA,
    load_extraction,
    validate_geo,
)
from httpx_body import raise_with_body
from outbound import _clean_value, parse_intake_md
import regions as regions_mod
from survey_timing import GeoSurveyTimingV1, parse_intake_survey_date
from state_atomicity import atomic_update_json, atomic_write_json
from runtime_paths import configured_path

HERE = Path(__file__).resolve().parent
CACHE_PATH = configured_path("AGROPIPE_GEO_CACHE_PATH", HERE / "geo_cache.json")
GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
GPS_IFD_TAG = 0x8825


def _dms_to_decimal(dms, ref) -> float:
    degrees, minutes, seconds = dms
    value = float(degrees) + float(minutes) / 60 + float(seconds) / 3600
    if ref in ("S", "W"):
        value = -value
    return value


def from_photo_exif(case_dir: Path) -> dict | None:
    """TASK_exif_extract.md: источник 0, см. docstring модуля. Разброс
    координат между кадрами (> 1 км, п.3 задачи) – в note, не молчаливое
    усреднение: координата всё равно берётся (первая с валидным GPS,
    exif_extract.summarize()), но человек, читающий geo.json, видит, что
    кадры сняты не в одной точке."""
    p = case_dir / exif_extract.PHOTO_EXIF_FILENAME
    if not p.is_file():
        return None
    data = json.loads(p.read_text(encoding="utf-8"))
    coords = data.get("coords")
    if not coords or coords.get("lat") is None:
        return None
    note = "из EXIF кадров, извлечено при приёме"
    spread = data.get("geo_spread_km", 0.0)
    if spread > 1.0:
        note += (f" – кадры сняты в разных точках (разброс {spread:.1f} км), "
                 f"координаты не усреднены, взята первая с GPS")
    return {
        "lat": coords["lat"], "lon": coords["lon"],
        "precision": "точная",
        "source": "photo_exif",
        "note": note,
    }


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
    # 19.09.2026, решение владельца: геометка – место телефона при отправке,
    # а не метаданные снимка; точность «заявленная», не «точная» как у EXIF.
    return {
        "lat": lat, "lon": lon,
        "precision": "заявленная",
        "source": "geo_attachment",
        "note": "из геометки, отправленной с приёмом кейса (точка заявлена отправителем)",
    }


def _load_cache() -> dict:
    if CACHE_PATH.is_file():
        return json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    return {}


def _save_cache(cache: dict) -> None:
    def merge(current):
        if not isinstance(current, dict):
            raise TypeError("geo_cache.json должен содержать JSON object")
        return {**current, **cache}

    atomic_update_json(CACHE_PATH, merge, default={})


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


def _case_region(case_dir: Path) -> dict:
    """Регион допуска кейса: из текста приёма, со сверкой с извлечением.

    Решение владельца 25.09, пункт 5. Разрешается из строки «регион» в
    `intake.md`: её печатает оператор, и это самый устойчивый источник текста.
    Извлечение служит сверкой, а не источником: расхождение называется, но
    регион остаётся тем, что в приёме – кто прав, из данных не следует.

    Ни одного кандидата или несколько – регион не разрешён, действуют базовые
    значения справочника, и выбирать первый нельзя (пункт 6). Номер таблицы
    субъектов хранится как есть, 1–13; рядом лежит он же, схлопнутый в
    нумерацию перечней, 1–12, для сопоставления с сортами и уточнениями.
    """
    table = regions_mod.load_subjects()
    intake_text = None
    path = case_dir / "intake.md"
    if path.is_file():
        fields, _ = parse_intake_md(path.read_text(encoding="utf-8"))
        # _clean_value снимает заглушки приёма («не заявлен», «нет») и приставку
        # «со слов» – тем же разбором, что у границы данных.
        intake_text = _clean_value(fields.get("регион"))

    extraction_region = None
    extraction_path = case_dir / "extraction.json"
    if extraction_path.is_file():
        try:
            extraction = load_extraction(extraction_path)
        except ArtifactContractError:
            extraction = None
        if extraction:
            extraction_region = (
                extraction.get("identification", {}).get("region") or {}).get("value")

    found = regions_mod.resolve_region(intake_text, table)
    check = regions_mod.cross_check(intake_text, extraction_region, table)
    return {
        "region_subject": found.subject,
        "region_number": found.region,
        "region_listing_number": found.listing_region,
        "region_candidates": found.candidates,
        "region_source": "intake" if found.subject else None,
        "region_matches_extraction": check["agrees"],
    }


def resolve(case_dir: Path) -> dict:
    # Регион допуска не зависит от того, каким путём нашлись координаты:
    # он разрешается из текста приёма и добавляется к любому исходу.
    region = _case_region(case_dir)

    hit = from_photo_exif(case_dir)
    if hit:
        return {"schema": GEO_SCHEMA, **hit, **region}
    hit = from_exif(case_dir / "photos")
    if hit:
        return {"schema": GEO_SCHEMA, **hit, **region}
    hit = from_attachment(case_dir)
    if hit:
        return {"schema": GEO_SCHEMA, **hit, **region}

    extraction_path = case_dir / "extraction.json"
    place_name = None
    if extraction_path.is_file():
        extraction = load_extraction(extraction_path)
        place_name = extraction.get("identification", {}).get("region", {}).get("value")
    if place_name:
        hit = geocode(place_name)
        if hit:
            return {"schema": GEO_SCHEMA, **hit, **region}

    return {"schema": GEO_SCHEMA, "lat": None, "lon": None, "precision": "нет", "source": None,
            "note": "координаты не определены ни одним из источников", **region}


def _intake_survey_date(case_dir: Path) -> _date | None:
    """Строка «съёмка» intake.md – дата со слов, записанная ботом (шаг даты
    или переспрос полей), тем же разбором шапки, что у границы данных."""
    path = case_dir / "intake.md"
    if not path.is_file():
        return None
    fields, _ = parse_intake_md(path.read_text(encoding="utf-8"))
    return parse_intake_survey_date(fields.get("съёмка"))


def _survey_date_answer(case_dir: Path) -> str:
    """Ответ на шаг даты в боте – только на A, в assembly.json. Нет ключа
    (исторический кейс, приём мимо шага) – «не спросили»."""
    path = case_dir / "assembly.json"
    if not path.is_file():
        return "not_asked"
    try:
        answer = json.loads(path.read_text(encoding="utf-8")).get("survey_date_answer")
    except (OSError, ValueError, AttributeError):
        return "not_asked"
    return answer if answer in ("given", "unknown") else "not_asked"


def resolve_date(case_dir: Path) -> dict:
    """TASK_exif_extract.md, п.4: приоритет у извлечённого из EXIF – оно
    объективнее заявленного. Если даты расходятся больше чем на сутки,
    дополнительно ставится mismatch-флаг.

    18.09.2026, решение владельца: заявленная дата берётся кодом из анкеты
    (intake.md, источник "intake"), минуя модель. Перенос даты моделью
    (timing.date_survey в extraction.json) остаётся для сверки: расхождение
    с анкетой – признак date_model_mismatch, дата при этом из анкеты. Нет
    даты в анкете – заявленной считается перенос модели из свободного текста
    (источник "text"), как раньше. Порядок: EXIF > анкета > текст."""
    model_date = None
    extraction_path = case_dir / "extraction.json"
    if extraction_path.is_file():
        extraction = load_extraction(extraction_path)
        raw = extraction.get("timing", {}).get("date_survey", {}).get("value")
        try:
            model_date = _date.fromisoformat(raw) if raw else None
        except ValueError:
            model_date = None  # не ISO – не наша забота здесь, CHECK_EXTRACTION.py уже валит формат

    intake_date = _intake_survey_date(case_dir)
    answer = _survey_date_answer(case_dir)
    if intake_date is None and answer == "unknown":
        # 21.09.2026, решение владельца (AUDIT_fable_2026-09-21.md, §3.1;
        # TAILS.md Ф15): человек ответил «не знаю» – перенос даты моделью из
        # свободного текста заявленной датой не становится. Дата остаётся
        # неразрешённой (применимость «не определена»), перенос модели в
        # geo.json не пишется: контракт не допускает дату модели без
        # разрешённой даты. Ответ «не спросили» (исторический или ручной
        # кейс) по-прежнему берёт перенос модели.
        model_date = None
    claimed = intake_date or model_date
    stated_source = "intake" if intake_date else ("text" if model_date else None)
    if stated_source == "intake" and answer != "given":
        # дата в анкете есть, а шага не было (переспрос полей, исторический
        # кейс) – человек её всё равно назвал
        answer = "given"
    model_mismatch = bool(intake_date and model_date and intake_date != model_date)

    photo_exif_path = case_dir / exif_extract.PHOTO_EXIF_FILENAME
    exif_date, date_spread_days = None, 0
    if photo_exif_path.is_file():
        data = json.loads(photo_exif_path.read_text(encoding="utf-8"))
        exif_date = data.get("date_survey")
        date_spread_days = data.get("date_spread_days", 0)

    common = {
        "date_survey_claimed": claimed,
        "date_spread_days": date_spread_days,
        "date_survey_answer": answer,
        "date_survey_model": model_date,
        "date_model_mismatch": model_mismatch,
    }
    if not exif_date:
        return GeoSurveyTimingV1(
            date_survey=claimed,
            date_survey_source=stated_source,
            date_mismatch=False,
            **common,
        ).as_json_dict()

    mismatch = bool(claimed and abs((_date.fromisoformat(exif_date) - claimed).days) > 1)
    return GeoSurveyTimingV1(
        date_survey=exif_date,
        date_survey_source="exif",
        date_mismatch=mismatch,
        **common,
    ).as_json_dict()


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("python geo.py cases/<id>")
    case_dir_ = Path(sys.argv[1])
    try:
        result = resolve(case_dir_)
        result.update(resolve_date(case_dir_))
        result = validate_geo(result, str(case_dir_ / "geo.json"))
    except ArtifactContractError as exc:
        sys.exit(f"geo contract error: {exc}")
    atomic_write_json(case_dir_ / "geo.json", result, payload_validator=validate_geo)
    print(json.dumps(result, ensure_ascii=False, indent=2))
