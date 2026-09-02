#!/usr/bin/env python3
"""Проверка английской версии. TASK_english_version.md, задача 6.

    python CHECK_EN.py reasoning_en.json reasoning.json [zakluchenie_en.html]

Восемь правил. Первые пять сравнивают reasoning_en.json с исходным
reasoning.json (структура, числа, вероятности); правила 1 и 7 нужен
готовый HTML (кириллица и оговорка о юрисдикции – это то, что реально
попадёт читателю, а не только в JSON); правило 6 и 8 проверяются
и в JSON, и в HTML, если он передан.
"""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from i18n.units import UNIT_TABLE, _fmt  # noqa: E402

HERE = Path(__file__).resolve().parent

# задача 5: единственная разрешённая кириллица – оригинал наименования
# исполнителя в скобках, дословно из i18n/en.yaml executor_name
ALLOWED_CYRILLIC = "ООО «ЕвроАгроКемикалс»"

CYRILLIC = re.compile(r"[а-яА-ЯёЁ]+")

# те же параметры, что CLASS_C_KEYWORDS в reasoning/CHECK_REASONING.py,
# на английских названиях – список специально не импортирован оттуда:
# импорт означал бы держать перевод синхронным с чужим файлом молча,
# лучше явно продублировать и заметить расхождение при следующей сверке
CLASS_C_KEYWORDS_EN = [
    "oil content", "acid value", "moisture", "hull content", "protein",
    "gluten", "falling number", "test weight", "starch", "digestibility",
    "dry matter", "melassigenic", "sugar content", "lot impurity",
    "grain damage", "glucosinolate", "foreign matter content",
]
CLASS_C_UNIT_EN = re.compile(r"\d[\d.]*\s*(%|t/ha|kg/ha|kg/t|g/l|mg/kg|sec\b|g\b)")
CLASS_C_WINDOW = 40

JURISDICTION_PHRASE = "RUSSIAN STATE CATALOGUE OF PESTICIDES"
VERIFY_FLAG = "SUBJECT TO VERIFICATION"

# структурные списки, которые должны совпасть по длине между ru и en
# (TASK §6, правило 4: "число разделов, объектов, версий в ряду, пунктов
# списков – одинаковое")
LIST_FIELDS = ["objects", "conflicts", "donts", "client_note", "quality_protocol", "survey", "protection"]


def check_no_cyrillic(html: str) -> list[str]:
    bad = []
    scrubbed = html.replace(ALLOWED_CYRILLIC, "")
    m = CYRILLIC.search(scrubbed)
    if m:
        start = max(0, m.start() - 20)
        bad.append(f"кириллица в английском выводе вне разрешённого исключения: "
                   f"...{scrubbed[start:m.end() + 20]}...")
    return bad


def check_structure(en: dict, ru: dict) -> list[str]:
    bad = []
    for key in LIST_FIELDS:
        len_en, len_ru = len(en.get(key) or []), len(ru.get(key) or [])
        if len_en != len_ru:
            bad.append(f"{key}: {len_en} элементов в en против {len_ru} в ru")
    for i, (o_en, o_ru) in enumerate(zip(en.get("objects", []), ru.get("objects", []))):
        v_en, v_ru = len(o_en.get("versions", [])), len(o_ru.get("versions", []))
        if v_en != v_ru:
            bad.append(f"objects[{i}].versions: {v_en} в en против {v_ru} в ru")
    en_items = (en.get("gaps") or {}).get("items") or []
    ru_items = (ru.get("gaps") or {}).get("items") or []
    if len(en_items) != len(ru_items):
        bad.append(f"gaps.items: {len(en_items)} в en против {len(ru_items)} в ru")
    return bad


def check_probabilities(en: dict, ru: dict) -> list[str]:
    bad = []
    for i, (o_en, o_ru) in enumerate(zip(en.get("objects", []), ru.get("objects", []))):
        for j, (v_en, v_ru) in enumerate(zip(o_en.get("versions", []), o_ru.get("versions", []))):
            if v_en.get("p") != v_ru.get("p"):
                bad.append(f"objects[{i}].versions[{j}].p: {v_en.get('p')} в en, "
                           f"{v_ru.get('p')} в ru – вероятность не пересчитывается")
    return bad


def check_numbers(ru_text: str, en_text: str) -> list[str]:
    """Правило 2: каждое число+единица из RU встречается в EN после
    пересчёта i18n.units.convert_units. Не позиционная сверка (в переводе
    порядок слов и предложений меняется) – просто "пересчитанное значение
    где-то в EN-тексте есть", что и требует правило дословно."""
    from i18n.units import _UNIT_PATTERN, _convert_one
    bad = []
    seen = set()
    for m in _UNIT_PATTERN.finditer(ru_text):
        unit_en, mult = UNIT_TABLE[m.group("unit")]
        expected = _convert_one(m.group("num"), mult)
        if m.group("num2"):
            expected += f"–{_convert_one(m.group('num2'), mult)}"
        key = (expected, unit_en)
        if key in seen:
            continue
        seen.add(key)
        pattern = re.escape(expected) + r"\s*" + re.escape(unit_en)
        if not re.search(pattern, en_text):
            bad.append(f"число не найдено в EN после пересчёта: ожидалось "
                       f"«{expected} {unit_en}» (источник: «{m.group(0)}»)")
    return bad


