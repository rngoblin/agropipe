#!/usr/bin/env python3
"""Проверка выхода первого прохода. Запускается на каждом кейсе.

    python check_extraction.py extraction.json
"""
import json
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "reasoning"))
from artifact_contracts import ArtifactContractError, load_extraction  # noqa: E402
from SCORE import PARTIAL_ALLOWED, PARTIAL_VALUES  # noqa: E402

PAPER_SHEET_REQUEST = re.compile(r"бумажк|лист\w*\s+с\s+дат", re.IGNORECASE)
BANNED_TAXA = ["helicoverpa", "spodoptera", "mamestra", "heliothis", "mythimna",
               "leucania", "armigera", "exigua", "brassicae", "совка", "медведиц",
               "кокцинеллид", "трихограмм", "фузариоз", "альтернариоз", "пероноспороз"]
BANNED_HEDGE = ["вероятно", "скорее всего", "предположительно", "возможно, это", "%"]
BANNED_AI = ["хлорантранилипрол", "индоксакарб", "эмамектин", "пиретроид",
             "bacillus", "метоксифенозид", "имидаклоприд", "тебуконазол"]

MORPHOTYPES = {
    "имаго_чешуекрылого", "гусеница", "яйцекладка_групповая", "яйцо_одиночное", "жук",
    "личинка_жука", "клоп", "тля", "трипс", "клещ", "муха_комар", "пятно_некроз",
    "пятно_хлороз", "налёт", "пустула", "объедание", "скелетирование", "минирование",
    "входное_отверстие", "увядание", "деформация", "полегание", "признак_спелости",
    "иное",
}
SOURCES = {"photo", "voice", "text", "geo", "exif", "inferred", None}
FLAGS = {"photos_present", "angles_count", "closeup_of_affected_organ",
         "overview_for_distribution", "comment_present", "crop_identified",
         "phase_identified", "geo_present", "farm_field_identified",
         "survey_date_known", "counts_provided", "field_history_provided",
         "underside_examined", "lab_confirmation"}
SLOTS = {"БУМАЖКА", "ПОЛЕ", "РЯДОК", "РАСТЕНИЕ", "ВПЛОТНУЮ", "ИЗНАНКА",
         "РАЗЛОМ", "ЛИНЕЙКА", "РАМКА", "без_слота"}
EVENT_TYPES = {"обращение", "плановый_осмотр", "демоучасток", "оценка_состояния"}
HARVEST_TARGETS = {"зерно", "силос", "семена", None}
COUNT_KEYS = {"what", "value", "unit", "source", "metric"}
# закрытый список – CROPCALC.py сопоставляет counts[] с компонентами формулы
# урожайности по metric, не по тексту what. what остаётся человеческой
# формулировкой для документа, metric – машинным ключом. "иное" – для всего,
# что не входит в формулу урожайности (например, число початков на растение);
# для него CROPCALC.py использует резервный словарь подстрок по what.
COUNT_METRICS = {"густота", "озернённость", "рядов_зерна", "зёрен_в_ряду",
                  "продуктивных_стеблей", "зёрен_в_колосе", "масса_1000",
                  "диаметр_корзинки", "длина_початка", "иное"}


# Вердикты-пустышки: поле, в котором не осталось ничего, кроме такого оборота,
# обоснованием не является. Решение владельца: порогов в символах не вводим,
# проверяется структура, а не длина. Сопоставление по границам слова.
VACUOUS_JUSTIFICATION = ("отклонение от нормы", "не норма", "не соответствует норме",
                          "ненормально", "признаки отклонения", "хуже нормы",
                          "плохое состояние", "в норме", "всё хорошо")
# Полярность – про признак в кадре. Вывод о массиве из одного кадра не делается.
FIELD_WIDE_CLAIM = ("по всему полю", "на всём поле", "на всей площади",
                     "повсеместно", "весь массив")
VACUOUS_PATTERNS = tuple(
    re.compile(rf"\b{re.escape(phrase)}\b", re.I) for phrase in VACUOUS_JUSTIFICATION
)
FIELD_WIDE_PATTERNS = tuple(
    (phrase, re.compile(rf"\b{re.escape(phrase)}\b", re.I)) for phrase in FIELD_WIDE_CLAIM
)


def _normalized(text: str) -> str:
    return re.sub(r"[\s\W_]+", " ", (text or "").casefold()).strip()


