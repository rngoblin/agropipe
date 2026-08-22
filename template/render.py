#!/usr/bin/env python3
"""Сборка заключения: case.json + шаблон -> PDF.

    python render.py case.json out.pdf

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


def render(case_path: str, out_pdf: str) -> int:
    base_data = json.loads(Path(case_path).read_text(encoding="utf-8"))

    # None не должен утекать в вёрстку как строка "None" – пустая строка вместо него,
    # единым местом для всего шаблона
    env = Environment(loader=FileSystemLoader(HERE), autoescape=True,
                       finalize=lambda v: "" if v is None else v)
    template = env.get_template("zakluchenie.html.j2")

    def attempt(overrides: dict):
        data = {**base_data, **overrides}
        html = template.render(**data)
        doc = HTML(string=html, base_url=str(HERE)).render()
        return html, doc

    overrides: dict = {}
    steps: list[str] = []
    html, doc = attempt(overrides)
    pages = len(doc.pages)

    if pages > SOFT_CEIL:
        overrides["confidence_table"] = []
        html, doc = attempt(overrides)
        pages = len(doc.pages)
        steps.append("убран расчёт достоверности")

    if pages > SOFT_CEIL:
        overrides["consistency"] = []
        html, doc = attempt(overrides)
        pages = len(doc.pages)
        steps.append("убраны проверки по справочникам")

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


if __name__ == "__main__":
    src = sys.argv[1] if len(sys.argv) > 1 else "case_sample.json"
    dst = sys.argv[2] if len(sys.argv) > 2 else "zakluchenie.pdf"
    render(src, dst)
    sys.exit(0)
