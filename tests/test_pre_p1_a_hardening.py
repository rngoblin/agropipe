from __future__ import annotations

import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest

import build_case
import case_state
import intake
from dashboard.audit import AuditLog
from dashboard.services import CaseCommandService, CommandError, observe_case
from state_atomicity import atomic_write_bytes, atomic_write_json, atomic_write_text


REPO = Path(__file__).resolve().parents[1]


def _published_client_case(tmp_path: Path, name: str = "probe") -> tuple[Path, Path]:
    cases = tmp_path / "cases"
    case_dir = cases / name
    case_dir.mkdir(parents=True)
    payload = json.loads(
        (REPO / "experiments/visual-v2/fixtures/buguruslan_corn.json").read_text(
            encoding="utf-8"
        )
    )
    payload["meta"]["case_id"] = name
    payload["photos"] = []
    atomic_write_json(case_dir / "case.json", payload)
    source_pdf = case_dir / f"{name}_zakluchenie.pdf"
    source_list = case_dir / f"{name}_list.pdf"
    source_report = case_dir / f"{name}_otchet.pdf"
    atomic_write_bytes(source_pdf, b"%PDF-1.4\napproved-a\n")
    atomic_write_bytes(source_list, b"%PDF-1.4\nlist-a\n")
    atomic_write_bytes(source_report, b"%PDF-1.4\nreport-a\n")
    case_state.write_publication_manifest(
        case_dir,
        case_dir / "case.json",
        [("report_pdf", source_report), ("zakluchenie_pdf", source_pdf),
         ("list_pdf", source_list)],
    )
    atomic_write_json(case_dir / "operator_metadata.json", {
        "schema": case_state.OPERATOR_METADATA_SCHEMA,
        "classification": "client",
        "classified_at": case_state.utc_now(),
        "classified_by": "test",
    })
    atomic_write_text(case_dir / "intake.md", "max_user_id: 4242\n")
    return cases, case_dir


def _approve_and_request(case_dir: Path) -> dict:
    approval = case_state.write_approval(
        case_dir,
        expected_revision=case_state.current_case_binding(case_dir)["case_revision"],
        approved_by="test",
        operation_action_id="action_approve",
    )
    case_state.write_send_request(
        case_dir,
        approval,
        requested_by="test",
        expected_revision=approval["case_revision"],
        operation_action_id="action_send",
    )
    return approval


class FaultMAX:
    def __init__(self, failure: BaseException | None = None):
        self.failure = failure
        self.uploads: list[bytes] = []
        self.sends = 0
        self.accepted = 0

    async def upload_file(self, path):
        self.uploads.append(Path(path).read_bytes())
        return "upload-token"

    async def send_file(self, user_id, token, text=""):
        self.sends += 1
        if self.failure is not None:
            self.accepted += 1
            raise self.failure
        return {"message": {"body": {"mid": "mid-1"}}}

    async def send_text(self, user_id, text, buttons=None):
        return None


def _run_delivery(cases: Path, api: FaultMAX, monkeypatch) -> None:
    intake._last_attempt.clear()
    monkeypatch.setattr(intake, "CASES_DIR", cases)
    monkeypatch.setattr(intake.backup_cases, "run_once", lambda: None)
    asyncio.run(intake._deliver_once(api, lambda kind, payload: None))


def _last_attempt(case_dir: Path) -> dict:
    paths = sorted((case_dir / case_state.DELIVERY_HISTORY_DIRNAME).glob("*.json"))
    assert paths
    return json.loads(paths[-1].read_text(encoding="utf-8"))


@pytest.mark.parametrize("failure", [
    httpx.ReadTimeout("accepted then timeout", request=httpx.Request("POST", "https://max.invalid")),
    httpx.ReadError("accepted then reset", request=httpx.Request("POST", "https://max.invalid")),
    httpx.HTTPStatusError(
        "accepted then 5xx",
        request=httpx.Request("POST", "https://max.invalid"),
        response=httpx.Response(503),
    ),
    RuntimeError("unexpected after external call started"),
])
def test_ambiguous_max_outcome_never_retries(tmp_path, monkeypatch, failure):
    cases, case_dir = _published_client_case(tmp_path)
    _approve_and_request(case_dir)
    api = FaultMAX(failure)

    _run_delivery(cases, api, monkeypatch)
    intake._last_attempt.clear()
    _run_delivery(cases, api, monkeypatch)

    assert api.accepted == 1
    assert api.sends == 1
    assert (case_dir / "SENDING").is_file()
    assert (case_dir / "STUCK").is_file()
    assert not (case_dir / "SENT").exists()
    assert _last_attempt(case_dir)["events"][-1]["category"] == "DELIVERY_AMBIGUOUS"


