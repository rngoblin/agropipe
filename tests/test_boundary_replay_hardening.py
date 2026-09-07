from __future__ import annotations

import concurrent.futures
from datetime import datetime, timedelta, timezone

import pytest

from server_boundary.errors import ReplayRejected
from server_boundary.replay import ReplayDisposition, SQLiteReplayStore


NOW = datetime(2026, 9, 7, 12, 0, tzinfo=timezone.utc)


def _begin(
    store: SQLiteReplayStore,
    *,
    direction: str = "a_to_b",
    nonce: str = "nonce_" + "1" * 32,
    envelope_sha256: str = "sha256:" + "a" * 64,
    key_id: str = "key-current",
    expires_at: datetime | None = None,
):
    return store.begin(
        direction=direction,
        nonce=nonce,
        envelope_sha256=envelope_sha256,
        payload_sha256="sha256:" + "b" * 64,
        key_id=key_id,
        issued_at=NOW,
        expires_at=expires_at or NOW + timedelta(minutes=5),
        now=NOW,
    )


def test_first_nonce_exact_retry_and_restart_are_durable(tmp_path):
    path = tmp_path / "replay.sqlite3"
    store = SQLiteReplayStore(path)
    assert _begin(store) == ReplayDisposition.NEW
    store.mark_accepted(
        direction="a_to_b",
        nonce="nonce_" + "1" * 32,
        envelope_sha256="sha256:" + "a" * 64,
        now=NOW,
    )
    assert _begin(store) == ReplayDisposition.ACCEPTED_EXACT
    restarted = SQLiteReplayStore(path)
    assert _begin(restarted) == ReplayDisposition.ACCEPTED_EXACT
    assert restarted.count() == 1


def test_same_nonce_modified_envelope_and_key_rotation_fail_closed(tmp_path):
    store = SQLiteReplayStore(tmp_path / "replay.sqlite3")
    assert _begin(store, key_id="key-old") == ReplayDisposition.NEW
    with pytest.raises(ReplayRejected, match="REPLAY_REJECTED"):
        _begin(
            store,
            envelope_sha256="sha256:" + "c" * 64,
            key_id="key-new",
        )


def test_pending_exact_is_distinct_from_conflicting_replay(tmp_path):
    store = SQLiteReplayStore(tmp_path / "replay.sqlite3")
    assert _begin(store) == ReplayDisposition.NEW
    assert _begin(store) == ReplayDisposition.PENDING_EXACT
    with pytest.raises(ReplayRejected):
        _begin(store, envelope_sha256="sha256:" + "d" * 64)


def test_nonce_namespace_is_separated_by_direction(tmp_path):
    store = SQLiteReplayStore(tmp_path / "replay.sqlite3")
    assert _begin(store, direction="a_to_b") == ReplayDisposition.NEW
    assert _begin(store, direction="b_to_a") == ReplayDisposition.NEW
    assert store.count() == 2


def test_expired_nonce_cleanup_waits_for_clock_skew_margin(tmp_path):
    store = SQLiteReplayStore(tmp_path / "replay.sqlite3")
    expires = NOW + timedelta(seconds=5)
    assert _begin(store, expires_at=expires) == ReplayDisposition.NEW
    assert store.cleanup(expires + timedelta(seconds=60), skew_seconds=60) == 0
    assert store.cleanup(expires + timedelta(seconds=61), skew_seconds=60) == 1
    assert store.count() == 0


def test_concurrent_identical_and_conflicting_nonces_are_serialized(tmp_path):
    store = SQLiteReplayStore(tmp_path / "replay.sqlite3")

    def identical(_):
        return _begin(SQLiteReplayStore(store.path)).value

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        exact = list(pool.map(identical, (1, 2)))
    assert exact.count("new") == 1
    assert exact.count("pending_exact") == 1

    conflict_store = SQLiteReplayStore(tmp_path / "conflict.sqlite3")

    def conflicting(digest):
        try:
            return _begin(
                SQLiteReplayStore(conflict_store.path),
                nonce="nonce_" + "2" * 32,
                envelope_sha256="sha256:" + digest * 64,
            ).value
        except ReplayRejected:
            return "rejected"

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        conflict = list(pool.map(conflicting, ("e", "f")))
    assert sorted(conflict) == ["new", "rejected"]
    assert conflict_store.count() == 1
