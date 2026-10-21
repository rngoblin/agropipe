"""Synthetic, network-free checks of first-case reasoning continuation."""
from concurrent.futures import ThreadPoolExecutor
import copy
import json
from pathlib import Path
import shutil
from types import SimpleNamespace

import pytest

import first_case_reasoning as reasoning
from first_case_treatments import EXPECTED
import owner_test_e2e as e2e
import owner_workflow_state as workflow
from server_boundary.first_case_budget import PROTECTED_CASE_ID
from server_boundary.store import AJobStore
from intake_case_builder import build_intake_case, solid_jpeg
from test_llm_execution import FIXTURES
from test_owner_test_e2e import _configuration, RELEASE, OPERATOR

pytestmark = pytest.mark.fast
APPROVAL = "sha256:" + "1" * 64


def _blocked_case(tmp_path):
    case = tmp_path / reasoning.ACTUAL_CASE
    case.mkdir()
    workflow.initialize(case, policy_version="owner-bound-test-auto/v1.0", release=RELEASE)
    workflow.record_event(case, event_id="old", event="extraction_job_created",
                          occurred_at="2026-10-21T00:00:00+00:00",
                          details={"job_id": reasoning.FAILED_JOB})
    workflow.set_blocked(case, category="privacy", detail="region false positive")
    # The real case's extraction continuation was authorized before the
    # accepted second extraction. Recreate that durable history without a job.
    workflow.authorize_continuation(
        case, old_job_id=reasoning.FAILED_JOB,
        new_job_id=reasoning.ACCEPTED_EXTRACTION_JOB,
        authorization_sha256="sha256:" + "2" * 64,
        decision_sha256="3" * 64,
    )
    workflow.record_event(case, event_id="new", event="extraction_job_created",
                          occurred_at="2026-10-21T00:01:00+00:00",
                          details={"job_id": reasoning.ACCEPTED_EXTRACTION_JOB})
    workflow.set_blocked(case, category="privacy", detail="region false positive")
    return case


def test_blocked_accepted_extraction_has_one_durable_reasoning_transition(tmp_path):
    case = _blocked_case(tmp_path)
    kwargs = dict(
        extraction_job_id=reasoning.ACCEPTED_EXTRACTION_JOB,
        extraction_checksum=reasoning.ACCEPTED_EXTRACTION_CHECKSUM,
        reasoning_job_id="job_" + "9" * 32,
        authorization_sha256="sha256:" + "4" * 64,
        decision_sha256="sha256:" + "5" * 64,
    )
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: workflow.authorize_reasoning_continuation(
            case, **kwargs), range(2)))
    assert results[0] == results[1]
    assert workflow.load(case)["status"] == "RUNNING"
    assert workflow.load(case)["reasoning_continuation"]["reasoning_job_id"] == kwargs["reasoning_job_id"]
    with pytest.raises(ValueError):
        workflow.authorize_reasoning_continuation(
            case, **{**kwargs, "reasoning_job_id": "job_" + "8" * 32})
    workflow.set_blocked(case, category="provider", detail="ambiguous")
    with pytest.raises(ValueError):
        workflow.authorize_reasoning_continuation(case, **kwargs)


def test_second_case_is_rejected_before_any_work(tmp_path):
    with pytest.raises(reasoning.ReasoningStop, match="only the bound first case"):
        reasoning._case("2026-10-20_002", OPERATOR)


