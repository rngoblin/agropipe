import asyncio
import json
import os
import time
from pathlib import Path

import pytest

import owner_workflow
import owner_workflow_state
from server_boundary.network_server import serve_until_idle, systemd_activation_socket
from state_atomicity import atomic_write_json


OWNER = 4242
RELEASE = "a" * 40


def _policy(tmp_path: Path) -> owner_workflow.OwnerWorkflowPolicy:
    return owner_workflow.OwnerWorkflowPolicy(
        enabled=True,
        version="owner-bound-test-auto/v1.0",
        route_config=tmp_path / "owner-test.env",
        poll_seconds=0.01,
        cases_root=tmp_path / "cases",
        state_dir=tmp_path / "state",
    )


def _assembled(root: Path, case_id: str, owner: int = OWNER) -> Path:
    case = root / case_id
    case.mkdir(parents=True)
    atomic_write_json(case / "assembly.json", {
        "schema": "agro.case-assembly/v1.0",
        "assembly_id": "assembly_" + case_id,
        "case_id": case_id,
        "user_id": str(owner),
        "status": "committed",
        "committed_at": "2026-09-14T00:00:00",
        "photos": 0,
        "voice": 0,
        "comment": True,
        "summary": "test",
        "media_invariants": {"schema": "agro.media-invariants/v1.0"},
    })
    return case


@pytest.mark.fast
def test_activation_cutoff_excludes_history_and_foreign_ingress(tmp_path):
    policy = _policy(tmp_path)
    old = _assembled(policy.cases_root, "old")
    activation = owner_workflow.ensure_activation(policy, release=RELEASE)
    time.sleep(0.002)
    new = _assembled(policy.cases_root, "new")
    _assembled(policy.cases_root, "foreign", owner=9999)

    assert owner_workflow.ensure_activation(policy, release=RELEASE) == activation
    assert owner_workflow.eligible_cases(
        policy, activation, owner_user_id=OWNER
    ) == [new]
    assert old not in owner_workflow.eligible_cases(
        policy, activation, owner_user_id=OWNER
    )


@pytest.mark.fast
def test_workflow_state_counts_logical_provider_jobs_once(tmp_path):
    case = tmp_path / "cases" / "case_1"
    case.mkdir(parents=True)
    owner_workflow_state.initialize(
        case,
        policy_version="owner-bound-test-auto/v1.0",
        release=RELEASE,
    )
    owner_workflow_state.record_event(
        case,
        event_id="one",
        event="extraction_job_created",
        occurred_at="2026-09-14T00:00:01+00:00",
        details={"job_id": "job_exact"},
    )
    owner_workflow_state.record_event(
        case,
        event_id="two",
        event="extraction_job_created",
        occurred_at="2026-09-14T00:00:02+00:00",
        details={"job_id": "job_exact"},
    )
    owner_workflow_state.record_event(
        case,
        event_id="three",
        event="extraction_succeeded",
        occurred_at="2026-09-14T00:00:03+00:00",
        details={"job_id": "job_exact"},
    )
    state = owner_workflow_state.load(case)
    assert state["provider_jobs"] == {"extraction": "job_exact"}
    assert state["provider_calls_accepted"] == 1
    assert state["current_stage"] == "EXTRACTION_ACCEPTED"


@pytest.mark.fast
def test_failed_provider_result_is_counted_without_becoming_a_successful_stage(tmp_path):
    case = tmp_path / "cases" / "case_failed"
    case.mkdir(parents=True)
    owner_workflow_state.initialize(
        case,
        policy_version="owner-bound-test-auto/v1.0",
        release=RELEASE,
    )
    owner_workflow_state.record_event(
        case,
        event_id="created",
        event="reasoning_job_created",
        occurred_at="2026-09-14T00:00:01+00:00",
        details={"job_id": "job_reasoning"},
    )
    before = owner_workflow_state.load(case)
    owner_workflow_state.record_event(
        case,
        event_id="failed",
        event="reasoning_failed",
        occurred_at="2026-09-14T00:00:02+00:00",
        details={
            "job_id": "job_reasoning",
            "failure_category": "result_privacy_rejected_organization",
        },
    )
    state = owner_workflow_state.load(case)

    assert state["provider_calls_accepted"] == 1
    assert state["last_successful_stage"] == before["last_successful_stage"]
    assert state["current_stage"] == "REASONING_RUNNING"


