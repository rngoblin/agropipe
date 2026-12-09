from __future__ import annotations

import json
from pathlib import Path

import pytest

import case_state
import dashboard.config as dashboard_config
import dashboard.data as dashboard_data
from dashboard.audit import AuditLog
from dashboard.lifecycle import derive_case_lifecycle
from dashboard.services import CaseCommandService, CommandError, observe_case
from state_atomicity import (
    atomic_write_bytes,
    atomic_write_json,
    atomic_write_text,
    recovery_snapshot_lock,
)


REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def control_env(tmp_path, monkeypatch):
    cases = tmp_path / "cases"
    state = tmp_path / "state"
    cases.mkdir()
    state.mkdir()
    monkeypatch.setattr(dashboard_config, "CASES_DIR", cases)
    monkeypatch.setattr(dashboard_config, "DRAFTS_DIR", cases / "_draft")
    audit = AuditLog(state / "dashboard_audit.jsonl")
    return cases, audit, CaseCommandService(cases, audit)


def _published_case(cases: Path, name: str) -> Path:
    case_dir = cases / name
    case_dir.mkdir()
    payload = json.loads(
        (REPO / "experiments/visual-v2/fixtures/buguruslan_corn.json").read_text(
            encoding="utf-8"
        )
    )
    payload["meta"]["case_id"] = name
    payload["photos"] = []
    atomic_write_json(case_dir / "case.json", payload)
    atomic_write_text(
        case_dir / "intake.md",
        "культура: кукуруза\nрегион: Самарская область\nmax_user_id: 4242\n",
    )
    conclusion = case_dir / f"{name}_zakluchenie.pdf"
    decision = case_dir / f"{name}_list.pdf"
    atomic_write_bytes(conclusion, b"%PDF-1.4\nconclusion\n")
    report = case_dir / f"{name}_otchet.pdf"
    atomic_write_bytes(decision, b"%PDF-1.4\nlist\n")
    atomic_write_bytes(report, b"%PDF-1.4\nreport\n")
    case_state.write_publication_manifest(
        case_dir,
        case_dir / "case.json",
        [("report_pdf", report), ("zakluchenie_pdf", conclusion), ("list_pdf", decision)],
    )
    return case_dir


def _classify(service: CaseCommandService, case_dir: Path, value: str) -> None:
    before = observe_case(case_dir)
    service.classify(
        operator="operator",
        case_id=case_dir.name,
        classification=value,
        expected_state_token=before.state_token,
    )


def _approve(service: CaseCommandService, case_dir: Path) -> None:
    before = observe_case(case_dir)
    service.approve(
        operator="operator",
        case_id=case_dir.name,
        expected_state_token=before.state_token,
        expected_revision=before.revision or "",
        expected_artifact_sha256=before.artifact_sha256 or "",
    )


def _transition(
    service: CaseCommandService,
    case_dir: Path,
    target: str,
    expected: str,
    reason: str = "synthetic operator reason",
):
    before = observe_case(case_dir)
    return service.transition_operator_state(
        operator="operator",
        case_id=case_dir.name,
        target_state=target,
        expected_operator_state=expected,
        expected_state_token=before.state_token,
        reason=reason,
    )


def _delete(service: CaseCommandService, case_dir: Path):
    before = observe_case(case_dir)
    return service.permanently_delete_test_case(
        operator="operator",
        case_id=case_dir.name,
        expected_operator_state="ARCHIVED",
        expected_state_token=before.state_token,
        confirmation=case_dir.name,
        reason="synthetic cleanup",
    )


def test_ready_to_send_is_derived_and_hold_resume_recomputes(control_env):
    cases, _, service = control_env
    case_dir = _published_case(cases, "ready_case")
    _classify(service, case_dir, "client")
    assert derive_case_lifecycle(case_dir).technical_stage == "APPROVAL_REQUIRED"
    _approve(service, case_dir)
    ready = derive_case_lifecycle(case_dir)
    assert ready.ready_to_send is True
    assert ready.technical_stage == "READY_TO_SEND"
    assert ready.delivery_state == "READY_TO_SEND"

    _transition(service, case_dir, "ON_HOLD", "ACTIVE")
    held = derive_case_lifecycle(case_dir)
    assert held.operator_state == "ON_HOLD"
    assert held.ready_to_send is False
    assert (case_dir / "APPROVED").is_file()

    _transition(service, case_dir, "ACTIVE", "ON_HOLD")
    resumed = derive_case_lifecycle(case_dir)
    assert resumed.operator_state == "ACTIVE"
    assert resumed.ready_to_send is True