def test_published_extraction_uses_durable_media_projection(tmp_path, monkeypatch):
    canonical = json.loads((FIXTURES / "extraction_kukuruza_zerno.json").read_text())
    original_names = [frame["file"] for frame in canonical["frames"]]
    local_names = [f"photo-{index}.jpg" for index in range(len(original_names))]
    mapping = SimpleNamespace(
        stage=reasoning.StageName.EXTRACTION,
        media_binding_sha256="sha256:" + "1" * 64,
        media_bindings=[SimpleNamespace(
            canonical_filename=original, local_relative_path=f"media/{local}")
            for original, local in zip(original_names, local_names)],
    )
    accepted = SimpleNamespace(
        validated_structured_output=canonical,
        result_checksum="sha256:" + "2" * 64,
        output_sha256=reasoning._sha(canonical),
    )
    published = copy.deepcopy(canonical)
    for frame, local in zip(published["frames"], local_names):
        frame["file"] = local
    binding = SimpleNamespace(
        job_id=reasoning.ACCEPTED_EXTRACTION_JOB,
        result_checksum=accepted.result_checksum,
        canonical_output_sha256=accepted.output_sha256,
        authoritative_output_sha256=reasoning._sha(published),
        media_binding_sha256=mapping.media_binding_sha256,
    )
    store = SimpleNamespace(
        load_mapping=lambda _: mapping,
        authoritative_output_binding=lambda _: binding,
    )
    monkeypatch.setattr(reasoning.ServerAClient, "_verify_result_request_binding",
                        lambda *_: None)
    path = tmp_path / "extraction.json"
    path.write_text(json.dumps(published), encoding="utf-8")
    reasoning._verify_published_extraction(store, accepted, path)
    published["frames"][0]["file"] = "unmapped.jpg"
    path.write_text(json.dumps(published), encoding="utf-8")
    with pytest.raises(reasoning.ReasoningStop, match="published extraction differs"):
        reasoning._verify_published_extraction(store, accepted, path)
    path.write_text(json.dumps(reasoning.ServerAClient._authoritative_output(
        mapping, canonical)), encoding="utf-8")
    binding.authoritative_output_sha256 = "sha256:" + "0" * 64
    with pytest.raises(reasoning.ReasoningStop, match="published extraction differs"):
        reasoning._verify_published_extraction(store, accepted, path)


def _prepared(tmp_path, monkeypatch):
    case = build_intake_case(
        tmp_path / "cases", reasoning.ACTUAL_CASE,
        photos=[("field.jpg", solid_jpeg((32, 32), (20, 80, 40)))],
        files={"intake.md": "Обработка семян: " + "; ".join(
            f"{name} — {dose} л/т" for name, dose in EXPECTED) + "\n"},
        user_id="4242",
    )
    for source, target in (
        ("extraction_kukuruza_zerno.json", "extraction.json"),
        ("r09/score_kukuruza_zerno.json", "score.json"),
        ("cropcalc_kukuruza_zerno.json", "cropcalc.json"),
    ):
        shutil.copy2(FIXTURES / source, case / target)
    config_path, _ = _configuration(tmp_path, provider="anthropic", model="claude-opus-5")
    AJobStore(case).case_operation_identity()
    monkeypatch.setenv("AGROPIPE_OWNER_WORKFLOW_ENABLED", "0")
    monkeypatch.setenv("AGROPIPE_R10_CASE_ID", PROTECTED_CASE_ID)
    monkeypatch.setattr(reasoning, "_case", lambda case_id, operator: case)
    monkeypatch.setattr(reasoning, "require_bound_case", lambda *_: None)
    monkeypatch.setattr(e2e, "_release_head", lambda: RELEASE)
    monkeypatch.setattr(reasoning, "_accepted", lambda directory, signing, **kw: (
        SimpleNamespace(result_checksum=reasoning.ACCEPTED_EXTRACTION_CHECKSUM),
        {"new_job_id": reasoning.ACCEPTED_EXTRACTION_JOB},
        "sha256:" + "6" * 64,
    ))
    return case, config_path


def test_prepare_is_signed_idempotent_and_never_dispatches(tmp_path, monkeypatch):
    case, config_path = _prepared(tmp_path, monkeypatch)
    monkeypatch.setattr(e2e, "_transport", lambda *_: pytest.fail("network access"))
    first = reasoning.prepare(reasoning.ACTUAL_CASE, OPERATOR,
                              owner_approval_sha256=APPROVAL, config_path=config_path)
    assert first["reasoning_job_id"].startswith("job_")
    assert first["accepted_extraction_job_id"] == reasoning.ACCEPTED_EXTRACTION_JOB
    assert first["accepted_extraction_checksum"] == reasoning.ACCEPTED_EXTRACTION_CHECKSUM
    assert not AJobStore(case).job_dir(first["reasoning_job_id"]).exists()
    assert reasoning.prepare(reasoning.ACTUAL_CASE, OPERATOR,
                             owner_approval_sha256=APPROVAL, config_path=config_path) == first
    with pytest.raises(reasoning.ReasoningStop):
        reasoning.prepare(reasoning.ACTUAL_CASE, OPERATOR,
                          owner_approval_sha256="sha256:" + "a" * 64,
                          config_path=config_path)
    assert reasoning.FILENAME in {p.name for p in case.iterdir()}


