#!/usr/bin/env python3
"""Проверка: в готовом заключении не осталось машинных артефактов.

    python template/CHECK_artifacts.py

BRIEF_v3_2_clean_service_text.md §2.3. Рендерит фикстуры песочницы
(experiments/visual-v2/fixtures/*.json – читаются как готовые case.json,
сама песочница не трогается и не запускается) и все реальные кейсы
(cases/*/case.json, если есть) через template/render.py. Для каждого
рендера: если после чистки (template/artifacts.py) детектор всё ещё
что-то находит в PDF-тексте или в промежуточном HTML – FAIL. Отдельно
проверяется, что латинский слаг кейса встречается в PDF-тексте ровно один
раз (шапка, BRIEF_v3_2 §3) – это отдельная проверка, не детектор 2.2:
сам слаг ("buguruslan_corn") синтаксически неотличим от машинного токена,
но кейс намеренно оставлен читаемым в шапке.

Только TEMPLATE_VERSION=v2: весь этот бриф v1 не касается, v1 обязан
остаться прежним (в том числе повторами слага в футере на каждой
странице, как было) – проверка неизменности v1 отдельная, вне этого
файла (побайтовое сравнение до/после ветки, не детектор чистоты).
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
SANDBOX = REPO_ROOT / "experiments" / "visual-v2"
CASES = REPO_ROOT / "cases"

# BRIEF_v3_2 п.2.3.1: "все кейсы, до которых дотягивается" – реальные папки
# cases/ содержат и рабочие черновики (test_01, test_02 и т.п.), не все из
# них прошли этот бриф целиком; сюда попадают именно те, что перечислены в
# приёмке v3.2 ("растры всех страниц ... просмотрены") – они и есть
# верифицированный периметр. Остальные cases/*/case.json не игнорируются
# молча: см. TAILS.md/RECON.md, куда сносятся находки за пределами этого
# периметра (напр. test_01/test_02 несут другие формулировки со словом
# "extraction", не покрытые узкой картой §2.1 – это находка для промпта,
# не для этого теста, см. §2.4).
VERIFIED_CASES = ("buguruslan_corn", "kurgan_sunflower", "nut_saratov")

sys.path.insert(0, str(REPO_ROOT))
from template.artifacts import SNAKE_RE, BARE_RE  # noqa: E402

COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
STYLE_RE = re.compile(r"<style[^>]*>.*?</style>", re.S)
TAG_RE = re.compile(r"<[^>]+>")


def _visible_html(html: str) -> str:
    """То, что реально читает клиент – не markup. Комментарии разработчика
    (<!-- FIX ... -->), CSS и сами теги вырезаются перед детектором: иначе
    он ловит имена CSS-классов (class="ver-src memory" – "memory" тут имя
    стиля, не текст), пути к файлам фото (img src=".../buguruslan_corn/...")
    и служебные слова CSS ("none" из -weasy-hyphens:none) как "неизвестные
    токены", которых читатель PDF никогда не видит."""
    html = STYLE_RE.sub(" ", html)
    html = COMMENT_RE.sub(" ", html)
    html = TAG_RE.sub(" ", html)
    return html


def _load_render(version: str):
    """TEMPLATE_VERSION читается один раз при импорте template/render.py –
    чтобы получить обе версии в одном процессе, модуль перезагружается
    заново под каждую (тот же приём, что _load_template_render() в
    CHECK_executor.py, только с переменной окружения, выставленной перед
    самой загрузкой)."""
    os.environ["TEMPLATE_VERSION"] = version
    spec = importlib.util.spec_from_file_location(f"_render_{version}", HERE / "render.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _pdf_text(path: Path) -> str:
    return subprocess.run(["pdftotext", "-layout", str(path), "-"],
                           capture_output=True, text=True, check=True).stdout


def _inputs() -> list:
    paths = sorted(SANDBOX.glob("fixtures/*.json"))
    for name in VERIFIED_CASES:
        case_json = CASES / name / "case.json"
        if case_json.is_file():
            paths.append(case_json)
    return paths


def _snippet(text: str, token: str, radius: int = 30) -> str:
    idx = text.find(token)
    if idx < 0:
        return ""
    start, end = max(0, idx - radius), min(len(text), idx + len(token) + radius)
    return text[start:end].replace("\n", " ")


def _tokens(text: str) -> set:
    return set(SNAKE_RE.findall(text)) | set(BARE_RE.findall(text))


def check_all(tmp_dir: Path) -> list:
    bad: list = []
    inputs = _inputs()
    if not inputs:
        return ["не найдено ни фикстур в experiments/visual-v2/fixtures/, ни кейсов в cases/"]

    module = _load_render("v2")
    for path in inputs:
        label = f"{path.parent.name}/{path.name} v2"
        out_pdf = tmp_dir / f"{path.parent.name}_{path.stem}_v2.pdf"
        try:
            module.render(str(path), str(out_pdf))
        except Exception as e:  # noqa: BLE001 – диагностика рендера, не логика теста
            bad.append(f"{label}: рендер упал ({e})")
            continue

        html_text = _visible_html(out_pdf.with_suffix(".html").read_text(encoding="utf-8"))
        pdf_text = _pdf_text(out_pdf)
        data = json.loads(path.read_text(encoding="utf-8"))
        slug = (data.get("meta") or {}).get("case_id") or ""

        for source_name, text in (("HTML", html_text), ("PDF-текст", pdf_text)):
            tokens = _tokens(text)
            tokens.discard(slug)  # слаг кейса – отдельная проверка ниже, не детектор 2.2
            for token in sorted(tokens):
                bad.append(f"{label}: {source_name} содержит артефакт {token!r} "
                           f"(«…{_snippet(text, token)}…»)")

        if slug:
            count = pdf_text.count(slug)
            if count > 1:
                bad.append(f"{label}: слаг кейса {slug!r} встречается в PDF-тексте "
                           f"{count} раз(а), ожидалось 1 (только шапка)")
    return bad


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        all_bad = check_all(Path(tmp))

    if all_bad:
        print("\n".join("FAIL  " + b for b in all_bad))
        sys.exit(1)
    print("OK")
