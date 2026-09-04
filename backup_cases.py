#!/usr/bin/env python3
"""Снапшот cases/ на отдельный том, вне рабочей копии.

    .venv/bin/python backup_cases.py [--dest DIR]

cases/ нарочно вне git (CLAUDE.md – персональные данные и фото чужих полей
не должны попадать в историю коммитов), а значит у неё вообще нет бэкапа
кроме этого. Найдено больно (TASK_polish_queue.md, находка вне очереди,
04.09.2026): адверсарная проверка предохранителя тестовой изоляции на
секунду отключила защиту и удалила cases/nut_saratov насовсем – уцелел
только потому, что этот конкретный демо-кейс случайно дублировался как
фикстура рендера в другом месте репозитория. У боевого кейса клиента
такого дубля не будет.

Запускать по расписанию (cron, раз в час) и сразу после каждого SENT –
intake.py._deliver_once вызывает run_once() в фоновом потоке, заявка,
дошедшая до клиента, должна пережить что угодно. DEFAULT_DEST – вне
HERE (репозитория) специально: `rm -rf` рабочей папки не должен забирать
архив с собой.

Хранение: все снапшоты младше 24 часов – всегда; старше суток и младше
двух недель – один снапшот на календарный день (самый ранний в пределах
дня); старше двух недель – удаляется. Ротация запускается при каждом
вызове, отдельного крон-задания под неё не нужно.

Рядом с каждым архивом – .manifest.sha256 (sha256 каждого файла на момент
снятия снапшота): verify_backup.py сверяет распакованный архив именно с
этим манифестом, не с текущим cases/ (который к моменту проверки мог уже
измениться) – так проверка восстановления не зависит от того, когда её
запустили относительно самого бэкапа.
"""
import argparse
import hashlib
import sys
import tarfile
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
CASES_DIR = HERE / "cases"
DEFAULT_DEST = Path.home() / "backups" / "agropipe_cases"

HOURLY_WINDOW_HOURS = 24
DAILY_RETENTION_DAYS = 14

_TS_FORMAT = "%Y-%m-%d_%H%M%S"


def _stamp(now: datetime) -> str:
    return now.strftime(_TS_FORMAT)


def _archive_time(archive: Path) -> datetime | None:
    ts_str = archive.name.removeprefix("cases_").removesuffix(".tar.gz")
    try:
        return datetime.strptime(ts_str, _TS_FORMAT)
    except ValueError:
        return None


def _manifest_path(archive: Path) -> Path:
    return archive.with_name(archive.name.removesuffix(".tar.gz") + ".manifest.sha256")


def manifest_text(cases_dir: Path) -> str:
    """sha256 каждого файла, путь – относительно родителя cases_dir (не
    самого cases_dir), чтобы формат совпадал что для оригинала (HERE/cases),
    что для распакованного архива (tmp/cases) – сравнение текстом, без
    знания об абсолютных путях по обе стороны."""
    lines = []
    for p in sorted(cases_dir.rglob("*")):
        if p.is_file():
            digest = hashlib.sha256(p.read_bytes()).hexdigest()
            lines.append(f"{digest}  {p.relative_to(cases_dir.parent).as_posix()}")
    return "\n".join(lines) + ("\n" if lines else "")


def make_snapshot(dest: Path, now: datetime | None = None) -> Path:
    now = now or datetime.now()
    if not CASES_DIR.is_dir():
        sys.exit(f"нет {CASES_DIR}, снимать нечего")
    dest.mkdir(parents=True, exist_ok=True)
    stamp = _stamp(now)
    archive = dest / f"cases_{stamp}.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(CASES_DIR, arcname="cases")
    _manifest_path(archive).write_text(manifest_text(CASES_DIR), encoding="utf-8")
    return archive


def _delete_snapshot(archive: Path) -> None:
    archive.unlink(missing_ok=True)
    _manifest_path(archive).unlink(missing_ok=True)


def rotate(dest: Path, now: datetime | None = None) -> None:
    now = now or datetime.now()
    entries: list[tuple[datetime, Path]] = []
    for archive in dest.glob("cases_*.tar.gz"):
        ts = _archive_time(archive)
        if ts is not None:
            entries.append((ts, archive))
    entries.sort()

    kept_daily: dict[str, tuple[datetime, Path]] = {}
    for ts, archive in entries:
        age = now - ts
        if age <= timedelta(hours=HOURLY_WINDOW_HOURS):
            continue  # моложе суток – хранится всегда
        if age > timedelta(days=DAILY_RETENTION_DAYS):
            _delete_snapshot(archive)
            continue
        day_key = ts.strftime("%Y-%m-%d")
        prev = kept_daily.get(day_key)
        if prev is None or ts < prev[0]:
            if prev is not None:
                _delete_snapshot(prev[1])
            kept_daily[day_key] = (ts, archive)
        else:
            _delete_snapshot(archive)


def run_once(dest: Path | None = None) -> Path:
    dest = dest or DEFAULT_DEST
    archive = make_snapshot(dest)
    rotate(dest)
    return archive


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--dest", type=Path, default=DEFAULT_DEST)
    args = parser.parse_args()
    result = run_once(args.dest)
    print(f"снапшот: {result}")
