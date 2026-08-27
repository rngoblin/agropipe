#!/usr/bin/env python3
"""Проверка английской версии скрининга (TASK_screening.md, задача 5).

    python CHECK_EN_SCREENING.py screening_en.json screening.json [screening_en.html]

Схема скрининга меньше и проще схемы заключения: нет версий, вероятностей,
справочника, схемы защиты. Поэтому из i18n/CHECK_EN.py повторно используются
только проверки, не завязанные на форму основного документа (кириллица,
числа+юниты, десятичная точка, класс C, глоссарий) – импортом, не дублем:
это одна и та же логика, а не разные списки слов, дублировать было бы
держать две копии одной проверки в синхроне вручную. check_structure,
check_probabilities и check_jurisdiction не применяются: в скрининге нет
ни versions[], ни protection[], сверять нечего.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from i18n.CHECK_EN import (  # noqa: E402
    check_no_cyrillic, check_numbers, check_decimal_dot, check_class_c,
    check_glossary, _strip_style,
)


def check(screening_en: dict, screening_ru: dict, html_en: str | None = None,
          glossary: dict | None = None) -> list[str]:
    bad: list[str] = []

    ru_text = " ".join([
        " ".join(screening_ru.get("observed", [])),
        " ".join(f"{c.get('what', '')} {c.get('why', '')}"
                  for c in screening_ru.get("cannot_determine", [])),
        " ".join(f.get("answers", "") for f in screening_ru.get("next_frames", [])),
    ])
    en_text = " ".join([
        " ".join(screening_en.get("observed", [])),
        " ".join(f"{c.get('what', '')} {c.get('why', '')}"
                  for c in screening_en.get("cannot_determine", [])),
        " ".join(f.get("answers", "") for f in screening_en.get("next_frames", [])),
    ])

    for key in ("observed", "cannot_determine", "next_frames"):
        len_en, len_ru = len(screening_en.get(key) or []), len(screening_ru.get(key) or [])
        if len_en != len_ru:
            bad.append(f"{key}: {len_en} элементов в en против {len_ru} в ru")

    bad += check_numbers(ru_text, en_text)
    bad += check_decimal_dot(en_text)
    bad += check_class_c(en_text)
    if glossary:
        bad += check_glossary(en_text, glossary)

    if html_en:
        bad += check_no_cyrillic(_strip_style(html_en))

    return bad


if __name__ == "__main__":
    import json

    en_path = sys.argv[1] if len(sys.argv) > 1 else "../fixtures/screening_sample_en.json"
    ru_path = sys.argv[2] if len(sys.argv) > 2 else "../fixtures/screening_sample.json"
    html_path = sys.argv[3] if len(sys.argv) > 3 else None

    en = json.loads(Path(en_path).read_text(encoding="utf-8"))
    ru = json.loads(Path(ru_path).read_text(encoding="utf-8"))
    html = Path(html_path).read_text(encoding="utf-8") if html_path else None

    glossary = None
    try:
        import yaml
        glossary = yaml.safe_load((Path(__file__).resolve().parent.parent / "i18n" / "glossary.yaml")
                                   .read_text(encoding="utf-8"))
    except Exception:
        pass

    problems = check(en, ru, html, glossary)
    if problems:
        print("\n".join("FAIL  " + p for p in problems))
        sys.exit(1)
    print("OK")
