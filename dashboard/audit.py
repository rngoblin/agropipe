"""Append-only, tamper-evident audit trail for operator actions."""
from __future__ import annotations

import json
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from safe_errors import sanitize_log_record

from state_atomicity import (
    AtomicStateError,
    atomic_write_json,
    canonical_json_bytes,
    fsync_directory,
    sha256_bytes,
    state_lock,
)


AUDIT_SCHEMA = "agro.dashboard-audit/v1.0"
AUDIT_CHECKPOINT_SCHEMA = "agro.dashboard-audit-checkpoint/v1.0"
ZERO_HASH = "0" * 64


class AuditIntegrityError(RuntimeError):
    pass


class AuditWriteError(RuntimeError):
    pass


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class AuditLog:
    """Verified hash-chain with O(1) steady-state append.

    The JSONL file remains the source of truth. A small checkpoint is accepted
    only after a full scan proves that it describes the current log or one of
    its valid historical prefixes. Any external log change invalidates the
    in-process tail and forces another full verification before mutation.
    """

    def __init__(
        self,
        path: Path,
        *,
        warning_bytes: int = 50 * 1024 * 1024,
        fault_hook: Callable[[str, Path], None] | None = None,
        sync_checkpoint_on_init: bool = True,
    ):
        self.path = Path(path)
        self.checkpoint_path = self.path.with_name(self.path.name + ".checkpoint.json")
        self.warning_bytes = max(1, int(warning_bytes))
        self._fault_hook = fault_hook
        self._lock = threading.Lock()
        self._tail_hash = ZERO_HASH
        self._entry_count = 0
        self._byte_offset = 0
        self._log_signature: tuple[int, int, int, int] | None = None
        self._startup_error: RuntimeError | None = None
        try:
            self._refresh_verified_tail(
                sync_checkpoint=self.path.exists() and sync_checkpoint_on_init
            )
        except (AuditIntegrityError, AuditWriteError) as exc:
            self._startup_error = exc

    def _fault(self, name: str, path: Path) -> None:
        if self._fault_hook is not None:
            self._fault_hook(name, path)

    def _signature(self) -> tuple[int, int, int, int] | None:
        if not self.path.is_file():
            return None
        stat_result = self.path.stat()
        return (
            int(stat_result.st_ino),
            int(stat_result.st_size),
            int(stat_result.st_mtime_ns),
            int(stat_result.st_ctime_ns),
        )

    def _load_checkpoint(self) -> dict[str, Any] | None:
        if not self.checkpoint_path.exists():
            return None
        if not self.checkpoint_path.is_file() or self.checkpoint_path.is_symlink():
            raise AuditIntegrityError("audit_checkpoint_unsafe")
        try:
            value = json.loads(self.checkpoint_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise AuditIntegrityError("audit_checkpoint_invalid") from exc
        if not isinstance(value, dict) or value.get("schema") != AUDIT_CHECKPOINT_SCHEMA:
            raise AuditIntegrityError("audit_checkpoint_invalid")
        if (
            not isinstance(value.get("last_hash"), str)
            or not isinstance(value.get("byte_offset"), int)
            or value["byte_offset"] < 0
            or not isinstance(value.get("entry_count"), int)
            or value["entry_count"] < 0
        ):
            raise AuditIntegrityError("audit_checkpoint_invalid")
        return value

    def _scan(
        self,
        *,
        keep_rows: bool,
    ) -> tuple[list[dict[str, Any]], str, int, int, dict[str, Any] | None]:
        checkpoint = self._load_checkpoint()
        if not self.path.exists():
            if checkpoint is not None:
                raise AuditIntegrityError("audit_checkpoint_without_log")
            return [], ZERO_HASH, 0, 0, None
        if not self.path.is_file() or self.path.is_symlink():
            raise AuditIntegrityError("audit_path_unsafe")

        rows: list[dict[str, Any]] = []
        previous_hash = ZERO_HASH
        byte_offset = 0
        entry_count = 0
        checkpoint_matched = checkpoint is None
        try:
            stream = self.path.open("rb")
        except OSError as exc:
            raise AuditIntegrityError("audit_unreadable") from exc
        with stream:
            for raw_line in stream:
                if not raw_line.endswith(b"\n"):
                    raise AuditIntegrityError("audit_truncated_record")
                byte_offset += len(raw_line)
                entry_count += 1
                try:
                    line = raw_line.decode("utf-8")
                    loaded = json.loads(line)
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise AuditIntegrityError("audit_invalid_json") from exc
                if not isinstance(loaded, dict):
                    raise AuditIntegrityError("audit_invalid_record")
                row = dict(loaded)
                entry_hash = row.pop("entry_hash", None)
                if row.get("previous_hash") != previous_hash:
                    raise AuditIntegrityError("audit_chain_broken")
                calculated = sha256_bytes(canonical_json_bytes(row))
                if entry_hash != calculated:
                    raise AuditIntegrityError("audit_hash_mismatch")
                previous_hash = entry_hash
                if keep_rows:
                    row["entry_hash"] = entry_hash
                    rows.append(row)
                if checkpoint is not None and byte_offset == checkpoint["byte_offset"]:
                    checkpoint_matched = (
                        checkpoint["entry_count"] == entry_count
                        and checkpoint["last_hash"] == previous_hash
                    )
        if checkpoint is not None and checkpoint["byte_offset"] == 0:
            checkpoint_matched = (
                checkpoint["entry_count"] == 0
                and checkpoint["last_hash"] == ZERO_HASH
            )
        if checkpoint is not None and not checkpoint_matched:
            raise AuditIntegrityError("audit_checkpoint_mismatch")
        return rows, previous_hash, entry_count, byte_offset, checkpoint

    def _checkpoint_payload(self) -> dict[str, Any]:
        return {
            "schema": AUDIT_CHECKPOINT_SCHEMA,
            "last_hash": self._tail_hash,
            "byte_offset": self._byte_offset,
            "entry_count": self._entry_count,
            "verified_at": _timestamp(),
        }

    def _sync_checkpoint(self) -> None:
        self._fault("before_checkpoint_write", self.checkpoint_path)
        try:
            atomic_write_json(
                self.checkpoint_path,
                self._checkpoint_payload(),
                mode=0o600,
            )
        except (AtomicStateError, OSError, ValueError) as exc:
            raise AuditWriteError("audit_checkpoint_write_failed") from exc
        self._fault("after_checkpoint_write", self.checkpoint_path)

    def _refresh_verified_tail(self, *, sync_checkpoint: bool) -> list[dict[str, Any]]:
        rows, tail_hash, count, offset, checkpoint = self._scan(keep_rows=True)
        self._tail_hash = tail_hash
        self._entry_count = count
        self._byte_offset = offset
        self._log_signature = self._signature()
        self._startup_error = None
        if sync_checkpoint and (
            checkpoint is None
            or checkpoint["last_hash"] != tail_hash
            or checkpoint["entry_count"] != count
            or checkpoint["byte_offset"] != offset
        ):
            self._sync_checkpoint()
        return rows

    def verify(self) -> dict[str, Any]:
        with self._lock:
            try:
                self._refresh_verified_tail(sync_checkpoint=True)
            except (AuditIntegrityError, AuditWriteError) as exc:
                self._startup_error = exc
                raise
            return self.diagnostics()

    def _ensure_appendable(self) -> None:
        if self._startup_error is not None:
            raise self._startup_error
        if self._signature() != self._log_signature:
            self._refresh_verified_tail(sync_checkpoint=True)
        else:
            checkpoint = self._load_checkpoint()
            if checkpoint is None:
                self._sync_checkpoint()
            elif (
                checkpoint["last_hash"] != self._tail_hash
                or checkpoint["entry_count"] != self._entry_count
                or checkpoint["byte_offset"] != self._byte_offset
            ):
                self._refresh_verified_tail(sync_checkpoint=True)

    def _append_bytes(self, content: bytes) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        existed = self.path.exists()
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
        descriptor = os.open(self.path, flags, 0o600)
        try:
            try:
                os.fchmod(descriptor, 0o600)
            except OSError:
                pass
            written = os.write(descriptor, content)
            if written != len(content):
                raise OSError("short audit append")
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        if not existed:
            fsync_directory(self.path.parent)

    def append(
        self,
        *,
        action_id: str,
        operator: str,
        action: str,
        result: str,
        case_id: str | None = None,
        target_id: str | None = None,
        old_revision: str | None = None,
        old_state: str | None = None,
        new_revision: str | None = None,
        new_state: str | None = None,
        artifact_hash: str | None = None,
        message_code: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        with self._lock, state_lock(self.path):
            self._ensure_appendable()
            row: dict[str, Any] = {
                "schema": AUDIT_SCHEMA,
                "event_id": "audit_" + uuid.uuid4().hex,
                "action_id": action_id,
                "timestamp": _timestamp(),
                "operator": operator,
                "case_id": case_id,
                "target_id": target_id,
                "old_revision": old_revision,
                "old_state": old_state,
                "action": action,
                "new_revision": new_revision,
                "new_state": new_state,
                "result": result,
                "artifact_hash": artifact_hash,
                "message_code": message_code,
                "details": sanitize_log_record(details or {}),
                "previous_hash": self._tail_hash,
            }
            row["entry_hash"] = sha256_bytes(canonical_json_bytes(row))
            serialized = (
                json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n"
            ).encode("utf-8")
            self._fault("before_log_append", self.path)
            try:
                self._append_bytes(serialized)
            except OSError as exc:
                raise AuditWriteError("audit_append_failed") from exc
            self._fault("after_log_append", self.path)
            self._tail_hash = row["entry_hash"]
            self._entry_count += 1
            self._byte_offset += len(serialized)
            self._log_signature = self._signature()
            self._sync_checkpoint()
            return row

    def start(
        self,
        *,
        operator: str,
        action: str,
        case_id: str | None = None,
        target_id: str | None = None,
        old_revision: str | None = None,
        old_state: str | None = None,
        artifact_hash: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> str:
        action_id = "action_" + uuid.uuid4().hex
        self.append(
            action_id=action_id,
            operator=operator,
            action=action,
            result="started",
            case_id=case_id,
            target_id=target_id,
            old_revision=old_revision,
            old_state=old_state,
            artifact_hash=artifact_hash,
            details=details,
        )
        return action_id

    def recent(self, limit: int = 200) -> tuple[list[dict[str, Any]], str | None]:
        with self._lock:
            try:
                rows = self._refresh_verified_tail(sync_checkpoint=False)
            except (AuditIntegrityError, AuditWriteError) as exc:
                self._startup_error = exc
                return [], str(exc)
        return list(reversed(rows[-max(1, min(limit, 500)):])), None

    def unresolved_actions(self) -> tuple[list[dict[str, Any]], str | None]:
        """Return started mutations with neither completion nor reconciliation."""
        with self._lock:
            try:
                rows = self._refresh_verified_tail(sync_checkpoint=False)
            except (AuditIntegrityError, AuditWriteError) as exc:
                self._startup_error = exc
                return [], str(exc)
        terminal = {
            row.get("action_id")
            for row in rows
            if row.get("result") in {"completed", "failed_before_mutation"}
        }
        reconciled = {
            row.get("details", {}).get("reconciles_action_id")
            for row in rows
            if row.get("action") == "reconcile_audit_action"
            and row.get("result") == "completed"
            and isinstance(row.get("details"), dict)
        }
        unresolved = [
            row
            for row in rows
            if row.get("result") == "started"
            and row.get("action_id") not in terminal
            and row.get("action_id") not in reconciled
        ]
        return unresolved, None

    def diagnostics(self) -> dict[str, Any]:
        size = self._signature()[1] if self._signature() is not None else 0
        return {
            "entry_count": self._entry_count,
            "last_hash": self._tail_hash,
            "byte_size": size,
            "warning_threshold_bytes": self.warning_bytes,
            "size_warning": size >= self.warning_bytes,
            "checkpoint": str(self.checkpoint_path),
            "integrity": "invalid" if self._startup_error is not None else "valid",
            "error": str(self._startup_error) if self._startup_error is not None else None,
        }
