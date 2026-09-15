from __future__ import annotations

import asyncio
import json
import multiprocessing
import shutil
import tarfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from PIL import Image

from intake_case_builder import build_intake_case, solid_jpeg
import case_state
import intake
import media_retention
import offhost_backup
import webhook_ingress
from dashboard.audit import AuditLog
from dashboard.services import CaseCommandService, CommandError, observe_case
from llm_execution import build_request
from server_boundary.contracts import RemoteJobStatus
from server_boundary.durable_store import BJobState, SQLiteBJobStore
from server_boundary.errors import ProtocolError
from server_boundary.server_a import ServerAClient
from server_boundary.server_b import ServerBService
from server_boundary.store import AJobStore
from state_atomicity import atomic_write_json, atomic_write_text, ingress_user_lock
from state_retention import retention_inventory


UTC = timezone.utc


def _increment_under_user_lock(cases_root: str, start, output) -> None:
    root = Path(cases_root)
    start.wait(10)
    with ingress_user_lock(root, 42, timeout_seconds=10):
        counter = root.parent / "counter.json"
        current = json.loads(counter.read_text(encoding="utf-8"))["value"]
        counter.write_text(json.dumps({"value": current + 1}), encoding="utf-8")
    output.put("ok")


def _append_a_event(case_dir: str, job_id: str, status: str, output) -> None:
    try:
        event = AJobStore(case_dir).append_event(job_id, RemoteJobStatus(status))
        output.put(("ok", event.sequence, event.status.value))
    except Exception as exc:
        output.put(("error", type(exc).__name__, str(exc)))


def _repo_with_state(tmp_path: Path, monkeypatch) -> tuple[Path, webhook_ingress.IngressStore]:
    repo = tmp_path / "repo"
    case_dir = repo / "cases" / "case_001"
    state = repo / ".state"
    case_dir.mkdir(parents=True)
    state.mkdir()
    atomic_write_text(case_dir / "intake.md", "культура: кукуруза\n")
    store = webhook_ingress.IngressStore(state / "webhook_ingress.sqlite3")
    store.initialize()
    AuditLog(state / "dashboard_audit.jsonl").append(
        action_id="action_fixture",
        operator="test",
        action="fixture",
        result="completed",
    )
    monkeypatch.setattr(
        offhost_backup,
        "_git_provenance",
        lambda _root: {
            "commit": "b" * 40,
            "tracked_dirty": False,
            "repository": str(repo),
        },
    )
    return repo, store


def _event(identity: str) -> webhook_ingress.NormalizedEvent:
    return webhook_ingress.normalize_event(
        {
            "update_type": "bot_started",
            "timestamp": identity,
            "user_id": 10,
            "chat_id": 20,
        }
    )


def test_recovery_snapshot_includes_accept_during_business_pause(tmp_path, monkeypatch):
    repo, store = _repo_with_state(tmp_path, monkeypatch)
    store.accept(_event("before"))
    accepted_during = _event("during")

    def checkpoint(name: str, _path: Path) -> None:
        if name == "after_cases_copy":
            store.accept(accepted_during)

    work = tmp_path / "work"
    work.mkdir()
    bundle, manifest, manifest_hash = offhost_backup.build_plain_bundle(
        repo,
        work,
        backup_id="agropipe_20260907T060000Z_deadbeef",
        created_at=datetime(2026, 9, 7, 6, tzinfo=UTC),
        fault_hook=checkpoint,
    )
    assert manifest["ingress"]["high_water"] == 2
    assert manifest["ingress"]["states"] == {"accepted": 2}
    restore = tmp_path / "restore"
    restore.mkdir()
    with tarfile.open(bundle, "r:gz") as archive:
        archive.extractall(restore, filter="data")
    verified = offhost_backup.verify_restored_tree(
        restore,
        {"manifest_sha256": manifest_hash, "file_count": manifest["file_count"]},
    )
    assert verified["pending_ingress_events"] == 2
    assert verified["recovery_epoch"]["status"] == "complete"


