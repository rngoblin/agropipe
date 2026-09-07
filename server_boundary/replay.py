"""Durable nonce replay protection for signed A↔B envelopes."""
from __future__ import annotations

import fcntl
import os
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import Enum
from pathlib import Path
from typing import Protocol

from .errors import ReplayRejected


class ReplayState(str, Enum):
    PENDING = "pending"
    ACCEPTED = "accepted"


class ReplayDisposition(str, Enum):
    NEW = "new"
    PENDING_EXACT = "pending_exact"
    ACCEPTED_EXACT = "accepted_exact"


@dataclass(frozen=True)
class ReplayRecord:
    direction: str
    nonce: str
    envelope_sha256: str
    payload_sha256: str
    key_id: str
    state: ReplayState
    issued_at: datetime
    expires_at: datetime
    first_seen_at: datetime
    accepted_at: datetime | None


class ReplayStore(Protocol):
    def initialize(self) -> None: ...
    def begin(
        self,
        *,
        direction: str,
        nonce: str,
        envelope_sha256: str,
        payload_sha256: str,
        key_id: str,
        issued_at: datetime,
        expires_at: datetime,
        now: datetime,
    ) -> ReplayDisposition: ...
    def mark_accepted(
        self,
        *,
        direction: str,
        nonce: str,
        envelope_sha256: str,
        now: datetime,
    ) -> None: ...
    def cleanup(self, now: datetime, *, skew_seconds: int = 60) -> int: ...


def _same_envelope(record: ReplayRecord, envelope_sha256: str) -> None:
    if record.envelope_sha256 != envelope_sha256:
        raise ReplayRejected("REPLAY_REJECTED: nonce reused for different envelope bytes")


class MemoryReplayStore:
    """Thread-safe volatile backend for hermetic unit tests only."""

    def __init__(self):
        self._lock = threading.RLock()
        self._rows: dict[tuple[str, str], ReplayRecord] = {}

    def initialize(self) -> None:
        return None

    def begin(
        self,
        *,
        direction: str,
        nonce: str,
        envelope_sha256: str,
        payload_sha256: str,
        key_id: str,
        issued_at: datetime,
        expires_at: datetime,
        now: datetime,
    ) -> ReplayDisposition:
        with self._lock:
            self.cleanup(now)
            key = (direction, nonce)
            record = self._rows.get(key)
            if record is not None:
                _same_envelope(record, envelope_sha256)
                return (
                    ReplayDisposition.ACCEPTED_EXACT
                    if record.state == ReplayState.ACCEPTED
                    else ReplayDisposition.PENDING_EXACT
                )
            self._rows[key] = ReplayRecord(
                direction=direction,
                nonce=nonce,
                envelope_sha256=envelope_sha256,
                payload_sha256=payload_sha256,
                key_id=key_id,
                state=ReplayState.PENDING,
                issued_at=issued_at,
                expires_at=expires_at,
                first_seen_at=now,
                accepted_at=None,
            )
            return ReplayDisposition.NEW

    def mark_accepted(
        self,
        *,
        direction: str,
        nonce: str,
        envelope_sha256: str,
        now: datetime,
    ) -> None:
        with self._lock:
            key = (direction, nonce)
            record = self._rows.get(key)
            if record is None:
                raise ReplayRejected("REPLAY_REJECTED: nonce was not durably observed")
            _same_envelope(record, envelope_sha256)
            self._rows[key] = replace(
                record,
                state=ReplayState.ACCEPTED,
                accepted_at=record.accepted_at or now,
            )

    def cleanup(self, now: datetime, *, skew_seconds: int = 60) -> int:
        cutoff = now - timedelta(seconds=max(0, skew_seconds))
        with self._lock:
            expired = [key for key, row in self._rows.items() if row.expires_at < cutoff]
            for key in expired:
                del self._rows[key]
            return len(expired)


