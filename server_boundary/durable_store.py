"""Crash-safe Server B idempotency state with memory and SQLite backends."""
from __future__ import annotations

import os
import sqlite3
import threading
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Protocol

from .contracts import RemoteLLMJobV1
from llm_execution.evidence import Telemetry, parse_telemetry
from llm_execution.storage import canonical_json_bytes
from .errors import IdempotencyConflict, ProtocolError, UnknownRemoteJob


class BJobState(str, Enum):
    ACCEPTED = "accepted"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    AMBIGUOUS = "ambiguous"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


# AMBIGUOUS is terminal for automatic execution (and may carry signed evidence),
# but deliberately is not retainable by normal terminal cleanup. It remains
# until an explicit operator resolution.
TERMINAL_RESULT_STATES = {
    BJobState.SUCCEEDED,
    BJobState.FAILED,
    BJobState.AMBIGUOUS,
}
RETAINABLE_TERMINAL_STATES = {
    BJobState.SUCCEEDED,
    BJobState.FAILED,
    BJobState.EXPIRED,
    BJobState.CANCELLED,
}


@dataclass(frozen=True)
class BJobRecord:
    job_id: str
    idempotency_key: str
    request_checksum: str
    stage: str
    state: BJobState
    attempt_reference: str | None
    result_checksum: str | None
    signed_result: bytes | None
    created_at: datetime
    updated_at: datetime
    expires_at: datetime
    execution_owner: str | None
    failure_category: str | None


class BJobStateStore(Protocol):
    def initialize(self) -> None: ...
    def ready(self) -> bool: ...
    def register(self, job: RemoteLLMJobV1, now: datetime) -> tuple[BJobRecord, bool]: ...
    def get(self, job_id: str) -> BJobRecord | None: ...
    def claim(
        self,
        job_id: str,
        request_checksum: str,
        attempt_reference: str,
        execution_owner: str,
        now: datetime,
    ) -> tuple[BJobRecord, bool]: ...
    def complete(
        self,
        job_id: str,
        request_checksum: str,
        execution_owner: str,
        state: BJobState,
        result_checksum: str,
        signed_result: bytes,
        failure_category: str | None,
        now: datetime,
    ) -> BJobRecord: ...
    def recover_running(self, now: datetime) -> int: ...
    def mark_owner_ambiguous(self, execution_owner: str, now: datetime) -> int: ...
    def cancel_pending(self, job_id: str, request_checksum: str, now: datetime) -> BJobRecord: ...
    def expire_pending(self, job_id: str, request_checksum: str, now: datetime) -> BJobRecord: ...
    def expire_due_jobs(self, now: datetime) -> int: ...
    def cleanup_terminal(
        self,
        now: datetime,
        *,
        terminal_retention_days: int,
        tombstone_retention_days: int,
    ) -> dict[str, int]: ...
    def diagnostics(self) -> dict[str, int | str | None]: ...


def _check_same_job(record: BJobRecord, job: RemoteLLMJobV1) -> None:
    if (
        record.job_id != job.job_id
        or record.idempotency_key != job.idempotency_key
        or record.request_checksum != job.request_checksum
    ):
        raise IdempotencyConflict("idempotency key conflicts with durable job content")