def test_snapshot_rejects_processed_without_independent_effect(tmp_path, monkeypatch):
    repo, store = _repo_with_state(tmp_path, monkeypatch)
    event = _event("missing-effect")
    store.accept(event)
    claimed = store.claim_next()
    assert claimed is not None
    store.mark_mutation_started(event.event_key)
    store.mark_processed(event.event_key)
    work = tmp_path / "work"
    work.mkdir()
    with pytest.raises(offhost_backup.BackupError, match="SNAPSHOT_INCONSISTENT"):
        offhost_backup.build_plain_bundle(
            repo,
            work,
            backup_id="agropipe_20260907T060000Z_feedface",
            created_at=datetime(2026, 9, 7, 6, tzinfo=UTC),
        )


def test_user_lock_serializes_independent_processes(tmp_path):
    cases = tmp_path / "cases"
    cases.mkdir()
    counter = tmp_path / "counter.json"
    counter.write_text('{"value": 0}', encoding="utf-8")
    context = multiprocessing.get_context("spawn")
    start = context.Event()
    output = context.Queue()
    workers = [
        context.Process(
            target=_increment_under_user_lock,
            args=(str(cases), start, output),
        )
        for _ in range(4)
    ]
    for worker in workers:
        worker.start()
    start.set()
    for worker in workers:
        worker.join(20)
        assert worker.exitcode == 0
    assert [output.get(timeout=2) for _ in workers] == ["ok"] * 4
    assert json.loads(counter.read_text(encoding="utf-8"))["value"] == 4


def test_ingress_claim_allows_only_one_inflight_event_per_user(tmp_path):
    store = webhook_ingress.IngressStore(tmp_path / "ingress.sqlite3")
    store.initialize()
    first = webhook_ingress.normalize_event({
        "update_type": "message_created",
        "timestamp": 1,
        "message": {
            "sender": {"user_id": 42},
            "body": {"mid": "first", "text": "one"},
        },
    })
    second = webhook_ingress.normalize_event({
        "update_type": "message_created",
        "timestamp": 2,
        "message": {
            "sender": {"user_id": 42},
            "body": {"mid": "second", "text": "two"},
        },
    })
    store.accept(first)
    store.accept(second)
    assert store.claim_next().event_key == first.event_key
    assert store.claim_next() is None
    store.mark_failed_retryable(
        first.event_key, "test", delay_seconds=3600, max_attempts=3
    )
    assert store.claim_next().event_key == second.event_key


def test_attachment_position_rejects_changed_bytes_after_restart(tmp_path):
    store = webhook_ingress.IngressStore(tmp_path / "ingress.sqlite3")
    store.initialize()
    event = _event("attachment-hash")
    store.accept(event)
    store.prepare_attachment_set(
        event.event_key,
        [{"type": "audio", "payload": {"url": "https://invalid/item"}}],
    )
    store.record_attachment(
        event.event_key,
        1,
        state="downloaded",
        content_sha256="a" * 64,
        size_bytes=10,
        extension="ogg",
    )
    with pytest.raises(webhook_ingress.IngressStorageError) as captured:
        store.record_attachment(
            event.event_key,
            1,
            state="downloaded",
            content_sha256="b" * 64,
            size_bytes=10,
            extension="ogg",
        )
    assert captured.value.category == "PARTIAL_ATTACHMENT"


def _draft(cases: Path, user_id: int = 42) -> dict:
    intake.CASES_DIR = cases
    meta = intake.load_meta(user_id)
    meta["name"] = "Crash probe"
    for index in range(3):
        from io import BytesIO

        stream = BytesIO()
        Image.new("RGB", (12, 12), color=(20 + index * 50, 40, 60)).save(stream, "JPEG")
        intake.save_photo(user_id, stream.getvalue(), "jpg")
    meta["photos"] = 3
    intake.save_meta(user_id, meta)
    return meta


@pytest.mark.parametrize("checkpoint", ["after_final_rename", "after_mapping", "after_draft_cleanup"])
def test_case_assembly_recovers_to_one_case(tmp_path, monkeypatch, checkpoint):
    cases = tmp_path / "cases"
    monkeypatch.setattr(intake, "CASES_DIR", cases)
    meta = _draft(cases)

    def fail(name: str, _path: Path) -> None:
        if name == checkpoint:
            raise RuntimeError("injected assembly interruption")

    with pytest.raises(RuntimeError, match="injected"):
        asyncio.run(intake.assemble_case(42, meta, fault_hook=fail))
    case_id, _summary = asyncio.run(intake.assemble_case(42, meta))
    committed = [
        path for path in cases.iterdir()
        if path.is_dir() and not path.name.startswith(("_", "."))
    ]
    assert [path.name for path in committed] == [case_id]
    assert json.loads((committed[0] / "assembly.json").read_text())["status"] == "committed"
    assert media_retention.validate_media_invariants(
        committed[0], expected_photos=3, expected_voice=0
    )["original_references"] == 3