def test_signed_decision_rejects_tampering_and_case_input_change(tmp_path, monkeypatch):
    case, config_path = _prepared(tmp_path, monkeypatch)
    record = reasoning.prepare(reasoning.ACTUAL_CASE, OPERATOR,
                               owner_approval_sha256=APPROVAL, config_path=config_path)
    config = reasoning._config(config_path)
    signing = e2e.load_signing_material(config.hmac_file)
    with pytest.raises(reasoning.ReasoningStop):
        reasoning._verify(case, {**record, "reasoning_job_id": "job_" + "0" * 32},
                          signing, config)
    (case / "intake.md").write_text("changed owner report\n", encoding="utf-8")
    with pytest.raises(reasoning.ReasoningStop):
        reasoning._verify(case, record, signing, config)


def test_run_never_reuses_a_created_reasoning_job(tmp_path, monkeypatch):
    case, config_path = _prepared(tmp_path, monkeypatch)
    record = reasoning.prepare(reasoning.ACTUAL_CASE, OPERATOR,
                               owner_approval_sha256=APPROVAL, config_path=config_path)
    AJobStore(case).job_dir(record["reasoning_job_id"]).mkdir(parents=True)
    monkeypatch.setattr(e2e, "_transport", lambda *_: pytest.fail("network access"))
    with pytest.raises(reasoning.ReasoningStop, match="already created"):
        reasoning.run(reasoning.ACTUAL_CASE, OPERATOR, config_path=config_path)


def test_reasoning_budget_identity_uses_signed_binding_without_shell_env(tmp_path, monkeypatch):
    case, config_path = _prepared(tmp_path, monkeypatch)
    record = reasoning.prepare(reasoning.ACTUAL_CASE, OPERATOR,
                               owner_approval_sha256=APPROVAL, config_path=config_path)
    monkeypatch.delenv("AGROPIPE_R10_CASE_ID")
    assert reasoning._budget_identity(case, record) == PROTECTED_CASE_ID
    monkeypatch.setenv("AGROPIPE_R10_CASE_ID", "wrong_case")
    with pytest.raises(reasoning.ReasoningStop, match="runtime case budget"):
        reasoning._budget_identity(case, record)
    monkeypatch.setenv("AGROPIPE_R10_CASE_ID", PROTECTED_CASE_ID)
    assert reasoning._budget_identity(case, record) == PROTECTED_CASE_ID
    with pytest.raises(reasoning.ReasoningStop, match="signed reasoning budget"):
        reasoning._budget_identity(case, {**record, "correlation_id": "corr_" + "0" * 32})
    monkeypatch.setattr(reasoning, "require_bound_case", lambda *_: (_ for _ in ()).throw(
        RuntimeError("binding mismatch")))
    with pytest.raises(RuntimeError, match="binding mismatch"):
        reasoning._budget_identity(case, record)


def _make_blocked(case):
    workflow.initialize(case, policy_version="owner-bound-test-auto/v1.0", release=RELEASE)
    workflow.record_event(case, event_id="old", event="extraction_job_created",
                          occurred_at="2026-10-21T00:00:00+00:00",
                          details={"job_id": reasoning.FAILED_JOB})
    workflow.set_blocked(case, category="structural_validation", detail="terminal")
    workflow.authorize_continuation(
        case, old_job_id=reasoning.FAILED_JOB,
        new_job_id=reasoning.ACCEPTED_EXTRACTION_JOB,
        authorization_sha256="sha256:" + "2" * 64,
        decision_sha256="3" * 64,
    )
    workflow.record_event(case, event_id="new", event="extraction_job_created",
                          occurred_at="2026-10-21T00:01:00+00:00",
                          details={"job_id": reasoning.ACCEPTED_EXTRACTION_JOB})
    workflow.set_blocked(case, category="privacy", detail="region false positive")


