"""Durable and idempotent acceptance of authenticated MAX webhook events."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from state_atomicity import atomic_write_json


EVENT_STATES = (
    "accepted",
    "processing",
    "processed",
    "failed_retryable",
    "failed_terminal",
)
SUPPORTED_EVENT_TYPES = frozenset({"bot_started", "message_created", "message_callback"})
SECRET_PATTERN = re.compile(r"^[A-Za-z0-9_-]{5,256}$")
SCHEMA_VERSION = "2"
EVENT_KEY_PATTERN = re.compile(r"^max:[0-9a-f]{64}$")
BUSINESS_EFFECT_SCHEMA = "agro.ingress-business-effect/v1.0"


class PayloadValidationError(ValueError):
    """The authenticated request is not a processable MAX Update."""


class IngressStorageError(RuntimeError):
    """The event could not be durably committed or inspected."""

    def __init__(self, category: str):
        super().__init__(category)
        self.category = category


class IngressRequeueError(RuntimeError):
    """An operator requeue was rejected by the durable state guard."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class NormalizedEvent:
    event_key: str
    source_event_id: str | None
    event_type: str
    payload_hash: str
    payload_json: bytes
    received_at: str
    serialization_key: str


@dataclass(frozen=True)
class AcceptResult:
    outcome: str
    event_key: str
    state: str


@dataclass(frozen=True)
class ClaimedEvent:
    event_key: str
    event_type: str
    attempt: int
    payload: dict[str, Any]
    serialization_key: str


@dataclass(frozen=True)
class RequeueResult:
    event_key: str
    previous_state: str
    state: str
    retry_count: int
    requeued_at: str


def ingress_state_token(row: Any) -> str:
    """Stable CAS token without exposing the event payload."""
    fields = (
        str(row["event_key"]),
        str(row["payload_hash"]),
        str(row["state"]),
        str(row["attempt"]),
        str(row["updated_at"]),
        str(row["requeue_count"]),
        str(row["last_error_category"] or ""),
    )
    return hashlib.sha256("\0".join(fields).encode("utf-8")).hexdigest()


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def business_effect_path(cases_root: Path, event_key: str) -> Path:
    if not EVENT_KEY_PATTERN.fullmatch(event_key):
        raise ValueError("invalid ingress event key")
    digest = event_key.removeprefix("max:")
    return Path(cases_root) / "_ingress_effects" / f"{digest}.json"


def commit_business_effect(
    cases_root: Path,
    *,
    event_key: str,
    payload_hash: str,
    effect_kind: str,
) -> Path:
    """Publish independent evidence before the ledger can say processed."""
    path = business_effect_path(cases_root, event_key)
    atomic_write_json(
        path,
        {
            "schema": BUSINESS_EFFECT_SCHEMA,
            "event_key": event_key,
            "payload_hash": payload_hash,
            "effect_kind": effect_kind,
        },
        mode=0o600,
    )
    return path


def validate_secret(secret: str | None) -> str:
    if not secret or not SECRET_PATTERN.fullmatch(secret):
        raise ValueError(
            "MAX_WEBHOOK_SECRET must contain 5 to 256 ASCII letters, digits, underscore or hyphen"
        )
    return secret


