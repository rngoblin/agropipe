#!/usr/bin/env python3
"""Проверка обновления и восстановления на снимках баз заданий Server B.

Запускается на маке, в каталоге репозитория, против снимков, снятых онлайн-
бэкапом SQLite (`sqlite3 … ".backup"`). Серверов не касается, живых баз не
открывает, служб не трогает.

    .venv/bin/python scripts/verify_snapshot_upgrade.py \
        --snapshots ~/db-snapshots-2026-10-16 \
        --expect agropipe-server-b --expect anthropic-test

Что проверяется по каждому снимку:

1. **пригодность** – рядом нет горячих `-wal`/`-shm`, файл не ссылка,
   `user_version = 1`, `quick_check` и `integrity_check` – `ok`;
2. **миграция** – схема 2, целостность, добавлена `llm_telemetry`, ни одна
   таблица не удалена;
3. **сохранность** – счётчики и дайджесты `jobs`, `attempts`,
   `job_tombstones` и подписанных результатов не изменились;
4. **идемпотентность** – повторные `initialize()` ничего не меняют;
5. **невозврат** – предыдущий релиз миграированную копию отвергает;
6. **восстановление** – исходный снимок разворачивается заново, проверяется и
   открывается кодом предыдущего релиза, который читает задания;
7. **неизменность источника** – sha256 снимка до и после прогона совпадает.

Устройство, от которого зависят гарантии:

- **снимок не открывается SQLite вообще.** Любая проверка идёт по одноразовой
  копии, поэтому исходный файл не получает ни `-wal`, ни `-shm`, ни новой
  страницы. Неизменность подтверждается хешем до и после;
- **миграция выполняется только на копии**, в рабочем каталоге;
- пересечение каталога снимков и рабочего каталога, ссылки и жёсткие алиасы
  отклоняются до начала работы (код выхода 2);
- строки баз, ключи и полезная нагрузка не печатаются: только версии схемы,
  счётчики, дайджесты и вердикты;
- поведение закрытое: любая непройденная проверка даёт HOLD и код выхода 1.

Коды выхода: `0` – PASS, `1` – HOLD по проверкам или покрытию профилей,
`2` – небезопасный вход (пересечение путей, ссылка, алиас, нет снимков).

Снимки снимаются **только** онлайн-бэкапом SQLite:

    sqlite3 /var/lib/agropipe-server-b-anthropic-test/jobs.sqlite3 \
        ".backup '/root/snapshots/agropipe-server-b-anthropic-test.sqlite3'"

Копия файла `cp` при живом WAL даёт несогласованный снимок: `user_version`
остаётся в `-wal`, и такой файл точкой откатa не является. Инструмент это
ловит, но ловит уже по следствиям.

Чего инструмент **не** доказывает:

1. что обновление пройдёт на самом хосте: проверены данные, но не установщик,
   юниты, права и env;
2. что релиз Server A совместим: состояние A сюда не входит;
3. что ключ провайдера принимается: вызовов провайдера нет;
4. что откат вернёт уже выпущенные публикации и доставленные PDF;
5. что снимок снят именно онлайн-бэкапом: происхождение файла недоказуемо.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from server_boundary.durable_store import SQLiteBJobStore  # noqa: E402

# Релиз, развёрнутый на Server B на момент написания процедуры. Переопределяется
# ключом --previous-release: инструмент не обязан знать, что выложено сейчас.
PREVIOUS_RELEASE = "7c1ef632eeb71e9687d02531d01b08d5fa0ffd2f"
SNAPSHOT_SCHEMA = 1
PRESERVED_TABLES = ("jobs", "attempts", "job_tombstones")
ADDED_TABLE = "llm_telemetry"

PREVIOUS_INITIALIZE = r"""
import json, sqlite3, sys
from server_boundary.durable_store import SQLiteBJobStore
try:
    SQLiteBJobStore(sys.argv[1]).initialize()
    connection = sqlite3.connect(sys.argv[1])
    print(json.dumps({"ok": True,
                      "user_version": int(connection.execute("PRAGMA user_version").fetchone()[0]),
                      "jobs": int(connection.execute("SELECT count(*) FROM jobs").fetchone()[0])}))
except Exception as exc:
    print(json.dumps({"ok": False, "error": type(exc).__name__, "message": str(exc)}))
