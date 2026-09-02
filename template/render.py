#!/usr/bin/env python3
"""Сборка заключения: case.json + два шаблона -> два PDF.

    python render.py case.json [output_dir]

Собирает пару файлов рядом (по умолчанию – в папке case.json):
полное заключение `<культура>_<регион>_<дата>_zakluchenie.pdf` и лист решения
`<...>_list.pdf` на одну страницу. Второго прохода модели для листа нет –
тот же case.json, другая вёрстка (template/list.html.j2). Лист не выпускается
без полного, поэтому render.py всегда делает оба за один вызов.

Лимит страниц мягкий: цель 3, ориентир 5. Пять страниц – не потолок, а порог,
после которого включается детерминированное усечение вёрстки (см. ниже).
Если содержание не помещается даже после всех шагов усечения, документ выходит
длиннее – наблюдение, версия или противоречие не удаляются ради объёма.

Усечение решает render.py, а не второй проход: reasoning.json ничего не знает
о страницах и пишет столько, сколько требует материал.

Порядок усечения, строго в этом порядке, каждый шаг – только если предыдущие
не хватило:
  1. убрать раздел «Расчёт достоверности» (справочный, число уже есть в шапке)
  2. убрать раздел «Проверки по справочникам»
  3. сжать фотополосу по высоте (число кадров не трогается)
  4. свернуть аргументацию версий до одной строки на версию
  5. уменьшить базовый кегль шагом 0,2pt, не ниже 9,0pt

Не режется ничем и никогда: полоса ИТОГ, применимость, все объекты, все версии
с вероятностями, противоречия, «чего делать не следует», раздел для клиента,
подвал с атрибуцией и оговоркой.
"""
import copy
import json
import re
import sys
from pathlib import Path

from jinja2 import Environment, FileSystemLoader
from weasyprint import HTML

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from i18n.loader import load_lang  # noqa: E402

HERE = Path(__file__).parent
TARGET_PAGES = 3    # к чему стремимся
SOFT_CEIL = 5        # ориентир: после него включается усечение
BASE_FONT_PT = 9.6
MIN_FONT_PT = 9.0
FONT_STEP = 0.2
COMPACT_PHOTO_MM = 12


def _one_line(text: str) -> str:
    if not text:
        return text
    return re.split(r"(?<=[.!?])\s+", text.strip(), maxsplit=1)[0]


def _collapsed_objects(objects: list) -> list:
    objects = copy.deepcopy(objects)
    for o in objects:
        for v in o.get("versions", []):
            v["text"] = _one_line(v.get("text", ""))
    return objects


def render(case_path: str, out_pdf: str, lang: str = "ru") -> int:
    base_data = json.loads(Path(case_path).read_text(encoding="utf-8"))
    t = load_lang(lang)

    # Общее правило (AUDIT3_adversarial.md, п.8.2): ни одно значение не выводится
    # сырым. None не должен утекать в вёрстку ни строкой "None" (test_02, реальный
    # случай – дата съёмки неизвестна, в шапке печаталось буквально "None"), ни
    # немой пустотой – короткое тире, явно видимое отсутствие, единым местом для
    # всего шаблона. Там, где отсутствие уже объяснено текстом (appl_note_*,
    # farm.missing и т.п.), до finalize дело не доходит вовсе – эта заглушка
    # только для мест, которые сами по себе не формулируют отсутствие.
    env = Environment(loader=FileSystemLoader(HERE), autoescape=True,
                       finalize=lambda v: "–" if v is None else v)
    template = env.get_template("zakluchenie.html.j2")

    def attempt(overrides: dict):
        data = {**base_data, "t": t, **overrides}
        html = template.render(**data)
        doc = HTML(string=html, base_url=str(HERE)).render()
        return html, doc

    overrides: dict = {}
    steps: list[str] = []
    # AUDIT3, п.8.6: усечение убирало разделы 17/18 целиком, номер следующего
    # раздела прыгал (10 -> 14) без единого слова читателю – скептик решает,
    # что часть документа потерялась, а не что она осознанно опущена ради
    # объёма. Только confidence_table/consistency реально снимают целый
    # пронумерованный раздел – сжатие фотополосы, свёртка версий и кегль
    # меняют вёрстку внутри разделов, номера не трогают, в эту заметку не идут.
    omitted_sections: list[str] = []
    html, doc = attempt(overrides)
    pages = len(doc.pages)

    if pages > SOFT_CEIL:
        overrides["confidence_table"] = []
        html, doc = attempt(overrides)
        pages = len(doc.pages)
        steps.append("убран расчёт достоверности")
        omitted_sections.append(t["sec_confidence_table"])

    if pages > SOFT_CEIL:
        overrides["consistency"] = []
        html, doc = attempt(overrides)
        pages = len(doc.pages)
        steps.append("убраны проверки по справочникам")
        omitted_sections.append(t["sec_consistency"])

    if pages > SOFT_CEIL:
        overrides["photo_h_mm"] = COMPACT_PHOTO_MM
        html, doc = attempt(overrides)
        pages = len(doc.pages)
        steps.append("сжата фотополоса")

    if pages > SOFT_CEIL:
        overrides["objects"] = _collapsed_objects(base_data.get("objects", []))
        html, doc = attempt(overrides)
        pages = len(doc.pages)
        steps.append("аргументация версий свёрнута до одной строки")

    font = BASE_FONT_PT
    while pages > SOFT_CEIL and font > MIN_FONT_PT:
        font = round(font - FONT_STEP, 1)
        overrides["base_font_pt"] = font
        html, doc = attempt(overrides)
        pages = len(doc.pages)
    if font < BASE_FONT_PT:
        steps.append(f"кегль уменьшен до {font}pt")

    if omitted_sections:
        overrides["omitted_sections"] = omitted_sections
        html, doc = attempt(overrides)
        pages = len(doc.pages)

    Path(out_pdf).with_suffix(".html").write_text(html, encoding="utf-8")
    doc.write_pdf(out_pdf)

    if pages > SOFT_CEIL:
        print(f"{pages} стр., усечение исчерпано, содержание сохранено")
    elif steps:
        print(f"OK: {pages} стр. (потребовалось усечение: {'; '.join(steps)}) -> {out_pdf}")
    elif pages > TARGET_PAGES:
        print(f"~ {pages} стр. Норма, но цель {TARGET_PAGES}. Проверить, всё ли нужно.")
    else:
        print(f"OK: {pages} стр. -> {out_pdf}")
    return pages


