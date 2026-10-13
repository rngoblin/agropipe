from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

import case_state
from state_atomicity import atomic_unlink, atomic_write_bytes, atomic_write_json, temporary_path_for


REPO = Path(__file__).resolve().parents[1]


def _case(tmp_path: Path) -> Path:
    root = tmp_path / "cases"
    case_dir = root / "probe"
    case_dir.mkdir(parents=True)
    payload = json.loads(
        (REPO / "experiments/visual-v2/fixtures/buguruslan_corn.json").read_text(
            encoding="utf-8"
        )
    )
    payload["meta"]["case_id"] = "probe"
    payload["photos"] = []
    atomic_write_json(
        case_dir / "case.json",
        payload,
        payload_validator=lambda value, source: case_state.load_case_from_payload(value, source),
    )
    atomic_write_bytes(case_dir / "probe_zakluchenie.pdf", b"%PDF-1.4\ncomplete\n")
    atomic_write_bytes(case_dir / "probe_list.pdf", b"%PDF-1.4\nlist\n")
    atomic_write_bytes(case_dir / "probe_otchet.pdf", b"%PDF-1.4\nreport\n")
    atomic_write_json(case_dir / "operator_metadata.json", {
        "schema": case_state.OPERATOR_METADATA_SCHEMA,
        "classification": "client",
        "classified_at": case_state.utc_now(),
        "classified_by": "test",
    })
    return case_dir


def _approve(case_dir: Path) -> dict:
    return case_state.write_approval(
        case_dir,
        approved_by="test",
        operation_action_id="action_test",
    )


def test_publication_is_commit_boundary_and_approval_binds_exact_revision(tmp_path):
    case_dir = _case(tmp_path)
    publication = case_state.write_publication_manifest(
        case_dir,
        case_dir / "case.json",
        [
            ("report_pdf", case_dir / "probe_otchet.pdf"),
            ("zakluchenie_pdf", case_dir / "probe_zakluchenie.pdf"),
            ("list_pdf", case_dir / "probe_list.pdf"),
        ],
    )
    approval = _approve(case_dir)
    assert approval["case_revision"] == publication["revision"]
    assert case_state.marker_matches_current(case_dir, approval)
    assert not case_state.validate_case_state(case_dir)


def test_delivery_attempt_is_bound_to_approval_and_publication(tmp_path):
    case_dir = _case(tmp_path)
    case_state.write_publication_manifest(
        case_dir,
        case_dir / "case.json",
        [
            ("report_pdf", case_dir / "probe_otchet.pdf"),
            ("zakluchenie_pdf", case_dir / "probe_zakluchenie.pdf"),
            ("list_pdf", case_dir / "probe_list.pdf"),
        ],
    )
    approval = _approve(case_dir)
    sending, _ = case_state.prepare_delivery_attempt(
        case_dir, approval, recipient_reference="max_user_id:42"
    )
    sent = case_state.write_sent(case_dir, sending, "mid-1")
    assert sent["attempt_id"] == sending["attempt_id"]
    atomic_unlink(case_dir / "SENDING")
    assert not case_state.validate_case_state(case_dir)


def test_changed_pdf_invalidates_publication_approval_and_delivery(tmp_path):
    case_dir = _case(tmp_path)
    case_state.write_publication_manifest(
        case_dir,
        case_dir / "case.json",
        [
            ("report_pdf", case_dir / "probe_otchet.pdf"),
            ("zakluchenie_pdf", case_dir / "probe_zakluchenie.pdf"),
            ("list_pdf", case_dir / "probe_list.pdf"),
        ],
    )
    approval = _approve(case_dir)
    sending, _ = case_state.prepare_delivery_attempt(
        case_dir, approval, recipient_reference="max_user_id:42"
    )
    case_state.write_sent(case_dir, sending, "mid-1")
    atomic_write_bytes(case_dir / approval["artifact"], b"%PDF-1.4\nchanged\n")
    codes = {issue.code for issue in case_state.validate_case_state(case_dir)}
    assert "publication_incomplete" in codes
    assert "approval_binding_mismatch" in codes
    assert "delivery_binding_mismatch" in codes


def test_corrupt_json_and_legacy_marker_are_distinguished(tmp_path):
    case_dir = _case(tmp_path)
    (case_dir / "outcome.json").write_text("{", encoding="utf-8")
    (case_dir / "APPROVED").write_text("legacy", encoding="utf-8")
    issues = case_state.validate_case_state(case_dir)
    by_code = {issue.code: issue.severity for issue in issues}
    assert by_code["corrupt_json"] == "CRITICAL"
    assert by_code["legacy_unbound_marker"] == "HIGH"


def test_interrupted_mutation_and_abandoned_temp_are_visible(tmp_path):
    case_dir = _case(tmp_path)
    case_state.begin_case_mutation(case_dir, "append_material")
    with pytest.raises(Exception, match="uncommitted mutation"):
        _approve(case_dir)
    temp = temporary_path_for(case_dir / "meta.json")
    temp.write_text("partial", encoding="utf-8")
    report = case_state.scan_cases(case_dir.parent)
    codes = {issue["code"] for issue in report["issues"]}
    assert report["ok"] is False
    assert "interrupted_mutation" in codes
    assert "abandoned_temp" in codes


def test_quarantine_retains_bytes_hash_reason_and_operator_action(tmp_path):
    case_dir = _case(tmp_path)
    corrupt = case_dir / "outcome.json"
    corrupt.write_bytes(b"{broken")
    destination = case_state.quarantine_artifact(
        corrupt, case_dir.parent, "invalid JSON"
    )
    assert not corrupt.exists()
    assert (destination / "artifact.corrupt").read_bytes() == b"{broken"
    record = json.loads((destination / "record.json").read_text(encoding="utf-8"))
    assert record["status"] == "quarantined"
    assert record["validation_failure"] == "invalid JSON"
    assert record["sha256"]
    assert record["operator_action"]


def test_same_marker_cannot_be_created_for_two_concurrent_attempts(tmp_path):
    case_dir = _case(tmp_path)
    case_state.write_publication_manifest(
        case_dir,
        case_dir / "case.json",
        [
            ("report_pdf", case_dir / "probe_otchet.pdf"),
            ("zakluchenie_pdf", case_dir / "probe_zakluchenie.pdf"),
            ("list_pdf", case_dir / "probe_list.pdf"),
        ],
    )
    approval = _approve(case_dir)
    case_state.prepare_delivery_attempt(
        case_dir, approval, recipient_reference="max_user_id:42"
    )
    with pytest.raises(Exception) as caught:
        case_state.prepare_delivery_attempt(
            case_dir, approval, recipient_reference="max_user_id:42"
        )
    assert "active or ambiguous" in str(caught.value)


def test_legacy_case_without_publication_remains_readable_but_not_approvable(tmp_path):
    case_dir = _case(tmp_path)
    (case_dir / "publication.json").unlink(missing_ok=True)

    binding = case_state.current_case_binding(case_dir)
    assert binding["case_revision"] == binding["case_sha256"]
    with pytest.raises(Exception, match="committed publication"):
        _approve(case_dir)
