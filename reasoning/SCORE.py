#!/usr/bin/env python3
"""Достоверность и применимость. Считает код, не модель.

    python score.py extraction.json

Достоверность – сумма весов четырнадцати признаков.
Применимость – производная от лага между съёмкой и обращением
и от подвижности наблюдаемых объектов.
"""
import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from artifact_contracts import (  # noqa: E402
    ArtifactContractError,
    SCORE_SCHEMA,
    load_extraction,
    load_geo,
    validate_extraction,
    validate_score,
)
from crop_domain import refbook_attached  # noqa: E402
from survey_timing import survey_timing_from_mapping  # noqa: E402
from state_atomicity import atomic_write_json  # noqa: E402

# ---------------------------------------------------------------- достоверность

WEIGHTS = {
    "photos_present":            (6,  "Приложены фото или видео"),
    "angles_count":              (8,  "Три и более ракурса"),
    "closeup_of_affected_organ": (10, "Крупный план поражённого органа"),
    "overview_for_distribution": (8,  "Общий план для оценки распространения"),
    "comment_present":           (10, "Голосовой или текстовый комментарий"),
    "crop_identified":           (6,  "Культура определена"),
    "phase_identified":          (6,  "Фаза развития определена"),
    "geo_present":               (8,  "Геопривязка материалов"),
    "farm_field_identified":     (6,  "Хозяйство и поле идентифицированы"),
    "survey_date_known":         (4,  "Дата съёмки известна"),
    "counts_provided":           (12, "Результаты учёта численности"),
    "field_history_provided":    (8,  "История поля: предшественник, обработки"),
    "underside_examined":        (4,  "Осмотр тыльной стороны органа"),
    "lab_confirmation":          (4,  "Лабораторное подтверждение"),
}

# частичный зачёт разрешён ровно для двух признаков, ровно в половину веса
PARTIAL_ALLOWED = {"overview_for_distribution", "comment_present"}

# те же значения, что ключи словаря m внутри _got() ниже – вынесены наружу,
# чтобы extraction/CHECK_EXTRACTION.py проверял типы evidence_flags по тому
# же набору, а не по своей копии (AUDIT4, дефект 12): разойдись они, проверка
# либо начала бы валить корректный вход, либо перестала ловить некорректный
PARTIAL_VALUES = {"full", True, "partial", "minimal", "none", False, None}

BANDS = [(59, "Недостаточная. Только описание"),
         (84, "С оговорками"),
         (100, "Высокая")]


# Точность, при которой координаты – «геопривязка материалов». «Заявленная» –
# геометка MAX: место телефона при отправке, не метаданные снимка; баллы те
# же, основание другое (TASK_geo_and_date_channels.md, «Точность геометки»).
GEO_PRESENT_PRECISIONS = ("точная", "заявленная")
GEO_DECLARED_BASIS = "да, точка заявлена отправителем"


