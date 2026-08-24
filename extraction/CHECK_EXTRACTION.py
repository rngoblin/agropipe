#!/usr/bin/env python3
"""Проверка выхода первого прохода. Запускается на каждом кейсе.

    python check_extraction.py extraction.json
"""
import json
import re
import sys
from pathlib import Path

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


def check(path: str) -> list[str]:
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    blob = json.dumps(d, ensure_ascii=False).lower()
    bad: list[str] = []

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

    ids = {o["id"] for o in d.get("observations", [])}
    for t in d.get("raw_tensions", []):
        for k in ("a", "b"):
            if t[k] not in ids:
                bad.append(f"raw_tensions ссылается на несуществующее {t[k]}")
    for f in d.get("frames", []):
        if f.get("slot") not in SLOTS:
            bad.append(f"кадр {f.get('file')}: слот вне словаря: {f.get('slot')}")
        for c in f.get("contains", []):
            if c not in ids:
                bad.append(f"кадр {f.get('file')} ссылается на несуществующее {c}")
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
    has_razlom = any(f.get("slot") == "РАЗЛОМ" for f in d.get("frames", []))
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

    ht = d.get("field_context", {}).get("harvest_target", {}).get("value")
    if ht not in HARVEST_TARGETS:
        bad.append(f"harvest_target вне словаря: {ht}")

    missing = FLAGS - set(d.get("evidence_flags", {}))
    if missing:
        bad.append(f"нет признаков достоверности: {sorted(missing)}")

    timing = d.get("timing", {})
    for key in ("date_survey", "date_intake"):
        v = timing.get(key, {}).get("value")
        if v and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
            bad.append(f"{key}: формат должен быть YYYY-MM-DD (ISO), получено «{v}»")

    ca = {x["what"].lower() for x in d.get("checked_absent", [])}
    nc = {x["what"].lower() for x in d.get("not_checked", [])}
    if ca & nc:
        bad.append(f"признак и осмотрен, и не осмотрен: {sorted(ca & nc)}")

    q = d.get("followup_question") or ""
    if q.count("?") > 1 or len(q) > 160:
        bad.append("followup_question длиннее одной фразы")

    if re.search(r"достоверност\w*\s*[:–-]?\s*\d|\d{2}\s*/\s*100", blob):
        bad.append("первый проход посчитал достоверность сам")

    return bad


if __name__ == "__main__":
    src = sys.argv[1] if len(sys.argv) > 1 else "../fixtures/extraction_nut_saratov.json"
    problems = check(src)
    if problems:
        print("\n".join("FAIL  " + p for p in problems))
        sys.exit(1)
    print(f"OK · {src}")