def _only_a_verdict(text: str) -> bool:
    """Осталось ли в поле что-нибудь, кроме вердикта и пунктуации."""
    residue = text or ""
    for pattern in VACUOUS_PATTERNS:
        residue = pattern.sub(" ", residue)
    return not re.search(r"[^\W_]", residue, re.UNICODE)


def _check_polarity(d: dict) -> list[str]:
    """R10-H5-E: допуск полярности, локуса и тождества локуса.

    Полярность – утверждение первого прохода о видимом, поэтому она обязана
    быть привязана к своему свидетельству: прямой источник, ненулевая
    уверенность, пригодный кадр для фото. Происхождение не смешивается:
    `inferred` отклонения не устанавливает вовсе.
    """
    from diagnostic_evidence import OBSERVED, REPORTED, locus_classes, usable_observations

    bad: list[str] = []
    observations = d.get("observations", [])
    by_id = {o["id"]: o for o in observations if o.get("id")}

    for observation in observations:
        path = observation.get("id", "observations[?]")
        polarity = observation.get("polarity")
        if polarity is None:
            continue
        # Решение владельца: отсутствующий локус не устанавливает ничего.
        # Если полярность оценена, значит осмотренный объект назван.
        if observation.get("locus") is None:
            bad.append(f"{path}: полярность оценена, но локус не заявлен")

        value = polarity.get("value")
        kind = polarity.get("comparison_kind")
        if kind == "сравнение_невозможно" and value != "неоднозначно":
            bad.append(f"{path}.polarity: сравнение_невозможно только при «неоднозначно»")

        for key in ("feature", "comparison"):
            text = polarity.get(key) or ""
            if not text.strip():
                bad.append(f"{path}.polarity.{key}: обоснование пусто")
            elif _only_a_verdict(text):
                bad.append(f"{path}.polarity.{key}: обоснование не содержит ничего, "
                            f"кроме вердикта")
            for phrase, pattern in FIELD_WIDE_PATTERNS:
                if pattern.search(text):
                    bad.append(f"{path}.polarity.{key}: «{phrase}» – вывод о поле "
                                f"не делается из осмотренного признака")

        restated = {_normalized(polarity.get("feature")),
                    _normalized(observation.get("what")),
                    _normalized(observation.get("appearance"))}
        if _normalized(polarity.get("comparison")) in restated - {""}:
            bad.append(f"{path}.polarity.comparison: пересказ наблюдения не является "
                        f"сравнением")

        if value != "отклонение":
            continue
        source = observation.get("source")
        if source not in OBSERVED | REPORTED:
            bad.append(f"{path}.polarity: отклонение требует прямого источника, "
                        f"source={source} (inferred свидетельством не является)")
        if not (observation.get("confidence") or 0) > 0:
            bad.append(f"{path}.polarity: отклонение требует confidence больше нуля")
        if source in OBSERVED and not any(
            frame.get("usable") and frame.get("slot") in (observation.get("frames") or [])
            for frame in d.get("frames", [])
        ):
            bad.append(f"{path}.polarity: отклонение по фото требует пригодного кадра")

    usable_ids = {o["id"] for o in usable_observations(d)}
    for members in locus_classes(d):
        loci = {by_id[member].get("locus") for member in members}
        if len(members) > 1 and len(loci) > 1:
            bad.append(f"один локус – один анатомический масштаб, "
                        f"класс {sorted(members)} заявляет {sorted(map(str, loci))}")
        marked = {member: (by_id[member].get("polarity") or {}).get("value")
                  for member in members if member in usable_ids}
        deviations = [m for m, v in marked.items() if v == "отклонение"]
        norms = [m for m, v in marked.items() if v == "норма"]
        if not (deviations and norms):
            continue
        pair_declared = any(
            {tension.get("a"), tension.get("b")} <= set(members)
            for tension in d.get("raw_tensions", [])
        )
        if not pair_declared:
            bad.append(f"противоречие полярности на одном локусе {sorted(members)} "
                        f"не объявлено в raw_tensions")
    return bad


def _is_vacuous(d: dict) -> bool:
    """Синтаксически валидный, но полностью пустой вход (AUDIT4, дефект 1 –
    такой extraction.json раньше проходил с OK, неотличимо от кейса с низкой,
    но настоящей достоверностью). Ни один evidence_flags не включён, нет
    кадров, наблюдений, подсчётов, и ни одно value в identification/
    field_context не заполнено."""
    flags = d.get("evidence_flags", {})
    if any(flags.values()):
        return False
    if d.get("observations") or d.get("frames") or d.get("counts"):
        return False

    def all_null(o) -> bool:
        if isinstance(o, dict):
            if "value" in o and "confidence" in o and o.get("value") is not None:
                return False
            return all(all_null(v) for v in o.values())
        if isinstance(o, list):
            return all(all_null(v) for v in o)
        return True

    return all_null(d.get("identification", {})) and all_null(d.get("field_context", {}))


