"""Offline proof that a separate release reuses one canonical A state root."""

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest
from dotenv import dotenv_values

from runtime_paths import bot_env_path, configured_path
from state_atomicity import atomic_update_json, atomic_write_text


pytestmark = pytest.mark.fast
ROOT = Path(__file__).resolve().parent.parent
OVERRIDES = (
    "AGROPIPE_BOT_ENV_FILE", "AGROPIPE_CASES_DIR", "AGROPIPE_HEARTBEAT_PATH",
    "AGROPIPE_HEARTBEAT_STALE_MARKER", "AGROPIPE_GEO_CACHE_PATH",
)


def _probe(env):
    code = """
import json
from pathlib import Path
import intake, geo, dashboard.config as dashboard
from runtime_paths import bot_env_path
print(json.dumps({
    'dotenv': str(bot_env_path(Path(intake.__file__).parent)),
    'dashboard_dotenv': str(dashboard._BOT_ENV_PATH),
    'cases': str(intake.CASES_DIR),
    'heartbeat': str(intake.HEARTBEAT_PATH),
    'stale': str(intake._HEARTBEAT_STALE_MARKER),
    'disk': str(intake.CASES_DIR.parent / '.disk_low_notified'),
    'geo': str(geo.CACHE_PATH),
    'dashboard_cases': str(dashboard.CASES_DIR),
    'dashboard_ingress': str(dashboard.INGRESS_DB_PATH),
}))
"""
    output = subprocess.check_output(
        [sys.executable, "-B", "-c", code], cwd=ROOT, env=env, text=True)
    return json.loads(output)


def test_defaults_match_frozen_v5_paths():
    env = os.environ.copy()
    for name in OVERRIDES:
        env.pop(name, None)
    for name in ("AGROPIPE_STATE_DIR", "AGROPIPE_INGRESS_DB"):
        env.pop(name, None)
    paths = _probe(env)
    assert paths["dotenv"] == paths["dashboard_dotenv"] == str(ROOT / ".env")
    assert paths["cases"] == paths["dashboard_cases"] == str(ROOT / "cases")
    assert paths["heartbeat"] == str(ROOT / "heartbeat.txt")
    assert paths["stale"] == str(ROOT / ".heartbeat_stale_notified")
    assert paths["disk"] == str(ROOT / ".disk_low_notified")
    assert paths["geo"] == str(ROOT / "geo_cache.json")


def test_absolute_projection_reuses_canonical_state_without_writing_release(tmp_path, monkeypatch):
    canonical = tmp_path / "v5"
    release = tmp_path / "r10-1-release"
    canonical.mkdir()
    release.mkdir()
    cases = canonical / "cases"
    state = canonical / ".state"
    cases.mkdir(mode=0o700)
    state.mkdir(mode=0o700)
    protected = canonical / ".env"
    protected.write_text("MAX_BOT_TOKEN=offline-secret\nOWNER_USER_ID=123\n")
    protected.chmod(0o600)
    ingress = state / "webhook_ingress.sqlite3"
    with sqlite3.connect(ingress) as db:
        db.execute("CREATE TABLE sentinel (value TEXT)")
        db.execute("INSERT INTO sentinel VALUES ('existing')")
    ingress_inode = ingress.stat().st_ino
    env = os.environ.copy()
    env.update({
        "AGROPIPE_BOT_ENV_FILE": str(protected),
        "AGROPIPE_CASES_DIR": str(cases),
        "AGROPIPE_HEARTBEAT_PATH": str(canonical / "heartbeat.txt"),
        "AGROPIPE_HEARTBEAT_STALE_MARKER": str(canonical / ".heartbeat_stale_notified"),
        "AGROPIPE_GEO_CACHE_PATH": str(canonical / "geo_cache.json"),
        "AGROPIPE_STATE_DIR": str(state),
        "AGROPIPE_INGRESS_DB": str(ingress),
    })
    paths = _probe(env)
    assert paths["dotenv"] == paths["dashboard_dotenv"] == str(protected)
    assert paths["cases"] == paths["dashboard_cases"] == str(cases)
    assert paths["heartbeat"] == str(canonical / "heartbeat.txt")
    assert paths["stale"] == str(canonical / ".heartbeat_stale_notified")
    assert paths["disk"] == str(canonical / ".disk_low_notified")
    assert paths["geo"] == str(canonical / "geo_cache.json")
    assert paths["dashboard_ingress"] == str(ingress)
    monkeypatch.setenv("AGROPIPE_BOT_ENV_FILE", str(protected))
    assert dotenv_values(bot_env_path(release))["MAX_BOT_TOKEN"] == "offline-secret"
    atomic_write_text(Path(paths["heartbeat"]), "offline")
    atomic_update_json(Path(paths["geo"]), lambda _: {"cached": True}, default={})
    assert (canonical / "heartbeat.txt").read_text() == "offline"
    assert json.loads((canonical / "geo_cache.json").read_text()) == {"cached": True}
    assert list(release.iterdir()) == []
    with sqlite3.connect(f"file:{ingress}?mode=ro", uri=True) as db:
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert db.execute("SELECT value FROM sentinel").fetchone()[0] == "existing"
    assert ingress.stat().st_ino == ingress_inode
    # V5 still points at these same files after a rollback; no migration exists.
    assert (canonical / "cases") == cases and (canonical / ".state") == state


def test_overrides_require_absolute_paths(monkeypatch):
    monkeypatch.setenv("AGROPIPE_CASES_DIR", "relative/cases")
    with pytest.raises(ValueError, match="absolute"):
        configured_path("AGROPIPE_CASES_DIR", ROOT / "cases")
