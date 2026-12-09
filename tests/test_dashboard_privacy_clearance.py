from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from argon2 import PasswordHasher
from fastapi.testclient import TestClient

import dashboard.config as dashboard_config
import case_state
from dashboard.app import create_app
from dashboard.auth import AuthSettings
from dashboard.lifecycle import derive_case_lifecycle
from dashboard.services import observe_case
from intake_case_builder import build_intake_case, solid_jpeg
from llm_execution import build_request
from server_boundary.bundle import OutboundBundleStore
from server_boundary.contracts import OutboundBundleV1, SanitizedArtifactV1
from server_boundary.errors import PrivacyError
from server_boundary.privacy import encode_content
from server_boundary.security import calculate_outbound_bundle_hash, sha256_bytes
from server_boundary.server_a import ServerAClient
from state_atomicity import atomic_write_bytes, atomic_write_json, atomic_write_text


REPO = Path(__file__).resolve().parents[1]
FIXTURES = REPO / "fixtures"
PASSWORD = "correct horse battery staple"
A_SECRET = b"a" * 32
B_SECRET = b"b" * 32


@pytest.fixture
def privacy_env(tmp_path, monkeypatch):
    cases = tmp_path / "cases"
    state = tmp_path / "state"
    cache = tmp_path / "thumbs"
    cases.mkdir()
    state.mkdir()
    monkeypatch.setattr(dashboard_config, "CASES_DIR", cases)
    monkeypatch.setattr(dashboard_config, "DRAFTS_DIR", cases / "_draft")
    monkeypatch.setattr(dashboard_config, "STATE_DIR", state)
    monkeypatch.setattr(dashboard_config, "INGRESS_DB_PATH", state / "ingress.sqlite3")
    monkeypatch.setattr(dashboard_config, "AUDIT_LOG_PATH", state / "dashboard_audit.jsonl")
    monkeypatch.setattr(dashboard_config, "THUMB_CACHE_DIR", cache)
    monkeypatch.setattr(
        dashboard_config,
        "OFFHOST_BACKUP_STATUS_PATH",
        state / "offhost_backup_status.json",
    )
    settings = AuthSettings(
        username="operator",
        password_hash=PasswordHasher(
            time_cost=1,
            memory_cost=8192,
            parallelism=1,
        ).hash(PASSWORD),
        session_ttl_seconds=600,
        session_idle_seconds=60,
        login_max_failures=5,
        login_window_seconds=300,
        login_lock_seconds=300,
    )
    application = create_app(settings)
    return {
        "cases": cases,
        "state": state,
        "app": application,
        "client": TestClient(application),
    }


def _boundary_client() -> ServerAClient:
    return ServerAClient(
        signing_key_id="a-current",
        signing_secret=A_SECRET,
        b_verification_keys={"b-current": B_SECRET},
    )


def _metadata(case_dir: Path, classification: str) -> None:
    atomic_write_json(case_dir / "operator_metadata.json", {
        "schema": "agro.operator-metadata/v1.0",
        "classification": classification,
        "classified_at": "2026-09-08T10:00:00+00:00",
        "classified_by": "fixture",
    })


def _media_case(cases: Path, name: str = "client_case") -> Path:
    """Кейс через настоящую сборку приёма (intake_case_builder, AUDIT.md К3 Б)."""
    case_dir = build_intake_case(
        cases,
        name,
        photos=[
            (filename, solid_jpeg((32, 24), (index * 20, 50, 70)))
            for index, filename in enumerate(
                ("paper.jpg", "field.jpg", "row.jpg", "split.jpg", "ruler.jpg", "frame.jpg"),
                start=1,
            )
        ],
        files={
            "intake.md": (
                "съёмка: 08.09.2026\n"
                "обращение: 08.09.2026\n"
                "тип: оценка_состояния\n"
                "культура: кукуруза\n"
                "отправитель: Иван Петров\n"
                "хозяйство: ООО Ромашка\n\n"
                "Материал от Иван Петров из ООО Ромашка.\n"
            ),
            "voice.txt": "Междурядья сухие.\n",
        },
    )
    _metadata(case_dir, "client")
    return case_dir


def _reasoning_case(cases: Path, name: str = "test_reasoning") -> Path:
    case_dir = build_intake_case(
        cases,
        name,
        files={
            target: (FIXTURES / source).read_bytes()
            for source, target in (
                ("extraction_kukuruza_zerno.json", "extraction.json"),
                ("r09/score_kukuruza_zerno.json", "score.json"),
                ("cropcalc_kukuruza_zerno.json", "cropcalc.json"),
            )
        },
    )
    _metadata(case_dir, "test")
    return case_dir


