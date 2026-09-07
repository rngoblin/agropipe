from __future__ import annotations

import json
import tarfile
import threading
from datetime import datetime
from pathlib import Path

import backup_cases
import case_state
import verify_backup
from state_atomicity import atomic_update_json, atomic_write_json, temporary_path_for


def test_snapshot_and_manifest_observe_one_locked_revision(tmp_path, monkeypatch):
    cases_root = tmp_path / "cases"
    case_dir = cases_root / "probe"
    case_dir.mkdir(parents=True)
    meta = case_dir / "meta.json"
    atomic_write_json(meta, {"revision": 0})
    monkeypatch.setattr(backup_cases, "CASES_DIR", cases_root)
    destination = tmp_path / "backup"
    stop = threading.Event()

    def writer():
        while not stop.is_set():
            atomic_update_json(
                meta,
                lambda current: {"revision": current["revision"] + 1},
                default={"revision": 0},
            )

    thread = threading.Thread(target=writer)
    thread.start()
    try:
        archive = backup_cases.make_snapshot(
            destination, now=datetime(2026, 9, 7, 10, 0, 0)
        )
    finally:
        stop.set()
        thread.join(timeout=5)

    assert archive.is_file()
    assert verify_backup.verify(destination)
    with tarfile.open(archive, "r:gz") as tar:
        payload = json.loads(tar.extractfile("cases/probe/meta.json").read())
    assert isinstance(payload["revision"], int)


def test_snapshot_skips_interrupted_mutation_and_atomic_temporary(
    tmp_path, monkeypatch
):
    cases_root = tmp_path / "cases"
    committed = cases_root / "committed"
    interrupted = cases_root / "interrupted"
    committed.mkdir(parents=True)
    interrupted.mkdir()
    atomic_write_json(committed / "meta.json", {"ok": True})
    atomic_write_json(interrupted / "meta.json", {"ok": False})
    case_state.begin_case_mutation(interrupted, "append_material")
    abandoned = temporary_path_for(committed / "other.json")
    abandoned.write_text("partial", encoding="utf-8")
    monkeypatch.setattr(backup_cases, "CASES_DIR", cases_root)

    archive = backup_cases.make_snapshot(
        tmp_path / "backup", now=datetime(2026, 9, 7, 10, 1, 0)
    )

    with tarfile.open(archive, "r:gz") as tar:
        names = set(tar.getnames())
    assert "cases/committed/meta.json" in names
    assert not any(name.startswith("cases/interrupted") for name in names)
    assert not any(abandoned.name in name for name in names)