class _API:
    def __init__(self):
        self.messages = []

    async def send_text(self, recipient, text):
        self.messages.append((recipient, text))
        return {"message": {"id": "max-1"}}


class _FailingAPI:
    async def send_text(self, recipient, text):
        raise RuntimeError("connection outcome unknown")


@pytest.mark.fast
def test_ready_notification_is_exact_bound_and_not_resent(tmp_path, monkeypatch):
    case = tmp_path / "cases" / "case_2"
    case.mkdir(parents=True)
    owner_workflow_state.initialize(
        case,
        policy_version="owner-bound-test-auto/v1.0",
        release=RELEASE,
    )
    binding = {
        "case_revision": "sha256:" + "1" * 64,
        "artifact": "report.pdf",
        "artifact_sha256": "sha256:" + "2" * 64,
    }
    monkeypatch.setattr(owner_workflow.case_state, "load_publication", lambda *a, **k: {"revision": binding["case_revision"]})
    monkeypatch.setattr(owner_workflow.case_state, "current_case_binding", lambda *a, **k: binding)
    api = _API()

    first = asyncio.run(owner_workflow.send_ready_notification(api, case, owner_user_id=OWNER))
    second = asyncio.run(owner_workflow.send_ready_notification(api, case, owner_user_id=OWNER))

    assert first["state"] == second["state"] == "SENT"
    assert len(api.messages) == 1
    assert "Заключение по кейсу case_2 готово к проверке" in api.messages[0][1]
    marker = json.loads((case / owner_workflow.READY_MARKER).read_text())
    assert marker["case_revision"] == binding["case_revision"]
    assert marker["artifact_sha256"] == binding["artifact_sha256"]
    assert marker["max_message_id"] == "max-1"


@pytest.mark.fast
def test_interrupted_notification_becomes_ambiguous_without_resend(tmp_path):
    case = tmp_path / "cases" / "case_3"
    case.mkdir(parents=True)
    marker = case / owner_workflow.READY_MARKER
    atomic_write_json(marker, {
        "schema": owner_workflow.READY_NOTIFICATION_SCHEMA,
        "attempt_id": "maxnote_interrupted",
        "case_id": case.name,
        "recipient": f"max_user_id:{OWNER}",
        "state": "SENDING",
        "started_at": "2026-09-14T00:00:00+00:00",
    })
    api = _API()

    result = asyncio.run(
        owner_workflow._send_once(
            api,
            case_dir=case,
            marker_name=owner_workflow.READY_MARKER,
            schema=owner_workflow.READY_NOTIFICATION_SCHEMA,
            recipient=OWNER,
            text="ready",
            binding={},
        )
    )

    assert result["state"] == "AMBIGUOUS"
    assert api.messages == []


@pytest.mark.fast
def test_max_notification_failure_is_ambiguous_and_never_retried(tmp_path):
    case = tmp_path / "cases" / "case_4"
    case.mkdir(parents=True)
    first = asyncio.run(
        owner_workflow._send_once(
            _FailingAPI(),
            case_dir=case,
            marker_name=owner_workflow.READY_MARKER,
            schema=owner_workflow.READY_NOTIFICATION_SCHEMA,
            recipient=OWNER,
            text="ready",
            binding={},
        )
    )
    api = _API()
    second = asyncio.run(
        owner_workflow._send_once(
            api,
            case_dir=case,
            marker_name=owner_workflow.READY_MARKER,
            schema=owner_workflow.READY_NOTIFICATION_SCHEMA,
            recipient=OWNER,
            text="ready",
            binding={},
        )
    )
    assert first["state"] == second["state"] == "AMBIGUOUS"
    assert api.messages == []


@pytest.mark.fast
def test_completed_notification_removes_case_from_worker_queue(tmp_path):
    policy = _policy(tmp_path)
    activation = owner_workflow.ensure_activation(policy, release=RELEASE)
    time.sleep(0.002)
    case = _assembled(policy.cases_root, "done")
    owner_workflow_state.initialize(
        case,
        policy_version=policy.version,
        release=RELEASE,
    )
    owner_workflow_state.record_event(
        case,
        event_id="complete",
        event="workflow_completed",
        occurred_at="2026-09-14T00:00:10+00:00",
        details={},
    )
    owner_workflow_state.set_notification(case, {"state": "SENT"})

    assert owner_workflow.eligible_cases(
        policy, activation, owner_user_id=OWNER
    ) == []


