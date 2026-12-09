#!/usr/bin/env python3
"""Проверка: полное заключение не выделяет основную версию, когда диагноз
не установлен (CLAUDE.md, правило 4; AUDIT.md, находка К1).

    .venv/bin/python template/CHECK_lead_version.py

Рендерит эталоны песочницы штатным template/render.py (canonical v2) во
временный каталог – реальные cases/ не читаются и не пишутся.

kurgan_sunflower, объект A: 35/25/20/20 – разрыв 10 п.п., ведущая ниже 50.
FAIL, если в PDF есть «Основная диагностическая версия», если нет
«основная версия не выделяется» (o.note), если карточка на первой странице
не говорит «Диагноз не установлен» или печатает процент ведущей версии, или
если первая версия неустановленного объекта выделена рамкой как ведущая.

buguruslan_corn: 60/15/15/10 remains an unconfirmed legacy hypothesis.
R09.1: probability separation does not establish a cause.
"""
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
FIXTURES = REPO_ROOT / "experiments" / "visual-v2" / "fixtures"

PRIMARY_LABEL = "основная диагностическая версия"
GAP_NOTE = "основная версия не выделяется"
NOT_ESTABLISHED = "диагноз не установлен"


def _load_template_render():
    # проверка про canonical v2 – откат на v1 через окружение сделал бы её пустой
    os.environ["TEMPLATE_VERSION"] = "v2"
    spec = importlib.util.spec_from_file_location("_template_render", HERE / "render.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _normalize(text: str) -> str:
    """Регистр и переносы строк не должны решать исход: заголовки карточек
    набраны капителью (text-transform), длинные фразы переносятся."""
    text = text.replace("\u00ad", "")
    text = re.sub(r"-\n\s*", "", text)
    return re.sub(r"\s+", " ", text).casefold()


def _render(template_render, tmp: Path, fixture: str) -> tuple[str, str]:
    case_dir = tmp / "cases" / fixture
    (case_dir / "photos").mkdir(parents=True)
    case_path = case_dir / "case.json"
    case_path.write_text((FIXTURES / f"{fixture}.json").read_text(encoding="utf-8"), encoding="utf-8")
    out_pdf = tmp / f"{fixture}.pdf"
    template_render.render(str(case_path), str(out_pdf))
    pdf_text = subprocess.run(["pdftotext", "-layout", str(out_pdf), "-"],
                              capture_output=True, text=True, check=True).stdout
    html = out_pdf.with_suffix(".html").read_text(encoding="utf-8")
    return _normalize(pdf_text), html


def _primary_card(html: str) -> str:
    match = re.search(r'class="summary-card primary">(.*?)</td>', html, re.S)
    return match.group(1) if match else ""


def check_not_established(template_render, tmp: Path) -> list[str]:
    bad: list[str] = []
    label = "kurgan_sunflower"
    text, html = _render(template_render, tmp, label)
    card = _primary_card(html)

    if PRIMARY_LABEL in text:
        bad.append(f"{label}: в PDF есть «Основная диагностическая версия», "
                   "хотя ведущая 35 % и разрыв 10 п.п.")
    if GAP_NOTE not in text:
        bad.append(f"{label}: в PDF нет «основная версия не выделяется» (o.note)")
    if not card:
        bad.append(f"{label}: в HTML не найдена карточка summary-card primary")
    else:
        if NOT_ESTABLISHED not in _normalize(re.sub(r"<[^>]+>", " ", card)):
            bad.append(f"{label}: карточка на первой странице не говорит «Диагноз не установлен»")
        if "lead-pct" in card:
            bad.append(f"{label}: карточка печатает процент ведущей версии")

    expected = 0  # No confirmation field exists in the diagnostic contract.
    highlighted = html.count('class="version lead"')
    if highlighted != expected:
        bad.append(f"{label}: рамкой ведущей выделено {highlighted} верс., "
                   f"установленных объектов {expected}")
    return bad


def check_established(template_render, tmp: Path) -> list[str]:
    label = "buguruslan_corn"
    text, html = _render(template_render, tmp, label)
    if NOT_ESTABLISHED not in text or 'class="version lead"' in html:
        return [f"{label}: legacy hypothesis weights promoted to a confirmed cause"]
    return []


if __name__ == "__main__":
    module = _load_template_render()
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir)
        problems = check_not_established(module, tmp_path) + check_established(module, tmp_path)
    if problems:
        print("\n".join("FAIL  " + p for p in problems))
        sys.exit(1)
    print("OK")