def test_proven_connect_failure_is_safe_retry_with_preserved_attempt(tmp_path, monkeypatch):
    cases, case_dir = _published_client_case(tmp_path)
    approval = _approve_and_request(case_dir)
    api = FaultMAX(
        httpx.ConnectError("refused", request=httpx.Request("POST", "https://max.invalid"))
    )

    _run_delivery(cases, api, monkeypatch)

    assert not (case_dir / "SENDING").exists()
    assert not (case_dir / "STUCK").exists()
    first = _last_attempt(case_dir)
    assert first["events"][-1]["category"] == "PRE_SEND_FAILURE"
    assert first["artifact_sha256"] == approval["artifact_sha256"]
    api.failure = None
    intake._last_attempt.clear()
    _run_delivery(cases, api, monkeypatch)
    assert api.sends == 2
    assert (case_dir / "SENT").is_file()
    assert len(list((case_dir / case_state.DELIVERY_HISTORY_DIRNAME).glob("*.json"))) == 2


def test_pre_send_validation_failure_makes_no_external_call(tmp_path, monkeypatch):
    cases, case_dir = _published_client_case(tmp_path)
    approval = _approve_and_request(case_dir)
    atomic_write_bytes(case_dir / approval["artifact"], b"changed")
    api = FaultMAX()

    _run_delivery(cases, api, monkeypatch)

    assert api.uploads == []
    assert api.sends == 0
    assert not (case_dir / case_state.DELIVERY_HISTORY_DIRNAME).exists()


def test_crash_after_sending_marker_never_causes_automatic_resend(
    tmp_path, monkeypatch
):
    cases, case_dir = _published_client_case(tmp_path)
    approval = _approve_and_request(case_dir)
    original_write = case_state.atomic_write_json

    def fail_attempt_history(path, *args, **kwargs):
        candidate = Path(path)
        if candidate.parent.name == case_state.DELIVERY_HISTORY_DIRNAME:
            raise OSError("injected attempt-history write failure")
        return original_write(candidate, *args, **kwargs)

    monkeypatch.setattr(case_state, "atomic_write_json", fail_attempt_history)
    with pytest.raises(OSError, match="injected"):
        case_state.prepare_delivery_attempt(
            case_dir,
            approval,
            recipient_reference="max_user_id:4242",
        )
    monkeypatch.setattr(case_state, "atomic_write_json", original_write)

    api = FaultMAX()
    _run_delivery(cases, api, monkeypatch)

    assert api.uploads == []
    assert api.sends == 0
    assert (case_dir / "SENDING").is_file()
    assert (case_dir / "STUCK").is_file()
    codes = {issue.code for issue in case_state.validate_case_state(case_dir)}
    assert "sending_attempt_history_missing" in codes


def test_sent_commit_failure_remains_ambiguous_and_never_resends(
    tmp_path, monkeypatch
):
    cases, case_dir = _published_client_case(tmp_path)
    _approve_and_request(case_dir)
    api = FaultMAX()

    def fail_sent_commit(*args, **kwargs):
        raise OSError("injected SENT commit failure")

    monkeypatch.setattr(intake, "write_sent", fail_sent_commit)
    _run_delivery(cases, api, monkeypatch)
    intake._last_attempt.clear()
    _run_delivery(cases, api, monkeypatch)

    assert api.sends == 1
    assert not (case_dir / "SENT").exists()
    assert (case_dir / "SENDING").is_file()
    assert (case_dir / "STUCK").is_file()
    assert _last_attempt(case_dir)["events"][-1]["category"] == "SENT_COMMIT_FAILED"


def test_blind_retry_is_rejected_and_keeps_all_evidence(tmp_path, monkeypatch):
    cases, case_dir = _published_client_case(tmp_path)
    _approve_and_request(case_dir)
    api = FaultMAX(
        httpx.ReadTimeout("accepted", request=httpx.Request("POST", "https://max.invalid"))
    )
    _run_delivery(cases, api, monkeypatch)
    before = {
        name: (case_dir / name).read_bytes()
        for name in ("SENDING", "STUCK")
    }
    attempt_before = _last_attempt(case_dir)

    response = intake.retry_stuck_case(case_dir.name)

    assert "запрещён" in response
    assert {name: (case_dir / name).read_bytes() for name in before} == before
    assert _last_attempt(case_dir) == attempt_before


