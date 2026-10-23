from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

import case_state
import dashboard.config as dashboard_config
import intake
from dashboard.audit import AuditLog
from dashboard.lifecycle import derive_case_lifecycle
from dashboard.services import CaseCommandService, CommandError, observe_case
from state_atomicity import atomic_write_bytes, atomic_write_json, atomic_write_text, sha256_file


REPO = Path(__file__).resolve().parents[1]
OWNER_ID = 4242
OPERATOR = "operator"


@pytest.fixture(autouse=True)
def clear_delivery_backoff():
    intake._last_attempt.clear()
    yield
    intake._last_attempt.clear()


def _published_case(
    tmp_path: Path,
    monkeypatch,
    *,
    classification: str = "test",
    recipient: int = OWNER_ID,
    name: str = "test_case",
) -> tuple[Path, Path, CaseCommandService]:
    cases = tmp_path / "cases"
    cases.mkdir(exist_ok=True)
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
    atomic_write_text(case_dir / "intake.md", f"max_user_id: {recipient}\n")
    conclusion = case_dir / f"{name}_zakluchenie.pdf"
    decision = case_dir / f"{name}_list.pdf"
    atomic_write_bytes(conclusion, b"%PDF-1.4\nowner-bound conclusion\n")
    report = case_dir / f"{name}_otchet.pdf"
    atomic_write_bytes(decision, b"%PDF-1.4\nowner-bound list\n")
    atomic_write_bytes(report, b"%PDF-1.4\nowner-bound report\n")
    case_state.write_publication_manifest(
        case_dir,
        case_dir / "case.json",
        [("report_pdf", report), ("zakluchenie_pdf", conclusion), ("list_pdf", decision)],
    )
    atomic_write_json(
        case_dir / case_state.OPERATOR_METADATA_FILENAME,
        {
            "schema": case_state.OPERATOR_METADATA_SCHEMA,
            "classification": classification,
            "classified_at": case_state.utc_now(),
            "classified_by": OPERATOR,
        },
    )
    monkeypatch.setattr(dashboard_config, "OWNER_USER_ID", OWNER_ID)
    monkeypatch.setattr(intake, "CASES_DIR", cases)
    monkeypatch.setattr(intake, "OWNER_USER_ID", str(OWNER_ID))
    monkeypatch.setattr(intake.backup_cases, "run_once", lambda: None)
    service = CaseCommandService(
        cases,
        AuditLog(tmp_path / "dashboard_audit.jsonl"),
        trusted_admin_operator=OPERATOR,
        trusted_owner_max_user_id=OWNER_ID,
    )
    return cases, case_dir, service


def _approve_test(service: CaseCommandService, case_dir: Path):
    before = observe_case(case_dir)
    return service.approve_test_owner(
        operator=OPERATOR,
        case_id=case_dir.name,
        expected_state_token=before.state_token,
        expected_revision=before.revision or "",
        expected_artifact_sha256=before.artifact_sha256 or "",
    )


def _request_test_send(service: CaseCommandService, case_dir: Path):
    before = observe_case(case_dir)
    return service.request_test_owner_send(
        operator=OPERATOR,
        case_id=case_dir.name,
        expected_state_token=before.state_token,
        expected_revision=before.revision or "",
        expected_artifact_sha256=before.artifact_sha256 or "",
    )


def _approve_and_request_test_send(service: CaseCommandService, case_dir: Path):
    before = observe_case(case_dir)
    return service.approve_and_request_test_owner_send(
        operator=OPERATOR,
        case_id=case_dir.name,
        expected_state_token=before.state_token,
        expected_revision=before.revision or "",
        expected_artifact_sha256=before.artifact_sha256 or "",
    )


class SuccessAPI:
    def __init__(self):
        self.uploads = 0
        self.sends = 0
        self.texts = 0

    async def upload_file(self, path):
        self.uploads += 1
        return "upload-token"

    async def send_file(self, user_id, token, text=""):
        self.sends += 1
        return {"message": {"body": {"mid": "mid-test-owner"}}}

    async def send_text(self, user_id, text, buttons=None):
        self.texts += 1


