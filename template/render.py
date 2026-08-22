#!/usr/bin/env python3
"""Сборка заключения: case.json + шаблон -> PDF.

    python render.py case.json out.pdf

Лимит страниц мягкий: цель 3, потолок 5.
"""
import json
import sys
from pathlib import Path

from jinja2 import Environment, FileSystemLoader
from weasyprint import HTML

HERE = Path(__file__).parent
TARGET_PAGES = 3   # к чему стремимся
MAX_PAGES = 5      # за что не выходим


def render(case_path: str, out_pdf: str) -> int:
    data = json.loads(Path(case_path).read_text(encoding="utf-8"))

    # None не должен утекать в вёрстку как строка "None" – пустая строка вместо него,
    # единым местом для всего шаблона
    env = Environment(loader=FileSystemLoader(HERE), autoescape=True,
                       finalize=lambda v: "" if v is None else v)
    html = env.get_template("zakluchenie.html.j2").render(**data)
    Path(out_pdf).with_suffix(".html").write_text(html, encoding="utf-8")

    doc = HTML(string=html, base_url=str(HERE)).render()
    pages = len(doc.pages)
    doc.write_pdf(out_pdf)

    if pages > MAX_PAGES:
        print(f"! ПЕРЕЛИВ: {pages} стр., потолок {MAX_PAGES}. Резать содержимое.")
    elif pages > TARGET_PAGES:
        print(f"~ {pages} стр. Норма, но цель {TARGET_PAGES}. Проверить, всё ли нужно.")
    else:
        print(f"OK: {pages} стр. -> {out_pdf}")
    return pages


if __name__ == "__main__":
    src = sys.argv[1] if len(sys.argv) > 1 else "case_sample.json"
    dst = sys.argv[2] if len(sys.argv) > 2 else "zakluchenie.pdf"
    sys.exit(0 if render(src, dst) <= MAX_PAGES else 1)
