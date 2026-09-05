#!/usr/bin/env python3
"""Проверка восстановления: последний снапшот cases/ разворачивается во
временную папку и сверяется с манифестом, записанным в момент создания
этого же снапшота – не с текущим cases/ (он мог уже измениться). Бэкап,
из которого ни разу не восстанавливали, бэкапом не является.

    .venv/bin/python verify_backup.py [--dest DIR]
    .venv/bin/python verify_backup.py --name server   # назначение из backup_config.yaml

--name резолвит назначение по имени из backup_config.yaml: для kind=local
проверяет папку напрямую, для kind=rsync сначала тянет актуальный снапшот
с удалённой машины во временную папку (rsync pull), а уже потом сверяет –
так же честно, как для локального назначения, а не по локальному зеркалу,
которое могло разойтись с тем, что реально лежит на той стороне.

Код возврата 0 – манифест сошёлся, снапшот пригоден для восстановления.
Код возврата 1 – расхождение, битый архив или снапшотов нет вовсе.

Ручное восстановление из архива – RUNBOOK.md, раздел «Резервная копия cases/».
"""
import argparse
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

from backup_cases import CONFIG_PATH, DEFAULT_DEST, load_destinations, manifest_text


def latest_snapshot(dest: Path) -> Path | None:
    archives = sorted(dest.glob("cases_*.tar.gz"))
    return archives[-1] if archives else None


def verify(dest: Path) -> bool:
    archive = latest_snapshot(dest)
    if archive is None:
        print(f"нет ни одного снапшота в {dest}")
        return False

    manifest_path = archive.with_name(archive.name.removesuffix(".tar.gz") + ".manifest.sha256")
    if not manifest_path.is_file():
        print(f"нет манифеста для {archive.name} ({manifest_path.name}) – сверить не с чем")
        return False
    expected = manifest_path.read_text(encoding="utf-8")

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        try:
            with tarfile.open(archive, "r:gz") as tar:
                tar.extractall(tmp_path, filter="data")
        except tarfile.TarError as e:
            print(f"архив {archive.name} повреждён, не распаковывается: {e}")
            return False

        extracted_cases = tmp_path / "cases"
        if not extracted_cases.is_dir():
            print(f"в архиве {archive.name} нет папки cases/ – собран неверно")
            return False
        actual = manifest_text(extracted_cases)

    if actual != expected:
        exp_lines, act_lines = set(expected.splitlines()), set(actual.splitlines())
        print(f"РАСХОЖДЕНИЕ: {archive.name} не совпадает с собственным манифестом")
        for line in sorted(exp_lines - act_lines):
            print(f"  отсутствует после распаковки: {line}")
        for line in sorted(act_lines - exp_lines):
            print(f"  лишнее или изменившееся: {line}")
        return False

    n_files = len([ln for ln in expected.splitlines() if ln.strip()])
    print(f"OK: {archive.name} восстанавливается корректно, {n_files} файлов, манифест совпадает")
    return True


def verify_by_name(name: str, config_path: Path = CONFIG_PATH) -> bool:
    destinations, _exclude = load_destinations(config_path)
    matches = [d for d in destinations if d.name == name]
    if not matches:
        names = ", ".join(d.name for d in destinations)
        print(f"назначения {name!r} нет в {config_path} (есть: {names})")
        return False
    dest = matches[0]
    if dest.kind == "local":
        return verify(dest.path)

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        try:
            subprocess.run(["rsync", "-az", f"{dest.ssh_host}:{dest.path}/", f"{tmp_path}/"],
                           check=True, timeout=120, capture_output=True, text=True)
        except subprocess.CalledProcessError as e:
            print(f"не удалось забрать снапшот с {dest.ssh_host}:{dest.path}: {e.stderr}")
            return False
        except subprocess.TimeoutExpired:
            print(f"таймаут rsync с {dest.ssh_host}:{dest.path}")
            return False
        return verify(tmp_path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--dest", type=Path, help="проверить конкретную локальную папку")
    group.add_argument("--name", help="проверить назначение по имени из backup_config.yaml")
    parser.add_argument("--config", type=Path, default=CONFIG_PATH)
    args = parser.parse_args()

    if args.name:
        ok = verify_by_name(args.name, args.config)
    else:
        ok = verify(args.dest or DEFAULT_DEST)
    sys.exit(0 if ok else 1)