class SQLiteReplayStore:
    """Restart-safe nonce ledger with one transaction per transition."""

    def __init__(self, path: Path | str):
        self.path = Path(path).resolve()
        self._initialization_lock = threading.RLock()
        self._initialized = False

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=10.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout=10000")
        connection.execute("PRAGMA synchronous=FULL")
        return connection

    @contextmanager
    def _exclusive_initialization(self):
        lock_path = self.path.with_name(f".{self.path.name}.initialize.lock")
        descriptor = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            os.fchmod(descriptor, 0o600)
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
            os.close(descriptor)

    def initialize(self) -> None:
        with self._initialization_lock:
            if self._initialized:
                return
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            try:
                self.path.parent.chmod(0o700)
            except OSError:
                pass
            with self._exclusive_initialization():
                if not self.path.exists():
                    try:
                        descriptor = os.open(
                            self.path,
                            os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                            0o600,
                        )
                    except FileExistsError:
                        pass
                    else:
                        os.close(descriptor)
                with self._connect() as connection:
                    connection.execute("PRAGMA journal_mode=WAL")
                    connection.execute(
                        """
                        CREATE TABLE IF NOT EXISTS envelope_nonces (
                            direction TEXT NOT NULL,
                            nonce TEXT NOT NULL,
                            envelope_sha256 TEXT NOT NULL,
                            payload_sha256 TEXT NOT NULL,
                            key_id TEXT NOT NULL,
                            state TEXT NOT NULL CHECK (state IN ('pending', 'accepted')),
                            issued_at TEXT NOT NULL,
                            expires_at TEXT NOT NULL,
                            first_seen_at TEXT NOT NULL,
                            accepted_at TEXT,
                            PRIMARY KEY(direction, nonce)
                        )
                        """
                    )
            self._protect_files()
            self._initialized = True

    def _protect_files(self) -> None:
        for suffix in ("", "-wal", "-shm"):
            candidate = Path(f"{self.path}{suffix}")
            if candidate.exists():
                candidate.chmod(0o600)

    @staticmethod
    def _record(row: sqlite3.Row) -> ReplayRecord:
        return ReplayRecord(
            direction=row["direction"],
            nonce=row["nonce"],
            envelope_sha256=row["envelope_sha256"],
            payload_sha256=row["payload_sha256"],
            key_id=row["key_id"],
            state=ReplayState(row["state"]),
            issued_at=datetime.fromisoformat(row["issued_at"]),
            expires_at=datetime.fromisoformat(row["expires_at"]),
            first_seen_at=datetime.fromisoformat(row["first_seen_at"]),
            accepted_at=(
                datetime.fromisoformat(row["accepted_at"])
                if row["accepted_at"] is not None
                else None
            ),
        )

    def begin(
        self,
        *,
        direction: str,
        nonce: str,
        envelope_sha256: str,
        payload_sha256: str,
        key_id: str,
        issued_at: datetime,
        expires_at: datetime,
        now: datetime,
    ) -> ReplayDisposition:
        self.initialize()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            cutoff = (now - timedelta(seconds=60)).isoformat()
            connection.execute(
                "DELETE FROM envelope_nonces WHERE expires_at < ?",
                (cutoff,),
            )
            row = connection.execute(
                "SELECT * FROM envelope_nonces WHERE direction = ? AND nonce = ?",
                (direction, nonce),
            ).fetchone()
            if row is not None:
                record = self._record(row)
                _same_envelope(record, envelope_sha256)
                connection.commit()
                return (
                    ReplayDisposition.ACCEPTED_EXACT
                    if record.state == ReplayState.ACCEPTED
                    else ReplayDisposition.PENDING_EXACT
                )
            connection.execute(
                """
                INSERT INTO envelope_nonces(
                    direction, nonce, envelope_sha256, payload_sha256, key_id,
                    state, issued_at, expires_at, first_seen_at
                ) VALUES (?, ?, ?, ?, ?, 'pending', ?, ?, ?)
                """,
                (
                    direction,
                    nonce,
                    envelope_sha256,
                    payload_sha256,
                    key_id,
                    issued_at.isoformat(),
                    expires_at.isoformat(),
                    now.isoformat(),
                ),
            )
            connection.commit()
        self._protect_files()
        return ReplayDisposition.NEW

    def mark_accepted(
        self,
        *,
        direction: str,
        nonce: str,
        envelope_sha256: str,
        now: datetime,
    ) -> None:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM envelope_nonces WHERE direction = ? AND nonce = ?",
                (direction, nonce),
            ).fetchone()
            if row is None:
                raise ReplayRejected("REPLAY_REJECTED: nonce was not durably observed")
            record = self._record(row)
            _same_envelope(record, envelope_sha256)
            connection.execute(
                """
                UPDATE envelope_nonces
                SET state = 'accepted', accepted_at = COALESCE(accepted_at, ?)
                WHERE direction = ? AND nonce = ?
                """,
                (now.isoformat(), direction, nonce),
            )
            connection.commit()
        self._protect_files()

    def cleanup(self, now: datetime, *, skew_seconds: int = 60) -> int:
        self.initialize()
        cutoff = (now - timedelta(seconds=max(0, skew_seconds))).isoformat()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            changed = connection.execute(
                "DELETE FROM envelope_nonces WHERE expires_at < ?",
                (cutoff,),
            ).rowcount
            connection.commit()
        self._protect_files()
        return changed

    def count(self) -> int:
        self.initialize()
        with self._connect() as connection:
            return int(connection.execute("SELECT COUNT(*) FROM envelope_nonces").fetchone()[0])
