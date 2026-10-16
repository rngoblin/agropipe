"""Инструмент проверки снимков баз Server B (R10-DEPLOY-FINAL-GATE-TOOL).

Проверяется то, ради чего инструмент существует:

- снимок остаётся неизменным: его sha256 до и после прогона совпадает, рядом не
  появляется ни `-wal`, ни `-shm`;
- миграция идёт только по одноразовой копии;
- схема 1 -> 2, сохранность заданий, попыток, надгробий и подписанных
  результатов, идемпотентность;
- восстановление: исходный снимок разворачивается заново и читается кодом
  предыдущего релиза;
- строки баз и полезная нагрузка в вывод не попадают;
- поведение закрытое: неверная схема, повреждённый файл, пересечение путей,
  ссылка-алиас, отсутствующий снимок и неполное покрытие профилей дают HOLD, а
  не успех и не трассировку.

Синтетические базы собираются здесь же: схема 1 – это DDL развёрнутого релиза
(три таблицы, `user_version = 1`), схема 2 – та же база, доведённая рантаймом
репозитория.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import verify_snapshot_upgrade as tool  # noqa: E402

pytestmark = pytest.mark.fast

# DDL развёрнутого релиза 7c1ef63: три таблицы, llm_telemetry ещё нет.
SCHEMA_1_DDL = """
CREATE TABLE jobs (
    job_id TEXT PRIMARY KEY,
    idempotency_key TEXT NOT NULL UNIQUE,
    request_checksum TEXT NOT NULL,
    stage TEXT NOT NULL,
    state TEXT NOT NULL,
    attempt_reference TEXT,
    result_checksum TEXT,
    signed_result BLOB,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    execution_owner TEXT,
    failure_category TEXT
);
CREATE TABLE attempts (
    attempt_reference TEXT PRIMARY KEY,
    job_id TEXT NOT NULL,
    state TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    result_checksum TEXT,
    FOREIGN KEY(job_id) REFERENCES jobs(job_id)
);
CREATE TABLE job_tombstones (
    job_id TEXT PRIMARY KEY,
    idempotency_key TEXT NOT NULL UNIQUE,
    request_checksum TEXT NOT NULL,
    result_checksum TEXT,
    terminal_state TEXT NOT NULL,
    removed_at TEXT NOT NULL
);
"""

# Маркер, по которому видно, что строки баз не попали в вывод инструмента.
ROW_MARKER = "payload-marker-must-not-be-printed"


def _schema_1(path: Path, jobs: int = 2) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    with connection:
        connection.executescript(SCHEMA_1_DDL)
        for index in range(jobs):
            connection.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                f"job_test{index:032d}", f"idem-{index}-{ROW_MARKER}", "sha256:" + "a" * 64,
                "extraction", "succeeded", f"batt_test{index:031d}", "sha256:" + "b" * 64,
                bytes([index]) + ROW_MARKER.encode(), "2026-10-01T00:00:00+00:00",
                "2026-10-01T00:01:00+00:00", "2026-11-01T00:00:00+00:00", "owner-test", None))
            connection.execute("INSERT INTO attempts VALUES (?,?,?,?,?,?)", (
                f"batt_test{index:031d}", f"job_test{index:032d}", "succeeded",
                "2026-10-01T00:00:10+00:00", "2026-10-01T00:00:50+00:00", "sha256:" + "b" * 64))
        connection.execute("INSERT INTO job_tombstones VALUES (?,?,?,?,?,?)", (
            "job_tomb" + "0" * 24, "idem-tomb", "sha256:" + "c" * 64, None,
            "expired", "2026-10-02T00:00:00+00:00"))
        connection.execute("PRAGMA user_version=1")
    connection.close()
    return path


def _schema_2(path: Path) -> Path:
    """Снимок, который уже прошёл миграцию – как точка откатa не годится.

    После `initialize()` база остаётся в режиме WAL, и `user_version` может
    лежать в `-wal`, а не в самом файле. Снимок обязан быть одним согласованным
    файлом, поэтому WAL сводится в основную базу и выключается – именно так
    ведёт себя `sqlite3 ".backup"`.
    """
    _schema_1(path)
    # Миграция отдельным процессом: `initialize()` оставляет своё подключение
    # открытым до сборки мусора, а усечение WAL требует, чтобы читателей не
    # было. Выход процесса закрывает всё надёжнее, чем gc.
    subprocess.run(
        [sys.executable, "-c",
         "import sys;from server_boundary.durable_store import SQLiteBJobStore;"
         "SQLiteBJobStore(sys.argv[1]).initialize()", str(path)],
        cwd=ROOT, check=True, capture_output=True)
    for pragma in ("PRAGMA wal_checkpoint(TRUNCATE)", "PRAGMA journal_mode=DELETE"):
        connection = sqlite3.connect(path, isolation_level=None)
        connection.execute(pragma)
        connection.close()
    for suffix in ("-wal", "-shm"):
        path.with_name(path.name + suffix).unlink(missing_ok=True)
    assert tool.inspect(path)["user_version"] == 2
    return path


@pytest.fixture(scope="module")
def previous_tree(tmp_path_factory) -> Path:
    """Экспорт предыдущего релиза один раз на модуль: git archive не из дешёвых."""
    destination = tmp_path_factory.mktemp("release-previous")
    return tool.export_release(tool.PREVIOUS_RELEASE, destination, ROOT)


def _run(tmp_path: Path, *extra: str, snapshots: str = "snapshots") -> tuple[int, str]:
    from io import StringIO

    stream, original = StringIO(), sys.stdout
    sys.stdout = stream
    try:
        code = tool.main(["--snapshots", str(tmp_path / snapshots),
                          "--work", str(tmp_path / "work"), *extra])
    finally:
        sys.stdout = original
    return code, stream.getvalue()


# ------------------------------------------------------------ положительный путь

def test_schema_1_snapshot_migrates_and_restores(tmp_path, previous_tree):
    snapshot = _schema_1(tmp_path / "snapshots" / "agropipe-server-b-anthropic-test.sqlite3")
    before = tool.sha256_file(snapshot)

    summary = tool.check_snapshot(snapshot, previous_tree, tmp_path / "work")

    assert all(summary["checks"].values()), [
        name for name, ok in summary["checks"].items() if not ok]
    assert summary["schema_before"] == 1 and summary["schema_after"] == 2
    assert summary["counts"] == {"jobs": 2, "attempts": 2, "job_tombstones": 1}
    assert summary["jobs_readable_by_previous_release"] == 2
    # Источник не тронут: ни содержимым, ни служебными файлами WAL.
    assert tool.sha256_file(snapshot) == before
    assert not snapshot.with_name(snapshot.name + "-wal").exists()
    assert not snapshot.with_name(snapshot.name + "-shm").exists()


def test_cli_passes_and_prints_no_rows(tmp_path, previous_tree):
    """Ни в выводе, ни в отчёте, ни в самой сводке не должно быть строк баз.

    Отчёт проверяется отдельно от вывода: дайджесты печатаются только в JSON,
    и поломка «дайджест заменён текстом строк» видна именно там. Поймано
    намеренной поломкой: тест, смотревший только stdout, её пропускал."""
    _schema_1(tmp_path / "snapshots" / "agropipe-server-b.sqlite3")
    report = tmp_path / "report.json"
    code, output = _run(tmp_path, "--expect", "agropipe-server-b", "--json", str(report))
    assert code == 0, output
    assert "ИТОГ: PASS" in output
    assert ROW_MARKER not in output
    assert "signed" not in output
    assert ROW_MARKER not in report.read_text(encoding="utf-8")


def test_summary_carries_digests_not_rows(tmp_path, previous_tree):
    snapshot = _schema_1(tmp_path / "snapshots" / "agropipe-server-b.sqlite3")
    summary = tool.check_snapshot(snapshot, previous_tree, tmp_path / "work")
    serialized = json.dumps(summary, ensure_ascii=False)
    assert ROW_MARKER not in serialized
    for digest in summary["digests_before"].values():
        assert len(digest) == 64 and all(c in "0123456789abcdef" for c in digest)


def test_migration_touches_only_the_disposable_copy(tmp_path, previous_tree):
    snapshot = _schema_1(tmp_path / "snapshots" / "agropipe-server-b.sqlite3")
    tool.check_snapshot(snapshot, previous_tree, tmp_path / "work")
    # Снимок остался схемы 1, миграированная копия живёт в рабочем каталоге.
    assert tool.inspect(snapshot)["user_version"] == 1
    migrated = tmp_path / "work" / snapshot.stem / "migrate.sqlite3"
    assert tool.inspect(migrated)["user_version"] == 2


# -------------------------------------------------------------- отрицательные

def test_schema_2_snapshot_is_held(tmp_path, previous_tree):
    """Уже миграированный снимок не является точкой откатa."""
    snapshot = _schema_2(tmp_path / "snapshots" / "agropipe-server-b.sqlite3")
    summary = tool.check_snapshot(snapshot, previous_tree, tmp_path / "work")
    assert summary["checks"]["user_version снимка = 1"] is False
    assert summary["checks"]["восстановленный снимок: схема 1"] is False
    assert summary["checks"]["предыдущий релиз открывает и читает восстановленную базу"] is False
    assert any("уже миграирован" in note for note in summary["notes"])


def test_snapshot_with_hot_wal_is_held(tmp_path, previous_tree):
    """Снимок, снятый копированием при живом WAL, несогласован: это HOLD.

    Поймано на собственной фикстуре: `user_version` остался в `-wal`, а копия
    одного файла показала схему 1 вместо 2. Ровно то, от чего инструмент
    страхует требованием онлайн-бэкапа."""
    snapshot = _schema_1(tmp_path / "snapshots" / "agropipe-server-b.sqlite3")
    tool.SQLiteBJobStore(snapshot).initialize()   # оставляет -wal рядом
    assert snapshot.with_name(snapshot.name + "-wal").exists()

    summary = tool.check_snapshot(snapshot, previous_tree, tmp_path / "work")

    assert summary["checks"]["снимок без горячих -wal/-shm"] is False
    assert any("онлайн-бэкапом" in note for note in summary["notes"])


def test_corrupt_snapshot_is_held_without_traceback(tmp_path, previous_tree):
    snapshot = tmp_path / "snapshots" / "agropipe-server-b.sqlite3"
    snapshot.parent.mkdir(parents=True)
    snapshot.write_bytes(b"SQLite format 3\x00" + b"\x7f" * 512)
    before = tool.sha256_file(snapshot)

    summary = tool.check_snapshot(snapshot, previous_tree, tmp_path / "work")

    assert summary["checks"]["integrity_check снимка ok"] is False
    assert any("не читается как база" in note for note in summary["notes"])
    assert summary["checks"]["sha256 снимка не изменился"] is True
    assert tool.sha256_file(snapshot) == before


def test_readable_snapshot_with_bad_integrity_is_held(tmp_path, previous_tree, monkeypatch):
    """База открывается, но целостность не `ok` – это HOLD.

    Повреждённый файл идёт отдельной, ранней ветвью, поэтому сопоставление
    `integrity_check == "ok"` этой ветвью не проверяется. Подменяю отчёт
    осмотра, а не порчу байты: нужен детерминированный случай именно на эту
    строку. Поймано намеренной поломкой «целостность принимается любой»."""
    snapshot = _schema_1(tmp_path / "snapshots" / "agropipe-server-b.sqlite3")
    real = tool.inspect

    def with_bad_integrity(database: Path) -> dict:
        report = real(database)
        if database.name == "inspect.sqlite3":
            report = dict(report, integrity_check="*** in database main\nrow 1 missing from index")
        return report

    monkeypatch.setattr(tool, "inspect", with_bad_integrity)
    summary = tool.check_snapshot(snapshot, previous_tree, tmp_path / "work")
    assert summary["checks"]["integrity_check снимка ok"] is False
    assert summary["checks"]["quick_check снимка ok"] is True


def test_missing_snapshot_directory_is_rejected(tmp_path):
    code, output = _run(tmp_path, snapshots="нет-такого-каталога")
    assert code == 2 and "каталог снимков не найден" in output


def test_directory_without_snapshots_is_rejected(tmp_path):
    (tmp_path / "snapshots").mkdir()
    code, output = _run(tmp_path)
    assert code == 2 and "нет файлов *.sqlite3" in output


@pytest.mark.parametrize("work_name", ["snapshots", "snapshots/work"])
def test_source_and_output_overlap_is_rejected(tmp_path, work_name):
    _schema_1(tmp_path / "snapshots" / "agropipe-server-b.sqlite3")
    with pytest.raises(tool.UnsafeInput, match="пересекаются"):
        tool.validate_paths(tmp_path / "snapshots", tmp_path / work_name)


def test_snapshot_directory_inside_work_is_rejected(tmp_path):
    _schema_1(tmp_path / "work" / "snapshots" / "agropipe-server-b.sqlite3")
    with pytest.raises(tool.UnsafeInput, match="пересекаются"):
        tool.validate_paths(tmp_path / "work" / "snapshots", tmp_path / "work")


def test_symlinked_snapshot_is_rejected(tmp_path):
    real = _schema_1(tmp_path / "real" / "agropipe-server-b.sqlite3")
    snapshots = tmp_path / "snapshots"
    snapshots.mkdir()
    (snapshots / "agropipe-server-b.sqlite3").symlink_to(real)
    with pytest.raises(tool.UnsafeInput, match="является ссылкой"):
        tool.validate_paths(snapshots, tmp_path / "work")


def test_hard_link_alias_between_snapshots_is_rejected(tmp_path):
    snapshots = tmp_path / "snapshots"
    first = _schema_1(snapshots / "agropipe-server-b.sqlite3")
    (snapshots / "agropipe-server-b-anthropic-test.sqlite3").hardlink_to(first)
    with pytest.raises(tool.UnsafeInput, match="один и тот же файл"):
        tool.validate_paths(snapshots, tmp_path / "work")


def test_work_directory_holding_the_snapshot_file_is_rejected(tmp_path):
    first = _schema_1(tmp_path / "snapshots" / "agropipe-server-b.sqlite3")
    work = tmp_path / "work"
    work.mkdir()
    (work / "copy.sqlite3").hardlink_to(first)
    with pytest.raises(tool.UnsafeInput, match="тот же файл, что снимок"):
        tool.validate_paths(tmp_path / "snapshots", work)


def test_failed_restoration_is_held(tmp_path, previous_tree, monkeypatch):
    """Если предыдущий релиз не открывает восстановленную базу – это HOLD."""
    snapshot = _schema_1(tmp_path / "snapshots" / "agropipe-server-b.sqlite3")
    real = tool.previous_release_open

    def refuse(tree: Path, database: Path) -> dict:
        if database.name == "restore.sqlite3":
            return {"ok": False, "error": "ProtocolError", "message": "restore unreadable"}
        return real(tree, database)

    monkeypatch.setattr(tool, "previous_release_open", refuse)
    summary = tool.check_snapshot(snapshot, previous_tree, tmp_path / "work")
    assert summary["checks"]["предыдущий релиз открывает и читает восстановленную базу"] is False
    assert summary["checks"]["восстановленный снимок: отпечаток тот же"] is True


def test_incomplete_profile_coverage_is_held(tmp_path, previous_tree):
    _schema_1(tmp_path / "snapshots" / "agropipe-server-b.sqlite3")
    code, output = _run(tmp_path, "--expect", "agropipe-server-b",
                        "--expect", "anthropic-test")
    assert code == 1
    assert "снимок профиля «anthropic-test» присутствует" in output
    assert "ИТОГ: HOLD" in output


def test_preservation_failure_is_held(tmp_path, previous_tree, monkeypatch):
    """Если миграция изменит строки, сверка отпечатков обязана это заметить."""
    snapshot = _schema_1(tmp_path / "snapshots" / "agropipe-server-b.sqlite3")
    real = tool.migrate

    def migrate_and_damage(database: Path) -> dict:
        result = real(database)
        connection = sqlite3.connect(database)
        with connection:
            connection.execute("DELETE FROM attempts")
        connection.close()
        return result

    monkeypatch.setattr(tool, "migrate", migrate_and_damage)
    summary = tool.check_snapshot(snapshot, previous_tree, tmp_path / "work")
    assert summary["checks"]["attempts: строки сохранены"] is False
    assert summary["checks"]["jobs: строки сохранены"] is True


def test_digest_depends_on_signed_result_bytes(tmp_path):
    """Отпечаток обязан ломаться от подмены подписанного результата."""
    first = _schema_1(tmp_path / "a" / "db.sqlite3")
    second = _schema_1(tmp_path / "b" / "db.sqlite3")
    connection = sqlite3.connect(second)
    with connection:
        connection.execute("UPDATE jobs SET signed_result=? WHERE rowid=1", (b"tampered",))
    connection.close()
    assert tool.inspect(first)["digests"]["signed_results"] != \
        tool.inspect(second)["digests"]["signed_results"]
    assert hashlib.sha256(first.read_bytes()).hexdigest() != \
        hashlib.sha256(second.read_bytes()).hexdigest()