def test_one_owner_action_approves_and_requests_exact_test_delivery(tmp_path, monkeypatch):
    _, case_dir, service = _published_case(tmp_path, monkeypatch)

    first = _approve_and_request_test_send(service, case_dir)
    approval = case_state.load_workflow_marker(case_dir / "APPROVED", "approved")
    request = case_state.load_workflow_marker(
        case_dir / "SEND_REQUESTED", "send_requested"
    )

    assert first.code == "test_owner_approved_and_send_requested"
    assert approval["delivery_policy"] == case_state.TEST_OWNER_ONLY_POLICY
    assert approval["destination_reference"] == f"max_user_id:{OWNER_ID}"
    assert request["approval_id"] == approval["approval_id"]
    assert request["case_revision"] == approval["case_revision"]
    assert request["artifact_sha256"] == approval["artifact_sha256"]

    second = _approve_and_request_test_send(service, case_dir)
    assert second.idempotent is True
    assert second.code == "test_owner_send_already_requested"
    assert len(list((case_dir / case_state.APPROVAL_HISTORY_DIRNAME).glob("*.json"))) == 1


def test_one_owner_action_rejects_client_wrong_owner_and_stale_pdf(tmp_path, monkeypatch):
    _, client_case, client_service = _published_case(
        tmp_path, monkeypatch, classification="client", name="client_one_click"
    )
    with pytest.raises(CommandError, match="TEST classification"):
        _approve_and_request_test_send(client_service, client_case)

    _, foreign_case, foreign_service = _published_case(
        tmp_path, monkeypatch, recipient=9999, name="foreign_one_click"
    )
    with pytest.raises(CommandError, match="configured owner"):
        _approve_and_request_test_send(foreign_service, foreign_case)

    _, stale_case, stale_service = _published_case(
        tmp_path, monkeypatch, name="stale_one_click"
    )
    before = observe_case(stale_case)
    source = stale_case / f"{stale_case.name}_zakluchenie.pdf"
    atomic_write_bytes(source, b"%PDF-1.4\nchanged\n")
    case_state.write_publication_manifest(
        stale_case,
        stale_case / "case.json",
        [
            ("report_pdf", stale_case / f"{stale_case.name}_otchet.pdf"),
            ("zakluchenie_pdf", source),
            ("list_pdf", stale_case / f"{stale_case.name}_list.pdf"),
        ],
    )
    with pytest.raises(CommandError, match="изменился"):
        stale_service.approve_and_request_test_owner_send(
            operator=OPERATOR,
            case_id=stale_case.name,
            expected_state_token=observe_case(stale_case).state_token,
            expected_revision=before.revision or "",
            expected_artifact_sha256=before.artifact_sha256 or "",
        )
    assert not (stale_case / "APPROVED").exists()
    assert not (stale_case / "SEND_REQUESTED").exists()


def test_test_cannot_use_client_approval_or_client_send(tmp_path, monkeypatch):
    _, case_dir, service = _published_case(tmp_path, monkeypatch)
    before = observe_case(case_dir)
    with pytest.raises(CommandError, match="CLIENT"):
        service.approve(
            operator=OPERATOR,
            case_id=case_dir.name,
            expected_state_token=before.state_token,
            expected_revision=before.revision or "",
            expected_artifact_sha256=before.artifact_sha256 or "",
        )
    with pytest.raises(Exception, match="CLIENT"):
        case_state.write_approval(
            case_dir,
            approved_by=OPERATOR,
            operation_action_id="action_client_masquerade",
        )
    assert not (case_dir / "APPROVED").exists()