class MemoryBJobStore:
    """Thread-safe volatile backend retained for hermetic P0.5 unit tests."""

    def __init__(self):
        self._lock = threading.RLock()
        self._by_job: dict[str, BJobRecord] = {}
        self._by_key: dict[str, str] = {}
        self._tombstones: dict[str, tuple[str, str, BJobState, datetime]] = {}

    def initialize(self) -> None:
        return None

    def ready(self) -> bool:
        return True

    def register(self, job: RemoteLLMJobV1, now: datetime) -> tuple[BJobRecord, bool]:
        with self._lock:
            tombstone = self._tombstones.get(job.job_id)
            if tombstone is None:
                tombstone = next(
                    (
                        row
                        for row in self._tombstones.values()
                        if row[0] == job.idempotency_key
                    ),
                    None,
                )
            if tombstone is not None:
                if (
                    tombstone[0] != job.idempotency_key
                    or tombstone[1] != job.request_checksum
                ):
                    raise IdempotencyConflict(
                        "idempotency key conflicts with retained tombstone"
                    )
                raise ProtocolError(
                    "remote job result was retired but its tombstone remains"
                )
            existing_job_id = self._by_key.get(job.idempotency_key)
            record = self._by_job.get(job.job_id)
            if existing_job_id is not None:
                record = self._by_job[existing_job_id]
                _check_same_job(record, job)
                return record, False
            if record is not None:
                _check_same_job(record, job)
                return record, False
            record = BJobRecord(
                job_id=job.job_id,
                idempotency_key=job.idempotency_key,
                request_checksum=job.request_checksum,
                stage=job.stage.value,
                state=BJobState.ACCEPTED,
                attempt_reference=None,
                result_checksum=None,
                signed_result=None,
                created_at=now,
                updated_at=now,
                expires_at=job.expires_at,
                execution_owner=None,
                failure_category=None,
            )
            self._by_job[job.job_id] = record
            self._by_key[job.idempotency_key] = job.job_id
            return record, True

    def get(self, job_id: str) -> BJobRecord | None:
        with self._lock:
            return self._by_job.get(job_id)

    def claim(
        self,
        job_id: str,
        request_checksum: str,
        attempt_reference: str,
        execution_owner: str,
        now: datetime,
    ) -> tuple[BJobRecord, bool]:
        with self._lock:
            record = self._by_job.get(job_id)
            if record is None:
                raise UnknownRemoteJob("cannot claim an unknown remote job")
            if record.request_checksum != request_checksum:
                raise IdempotencyConflict("request checksum changed before execution claim")
            if record.state != BJobState.ACCEPTED:
                return record, False
            record = replace(
                record,
                state=BJobState.RUNNING,
                attempt_reference=attempt_reference,
                execution_owner=execution_owner,
                updated_at=now,
            )
            self._by_job[job_id] = record
            return record, True

    def complete(
        self,
        job_id: str,
        request_checksum: str,
        execution_owner: str,
        state: BJobState,
        result_checksum: str,
        signed_result: bytes,
        failure_category: str | None,
        now: datetime,
    ) -> BJobRecord:
        if state not in TERMINAL_RESULT_STATES:
            raise ValueError("completed record requires a result state")
        with self._lock:
            record = self._by_job.get(job_id)
            if record is None:
                raise UnknownRemoteJob("cannot complete an unknown remote job")
            if record.request_checksum != request_checksum:
                raise IdempotencyConflict("request checksum changed before durable completion")
            if record.state in TERMINAL_RESULT_STATES:
                if record.result_checksum != result_checksum or record.signed_result != signed_result:
                    raise IdempotencyConflict("durable result conflicts with completed job")
                return record
            if record.state != BJobState.RUNNING or record.execution_owner != execution_owner:
                raise ProtocolError("only the active execution owner may complete a job")
            record = replace(
                record,
                state=state,
                result_checksum=result_checksum,
                signed_result=bytes(signed_result),
                failure_category=failure_category,
                execution_owner=None,
                updated_at=now,
            )
            self._by_job[job_id] = record
            return record

    def recover_running(self, now: datetime) -> int:
        with self._lock:
            count = 0
            for job_id, record in tuple(self._by_job.items()):
                if record.state == BJobState.RUNNING:
                    self._by_job[job_id] = replace(
                        record,
                        state=BJobState.AMBIGUOUS,
                        execution_owner=None,
                        failure_category="restart_during_execution",
                        updated_at=now,
                    )
                    count += 1
            return count

    def mark_owner_ambiguous(self, execution_owner: str, now: datetime) -> int:
        with self._lock:
            count = 0
            for job_id, record in tuple(self._by_job.items()):
                if record.state == BJobState.RUNNING and record.execution_owner == execution_owner:
                    self._by_job[job_id] = replace(
                        record,
                        state=BJobState.AMBIGUOUS,
                        execution_owner=None,
                        failure_category="execution_timeout",
                        updated_at=now,
                    )
                    count += 1
            return count

    def cancel_pending(self, job_id: str, request_checksum: str, now: datetime) -> BJobRecord:
        with self._lock:
            record = self._by_job.get(job_id)
            if record is None:
                raise UnknownRemoteJob("cannot cancel an unknown remote job")
            if record.request_checksum != request_checksum:
                raise IdempotencyConflict("request checksum changed before cancellation")
            if record.state == BJobState.ACCEPTED:
                record = replace(
                    record,
                    state=BJobState.CANCELLED,
                    updated_at=now,
                    failure_category="cancelled_before_execution",
                )
                self._by_job[job_id] = record
            return record

    def expire_pending(self, job_id: str, request_checksum: str, now: datetime) -> BJobRecord:
        with self._lock:
            record = self._by_job.get(job_id)
            if record is None:
                raise UnknownRemoteJob("cannot expire an unknown remote job")
            if record.request_checksum != request_checksum:
                raise IdempotencyConflict("request checksum changed before expiry")
            if record.state == BJobState.ACCEPTED:
                record = replace(
                    record,
                    state=BJobState.EXPIRED,
                    updated_at=now,
                    failure_category="job_expired",
                )
                self._by_job[job_id] = record
            return record

    def expire_due_jobs(self, now: datetime) -> int:
        with self._lock:
            changed = 0
            for job_id, record in tuple(self._by_job.items()):
                if record.state == BJobState.ACCEPTED and record.expires_at <= now:
                    self._by_job[job_id] = replace(
                        record,
                        state=BJobState.EXPIRED,
                        updated_at=now,
                        failure_category="job_expired_maintenance",
                    )
                    changed += 1
            return changed

    def cleanup_terminal(
        self,
        now: datetime,
        *,
        terminal_retention_days: int,
        tombstone_retention_days: int,
    ) -> dict[str, int]:
        terminal_cutoff = now - timedelta(days=max(1, terminal_retention_days))
        tombstone_cutoff = now - timedelta(days=max(1, tombstone_retention_days))
        with self._lock:
            removed = 0
            for job_id, record in tuple(self._by_job.items()):
                if record.state in RETAINABLE_TERMINAL_STATES and record.updated_at < terminal_cutoff:
                    self._tombstones[job_id] = (
                        record.idempotency_key,
                        record.request_checksum,
                        record.state,
                        now,
                    )
                    self._by_key.pop(record.idempotency_key, None)
                    del self._by_job[job_id]
                    removed += 1
            expired_tombstones = [
                key for key, value in self._tombstones.items() if value[3] < tombstone_cutoff
            ]
            for key in expired_tombstones:
                del self._tombstones[key]
            return {"jobs_removed": removed, "tombstones_removed": len(expired_tombstones)}

    def diagnostics(self) -> dict[str, int | str | None]:
        with self._lock:
            return {
                "backend": "memory",
                "jobs": len(self._by_job),
                "tombstones": len(self._tombstones),
                "oldest_updated_at": min(
                    (row.updated_at.isoformat() for row in self._by_job.values()),
                    default=None,
                ),
            }


