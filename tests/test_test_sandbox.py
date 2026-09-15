"""Тесты не пишут в настоящее состояние репозитория (.state, маркеры в корне).

Найдено 2026-09-15: три теста test_owner_test_e2e.py дописывали
dashboard_config.AUDIT_LOG_PATH = <repo>/.state/dashboard_audit.jsonl (путь
вычислялся при импорте), CHECK_bot_draft.py через intake._housekeeping_once
трогал <repo>/.disk_low_notified (путь от intake.HERE). Защитный снимок
conftest.py .state не охранял.

Проверки не пишут в репозиторий: пути сверяются, запись маркера перехватывается.
"""
from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path

import pytest

import dashboard.config as dashboard_config
import intake


REPO = Path(__file__).resolve().parent.parent
DASHBOARD_WRITABLE_PATHS = (
    "STATE_DIR",
    "INGRESS_DB_PATH",
    "AUDIT_LOG_PATH",
    "OFFHOST_BACKUP_STATUS_PATH",
    "THUMB_CACHE_DIR",
    "WEBHOOK_LOG_PATH",
    "HEARTBEAT_PATH",
)


def _under(path: Path, root: Path) -> bool:
    path, root = Path(path).resolve(), Path(root).resolve()
    return path == root or root in path.parents


@pytest.mark.fast
@pytest.mark.parametrize("name", DASHBOARD_WRITABLE_PATHS)
def test_dashboard_writable_paths_point_into_test_directory(tmp_path, name):
    value = getattr(dashboard_config, name)
    assert _under(value, tmp_path), f"dashboard.config.{name} = {value} вне каталога теста"
    assert not _under(value, REPO), f"dashboard.config.{name} = {value} внутри репозитория"


@pytest.mark.fast
def test_housekeeping_disk_marker_follows_cases_dir(tmp_path, monkeypatch):
    cases = tmp_path / "cases"
    cases.mkdir()
    monkeypatch.setattr(intake, "CASES_DIR", cases)
    touched: list[Path] = []
    monkeypatch.setattr(intake, "atomic_unlink", lambda path, *a, **k: touched.append(Path(path)))
    monkeypatch.setattr(intake, "atomic_write_text", lambda path, *a, **k: touched.append(Path(path)))

    async def silent_notify(*args, **kwargs):
        return None

    monkeypatch.setattr(intake, "notify_owner", silent_notify)
    for free in (10**12, 0):
        monkeypatch.setattr(intake.shutil, "disk_usage",
                            lambda path, free=free: type("Usage", (), {"free": free, "total": 10**12})())
        asyncio.run(intake._housekeeping_once(None, lambda *a, **k: None))

    markers = [path for path in touched if path.name == ".disk_low_notified"]
    assert markers, touched
    assert all(_under(path, tmp_path) for path in markers), markers


@pytest.mark.fast
def test_safety_guard_protects_repo_state_directory(tmp_path):
    spec = importlib.util.spec_from_file_location("_conftest_under_test", Path(__file__).with_name("conftest.py"))
    conftest = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(conftest)

    assert REPO / ".state" in conftest.PROTECTED_PATHS

    state = tmp_path / "state"
    (state / "sub").mkdir(parents=True)
    journal = state / "sub" / "journal.jsonl"
    journal.write_text("{}\n", encoding="utf-8")
    before = conftest._snapshot_path(state)
    with journal.open("a", encoding="utf-8") as stream:
        stream.write("{}\n")
    assert conftest._snapshot_path(state) != before


@pytest.mark.fast
def test_service_runtime_root_satisfies_server_b_path_rules(service_runtime_root):
    """Каталог, который тесты подсовывают Server B, проходит те же правила, что
    служба применяет к каталогу с ключами: вся цепочка предков без записи для
    группы и остальных, сам каталог 0700. На раннере GitHub /tmp имеет 1777 –
    корень внутри tmp_path правило не проходит (найдено 2026-09-15, 9 падений)."""
    from server_boundary import b_service
    import stat

    b_service._validate_parent(service_runtime_root / "server-b.env", "AGROPIPE_B_ENV_FILE")
    assert stat.S_IMODE(service_runtime_root.stat().st_mode) == 0o700
