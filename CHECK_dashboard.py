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
4. Папки с "_" (`_draft/_stale`, `_draft/_last_case`, синтетические папки
   верхнего уровня cases/) не попадают в обход ни как кейсы, ни как черновики.
5. Формат времени: единый на весь экран, порог суток, дни одним знаком,
   минуты не переполняются до 60.
6. Здоровье системы: имя "default" (нет backup_config.yaml) заменяется путём
   назначения, не показывается как есть.
7. Path traversal: `..` как имя кейса или файла кадра не выходит за пределы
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
    """Синтетический кейс с кадром во временной папке, не живой кейс из
    cases/ – проверка не должна зависеть от того, что сейчас в работе
    (пустая cases/ или без единого кадра тоже обязана проходить этот тест)."""
    import os
    import importlib

    from PIL import Image

    bad: list[str] = []
    cases_root = tmp_dir / "cases_root_thumb"
    case_dir = cases_root / "synthetic_thumb_case"
    photos_dir = case_dir / "photos"
    photos_dir.mkdir(parents=True)
    Image.new("RGB", (8, 8), color="green").save(photos_dir / "photo1.jpg", format="JPEG")

    os.environ["AGROPIPE_CASES_DIR"] = str(cases_root)
    os.environ["AGROPIPE_THUMB_CACHE_DIR"] = str(tmp_dir / "thumb_cache")
    import dashboard.config as config
    importlib.reload(config)
    import dashboard.data as data
    importlib.reload(data)
    import dashboard.app as appmod
    importlib.reload(appmod)
    from fastapi.testclient import TestClient

    try:
        filename = data.case_photos(case_dir)[0]
        before = {p: p.stat().st_mtime for p in photos_dir.iterdir()}

        client = TestClient(appmod.app)
        r = client.get(f"/cases/{case_dir.name}/thumb/{filename}")
        if r.status_code != 200:
            bad.append(f"запрос превью вернул {r.status_code}, ожидался 200")

        after = {p: p.stat().st_mtime for p in photos_dir.iterdir()}
        if before != after or set(before) != set(after):
            bad.append(f"{photos_dir}: содержимое изменилось после запроса превью – "
                        "панель не должна писать в cases/")
    finally:
        del os.environ["AGROPIPE_CASES_DIR"]
        del os.environ["AGROPIPE_THUMB_CACHE_DIR"]
        importlib.reload(config)
        importlib.reload(data)
        importlib.reload(appmod)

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


def check_underscore_dirs_excluded(tmp_dir: Path) -> list[str]:
    """Найдено на живой панели: cases/_draft/_stale и cases/_draft/_last_case
    (служебная бухгалтерия intake.py, не черновики по user_id) показывались
    как брошенные черновики. Правило одно на обе точки обхода: имя папки
    с "_" – не кейс и не черновик, ни в cases/, ни в cases/_draft/."""
    import os
    import importlib

    bad = []
    cases_root = tmp_dir / "cases_root"
    (cases_root / "_synthetic_thing").mkdir(parents=True)
    (cases_root / "real_case").mkdir(parents=True)
    draft_root = cases_root / "_draft"
    (draft_root / "_stale").mkdir(parents=True)
    (draft_root / "_stale" / "old.json").write_text("{}", encoding="utf-8")
    (draft_root / "_last_case").mkdir(parents=True)
    (draft_root / "_last_case" / "1.json").write_text("{}", encoding="utf-8")
    (draft_root / "42").mkdir(parents=True)
    (draft_root / "42" / "meta.json").write_text('{"name": "x"}', encoding="utf-8")

    os.environ["AGROPIPE_CASES_DIR"] = str(cases_root)
    import dashboard.config as config
    importlib.reload(config)
    import dashboard.data as data
    importlib.reload(data)

    case_names = [d.name for d in data.list_case_dirs()]
    if case_names != ["real_case"]:
        bad.append(f"list_case_dirs() вернул {case_names}, ожидался только ['real_case']")

    draft_ids = [d.user_id for d in data.list_drafts()]
    if draft_ids != ["42"]:
        bad.append(f"list_drafts() вернул {draft_ids}, ожидался только ['42'] "
                    "(_stale/_last_case не должны попадать как черновики)")

    del os.environ["AGROPIPE_CASES_DIR"]
    importlib.reload(config)
    importlib.reload(data)
    return bad


def check_humanage_format(tmp_dir: Path) -> list[str]:
    """Единый формат: до суток – часы и минуты, от суток – дни с одним
    знаком после запятой. Отдельно – минуты не должны округляться до 60
    (найдено при правке: 1.999ч раньше давало "1 ч 60 мин")."""
    from dashboard.app import _humanage

    bad = []
    cases = [
        (0.5, "30 мин"),
        (1.0, "1 ч 0 мин"),
        (23.99, "1.0 дн"),   # достаточно близко к суткам, чтобы round дал "0 мин" -> переносится в дни? см. ниже
        (48.0, "2.0 дн"),
    ]
    # 23.99ч: h=23, m=round(0.99*60)=59 -> "23 ч 59 мин", не переходит в дни
    # (порог "от суток" – ровно >=24, не округление вверх) – поправляем ожидание:
    cases[2] = (23.99, "23 ч 59 мин")
    for hours, expected in cases:
        got = _humanage(hours)
        if got != expected:
            bad.append(f"_humanage({hours}) = {got!r}, ожидалось {expected!r}")

    if "60 мин" in _humanage(1.999):
        bad.append("_humanage(1.999) переполняет минуты до 60 вместо переноса в часы")

    if "." not in _humanage(30):
        bad.append("_humanage(30) (сутки с лишним) должен показывать дни с одним знаком после запятой")

    return bad


def check_backup_status_never_shows_default(tmp_dir: Path) -> list[str]:
    """"default" – внутреннее имя backup_cases.load_destinations(), когда
    backup_config.yaml нет вовсе, ничего не говорит панели. Подменяем
    load_destinations так, будто конфигурации нет, и проверяем, что в
    ярлыке остаётся путь назначения, а не буквальное слово "default"."""
    import backup_cases
    import dashboard.health as health

    bad = []
    orig = backup_cases.load_destinations

    def fake():
        return [backup_cases.Destination(name="default", kind="local",
                                          path=Path("/tmp/whatever_backup_path"))], []

    backup_cases.load_destinations = fake
    try:
        statuses = health.backup_status()
        if any(s.name == "default" for s in statuses):
            bad.append("backup_status() показал буквальное имя 'default' вместо пути назначения")
        if not statuses or "whatever_backup_path" not in statuses[0].name:
            bad.append(f"backup_status() не подставил путь назначения: {statuses}")
    finally:
        backup_cases.load_destinations = orig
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
        all_bad += check_underscore_dirs_excluded(tmp_path)
        all_bad += check_humanage_format(tmp_path)
        all_bad += check_backup_status_never_shows_default(tmp_path)
        all_bad += check_path_traversal(tmp_path)

    if all_bad:
        for b in all_bad:
            print(f"FAIL  {b}")
        sys.exit(1)
    print("OK: панель только читает, стадии классифицируются верно, обход пути отклонён")