def test_test_approval_binds_owner_revision_hash_and_operator(tmp_path, monkeypatch):
    _, case_dir, service = _published_case(tmp_path, monkeypatch)
    before = observe_case(case_dir)
    with pytest.raises(CommandError, match="configured operator"):
        service.approve_test_owner(
            operator="another-operator",
            case_id=case_dir.name,
            expected_state_token=before.state_token,
            expected_revision=before.revision or "",
            expected_artifact_sha256=before.artifact_sha256 or "",
        )
    _approve_test(service, case_dir)
    approval = case_state.load_workflow_marker(case_dir / "APPROVED", "approved")
    assert approval["classification"] == "test"
    assert approval["delivery_policy"] == case_state.TEST_OWNER_ONLY_POLICY
    assert approval["destination_reference"] == f"max_user_id:{OWNER_ID}"
    assert approval["approved_by"] == OPERATOR
    assert approval["case_revision"] == before.revision
    assert approval["artifact_sha256"] == before.artifact_sha256
    assert not (case_dir / "SEND_REQUESTED").exists()
    assert derive_case_lifecycle(case_dir).technical_stage == "READY_TO_SEND_TEST"
    ready = observe_case(case_dir)
    with pytest.raises(CommandError, match="CLIENT send endpoint"):
        service.request_send(
            operator=OPERATOR,
            case_id=case_dir.name,
            expected_state_token=ready.state_token,
            expected_revision=ready.revision or "",
            expected_artifact_sha256=ready.artifact_sha256 or "",
        )
    assert not (case_dir / "SEND_REQUESTED").exists()


def test_test_approval_rejects_wrong_hash_and_non_owner_origin(tmp_path, monkeypatch):
    _, case_dir, service = _published_case(tmp_path, monkeypatch)
    before = observe_case(case_dir)
    with pytest.raises(CommandError):
        service.approve_test_owner(
            operator=OPERATOR,
            case_id=case_dir.name,
            expected_state_token=before.state_token,
            expected_revision=before.revision or "",
            expected_artifact_sha256="f" * 64,
        )
    _, foreign_case, foreign_service = _published_case(
        tmp_path,
        monkeypatch,
        recipient=9999,
        name="foreign_test",
    )
    with pytest.raises(CommandError, match="configured owner"):
        _approve_test(foreign_service, foreign_case)
    assert not (foreign_case / "APPROVED").exists()


def test_test_spool_rejects_arbitrary_recipient_and_preserves_exact_bytes(
    tmp_path, monkeypatch
):
    _, case_dir, service = _published_case(tmp_path, monkeypatch)
    _approve_test(service, case_dir)
    _request_test_send(service, case_dir)
    approval = case_state.load_workflow_marker(case_dir / "APPROVED", "approved")
    with pytest.raises(Exception, match="another recipient"):
        case_state.prepare_delivery_attempt(
            case_dir,
            approval,
            recipient_reference="max_user_id:9999",
        )
    assert not (case_dir / "SENDING").exists()
    sending, spool = case_state.prepare_delivery_attempt(
        case_dir,
        approval,
        recipient_reference=f"max_user_id:{OWNER_ID}",
    )
    assert sending["destination_reference"] == f"max_user_id:{OWNER_ID}"
    assert sending["delivery_policy"] == case_state.TEST_OWNER_ONLY_POLICY
    assert sha256_file(spool) == approval["artifact_sha256"]
    assert spool.read_bytes() == (case_dir / approval["artifact"]).read_bytes()


def test_stale_publication_blocks_test_send(tmp_path, monkeypatch):
    _, case_dir, service = _published_case(tmp_path, monkeypatch)
    _approve_test(service, case_dir)
    source = case_dir / f"{case_dir.name}_zakluchenie.pdf"
    atomic_write_bytes(source, b"%PDF-1.4\nnew reviewed report\n")
    case_state.write_publication_manifest(
        case_dir,
        case_dir / "case.json",
        [
            ("report_pdf", case_dir / f"{case_dir.name}_otchet.pdf"),
            ("zakluchenie_pdf", source),
            ("list_pdf", case_dir / f"{case_dir.name}_list.pdf"),
        ],
    )
    assert not (case_dir / "APPROVED").exists()
    with pytest.raises(CommandError, match="READY_TO_SEND_TEST"):
        _request_test_send(service, case_dir)
    assert not (case_dir / "SEND_REQUESTED").exists()