def _canonical_json(body: dict[str, Any]) -> bytes:
    try:
        return json.dumps(
            body,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise PayloadValidationError("payload is not canonical JSON") from exc


def _required_mapping(parent: dict[str, Any], key: str) -> dict[str, Any]:
    value = parent.get(key)
    if not isinstance(value, dict):
        raise PayloadValidationError(f"{key} must be an object")
    return value


def _required_scalar(parent: dict[str, Any], key: str) -> str | int:
    value = parent.get(key)
    if isinstance(value, bool) or not isinstance(value, (str, int)) or value == "":
        raise PayloadValidationError(f"{key} is required")
    return value


def _event_key(event_type: str, source_identity: str) -> str:
    digest = hashlib.sha256(f"max\0{event_type}\0{source_identity}".encode("utf-8")).hexdigest()
    return f"max:{digest}"


def normalize_event(body: Any, received_at: str | None = None) -> NormalizedEvent:
    if not isinstance(body, dict):
        raise PayloadValidationError("payload root must be an object")

    event_type = body.get("update_type")
    if not isinstance(event_type, str) or event_type not in SUPPORTED_EVENT_TYPES:
        raise PayloadValidationError("unsupported or missing update_type")
    timestamp = _required_scalar(body, "timestamp")

    source_event_id: str | None
    if event_type == "message_created":
        message = _required_mapping(body, "message")
        message_body = _required_mapping(message, "body")
        sender = _required_mapping(message, "sender")
        user_id = _required_scalar(sender, "user_id")
        source_event_id = str(_required_scalar(message_body, "mid"))
        source_identity = source_event_id
    elif event_type == "message_callback":
        callback = _required_mapping(body, "callback")
        callback_user = _required_mapping(callback, "user")
        user_id = _required_scalar(callback_user, "user_id")
        source_event_id = str(_required_scalar(callback, "callback_id"))
        source_identity = source_event_id
    else:
        # MAX normally nests the initiator. Existing legacy updates may carry the root field.
        subject = _required_mapping(body, "user") if "user" in body else body
        user_id = _required_scalar(subject, "user_id")
        if "user_id" in body and str(_required_scalar(body, "user_id")) != str(user_id):
            raise PayloadValidationError("conflicting bot_started identities")
        chat_id = _required_scalar(body, "chat_id")
        source_event_id = None
        source_identity = f"{user_id}\0{chat_id}\0{timestamp}"

    payload_json = _canonical_json(body)
    return NormalizedEvent(
        event_key=_event_key(event_type, source_identity),
        source_event_id=source_event_id,
        event_type=event_type,
        payload_hash=hashlib.sha256(payload_json).hexdigest(),
        payload_json=payload_json,
        received_at=received_at or utc_now(),
        serialization_key=str(user_id),
    )


def _storage_category(exc: BaseException) -> str:
    message = str(exc).lower()
    if "full" in message or "space" in message:
        return "storage_full"
    if "readonly" in message or "read-only" in message or "permission" in message:
        return "storage_permission"
    if "locked" in message or "busy" in message:
        return "storage_locked"
    if isinstance(exc, sqlite3.DatabaseError):
        return "sqlite_unavailable"
    return "storage_unavailable"


class IngressStore:
    """Short SQLite transactions around the webhook acceptance ledger."""

    def __init__(
        self,
        path: Path,
        *,
        busy_timeout_ms: int = 2500,
        connection_factory: Callable[..., sqlite3.Connection] = sqlite3.connect,
    ):
        self.path = Path(path)
        self.busy_timeout_ms = busy_timeout_ms
        self._connection_factory = connection_factory

    def _connect(self) -> sqlite3.Connection:
        connection = self._connection_factory(
            str(self.path),
            timeout=self.busy_timeout_ms / 1000,
            isolation_level=None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute(f"PRAGMA busy_timeout={self.busy_timeout_ms}")
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA synchronous=FULL")
        return connection

    def _commit(self, connection: sqlite3.Connection) -> None:
        connection.commit()

    def _protect_files(self) -> None:
        for suffix in ("", "-wal", "-shm"):
            candidate = Path(f"{self.path}{suffix}")
            if candidate.exists():
                candidate.chmod(0o600)

    def initialize(self) -> None:
        try:
            parent_existed = self.path.parent.exists()
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if not parent_existed:
                self.path.parent.chmod(0o700)
            if not self.path.exists():
                descriptor = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                os.close(descriptor)
            connection = self._connect()
            try:
                journal_mode = connection.execute("PRAGMA journal_mode=WAL").fetchone()[0]
                if str(journal_mode).lower() != "wal":
                    raise sqlite3.OperationalError("WAL journal mode unavailable")
                connection.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS ingress_events (
                        event_key TEXT PRIMARY KEY,
                        source_event_id TEXT,
                        event_type TEXT NOT NULL,
                        payload_hash TEXT NOT NULL,
                        payload_json BLOB,
                        received_at TEXT NOT NULL,
                        durable_accepted_at TEXT NOT NULL,
                        state TEXT NOT NULL CHECK (state IN (
                            'accepted', 'processing', 'processed',
                            'failed_retryable', 'failed_terminal'
                        )),
                        attempt INTEGER NOT NULL DEFAULT 0 CHECK (attempt >= 0),
                        processing_started_at TEXT,
                        mutation_started INTEGER NOT NULL DEFAULT 0 CHECK (mutation_started IN (0, 1)),
                        processed_at TEXT,
                        next_attempt_at TEXT,
                        result_category TEXT,
                        last_error_category TEXT,
                        requeue_count INTEGER NOT NULL DEFAULT 0 CHECK (requeue_count >= 0),
                        last_requeued_at TEXT,
                        last_requeued_by TEXT,
                        last_requeue_action_id TEXT,
                        updated_at TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS ingress_events_work_idx
                        ON ingress_events(state, next_attempt_at, durable_accepted_at);
                    CREATE TABLE IF NOT EXISTS ingress_conflicts (
                        event_key TEXT PRIMARY KEY,
                        existing_payload_hash TEXT NOT NULL,
                        conflicting_payload_hash TEXT NOT NULL,
                        first_received_at TEXT NOT NULL,
                        last_received_at TEXT NOT NULL,
                        occurrences INTEGER NOT NULL DEFAULT 1 CHECK (occurrences >= 1)
                    );
                    CREATE TABLE IF NOT EXISTS ingress_metrics (
                        metric TEXT PRIMARY KEY,
                        value INTEGER NOT NULL CHECK (value >= 0)
                    );
                    CREATE TABLE IF NOT EXISTS ingress_metadata (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS ingress_failure_history (
                        failure_id INTEGER PRIMARY KEY AUTOINCREMENT,
                        event_key TEXT NOT NULL,
                        attempt INTEGER NOT NULL,
                        failure_state TEXT NOT NULL,
                        category TEXT NOT NULL,
                        occurred_at TEXT NOT NULL,
                        FOREIGN KEY(event_key) REFERENCES ingress_events(event_key)
                    );
                    CREATE TABLE IF NOT EXISTS ingress_effects (
                        event_key TEXT PRIMARY KEY,
                        payload_hash TEXT NOT NULL,
                        effect_kind TEXT NOT NULL,
                        committed_at TEXT NOT NULL,
                        FOREIGN KEY(event_key) REFERENCES ingress_events(event_key)
                    );
                    CREATE TABLE IF NOT EXISTS ingress_attachment_sets (
                        event_key TEXT PRIMARY KEY,
                        manifest_hash TEXT NOT NULL,
                        expected_count INTEGER NOT NULL CHECK (expected_count >= 0),
                        state TEXT NOT NULL CHECK (state IN ('prepared', 'committing', 'complete')),
                        updated_at TEXT NOT NULL,
                        FOREIGN KEY(event_key) REFERENCES ingress_events(event_key)
                    );
                    CREATE TABLE IF NOT EXISTS ingress_attachment_items (
                        event_key TEXT NOT NULL,
                        position INTEGER NOT NULL CHECK (position >= 1),
                        source_hash TEXT NOT NULL,
                        kind TEXT NOT NULL,
                        content_sha256 TEXT,
                        size_bytes INTEGER,
                        extension TEXT,
                        state TEXT NOT NULL,
                        artifact_reference TEXT,
                        artifact_sha256 TEXT,
                        updated_at TEXT NOT NULL,
                        PRIMARY KEY(event_key, position),
                        FOREIGN KEY(event_key) REFERENCES ingress_events(event_key)
                    );
                    """
                )
                columns = {
                    row["name"]
                    for row in connection.execute("PRAGMA table_info(ingress_events)")
                }
                migrations = {
                    "requeue_count": (
                        "ALTER TABLE ingress_events ADD COLUMN "
                        "requeue_count INTEGER NOT NULL DEFAULT 0 CHECK (requeue_count >= 0)"
                    ),
                    "last_requeued_at": (
                        "ALTER TABLE ingress_events ADD COLUMN last_requeued_at TEXT"
                    ),
                    "last_requeued_by": (
                        "ALTER TABLE ingress_events ADD COLUMN last_requeued_by TEXT"
                    ),
                    "last_requeue_action_id": (
                        "ALTER TABLE ingress_events ADD COLUMN last_requeue_action_id TEXT"
                    ),
                    "effect_required": (
                        "ALTER TABLE ingress_events ADD COLUMN "
                        "effect_required INTEGER NOT NULL DEFAULT 0 "
                        "CHECK (effect_required IN (0, 1))"
                    ),
                    "serialization_key": (
                        "ALTER TABLE ingress_events ADD COLUMN serialization_key TEXT"
                    ),
                }
                for column, statement in migrations.items():
                    if column not in columns:
                        connection.execute(statement)
                for row in connection.execute(
                    "SELECT event_key, payload_json FROM ingress_events WHERE serialization_key IS NULL"
                ).fetchall():
                    serialization_key = row["event_key"]
                    if row["payload_json"] is not None:
                        try:
                            payload = json.loads(bytes(row["payload_json"]).decode("utf-8"))
                            update_type = payload.get("update_type")
                            if update_type == "message_created":
                                serialization_key = str(
                                    ((payload.get("message") or {}).get("sender") or {}).get(
                                        "user_id", row["event_key"]
                                    )
                                )
                            elif update_type == "message_callback":
                                serialization_key = str(
                                    ((payload.get("callback") or {}).get("user") or {}).get(
                                        "user_id", row["event_key"]
                                    )
                                )
                            else:
                                serialization_key = str(
                                    payload.get("user_id", row["event_key"])
                                )
                        except (UnicodeDecodeError, json.JSONDecodeError):
                            pass
                    connection.execute(
                        "UPDATE ingress_events SET serialization_key = ? WHERE event_key = ?",
                        (serialization_key, row["event_key"]),
                    )
                attachment_columns = {
                    row["name"]
                    for row in connection.execute(
                        "PRAGMA table_info(ingress_attachment_items)"
                    )
                }
                if "artifact_sha256" not in attachment_columns:
                    connection.execute(
                        "ALTER TABLE ingress_attachment_items ADD COLUMN artifact_sha256 TEXT"
                    )
                connection.execute(
                    "INSERT OR REPLACE INTO ingress_metadata(key, value) VALUES ('schema_version', ?)",
                    (SCHEMA_VERSION,),
                )
            finally:
                connection.close()
            self._protect_files()
        except (OSError, sqlite3.Error) as exc:
            raise IngressStorageError(_storage_category(exc)) from exc

    @staticmethod
    def _increment_metric(connection: sqlite3.Connection, metric: str) -> None:
        connection.execute(
            """
            INSERT INTO ingress_metrics(metric, value) VALUES (?, 1)
            ON CONFLICT(metric) DO UPDATE SET value = value + 1
            """,
            (metric,),
        )

    def accept(self, event: NormalizedEvent) -> AcceptResult:
        connection: sqlite3.Connection | None = None
        try:
            connection = self._connect()
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                "SELECT payload_hash, state FROM ingress_events WHERE event_key = ?",
                (event.event_key,),
            ).fetchone()
            if existing is not None:
                if existing["payload_hash"] == event.payload_hash:
                    self._increment_metric(connection, "duplicates")
                    self._commit(connection)
                    self._protect_files()
                    return AcceptResult("duplicate", event.event_key, existing["state"])
                connection.execute(
                    """
                    INSERT INTO ingress_conflicts(
                        event_key, existing_payload_hash, conflicting_payload_hash,
                        first_received_at, last_received_at, occurrences
                    ) VALUES (?, ?, ?, ?, ?, 1)
                    ON CONFLICT(event_key) DO UPDATE SET
                        conflicting_payload_hash = excluded.conflicting_payload_hash,
                        last_received_at = excluded.last_received_at,
                        occurrences = ingress_conflicts.occurrences + 1
                    """,
                    (
                        event.event_key,
                        existing["payload_hash"],
                        event.payload_hash,
                        event.received_at,
                        event.received_at,
                    ),
                )
                self._increment_metric(connection, "conflicts")
                self._commit(connection)
                self._protect_files()
                return AcceptResult("conflict", event.event_key, existing["state"])

            accepted_at = utc_now()
            connection.execute(
                """
                INSERT INTO ingress_events(
                    event_key, source_event_id, event_type, payload_hash, payload_json,
                    received_at, durable_accepted_at, state, attempt, mutation_started,
                    result_category, updated_at, serialization_key
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'accepted', 0, 0, 'accepted', ?, ?)
                """,
                (
                    event.event_key,
                    event.source_event_id,
                    event.event_type,
                    event.payload_hash,
                    event.payload_json,
                    event.received_at,
                    accepted_at,
                    accepted_at,
                    event.serialization_key,
                ),
            )
            self._increment_metric(connection, "accepted")
            self._commit(connection)
            self._protect_files()
            return AcceptResult("accepted", event.event_key, "accepted")
        except Exception as exc:
            if connection is not None:
                try:
                    connection.rollback()
                except sqlite3.Error:
                    pass
            if isinstance(exc, IngressStorageError):
                raise
            raise IngressStorageError(_storage_category(exc)) from exc
        finally:
            if connection is not None:
                connection.close()

    def recover_interrupted(self, batch_size: int = 1000) -> dict[str, int]:
        if batch_size < 1:
            raise ValueError("batch_size must be positive")
        connection: sqlite3.Connection | None = None
        try:
            connection = self._connect()
            connection.execute("BEGIN IMMEDIATE")
            now = utc_now()
            safe = connection.execute(
                """
                UPDATE ingress_events
                SET state = 'accepted', processing_started_at = NULL,
                    result_category = 'recovered_pre_mutation', updated_at = ?
                WHERE event_key IN (
                    SELECT event_key FROM ingress_events
                    WHERE state = 'processing' AND (
                        mutation_started = 0
                        OR EXISTS (
                            SELECT 1 FROM ingress_attachment_sets s
                            WHERE s.event_key = ingress_events.event_key
                              AND s.state != 'complete'
                        )
                    )
                    ORDER BY processing_started_at, event_key LIMIT ?
                )
                """,
                (now, batch_size),
            ).rowcount
            ambiguous = connection.execute(
                """
                UPDATE ingress_events
                SET state = 'failed_terminal', next_attempt_at = NULL,
                    result_category = 'ambiguous',
                    last_error_category = 'interrupted_after_mutation_start', updated_at = ?
                WHERE event_key IN (
                    SELECT event_key FROM ingress_events
                    WHERE state = 'processing' AND mutation_started = 1
                      AND NOT EXISTS (
                          SELECT 1 FROM ingress_attachment_sets s
                          WHERE s.event_key = ingress_events.event_key
                            AND s.state != 'complete'
                      )
                    ORDER BY processing_started_at, event_key LIMIT ?
                )
                """,
                (now, batch_size),
            ).rowcount
            if ambiguous:
                connection.execute(
                    """
                    INSERT INTO ingress_failure_history(
                        event_key, attempt, failure_state, category, occurred_at
                    )
                    SELECT event_key, attempt, 'failed_terminal',
                           'interrupted_after_mutation_start', ?
                    FROM ingress_events
                    WHERE state = 'failed_terminal' AND updated_at = ?
                    """,
                    (now, now),
                )
            self._commit(connection)
            self._protect_files()
            return {"requeued": safe, "ambiguous": ambiguous}
        except Exception as exc:
            if connection is not None:
                try:
                    connection.rollback()
                except sqlite3.Error:
                    pass
            raise IngressStorageError(_storage_category(exc)) from exc
        finally:
            if connection is not None:
                connection.close()

    def claim_next(self) -> ClaimedEvent | None:
        connection: sqlite3.Connection | None = None
        try:
            connection = self._connect()
            connection.execute("BEGIN IMMEDIATE")
            now = utc_now()
            row = connection.execute(
                """
                SELECT e.event_key, e.event_type, e.attempt, e.payload_json,
                       e.serialization_key
                FROM ingress_events e
                WHERE (e.state = 'accepted'
                   OR (e.state = 'failed_retryable' AND e.next_attempt_at <= ?))
                  AND NOT EXISTS (
                      SELECT 1 FROM ingress_events active
                      WHERE active.serialization_key = e.serialization_key
                        AND active.state = 'processing'
                  )
                ORDER BY e.durable_accepted_at, e.event_key
                LIMIT 1
                """,
                (now,),
            ).fetchone()
            if row is None:
                self._commit(connection)
                return None
            if row["payload_json"] is None:
                raise sqlite3.DatabaseError("pending event payload unavailable")
            attempt = int(row["attempt"]) + 1
            changed = connection.execute(
                """
                UPDATE ingress_events
                SET state = 'processing', attempt = ?, processing_started_at = ?,
                    mutation_started = 0, next_attempt_at = NULL,
                    result_category = 'processing', effect_required = 1, updated_at = ?
                WHERE event_key = ? AND state IN ('accepted', 'failed_retryable')
                """,
                (attempt, now, now, row["event_key"]),
            ).rowcount
            if changed != 1:
                connection.rollback()
                return None
            self._commit(connection)
            payload = json.loads(bytes(row["payload_json"]).decode("utf-8"))
            return ClaimedEvent(
                row["event_key"],
                row["event_type"],
                attempt,
                payload,
                row["serialization_key"],
            )
        except Exception as exc:
            if connection is not None:
                try:
                    connection.rollback()
                except sqlite3.Error:
                    pass
            raise IngressStorageError(_storage_category(exc)) from exc
        finally:
            if connection is not None:
                connection.close()

    def _transition(self, event_key: str, sql: str, parameters: tuple[Any, ...]) -> None:
        connection: sqlite3.Connection | None = None
        try:
            connection = self._connect()
            connection.execute("BEGIN IMMEDIATE")
            changed = connection.execute(sql, parameters).rowcount
            if changed != 1:
                raise sqlite3.DatabaseError("invalid ingress state transition")
            self._commit(connection)
            self._protect_files()
        except Exception as exc:
            if connection is not None:
                try:
                    connection.rollback()
                except sqlite3.Error:
                    pass
            raise IngressStorageError(_storage_category(exc)) from exc
        finally:
            if connection is not None:
                connection.close()

    def mark_mutation_started(self, event_key: str) -> None:
        now = utc_now()
        self._transition(
            event_key,
            """
            UPDATE ingress_events SET mutation_started = 1, updated_at = ?
            WHERE event_key = ? AND state = 'processing' AND mutation_started = 0
            """,
            (now, event_key),
        )

    def mark_processed(self, event_key: str, *, effect_kind: str = "dispatch_completed") -> None:
        connection: sqlite3.Connection | None = None
        try:
            connection = self._connect()
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT payload_hash, effect_required FROM ingress_events
                WHERE event_key = ? AND state = 'processing'
                """,
                (event_key,),
            ).fetchone()
            if row is None:
                raise sqlite3.DatabaseError("invalid ingress state transition")
            now = utc_now()
            if int(row["effect_required"]):
                connection.execute(
                    """
                    INSERT INTO ingress_effects(
                        event_key, payload_hash, effect_kind, committed_at
                    ) VALUES (?, ?, ?, ?)
                    ON CONFLICT(event_key) DO UPDATE SET
                        effect_kind = excluded.effect_kind,
                        committed_at = excluded.committed_at
                    WHERE ingress_effects.payload_hash = excluded.payload_hash
                    """,
                    (event_key, row["payload_hash"], effect_kind, now),
                )
            changed = connection.execute(
                """
                UPDATE ingress_events
                SET state = 'processed', processed_at = ?, result_category = 'processed',
                    updated_at = ?
                WHERE event_key = ? AND state = 'processing'
                """,
                (now, now, event_key),
            ).rowcount
            if changed != 1:
                raise sqlite3.DatabaseError("invalid ingress state transition")
            self._commit(connection)
            self._protect_files()
        except Exception as exc:
            if connection is not None:
                try:
                    connection.rollback()
                except sqlite3.Error:
                    pass
            raise IngressStorageError(_storage_category(exc)) from exc
        finally:
            if connection is not None:
                connection.close()

    def prepare_attachment_set(
        self,
        event_key: str,
        descriptors: list[dict[str, str]],
    ) -> None:
        normalized = [
            {
                "position": index,
                "kind": str(item.get("type") or "unknown"),
                "source_hash": hashlib.sha256(
                    _canonical_json(item)
                ).hexdigest(),
            }
            for index, item in enumerate(descriptors, start=1)
        ]
        manifest_hash = hashlib.sha256(_canonical_json({"items": normalized})).hexdigest()
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                "SELECT manifest_hash FROM ingress_attachment_sets WHERE event_key = ?",
                (event_key,),
            ).fetchone()
            if existing is not None and existing["manifest_hash"] != manifest_hash:
                raise sqlite3.DatabaseError("attachment manifest changed for durable event")
            now = utc_now()
            connection.execute(
                """
                INSERT OR IGNORE INTO ingress_attachment_sets(
                    event_key, manifest_hash, expected_count, state, updated_at
                ) VALUES (?, ?, ?, 'prepared', ?)
                """,
                (event_key, manifest_hash, len(normalized), now),
            )
            for item in normalized:
                connection.execute(
                    """
                    INSERT OR IGNORE INTO ingress_attachment_items(
                        event_key, position, source_hash, kind, state, updated_at
                    ) VALUES (?, ?, ?, ?, 'pending', ?)
                    """,
                    (
                        event_key,
                        item["position"],
                        item["source_hash"],
                        item["kind"],
                        now,
                    ),
                )
            connection.commit()
        finally:
            connection.close()
        self._protect_files()

    def record_attachment(
        self,
        event_key: str,
        position: int,
        *,
        state: str,
        content_sha256: str | None = None,
        size_bytes: int | None = None,
        extension: str | None = None,
        artifact_reference: str | None = None,
        artifact_sha256: str | None = None,
    ) -> None:
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                """
                SELECT content_sha256, size_bytes, extension
                FROM ingress_attachment_items
                WHERE event_key = ? AND position = ?
                """,
                (event_key, position),
            ).fetchone()
            if existing is None:
                raise IngressStorageError("PARTIAL_ATTACHMENT")
            comparisons = (
                (content_sha256, existing["content_sha256"]),
                (size_bytes, existing["size_bytes"]),
                (extension, existing["extension"]),
            )
            if any(
                supplied is not None
                and durable is not None
                and supplied != durable
                for supplied, durable in comparisons
            ):
                raise IngressStorageError("PARTIAL_ATTACHMENT")
            changed = connection.execute(
                """
                UPDATE ingress_attachment_items
                SET state = ?, content_sha256 = COALESCE(?, content_sha256),
                    size_bytes = COALESCE(?, size_bytes),
                    extension = COALESCE(?, extension),
                    artifact_reference = COALESCE(?, artifact_reference),
                    artifact_sha256 = COALESCE(?, artifact_sha256),
                    updated_at = ?
                WHERE event_key = ? AND position = ?
                """,
                (
                    state,
                    content_sha256,
                    size_bytes,
                    extension,
                    artifact_reference,
                    artifact_sha256,
                    utc_now(),
                    event_key,
                    position,
                ),
            ).rowcount
            if changed != 1:
                raise sqlite3.DatabaseError("attachment item is not initialized")
            connection.execute(
                """
                UPDATE ingress_attachment_sets SET state = 'committing', updated_at = ?
                WHERE event_key = ? AND state != 'complete'
                """,
                (utc_now(), event_key),
            )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
        self._protect_files()

    def complete_attachment_set(self, event_key: str) -> None:
        terminal = (
            "committed",
            "duplicate",
            "accepted_location",
            "rejected_unsupported",
            "rejected_limit",
            "rejected_too_large",
        )
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT s.expected_count,
                       SUM(CASE WHEN i.state IN (?, ?, ?, ?, ?, ?) THEN 1 ELSE 0 END) AS done
                FROM ingress_attachment_sets s
                LEFT JOIN ingress_attachment_items i ON i.event_key = s.event_key
                WHERE s.event_key = ? GROUP BY s.event_key
                """,
                (*terminal, event_key),
            ).fetchone()
            if row is None or int(row["done"] or 0) != int(row["expected_count"]):
                raise sqlite3.DatabaseError("attachment set is incomplete")
            connection.execute(
                "UPDATE ingress_attachment_sets SET state = 'complete', updated_at = ? WHERE event_key = ?",
                (utc_now(), event_key),
            )
            connection.commit()
        finally:
            connection.close()
        self._protect_files()

    def attachment_set(self, event_key: str) -> dict[str, Any] | None:
        connection = self._connect()
        try:
            header = connection.execute(
                "SELECT * FROM ingress_attachment_sets WHERE event_key = ?",
                (event_key,),
            ).fetchone()
            if header is None:
                return None
            items = connection.execute(
                """
                SELECT position, source_hash, kind, content_sha256, size_bytes,
                       extension, state, artifact_reference, artifact_sha256, updated_at
                FROM ingress_attachment_items WHERE event_key = ? ORDER BY position
                """,
                (event_key,),
            ).fetchall()
            return {**dict(header), "items": [dict(row) for row in items]}
        finally:
            connection.close()

    def reset_attachment(self, event_key: str, position: int) -> None:
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            changed = connection.execute(
                """
                UPDATE ingress_attachment_items
                SET state = 'pending', artifact_reference = NULL,
                    artifact_sha256 = NULL, updated_at = ?
                WHERE event_key = ? AND position = ? AND state = 'committed'
                """,
                (utc_now(), event_key, position),
            ).rowcount
            if changed != 1:
                raise sqlite3.DatabaseError("committed attachment cannot be reset")
            connection.execute(
                "UPDATE ingress_attachment_sets SET state = 'committing', updated_at = ? WHERE event_key = ?",
                (utc_now(), event_key),
            )
            connection.commit()
        finally:
            connection.close()
        self._protect_files()

    def recovery_position(self) -> dict[str, Any]:
        connection = self._connect()
        try:
            row = connection.execute(
                """
                SELECT COALESCE(MAX(rowid), 0) AS high_water,
                       SUM(CASE WHEN state = 'processed' AND effect_required = 1
                                AND NOT EXISTS (
                                    SELECT 1 FROM ingress_effects x
                                    WHERE x.event_key = ingress_events.event_key
                                      AND x.payload_hash = ingress_events.payload_hash
                                ) THEN 1 ELSE 0 END) AS processed_without_effect
                FROM ingress_events
                """
            ).fetchone()
            states = {
                item["state"]: int(item["count"])
                for item in connection.execute(
                    "SELECT state, COUNT(*) AS count FROM ingress_events GROUP BY state"
                )
            }
            return {
                "high_water": int(row["high_water"]),
                "processed_without_effect": int(row["processed_without_effect"] or 0),
                "states": states,
            }
        finally:
            connection.close()

    def reconcile_restored_snapshot(self) -> dict[str, int]:
        """Requeue only claims that provably stopped before business mutation."""
        position = self.recovery_position()
        if position["processed_without_effect"]:
            raise IngressStorageError("SNAPSHOT_INCONSISTENT")
        return self.recover_interrupted()

    def mark_failed_retryable(
        self,
        event_key: str,
        category: str,
        *,
        delay_seconds: int,
        max_attempts: int,
    ) -> str:
        connection: sqlite3.Connection | None = None
        try:
            connection = self._connect()
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT attempt FROM ingress_events WHERE event_key = ? AND state = 'processing'",
                (event_key,),
            ).fetchone()
            if row is None:
                raise sqlite3.DatabaseError("invalid retry transition")
            now = datetime.now(timezone.utc)
            if int(row["attempt"]) >= max_attempts:
                state = "failed_terminal"
                result = "retry_exhausted"
                next_attempt_at = None
            else:
                state = "failed_retryable"
                result = "retry_scheduled"
                next_attempt_at = (now + timedelta(seconds=delay_seconds)).isoformat(
                    timespec="milliseconds"
                )
            connection.execute(
                """
                UPDATE ingress_events
                SET state = ?, next_attempt_at = ?, result_category = ?,
                    last_error_category = ?, updated_at = ?
                WHERE event_key = ? AND state = 'processing'
                """,
                (
                    state,
                    next_attempt_at,
                    result,
                    category,
                    now.isoformat(timespec="milliseconds"),
                    event_key,
                ),
            )
            connection.execute(
                """
                INSERT INTO ingress_failure_history(
                    event_key, attempt, failure_state, category, occurred_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    event_key,
                    int(row["attempt"]),
                    state,
                    category,
                    now.isoformat(timespec="milliseconds"),
                ),
            )
            self._commit(connection)
            self._protect_files()
            return state
        except Exception as exc:
            if connection is not None:
                try:
                    connection.rollback()
                except sqlite3.Error:
                    pass
            raise IngressStorageError(_storage_category(exc)) from exc
        finally:
            if connection is not None:
                connection.close()

    def mark_failed_terminal(self, event_key: str, category: str) -> None:
        connection: sqlite3.Connection | None = None
        try:
            connection = self._connect()
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT attempt FROM ingress_events WHERE event_key = ? AND state = 'processing'",
                (event_key,),
            ).fetchone()
            if row is None:
                raise sqlite3.DatabaseError("invalid ingress state transition")
            now = utc_now()
            changed = connection.execute(
                """
                UPDATE ingress_events
                SET state = 'failed_terminal', next_attempt_at = NULL,
                    result_category = 'ambiguous', last_error_category = ?, updated_at = ?
                WHERE event_key = ? AND state = 'processing'
                """,
                (category, now, event_key),
            ).rowcount
            if changed != 1:
                raise sqlite3.DatabaseError("invalid ingress state transition")
            connection.execute(
                """
                INSERT INTO ingress_failure_history(
                    event_key, attempt, failure_state, category, occurred_at
                ) VALUES (?, ?, 'failed_terminal', ?, ?)
                """,
                (event_key, int(row["attempt"]), category, now),
            )
            self._commit(connection)
            self._protect_files()
        except Exception as exc:
            if connection is not None:
                try:
                    connection.rollback()
                except sqlite3.Error:
                    pass
            raise IngressStorageError(_storage_category(exc)) from exc
        finally:
            if connection is not None:
                connection.close()

    def requeue_failed_terminal(
        self,
        event_key: str,
        *,
        expected_state_token: str,
        operator: str,
        action_id: str,
    ) -> RequeueResult:
        """CAS transition for an explicit, audited operator recovery."""
        if not EVENT_KEY_PATTERN.fullmatch(event_key):
            raise IngressRequeueError("not_found")
        connection: sqlite3.Connection | None = None
        try:
            connection = self._connect()
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT event_key, payload_hash, payload_json, state, attempt,
                       updated_at, requeue_count, last_error_category
                FROM ingress_events WHERE event_key = ?
                """,
                (event_key,),
            ).fetchone()
            if row is None:
                raise IngressRequeueError("not_found")
            if ingress_state_token(row) != expected_state_token:
                raise IngressRequeueError("stale_ingress_state")
            if row["state"] != "failed_terminal":
                raise IngressRequeueError("illegal_ingress_state")
            if row["payload_json"] is None:
                raise IngressRequeueError("ingress_payload_unavailable")
            conflict = connection.execute(
                "SELECT 1 FROM ingress_conflicts WHERE event_key = ?",
                (event_key,),
            ).fetchone()
            if conflict is not None:
                raise IngressRequeueError("ingress_payload_conflict")
            now = utc_now()
            retry_count = int(row["requeue_count"]) + 1
            changed = connection.execute(
                """
                UPDATE ingress_events
                SET state = 'accepted', processing_started_at = NULL,
                    mutation_started = 0, next_attempt_at = NULL,
                    result_category = 'operator_requeued',
                    requeue_count = ?, last_requeued_at = ?,
                    last_requeued_by = ?, last_requeue_action_id = ?, updated_at = ?
                WHERE event_key = ? AND state = 'failed_terminal'
                  AND updated_at = ? AND requeue_count = ?
                """,
                (
                    retry_count,
                    now,
                    operator,
                    action_id,
                    now,
                    event_key,
                    row["updated_at"],
                    int(row["requeue_count"]),
                ),
            ).rowcount
            if changed != 1:
                raise IngressRequeueError("stale_ingress_state")
            self._increment_metric(connection, "operator_requeues")
            self._commit(connection)
            self._protect_files()
            return RequeueResult(
                event_key=event_key,
                previous_state="failed_terminal",
                state="accepted",
                retry_count=retry_count,
                requeued_at=now,
            )
        except IngressRequeueError:
            if connection is not None:
                connection.rollback()
            raise
        except Exception as exc:
            if connection is not None:
                try:
                    connection.rollback()
                except sqlite3.Error:
                    pass
            raise IngressStorageError(_storage_category(exc)) from exc
        finally:
            if connection is not None:
                connection.close()

    def redact_processed_payloads(self, older_than_days: int) -> int:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=older_than_days)).isoformat(
            timespec="milliseconds"
        )
        connection: sqlite3.Connection | None = None
        try:
            connection = self._connect()
            connection.execute("BEGIN IMMEDIATE")
            changed = connection.execute(
                """
                UPDATE ingress_events SET payload_json = NULL, updated_at = ?
                WHERE state = 'processed' AND processed_at < ? AND payload_json IS NOT NULL
                """,
                (utc_now(), cutoff),
            ).rowcount
            self._commit(connection)
            self._protect_files()
            return changed
        except Exception as exc:
            if connection is not None:
                try:
                    connection.rollback()
                except sqlite3.Error:
                    pass
            raise IngressStorageError(_storage_category(exc)) from exc
        finally:
            if connection is not None:
                connection.close()

    def status(self) -> dict[str, Any]:
        connection: sqlite3.Connection | None = None
        try:
            connection = self._connect()
            counts = {state: 0 for state in EVENT_STATES}
            for row in connection.execute(
                "SELECT state, COUNT(*) AS count FROM ingress_events GROUP BY state"
            ):
                counts[row["state"]] = int(row["count"])
            metrics = {"accepted": 0, "duplicates": 0, "conflicts": 0, "operator_requeues": 0}
            for row in connection.execute("SELECT metric, value FROM ingress_metrics"):
                if row["metric"] in metrics:
                    metrics[row["metric"]] = int(row["value"])
            oldest = connection.execute(
                """
                SELECT MIN(durable_accepted_at) AS value FROM ingress_events
                WHERE state IN ('accepted', 'processing', 'failed_retryable')
                """
            ).fetchone()["value"]
            settings = {
                "journal_mode": connection.execute("PRAGMA journal_mode").fetchone()[0],
                "synchronous": int(connection.execute("PRAGMA synchronous").fetchone()[0]),
                "schema_version": connection.execute(
                    "SELECT value FROM ingress_metadata WHERE key = 'schema_version'"
                ).fetchone()[0],
            }
            return {
                "database": str(self.path),
                "states": counts,
                "metrics": metrics,
                "oldest_pending_at": oldest,
                "settings": settings,
            }
        except Exception as exc:
            raise IngressStorageError(_storage_category(exc)) from exc
        finally:
            if connection is not None:
                connection.close()

    def event_state(self, event_key: str) -> dict[str, Any] | None:
        connection = self._connect()
        try:
            row = connection.execute(
                """
                SELECT event_key, payload_hash, state, attempt, mutation_started,
                       result_category, last_error_category, updated_at,
                       requeue_count, last_requeued_at, last_requeued_by,
                       last_requeue_action_id
                FROM ingress_events WHERE event_key = ?
                """,
                (event_key,),
            ).fetchone()
            return dict(row) if row is not None else None
        finally:
            connection.close()