def test_mark_delivered_reconciles_without_external_call_and_is_audited(
    tmp_path, monkeypatch
):
    cases, case_dir = _published_client_case(tmp_path)
    _approve_and_request(case_dir)
    api = FaultMAX(
        httpx.ReadTimeout("accepted", request=httpx.Request("POST", "https://max.invalid"))
    )
    _run_delivery(cases, api, monkeypatch)
    sending = case_state.load_workflow_marker(case_dir / "SENDING", "sending")
    before = observe_case(case_dir)
    audit = AuditLog(tmp_path / "audit.jsonl")
    service = CaseCommandService(cases, audit)

    result = service.mark_delivered(
        operator="operator",
        case_id=case_dir.name,
        expected_state_token=before.state_token,
        expected_revision=sending["case_revision"],
        expected_artifact_sha256=sending["artifact_sha256"],
        expected_attempt_id=sending["attempt_id"],
        reason="получатель подтвердил получение",
    )

    assert result.code == "delivery_marked_confirmed"
    assert api.sends == 1
    assert (case_dir / "SENT").is_file()
    assert not (case_dir / "SENDING").exists()
    assert not (case_dir / "STUCK").exists()
    events = case_state.load_delivery_attempt(case_dir, sending["attempt_id"])["events"]
    assert [event["category"] for event in events][-2:] == [
        "DELIVERY_AMBIGUOUS",
        "DELIVERED_CONFIRMED",
    ]
    rows, error = audit.recent()
    assert error is None
    completed = next(row for row in rows if row["result"] == "completed")
    assert completed["details"]["delivery_attempt"] == sending["attempt_id"]
    assert completed["details"]["reason"] == "получатель подтвердил получение"
    with pytest.raises(CommandError, match="изменился"):
        service.mark_delivered(
            operator="operator",
            case_id=case_dir.name,
            expected_state_token=before.state_token,
            expected_revision=sending["case_revision"],
            expected_artifact_sha256=sending["artifact_sha256"],
            expected_attempt_id=sending["attempt_id"],
            reason="повтор формы",
        )


def test_canonical_approval_rejects_unclassified_test_and_legacy(tmp_path, monkeypatch):
    cases, case_dir = _published_client_case(tmp_path)
    (case_dir / "operator_metadata.json").unlink()
    with pytest.raises(Exception, match="classification"):
        case_state.write_approval(
            case_dir, approved_by="test", operation_action_id="action"
        )
    atomic_write_json(case_dir / "operator_metadata.json", {
        "schema": case_state.OPERATOR_METADATA_SCHEMA,
        "classification": "test",
        "classified_at": case_state.utc_now(),
        "classified_by": "test",
    })
    with pytest.raises(Exception, match="CLIENT"):
        case_state.write_approval(
            case_dir, approved_by="test", operation_action_id="action"
        )
    monkeypatch.setattr(intake, "CASES_DIR", cases)
    assert "отключено" in intake.approve_case(case_dir.name)
    assert not (case_dir / "APPROVED").exists()


def test_approval_supersession_preserves_history_and_never_inherits(tmp_path):
    _, case_dir = _published_client_case(tmp_path)
    first = case_state.write_approval(
        case_dir, approved_by="operator", operation_action_id="action_first"
    )
    duplicate = case_state.write_approval(
        case_dir, approved_by="operator", operation_action_id="action_duplicate"
    )
    assert duplicate["approval_id"] == first["approval_id"]
    source_pdf = case_dir / "rev2_zakluchenie.pdf"
    source_list = case_dir / "rev2_list.pdf"
    source_report = case_dir / "rev2_otchet.pdf"
    atomic_write_bytes(source_pdf, b"%PDF-1.4\napproved-b\n")
    atomic_write_bytes(source_list, b"%PDF-1.4\nlist-b\n")
    atomic_write_bytes(source_report, b"%PDF-1.4\nreport-b\n")
    second_publication = case_state.write_publication_manifest(
        case_dir,
        case_dir / "case.json",
        [("report_pdf", source_report), ("zakluchenie_pdf", source_pdf),
         ("list_pdf", source_list)],
    )

    assert not (case_dir / "APPROVED").exists()
    history = case_state.approval_history(case_dir)
    assert [row["status"] for row in history].count("approved") == 1
    assert [row["status"] for row in history].count("superseded") == 1
    assert next(row for row in history if row["status"] == "superseded")[
        "superseded_by_revision"
    ] == second_publication["revision"]
    with pytest.raises(Exception, match="revision changed"):
        case_state.write_approval(
            case_dir,
            expected_revision=first["case_revision"],
            approved_by="operator",
            operation_action_id="action_stale",
        )
    second = case_state.write_approval(
        case_dir,
        expected_revision=second_publication["revision"],
        approved_by="operator",
        operation_action_id="action_second",
    )
    assert second["approval_id"] != first["approval_id"]


