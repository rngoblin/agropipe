#!/usr/bin/env python3
"""Проверка: исполнитель – только ООО «ЕвроАгроКемикалс», без исключений.

    python template/CHECK_executor.py

TASK_v3_1_close_executor_deploy.md, блок B3 + добавка блока D; AUDIT.md,
находка В6. Покрыты все три точки рендера штатного template/render.py
(grep по write_pdf и HTML( подтверждает, что других нет):

- render() – полное заключение, обе версии шаблона: v2
  (template/zakluchenie.html.j2, прод) и v1 (zakluchenie_v1.html.j2,
  откат через TEMPLATE_VERSION). До В6 проверка рендерила песочницу
  experiments/visual-v2/render.py и прод-шаблон не видела вовсе;
- render_list() – лист решения (list.html.j2);
- render_screening() – экспресс-ответ (screening.html.j2).

Входные данные намеренно несут чужое юрлицо в meta.executor: render
обязан подставить t["executor_name"] из i18n. Для каждого PDF и HTML
(у render()/render_list() ещё и метаданные PDF): FAIL, если встречается
«Пестициды» или «АгроЭксперт» (в любом регистре, с пробелом или дефисом,
латиницей), если в выводе осталось подставленное чужое юрлицо или если
«ООО «ЕвроАгроКемикалс»» не встречается ни разу.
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

EXECUTOR = "ООО «ЕвроАгроКемикалс»"
WRONG_EXECUTOR = "ООО «Совершенно Другое Юрлицо»"
# Юрлица, которые не упоминаются ни в каком качестве (CLAUDE.md): прежний
# исполнитель и второе юрлицо из образцов вёрстки.
FORBIDDEN = re.compile(
    r"пестициды|pestitsidy|pesticides\s*ru|агро[\s-]*эксперт|agro[\s-]*expert",
    re.IGNORECASE,
)


def _load_template_render(version: str):
    """TEMPLATE_VERSION читается render.py один раз при импорте – под каждую
    версию модуль грузится заново."""
    os.environ["TEMPLATE_VERSION"] = version
    spec = importlib.util.spec_from_file_location(f"_template_render_{version}", HERE / "render.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _pdf_text(path: Path) -> str:
    return subprocess.run(["pdftotext", "-layout", str(path), "-"],
                          capture_output=True, text=True, check=True).stdout


def _pdf_info(path: Path) -> str:
    return subprocess.run(["pdfinfo", str(path)],
                          capture_output=True, text=True, check=True).stdout


def _check_output(label: str, pdf_path: Path, html_path: Path, bad: list[str],
                  check_metadata: bool = True) -> None:
    pdf_text = _pdf_text(pdf_path)
    html_text = html_path.read_text(encoding="utf-8")
    sources = [("PDF-текст", pdf_text), ("HTML", html_text)]
    if check_metadata:
        sources.append(("метаданные PDF", _pdf_info(pdf_path)))
    for source_name, text in sources:
        flat = re.sub(r"\s+", " ", text)
        match = FORBIDDEN.search(flat)
        if match:
            bad.append(f"{label}: {source_name} содержит запрещённое юрлицо «{match.group(0)}»")
        if WRONG_EXECUTOR in flat:
            bad.append(f"{label}: {source_name} печатает meta.executor из данных, а не i18n")
    if EXECUTOR not in pdf_text and EXECUTOR not in html_text:
        bad.append(f"{label}: «{EXECUTOR}» не встречается ни в PDF, ни в HTML")


def _case_with_wrong_executor(fixture_path: Path, case_dir: Path) -> Path:
    data = json.loads(fixture_path.read_text(encoding="utf-8"))
    if data["meta"].get("executor") == EXECUTOR:
        data["meta"]["executor"] = WRONG_EXECUTOR
    (case_dir / "photos").mkdir(parents=True)
    case_path = case_dir / "case.json"
    case_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return case_path


def check_zakluchenie(tmp_dir: Path, versions: tuple[str, ...] = ("v2", "v1")) -> list[str]:
    """render() штатного template/render.py на всех фикстурах песочницы."""
    bad: list[str] = []
    fixture_paths = sorted(FIXTURES.glob("*.json"))
    if not fixture_paths:
        return [f"fixtures: фикстур не найдено в {FIXTURES}"]
    for version in versions:
        module = _load_template_render(version)
        for fixture_path in fixture_paths:
            stem = fixture_path.stem
            case_path = _case_with_wrong_executor(fixture_path, tmp_dir / "zakluchenie" / version / stem)
            out_pdf = case_path.parent / f"zakluchenie_{stem}_{version}.pdf"
            module.render(str(case_path), str(out_pdf))
            _check_output(f"render() {stem} {version}", out_pdf, out_pdf.with_suffix(".html"), bad)
    return bad


def check_list(tmp_dir: Path, template_render) -> list[str]:
    """render_list() – нашла себя утечкой на D5: читает case.json так же
    напрямую, как раньше это делал render() до фикса блока B1."""
    bad: list[str] = []
    case_path = _case_with_wrong_executor(FIXTURES / "buguruslan_corn.json", tmp_dir / "list" / "buguruslan_corn")
    out_pdf = tmp_dir / "list.pdf"
    pages = template_render.render_list(str(case_path), str(out_pdf), full_pages=1)
    if pages != 1:
        bad.append(f"render_list(): ожидалась ровно 1 страница, получено {pages}")
    _check_output("render_list()", out_pdf, out_pdf.with_suffix(".html"), bad)
    return bad


def check_screening(tmp_dir: Path, template_render) -> list[str]:
    """render_screening() принимает готовый словарь (build_screening.build()
    и так пишет t["executor_name"] свежо), но после утечки в render_list()
    защита добавлена и сюда – проверяем тем же приёмом, намеренно неверным
    executor во входных данных."""
    bad: list[str] = []
    data = {
        "meta": {"case_id": "check_executor_screening", "crop": "тест",
                 "generated_at": "01.01.2026", "executor": WRONG_EXECUTOR},
        "observed": [], "determined": [], "cannot_determine": [], "next_frames": [],
        "photos": [], "score_now": 0, "ladder": [],
    }
    out_pdf = tmp_dir / "screening.pdf"
    template_render.render_screening(data, str(out_pdf))
    _check_output("render_screening()", out_pdf, out_pdf.with_suffix(".html"), bad)
    return bad


if __name__ == "__main__":
    all_bad: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        all_bad += check_zakluchenie(tmp_path)
        prod_render = _load_template_render("v2")
        all_bad += check_list(tmp_path, prod_render)
        all_bad += check_screening(tmp_path, prod_render)

    if all_bad:
        print("\n".join("FAIL  " + b for b in all_bad))
        sys.exit(1)
    print("OK")