def _check_observation_references(d: dict) -> list[str]:
    """Validate relationships that cannot be expressed by the static schema."""
    bad: list[str] = []
    observation_ids = [o["id"] for o in d.get("observations", [])]
    duplicate_ids = sorted(
        observation_id
        for observation_id, count in Counter(observation_ids).items()
        if count > 1
    )
    if duplicate_ids:
        bad.append(f"повторяются идентификаторы observations: {duplicate_ids}")

    ids = set(observation_ids)
    for tension in d.get("raw_tensions", []):
        for key in ("a", "b"):
            if tension[key] not in ids:
                bad.append(
                    f"raw_tensions ссылается на несуществующее {tension[key]}"
                )
        if tension["a"] == tension["b"]:
            bad.append(
                f"raw_tensions не может связывать наблюдение {tension['a']} само с собой"
            )
    # R10-H5-E: тождество локуса – ссылка на другое наблюдение, не на себя.
    for observation in d.get("observations", []):
        other = observation.get("same_locus_as")
        if other is None:
            continue
        if other not in ids:
            bad.append(f"same_locus_as ссылается на несуществующее {other}")
        elif other == observation["id"]:
            bad.append(
                f"same_locus_as не может связывать наблюдение {other} само с собой"
            )
    for frame in d.get("frames", []):
        for observation_id in frame.get("contains", []):
            if observation_id not in ids:
                bad.append(
                    f"кадр {frame.get('file')} ссылается на несуществующее "
                    f"{observation_id}"
                )
    return bad


