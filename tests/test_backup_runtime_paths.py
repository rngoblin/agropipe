"""Post-delivery backups must follow the canonical case tree, not the release."""

from __future__ import annotations

import os
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

import backup_cases


def test_default_case_path_is_preserved(tmp_path, monkeypatch):
    cases = tmp_path / "cases"
    cases.mkdir()
    monkeypatch.delenv("AGROPIPE_CASES_DIR", raising=False)
    monkeypatch.setattr(backup_cases, "CASES_DIR", cases)
    assert backup_cases._cases_dir() == cases
    assert backup_cases._last_success_marker("default").parent == tmp_path


def test_immutable_release_uses_canonical_cases_and_markers(tmp_path, monkeypatch):
    release = tmp_path / "immutable-release"
    release.mkdir()
    canonical = tmp_path / "runtime" / "cases"
    canonical.mkdir(parents=True)
    canonical.chmod(0o700)
    (canonical / "case_001").mkdir()
    (canonical / "case_001" / "evidence.txt").write_text("test evidence")
    monkeypatch.chdir(release)
    monkeypatch.setattr(backup_cases, "CASES_DIR", release / "cases")
    monkeypatch.setattr(backup_cases, "MIRROR_ROOT", tmp_path / "mirror")
    monkeypatch.setenv("AGROPIPE_CASES_DIR", str(canonical))

    code, outcomes = backup_cases.run_once(
        [backup_cases.Destination("manual", "local", tmp_path / "destination")]
    )
    assert code == 0 and outcomes == {"manual": True}
    assert backup_cases._last_success_marker("manual").parent == canonical.parent
    assert not (release / "cases").exists()
    assert not list(release.glob(".backup_state_*"))
    archives = list((tmp_path / "destination").glob("cases_*.tar.gz"))
    assert len(archives) == 1
    with tarfile.open(archives[0]) as archive:
        assert "cases/case_001/evidence.txt" in archive.getnames()


def test_missing_cases_and_symlink_escape_fail_before_staging(tmp_path, monkeypatch):
    mirror = tmp_path / "mirror"
    monkeypatch.setattr(backup_cases, "MIRROR_ROOT", mirror)
    monkeypatch.setenv("AGROPIPE_CASES_DIR", str(tmp_path / "missing"))
    with pytest.raises(FileNotFoundError):
        backup_cases.run_once([])
    assert not mirror.exists()

    canonical = tmp_path / "canonical"
    canonical.mkdir()
    canonical.chmod(0o700)
    link = tmp_path / "case-link"
    link.symlink_to(canonical, target_is_directory=True)
    monkeypatch.setenv("AGROPIPE_CASES_DIR", str(link))
    with pytest.raises(ValueError, match="canonical"):
        backup_cases.run_once([])
    assert not mirror.exists()

    monkeypatch.setenv("AGROPIPE_CASES_DIR", "relative/cases")
    with pytest.raises(ValueError, match="absolute"):
        backup_cases.run_once([])
    assert not mirror.exists()

    monkeypatch.setenv("AGROPIPE_CASES_DIR", str(canonical))
    canonical.chmod(0o755)
    with pytest.raises(PermissionError, match="private"):
        backup_cases.run_once([])
    assert not mirror.exists()


def test_case_permission_failure_and_destination_failure_are_normal_exceptions(
    tmp_path, monkeypatch,
):
    cases = tmp_path / "cases"
    cases.mkdir()
    cases.chmod(0o700)
    monkeypatch.setenv("AGROPIPE_CASES_DIR", str(cases))
    original_access = os.access
    monkeypatch.setattr(
        backup_cases.os, "access",
        lambda path, mode: False if Path(path) == cases else original_access(path, mode),
    )
    with pytest.raises(PermissionError):
        backup_cases.make_snapshot(tmp_path / "destination")

    monkeypatch.setattr(backup_cases.os, "access", original_access)
    monkeypatch.setattr(backup_cases, "MIRROR_ROOT", tmp_path / "mirror")
    monkeypatch.setattr(backup_cases, "push_local", lambda *_: (_ for _ in ()).throw(PermissionError("read only")))
    monkeypatch.setattr(backup_cases, "_notify_owner", lambda *_: None)
    code, outcomes = backup_cases.run_once(
        [backup_cases.Destination("manual", "local", tmp_path / "destination")]
    )
    assert code == 1 and outcomes == {"manual": False}


def test_standalone_cli_preserves_exit_codes(tmp_path):
    script = Path(backup_cases.__file__)
    env = {**os.environ, "AGROPIPE_CASES_DIR": str(tmp_path / "missing")}
    command = [sys.executable, str(script), "--dest", str(tmp_path / "destination")]
    failure = subprocess.run(command, env=env, capture_output=True, text=True)
    assert failure.returncode == 1
    assert "backup failed" in failure.stderr

    cases = tmp_path / "cases"
    cases.mkdir()
    cases.chmod(0o700)
    (cases / "case_001").mkdir()
    env["AGROPIPE_CASES_DIR"] = str(cases)
    success = subprocess.run(command, env=env, capture_output=True, text=True)
    assert success.returncode == 0, success.stderr
    assert "назначение manual: OK" in success.stdout

    bad_config = tmp_path / "bad-backup.yaml"
    bad_config.write_text("destinations:\n  - name: bad\n    kind: unknown\n")
    rejected = subprocess.run(
        [sys.executable, str(script), "--config", str(bad_config)],
        env=env, capture_output=True, text=True,
    )
    assert rejected.returncode == 1
    assert "backup failed" in rejected.stderr
