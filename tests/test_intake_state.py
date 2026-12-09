from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

import case_state
import intake
from state_atomicity import AtomicWriteConflict, atomic_write_bytes, atomic_write_json, atomic_write_text


REPO = Path(__file__).resolve().parents[1]


def _published_case(cases_root: Path) -> Path:
    case_dir = cases_root / "probe"
    case_dir.mkdir(parents=True)
    payload = json.loads(
        (REPO / "experiments/visual-v2/fixtures/buguruslan_corn.json").read_text(
            encoding="utf-8"
        )
    )
    payload["meta"]["case_id"] = case_dir.name
    payload["photos"] = []
    atomic_write_json(case_dir / "case.json", payload)
    conclusion = case_dir / "probe_zakluchenie.pdf"
    decision = case_dir / "probe_list.pdf"
    atomic_write_bytes(conclusion, b"%PDF-1.4\nconclusion\n")
    report = case_dir / "probe_otchet.pdf"
    atomic_write_bytes(decision, b"%PDF-1.4\nlist\n")
    atomic_write_bytes(report, b"%PDF-1.4\nreport\n")
    case_state.write_publication_manifest(
        case_dir,
        case_dir / "case.json",
        [("report_pdf", report), ("zakluchenie_pdf", conclusion), ("list_pdf", decision)],
    )
    atomic_write_json(case_dir / "operator_metadata.json", {
        "schema": case_state.OPERATOR_METADATA_SCHEMA,
        "classification": "client",
        "classified_at": case_state.utc_now(),
        "classified_by": "test",
    })
    atomic_write_text(case_dir / "intake.md", "max_user_id: 42\n")
    return case_dir


def _approve_and_request(case_dir: Path) -> dict:
    approval = case_state.write_approval(
        case_dir,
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


def test_stale_draft_meta_writer_is_rejected(tmp_path, monkeypatch):
    cases_root = tmp_path / "cases"
    monkeypatch.setattr(intake, "CASES_DIR", cases_root)
    first = intake.load_meta(42)
    stale = intake.load_meta(42)
    first["photos"] = 1
    intake.save_meta(42, first)
    stale["texts"] = 1

    with pytest.raises(AtomicWriteConflict):
        intake.save_meta(42, stale)

    assert intake.load_meta(42)["photos"] == 1
    assert intake.load_meta(42)["texts"] == 0


def test_interrupted_hidden_case_assembly_is_reported(tmp_path):
    cases_root = tmp_path / "cases"
    staging = cases_root / ".deadbeef.casebuild"
    staging.mkdir(parents=True)
    atomic_write_text(staging / "intake.md", "partial\n")

    report = case_state.scan_cases(cases_root)

    assert report["ok"] is False
    assert any(issue["code"] == "interrupted_case_assembly" for issue in report["issues"])


def test_delivery_never_uses_artifact_changed_after_approval(tmp_path, monkeypatch):
    cases_root = tmp_path / "cases"
    case_dir = _published_case(cases_root)
    approval = _approve_and_request(case_dir)
    atomic_write_bytes(case_dir / approval["artifact"], b"%PDF-1.4\nchanged\n")
    monkeypatch.setattr(intake, "CASES_DIR", cases_root)

    class API:
        def __init__(self):
            self.uploads = 0

        async def upload_file(self, path):
            self.uploads += 1
            return "token"

    api = API()
    asyncio.run(intake._deliver_once(api, lambda kind, payload: None))

    assert api.uploads == 0
    assert not (case_dir / "SENT").exists()
    codes = {issue.code for issue in case_state.validate_case_state(case_dir)}
    assert "publication_incomplete" in codes
    assert "approval_binding_mismatch" in codes


def test_sent_commit_failure_preserves_ambiguous_sending_state(tmp_path, monkeypatch):
    cases_root = tmp_path / "cases"
    case_dir = _published_case(cases_root)
    _approve_and_request(case_dir)
    monkeypatch.setattr(intake, "CASES_DIR", cases_root)
    monkeypatch.setattr(intake, "write_sent", lambda *args, **kwargs: (_ for _ in ()).throw(
        OSError("injected SENT failure")
    ))

    class API:
        def __init__(self):
            self.files_sent = 0

        async def upload_file(self, path):
            return "token"

        async def send_file(self, user_id, token, text=""):
            self.files_sent += 1
            return {"message": {"body": {"mid": "mid-1"}}}

        async def send_text(self, user_id, text, buttons=None):
            return None

    api = API()
    asyncio.run(intake._deliver_once(api, lambda kind, payload: None))

    assert api.files_sent == 1
    assert (case_dir / "SENDING").is_file()
    assert (case_dir / "STUCK").is_file()
    assert not (case_dir / "SENT").exists()