def check_decimal_dot(text: str) -> list[str]:
    if re.search(r"\d,\d", text):
        m = re.search(r".{0,15}\d,\d.{0,15}", text)
        return [f"запятая внутри числа в английском тексте: ...{m.group(0)}..."]
    return []


def check_class_c(text: str) -> list[str]:
    bad = []
    low = text.lower()
    for kw in CLASS_C_KEYWORDS_EN:
        for m in re.finditer(re.escape(kw), low):
            lo, hi = max(0, m.start() - CLASS_C_WINDOW), m.end() + CLASS_C_WINDOW
            if CLASS_C_UNIT_EN.search(low[lo:hi]):
                bad.append(f"класс C числом (en): «{kw}» рядом с числом и единицей измерения")
                break
    return bad


def check_jurisdiction(text: str) -> list[str]:
    # регистронезависимо: глоссарий (i18n/glossary.yaml, «регистрацию на
    # культуре проверить») даёт эту фразу обычным регистром предложения
    # внутри связного текста protection[].limit, а не только как метку
    # ВСЕМИ ЗАГЛАВНЫМИ (та форма – отдельная, «требует сверки».full,
    # для флага-ярлыка). Обе формы закрывают требование, проверка не должна
    # предпочитать одну из них.
    if VERIFY_FLAG in text and JURISDICTION_PHRASE.lower() not in text.lower():
        return ["SUBJECT TO VERIFICATION встречается, но полная оговорка "
               f"«{JURISDICTION_PHRASE}» ни разу не привязана к ней"]
    return []


def check_glossary(text: str, glossary: dict) -> list[str]:
    """Практическая, не исчерпывающая проверка: для терминов с явным
    предупреждением о неверном переводе (note про "НЕ <слово>") – это
    неверное слово не встречается в тексте вовсе."""
    bad = []
    terms = glossary.get("терминология", {})
    for key, entry in terms.items():
        note = (entry.get("note") or "")
        m = re.search(r"НЕ (\w[\w-]*)", note)
        if m:
            wrong = m.group(1)
            if re.search(r"\b" + re.escape(wrong) + r"\b", text, re.IGNORECASE):
                bad.append(f"глоссарий «{key}»: запрещённое слово «{wrong}» встретилось в тексте "
                           f"(note: {note[:80]}...)")
    return bad


_STYLE_BLOCK = re.compile(r"<style\b[^>]*>.*?</style>", re.DOTALL | re.IGNORECASE)


def _strip_style(html: str) -> str:
    """CSS – кегль, комментарии разработчика, function(6,1fr) с запятой как
    разделителем аргументов, не десятичным. Всё это не читатель документа,
    проверки класса C / кириллицы / запятой должны видеть только тело."""
    return _STYLE_BLOCK.sub("", html)


def check(reasoning_en: dict, reasoning_ru: dict, html_en: str | None = None,
          glossary: dict | None = None) -> list[str]:
    bad: list[str] = []
    bad += check_structure(reasoning_en, reasoning_ru)
    bad += check_probabilities(reasoning_en, reasoning_ru)

    blob_en = json.dumps(reasoning_en, ensure_ascii=False)
    blob_ru = json.dumps(reasoning_ru, ensure_ascii=False)
    bad += check_numbers(blob_ru, blob_en)
    bad += check_decimal_dot(blob_en)
    bad += check_class_c(blob_en)
    if glossary:
        bad += check_glossary(blob_en, glossary)

    if html_en:
        body = _strip_style(html_en)
        bad += check_no_cyrillic(body)
        bad += check_decimal_dot(body)
        bad += check_class_c(body)
        bad += check_jurisdiction(body)
        if glossary:
            bad += check_glossary(body, glossary)

    return bad


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit("python CHECK_EN.py reasoning_en.json reasoning.json [zakluchenie_en.html]")
    en_ = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    ru_ = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
    html_ = Path(sys.argv[3]).read_text(encoding="utf-8") if len(sys.argv) > 3 else None
    glossary_path = HERE / "glossary.yaml"
    glossary_ = None
    if glossary_path.is_file():
        import yaml
        glossary_ = yaml.safe_load(glossary_path.read_text(encoding="utf-8"))

    problems = check(en_, ru_, html_, glossary_)
    if problems:
        print("\n".join("FAIL  " + p for p in problems))
        sys.exit(1)
    print("OK")