def test_identical_material_in_a_new_intake_session_creates_a_new_case(
    tmp_path, monkeypatch
):
    cases = tmp_path / "cases"
    monkeypatch.setattr(intake, "CASES_DIR", cases)

    first_meta = _draft(cases)
    first_case, _ = asyncio.run(intake.assemble_case(42, first_meta))
    first_session = intake._load_intake_session(42)
    assert first_session["status"] == "finalized"

    second_meta = _draft(cases)
    second_case, _ = asyncio.run(intake.assemble_case(42, second_meta))
    second_session = intake._load_intake_session(42)

    assert first_case != second_case
    assert first_session["session_id"] != second_session["session_id"]
    assert second_session["status"] == "finalized"
    committed = sorted(
        path.name
        for path in cases.iterdir()
        if path.is_dir() and not path.name.startswith(("_", "."))
    )
    assert committed == sorted([first_case, second_case])


def test_case_commit_fails_closed_when_staged_media_provenance_is_missing(
    tmp_path, monkeypatch
):
    cases = tmp_path / "cases"
    monkeypatch.setattr(intake, "CASES_DIR", cases)
    meta = _draft(cases)

    def fail(name: str, path: Path) -> None:
        if name == "after_staging":
            (path / "media_provenance.json").unlink()
            raise RuntimeError("injected interruption after provenance loss")

    with pytest.raises(RuntimeError, match="injected interruption"):
        asyncio.run(intake.assemble_case(42, meta, fault_hook=fail))
    with pytest.raises(intake.CaseCommitBlocked, match="CASE_COMMIT_BLOCKED"):
        asyncio.run(intake.assemble_case(42, meta))

    committed = [
        path for path in cases.iterdir()
        if path.is_dir() and not path.name.startswith(("_", "."))
    ]
    assert committed == []
    staging = next(cases.glob(".*.casebuild"))
    assert json.loads((staging / "assembly.json").read_text())["status"] == "staged"
    blocked = json.loads((staging / "CASE_COMMIT_BLOCKED").read_text())
    assert blocked["status"] == "CASE_COMMIT_BLOCKED"
    assert blocked["media_fail_closed"] is True


def test_case_commit_requires_download_boundary_originals(tmp_path, monkeypatch):
    cases = tmp_path / "cases"
    monkeypatch.setattr(intake, "CASES_DIR", cases)
    meta = _draft(cases)
    shutil.rmtree(intake.draft_dir(42) / "original_media")

    with pytest.raises(intake.CaseCommitBlocked, match="CASE_COMMIT_BLOCKED"):
        asyncio.run(intake.assemble_case(42, meta))

    assert not any(
        path.is_dir() and not path.name.startswith(("_", "."))
        for path in cases.iterdir()
    )
    staging = next(cases.glob(".*.casebuild"))
    assert (staging / "CASE_COMMIT_BLOCKED").is_file()


def test_committed_case_append_preserves_ordered_original_provenance(tmp_path, monkeypatch):
    cases = tmp_path / "cases"
    monkeypatch.setattr(intake, "CASES_DIR", cases)
    meta = _draft(cases)
    case_id, _ = asyncio.run(intake.assemble_case(42, meta))
    case_dir = cases / case_id
    stream = __import__("io").BytesIO()
    Image.new("RGB", (12, 12), color=(240, 80, 30)).save(stream, "JPEG")
    appended = stream.getvalue()

    case_state.begin_case_mutation(case_dir, "append_material")
    assert intake.append_photo_to_case(case_dir, appended, "jpg") is not None
    report = intake.refresh_committed_media_invariants(case_dir)
    case_state.finish_case_mutation(case_dir)

    assembly = json.loads((case_dir / "assembly.json").read_text(encoding="utf-8"))
    assert assembly["photos"] == 4
    assert report["original_references"] == 4
    assert media_retention.validate_media_invariants(
        case_dir, expected_photos=4, expected_voice=0
    ) == report
    assert not (case_dir / case_state.MUTATION_FILENAME).exists()