# ---------------------------------------------------------------- лист решения

LIST_BASE_FONT_PT = 9.2
LIST_MIN_FONT_PT = 7.6   # ниже уже нечитаемо на телефоне – не занижать в обход правила


def _lookup(rows: list, param: str, key: str = "value"):
    for r in rows:
        if r.get("param") == param:
            return r.get(key)
    return None


def _object_summary(objects: list) -> list:
    """Ведущая версия на объект + пометка «не установлен» – та же логика,
    что и в CHECK_REASONING.py (ведущая < 50, либо разрыв V1/V2 < 15 п.п.)."""
    out = []
    for o in objects:
        vs = o.get("versions", [])
        if not vs:
            out.append({"label": o.get("label", ""), "name": "-", "p": 0,
                        "established": False, "src": None})
            continue
        lead = vs[0]
        gap = lead["p"] - vs[1]["p"] if len(vs) > 1 else 100
        established = lead["p"] >= 50 and gap >= 15
        out.append({"label": o.get("label", ""), "name": lead.get("name", ""),
                    "p": lead.get("p", 0), "established": established,
                    "src": lead.get("src")})
    return out


def _slug(text) -> str:
    if not text:
        return "x"
    text = re.split(r"[,(;]", str(text))[0].strip()
    text = re.sub(r"\s+", "_", text)
    text = re.sub(r"[^\w-]", "", text, flags=re.UNICODE)
    return text.lower() or "x"


def case_slug(data: dict) -> str:
    """<культура>_<регион>_<дата> для имён файлов на выдачу. crop[].param
    переводится задачей 3 (i18n/TRANSLATE_2.0.md) – в английском кейсе
    строка называется "Crop"/"Region", а не "Культура"/"Регион", пробуем
    оба варианта, лишь бы не потерять слаг молча."""
    crop_rows = data.get("crop", [])
    culture = _lookup(crop_rows, "Культура") or _lookup(crop_rows, "Crop")
    region = _lookup(crop_rows, "Регион") or _lookup(crop_rows, "Region")
    date = (data.get("meta", {}).get("generated_at") or "").replace(".", "-") or "x"
    return f"{_slug(culture)}_{_slug(region)}_{date}"