@pytest.mark.fast
def test_socket_activation_context_fails_closed(monkeypatch):
    monkeypatch.setenv("LISTEN_FDS", "2")
    monkeypatch.setenv("LISTEN_PID", str(os.getpid()))
    with pytest.raises(RuntimeError, match="invalid systemd"):
        systemd_activation_socket(host="10.77.0.2", port=8444)


@pytest.mark.fast
def test_scoped_server_exits_only_after_idle_without_active_request():
    class FakeServer:
        timeout = None
        active_requests = 1
        calls = 0

        @property
        def idle_seconds(self):
            return 99

        def handle_request(self):
            self.calls += 1
            self.active_requests = 0

    server = FakeServer()
    serve_until_idle(server, idle_timeout_seconds=1, poll_seconds=0.05)
    assert server.calls == 1
    assert server.timeout == 0.05


@pytest.mark.fast
def test_worker_machine_failure_is_not_requeued_or_retried(tmp_path, monkeypatch):
    policy = _policy(tmp_path)
    activation = owner_workflow.ensure_activation(policy, release=RELEASE)
    time.sleep(0.002)
    case = _assembled(policy.cases_root, "failed")
    calls = []

    def fail(case_dir, **kwargs):
        calls.append(case_dir.name)
        owner_workflow_state.initialize(
            case_dir,
            policy_version=policy.version,
            release=RELEASE,
        )
        raise RuntimeError("machine failure")

    monkeypatch.setattr(owner_workflow, "process_case", fail)
    api = _API()
    first = asyncio.run(owner_workflow.run_owner_workflow_once(
        api,
        policy=policy,
        activation=activation,
        owner_user_id=OWNER,
        release=RELEASE,
    ))
    second = asyncio.run(owner_workflow.run_owner_workflow_once(
        api,
        policy=policy,
        activation=activation,
        owner_user_id=OWNER,
        release=RELEASE,
    ))

    state = owner_workflow_state.load(case)
    assert first is True and second is False
    assert calls == [case.name]
    assert state["status"] == "BLOCKED"
    assert state["retry_count"] == 0
    assert len(api.messages) == 1


@pytest.mark.fast
def test_privacy_review_stops_worker_with_owner_instruction(tmp_path, monkeypatch):
    policy = _policy(tmp_path)
    activation = owner_workflow.ensure_activation(policy, release=RELEASE)
    time.sleep(0.002)
    case = _assembled(policy.cases_root, "privacy")

    def fail(case_dir, **kwargs):
        owner_workflow_state.initialize(
            case_dir,
            policy_version=policy.version,
            release=RELEASE,
        )
        raise RuntimeError("privacy redaction requires A-side review")

    monkeypatch.setattr(owner_workflow, "process_case", fail)
    monkeypatch.setattr(owner_workflow, "_privacy_review_required", lambda _: True)
    api = _API()
    asyncio.run(owner_workflow.run_owner_workflow_once(
        api,
        policy=policy,
        activation=activation,
        owner_user_id=OWNER,
        release=RELEASE,
    ))

    state = owner_workflow_state.load(case)
    assert state["status"] == "PRIVACY_REVIEW_REQUIRED"
    assert "требуется проверка конфиденциальности" in api.messages[0][1]
    assert "вручную не изменяйте" in api.messages[0][1]


def test_failure_notification_cannot_stop_next_case(tmp_path,monkeypatch):
    policy=_policy(tmp_path);activation=owner_workflow.ensure_activation(policy,release=RELEASE)
    time.sleep(.002)
    first=_assembled(policy.cases_root,'first');second=_assembled(policy.cases_root,'second');calls=[]
    def fail(case_dir,**kwargs):
        calls.append(case_dir.name)
        owner_workflow_state.initialize(case_dir,policy_version=policy.version,release=RELEASE)
        raise RuntimeError('synthetic case failure')
    async def notify(*a,**k):raise OSError('synthetic notification storage failure')
    monkeypatch.setattr(owner_workflow,'process_case',fail)
    monkeypatch.setattr(owner_workflow,'send_failure_notification',notify)
    for _ in range(2):assert asyncio.run(owner_workflow.run_owner_workflow_once(_API(),policy=policy,activation=activation,owner_user_id=OWNER,release=RELEASE))
    assert set(calls)=={'first','second'} and len(calls)==2
    assert all(owner_workflow_state.load(c)['status']=='BLOCKED' for c in [first,second])
