"""Offline MAX-to-budget identity tests; no provider or MAX network calls."""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

import first_case_binding as binding
import intake
import owner_workflow
import webhook_ingress
from intake_case_builder import solid_jpeg
from server_boundary.first_case_budget import PROTECTED_CASE_ID, case_correlation
from test_owner_workflow import _policy

OWNER = 4242


def _realistic_case(tmp_path, monkeypatch, *, owner=OWNER):
    cases = tmp_path / "cases"
    state = tmp_path / "state"
    state.mkdir(exist_ok=True)
    monkeypatch.setenv("AGROPIPE_CASES_DIR", str(cases))
    monkeypatch.setenv("AGROPIPE_STATE_DIR", str(state))
    monkeypatch.setenv("AGROPIPE_R10_CASE_ID", PROTECTED_CASE_ID)
    monkeypatch.setenv("AGROPIPE_OWNER_WORKFLOW_ENABLED", "0")
    monkeypatch.setattr(intake, "CASES_DIR", cases)
    monkeypatch.setattr(intake, "OWNER_USER_ID", str(OWNER))

    # The webhook event is synthetic; durable ingress deduplication precedes
    # case assembly, exactly as it does for a repeated MAX delivery.
    store = webhook_ingress.IngressStore(state / "ingress.sqlite3")
    store.initialize()
    event = webhook_ingress.normalize_event({
        "update_type": "message_created", "timestamp": 1800000000000,
        "message": {"sender": {"user_id": owner, "name": "Synthetic"},
                    "recipient": {"chat_id": owner}, "timestamp": 1800000000000,
                    "body": {"mid": "first-case-synthetic", "text": "field photos",
                             "attachments": []}},
    })
    assert store.accept(event).outcome == "accepted"
    assert store.accept(event).outcome == "duplicate"

    meta = intake.load_meta(owner)
    meta["name"] = "Synthetic field case"
    for index in range(5):
        intake.save_photo(owner, solid_jpeg((24, 24), (20 + 40 * index, 40 + 20 * index, 60)), "jpg")
    meta["photos"] = 5
    intake.save_meta(owner, meta)
    case_id, _ = asyncio.run(intake.assemble_case(owner, meta))
    replay_case_id, _ = asyncio.run(intake.assemble_case(owner, meta))
    assert replay_case_id == case_id
    assert case_id != PROTECTED_CASE_ID
    assert binding._INTAKE_ID.fullmatch(case_id)
    case = cases / case_id
    digest = hashlib.sha256((case / "assembly.json").read_bytes()).hexdigest()
    return case, digest


@pytest.mark.fast
def test_binding_is_one_time_durable_and_isolates_owner_case(tmp_path, monkeypatch):
    case, digest = _realistic_case(tmp_path, monkeypatch)
    policy = _policy(tmp_path)
    activation = {"cutoff_mtime_ns": 0}
    assert owner_workflow.eligible_cases(policy, activation, owner_user_id=OWNER) == []
    row = binding.bind_case(case, owner_user_id=OWNER, expected_assembly_sha256=digest)
    assert row["intake_case_id"] == case.name
    assert row["authorized_case_id"] == PROTECTED_CASE_ID
    assert row["correlation_id"] == case_correlation(PROTECTED_CASE_ID)
    assert binding.load_binding() == row  # fresh disk read after restart
    reopened = subprocess.run(
        [sys.executable, "-B", "-c",
         "import first_case_binding as b; print(b.load_binding()['intake_case_id'])"],
        check=True, capture_output=True, text=True, env=os.environ.copy(),
    )
    assert reopened.stdout.strip() == case.name
    assert binding.require_bound_case(case, PROTECTED_CASE_ID) == row
    assert owner_workflow.eligible_cases(policy, activation, owner_user_id=OWNER) == [case]
    assert not (case.parent / PROTECTED_CASE_ID).exists()
    assert not (case / "remote_jobs").exists()
    import dashboard.config as dashboard_config
    import dashboard.data as dashboard_data
    monkeypatch.setattr(dashboard_config, "CASES_DIR", case.parent)
    assert dashboard_data.case_detail(case.name) is not None
    assert intake.read_max_user_id(case / "intake.md") == OWNER
    pdf = case / f"{case.name}_zakluchenie.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%synthetic path probe\n")
    assert dashboard_data._pdf_path(case) == pdf
    assert not (case / "SEND_REQUESTED").exists()
    with pytest.raises(binding.BindingStop, match="already exists"):
        binding.bind_case(case, owner_user_id=OWNER, expected_assembly_sha256=digest)


@pytest.mark.fast
def test_wrong_owner_and_second_case_cannot_use_binding(tmp_path, monkeypatch):
    case, digest = _realistic_case(tmp_path, monkeypatch)
    with pytest.raises(binding.BindingStop, match="five-photo owner case"):
        binding.bind_case(case, owner_user_id=OWNER + 1, expected_assembly_sha256=digest)
    binding.bind_case(case, owner_user_id=OWNER, expected_assembly_sha256=digest)
    other = case.parent / (case.name[:-3] + "002")
    other.mkdir()
    assert owner_workflow.eligible_cases(_policy(tmp_path), {"cutoff_mtime_ns": 0}, owner_user_id=OWNER) == [case]
    with pytest.raises(binding.BindingStop, match="not bound"):
        binding.require_bound_case(other, PROTECTED_CASE_ID)
    with pytest.raises(binding.BindingStop, match="replacement is forbidden"):
        binding.bind_case(other, owner_user_id=OWNER, expected_assembly_sha256=digest)


