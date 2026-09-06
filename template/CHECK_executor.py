#!/usr/bin/env python3
"""Проверка: исполнитель – только ООО «ЕвроАгроКемикалс», без исключений.

    python template/CHECK_executor.py

TASK_v3_1_close_executor_deploy.md, блок B3 + добавка блока D после
приёмки. Утечка через render_list() (лист решения, найдена на D5)
показала, что проверка одного типа документа не защищает – теперь
покрыты все три точки рендера template/render.py (grep по write_pdf и
HTML( подтверждает, что других нет): render() (zakluchenie.html.j2
прод и zakluchenie_v2.html.j2 песочница, через render_v1/render_v2 из
experiments/visual-v2/render.py), render_list() (list.html.j2) и
render_screening() (screening.html.j2). Для каждого PDF и HTML: FAIL,
если встречается подстрока "Пестициды" в любом регистре, или если
"ООО «ЕвроАгроКемикалс»" не встречается ни разу. render()/render_list()
дополнительно проверяют метаданные PDF (pdfinfo) на ту же подстроку.
"""
import importlib.util
import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
SANDBOX = REPO_ROOT / "experiments" / "visual-v2"

EXECUTOR = "ООО «ЕвроАгроКемикалс»"
BAD_SUBSTRING = "пестициды"
WRONG_EXECUTOR = "ООО «Совершенно Другое Юрлицо»"


def _load_sandbox_render():
    """experiments/visual-v2/render.py лежит в каталоге с дефисом в имени –
    обычный import невозможен, грузим по пути."""
    spec = importlib.util.spec_from_file_location("_sandbox_render", SANDBOX / "render.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_template_render():
    spec = importlib.util.spec_from_file_location("_template_render", HERE / "render.py")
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
        if BAD_SUBSTRING in text.lower():
            bad.append(f"{label}: {source_name} содержит подстроку «Пестициды»")
    if EXECUTOR not in pdf_text and EXECUTOR not in html_text:
        bad.append(f"{label}: «{EXECUTOR}» не встречается ни в PDF, ни в HTML")


def check_zakluchenie(tmp_dir: Path) -> list[str]:
    """render_v1/render_v2 (experiments/visual-v2/render.py) на всех
    фикстурах песочницы – покрывает и template/zakluchenie.html.j2 (прод),
    и zakluchenie_v2.html.j2 (та же вёрстка, что уходит в прод) разом."""
    bad: list[str] = []
    fixture_paths = sorted((SANDBOX / "fixtures").glob("*.json"))
    if not fixture_paths:
        return ["fixtures: фикстур не найдено в experiments/visual-v2/fixtures/"]

    sandbox_render = _load_sandbox_render()
    for fixture_path in fixture_paths:
        stem = fixture_path.stem
        data = json.loads(fixture_path.read_text(encoding="utf-8"))
        for variant, render_fn in (("v1", sandbox_render.render_v1),
                                    ("v2", sandbox_render.render_v2)):
            out_pdf = tmp_dir / f"zakluchenie_{stem}_{variant}.pdf"
            render_fn(data, out_pdf)
            _check_output(f"render() {stem} {variant}", out_pdf, out_pdf.with_suffix(".html"), bad)
    return bad


def check_list(tmp_dir: Path, template_render) -> list[str]:
    """render_list() – нашла себя утечкой на D5: читает case.json так же
    напрямую, как раньше это делал render() до фикса блока B1."""
    bad: list[str] = []
    fixture_path = SANDBOX / "fixtures" / "buguruslan_corn.json"
    case_path = tmp_dir / "case_for_list.json"
    data = json.loads(fixture_path.read_text(encoding="utf-8"))
    data["meta"]["executor"] = WRONG_EXECUTOR
    case_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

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
    template_render_module = _load_template_render()
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        all_bad += check_zakluchenie(tmp_path)
        all_bad += check_list(tmp_path, template_render_module)
        all_bad += check_screening(tmp_path, template_render_module)

    if all_bad:
        print("\n".join("FAIL  " + b for b in all_bad))
        sys.exit(1)
    print("OK")
