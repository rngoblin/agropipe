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
# Рендер создаёт _print cache и marker-файлы рядом с case.json. Реальные
# cases/ не являются тестовым workspace: regression gate передаёт только
# disposable fixture root.
_CASES_ENV = os.environ.get("AGROPIPE_CASES_DIR")
CASES = Path(_CASES_ENV) if _CASES_ENV else None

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
    if CASES is not None:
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


# TASK_polish_queue.md, находка вне очереди: cases/nut_saratov/NOTES.md –
# extraction.json ссылается на 4 кадра, ни одного файла в photos/ нет, а
# рендер отрабатывал молча (ни строки предупреждения, PDF выглядел готовым).
# Три сценария: кадр никогда не существовал (build_case.py, реальный
# nut_saratov – ровно тот кейс, что найден вживую), кадр существовал при
# сборке case.json и пропал позже (render.py, изолированная синтетика, не
# трогает реальные кейсы), и отрицательный случай – реальные фото не должны
# давать ложный NEEDS_REVIEW.
def check_needs_review(tmp_dir: Path) -> list:
    bad: list = []
    sys.path.insert(0, str(REPO_ROOT))
    import build_case

    # --- сценарий 1: кадр никогда не существовал (build_case.py) ---
    # cases/ не в git (CLAUDE.md) – nut_saratov синхронизирован не на каждой
    # машине (например, его нет на сервере доставки, там хранятся только
    # материалы боевых кейсов). Нет reasoning.json/score.json – сценарий не
    # применим здесь, пропускается молча, а не падает.
    case_dir = CASES / "nut_saratov" if CASES is not None else None
    reasoning_path = case_dir / "reasoning.json" if case_dir is not None else None
    score_path = case_dir / "score.json" if case_dir is not None else None
    if (reasoning_path is not None and score_path is not None
            and reasoning_path.is_file() and score_path.is_file()):
        case_json_path = case_dir / "case.json"
        original_case_json = case_json_path.read_text(encoding="utf-8") if case_json_path.is_file() else None
        marker = case_dir / "NEEDS_REVIEW"
        marker.unlink(missing_ok=True)
        try:
            reasoning = json.loads(reasoning_path.read_text(encoding="utf-8"))
            score = json.loads(score_path.read_text(encoding="utf-8"))
            build_case.build(reasoning, score, case_dir)
        except Exception as e:  # noqa: BLE001 – диагностика, не логика теста
            bad.append(f"nut_saratov: build_case.build() упал ({e})")
        else:
            if not marker.is_file():
                bad.append("nut_saratov: build_case.build() не создал NEEDS_REVIEW при отсутствующих кадрах")
            elif "img_01.jpg" not in marker.read_text(encoding="utf-8"):
                bad.append("nut_saratov: NEEDS_REVIEW создан, но не называет отсутствующий кадр img_01.jpg")
        finally:
            # build() перезаписывает case.json (в т.ч. meta.generated_at
            # сегодняшним числом) – кейс тестовый, но менять реальный файл на
            # диске без следа всё равно не стоит, восстанавливаем как было.
            if original_case_json is not None:
                case_json_path.write_text(original_case_json, encoding="utf-8")

    # --- сценарий 2: кадр существовал при сборке case.json, потом пропал (render.py) ---
    module = _load_render("v2")
    fake_case_dir = tmp_dir / "cases" / "needs_review_probe"
    fake_case_dir.mkdir(parents=True)
    fake_data = {"photos": [{"id": "F1", "cap": "", "src": f"file://{fake_case_dir}/photos/ghost.jpg"}]}
    module._with_print_photos(fake_data, fake_case_dir)
    if not (fake_case_dir / "NEEDS_REVIEW").is_file():
        bad.append("render.py: _with_print_photos не создал NEEDS_REVIEW для кадра, пропавшего после сборки")

    # --- отрицательный случай: реальные фото на месте, ложного срабатывания нет ---
    for name in ("buguruslan_corn", "kurgan_sunflower") if CASES is not None else ():
        real_case_json = CASES / name / "case.json"
        if not real_case_json.is_file():
            continue
        real_marker = CASES / name / "NEEDS_REVIEW"
        had_marker_before = real_marker.is_file()
        data = json.loads(real_case_json.read_text(encoding="utf-8"))
        module._with_print_photos(data, real_case_json.parent)
        if not had_marker_before and real_marker.is_file():
            bad.append(f"{name}: NEEDS_REVIEW появился на кейсе с фото на месте (ложное срабатывание)")
            real_marker.unlink(missing_ok=True)

    return bad


if __name__ == "__main__":
    if CASES is None:
        sys.exit("AGROPIPE_CASES_DIR обязателен: CHECK_artifacts.py запускается только "
                 "против disposable fixture root, не против real cases/")
    with tempfile.TemporaryDirectory() as tmp:
        all_bad = check_all(Path(tmp))
        all_bad += check_needs_review(Path(tmp))

    if all_bad:
        print("\n".join("FAIL  " + b for b in all_bad))
        sys.exit(1)
    print("OK")