def test_backend_recomputes_readiness_and_blocks_privacy_hold(control_env):
    cases, _, service = control_env
    case_dir = _published_case(cases, "privacy_case")
    _classify(service, case_dir, "client")
    _approve(service, case_dir)
    atomic_write_json(
        case_dir / "PRIVACY_REVIEW_REQUIRED",
        {"reasons": ["synthetic"], "signature": "a" * 64},
    )
    before = observe_case(case_dir)
    with pytest.raises(CommandError) as blocked:
        service.request_send(
            operator="operator",
            case_id=case_dir.name,
            expected_state_token=before.state_token,
            expected_revision=before.revision or "",
            expected_artifact_sha256=before.artifact_sha256 or "",
        )
    assert blocked.value.outcome == "POLICY_BLOCKED"
    assert not (case_dir / "SEND_REQUESTED").exists()


def test_canonical_delivery_start_rechecks_operator_state(control_env):
    cases, _, service = control_env
    case_dir = _published_case(cases, "delivery_hold_race")
    _classify(service, case_dir, "client")
    _approve(service, case_dir)
    approval = case_state.load_workflow_marker(case_dir / "APPROVED", "approved")
    _transition(service, case_dir, "ON_HOLD", "ACTIVE")
    with pytest.raises(Exception, match="operator state blocks delivery"):
        case_state.prepare_delivery_attempt(
            case_dir,
            approval,
            recipient_reference="max_user_id:4242",
            operation_action_id="action_synthetic",
        )
    assert not (case_dir / "SENDING").exists()


def test_archive_excludes_active_queue_and_restore_is_reversible(control_env):
    cases, _, service = control_env
    case_dir = _published_case(cases, "archive_case")
    _classify(service, case_dir, "test")
    _transition(service, case_dir, "ARCHIVED", "ACTIVE")
    assert case_dir.name not in {row.case_id for row in dashboard_data.list_cases()}
    assert case_dir.name in {
        row.case_id for row in dashboard_data.list_cases(include_archived=True)
    }
    _transition(service, case_dir, "ACTIVE", "ARCHIVED")
    assert case_dir.name in {row.case_id for row in dashboard_data.list_cases()}


def test_archived_case_cannot_send(control_env):
    cases, _, service = control_env
    case_dir = _published_case(cases, "archived_client")
    _classify(service, case_dir, "client")
    _approve(service, case_dir)
    _transition(service, case_dir, "ARCHIVED", "ACTIVE")
    before = observe_case(case_dir)
    with pytest.raises(CommandError) as blocked:
        service.request_send(
            operator="operator",
            case_id=case_dir.name,
            expected_state_token=before.state_token,
            expected_revision=before.revision or "",
            expected_artifact_sha256=before.artifact_sha256 or "",
        )
    assert blocked.value.outcome == "POLICY_BLOCKED"


def test_test_delete_moves_to_trash_and_writes_non_sensitive_tombstone(control_env):
    cases, audit, service = control_env
    case_dir = _published_case(cases, "delete_me")
    _classify(service, case_dir, "test")
    _transition(service, case_dir, "ARCHIVED", "ACTIVE")
    result = _delete(service, case_dir)
    assert result.state == "RECOVERABLE_TRASH"
    assert not case_dir.exists()
    trash = cases / case_state.TRASH_DIRNAME / result.action_id / "case"
    tombstone = cases / case_state.TOMBSTONES_DIRNAME / f"{result.action_id}.json"
    assert (trash / case_state.DELETION_INTENT_FILENAME).is_file()
    assert tombstone.is_file()
    payload = json.loads(tombstone.read_text(encoding="utf-8"))
    assert payload["retention_state"] == "RECOVERABLE_TRASH"
    assert payload["case_opaque_id"] != "delete_me"
    assert "delete_me" not in tombstone.read_text(encoding="utf-8")
    assert case_state.is_case_id_tombstoned(cases, "delete_me")
    rows, error = audit.recent()
    assert error is None
    assert any(
        row["action"] == "permanently_delete_test_case"
        and row["result"] == "completed"
        for row in rows
    )


def test_client_permanent_delete_is_policy_blocked(control_env):
    cases, _, service = control_env
    case_dir = _published_case(cases, "client_delete")
    _classify(service, case_dir, "client")
    _transition(service, case_dir, "ARCHIVED", "ACTIVE")
    with pytest.raises(CommandError) as blocked:
        _delete(service, case_dir)
    assert blocked.value.outcome == "POLICY_BLOCKED"
    assert case_dir.is_dir()


