"""Read-only diagnostics for the durable webhook ingress ledger."""
from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from webhook_ingress import ingress_state_token


@dataclass(frozen=True)
class IngressEventView:
    opaque_id: str
    event_type: str
    received_at: str
    processed_at: str | None
    state: str
    attempt: int
    result_category: str | None
    error_category: str | None
    duration_ms: int | None
    requeue_count: int
    last_requeued_at: str | None
    can_requeue: bool
    event_key_token: str
    expected_state_token: str


def _opaque(value: str) -> str:
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()
    return "evt_" + digest[:16]


def _duration_ms(start: str | None, end: str | None) -> int | None:
    if not start or not end:
        return None
    try:
        delta = datetime.fromisoformat(end) - datetime.fromisoformat(start)
    except ValueError:
        return None
    return max(0, round(delta.total_seconds() * 1000))


class IngressReader:
    def __init__(self, path: Path):
        self.path = Path(path)

    def _connect(self) -> sqlite3.Connection:
        uri = f"file:{quote(str(self.path.resolve()))}?mode=ro"
        connection = sqlite3.connect(uri, uri=True, timeout=2)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        connection.execute("PRAGMA busy_timeout=2000")
        return connection

    def snapshot(self, limit: int = 100) -> dict[str, Any]:
        empty = {
            "available": False,
            "quick_check": "unavailable",
            "states": {
                "accepted": 0,
                "processing": 0,
                "processed": 0,
                "failed_retryable": 0,
                "failed_terminal": 0,
            },
            "metrics": {
                "accepted": 0,
                "duplicates": 0,
                "conflicts": 0,
                "operator_requeues": 0,
            },
            "events": [],
            "conflicts": [],
            "error": "ledger_unavailable",
        }
        if not self.path.is_file():
            return empty
        try:
            connection = self._connect()
            try:
                quick_check = str(connection.execute("PRAGMA quick_check(1)").fetchone()[0])
                states = dict(empty["states"])
                for row in connection.execute(
                    "SELECT state, COUNT(*) AS count FROM ingress_events GROUP BY state"
                ):
                    if row["state"] in states:
                        states[row["state"]] = int(row["count"])
                metrics = dict(empty["metrics"])
                for row in connection.execute("SELECT metric, value FROM ingress_metrics"):
                    if row["metric"] in metrics:
                        metrics[row["metric"]] = int(row["value"])
                rows = connection.execute(
                    """
                    SELECT event_key, event_type, received_at, durable_accepted_at,
                           processing_started_at, processed_at, updated_at, state,
                           attempt, result_category, last_error_category,
                           payload_hash, payload_json, requeue_count,
                           last_requeued_at,
                           EXISTS(
                               SELECT 1 FROM ingress_conflicts c
                               WHERE c.event_key = ingress_events.event_key
                           ) AS has_conflict
                    FROM ingress_events
                    ORDER BY durable_accepted_at DESC, event_key DESC
                    LIMIT ?
                    """,
                    (max(1, min(limit, 500)),),
                ).fetchall()
                events = [
                    IngressEventView(
                        opaque_id=_opaque(row["event_key"]),
                        event_type=row["event_type"],
                        received_at=row["received_at"],
                        processed_at=row["processed_at"],
                        state=row["state"],
                        attempt=int(row["attempt"]),
                        result_category=row["result_category"],
                        error_category=row["last_error_category"],
                        duration_ms=_duration_ms(
                            row["processing_started_at"] or row["durable_accepted_at"],
                            row["processed_at"] or row["updated_at"],
                        ),
                        requeue_count=int(row["requeue_count"]),
                        last_requeued_at=row["last_requeued_at"],
                        can_requeue=(
                            row["state"] == "failed_terminal"
                            and row["payload_json"] is not None
                            and not bool(row["has_conflict"])
                        ),
                        event_key_token=row["event_key"],
                        expected_state_token=ingress_state_token(row),
                    )
                    for row in rows
                ]
                conflict_rows = connection.execute(
                    """
                    SELECT event_key, first_received_at, last_received_at, occurrences
                    FROM ingress_conflicts
                    ORDER BY last_received_at DESC
                    LIMIT 100
                    """
                ).fetchall()
                conflicts = [
                    {
                        "opaque_id": _opaque(row["event_key"]),
                        "first_received_at": row["first_received_at"],
                        "last_received_at": row["last_received_at"],
                        "occurrences": int(row["occurrences"]),
                    }
                    for row in conflict_rows
                ]
                return {
                    "available": True,
                    "quick_check": quick_check,
                    "states": states,
                    "metrics": metrics,
                    "events": events,
                    "conflicts": conflicts,
                    "error": None,
                }
            finally:
                connection.close()
        except (OSError, sqlite3.Error, KeyError, TypeError, ValueError):
            return empty