def _prepare_media_bundle(env, name: str = "client_case"):
    case_dir = _media_case(env["cases"], name)
    boundary = _boundary_client()
    request = build_request("extraction", case_dir)
    preview = boundary.prepare_privacy_preview(request, case_dir)
    bundle_id = preview["bundle_sha256"].removeprefix("sha256:")
    return case_dir, boundary, request, bundle_id


def _login(client: TestClient) -> None:
    page = client.get("/login")
    token = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    assert token
    response = client.post(
        "/login",
        data={
            "csrf_token": token.group(1),
            "username": "operator",
            "password": PASSWORD,
        },
        follow_redirects=False,
    )
    assert response.status_code == 303


def _form_from_detail(client: TestClient, case_id: str, bundle_id: str) -> dict[str, str]:
    page = client.get(f"/privacy/{case_id}/{bundle_id}")
    assert page.status_code == 200
    values = {}
    for name in (
        "csrf_token",
        "expected_bundle_sha256",
        "expected_policy_version",
        "expected_state_token",
        "confirm",
    ):
        match = re.search(rf'name="{name}" value="([^"]*)"', page.text)
        assert match, name
        values[name] = match.group(1)
    return values


def _clearance_path(case_dir: Path, bundle_id: str) -> Path:
    return case_dir / "remote_bundles" / bundle_id / "privacy_clearance.json"