def test_append_mutation_stays_blocked_if_media_provenance_is_lost(tmp_path, monkeypatch):
    cases = tmp_path / "cases"
    monkeypatch.setattr(intake, "CASES_DIR", cases)
    meta = _draft(cases)
    case_id, _ = asyncio.run(intake.assemble_case(42, meta))
    case_dir = cases / case_id
    case_state.begin_case_mutation(case_dir, "append_material")
    (case_dir / "media_provenance.json").unlink()

    with pytest.raises(intake.CaseCommitBlocked, match="CASE_COMMIT_BLOCKED"):
        intake.refresh_committed_media_invariants(case_dir)

    assert (case_dir / case_state.MUTATION_FILENAME).is_file()
    assert (case_dir / "CASE_COMMIT_BLOCKED").is_file()


def _remote_job_case(tmp_path: Path, name: str) -> tuple[Path, object]:
    # кейс через настоящую сборку приёма (intake_case_builder, AUDIT.md К3 Б)
    case_dir = build_intake_case(
        tmp_path / "cases",
        name,
        photos=[(f"{index}.jpg", solid_jpeg((16, 16), (index * 20, 30, 40))) for index in range(6)],
        files={"intake.md": "культура: кукуруза\n"},
    )
    client = ServerAClient(
        signing_key_id="a-test",
        signing_secret=b"a" * 32,
        b_verification_keys={"b-test": b"b" * 32},
    )
    request = build_request("extraction", case_dir)
    clearance = client.approve_privacy_clearance(
        request,
        case_dir,
        actor="hermetic-test-operator",
    )
    job = client.create_job(
        request,
        case_dir,
        privacy_clearance_id=clearance.clearance_id,
    )
    return case_dir, job