def test_delivery_uses_immutable_approved_bytes_after_source_render_changes(
    tmp_path, monkeypatch
):
    cases, case_dir = _published_client_case(tmp_path)
    approval = _approve_and_request(case_dir)
    # клиентский артефакт публикации – одностраничный отчёт (R10-H4B):
    # переписываем именно его исходник, доставка обязана отдать снимок
    source = case_dir / f"{case_dir.name}_otchet.pdf"
    atomic_write_bytes(source, b"%PDF-1.4\nnew-current-render\n")
    api = FaultMAX()

    _run_delivery(cases, api, monkeypatch)

    assert api.uploads == [(case_dir / approval["artifact"]).read_bytes()]
    assert b"report-a" in api.uploads[0]
    sent = case_state.load_workflow_marker(case_dir / "SENT", "sent")
    assert sent["artifact_sha256"] == approval["artifact_sha256"]


def test_publication_commit_during_send_cannot_replace_approved_bytes(
    tmp_path, monkeypatch
):
    cases, case_dir = _published_client_case(tmp_path)
    approval = _approve_and_request(case_dir)
    replacement_pdf = case_dir / "racing_zakluchenie.pdf"
    replacement_list = case_dir / "racing_list.pdf"
    replacement_report = case_dir / "racing_otchet.pdf"
    atomic_write_bytes(replacement_pdf, b"%PDF-1.4\nracing-b\n")
    atomic_write_bytes(replacement_list, b"%PDF-1.4\nracing-list-b\n")
    atomic_write_bytes(replacement_report, b"%PDF-1.4\nracing-report-b\n")

    class RacingMAX(FaultMAX):
        async def upload_file(self, path):
            try:
                case_state.write_publication_manifest(
                    case_dir,
                    case_dir / "case.json",
                    [
                        ("report_pdf", replacement_report),
                        ("zakluchenie_pdf", replacement_pdf),
                        ("list_pdf", replacement_list),
                    ],
                )
            except Exception as exc:
                self.publication_error = exc
            return await super().upload_file(path)

    api = RacingMAX()
    _run_delivery(cases, api, monkeypatch)

    assert "publication_error" in vars(api)
    assert "SENDING exists" in str(api.publication_error)
    assert api.uploads == [(case_dir / approval["artifact"]).read_bytes()]
    assert b"report-a" in api.uploads[0]
    assert (case_dir / "SENT").is_file()


def test_concurrent_render_publications_never_commit_a_hybrid(tmp_path, monkeypatch):
    from template import render as renderer

    _, case_dir = _published_client_case(tmp_path)
    (case_dir / "publication.json").unlink()
    tokens: dict[Path, bytes] = {}
    counter = 0
    guard = threading.Lock()

    def fake_render(src, out):
        nonlocal counter
        with guard:
            counter += 1
            token = f"attempt-{counter}".encode()
        path = Path(out)
        tokens[path.parent] = token
        atomic_write_bytes(path, b"%PDF-1.4\nfull-" + token)
        atomic_write_text(path.with_suffix(".html"), "full-" + token.decode())
        return 1

    def fake_list(src, out, full_pages):
        path = Path(out)
        token = tokens[path.parent]
        atomic_write_bytes(path, b"%PDF-1.4\nlist-" + token)
        atomic_write_text(path.with_suffix(".html"), "list-" + token.decode())
        return 1

    def fake_report(src, out, lang="ru"):
        path = Path(out)
        token = tokens[path.parent]
        atomic_write_bytes(path, b"%PDF-1.4\nreport-" + token)
        atomic_write_text(path.with_suffix(".html"), "report-" + token.decode())
        return 1

    monkeypatch.setattr(renderer, "render", fake_render)
    monkeypatch.setattr(renderer, "render_list", fake_list)
    monkeypatch.setattr(renderer, "render_report", fake_report)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(
            lambda _: renderer.render_publication(str(case_dir / "case.json"), case_dir,
                                                  include_legacy=True),
            range(2),
        ))

    assert results == [(1, 1), (1, 1)]
    publication = case_state.load_publication(case_dir)
    artifacts = {
        row["role"]: (case_dir / row["filename"]).read_bytes()
        for row in publication["artifacts"]
    }
    full_token = artifacts["zakluchenie_pdf"].split(b"full-", 1)[1]
    list_token = artifacts["list_pdf"].split(b"list-", 1)[1]
    report_token = artifacts["report_pdf"].split(b"report-", 1)[1]
    assert full_token == list_token == report_token
    assert not (case_dir / case_state.MUTATION_FILENAME).exists()
    assert not list(case_dir.glob(".render_*"))