@pytest.mark.parametrize("blocker", ["mutation", "sending", "ambiguity"])
def test_delete_blocks_active_or_ambiguous_transition(control_env, blocker):
    cases, _, service = control_env
    case_dir = _published_case(cases, f"blocked_{blocker}")
    _classify(service, case_dir, "test")
    _transition(service, case_dir, "ARCHIVED", "ACTIVE")
    if blocker == "mutation":
        case_state.begin_case_mutation(case_dir, "synthetic")
    elif blocker == "sending":
        atomic_write_text(case_dir / "SEND_REQUESTED", "synthetic")
    else:
        atomic_write_text(case_dir / "STUCK", "synthetic")
    with pytest.raises(CommandError) as blocked:
        _delete(service, case_dir)
    assert blocked.value.outcome == "STATE_CONFLICT"
    assert case_dir.is_dir()


def test_crash_after_trash_move_leaves_recoverable_intent(control_env):
    cases, audit, service = control_env
    case_dir = _published_case(cases, "crash_delete")
    _classify(service, case_dir, "test")
    _transition(service, case_dir, "ARCHIVED", "ACTIVE")

    def crash(checkpoint: str, path: Path) -> None:
        if checkpoint == "after_trash_move":
            raise OSError("synthetic crash")

    service.deletion_fault_hook = crash
    result = _delete(service, case_dir)
    assert result.audit_incomplete is True
    assert not case_dir.exists()
    recovered = cases / case_state.TRASH_DIRNAME / result.action_id / "case"
    assert (recovered / case_state.DELETION_INTENT_FILENAME).is_file()
    assert not (
        cases / case_state.TOMBSTONES_DIRNAME / f"{result.action_id}.json"
    ).exists()
    rows, error = audit.recent()
    assert error is None
    assert any(
        row["action_id"] == result.action_id
        and row["message_code"] == "delete_interrupted_after_move"
        for row in rows
    )


def test_crash_after_intent_is_not_reported_as_pre_mutation_failure(control_env):
    cases, audit, service = control_env
    case_dir = _published_case(cases, "crash_before_move")
    _classify(service, case_dir, "test")
    _transition(service, case_dir, "ARCHIVED", "ACTIVE")

    def crash(checkpoint: str, path: Path) -> None:
        if checkpoint == "after_deletion_intent":
            raise OSError("synthetic crash")

    service.deletion_fault_hook = crash
    result = _delete(service, case_dir)
    assert result.audit_incomplete is True
    assert result.state == "DELETION_INTENT_RECORDED"
    assert (case_dir / case_state.DELETION_INTENT_FILENAME).is_file()
    rows, error = audit.recent()
    assert error is None
    related = [row for row in rows if row["action_id"] == result.action_id]
    assert any(row["message_code"] == "delete_interrupted_before_move" for row in related)
    assert not any(row["result"] == "failed_before_mutation" for row in related)


def test_recovery_snapshot_lock_blocks_test_deletion(control_env):
    cases, _, service = control_env
    case_dir = _published_case(cases, "backup_locked")
    _classify(service, case_dir, "test")
    _transition(service, case_dir, "ARCHIVED", "ACTIVE")
    with recovery_snapshot_lock(cases.parent, exclusive=True):
        with pytest.raises(CommandError) as blocked:
            _delete(service, case_dir)
    assert blocked.value.outcome == "STATE_CONFLICT"
    assert case_dir.is_dir()


def test_operator_notes_are_append_only_and_audited(control_env):
    cases, audit, service = control_env
    case_dir = _published_case(cases, "noted")
    _classify(service, case_dir, "test")
    before = observe_case(case_dir)
    service.add_note(
        operator="operator",
        case_id=case_dir.name,
        expected_state_token=before.state_token,
        note="Первая синтетическая заметка",
    )
    before = observe_case(case_dir)
    service.add_note(
        operator="operator",
        case_id=case_dir.name,
        expected_state_token=before.state_token,
        note="Вторая синтетическая заметка",
    )
    notes = case_state.operator_notes(case_dir)
    assert [row["note"] for row in notes] == [
        "Первая синтетическая заметка",
        "Вторая синтетическая заметка",
    ]
    assert len(list((case_dir / case_state.OPERATOR_NOTES_DIRNAME).glob("*.json"))) == 2
    rows, error = audit.recent()
    assert error is None
    assert sum(
        row["action"] == "add_operator_note" and row["result"] == "completed"
        for row in rows
    ) == 2