def _got(flag: str, val, weight: int) -> tuple[int, str]:
    if flag == "angles_count":
        n = int(val or 0)
        return (weight, f"{n} ракурса") if n >= 3 else (0, f"{n} ракурса, нужно 3")
    if flag in PARTIAL_ALLOWED:
        # TASK_loud_defaults.md, блок A (прецедент C2): незнакомое значение
        # здесь раньше молча получало 0 – "detailed" вместо "partial" увело
        # достоверность на 10 п.п. у живого клиента, и никто бы не заметил.
        # extraction/CHECK_EXTRACTION.py ловит это на границе после первого
        # прохода, но SCORE.py не должен полагаться на то, что его вызвали
        # только после проверки – достоверность идёт в документ клиенту,
        # тихая подмена здесь недопустима вторым слоем тоже.
        if val not in PARTIAL_VALUES:
            raise ValueError(
                f"evidence_flags.{flag}: значение вне допустимого набора "
                f"(full/true/partial/minimal/none/false/null), получено {val!r}")
        m = {"full": weight, True: weight, "partial": weight // 2,
             "minimal": weight // 2, "none": 0, False: 0, None: 0}
        got = m[val]
        return got, {weight: "полностью", weight // 2: "частично", 0: "нет"}[got]
    return (weight, "да") if val else (0, "нет")


def confidence(flags: dict, geo: dict | None = None) -> dict:
    """geo – результат geo.resolve()/geo.py (cases/<id>/geo.json), если
    есть. TASK_exif_extract.md, п.6: geo_present должен засчитываться по
    наличию координат в кейсе, а не по строке в intake.md (и уж тем более
    не по догадке модели, на которой держался этот признак до сих пор) –
    "точная" (EXIF кадра) и "заявленная" (геометка отправителя, решение
    владельца 19.09, вариант Б) значат признак выполнен, "район"
    (геокодировано по названию, не по материалам) и "нет" – не выполнен.
    У "заявленной" своё основание строки (GEO_DECLARED_BASIS): score.json
    уходит во второй проход, так различие видят и модель, и документ.
    Без geo.json (старые кейсы, вызов без case_dir) – берётся то, что
    прислал первый проход, поведение как раньше."""
    flags = dict(flags)
    if geo is not None:
        flags["geo_present"] = geo.get("precision") in GEO_PRESENT_PRECISIONS
        # 18.09.2026, решение владельца: «дата съёмки известна» – по дате,
        # разрешённой кодом (geo.resolve_date: EXIF > анкета > текст), а не
        # по флагу модели. Без geo.json (старые кейсы) – флаг модели, как был.
        flags["survey_date_known"] = survey_timing_from_mapping(geo).date_survey is not None

    rows, total = [], 0
    for flag, (weight, name) in WEIGHTS.items():
        got, why = _got(flag, flags.get(flag), weight)
        total += got
        if flag == "geo_present" and got and geo is not None and geo.get("precision") == "заявленная":
            why = GEO_DECLARED_BASIS
        # "flag" – чисто добавочное поле, ничего не меняет для существующих
        # потребителей rows (name/weight/got/basis как были). Нужно
        # build_case.py, чтобы перегенерировать name/basis на нужном языке
        # без парсинга уже готовой русской строки (i18n, английская версия).
        rows.append({"flag": flag, "name": name, "weight": weight, "got": got, "basis": why})

    caps = []
    if not flags.get("crop_identified"):
        caps.append({
            "reason": "crop_not_identified",
            "max_score": 40,
            "applied": total > 40,
        })
        total = min(total, 40)
    elif not flags.get("phase_identified"):
        caps.append({
            "reason": "phase_not_identified",
            "max_score": 55,
            "applied": total > 55,
        })
        total = min(total, 55)

    band = next(b for lim, b in BANDS if total <= lim)
    return {"score": total, "band": band, "rows": rows,
            "conditional_only": not flags.get("counts_provided"), "caps": caps}


# ---------------------------------------------------------------- применимость

MOBILE = {"имаго_чешуекрылого", "гусеница", "яйцекладка_групповая", "яйцо_одиночное",
          "жук", "личинка_жука", "клоп", "тля", "трипс", "клещ", "муха_комар",
          "пятно_некроз", "пятно_хлороз", "налёт", "пустула", "минирование"}

LIMITS = {True: (7, 14), False: (14, 30)}   # подвижный / статичный объект


def _resolved_lag_days(extraction: dict, geo: dict | None) -> int | None:
    """TASK_exif_extract.md, п.4-5: geo.json.date_survey уже разрешён с
    приоритетом EXIF (geo.resolve_date()) – лаг материала, от которого
    зависит применимость (CLAUDE.md, правило 2, "не обсуждается"), должен
    считаться от него, а не от заявленной модели даты. date_intake код
    не поправляет – это дата обращения, объективно проставленная intake.py
    при сборке (не EXIF-зависима), первый проход её просто транскрибирует."""
    if geo is None:
        return extraction.get("timing", {}).get("lag_days")
    resolved_date = survey_timing_from_mapping(geo).resolved_iso
    if not resolved_date:
        # geo.json есть, а дата кодом не разрешена (например, ответ «не знаю»
        # на шаг даты): лаг не считается вовсе. Перенос модели из
        # extraction.timing здесь не подставляется – иначе «не знаю»
        # перебивался бы моделью (AUDIT_fable_2026-09-21.md, §3.1; TAILS.md Ф15).
        return None
    date_intake = extraction.get("timing", {}).get("date_intake", {}).get("value")
    if not date_intake:
        return extraction.get("timing", {}).get("lag_days")
    try:
        return (date.fromisoformat(date_intake) - date.fromisoformat(resolved_date)).days
    except ValueError:
        return extraction.get("timing", {}).get("lag_days")


def applicability(extraction: dict, geo: dict | None = None) -> dict:
    lag = _resolved_lag_days(extraction, geo)
    morphs = {o["morphotype"] for o in extraction.get("observations", [])}
    mobile = bool(morphs & MOBILE)
    ok, ref = LIMITS[mobile]

    # TASK_exif_extract.md, п.4: обе даты в кейс при расхождении, источник
    # разрешённой даты – видно в документе (build_case.py читает эти поля
    # из score.json, не пересчитывает сам).
    date_extra = survey_timing_from_mapping(geo).as_json_dict()

    if lag is None:
        return {"level": "не определена", "lag_days": None, "mobile": mobile,
                "note": "дата съёмки не установлена, срок материала не рассчитывается", **date_extra}
    if lag < 0:
        # Дата съёмки позже даты обращения – опечатка или будущая дата в
        # анкете. Раньше «-8 сут., выводы применимы» (AUDIT_fable_2026-09-21.md,
        # §3.2; TAILS.md Ф16). Лаг сохраняется как улика, уровень – как у
        # неустановленной даты: сроки не назначаются.
        return {"level": "не определена", "lag_days": lag, "mobile": mobile,
                "note": f"дата съёмки позже даты обращения на {-lag} сут., срок материала "
                        f"не рассчитывается – проверить дату", **date_extra}
    if lag <= ok:
        return {"level": "актуально", "lag_days": lag, "mobile": mobile,
                "note": f"материалу {lag} сут., выводы применимы", **date_extra}
    if lag <= ref:
        return {"level": "справочно", "lag_days": lag, "mobile": mobile,
                "note": f"материалу {lag} сут. Фенологическое состояние могло измениться: "
                        f"выводы о сроках требуют подтверждения выездом", **date_extra}
    return {"level": "недействительно", "lag_days": lag, "mobile": mobile,
            "note": f"материалу {lag} сут. За этот срок наблюдавшиеся объекты прошли "
                    f"развитие. Документ фиксирует факт на дату съёмки и задаёт протокол "
                    f"повторного обследования, но основанием для обработки не является",
            **date_extra}


def score(extraction: dict, case_dir: Path | None = None) -> dict:
    extraction = validate_extraction(extraction)
    geo = None
    if case_dir is not None:
        geo_path = Path(case_dir) / "geo.json"
        if geo_path.is_file():
            geo = load_geo(geo_path)
    crop_value = extraction.get("identification", {}).get("crop", {}).get("value")
    result = {
        "schema": SCORE_SCHEMA,
        "confidence": confidence(extraction.get("evidence_flags", {}), geo),
        "applicability": applicability(extraction, geo),
        # Признак ставится всегда, а не только когда справочника нет: иначе
        # «поля нет» означало бы разом и «старый артефакт», и «справочник
        # подключён», и CHECK_REASONING не смог бы их различить
        # (TASK_crop_expansion.md, Р6, пункт 3).
        "refbook_attached": refbook_attached(crop_value),
        # Только номер региона и ничего больше (решение владельца 25.09,
        # пункт 5). Название субъекта остаётся на стороне A в geo.json: модель
        # и так видит регион текстом в извлечении, а для сопоставления
        # региональных уточнений нужен номер. Номер уже схлопнут в нумерацию
        # перечней, 1–12.
        "region_number": (geo or {}).get("region_listing_number"),
        "provenance": {
            "producer": "reasoning/SCORE.py",
            "method": "deterministic_weights_v1",
        },
    }
    return validate_score(result)


if __name__ == "__main__":
    src = sys.argv[1] if len(sys.argv) > 1 else "../fixtures/extraction_nut_saratov.json"
    try:
        res = score(load_extraction(src), case_dir=Path(src).resolve().parent)
    except (ArtifactContractError, ValueError) as e:
        sys.exit(f"SCORE.py: {e}")
    c, a = res["confidence"], res["applicability"]
    # человекочитаемая сводка – в stderr: видна в терминале при любом вызове,
    # не мешает stdout, если оттуда ждут JSON (см. ниже)
    print(" + ".join(str(r["got"]) for r in c["rows"]) + f" = {c['score']}", file=sys.stderr)
    print(f"достоверность  {c['score']}/100 · {c['band']}", file=sys.stderr)
    print(f"применимость   {a['level']} · {a['note']}", file=sys.stderr)
    if c["conditional_only"]:
        print("флаг           учёта нет: рекомендации только условные", file=sys.stderr)
    if len(sys.argv) > 2:
        atomic_write_json(Path(sys.argv[2]), res, payload_validator=validate_score)
    else:
        # без явного пути вывода – JSON в stdout, чтобы `SCORE.py x.json > score.json` тоже работал
        print(json.dumps(res, ensure_ascii=False, indent=2))
