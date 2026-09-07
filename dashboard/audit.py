"""Append-only, tamper-evident audit trail for operator actions."""
from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from state_atomicity import atomic_append_text, canonical_json_bytes, sha256_bytes


AUDIT_SCHEMA = "agro.dashboard-audit/v1.0"


class AuditIntegrityError(RuntimeError):
    pass


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class AuditLog:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()

    def _verified_rows(self) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        rows: list[dict[str, Any]] = []
        previous_hash = "0" * 64
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except OSError as exc:
            raise AuditIntegrityError("audit_unreadable") from exc
        for line in lines:
            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:
                raise AuditIntegrityError("audit_invalid_json") from exc
            entry_hash = row.pop("entry_hash", None)
            if row.get("previous_hash") != previous_hash:
                raise AuditIntegrityError("audit_chain_broken")
            calculated = sha256_bytes(canonical_json_bytes(row))
            if entry_hash != calculated:
                raise AuditIntegrityError("audit_hash_mismatch")
            row["entry_hash"] = entry_hash
            rows.append(row)
            previous_hash = entry_hash
        return rows

    def append(
        self,
        *,
        action_id: str,
        operator: str,
        action: str,
        result: str,
        case_id: str | None = None,
        old_revision: str | None = None,
        old_state: str | None = None,
        new_revision: str | None = None,
        new_state: str | None = None,
        artifact_hash: str | None = None,
        message_code: str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            rows = self._verified_rows()
            previous_hash = rows[-1]["entry_hash"] if rows else "0" * 64
            row: dict[str, Any] = {
                "schema": AUDIT_SCHEMA,
                "event_id": "audit_" + uuid.uuid4().hex,
                "action_id": action_id,
                "timestamp": _timestamp(),
                "operator": operator,
                "case_id": case_id,
                "old_revision": old_revision,
                "old_state": old_state,
                "action": action,
                "new_revision": new_revision,
                "new_state": new_state,
                "result": result,
                "artifact_hash": artifact_hash,
                "message_code": message_code,
                "previous_hash": previous_hash,
            }
            row["entry_hash"] = sha256_bytes(canonical_json_bytes(row))
            atomic_append_text(
                self.path,
                json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n",
                mode=0o600,
            )
            return row

    def start(
        self,
        *,
        operator: str,
        action: str,
        case_id: str | None = None,
        old_revision: str | None = None,
        old_state: str | None = None,
        artifact_hash: str | None = None,
    ) -> str:
        action_id = "action_" + uuid.uuid4().hex
        self.append(
            action_id=action_id,
            operator=operator,
            action=action,
            result="started",
            case_id=case_id,
            old_revision=old_revision,
            old_state=old_state,
            artifact_hash=artifact_hash,
        )
        return action_id

    def recent(self, limit: int = 200) -> tuple[list[dict[str, Any]], str | None]:
        try:
            rows = self._verified_rows()
        except AuditIntegrityError as exc:
            return [], str(exc)
        return list(reversed(rows[-max(1, min(limit, 500)):])), None