@pytest.mark.fast
def test_binding_requires_paused_workflow_and_exact_assembly(tmp_path, monkeypatch):
    case, digest = _realistic_case(tmp_path, monkeypatch)
    monkeypatch.setenv("AGROPIPE_OWNER_WORKFLOW_ENABLED", "1")
    with pytest.raises(binding.BindingStop, match="paused"):
        binding.bind_case(case, owner_user_id=OWNER, expected_assembly_sha256=digest)
    monkeypatch.setenv("AGROPIPE_OWNER_WORKFLOW_ENABLED", "0")
    with pytest.raises(binding.BindingStop, match="SHA256 changed"):
        binding.bind_case(case, owner_user_id=OWNER, expected_assembly_sha256="0" * 64)


@pytest.mark.fast
def test_concurrent_binding_claims_only_once(tmp_path, monkeypatch):
    case, digest = _realistic_case(tmp_path, monkeypatch)
    def attempt():
        try:
            binding.bind_case(case, owner_user_id=OWNER, expected_assembly_sha256=digest)
            return "bound"
        except binding.BindingStop:
            return "rejected"
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: attempt(), range(2)))
    assert sorted(results) == ["bound", "rejected"]
    assert binding.require_bound_case(case, PROTECTED_CASE_ID)["intake_case_id"] == case.name


@pytest.mark.fast
def test_partial_binding_crash_fails_closed(tmp_path, monkeypatch):
    case, _ = _realistic_case(tmp_path, monkeypatch)
    path = tmp_path / "state" / binding.FILENAME
    path.write_text('{"schema":', encoding="utf-8")
    path.chmod(0o600)
    with pytest.raises(binding.BindingStop, match="incomplete or corrupt"):
        binding.require_bound_case(case, PROTECTED_CASE_ID)
    with pytest.raises(binding.BindingStop, match="replacement is forbidden"):
        binding.bind_case(case, owner_user_id=OWNER,
                          expected_assembly_sha256="0" * 64)


@pytest.mark.fast
def test_binding_survives_job_creation_and_rejects_mutated_intake(tmp_path, monkeypatch):
    case, digest = _realistic_case(tmp_path, monkeypatch)
    binding.bind_case(case, owner_user_id=OWNER, expected_assembly_sha256=digest)
    (case / "remote_jobs" / "job_example").mkdir(parents=True)
    assert binding.require_bound_case(case, PROTECTED_CASE_ID)["intake_case_id"] == case.name
    assembly = json.loads((case / "assembly.json").read_text())
    assembly["summary"] = "changed"
    (case / "assembly.json").write_text(json.dumps(assembly))
    with pytest.raises(binding.BindingStop, match="evidence changed"):
        binding.require_bound_case(case, PROTECTED_CASE_ID)


@pytest.mark.fast
def test_existing_budget_job_fences_rebinding(tmp_path, monkeypatch):
    case, digest = _realistic_case(tmp_path, monkeypatch)
    binding.bind_case(case, owner_user_id=OWNER, expected_assembly_sha256=digest)
    other = case.parent / (case.name[:-3] + "002")
    job = other / "remote_jobs" / ("job_" + "a" * 32)
    job.mkdir(parents=True)
    (job / "remote_job.json").write_text(json.dumps({
        "correlation_id": case_correlation(PROTECTED_CASE_ID)}))
    with pytest.raises(binding.BindingStop, match="another case"):
        binding.require_bound_case(case, PROTECTED_CASE_ID)


@pytest.mark.fast
def test_a_job_uses_existing_budget_correlation_for_generated_case(tmp_path, monkeypatch):
    from llm_execution.stages import build_request
    from server_boundary.server_a import ServerAClient
    from test_server_boundary import A_KEY_ID, A_SECRET, B_KEY_ID, B_SECRET

    case, digest = _realistic_case(tmp_path, monkeypatch)
    request = build_request("extraction", case)
    client = ServerAClient(signing_key_id=A_KEY_ID, signing_secret=A_SECRET,
                           b_verification_keys={B_KEY_ID: B_SECRET})
    with pytest.raises(binding.BindingStop, match="not bound"):
        client.create_job(request, case, budget_case_id=PROTECTED_CASE_ID)
    assert not (case / "remote_jobs").exists()
    binding.bind_case(case, owner_user_id=OWNER, expected_assembly_sha256=digest)
    clearance = client.approve_privacy_clearance(request, case, actor="offline-test")
    job = client.create_job(request, case, privacy_clearance_id=clearance.clearance_id,
                            budget_case_id=PROTECTED_CASE_ID)
    assert job.correlation_id == case_correlation(PROTECTED_CASE_ID)
    assert job.job_id.startswith("job_")
    assert binding.require_bound_case(case, PROTECTED_CASE_ID)["intake_case_id"] == case.name
