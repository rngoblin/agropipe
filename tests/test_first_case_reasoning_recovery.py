"""No-network tests for one-time reasoning recovery and B absence evidence."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

import first_case_reasoning as original
REAL_ACCEPTED = original._accepted
import first_case_reasoning_recovery as recovery
REAL_PROOF = recovery._proof
import owner_test_e2e as e2e
import owner_workflow_state as workflow
from llm_execution.contracts import StageName
from server_boundary.first_case_budget import CALCULATION_ID, PROTECTED_CASE_ID, case_correlation
from server_boundary.first_case_reasoning_proof import (
    OLD_JOB, WRONG_CORRELATION, ReasoningProofStop, attest, verify,
)
from server_boundary.store import AJobStore
from server_boundary.server_a import ServerAClient
from server_boundary.routes import RouteStore
from test_first_case_reasoning import _prepared, _make_blocked, APPROVAL
from test_owner_test_e2e import OPERATOR

pytestmark = pytest.mark.fast
KEY = b"b" * 32
KEY_ID = "b-owner-test-offline"
RELEASE = "a" * 40
ROUTE = "sha256:" + "2" * 64
OLD_SHA = "sha256:" + "3" * 64


def _dbs(tmp_path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    jobs = tmp_path / "jobs.sqlite3"
    ledger = tmp_path / "ledger.sqlite3"
    with sqlite3.connect(jobs) as db:
        db.executescript("""
            CREATE TABLE jobs(job_id TEXT, state TEXT);
            CREATE TABLE attempts(job_id TEXT);
            CREATE TABLE job_tombstones(job_id TEXT);
            CREATE TABLE llm_telemetry(job_id TEXT);
        """)
        for index in range(4):
            ident = f"job_{index:032x}"
            db.execute("INSERT INTO jobs VALUES (?, 'succeeded')", (ident,))
            db.execute("INSERT INTO attempts VALUES (?)", (ident,))
            db.execute("INSERT INTO llm_telemetry VALUES (?)", (ident,))
    ledger.touch()
    jobs.chmod(0o600)
    ledger.chmod(0o600)
    return jobs, ledger


def _budget_snapshot():
    return {
        "allowance": {
            "correlation": case_correlation(PROTECTED_CASE_ID),
            "limit_micro": 10_000_000, "calculation_id": CALCULATION_ID,
            "stopped": 0, "valid_until": "2026-10-22",
        },
        "stages": [{"stage": "extraction", "job": "job_3861940a6e264c02ce4c39124abb95c6",
                    "actual_micro": 222_650, "state": "accounted"}],
        "recovery_stages": [{"stage": "extraction", "job": original.ACCEPTED_EXTRACTION_JOB,
                             "actual_micro": 224_140, "state": "succeeded"}],
        "recovery_audit": [{"authorization_id": "offline"}],
    }


def _attest(tmp_path, monkeypatch, *, route=ROUTE, release=RELEASE,
            route_id="owner-anthropic-v5-853e73b9", key_id=KEY_ID, key=KEY):
    jobs, ledger = _dbs(tmp_path)
    from server_boundary import first_case_reasoning_proof as proof_module
    from server_boundary import b_routes
    monkeypatch.setattr(b_routes, "load_catalog", lambda *_a, **_kw: {
        route_id: SimpleNamespace(route=SimpleNamespace(sha256=route))})
    monkeypatch.setattr(proof_module.CaseBudget, "status_snapshot", lambda *_: _budget_snapshot())
    now = datetime.now(timezone.utc)
    proof = attest(jobs, ledger, old_request_checksum=recovery.OLD_CHECKSUM,
                   release=release, route_id=route_id,
                   route_sha256=route, route_catalog=tmp_path / "catalog.json",
                   expected_jobs_inode=jobs.stat().st_ino,
                   expected_ledger_inode=ledger.stat().st_ino,
                   signer_key_id=key_id, signer_secret=key,
                   now=now)
    return jobs, ledger, proof, now


def test_b_absence_proof_signed_fresh_and_restart_safe(tmp_path, monkeypatch):
    jobs, ledger, proof, now = _attest(tmp_path, monkeypatch)
    args = dict(b_keys={KEY_ID: KEY}, old_request_checksum=recovery.OLD_CHECKSUM,
                release=RELEASE, route_id="owner-anthropic-v5-853e73b9",
                route_sha256=ROUTE)
    assert verify(proof, **args, now=now) == proof
    assert verify(json.loads(json.dumps(proof)), **args, now=now) == proof
    with pytest.raises(ReasoningProofStop):
        verify(proof, **args, now=now + timedelta(minutes=6))
    with pytest.raises(ReasoningProofStop):
        verify({**proof, "old_job_rows": 1}, **args, now=now)
    with pytest.raises(ReasoningProofStop):
        verify(proof, **{**args, "old_request_checksum": "sha256:" + "0" * 64}, now=now)


@pytest.mark.parametrize("table,state", [
    ("jobs", "'accepted'"), ("attempts", "NULL"),
    ("job_tombstones", "NULL"), ("llm_telemetry", "NULL"),
])
def test_b_proof_rejects_existing_job_attempt_or_provider_trace(tmp_path, monkeypatch, table, state):
    jobs, ledger, proof, now = _attest(tmp_path, monkeypatch)
    with sqlite3.connect(jobs) as db:
        if table == "jobs":
            db.execute("INSERT INTO jobs VALUES (?, 'accepted')", (OLD_JOB,))
        else:
            db.execute(f"INSERT INTO {table} VALUES (?)", (OLD_JOB,))
    with pytest.raises(ReasoningProofStop):
        attest(jobs, ledger, old_request_checksum=recovery.OLD_CHECKSUM,
               release=RELEASE, route_id="owner-anthropic-v5-853e73b9",
               route_sha256=ROUTE, route_catalog=tmp_path / "catalog.json",
               expected_jobs_inode=jobs.stat().st_ino,
               expected_ledger_inode=ledger.stat().st_ino,
               signer_key_id=KEY_ID, signer_secret=KEY, now=now)


def test_b_proof_rejects_reservation_or_spending_change(tmp_path, monkeypatch):
    jobs, ledger, proof, now = _attest(tmp_path, monkeypatch)
    from server_boundary import first_case_reasoning_proof as proof_module
    changed = _budget_snapshot()
    changed["recovery_stages"].append({"stage": "reasoning", "job": "job_" + "f" * 32,
                                        "actual_micro": 0})
    monkeypatch.setattr(proof_module.CaseBudget, "status_snapshot", lambda *_: changed)
    with pytest.raises(ReasoningProofStop):
        attest(jobs, ledger, old_request_checksum=recovery.OLD_CHECKSUM,
               release=RELEASE, route_id="owner-anthropic-v5-853e73b9",
               route_sha256=ROUTE, route_catalog=tmp_path / "catalog.json",
               expected_jobs_inode=jobs.stat().st_ino,
               expected_ledger_inode=ledger.stat().st_ino,
               signer_key_id=KEY_ID, signer_secret=KEY, now=now)


def test_b_proof_rejects_wrong_inode_or_route(tmp_path, monkeypatch):
    jobs, ledger, proof, now = _attest(tmp_path, monkeypatch)
    base = dict(old_request_checksum=recovery.OLD_CHECKSUM,
                release=RELEASE, route_id="owner-anthropic-v5-853e73b9",
                route_sha256=ROUTE, route_catalog=tmp_path / "catalog.json",
                expected_ledger_inode=ledger.stat().st_ino,
                signer_key_id=KEY_ID, signer_secret=KEY, now=now)
    with pytest.raises(ReasoningProofStop, match="inode"):
        attest(jobs, ledger, expected_jobs_inode=jobs.stat().st_ino + 1, **base)
    with pytest.raises(ReasoningProofStop, match="catalog"):
        attest(jobs, ledger, expected_jobs_inode=jobs.stat().st_ino,
               **{**base, "route_sha256": "sha256:" + "a" * 64})


def _recovery_ready(tmp_path, monkeypatch):
    case, config_path = _prepared(tmp_path, monkeypatch)
    _make_blocked(case)
    workflow.record_event(case, event_id="extraction-accepted", event="extraction_succeeded",
                          occurred_at="2026-10-21T00:01:30+00:00", details={})
    preview = ServerAClient.preview_job_id
    monkeypatch.setattr(ServerAClient, "preview_job_id", lambda *_a, **_kw: OLD_JOB)
    old_decision = original.prepare(original.ACTUAL_CASE, OPERATOR,
                                    owner_approval_sha256=APPROVAL,
                                    config_path=config_path)
    monkeypatch.setattr(ServerAClient, "preview_job_id", preview)
    monkeypatch.setattr(recovery, "BASE_RELEASE", e2e._release_head())
    workflow.authorize_reasoning_continuation(
        case, extraction_job_id=original.ACCEPTED_EXTRACTION_JOB,
        extraction_checksum=original.ACCEPTED_EXTRACTION_CHECKSUM,
        reasoning_job_id=OLD_JOB,
        authorization_sha256=old_decision["reasoning_authorization"]["authorization_sha256"],
        decision_sha256=old_decision["decision_sha256"])
    workflow.record_event(case, event_id="reasoning-old", event="reasoning_job_created",
                          occurred_at="2026-10-21T00:02:00+00:00",
                          details={"job_id": OLD_JOB})
    workflow.set_blocked(case, category="RemoteServiceError",
                         detail="Server B returned HTTP 400: boundary_rejected")
    config = original._config(config_path)
    signing = e2e.load_signing_material(config.hmac_file)
    request = e2e._request(config, StageName.REASONING, case)
    client = e2e._client(signing)
    temporary_job = client.create_job(request, case)
    store = AJobStore(case)
    old_job = temporary_job.model_copy(update={
        "job_id": OLD_JOB, "correlation_id": WRONG_CORRELATION,
        "request_checksum": recovery.OLD_CHECKSUM,
    })
    old_mapping = store.load_mapping(temporary_job.job_id).model_copy(update={
        "job_id": OLD_JOB, "correlation_id": WRONG_CORRELATION,
        "remote_request_checksum": recovery.OLD_CHECKSUM,
    })
    store.create(old_mapping, request, old_job)
    from server_boundary.contracts import RemoteJobStatus
    store.append_event(OLD_JOB, RemoteJobStatus.SENT)
    store.append_event(OLD_JOB, RemoteJobStatus.UNKNOWN_AMBIGUOUS)
    assert recovery._old_evidence(case, signing)[0] == old_decision
    proof = {"jobs_inode": 11, "ledger_inode": 12}
    monkeypatch.setattr(recovery, "_proof", lambda *_: proof)
    return case, config_path, proof


def test_recovery_prepare_is_signed_one_time_and_no_dispatch(tmp_path, monkeypatch):
    case, config_path, proof = _recovery_ready(tmp_path, monkeypatch)
    monkeypatch.setattr(e2e, "_transport", lambda *_: pytest.fail("network used in prepare"))
    first = recovery.prepare(original.ACTUAL_CASE, OPERATOR,
                             owner_approval_sha256=APPROVAL,
                             b_proof_path=tmp_path / "unused",
                             config_path=config_path)
    assert first["new_reasoning_job_id"] != OLD_JOB
    assert first["accepted_extraction_checksum"] == original.ACCEPTED_EXTRACTION_CHECKSUM
    assert not AJobStore(case).job_dir(first["new_reasoning_job_id"]).exists()
    assert recovery.prepare(original.ACTUAL_CASE, OPERATOR,
                            owner_approval_sha256=APPROVAL,
                            b_proof_path=tmp_path / "unused",
                            config_path=config_path) == first
    with pytest.raises(recovery.RecoveryStop):
        recovery.prepare(original.ACTUAL_CASE, OPERATOR,
                         owner_approval_sha256="sha256:" + "f" * 64,
                         b_proof_path=tmp_path / "unused", config_path=config_path)
    assert workflow.load(case)["status"] == "BLOCKED"
    assert (case / original.FILENAME).is_file()


def test_actual_blocked_reasoning_reference_is_recovery_only(tmp_path, monkeypatch):
    case, config_path, _ = _recovery_ready(tmp_path, monkeypatch)
    signing = e2e.load_signing_material(original._config(config_path).hmac_file)
    state = workflow.load(case)
    assert state["provider_jobs"]["reasoning"] == OLD_JOB
    assert state["status"] == "BLOCKED"
    assert AJobStore(case).status(OLD_JOB).value == "unknown_ambiguous"
    with pytest.raises(original.ReasoningStop, match="exact accepted extraction"):
        REAL_ACCEPTED(case, signing)
    assert recovery._old_evidence(case, signing)[0]["reasoning_job_id"] == OLD_JOB
    with pytest.raises(recovery.RecoveryStop):
        REAL_PROOF(tmp_path / "missing-signed-proof", signing,
                   original._config(config_path))


def test_recovery_rejects_changed_old_job_reference_or_request_checksum(tmp_path, monkeypatch):
    case, config_path, _ = _recovery_ready(tmp_path, monkeypatch)
    signing = e2e.load_signing_material(original._config(config_path).hmac_file)
    from state_atomicity import atomic_update_json
    path = workflow.path_for(case)
    atomic_update_json(path, lambda state: {
        **state, "provider_jobs": {**state["provider_jobs"],
                                    "reasoning": "job_" + "e" * 32}}, default=None)
    with pytest.raises(recovery.RecoveryStop, match="reviewed reasoning rejection"):
        recovery._old_evidence(case, signing)
    atomic_update_json(path, lambda state: {
        **state, "provider_jobs": {**state["provider_jobs"], "reasoning": OLD_JOB}},
        default=None)
    old_job_path = AJobStore(case).job_dir(OLD_JOB) / "remote_job.json"
    old_job = json.loads(old_job_path.read_text())
    old_job["request_checksum"] = "sha256:" + "0" * 64
    old_job_path.write_text(json.dumps(old_job))
    with pytest.raises(recovery.RecoveryStop, match="exact rejected request"):
        recovery._old_evidence(case, signing)


def test_recovery_concurrent_prepare_persists_one_decision(tmp_path, monkeypatch):
    case, config_path, proof = _recovery_ready(tmp_path, monkeypatch)
    def prepare_once(_):
        return recovery.prepare(original.ACTUAL_CASE, OPERATOR,
                                owner_approval_sha256=APPROVAL,
                                b_proof_path=tmp_path / "unused", config_path=config_path)
    with ThreadPoolExecutor(max_workers=2) as pool:
        records = list(pool.map(prepare_once, range(2)))
    assert records[0] == records[1]
    assert json.loads((case / recovery.FILENAME).read_text()) == records[0]
    assert not AJobStore(case).job_dir(records[0]["new_reasoning_job_id"]).exists()


def test_atomic_recovery_transition_preserves_old_decision_and_rejects_duplicate(tmp_path):
    case = tmp_path / original.ACTUAL_CASE
    case.mkdir()
    _make_blocked(case)
    workflow.record_event(case, event_id="extraction-accepted", event="extraction_succeeded",
                          occurred_at="2026-10-21T00:01:30+00:00", details={})
    workflow.authorize_reasoning_continuation(
        case, extraction_job_id=original.ACCEPTED_EXTRACTION_JOB,
        extraction_checksum=original.ACCEPTED_EXTRACTION_CHECKSUM,
        reasoning_job_id=OLD_JOB, authorization_sha256="sha256:" + "4" * 64,
        decision_sha256="sha256:" + "5" * 64)
    workflow.record_event(case, event_id="reasoning-old", event="reasoning_job_created",
                          occurred_at="2026-10-21T00:02:00+00:00",
                          details={"job_id": OLD_JOB})
    workflow.set_blocked(case, category="RemoteServiceError",
                         detail="Server B returned HTTP 400: boundary_rejected")
    args = dict(old_job_id=OLD_JOB, new_job_id="job_" + "f" * 32,
                old_request_checksum=recovery.OLD_CHECKSUM,
                accepted_extraction_job_id=original.ACCEPTED_EXTRACTION_JOB,
                old_decision_sha256="sha256:" + "5" * 64,
                authorization_sha256="sha256:" + "6" * 64,
                decision_sha256="sha256:" + "7" * 64)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: workflow.authorize_reasoning_recovery(case, **args),
                                range(2)))
    assert results[0] == results[1]
    state = workflow.load(case)
    assert state["reasoning_recovery"]["old_job_id"] == OLD_JOB
    assert state["reasoning_recovery"]["old_request_checksum"] == recovery.OLD_CHECKSUM
    assert state["provider_jobs"]["reasoning"] == args["new_job_id"]
    assert state["provider_calls_accepted"] == 1
    assert workflow.load(case) == state
    assert state["reasoning_continuation"]["reasoning_job_id"] == args["new_job_id"]
    with pytest.raises(ValueError):
        workflow.authorize_reasoning_recovery(case, **{**args, "new_job_id": "job_" + "e" * 32})
    with pytest.raises(ValueError):
        workflow.authorize_reasoning_recovery(
            case, **{**args, "old_request_checksum": "sha256:" + "0" * 64})


def test_recovery_run_is_one_job_and_keeps_budget_identity_without_shell_env(tmp_path, monkeypatch):
    case, config_path, proof = _recovery_ready(tmp_path, monkeypatch)
    record = recovery.prepare(original.ACTUAL_CASE, OPERATOR,
                              owner_approval_sha256=APPROVAL,
                              b_proof_path=tmp_path / "unused", config_path=config_path)
    monkeypatch.delenv("AGROPIPE_R10_CASE_ID")
    monkeypatch.setattr(e2e, "_transport", lambda *_: SimpleNamespace(
        health_status=lambda _: {"status": "ready"}))
    monkeypatch.setattr(e2e, "_verify_readiness", lambda *_: None)
    calls = []

    def stage(**kw):
        calls.append(kw["expected_job_id"])
        assert kw["stage"] == StageName.REASONING
        assert kw["budget_case_id"] == PROTECTED_CASE_ID
        assert kw["recovery_identity_sha256"] == record["recovery_identity_sha256"]
        AJobStore(case).job_dir(kw["expected_job_id"]).mkdir(parents=True)
        return {"job_id": kw["expected_job_id"], "usage": {}}

    monkeypatch.setattr(e2e, "_remote_stage", stage)
    monkeypatch.setattr(e2e, "_run_command", lambda *_: None)
    monkeypatch.setattr(e2e.case_state, "load_publication", lambda *_a, **_kw: {
        "revision": "sha256:" + "7" * 64,
        "case_sha256": "sha256:" + "8" * 64,
        "artifacts": [], "committed_at": "2026-10-21T00:02:00+00:00",
    })
    result = recovery.run(original.ACTUAL_CASE, OPERATOR,
                          b_proof_path=tmp_path / "unused", config_path=config_path)
    assert result["reasoning_job_id"] == record["new_reasoning_job_id"]
    assert calls == [record["new_reasoning_job_id"]]
    assert workflow.load(case)["status"] == "APPROVAL_REQUIRED"
    with pytest.raises((recovery.RecoveryStop, ValueError)):
        recovery.run(original.ACTUAL_CASE, OPERATOR,
                     b_proof_path=tmp_path / "unused", config_path=config_path)
    assert calls == [record["new_reasoning_job_id"]]


def test_offline_signed_proof_to_recovery_transition_never_dispatches(tmp_path, monkeypatch):
    case, config_path, _ = _recovery_ready(tmp_path, monkeypatch)
    from state_atomicity import sha256_file
    extraction_hash = sha256_file(case / "extraction.json")
    old_job_hash = sha256_file(AJobStore(case).job_dir(OLD_JOB) / "remote_job.json")
    config = original._config(config_path)
    signing = e2e.load_signing_material(config.hmac_file)
    b_key_id, b_key = next(iter(signing.b_keys.items()))
    jobs, ledger, proof, _ = _attest(
        tmp_path / "b", monkeypatch, route=config.route.sha256,
        route_id=config.route.route_id, release=config.expected_release,
        key_id=b_key_id, key=b_key)
    proof_path = tmp_path / "signed-b-proof.json"
    proof_path.write_text(json.dumps(proof), encoding="utf-8")
    proof_path.chmod(0o600)
    monkeypatch.setattr(recovery, "_proof", REAL_PROOF)
    record = recovery.prepare(
        original.ACTUAL_CASE, OPERATOR, owner_approval_sha256=APPROVAL,
        b_proof_path=proof_path, config_path=config_path)
    assert record["b_jobs_inode"] == jobs.stat().st_ino
    assert record["b_ledger_inode"] == ledger.stat().st_ino
    assert not AJobStore(case).job_dir(record["new_reasoning_job_id"]).exists()
    assert workflow.load(case)["provider_jobs"]["reasoning"] == OLD_JOB
    monkeypatch.setattr(e2e, "_transport", lambda *_: SimpleNamespace(
        health_status=lambda _: {"status": "ready", "first_case_budget": {"ready": True}}))
    monkeypatch.setattr(e2e, "_verify_readiness", lambda *_: None)
    monkeypatch.setattr(e2e, "_remote_stage", lambda **_: (_ for _ in ()).throw(
        RuntimeError("provider dispatch blocked by fake transport")))
    with pytest.raises(RuntimeError, match="provider dispatch blocked"):
        recovery.run(original.ACTUAL_CASE, OPERATOR,
                     b_proof_path=proof_path, config_path=config_path)
    state = workflow.load(case)
    assert state["reasoning_recovery"]["old_job_id"] == OLD_JOB
    assert state["reasoning_recovery"]["old_request_checksum"] == recovery.OLD_CHECKSUM
    assert state["provider_jobs"]["reasoning"] == record["new_reasoning_job_id"]
    assert state["provider_calls_accepted"] == 1
    assert AJobStore(case).status(OLD_JOB).value == "unknown_ambiguous"
    assert sha256_file(case / "extraction.json") == extraction_hash
    assert sha256_file(AJobStore(case).job_dir(OLD_JOB) / "remote_job.json") == old_job_hash
    assert not AJobStore(case).job_dir(record["new_reasoning_job_id"]).exists()
    assert not ledger.read_bytes()  # fake B budget was never mutated
    with pytest.raises(recovery.RecoveryStop):
        recovery.run(original.ACTUAL_CASE, OPERATOR,
                     b_proof_path=proof_path, config_path=config_path)


def test_recovery_run_fails_before_transition_on_wrong_b_identity(tmp_path, monkeypatch):
    case, config_path, proof = _recovery_ready(tmp_path, monkeypatch)
    record = recovery.prepare(original.ACTUAL_CASE, OPERATOR,
                              owner_approval_sha256=APPROVAL,
                              b_proof_path=tmp_path / "unused", config_path=config_path)
    monkeypatch.setattr(recovery, "_proof", lambda *_: {**proof, "ledger_inode": 999})
    monkeypatch.setattr(e2e, "_transport", lambda *_: pytest.fail("network before B proof"))
    with pytest.raises(recovery.RecoveryStop, match="ledger identity"):
        recovery.run(original.ACTUAL_CASE, OPERATOR,
                     b_proof_path=tmp_path / "unused", config_path=config_path)
    assert workflow.load(case)["status"] == "BLOCKED"
    assert not AJobStore(case).job_dir(record["new_reasoning_job_id"]).exists()


def test_restart_after_recovery_transition_before_job_creation(tmp_path, monkeypatch):
    case, config_path, proof = _recovery_ready(tmp_path, monkeypatch)
    record = recovery.prepare(original.ACTUAL_CASE, OPERATOR,
                              owner_approval_sha256=APPROVAL,
                              b_proof_path=tmp_path / "unused", config_path=config_path)
    workflow.authorize_reasoning_recovery(
        case, old_job_id=OLD_JOB,
        old_request_checksum=recovery.OLD_CHECKSUM,
        new_job_id=record["new_reasoning_job_id"],
        accepted_extraction_job_id=original.ACCEPTED_EXTRACTION_JOB,
        old_decision_sha256=record["old_decision_sha256"],
        authorization_sha256=record["reasoning_authorization"]["authorization_sha256"],
        decision_sha256=record["decision_sha256"])
    monkeypatch.setattr(e2e, "_transport", lambda *_: SimpleNamespace(
        health_status=lambda _: {"status": "ready"}))
    monkeypatch.setattr(e2e, "_verify_readiness", lambda *_: None)
    monkeypatch.setattr(e2e, "_remote_stage", lambda **kw: {
        "job_id": kw["expected_job_id"], "usage": {}})
    monkeypatch.setattr(e2e, "_run_command", lambda *_: None)
    monkeypatch.setattr(e2e.case_state, "load_publication", lambda *_a, **_kw: {
        "revision": "sha256:" + "7" * 64,
        "case_sha256": "sha256:" + "8" * 64,
        "artifacts": [], "committed_at": "2026-10-21T00:02:00+00:00",
    })
    assert recovery.run(original.ACTUAL_CASE, OPERATOR,
                        b_proof_path=tmp_path / "unused",
                        config_path=config_path)["reasoning_job_id"] == record["new_reasoning_job_id"]


def test_recovery_job_identity_differs_from_old_even_with_same_request(tmp_path, monkeypatch):
    case, config_path, _ = _recovery_ready(tmp_path, monkeypatch)
    import first_case_binding
    monkeypatch.setattr(first_case_binding, "require_bound_case", lambda *_: None)
    record = recovery.prepare(original.ACTUAL_CASE, OPERATOR,
                              owner_approval_sha256=APPROVAL,
                              b_proof_path=tmp_path / "unused", config_path=config_path)
    config = original._config(config_path)
    request = e2e._request(config, StageName.REASONING, case,
                           created_at=datetime.fromisoformat(record["request_created_at"]))
    signing = e2e.load_signing_material(config.hmac_file)
    client = e2e._client(signing)
    bundle_sha = record["reasoning_authorization"]["outbound_bundle_sha256"]
    assert client.preview_job_id(request, case, bundle_sha) != record["new_reasoning_job_id"]
    assert client.preview_job_id(
        request, case, bundle_sha,
        recovery_identity_sha256=record["recovery_identity_sha256"],
    ) == record["new_reasoning_job_id"]
    client.route_store = RouteStore(config.route_store_path)
    client.authorized_routes = (config.route,)
    job = client.create_job(
        request, case,
        privacy_clearance_id=record["reasoning_authorization"]["privacy_clearance_id"],
        budget_case_id=PROTECTED_CASE_ID,
        recovery_identity_sha256=record["recovery_identity_sha256"],
    )
    assert job.job_id == record["new_reasoning_job_id"]
    assert job.correlation_id == case_correlation(PROTECTED_CASE_ID)
    assert AJobStore(case).status(job.job_id).value == "created"