def test_run_is_reasoning_only_and_requires_budget_readiness(tmp_path, monkeypatch):
    case, config_path = _prepared(tmp_path, monkeypatch)
    _make_blocked(case)
    record = reasoning.prepare(reasoning.ACTUAL_CASE, OPERATOR,
                               owner_approval_sha256=APPROVAL, config_path=config_path)
    transport = SimpleNamespace(health_status=lambda _: {"status": "ready"})
    monkeypatch.setattr(e2e, "_transport", lambda *_: transport)
    monkeypatch.setattr(e2e, "_verify_readiness", lambda *_: (_ for _ in ()).throw(
        RuntimeError("budget not ready")))
    monkeypatch.setattr(e2e, "_remote_stage", lambda **_: pytest.fail("paid dispatch"))
    with pytest.raises(RuntimeError, match="budget not ready"):
        reasoning.run(reasoning.ACTUAL_CASE, OPERATOR, config_path=config_path)
    assert workflow.load(case)["status"] == "BLOCKED"

    monkeypatch.setattr(e2e, "_verify_readiness", lambda *_: {})
    import first_case_continuation
    monkeypatch.setattr(first_case_continuation, "verify_recovery_readiness", lambda *_: None)
    called = []

    def fake_stage(**kwargs):
        called.append(kwargs["stage"])
        assert kwargs["expected_job_id"] == record["reasoning_job_id"]
        assert kwargs["budget_case_id"] == PROTECTED_CASE_ID
        return {"job_id": record["reasoning_job_id"], "usage": {}}

    monkeypatch.setattr(e2e, "_remote_stage", fake_stage)
    monkeypatch.setattr(e2e, "_run_command", lambda *_: None)
    monkeypatch.setattr(e2e.case_state, "load_publication", lambda *_args, **_kw: {
        "revision": "sha256:" + "7" * 64,
        "case_sha256": "sha256:" + "8" * 64,
        "artifacts": [], "committed_at": "2026-10-21T00:02:00+00:00",
    })
    result = reasoning.run(reasoning.ACTUAL_CASE, OPERATOR, config_path=config_path)
    assert called == [e2e.StageName.REASONING]
    assert result["extraction"] == reasoning.ACCEPTED_EXTRACTION_JOB
    assert workflow.load(case)["status"] == "APPROVAL_REQUIRED"
    with pytest.raises((reasoning.ReasoningStop, ValueError)):
        reasoning.run(reasoning.ACTUAL_CASE, OPERATOR, config_path=config_path)
    assert called == [e2e.StageName.REASONING]


def test_crash_after_job_creation_never_retries(tmp_path, monkeypatch):
    case, config_path = _prepared(tmp_path, monkeypatch)
    _make_blocked(case)
    record = reasoning.prepare(reasoning.ACTUAL_CASE, OPERATOR,
                               owner_approval_sha256=APPROVAL, config_path=config_path)
    monkeypatch.setattr(e2e, "_transport", lambda *_: SimpleNamespace(
        health_status=lambda _: {"status": "ready"}))
    monkeypatch.setattr(e2e, "_verify_readiness", lambda *_: {})
    import first_case_continuation
    monkeypatch.setattr(first_case_continuation, "verify_recovery_readiness", lambda *_: None)
    called = []

    def interrupted(**kwargs):
        called.append(kwargs["stage"])
        AJobStore(case).job_dir(record["reasoning_job_id"]).mkdir(parents=True)
        raise RuntimeError("ambiguous after job creation")

    monkeypatch.setattr(e2e, "_remote_stage", interrupted)
    with pytest.raises(RuntimeError, match="ambiguous"):
        reasoning.run(reasoning.ACTUAL_CASE, OPERATOR, config_path=config_path)
    assert workflow.load(case)["status"] == "BLOCKED"
    with pytest.raises(reasoning.ReasoningStop, match="already created"):
        reasoning.run(reasoning.ACTUAL_CASE, OPERATOR, config_path=config_path)
    assert called == [e2e.StageName.REASONING]