def test_a_journal_cross_process_sequence_and_terminal_guard(tmp_path):
    case_dir, job = _remote_job_case(tmp_path, "journal_case")
    context = multiprocessing.get_context("spawn")
    output = context.Queue()
    workers = [
        context.Process(
            target=_append_a_event,
            args=(str(case_dir), job.job_id, RemoteJobStatus.SENT.value, output),
        )
        for _ in range(2)
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(20)
        assert worker.exitcode == 0
    rows = AJobStore(case_dir).events(job.job_id)
    assert [row.sequence for row in rows] == [1, 2]
    assert all(output.get(timeout=2)[0] == "ok" for _ in workers)
    AJobStore(case_dir).append_event(job.job_id, RemoteJobStatus.CANCELLED)
    with pytest.raises(ProtocolError, match="illegal A job transition"):
        AJobStore(case_dir).append_event(job.job_id, RemoteJobStatus.SENT)


def test_a_job_partial_initialization_is_quarantined_and_recreated(tmp_path):
    source_case, job = _remote_job_case(tmp_path, "source_case")
    source = AJobStore(source_case)
    mapping = source.load_mapping(job.job_id)
    request = source.load_request(job.job_id)
    target_case = tmp_path / "target_case"
    target_case.mkdir()

    def fail(name: str, _path: Path) -> None:
        if name == "after_request":
            raise RuntimeError("injected init interruption")

    interrupted = AJobStore(target_case, fault_hook=fail)
    with pytest.raises(RuntimeError, match="injected"):
        interrupted.create(mapping, request, job)
    assert interrupted.recover_initialization_artifacts(job.job_id) == 1
    AJobStore(target_case).create(mapping, request, job)
    assert AJobStore(target_case).events(job.job_id)[0].status == RemoteJobStatus.CREATED


def test_audit_reconciliation_proves_state_and_is_idempotent(tmp_path):
    cases = tmp_path / "cases"
    case_dir = cases / "case_001"
    case_dir.mkdir(parents=True)
    calls = 0

    def fail_second_append(name: str, _path: Path) -> None:
        nonlocal calls
        if name == "before_log_append":
            calls += 1
            if calls == 2:
                raise OSError("injected audit completion failure")

    service = CaseCommandService(
        cases,
        AuditLog(tmp_path / "audit.jsonl", fault_hook=fail_second_append),
    )
    result = service.classify(
        operator="test",
        case_id=case_dir.name,
        classification="test",
        expected_state_token=observe_case(case_dir).state_token,
    )
    assert result.audit_incomplete is True
    recovered = CaseCommandService(cases, AuditLog(tmp_path / "audit.jsonl"))
    current = observe_case(case_dir)
    reconciled = recovered.reconcile_audit_action(
        operator="recovery",
        target_action_id=result.action_id,
        case_id=case_dir.name,
        expected_state_token=current.state_token,
    )
    assert reconciled.code == "audit_action_reconciled"
    duplicate = recovered.reconcile_audit_action(
        operator="recovery",
        target_action_id=result.action_id,
        case_id=case_dir.name,
        expected_state_token=current.state_token,
    )
    assert duplicate.idempotent is True
    assert AuditLog(tmp_path / "audit.jsonl").unresolved_actions()[0] == []


def test_audit_reconciliation_rejects_state_mismatch(tmp_path):
    cases = tmp_path / "cases"
    case_dir = cases / "case_001"
    case_dir.mkdir(parents=True)
    audit = AuditLog(tmp_path / "audit.jsonl")
    action_id = audit.start(
        operator="test", action="classify_case", case_id=case_dir.name
    )
    atomic_write_json(
        case_dir / "operator_metadata.json",
        {
            "schema": case_state.OPERATOR_METADATA_SCHEMA,
            "classification": "test",
            "classified_at": case_state.utc_now(),
            "classified_by": "test",
            "operation_action_id": action_id,
        },
    )
    with pytest.raises(CommandError) as captured:
        CaseCommandService(cases, audit).reconcile_audit_action(
            operator="recovery",
            target_action_id=action_id,
            case_id=case_dir.name,
            expected_state_token="0" * 64,
        )
    assert captured.value.code == "STATE_CONFLICT"


def test_b_maintenance_expires_and_retires_terminal_job(tmp_path):
    case_dir, job = _remote_job_case(tmp_path, "b_case")
    del case_dir
    database = tmp_path / "b.sqlite3"
    store = SQLiteBJobStore(database)
    before_expiry = job.expires_at - timedelta(seconds=1)
    store.register(job, before_expiry)
    service = ServerBService(
        a_verification_keys={"a-test": b"a" * 32},
        signing_key_id="b-test",
        signing_secret=b"b" * 32,
        temporary_root=tmp_path / "temporary",
        state_store=store,
        terminal_retention_days=30,
        tombstone_retention_days=90,
    )
    assert service.maintenance(now=job.expires_at + timedelta(seconds=1))["expired"] == 1
    assert store.get(job.job_id).state == BJobState.EXPIRED
    removed = service.maintenance(now=job.expires_at + timedelta(days=31))
    assert removed["jobs_removed"] == 1
    assert store.get(job.job_id) is None
    with pytest.raises(ProtocolError, match="tombstone"):
        store.register(job, job.expires_at + timedelta(days=31))


def test_scanner_and_retention_inventory_cover_new_state(tmp_path):
    repo = tmp_path / "repo"
    cases = repo / "cases"
    cases.mkdir(parents=True)
    state = repo / ".state"
    store = webhook_ingress.IngressStore(state / "webhook_ingress.sqlite3")
    store.initialize()
    event = _event("partial")
    store.accept(event)
    store.prepare_attachment_set(
        event.event_key,
        [{"type": "audio", "payload": {"url": "https://invalid/item"}}],
    )
    AuditLog(state / "dashboard_audit.jsonl").start(
        operator="test", action="classify_case", case_id="case_001"
    )
    report = case_state.scan_cases(cases)
    codes = {row["code"] for row in report["issues"]}
    assert "PARTIAL_ATTACHMENT" in codes
    assert "AUDIT_RECONCILIATION_REQUIRED" in codes
    inventory = retention_inventory(repo)
    names = {row["store"] for row in inventory["stores"]}
    assert "server_a.client_cases" in names
    assert "server_a.ingress_sqlite" in names