def test_privacy_bundle_views_are_authenticated_and_show_only_sanitized_material(
    privacy_env,
):
    case_dir, _, _, bundle_id = _prepare_media_bundle(privacy_env)
    evidence_id = next((case_dir / "privacy_redactions").glob("redaction_*.json")).stem
    client = privacy_env["client"]
    for path in (
        "/privacy",
        f"/privacy/{case_dir.name}/{bundle_id}",
        f"/privacy/{case_dir.name}/{bundle_id}/media/1",
        f"/privacy-redactions/{case_dir.name}/{evidence_id}",
    ):
        response = client.get(path, follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"] == "/login"

    _login(client)
    listing = client.get("/privacy")
    detail = client.get(f"/privacy/{case_dir.name}/{bundle_id}")
    redaction = client.get(f"/privacy-redactions/{case_dir.name}/{evidence_id}")
    media = client.get(f"/privacy/{case_dir.name}/{bundle_id}/media/1")

    assert listing.status_code == 200
    assert "NEEDS_REVIEW" in listing.text
    assert "Deterministic text redaction" in listing.text
    assert detail.status_code == 200
    assert "[CLIENT]" in detail.text
    assert "Иван Петров" not in detail.text
    assert "ООО Ромашка" not in detail.text
    assert "human_media_review_required" in detail.text
    assert "image/jpeg" in detail.text
    assert media.status_code == 200
    assert media.headers["content-type"] == "image/jpeg"
    assert not any(
        "photos/" in link
        for link in re.findall(r'href="([^"]+)"', detail.text)
    )
    assert redaction.status_code == 200
    assert "AUTO_CLEAR" in redaction.text
    assert "Sanitized candidate" in redaction.text
    assert "Иван Петров" not in redaction.text
    assert "ООО Ромашка" not in redaction.text


def test_privacy_clearance_requires_auth_csrf_and_post(privacy_env):
    case_dir, _, _, bundle_id = _prepare_media_bundle(privacy_env)
    client = privacy_env["client"]
    path = f"/privacy/{case_dir.name}/{bundle_id}/clearance"

    unauthenticated = client.post(
        path,
        data={"csrf_token": "none"},
        follow_redirects=False,
    )
    assert unauthenticated.status_code == 303
    assert not _clearance_path(case_dir, bundle_id).exists()

    _login(client)
    assert client.get(path).status_code == 405
    form = _form_from_detail(client, case_dir.name, bundle_id)
    form["csrf_token"] = "wrong"
    assert client.post(path, data=form).status_code == 403
    assert not _clearance_path(case_dir, bundle_id).exists()


def test_stale_bundle_is_rejected_and_new_hash_requires_new_review(privacy_env):
    case_dir, boundary, _, bundle_id = _prepare_media_bundle(privacy_env)
    client = privacy_env["client"]
    _login(client)
    form = _form_from_detail(client, case_dir.name, bundle_id)
    with (case_dir / "voice.txt").open("a", encoding="utf-8") as stream:
        stream.write("Осмотрен нижний ярус.\n")

    stale = client.post(
        f"/privacy/{case_dir.name}/{bundle_id}/clearance",
        data=form,
    )
    assert stale.status_code == 409
    assert "Bundle changed" in stale.text
    assert not _clearance_path(case_dir, bundle_id).exists()
    old_view = privacy_env["app"].state.privacy_bundles.inspect(
        case_dir.name,
        bundle_id,
    )
    assert old_view.clearance_state == "STALE"

    revised = build_request("extraction", case_dir)
    revised_preview = boundary.prepare_privacy_preview(revised, case_dir)
    revised_id = revised_preview["bundle_sha256"].removeprefix("sha256:")
    assert revised_id != bundle_id
    new_view = privacy_env["app"].state.privacy_bundles.inspect(
        case_dir.name,
        revised_id,
    )
    assert new_view.clearance_state == "NEEDS_REVIEW"


def test_stale_remote_clearance_blocks_derived_ready_to_send(privacy_env):
    case_dir = _media_case(privacy_env["cases"], "ready_with_bundle")
    intake_path = case_dir / "intake.md"
    atomic_write_text(
        intake_path,
        intake_path.read_text(encoding="utf-8").replace(
            "\n\nМатериал", "\nmax_user_id: 4242\n\nМатериал"
        ),
    )
    boundary = _boundary_client()
    request = build_request("extraction", case_dir)
    boundary.prepare_privacy_preview(request, case_dir)
    boundary.approve_privacy_clearance(request, case_dir, actor="operator")

    payload = json.loads(
        (REPO / "experiments/visual-v2/fixtures/buguruslan_corn.json").read_text(
            encoding="utf-8"
        )
    )
    payload["meta"]["case_id"] = case_dir.name
    payload["photos"] = []
    atomic_write_json(case_dir / "case.json", payload)
    conclusion = case_dir / f"{case_dir.name}_zakluchenie.pdf"
    decision = case_dir / f"{case_dir.name}_list.pdf"
    atomic_write_bytes(conclusion, b"%PDF-1.4\nconclusion\n")
    report = case_dir / f"{case_dir.name}_otchet.pdf"
    atomic_write_bytes(decision, b"%PDF-1.4\nlist\n")
    atomic_write_bytes(report, b"%PDF-1.4\nreport\n")
    case_state.write_publication_manifest(
        case_dir,
        case_dir / "case.json",
        [("report_pdf", report), ("zakluchenie_pdf", conclusion), ("list_pdf", decision)],
    )
    service = privacy_env["app"].state.commands
    before = observe_case(case_dir)
    service.approve(
        operator="operator",
        case_id=case_dir.name,
        expected_state_token=before.state_token,
        expected_revision=before.revision or "",
        expected_artifact_sha256=before.artifact_sha256 or "",
    )
    assert derive_case_lifecycle(case_dir).ready_to_send is True

    with (case_dir / "voice.txt").open("a", encoding="utf-8") as stream:
        stream.write("Изменённый source revision.\n")
    stale = derive_case_lifecycle(case_dir)
    assert stale.privacy_state == "STALE"
    assert stale.ready_to_send is False
    assert any(
        item.code == "privacy_clear" and not item.satisfied
        for item in stale.readiness
    )


def test_altered_displayed_bundle_hash_is_rejected(privacy_env):
    case_dir, _, _, bundle_id = _prepare_media_bundle(privacy_env)
    client = privacy_env["client"]
    _login(client)
    form = _form_from_detail(client, case_dir.name, bundle_id)
    form["expected_bundle_sha256"] = "sha256:" + "f" * 64

    response = client.post(
        f"/privacy/{case_dir.name}/{bundle_id}/clearance",
        data=form,
    )
    assert response.status_code == 409
    assert not _clearance_path(case_dir, bundle_id).exists()


def _materialize_blocked_bundle(case_dir: Path, bundle_id: str) -> str:
    store = OutboundBundleStore(case_dir)
    original = store.load("sha256:" + bundle_id)
    unsafe = b"agronom@example.org\n"
    artifact_payload = original.input_artifacts[0].model_dump(mode="json")
    artifact_payload.update({
        "content_base64": encode_content(unsafe),
        "size_bytes": len(unsafe),
        "sha256": sha256_bytes(unsafe),
    })
    artifact = SanitizedArtifactV1.model_validate(artifact_payload)
    artifacts = (artifact, *original.input_artifacts[1:])
    manifest = original.manifest.model_dump(mode="json", by_alias=True)
    manifest["text_artifact_hashes"] = [item.sha256 for item in artifacts]
    manifest["bundle_sha256"] = "sha256:" + "0" * 64
    artifact_rows = [item.model_dump(mode="json") for item in artifacts]
    media_rows = [item.model_dump(mode="json") for item in original.ordered_media]
    manifest["bundle_sha256"] = calculate_outbound_bundle_hash(
        manifest,
        artifact_rows,
        media_rows,
    )
    blocked = OutboundBundleV1.model_validate({
        "manifest": manifest,
        "input_artifacts": artifact_rows,
        "ordered_media": media_rows,
    })
    with pytest.raises(PrivacyError):
        store.materialize(blocked)
    return blocked.manifest.bundle_sha256.removeprefix("sha256:")


def test_automated_hard_block_cannot_be_overridden(privacy_env):
    case_dir, _, _, bundle_id = _prepare_media_bundle(privacy_env)
    blocked_id = _materialize_blocked_bundle(case_dir, bundle_id)
    assert not (case_dir / "remote_bundles" / blocked_id).exists()
    assert not _clearance_path(case_dir, blocked_id).exists()


def test_double_submit_is_idempotent_audited_and_actor_stays_a_only(privacy_env):
    case_dir, boundary, request, bundle_id = _prepare_media_bundle(privacy_env)
    client = privacy_env["client"]
    with pytest.raises(PrivacyError, match="pre-existing exact privacy clearance"):
        boundary.create_job(request, case_dir)
    with pytest.raises(PrivacyError, match="legacy boolean"):
        boundary.create_job(request, case_dir, media_privacy_approved=True)

    _login(client)
    form = _form_from_detail(client, case_dir.name, bundle_id)
    path = f"/privacy/{case_dir.name}/{bundle_id}/clearance"
    first = client.post(path, data=form, follow_redirects=False)
    first_record = OutboundBundleStore(case_dir).load_clearance("sha256:" + bundle_id)
    second = client.post(path, data=form, follow_redirects=False)
    second_record = OutboundBundleStore(case_dir).load_clearance("sha256:" + bundle_id)

    assert first.status_code == second.status_code == 303
    assert first_record.clearance_id == second_record.clearance_id
    assert first_record.review_type == "human-reviewed"
    assert first_record.actor == "operator"
    assert len(list(_clearance_path(case_dir, bundle_id).parent.glob("privacy_clearance.json"))) == 1

    job = boundary.create_job(
        request,
        case_dir,
        privacy_clearance_id=first_record.clearance_id,
    )
    wire = boundary.serialize_job(job).decode("utf-8")
    assert job.privacy_clearance.review_type == "human-reviewed"
    assert "operator" not in wire

    rows, error = privacy_env["app"].state.audit.recent(20)
    assert error is None
    completed = [
        row
        for row in rows
        if row["action"] == "approve_privacy_clearance"
        and row["result"] == "completed"
    ]
    assert {row["message_code"] for row in completed} == {
        "privacy_clearance_created",
        "privacy_clearance_exists",
    }
    assert all(row["operator"] == "operator" for row in completed)
    audit_text = (privacy_env["state"] / "dashboard_audit.jsonl").read_text(
        encoding="utf-8"
    )
    assert "Междурядья сухие" not in audit_text
    assert "[CLIENT]" not in audit_text


def test_test_automated_clearance_is_visibly_distinct(privacy_env):
    case_dir = _reasoning_case(privacy_env["cases"])
    boundary = _boundary_client()
    request = build_request("reasoning", case_dir)
    job = boundary.create_job(request, case_dir)
    bundle_id = job.outbound_bundle.bundle_sha256.removeprefix("sha256:")
    client = privacy_env["client"]
    _login(client)

    detail = client.get(f"/privacy/{case_dir.name}/{bundle_id}")
    assert detail.status_code == 200
    assert "AUTOMATED CLEARANCE" in detail.text
    assert "HUMAN_REVIEWED" not in detail.text
    record = OutboundBundleStore(case_dir).load_clearance(
        job.outbound_bundle.bundle_sha256
    )
    assert record.review_type == "automated-only"