class SQLiteBJobStore:
    """SQLite backend with one transaction per critical state transition."""

    SCHEMA_VERSION = 2

    def __init__(self, path: Path | str):
        self.path = Path(path).resolve()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=10.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA synchronous=FULL")
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=10000")
        return connection

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Create new fixture/runtime databases privately before SQLite opens
        # them, so WAL files inherit the same permissions.
        try:
            descriptor = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(descriptor)
        with self._connect() as connection:
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            if version not in {0, 1, self.SCHEMA_VERSION}:
                raise ProtocolError(
                    f"Server B database schema {version} is incompatible with "
                    f"runtime schema {self.SCHEMA_VERSION}"
                )
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS jobs (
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
                CREATE TABLE IF NOT EXISTS attempts (
                    attempt_reference TEXT PRIMARY KEY,
                    job_id TEXT NOT NULL,
                    state TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    result_checksum TEXT,
                    FOREIGN KEY(job_id) REFERENCES jobs(job_id)
                );
                CREATE TABLE IF NOT EXISTS llm_telemetry (
                    job_id TEXT NOT NULL,
                    attempt_id TEXT NOT NULL,
                    phase TEXT NOT NULL CHECK(phase IN ('running', 'completed', 'late')),
                    record BLOB NOT NULL CHECK(length(record) <= 65536),
                    PRIMARY KEY(job_id, attempt_id, phase),
                    FOREIGN KEY(job_id) REFERENCES jobs(job_id)
                );
                CREATE TABLE IF NOT EXISTS job_tombstones (
                    job_id TEXT PRIMARY KEY,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    request_checksum TEXT NOT NULL,
                    result_checksum TEXT,
                    terminal_state TEXT NOT NULL,
                    removed_at TEXT NOT NULL
                );
                """
            )

            if version in {0, 1}:
                connection.execute(f"PRAGMA user_version={self.SCHEMA_VERSION}")

    def save_telemetry(self, record: Telemetry) -> None:
        record = parse_telemetry(record.model_dump())
        if record.job_id is None or record.request_id != 'req_' + record.job_id[4:]:
            raise ProtocolError('telemetry job/request mismatch')
        content = canonical_json_bytes(record.model_dump(mode='json'))
        if len(content) > 65536:
            raise ProtocolError('telemetry exceeds bounded record size')
        phase = record.phase
        with self._connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            existing = connection.execute(
                'SELECT record FROM llm_telemetry WHERE job_id=? AND attempt_id=? AND phase=?',
                (record.job_id, record.attempt_id, phase)).fetchone()
            if existing:
                if bytes(existing[0]) != content:
                    raise ProtocolError('immutable telemetry conflict')
                return
            count = connection.execute('SELECT COUNT(*) FROM llm_telemetry WHERE job_id=?',
                                       (record.job_id,)).fetchone()[0]
            if count >= 15:
                raise ProtocolError('telemetry attempt bound exceeded')
            started = connection.execute(
                "SELECT record FROM llm_telemetry WHERE job_id=? AND attempt_id=? AND phase='running'",
                (record.job_id, record.attempt_id)).fetchone()
            if started:
                original = parse_telemetry(bytes(started[0]))
                binding = ('request_id', 'attempt_id', 'attempt_number', 'stage', 'profile',
                           'execution_profile_sha256', 'input_manifest_sha256', 'validator_sha256',
                           'created_at', 'dispatched_at', 'schema_id')
                if (any(getattr(original, key) != getattr(record, key) for key in binding)
                        or getattr(original, 'route_id', None) != getattr(record, 'route_id', None)):
                    raise ProtocolError('telemetry profile binding changed')
            connection.execute('INSERT INTO llm_telemetry VALUES (?, ?, ?, ?)',
                               (record.job_id, record.attempt_id, phase, content))

    def read_telemetry(self, job_id: str) -> tuple[Telemetry, ...]:
        with self._connect() as connection:
            rows = connection.execute("""
                SELECT record FROM llm_telemetry t WHERE job_id=? AND
                (phase='late' OR (phase='completed' AND NOT EXISTS (
                    SELECT 1 FROM llm_telemetry l WHERE l.job_id=t.job_id AND l.attempt_id=t.attempt_id AND l.phase='late')) OR (phase='running' AND NOT EXISTS (
                    SELECT 1 FROM llm_telemetry f WHERE f.job_id=t.job_id
                    AND f.attempt_id=t.attempt_id AND f.phase IN ('completed','late'))))
                ORDER BY attempt_id
            """, (job_id,)).fetchall()
        return tuple(parse_telemetry(bytes(row[0])) for row in rows)

    def ready(self) -> bool:
        return bool(self.health()["ok"])

    def health(self) -> dict[str, int | str | bool]:
        try:
            with self._connect() as connection:
                quick_check = str(connection.execute("PRAGMA quick_check").fetchone()[0])
                journal_mode = str(connection.execute("PRAGMA journal_mode").fetchone()[0])
                synchronous = int(connection.execute("PRAGMA synchronous").fetchone()[0])
                schema_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
                ok = (
                    quick_check == "ok"
                    and journal_mode.casefold() == "wal"
                    and synchronous == 2
                    and schema_version == self.SCHEMA_VERSION
                )
                return {
                    "ok": ok,
                    "quick_check": quick_check,
                    "journal_mode": journal_mode,
                    "synchronous": "FULL" if synchronous == 2 else str(synchronous),
                    "schema_version": schema_version,
                }
        except sqlite3.Error:
            return {
                "ok": False,
                "quick_check": "failed",
                "journal_mode": "unknown",
                "synchronous": "unknown",
                "schema_version": -1,
            }

    @staticmethod
    def _record(row: sqlite3.Row) -> BJobRecord:
        return BJobRecord(
            job_id=row["job_id"],
            idempotency_key=row["idempotency_key"],
            request_checksum=row["request_checksum"],
            stage=row["stage"],
            state=BJobState(row["state"]),
            attempt_reference=row["attempt_reference"],
            result_checksum=row["result_checksum"],
            signed_result=bytes(row["signed_result"]) if row["signed_result"] is not None else None,
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
            expires_at=datetime.fromisoformat(row["expires_at"]),
            execution_owner=row["execution_owner"],
            failure_category=row["failure_category"],
        )

    @staticmethod
    def _select_job(connection: sqlite3.Connection, job_id: str) -> BJobRecord | None:
        row = connection.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        return SQLiteBJobStore._record(row) if row is not None else None

    def register(self, job: RemoteLLMJobV1, now: datetime) -> tuple[BJobRecord, bool]:
        self.initialize()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM jobs WHERE idempotency_key = ? OR job_id = ?",
                (job.idempotency_key, job.job_id),
            ).fetchone()
            if row is not None:
                record = self._record(row)
                _check_same_job(record, job)
                connection.commit()
                return record, False
            tombstone = connection.execute(
                """
                SELECT * FROM job_tombstones
                WHERE idempotency_key = ? OR job_id = ?
                """,
                (job.idempotency_key, job.job_id),
            ).fetchone()
            if tombstone is not None:
                if (
                    tombstone["job_id"] != job.job_id
                    or tombstone["idempotency_key"] != job.idempotency_key
                    or tombstone["request_checksum"] != job.request_checksum
                ):
                    raise IdempotencyConflict(
                        "idempotency key conflicts with retained tombstone"
                    )
                raise ProtocolError("remote job result was retired but its tombstone remains")
            timestamp = now.isoformat()
            connection.execute(
                """
                INSERT INTO jobs (
                    job_id, idempotency_key, request_checksum, stage, state,
                    created_at, updated_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job.job_id,
                    job.idempotency_key,
                    job.request_checksum,
                    job.stage.value,
                    BJobState.ACCEPTED.value,
                    timestamp,
                    timestamp,
                    job.expires_at.isoformat(),
                ),
            )
            record = self._select_job(connection, job.job_id)
            connection.commit()
            if record is None:
                raise ProtocolError("durable job insert was not observable")
            return record, True

    def get(self, job_id: str) -> BJobRecord | None:
        if not self.path.is_file():
            return None
        with self._connect() as connection:
            return self._select_job(connection, job_id)

    def claim(
        self,
        job_id: str,
        request_checksum: str,
        attempt_reference: str,
        execution_owner: str,
        now: datetime,
    ) -> tuple[BJobRecord, bool]:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            record = self._select_job(connection, job_id)
            if record is None:
                raise UnknownRemoteJob("cannot claim an unknown remote job")
            if record.request_checksum != request_checksum:
                raise IdempotencyConflict("request checksum changed before execution claim")
            if record.state != BJobState.ACCEPTED:
                connection.commit()
                return record, False
            timestamp = now.isoformat()
            changed = connection.execute(
                """
                UPDATE jobs
                SET state = ?, attempt_reference = ?, execution_owner = ?, updated_at = ?
                WHERE job_id = ? AND state = ?
                """,
                (
                    BJobState.RUNNING.value,
                    attempt_reference,
                    execution_owner,
                    timestamp,
                    job_id,
                    BJobState.ACCEPTED.value,
                ),
            ).rowcount
            if changed == 1:
                connection.execute(
                    """
                    INSERT INTO attempts (attempt_reference, job_id, state, started_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (attempt_reference, job_id, BJobState.RUNNING.value, timestamp),
                )
            record = self._select_job(connection, job_id)
            connection.commit()
            if record is None:
                raise ProtocolError("claimed job disappeared from durable storage")
            return record, changed == 1

    def complete(
        self,
        job_id: str,
        request_checksum: str,
        execution_owner: str,
        state: BJobState,
        result_checksum: str,
        signed_result: bytes,
        failure_category: str | None,
        now: datetime,
    ) -> BJobRecord:
        if state not in TERMINAL_RESULT_STATES:
            raise ValueError("completed record requires a result state")
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            record = self._select_job(connection, job_id)
            if record is None:
                raise UnknownRemoteJob("cannot complete an unknown remote job")
            if record.request_checksum != request_checksum:
                raise IdempotencyConflict("request checksum changed before durable completion")
            if record.state in TERMINAL_RESULT_STATES:
                if record.result_checksum != result_checksum or record.signed_result != signed_result:
                    raise IdempotencyConflict("durable result conflicts with completed job")
                connection.commit()
                return record
            if record.state != BJobState.RUNNING or record.execution_owner != execution_owner:
                raise ProtocolError("only the active execution owner may complete a job")
            timestamp = now.isoformat()
            connection.execute(
                """
                UPDATE jobs
                SET state = ?, result_checksum = ?, signed_result = ?, updated_at = ?,
                    execution_owner = NULL, failure_category = ?
                WHERE job_id = ?
                """,
                (
                    state.value,
                    result_checksum,
                    sqlite3.Binary(signed_result),
                    timestamp,
                    failure_category,
                    job_id,
                ),
            )
            connection.execute(
                """
                UPDATE attempts
                SET state = ?, finished_at = ?, result_checksum = ?
                WHERE attempt_reference = ?
                """,
                (state.value, timestamp, result_checksum, record.attempt_reference),
            )
            completed = self._select_job(connection, job_id)
            connection.commit()
            if completed is None:
                raise ProtocolError("completed job disappeared from durable storage")
            return completed

    def recover_running(self, now: datetime) -> int:
        self.initialize()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            timestamp = now.isoformat()
            rows = connection.execute(
                "SELECT attempt_reference FROM jobs WHERE state = ?",
                (BJobState.RUNNING.value,),
            ).fetchall()
            connection.execute(
                """
                UPDATE jobs
                SET state = ?, execution_owner = NULL, failure_category = ?, updated_at = ?
                WHERE state = ?
                """,
                (
                    BJobState.AMBIGUOUS.value,
                    "restart_during_execution",
                    timestamp,
                    BJobState.RUNNING.value,
                ),
            )
            for row in rows:
                connection.execute(
                    "UPDATE attempts SET state = ?, finished_at = ? WHERE attempt_reference = ?",
                    (BJobState.AMBIGUOUS.value, timestamp, row["attempt_reference"]),
                )
            connection.commit()
            return len(rows)

    def mark_owner_ambiguous(self, execution_owner: str, now: datetime) -> int:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            rows = connection.execute(
                "SELECT attempt_reference FROM jobs WHERE state = ? AND execution_owner = ?",
                (BJobState.RUNNING.value, execution_owner),
            ).fetchall()
            timestamp = now.isoformat()
            connection.execute(
                """
                UPDATE jobs
                SET state = ?, execution_owner = NULL, failure_category = ?, updated_at = ?
                WHERE state = ? AND execution_owner = ?
                """,
                (
                    BJobState.AMBIGUOUS.value,
                    "execution_timeout",
                    timestamp,
                    BJobState.RUNNING.value,
                    execution_owner,
                ),
            )
            for row in rows:
                connection.execute(
                    "UPDATE attempts SET state = ?, finished_at = ? WHERE attempt_reference = ?",
                    (BJobState.AMBIGUOUS.value, timestamp, row["attempt_reference"]),
                )
            connection.commit()
            return len(rows)

    def cancel_pending(self, job_id: str, request_checksum: str, now: datetime) -> BJobRecord:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            record = self._select_job(connection, job_id)
            if record is None:
                raise UnknownRemoteJob("cannot cancel an unknown remote job")
            if record.request_checksum != request_checksum:
                raise IdempotencyConflict("request checksum changed before cancellation")
            if record.state == BJobState.ACCEPTED:
                connection.execute(
                    """
                    UPDATE jobs
                    SET state = ?, failure_category = ?, updated_at = ?
                    WHERE job_id = ? AND state = ?
                    """,
                    (
                        BJobState.CANCELLED.value,
                        "cancelled_before_execution",
                        now.isoformat(),
                        job_id,
                        BJobState.ACCEPTED.value,
                    ),
                )
            updated = self._select_job(connection, job_id)
            connection.commit()
            if updated is None:
                raise ProtocolError("cancelled job disappeared from durable storage")
            return updated

    def expire_pending(self, job_id: str, request_checksum: str, now: datetime) -> BJobRecord:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            record = self._select_job(connection, job_id)
            if record is None:
                raise UnknownRemoteJob("cannot expire an unknown remote job")
            if record.request_checksum != request_checksum:
                raise IdempotencyConflict("request checksum changed before expiry")
            if record.state == BJobState.ACCEPTED:
                connection.execute(
                    """
                    UPDATE jobs
                    SET state = ?, failure_category = ?, updated_at = ?
                    WHERE job_id = ? AND state = ?
                    """,
                    (
                        BJobState.EXPIRED.value,
                        "job_expired",
                        now.isoformat(),
                        job_id,
                        BJobState.ACCEPTED.value,
                    ),
                )
            updated = self._select_job(connection, job_id)
            connection.commit()
            if updated is None:
                raise ProtocolError("expired job disappeared from durable storage")
            return updated

    def expire_due_jobs(self, now: datetime) -> int:
        self.initialize()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            changed = connection.execute(
                """
                UPDATE jobs
                SET state = ?, failure_category = ?, updated_at = ?
                WHERE state = ? AND expires_at <= ?
                """,
                (
                    BJobState.EXPIRED.value,
                    "job_expired_maintenance",
                    now.isoformat(),
                    BJobState.ACCEPTED.value,
                    now.isoformat(),
                ),
            ).rowcount
            connection.commit()
            return changed

    def cleanup_terminal(
        self,
        now: datetime,
        *,
        terminal_retention_days: int,
        tombstone_retention_days: int,
    ) -> dict[str, int]:
        self.initialize()
        terminal_cutoff = (
            now - timedelta(days=max(1, terminal_retention_days))
        ).isoformat()
        tombstone_cutoff = (
            now - timedelta(days=max(1, tombstone_retention_days))
        ).isoformat()
        states = tuple(state.value for state in RETAINABLE_TERMINAL_STATES)
        placeholders = ",".join("?" for _ in states)
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            rows = connection.execute(
                f"SELECT * FROM jobs WHERE state IN ({placeholders}) AND updated_at < ?",
                (*states, terminal_cutoff),
            ).fetchall()
            for row in rows:
                connection.execute(
                    """
                    INSERT OR IGNORE INTO job_tombstones(
                        job_id, idempotency_key, request_checksum, result_checksum,
                        terminal_state, removed_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        row["job_id"],
                        row["idempotency_key"],
                        row["request_checksum"],
                        row["result_checksum"],
                        row["state"],
                        now.isoformat(),
                    ),
                )
                connection.execute("DELETE FROM llm_telemetry WHERE job_id = ?", (row["job_id"],))
                connection.execute("DELETE FROM attempts WHERE job_id = ?", (row["job_id"],))
                connection.execute("DELETE FROM jobs WHERE job_id = ?", (row["job_id"],))
            removed_tombstones = connection.execute(
                "DELETE FROM job_tombstones WHERE removed_at < ?",
                (tombstone_cutoff,),
            ).rowcount
            connection.commit()
            return {
                "jobs_removed": len(rows),
                "tombstones_removed": removed_tombstones,
            }

    def diagnostics(self) -> dict[str, int | str | None]:
        self.initialize()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT COUNT(*) AS count, MIN(updated_at) AS oldest FROM jobs"
            ).fetchone()
            tombstones = connection.execute(
                "SELECT COUNT(*) FROM job_tombstones"
            ).fetchone()[0]
            return {
                "backend": "sqlite",
                "schema_version": int(
                    connection.execute("PRAGMA user_version").fetchone()[0]
                ),
                "jobs": int(row["count"]),
                "tombstones": int(tombstones),
                "oldest_updated_at": row["oldest"],
            }