def check(
    path: str,
    *,
    expected_media_filenames: tuple[str, ...] | None = None,
) -> list[str]:
    case_dir = Path(path).resolve().parent
    d = load_extraction(path)
    blob = json.dumps(d, ensure_ascii=False).lower()
    from diagnostic_evidence import evidence_issues
    bad: list[str] = evidence_issues(d)

    if _is_vacuous(d):
        bad.append("вход пуст: ни один evidence_flags не включён, ни одно значение "
                    "identification/field_context не заполнено, нет ни кадров, ни "
                    "наблюдений, ни подсчётов – это отсутствие материала, а не "
                    "низкая достоверность, дальше по конвейеру не идёт")

    for group, words in (("видовое название", BANNED_TAXA),
                         ("хедж/вероятность", BANNED_HEDGE),
                         ("действующее вещество", BANNED_AI)):
        for w in words:
            if w in blob:
                bad.append(f"{group}: «{w}»")

    def walk(o, path=""):
        if isinstance(o, dict):
            if "value" in o and "confidence" in o:
                if o.get("source") not in SOURCES:
                    bad.append(f"неизвестный source: {path}")
                if o["value"] is not None and o.get("source") is None:
                    bad.append(f"значение без источника: {path}")
            for k, v in o.items():
                walk(v, f"{path}.{k}")
        elif isinstance(o, list):
            for i, v in enumerate(o):
                walk(v, f"{path}[{i}]")

    walk(d)

    et = d.get("event_type")
    if et not in EVENT_TYPES:
        bad.append(f"event_type вне словаря: {et}")

    bad.extend(_check_observation_references(d))
    for f in d.get("frames", []):
        if f.get("slot") not in SLOTS:
            bad.append(f"кадр {f.get('file')}: слот вне словаря: {f.get('slot')}")
        # AUDIT4, дефект 15: frames[].file может назвать файл, которого нет в
        # photos/ – раньше это не проверялось нигде, и в документ уходила
        # аккуратная плашка вместо фото без единого предупреждения по дороге.
        # По basename, не по всему пути – build_case.py._photo_src() тоже берёт
        # только Path(file).name, часть реальных кейсов пишет "photos/xxx.jpg",
        # часть просто "xxx.jpg" (расхождение само по себе не новое, но раз
        # уж CHECK_EXTRACTION.py теперь трогает это поле – сверяться с тем же
        # правилом, что и сборка документа, а не заводить второе)
        file = f.get("file")
        if file and not (case_dir / "photos" / Path(file).name).is_file():
            bad.append(f"кадр {file}: файла нет в {case_dir / 'photos'}")
    for o in d.get("observations", []):
        if o["morphotype"] not in MORPHOTYPES:
            bad.append(f"морфотип вне словаря: {o['morphotype']}")
        for sl in o.get("frames", []):
            if not any(fr["slot"] == sl and o["id"] in fr.get("contains", [])
                       for fr in d.get("frames", [])):
                bad.append(f"{o['id']} -> слот {sl}, обратной связи нет")

    # РАЗЛОМ – единственный кадр, который вообще видит спелость (молочная линия,
    # чёрный слой и т.п.). Если он снят, а признак_спелости не заведён ни одним
    # наблюдением, значит главный кадр не использован (RUNBOOK.md, шаг 3, п.6)
    has_razlom = any(f.get("slot") == "РАЗЛОМ" and f.get("usable") for f in d.get("frames", []))
    has_ripeness = any(o.get("morphotype") == "признак_спелости"
                        for o in d.get("observations", []))
    if has_razlom and not has_ripeness:
        bad.append("есть кадр РАЗЛОМ, но нет наблюдения с морфотипом признак_спелости")

    for i, c in enumerate(d.get("counts", [])):
        missing_keys = COUNT_KEYS - set(c.keys())
        if missing_keys:
            bad.append(f"counts[{i}]: не хватает ключей {sorted(missing_keys)}")
        elif c["metric"] not in COUNT_METRICS:
            bad.append(f"counts[{i}]: metric вне словаря: {c['metric']}")

    # ``harvest_target`` is an optional nullable object in agro.extraction/v2.0.
    # Pydantic has already rejected every non-object/non-null representation at
    # this boundary, so keep null/absence as the contract's "unknown" state and
    # only dereference an object.  Do not manufacture a Fact from missing data.
    harvest_target = d["field_context"].get("harvest_target")
    ht = harvest_target.get("value") if harvest_target is not None else None
    if ht not in HARVEST_TARGETS:
        bad.append(f"harvest_target вне словаря: {ht}")

    evidence_flags = d.get("evidence_flags", {})
    missing = FLAGS - set(evidence_flags)
    if missing:
        bad.append(f"нет признаков достоверности: {sorted(missing)}")

    # Evidence flags are assertions about the material, not decorative metadata.
    # Keep optional evidence optional, but reject a flag that claims evidence
    # exists while the corresponding structured evidence is empty.  In the LLM
    # path ``case_dir/photos`` is materialized from the exact canonical media
    # manifest, so this also binds frame references to that manifest.
    photo_files = {
        item.name
        for item in (case_dir / "photos").iterdir()
        if item.is_file() and not item.is_symlink()
    } if (case_dir / "photos").is_dir() else set()
    frames = d.get("frames", [])
    # New provider outputs must account for every transmitted image, including
    # unusable frames. The caller supplies the exact request manifest; directory
    # contents alone are not proof that a file was transmitted. None preserves
    # the historical file-reader policy for already accepted artifacts.
    if expected_media_filenames is not None:
        expected = Counter(expected_media_filenames)
        returned = Counter(frame["file"] for frame in frames)
        for label, counts in (("input media manifest", expected), ("frames", returned)):
            duplicates = sorted(name for name, count in counts.items() if count > 1)
            if duplicates:
                bad.append(f"{label}: повторяются имена файлов: {duplicates}")
        missing = sorted(expected.keys() - returned.keys())
        unknown = sorted(returned.keys() - expected.keys())
        if missing:
            bad.append(f"frames: отсутствуют файлы из input media manifest: {missing}")
        if unknown:
            bad.append(f"frames: неизвестные файлы вне input media manifest: {unknown}")
    if evidence_flags.get("photos_present") is True and not frames:
        bad.append("evidence_flags.photos_present=true, но нет ни одной ссылки frames "
                   "на переданный media manifest")
    for index, frame in enumerate(frames):
        filename = Path(frame.get("file") or "").name
        if not filename:
            bad.append(f"frames[{index}]: не указано имя файла из media manifest")
        elif filename not in photo_files:
            bad.append(f"frames[{index}]: файл {filename} отсутствует в media manifest")

    if evidence_flags.get("counts_provided") is True:
        meaningful_counts = [
            item for item in d.get("counts", [])
            if item.get("what") and item.get("value") is not None and item.get("source")
        ]
        if not meaningful_counts:
            bad.append("evidence_flags.counts_provided=true, но meaningful counts/evidence нет")

    # AUDIT4, дефект 12: наличие всех 14 ключей проверялось выше, тип значения –
    # нет. Нечисловой angles_count ронял reasoning/SCORE.py на int(val) молча
    # для читателя (падение с трассировкой вместо понятного отказа здесь)
    for flag, val in evidence_flags.items():
        if flag not in FLAGS:
            continue
        if flag == "angles_count":
            if not isinstance(val, int) or isinstance(val, bool):
                bad.append(f"evidence_flags.angles_count: должно быть целым числом, "
                            f"получено {val!r}")
        elif flag in PARTIAL_ALLOWED:
            if val not in PARTIAL_VALUES:
                bad.append(f"evidence_flags.{flag}: значение вне допустимого набора "
                            f"(full/true/partial/minimal/none/false/null), получено {val!r}")
        elif not isinstance(val, bool):
            bad.append(f"evidence_flags.{flag}: должно быть true/false, получено {val!r}")

    # AUDIT4, дефект 17 (довести): CHECK_REASONING.py ловит внутренние имена
    # признаков достоверности в тексте второго прохода (реальный случай на
    # kurgan_sunflower), но у первого прохода такой защиты не было – имена
    # ровно те же 14 ключей, только законно живут внутри evidence_flags,
    # поэтому сканируется не весь документ, а документ без этого поддерева
    free_text = {k: v for k, v in d.items() if k != "evidence_flags"}
    free_blob = json.dumps(free_text, ensure_ascii=False).lower()
    for flag in FLAGS:
        if flag in free_blob:
            bad.append(f"внутреннее имя признака достоверности вне evidence_flags: «{flag}»")

    timing = d.get("timing", {})
    for key in ("date_survey", "date_intake"):
        v = timing.get(key, {}).get("value")
        if v and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
            bad.append(f"{key}: формат должен быть YYYY-MM-DD (ISO), получено «{v}»")
    # Дата съёмки позже даты обращения – опечатка или будущая дата во вводных;
    # раньше давала отрицательный лаг и «актуально» в reasoning/SCORE.py
    # (AUDIT_fable_2026-09-21.md, §3.2; TAILS.md Ф16).
    survey_v = timing.get("date_survey", {}).get("value")
    intake_v = timing.get("date_intake", {}).get("value")
    if survey_v and intake_v and survey_v > intake_v:
        bad.append(f"timing: дата съёмки {survey_v} позже даты обращения {intake_v}")
    lag_v = timing.get("lag_days")
    if isinstance(lag_v, int) and not isinstance(lag_v, bool) and lag_v < 0:
        bad.append(f"timing.lag_days: отрицательный лаг {lag_v}")

    ca = {x["what"].lower() for x in d.get("checked_absent", [])}
    nc = {x["what"].lower() for x in d.get("not_checked", [])}
    if ca & nc:
        bad.append(f"признак и осмотрен, и не осмотрен: {sorted(ca & nc)}")

    q = d.get("followup_question") or ""
    if q.count("?") > 1 or len(q) > 160:
        bad.append("followup_question длиннее одной фразы")

    # AUDIT.md, К3: листок с датой и номером поля у хозяйства не запрашивается
    # (EXTRACTION_2.0.md, слоты кадров). Его отсутствие – не пробел. Сам кадр
    # со слотом БУМАЖКА в frames допустим, проверяются только места, откуда
    # просьба доходит до хозяйства.
    asks = json.dumps(
        {"gaps": d.get("gaps", []), "not_checked": d.get("not_checked", []), "followup_question": q},
        ensure_ascii=False,
    )
    if PAPER_SHEET_REQUEST.search(asks):
        bad.append("просьба прислать листок/БУМАЖКУ: этот кадр у хозяйства не запрашивается "
                   "(gaps, not_checked или followup_question)")

    if re.search(r"достоверност\w*\s*[:–-]?\s*\d|\d{2}\s*/\s*100", blob):
        bad.append("первый проход посчитал достоверность сам")

    bad.extend(_check_polarity(d))

    return bad


if __name__ == "__main__":
    src = sys.argv[1] if len(sys.argv) > 1 else "../fixtures/extraction_nut_saratov.json"
    try:
        problems = check(src)
    except ArtifactContractError as exc:
        print(f"FAIL  structural contract: {exc}")
        sys.exit(1)
    if problems:
        print("\n".join("FAIL  " + p for p in problems))
        sys.exit(1)
    print(f"OK · {src}")
