from __future__ import annotations

import json
from pathlib import Path

import pytest

from dashboard.audit import AuditIntegrityError, AuditLog


def _audit_with_rows(path: Path, count: int = 4) -> AuditLog:
    audit = AuditLog(path, warning_bytes=512)
    for index in range(count):
        audit.append(
            action_id=f"action_{index:032x}",
            operator="operator",
            action="synthetic_action",
            result="completed",
            message_code=f"row_{index}",
        )
    return audit


def _rewrite_lines(path: Path, mutate) -> None:
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    path.write_text("".join(mutate(lines)), encoding="utf-8")


def _change_old_byte(lines):
    lines[0] = lines[0].replace("operator", "operat0r", 1)
    return lines


def _delete_middle(lines):
    return lines[:1] + lines[2:]


def _swap_middle(lines):
    lines[1], lines[2] = lines[2], lines[1]
    return lines


def _change_field(lines, field):
    row = json.loads(lines[1])
    row[field] = "f" * 64
    lines[1] = json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n"
    return lines


@pytest.mark.parametrize(
    "mutation",
    [
        _change_old_byte,
        _delete_middle,
        _swap_middle,
        lambda lines: _change_field(lines, "previous_hash"),
        lambda lines: _change_field(lines, "entry_hash"),
        lambda lines: lines + ["{garbage"],
        lambda lines: lines[:-1] + [lines[-1][:-8]],
    ],
    ids=[
        "old-byte",
        "middle-delete",
        "record-reorder",
        "previous-hash",
        "entry-hash",
        "garbage-json",
        "truncated-last-record",
    ],
)
def test_audit_tampering_is_detected_and_mutation_fails_closed(tmp_path, mutation):
    path = tmp_path / "audit.jsonl"
    _audit_with_rows(path)
    _rewrite_lines(path, mutation)

    restarted = AuditLog(path)
    diagnostics = restarted.diagnostics()
    assert diagnostics["integrity"] == "invalid"
    rows, error = restarted.recent()
    assert rows == []
    assert error is not None
    with pytest.raises(AuditIntegrityError):
        restarted.append(
            action_id="action_" + "9" * 32,
            operator="operator",
            action="must_not_append",
            result="started",
        )


def test_steady_state_append_does_not_rescan_history(tmp_path, monkeypatch):
    path = tmp_path / "audit.jsonl"
    audit = _audit_with_rows(path, count=10)

    def unexpected_scan(*args, **kwargs):
        raise AssertionError("steady-state append rescanned the full audit log")

    monkeypatch.setattr(audit, "_scan", unexpected_scan)
    for index in range(50):
        audit.append(
            action_id=f"action_{index + 100:032x}",
            operator="operator",
            action="bulk_append",
            result="completed",
        )
    assert audit.diagnostics()["entry_count"] == 60
    assert audit.diagnostics()["size_warning"] is True


def test_restart_verifies_history_and_continues_chain(tmp_path):
    path = tmp_path / "audit.jsonl"
    first = _audit_with_rows(path, count=3)
    previous = first.diagnostics()["entry_count"]
    restarted = AuditLog(path)
    restarted.append(
        action_id="action_" + "a" * 32,
        operator="operator",
        action="after_restart",
        result="completed",
    )
    rows, error = restarted.recent()
    assert error is None
    assert len(rows) == previous + 1
    assert rows[0]["previous_hash"] == rows[1]["entry_hash"]


def test_corrupted_checkpoint_cannot_authorize_append(tmp_path):
    path = tmp_path / "audit.jsonl"
    first = _audit_with_rows(path)
    first.checkpoint_path.write_text('{"schema":"wrong"}\n', encoding="utf-8")
    restarted = AuditLog(path)
    assert restarted.diagnostics()["integrity"] == "invalid"
    with pytest.raises(AuditIntegrityError, match="audit_checkpoint_invalid"):
        restarted.append(
            action_id="action_" + "b" * 32,
            operator="operator",
            action="blocked",
            result="started",
        )


def test_complete_append_with_stale_checkpoint_recovers_after_restart(tmp_path):
    path = tmp_path / "audit.jsonl"
    audit = _audit_with_rows(path, count=2)

    def crash_after_append(name, target):
        if name == "after_log_append":
            raise RuntimeError("synthetic crash after durable log append")

    audit._fault_hook = crash_after_append
    with pytest.raises(RuntimeError, match="synthetic crash"):
        audit.append(
            action_id="action_" + "c" * 32,
            operator="operator",
            action="crash_window",
            result="completed",
        )

    restarted = AuditLog(path)
    assert restarted.diagnostics()["integrity"] == "valid"
    assert restarted.diagnostics()["entry_count"] == 3
    restarted.append(
        action_id="action_" + "d" * 32,
        operator="operator",
        action="after_recovery",
        result="completed",
    )
    assert restarted.diagnostics()["entry_count"] == 4