def render_list(case_path: str, out_pdf: str, full_pages: int, lang: str = "ru") -> int:
    base_data = json.loads(Path(case_path).read_text(encoding="utf-8"))
    t = load_lang(lang)

    env = Environment(loader=FileSystemLoader(HERE), autoescape=True,
                       finalize=lambda v: "–" if v is None else v)
    template = env.get_template("list.html.j2")

    crop_rows = base_data.get("crop", [])
    farm_rows = base_data.get("farm", {}).get("rows", [])
    context = {
        **base_data,
        "t": t,
        "line": {
            "farm": _lookup(farm_rows, "Хозяйство") or _lookup(farm_rows, "Farm") or t["farm_not_stated"],
            "field": _lookup(farm_rows, "Поле") or _lookup(farm_rows, "Field"),
            "crop": _lookup(crop_rows, "Культура") or _lookup(crop_rows, "Crop") or t["crop_not_identified"],
            "phase": _lookup(crop_rows, "Фаза") or _lookup(crop_rows, "Growth stage"),
        },
        "objects_summary": _object_summary(base_data.get("objects", [])),
        # action_main – полное предложение verdict.action; survey_items – голые
        # именные группы из survey[].what (дословно, без пересказа – то же, что
        # в полном заключении). Раньше шли одним <ul>, и предложение обрывалось
        # на именные группы без глагола (AUDIT3, п.8.5) – разделены, у списка
        # survey_items своя связывающая фраза t.survey_items_intro в шаблоне.
        "action_main": base_data.get("verdict", {}).get("action", ""),
        "survey_items": [s.get("what", "") for s in base_data.get("survey", []) if s.get("what")][:4],
        "donts_top": base_data.get("donts", [])[:3],
        "gaps_top": base_data.get("gaps", {}).get("items", [])[:3],
        "photos_top": base_data.get("photos", [])[:6],
        "full_pages": full_pages,
    }

    def attempt(font_pt: float):
        html = template.render(**{**context, "base_font_pt": font_pt})
        doc = HTML(string=html, base_url=str(HERE)).render()
        return html, doc

    font = LIST_BASE_FONT_PT
    html, doc = attempt(font)
    pages = len(doc.pages)
    while pages > 1 and font > LIST_MIN_FONT_PT:
        font = round(font - FONT_STEP, 1)
        html, doc = attempt(font)
        pages = len(doc.pages)

    Path(out_pdf).with_suffix(".html").write_text(html, encoding="utf-8")
    doc.write_pdf(out_pdf)

    if pages > 1:
        print(f"! лист решения {pages} стр. даже при кегле {font}pt – сокращать формулировки "
              f"в reasoning.json, растягивать лист на вторую страницу нельзя")
    else:
        note = f" (кегль {font}pt)" if font < LIST_BASE_FONT_PT else ""
        print(f"OK: 1 стр.{note} -> {out_pdf}")
    return pages


# ---------------------------------------------------------------- скрининг

SCREENING_BASE_FONT_PT = 9.8
SCREENING_MIN_FONT_PT = 8.0


def render_screening(data: dict, out_pdf: str, lang: str = "ru") -> int:
    """data – результат screening.build_screening.build(), не путь к файлу:
    в отличие от render()/render_list(), скрининг не хранит промежуточный
    case.json обязательным контрактом – build_screening.py его пишет для
    отладки, но render_screening() принимает уже готовый словарь."""
    t = load_lang(lang)
    env = Environment(loader=FileSystemLoader(HERE), autoescape=True,
                       finalize=lambda v: "–" if v is None else v)
    template = env.get_template("screening.html.j2")

    def attempt(font_pt: float):
        html = template.render(**{**data, "t": t, "base_font_pt": font_pt})
        doc = HTML(string=html, base_url=str(HERE)).render()
        return html, doc

    font = SCREENING_BASE_FONT_PT
    html, doc = attempt(font)
    pages = len(doc.pages)
    while pages > 1 and font > SCREENING_MIN_FONT_PT:
        font = round(font - FONT_STEP, 1)
        html, doc = attempt(font)
        pages = len(doc.pages)

    Path(out_pdf).with_suffix(".html").write_text(html, encoding="utf-8")
    doc.write_pdf(out_pdf)

    if pages > 1:
        print(f"! скрининг {pages} стр. даже при кегле {font}pt – сокращать "
              f"формулировки, скрининг на вторую страницу не растягивается")
    else:
        note = f" (кегль {font}pt)" if font < SCREENING_BASE_FONT_PT else ""
        print(f"OK: 1 стр.{note} -> {out_pdf}")
    return pages


if __name__ == "__main__":
    src = sys.argv[1] if len(sys.argv) > 1 else "case_sample.json"
    out_dir = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(src).parent

    out_dir.mkdir(parents=True, exist_ok=True)
    case_data = json.loads(Path(src).read_text(encoding="utf-8"))
    slug = case_slug(case_data)
    zakl_pdf = out_dir / f"{slug}_zakluchenie.pdf"
    list_pdf = out_dir / f"{slug}_list.pdf"

    full_pages = render(src, str(zakl_pdf))
    list_pages = render_list(src, str(list_pdf), full_pages)
    # у полного заключения потолок мягкий (см. render выше), у листа – жёсткий:
    # перелив листа даже при минимальном кегле означает, что формулировки не
    # сократили, и это должно останавливать пайплайн, а не проходить молча
    sys.exit(0 if list_pages <= 1 else 1)