def test_test_delivery_requires_operator_request_and_double_loop_is_one_attempt(
    tmp_path, monkeypatch
):
    _, case_dir, service = _published_case(tmp_path, monkeypatch)
    _approve_test(service, case_dir)
    api = SuccessAPI()
    asyncio.run(intake._deliver_once(api, lambda kind, payload: None))
    assert api.sends == 0
    assert not (case_dir / "SENDING").exists()

    _request_test_send(service, case_dir)
    asyncio.run(intake._deliver_once(api, lambda kind, payload: None))
    asyncio.run(intake._deliver_once(api, lambda kind, payload: None))
    assert api.uploads == 1
    assert api.sends == 1
    assert api.texts == 0
    attempts = list((case_dir / case_state.DELIVERY_HISTORY_DIRNAME).glob("*.json"))
    assert len(attempts) == 1
    sent = case_state.load_workflow_marker(case_dir / "SENT", "sent")
    assert sent["delivery_policy"] == case_state.TEST_OWNER_ONLY_POLICY
    assert sent["recipient_reference"] == f"max_user_id:{OWNER_ID}"


def test_post_delivery_backup_failure_keeps_sent_marker_and_bot_loop_alive(
    tmp_path, monkeypatch,
):
    _, case_dir, service = _published_case(tmp_path, monkeypatch)
    _approve_and_request_test_send(service, case_dir)

    def failed_backup():
        raise PermissionError("synthetic backup failure")

    monkeypatch.setattr(intake.backup_cases, "run_once", failed_backup)
    events = []
    api = SuccessAPI()
    asyncio.run(intake._deliver_once(api, lambda kind, payload: events.append(kind)))
    asyncio.run(intake._deliver_once(api, lambda kind, payload: events.append(kind)))

    assert api.sends == 1
    assert "backup_after_sent_error" in events
    assert (case_dir / "SENT").is_file()
    assert not (case_dir / "SENDING").exists()
    assert len(list((case_dir / case_state.DELIVERY_HISTORY_DIRNAME).glob("*.json"))) == 1


def test_ambiguous_test_delivery_never_retries(tmp_path, monkeypatch):
    _, case_dir, service = _published_case(tmp_path, monkeypatch)
    _approve_test(service, case_dir)
    _request_test_send(service, case_dir)

    class AmbiguousAPI(SuccessAPI):
        async def send_file(self, user_id, token, text=""):
            self.sends += 1
            raise httpx.ReadTimeout(
                "accepted then timeout",
                request=httpx.Request("POST", "https://max.invalid"),
            )

    api = AmbiguousAPI()
    asyncio.run(intake._deliver_once(api, lambda kind, payload: None))
    intake._last_attempt.clear()
    asyncio.run(intake._deliver_once(api, lambda kind, payload: None))
    assert api.sends == 1
    assert (case_dir / "STUCK").is_file()
    assert not (case_dir / "SENT").exists()
    attempts = list((case_dir / case_state.DELIVERY_HISTORY_DIRNAME).glob("*.json"))
    assert len(attempts) == 1
    payload = json.loads(attempts[0].read_text(encoding="utf-8"))
    assert payload["events"][-1]["category"] == "DELIVERY_AMBIGUOUS"


def test_valid_test_send_state_is_scanner_clean_and_client_semantics_unchanged(
    tmp_path, monkeypatch
):
    _, test_case, test_service = _published_case(tmp_path, monkeypatch)
    _approve_test(test_service, test_case)
    _request_test_send(test_service, test_case)
    test_codes = {issue.code for issue in case_state.validate_case_state(test_case)}
    assert "non_client_send_state" not in test_codes

    _, client_case, client_service = _published_case(
        tmp_path,
        monkeypatch,
        classification="client",
        name="client_case",
    )
    before = observe_case(client_case)
    client_service.approve(
        operator=OPERATOR,
        case_id=client_case.name,
        expected_state_token=before.state_token,
        expected_revision=before.revision or "",
        expected_artifact_sha256=before.artifact_sha256 or "",
    )
    ready = derive_case_lifecycle(client_case)
    assert ready.technical_stage == "READY_TO_SEND"
    assert ready.delivery_policy == case_state.CLIENT_DELIVERY_POLICY
    with pytest.raises(CommandError, match="TEST"):
        _request_test_send(client_service, client_case)
