#!/usr/bin/env python3
"""Проверка выхода промпта SCREENING_1.0.md (TASK_screening.md, задача 3).

    python CHECK_SCREENING.py screening.json
"""
import re
import sys
from pathlib import Path

# Списки продублированы из extraction/CHECK_EXTRACTION.py и reasoning/CHECK_REASONING.py,
# а не импортированы – тот же принцип, что уже применён в CHECK_EN.py и
# CHECK_REASONING.py: явное дублирование заметно при рассинхронизации словарей,
# тихий импорт – нет, а эти файлы проверяют разные проходы независимо.
BANNED_TAXA = ["helicoverpa", "spodoptera", "mamestra", "heliothis", "mythimna",
               "leucania", "armigera", "exigua", "brassicae", "совка", "медведиц",
               "кокцинеллид", "трихограмм", "фузариоз", "альтернариоз", "пероноспороз"]
BANNED_HEDGE = ["вероятно", "скорее всего", "предположительно", "возможно, это", "%"]
BANNED_AI = ["хлорантранилипрол", "индоксакарб", "эмамектин", "пиретроид",
             "bacillus", "метоксифенозид", "имидаклоприд", "тебуконазол"]

# Четырнадцать признаков достоверности – те же ключи SCORE.WEIGHTS/evidence_flags,
# что и в CHECK_EXTRACTION.FLAGS и CHECK_REASONING.SCORE_FLAG_NAMES: один список
# закрывает и полноту evidence_flags (задача 3, п.6), и утечку имени ключа
# в текст (задача 3, п.8) – это буквально одно и то же множество строк.
FLAGS = {"photos_present", "angles_count", "closeup_of_affected_organ",
         "overview_for_distribution", "comment_present", "crop_identified",
         "phase_identified", "geo_present", "farm_field_identified",
         "survey_date_known", "counts_provided", "field_history_provided",
         "underside_examined", "lab_confirmation"}

# Класс C – та же логика, что в reasoning/CHECK_REASONING.py: не само слово
# (упомянуть параметр текстом легально), а число с единицей измерения рядом.
CLASS_C_KEYWORDS = [
    "масличност", "кислотное число", "влажност", "лузжистост", "белок", "белка",
    "клейковин", "число падения", "натура", "крахмал", "переваримост",
    "сухое вещество", "мелассообразовател", "дигести", "сахаристост",
    "засорённост парти", "повреждённост зерна", "глюкозинолат",
]
CLASS_C_UNIT = re.compile(r"\d[\d.,]*\s*(%|ц/га|т/га|кг/га|кг/т|г/л|мг/кг|сек\b|грамм\w*|\bг\b)")
CLASS_C_WINDOW = 40

# Схема скрининга закрытая (TASK_screening.md, задача 2, "чего в нём нет" –
# версий, вероятностей, справочника, слотов-протокола, counts, разделов
# документа): если модель добавила поле сверх списка, это структурный сигнал,
# что она нарисовала что-то за пределами жанра скрининга, даже раньше, чем
# текстовые проверки успеют это заметить.
ALLOWED_KEYS = {"schema", "observed", "identified", "cannot_determine",
                 "next_frames", "evidence_flags"}


def check(screening: dict) -> list[str]:
    bad: list[str] = []

    extra = set(screening.keys()) - ALLOWED_KEYS
    if extra:
        bad.append(f"поля вне схемы скрининга: {sorted(extra)}")

    identified = screening.get("identified", {})
    human_text = " ".join([
        " ".join(screening.get("observed", [])),
        str((identified.get("crop") or {}).get("value") or ""),
        str((identified.get("phase") or {}).get("value") or ""),
        " ".join(f"{c.get('what', '')} {c.get('why', '')}"
                  for c in screening.get("cannot_determine", [])),
        " ".join(f"{f.get('slot', '')} {f.get('answers', '')}"
                  for f in screening.get("next_frames", [])),
    ]).lower()

    for group, words in (("видовое название", BANNED_TAXA),
                          ("хедж/вероятность", BANNED_HEDGE),
                          ("действующее вещество", BANNED_AI)):
        for w in words:
            if w in human_text:
                bad.append(f"{group}: «{w}»")

    for flag in FLAGS:
        if flag in human_text:
            bad.append(f"имя ключа схемы в человекочитаемом поле: «{flag}»")

    nf = screening.get("next_frames", [])
    if not 1 <= len(nf) <= 4:
        bad.append(f"next_frames: {len(nf)} записей, нужно от 1 до 4")
    for i, f in enumerate(nf):
        if not (f.get("answers") or "").strip():
            bad.append(f"next_frames[{i}]: нет answers")

    cd = screening.get("cannot_determine", [])
    for i, c in enumerate(cd):
        why = (c.get("why") or "").strip()
        if not why:
            bad.append(f"cannot_determine[{i}]: нет причины")
        elif "недостаточно данных" in why.lower() or "мало данных" in why.lower():
            bad.append(f"cannot_determine[{i}]: «{why}» – отписка без уточнения, чего именно")

    missing_flags = FLAGS - set(screening.get("evidence_flags", {}))
    if missing_flags:
        bad.append(f"нет признаков достоверности: {sorted(missing_flags)}")

    for kw in CLASS_C_KEYWORDS:
        for m in re.finditer(re.escape(kw), human_text):
            lo, hi = max(0, m.start() - CLASS_C_WINDOW), m.end() + CLASS_C_WINDOW
            if CLASS_C_UNIT.search(human_text[lo:hi]):
                bad.append(f"класс C числом: «{kw}» рядом с числом и единицей измерения")
                break

    return bad


if __name__ == "__main__":
    import json

    src = sys.argv[1] if len(sys.argv) > 1 else "../fixtures/screening_sample.json"
    d = json.loads(Path(src).read_text(encoding="utf-8"))
    problems = check(d)
    if problems:
        print("\n".join("FAIL  " + p for p in problems))
        sys.exit(1)
    print(f"OK · {src}")