def _stub_build_inputs(case_dir: Path, monkeypatch, mutate: str | None = None) -> None:
    for name in ("reasoning.json", "score.json", "extraction.json"):
        atomic_write_json(case_dir / name, {"schema": f"test.{name}/v1", "value": 1})
    atomic_write_text(case_dir / "intake.md", "представитель: Test\n")
    monkeypatch.setattr(build_case, "load_reasoning", lambda path: {"value": 1})
    monkeypatch.setattr(build_case, "load_score", lambda path: {"value": 1})
    monkeypatch.setattr(build_case, "load_extraction", lambda path: {"frames": []})
    monkeypatch.setattr(build_case, "validate_case", lambda payload, source="<memory>": payload)

    def fake_build(reasoning, score, root, lang):
        if mutate is not None:
            path = root / mutate
            if mutate == "unrelated.txt":
                atomic_write_text(path, "changed\n")
            elif path.suffix == ".md":
                atomic_write_text(path, "представитель: Changed\n")
            else:
                atomic_write_json(path, {"schema": f"test.{mutate}/v1", "value": 2})
        return {"candidate": "new", "lang": lang}

    monkeypatch.setattr(build_case, "build", fake_build)


@pytest.mark.parametrize(
    "mutated_input",
    ["reasoning.json", "score.json", "intake.md", "geo.json"],
)
def test_build_rejects_every_consumed_input_changed_mid_build(
    tmp_path, monkeypatch, mutated_input
):
    case_dir = tmp_path / "case"
    case_dir.mkdir()
    atomic_write_json(case_dir / "case.json", {"candidate": "old"})
    _stub_build_inputs(case_dir, monkeypatch, mutate=mutated_input)

    with pytest.raises(Exception, match="inputs changed"):
        build_case.build_and_publish(case_dir)

    assert json.loads((case_dir / "case.json").read_text(encoding="utf-8")) == {
        "candidate": "old"
    }
    assert not (case_dir / "build_input_manifest.json").exists()


def test_build_records_full_input_manifest_and_ignores_unrelated_file(
    tmp_path, monkeypatch
):
    case_dir = tmp_path / "case"
    case_dir.mkdir()
    atomic_write_json(case_dir / "case.json", {"candidate": "old"})
    _stub_build_inputs(case_dir, monkeypatch, mutate="unrelated.txt")

    build_case.build_and_publish(case_dir)

    manifest = json.loads(
        (case_dir / "build_input_manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["schema"] == build_case.BUILD_INPUT_MANIFEST_SCHEMA
    logical_ids = {row["logical_id"] for row in manifest["inputs"]}
    assert {"reasoning.json", "score.json", "extraction.json", "intake.md"}.issubset(
        logical_ids
    )
    assert manifest["input_manifest_hash"]
    assert manifest["case_sha256"]


def test_state_scanner_reports_new_impossible_delivery_combinations(tmp_path):
    _, case_dir = _published_client_case(tmp_path)
    approval = _approve_and_request(case_dir)
    sending, delivery_artifact = case_state.prepare_delivery_attempt(
        case_dir, approval, recipient_reference="max_user_id:4242"
    )
    second = case_state.load_delivery_attempt(case_dir, sending["attempt_id"])
    second["attempt_id"] = "delivery_" + "f" * 32
    atomic_write_json(
        case_dir / case_state.DELIVERY_HISTORY_DIRNAME / f"{second['attempt_id']}.json",
        second,
        expected_sha256=None,
    )
    delivery_artifact.unlink()
    changed_approval = dict(approval)
    changed_approval["approval_id"] = "approval_" + "e" * 32
    atomic_write_json(case_dir / "APPROVED", changed_approval)
    atomic_write_json(case_dir / "operator_metadata.json", {
        "schema": case_state.OPERATOR_METADATA_SCHEMA,
        "classification": "test",
        "classified_at": case_state.utc_now(),
        "classified_by": "test",
    })
    atomic_write_json(case_dir / "SENT", {
        **sending,
        "kind": "sent",
        "sent_at": case_state.utc_now(),
        "mid": "mid",
    })
    case_state.write_stuck(
        case_dir,
        "unresolved",
        binding=sending,
        category="delivery_ambiguous",
    )

    codes = {issue.code for issue in case_state.validate_case_state(case_dir)}

    assert {
        "sending_residue_after_sent",
        "stuck_residue_after_sent",
        "non_client_send_state",
        "multiple_active_delivery_attempts",
        "delivery_attempt_artifact_missing",
        "attempt_references_superseded_approval",
    }.issubset(codes)
