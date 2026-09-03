#!/usr/bin/env python3
"""Автономный рендер песочницы visual-v2. Каждая фикстура в fixtures/*.json
-> два PDF, без сети, без обращения к LLM, без зависимости от основного
пайплайна кроме чтения на месте (i18n/loader.py читается напрямую, как
read-only библиотека).

    .venv/bin/python experiments/visual-v2/render.py

Кладёт out/<id>_v1.pdf (прод-шаблон template/zakluchenie.html.j2, без
каскада усечения render.py — см. RECON.md п.2, почему) и out/<id>_v2.pdf
(zakluchenie_v2.html.j2 из этой же папки) для каждого <id>.json из
fixtures/ (BRIEF_visual_v3.md §3: проверка вёрстки не на одном кейсе).
"""
import json
import sys
from pathlib import Path

from jinja2 import Environment, FileSystemLoader
from weasyprint import HTML

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.parent
PROD_TEMPLATE_DIR = REPO_ROOT / "template"

sys.path.insert(0, str(REPO_ROOT))
from i18n.loader import load_lang  # noqa: E402


def _with_constant_executor(data: dict, t: dict, label: str) -> dict:
    """TASK_v3_1_close_executor_deploy.md, блок B1 – та же логика, что в
    template/render.py: исполнитель – t["executor_name"], не meta.executor
    фикстуры (снимок на момент копирования, может отставать от текущей
    константы). Не падает – предупреждает и продолжает с константой."""
    meta = data.get("meta", {})
    old = meta.get("executor")
    executor = t["executor_name"]
    if old and old != executor:
        print(f"! meta.executor фикстуры {label!r} = {old!r} расходится с "
              f"константой {executor!r} – используется константа")
    return {**data, "meta": {**meta, "executor": executor}}


def render_v1(data: dict, out_pdf: Path) -> int:
    """Старый (запасной) шаблон, без адаптивного усечения render.py
    (RECON.md п.2) – честный контент-паритет с v2, который усечению прода
    не подвергается вовсе (другая вёрстка, другой порог). TASK_v3_1_close_
    executor_deploy.md, блок D1: после переноса v2 на место
    zakluchenie.html.j2 старый шаблон живёт под zakluchenie_v1.html.j2 –
    это имя и грузим здесь, иначе "v1" в этой песочнице стал бы второй
    копией v2."""
    env = Environment(loader=FileSystemLoader(PROD_TEMPLATE_DIR), autoescape=True,
                       finalize=lambda v: "–" if v is None else v)
    template = env.get_template("zakluchenie_v1.html.j2")
    t = load_lang("ru")
    data = _with_constant_executor(data, t, out_pdf.stem)
    html = template.render(**data, t=t)
    (out_pdf.with_suffix(".html")).write_text(html, encoding="utf-8")
    doc = HTML(string=html, base_url=str(PROD_TEMPLATE_DIR)).render()
    doc.write_pdf(str(out_pdf))
    return len(doc.pages)


def render_v2(data: dict, out_pdf: Path, target: str = "print") -> int:
    env = Environment(loader=FileSystemLoader(HERE), autoescape=True,
                       finalize=lambda v: "–" if v is None else v)
    template = env.get_template("zakluchenie_v2.html.j2")
    t = load_lang("ru")
    data = _with_constant_executor(data, t, out_pdf.stem)
    html = template.render(**data, t=t, target=target)
    (out_pdf.with_suffix(".html")).write_text(html, encoding="utf-8")
    doc = HTML(string=html, base_url=str(HERE)).render()
    doc.write_pdf(str(out_pdf))
    return len(doc.pages)


if __name__ == "__main__":
    # BRIEF_visual_v3.md §3: по каждой фикстуре в fixtures/*.json, не одной
    # buguruslan_corn – имя PDF по стему файла (out/<id>_v1.pdf, _v2.pdf).
    out_dir = HERE / "out"
    out_dir.mkdir(exist_ok=True)
    v2_template_path = HERE / "zakluchenie_v2.html.j2"

    fixture_paths = sorted((HERE / "fixtures").glob("*.json"))
    for fixture_path in fixture_paths:
        stem = fixture_path.stem
        data = json.loads(fixture_path.read_text(encoding="utf-8"))

        pages_v1 = render_v1(data, out_dir / f"{stem}_v1.pdf")
        print(f"{stem} v1: {pages_v1} стр. -> {out_dir / f'{stem}_v1.pdf'}")

        if v2_template_path.is_file():
            pages_v2 = render_v2(data, out_dir / f"{stem}_v2.pdf")
            print(f"{stem} v2: {pages_v2} стр. -> {out_dir / f'{stem}_v2.pdf'}")
        else:
            print(f"{stem} v2: zakluchenie_v2.html.j2 ещё не создан, пропущено")
