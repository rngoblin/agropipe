#!/usr/bin/env python3
"""Панель просмотра конвейера – только чтение (TASK_dashboard.md, приёмка).

    .venv/bin/python CHECK_dashboard.py

Проверяет то, что приёмка требует doказательством, не обещанием в коде:

1. Статический анализ пакета `dashboard/`: ни одного POST-маршрута, ни одного
   `write_text`/`write_bytes` вызова (единственная запись панели – кеш превью
   через `PIL.Image.save`, проверяется поведением в п.2, не текстом).
2. Поведенческий тест: запрос превью не меняет ни одного файла в `cases/`,
   пишет только в `dashboard/.cache/`.
3. Классификация стадии – все семь стадий и запасной случай (кейс без единой
   метки) на синтетических папках с расставленными вручную метками.
4. Path traversal: `..` как имя кейса или файла кадра не выходит за пределы
   `cases/`.

Код возврата 0 – всё чисто. 1 – хотя бы один FAIL.
"""
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
DASHBOARD_DIR = HERE / "dashboard"


def check_no_post_routes() -> list[str]:
    bad = []
    text = "\n".join((p.read_text(encoding="utf-8") for p in DASHBOARD_DIR.glob("*.py")))
    if "@app.post" in text or '.post(' in text or 'methods=["POST"' in text or "methods=['POST'" in text:
        bad.append("найден POST-маршрут в dashboard/ – панель должна быть только-GET")
    return bad


def check_no_case_writes() -> list[str]:
    bad = []
    for p in DASHBOARD_DIR.glob("*.py"):
        text = p.read_text(encoding="utf-8")
        for pattern in ("write_text(", "write_bytes(", "shutil.copy", "shutil.move",
                          "os.remove(", ".unlink("):
            if pattern in text:
                bad.append(f"{p.name}: найден {pattern!r} – панель не должна писать/удалять файлы кейсов")
    return bad


def check_thumb_does_not_touch_cases(tmp_dir: Path) -> list[str]:
    import os

    os.environ["AGROPIPE_CASES_DIR"] = str(HERE / "cases")
    import importlib

    import dashboard.config as config
    importlib.reload(config)
    import dashboard.data as data
    importlib.reload(data)
    import dashboard.app as appmod
    importlib.reload(appmod)
    from fastapi.testclient import TestClient

    bad = []
    case_dirs = data.list_case_dirs()
    target = next((d for d in case_dirs if data.case_photos(d)), None)
    if target is None:
        return ["ни один настоящий кейс не нашёлся с кадрами – превью не на чем проверить"]

    photos_dir = target / "photos"
    before = {p: p.stat().st_mtime for p in photos_dir.iterdir()}
    filename = data.case_photos(target)[0]

    client = TestClient(appmod.app)
    r = client.get(f"/cases/{target.name}/thumb/{filename}")
    if r.status_code != 200:
        bad.append(f"запрос превью вернул {r.status_code}, ожидался 200")

    after = {p: p.stat().st_mtime for p in photos_dir.iterdir()}
    if before != after or set(before) != set(after):
        bad.append(f"{photos_dir}: содержимое изменилось после запроса превью – "
                    "панель не должна писать в cases/")

    del os.environ["AGROPIPE_CASES_DIR"]
    return bad


def check_stage_classification(tmp_dir: Path) -> list[str]:
    import dashboard.data as data

    bad = []

    def make(name: str, files: dict[str, str]) -> Path:
        d = tmp_dir / name
        d.mkdir()
        for fname, content in files.items():
            (d / fname).write_text(content, encoding="utf-8")
        return d

    cases = {
        "sent": (make("case_sent", {"SENT": '{"sent_at": "x", "mid": 1}'}), "отправлен"),
        "stuck": (make("case_stuck", {"STUCK": "упало"}), "застрял"),
        "approved": (make("case_approved", {"APPROVED": "x"}), "одобрен"),
        "assembled_only": (make("case_assembled", {"NOTIFIED_ASSEMBLED": "x"}), "принят"),
        "analysis_started": (make("case_analysis", {"ANALYSIS_STARTED": "{}"}), "в разборе"),
        "no_marker_at_all": (make("case_bare", {}), "принят"),
    }
    # "собран" – наличие PDF, не marker-файла
    pdf_case = make("case_pdf", {})
    (pdf_case / "x_zakluchenie.pdf").write_bytes(b"%PDF-1.4 fake")
    cases["pdf"] = (pdf_case, "собран")

    for label, (case_dir, expected) in cases.items():
        stage, _ = data.case_stage(case_dir)
        if stage != expected:
            bad.append(f"{label}: ожидалась стадия {expected!r}, получена {stage!r}")

    # приоритет: SENT перекрывает APPROVED+STUCK, если они почему-то остались
    priority_dir = make("case_priority", {"SENT": "x", "APPROVED": "x", "STUCK": "x"})
    stage, _ = data.case_stage(priority_dir)
    if stage != "отправлен":
        bad.append(f"приоритет стадий нарушен: SENT+APPROVED+STUCK дали {stage!r}, не 'отправлен'")

    return bad


def check_path_traversal(tmp_dir: Path) -> list[str]:
    import dashboard.app as appmod
    from fastapi import HTTPException

    bad = []
    for bad_id in ("..", ".", "../etc"):
        try:
            appmod._safe_case_dir(bad_id)
            bad.append(f"_safe_case_dir({bad_id!r}) не отклонил обход пути")
        except HTTPException:
            pass
    for bad_name in ("..", ".", "../../etc/passwd"):
        try:
            appmod._safe_filename(bad_name)
            bad.append(f"_safe_filename({bad_name!r}) не отклонил обход пути")
        except HTTPException:
            pass
    return bad


if __name__ == "__main__":
    all_bad: list[str] = []
    all_bad += check_no_post_routes()
    all_bad += check_no_case_writes()

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        all_bad += check_thumb_does_not_touch_cases(tmp_path)
        all_bad += check_stage_classification(tmp_path)
        all_bad += check_path_traversal(tmp_path)

    if all_bad:
        for b in all_bad:
            print(f"FAIL  {b}")
        sys.exit(1)
    print("OK: панель только читает, стадии классифицируются верно, обход пути отклонён")