"""


class UnsafeInput(Exception):
    """Вход, при котором гарантии инструмента не выполняются."""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_paths(snapshots: Path, work: Path) -> list[Path]:
    """Отклонить всё, при чём снимок может измениться или подмениться."""
    if not snapshots.is_dir():
        raise UnsafeInput(f"каталог снимков не найден: {snapshots}")
    snapshots, work = snapshots.resolve(), work.resolve()
    if snapshots == work or work.is_relative_to(snapshots) or snapshots.is_relative_to(work):
        raise UnsafeInput(
            f"каталог снимков и рабочий каталог пересекаются: {snapshots} и {work}"
        )

    found = sorted(path for path in snapshots.iterdir() if path.name.endswith(".sqlite3"))
    if not found:
        raise UnsafeInput(f"в {snapshots} нет файлов *.sqlite3")

    identities: dict[tuple[int, int], Path] = {}
    for path in found:
        if path.is_symlink():
            raise UnsafeInput(f"снимок является ссылкой: {path.name}")
        if not path.is_file():
            raise UnsafeInput(f"снимок не обычный файл: {path.name}")
        status = path.stat()
        identity = (status.st_dev, status.st_ino)
        if identity in identities:
            raise UnsafeInput(
                f"снимки {identities[identity].name} и {path.name} – один и тот же файл"
            )
        identities[identity] = path

    if work.exists():
        if work.is_symlink():
            raise UnsafeInput(f"рабочий каталог является ссылкой: {work}")
        for path in work.rglob("*"):
            if not path.is_file() or path.is_symlink():
                continue
            status = path.stat()
            if (status.st_dev, status.st_ino) in identities:
                raise UnsafeInput(
                    f"в рабочем каталоге лежит тот же файл, что снимок: {path}"
                )
    return found


def export_release(sha: str, destination: Path, repo: Path) -> Path:
    destination.mkdir(parents=True, exist_ok=True)
    archive = subprocess.run(["git", "archive", sha], cwd=repo, check=True,
                             stdout=subprocess.PIPE).stdout
    subprocess.run(["tar", "-x", "-C", str(destination)], input=archive, check=True)
    return destination


def inspect(database: Path) -> dict:
    """Версия схемы, целостность, счётчики и дайджесты. Строк не возвращает."""
    try:
        connection = sqlite3.connect(database)
        try:
            report = {
                "user_version": int(connection.execute("PRAGMA user_version").fetchone()[0]),
                "quick_check": connection.execute("PRAGMA quick_check").fetchone()[0],
                "integrity_check": connection.execute("PRAGMA integrity_check").fetchone()[0],
                "tables": sorted(
                    row[0] for row in connection.execute(
                        "SELECT name FROM sqlite_master "
                        "WHERE type='table' AND name NOT LIKE 'sqlite_%'")
                ),
                "counts": {},
                "digests": {},
            }
            for table in PRESERVED_TABLES:
                if table not in report["tables"]:
                    continue
                rows = list(connection.execute(f"SELECT * FROM {table}"))
                report["counts"][table] = len(rows)
                report["digests"][table] = _rows_digest(rows)
            signed = hashlib.sha256()
            if "jobs" in report["tables"]:
                blobs = sorted(
                    (row[0] or b"") for row in connection.execute("SELECT signed_result FROM jobs")
                )
                for blob in blobs:
                    signed.update(blob)
                    signed.update(b"\x1e")
            report["digests"]["signed_results"] = signed.hexdigest()
            return report
        finally:
            connection.close()
    except sqlite3.DatabaseError as exc:
        # Повреждённый или не-SQLite файл: закрытое поведение, не трассировка.
        return {"error": f"{type(exc).__name__}: {exc}"}


def _rows_digest(rows: list) -> str:
    digest = hashlib.sha256()
    for row in sorted(rows, key=lambda item: tuple(str(value) for value in item)):
        for value in row:
            digest.update(value if isinstance(value, bytes) else repr(value).encode("utf-8"))
            digest.update(b"\x1f")
        digest.update(b"\x1e")
    return digest.hexdigest()


def migrate(database: Path) -> dict:
    try:
        SQLiteBJobStore(database).initialize()
        return {"ok": True}
    except Exception as exc:  # noqa: BLE001 – закрытое поведение важнее типа
        return {"ok": False, "error": type(exc).__name__, "message": str(exc)}


def previous_release_open(tree: Path, database: Path) -> dict:
    environment = dict(os.environ, PYTHONPATH=str(tree), PYTHONDONTWRITEBYTECODE="1")
    done = subprocess.run([sys.executable, "-c", PREVIOUS_INITIALIZE, str(database)],
                          cwd=tree, env=environment, capture_output=True, text=True)
    if done.returncode != 0:
        return {"ok": False, "error": "subprocess", "message": done.stderr.strip()[-300:]}
    return json.loads(done.stdout.strip().splitlines()[-1])


def check_snapshot(snapshot: Path, previous_tree: Path, work: Path) -> dict:
    checks: dict[str, bool] = {}
    notes: list[str] = []
    source_before = sha256_file(snapshot)

    hot = [suffix for suffix in ("-wal", "-shm")
           if snapshot.with_name(snapshot.name + suffix).exists()]
    checks["снимок без горячих -wal/-shm"] = not hot
    if hot:
        notes.append(f"рядом лежат {', '.join(hot)}: снимок снят копированием, а не "
                      f"онлайн-бэкапом, и может быть несогласованным")

    stage = work / snapshot.stem
    stage.mkdir(parents=True, exist_ok=True)

    # Исходный снимок SQLite не открывает никто: все проверки по копиям.
    inspected = stage / "inspect.sqlite3"
    shutil.copy2(snapshot, inspected)
    before = inspect(inspected)
    if "error" in before:
        notes.append(f"снимок не читается как база SQLite: {before['error']}")
        for name in ("user_version снимка = 1", "quick_check снимка ok",
                      "integrity_check снимка ok"):
            checks[name] = False
        checks["sha256 снимка не изменился"] = sha256_file(snapshot) == source_before
        return {"snapshot": snapshot.name, "checks": checks, "notes": notes,
                "schema_before": None, "schema_after": None, "counts": {},
                "digests_before": {}, "digests_after": {}}

    checks["user_version снимка = 1"] = before["user_version"] == SNAPSHOT_SCHEMA
    checks["quick_check снимка ok"] = before["quick_check"] == "ok"
    checks["integrity_check снимка ok"] = before["integrity_check"] == "ok"
    if before["user_version"] == SQLiteBJobStore.SCHEMA_VERSION:
        notes.append("снимок уже миграирован: как точка откатa он не годится")
    elif before["user_version"] == 0:
        notes.append("база ни разу не инициализирована: объясните происхождение снимка")

    working = stage / "migrate.sqlite3"
    shutil.copy2(snapshot, working)
    migrated = migrate(working)
    checks["миграция выполнена"] = migrated.get("ok") is True
    after = inspect(working)
    checks["user_version копии = 2"] = after.get("user_version") == SQLiteBJobStore.SCHEMA_VERSION
    checks["целостность копии ok"] = (after.get("quick_check") == "ok"
                                       and after.get("integrity_check") == "ok")
    checks[f"{ADDED_TABLE} добавлена"] = ADDED_TABLE in (after.get("tables") or [])
    checks["таблицы не удалены"] = set(before["tables"]) <= set(after.get("tables") or [])
    for table in PRESERVED_TABLES:
        if table in before["digests"]:
            checks[f"{table}: строки сохранены"] = (
                before["digests"][table] == (after.get("digests") or {}).get(table)
                and before["counts"][table] == (after.get("counts") or {}).get(table))
    checks["подписанные результаты сохранены"] = (
        before["digests"].get("signed_results")
        == (after.get("digests") or {}).get("signed_results"))

    repeats = [migrate(working) for _ in range(2)]
    again = inspect(working)
    checks["миграция идемпотентна"] = (
        all(result.get("ok") for result in repeats)
        and again.get("user_version") == SQLiteBJobStore.SCHEMA_VERSION
        and again.get("digests") == after.get("digests"))

    refused = previous_release_open(previous_tree, working)
    checks["предыдущий релиз отвергает миграированную копию"] = (
        refused.get("ok") is False and "incompatible" in refused.get("message", ""))

    restored = stage / "restore.sqlite3"
    shutil.copy2(snapshot, restored)
    restored_report = inspect(restored)
    checks["восстановленный снимок: схема 1"] = (
        restored_report.get("user_version") == SNAPSHOT_SCHEMA)
    checks["восстановленный снимок: целостность ok"] = (
        restored_report.get("quick_check") == "ok"
        and restored_report.get("integrity_check") == "ok")
    checks["восстановленный снимок: отпечаток тот же"] = (
        restored_report.get("digests") == before["digests"]
        and restored_report.get("counts") == before["counts"])
    reopened = previous_release_open(previous_tree, restored)
    checks["предыдущий релиз открывает и читает восстановленную базу"] = (
        reopened.get("ok") is True and reopened.get("user_version") == SNAPSHOT_SCHEMA)

    checks["sha256 снимка не изменился"] = sha256_file(snapshot) == source_before

    return {
        "snapshot": snapshot.name,
        "schema_before": before["user_version"],
        "schema_after": after.get("user_version"),
        "counts": before["counts"],
        "digests_before": before["digests"],
        "digests_after": after.get("digests"),
        "jobs_readable_by_previous_release": reopened.get("jobs"),
        "checks": checks,
        "notes": notes,
    }


def coverage(found: list[Path], expected: list[str]) -> dict[str, bool]:
    return {f"снимок профиля «{name}» присутствует":
            any(name in path.stem for path in found) for name in expected}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--snapshots", required=True, type=Path,
                        help="каталог со снимками *.sqlite3, снятыми через .backup")
    parser.add_argument("--work", type=Path, default=None,
                        help="рабочий каталог для одноразовых копий")
    parser.add_argument("--expect", action="append", default=[], metavar="ПРОФИЛЬ",
                        help="подстрока имени снимка, который обязан быть (можно повторять)")
    parser.add_argument("--previous-release", default=PREVIOUS_RELEASE,
                        help="SHA релиза, с которого обновляемся")
    parser.add_argument("--repo", type=Path, default=REPOSITORY_ROOT)
    parser.add_argument("--json", type=Path, default=None, help="куда положить отчёт")
    args = parser.parse_args(argv)

    work = Path(args.work) if args.work else Path(tempfile.mkdtemp(prefix="upgrade-check-"))
    try:
        found = validate_paths(Path(args.snapshots), work)
    except UnsafeInput as exc:
        print(f"HOLD (вход): {exc}")
        return 2

    work.mkdir(parents=True, exist_ok=True)
    previous_tree = export_release(args.previous_release, work / "release-previous",
                                   Path(args.repo))
    print(f"рабочий каталог: {work}")
    print(f"предыдущий релиз: {args.previous_release[:7]}, "
          f"целевая схема: {SQLiteBJobStore.SCHEMA_VERSION}\n")

    report, failures = [], {}
    for snapshot in found:
        summary = check_snapshot(snapshot, previous_tree, work)
        report.append(summary)
        failed = [name for name, ok in summary["checks"].items() if not ok]
        failures[snapshot.name] = failed
        print(f"=== {summary['snapshot']} ===")
        print(f"  схема {summary['schema_before']} -> {summary['schema_after']}, "
              f"строк: {summary['counts']}")
        for name, ok in summary["checks"].items():
            print(f"  {'PASS' if ok else 'HOLD'}  {name}")
        for note in summary["notes"]:
            print(f"  ПРИМЕЧАНИЕ: {note}")
        print()

    missing = coverage(found, args.expect)
    if missing:
        print("=== покрытие профилей ===")
        for name, ok in missing.items():
            print(f"  {'PASS' if ok else 'HOLD'}  {name}")
        print()

    if args.json:
        Path(args.json).write_text(
            json.dumps({"snapshots": report, "coverage": missing}, ensure_ascii=False, indent=2),
            encoding="utf-8")
        print(f"отчёт: {args.json}")

    blocking = {name: failed for name, failed in failures.items() if failed}
    uncovered = [name for name, ok in missing.items() if not ok]
    if blocking or uncovered:
        print("ИТОГ: HOLD")
        for name, failed in blocking.items():
            print(f"  {name}: {', '.join(failed)}")
        for name in uncovered:
            print(f"  {name}")
        return 1
    print("ИТОГ: PASS – все снимки мигрируют и восстанавливаются")
    print("Успешное снятие снимка доказательством восстановления не является; "
          "доказательством является этот прогон.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
