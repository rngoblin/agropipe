from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import httpx
from argon2 import PasswordHasher
from fastapi.testclient import TestClient
from PIL import Image

import case_state
import dashboard.config as dashboard_config
import dashboard.data as dashboard_data
import dashboard.health as dashboard_health
import intake
import webhook_ingress
from dashboard.app import _safe_case_dir, _safe_filename, create_app
from dashboard.auth import AuthSettings
from dashboard.services import CaseCommandService, CommandError, observe_case
from state_atomicity import atomic_write_bytes, atomic_write_json, atomic_write_text, sha256_file


REPO = Path(__file__).resolve().parents[1]
PASSWORD = "correct horse battery staple"


class Clock:
    def __init__(self):
        self.value = 1_900_000_000.0

    def __call__(self) -> float:
        return self.value


@pytest.fixture
def dashboard_env(tmp_path, monkeypatch):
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
    monkeypatch.setattr(
        dashboard_config,
        "OFFHOST_BACKUP_STATUS_PATH",
        state / "offhost_backup_status.json",
    )
    monkeypatch.setattr(dashboard_config, "THUMB_CACHE_DIR", cache)
    monkeypatch.setattr(dashboard_config, "OWNER_USER_ID", 4242)
    password_hash = PasswordHasher(
        time_cost=1, memory_cost=8192, parallelism=1
    ).hash(PASSWORD)
    settings = AuthSettings(
        username="operator",
        password_hash=password_hash,
        session_ttl_seconds=600,
        session_idle_seconds=60,
        login_max_failures=5,
        login_window_seconds=300,
        login_lock_seconds=300,
    )
    clock = Clock()
    application = create_app(settings, now=clock)
    client = TestClient(application)
    return {
        "cases": cases,
        "state": state,
        "app": application,
        "client": client,
        "settings": settings,
        "clock": clock,
    }


def _login(client: TestClient, password: str = PASSWORD, username: str = "operator"):
    page = client.get("/login")
    match = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    assert match
    return client.post(
        "/login",
        data={"csrf_token": match.group(1), "username": username, "password": password},
        follow_redirects=False,
    )


def _csrf(client: TestClient) -> str:
    page = client.get("/")
    match = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    assert match
    return match.group(1)


def _fixture_case(case_dir: Path) -> Path:
    case_dir.mkdir(parents=True)
    payload = json.loads(
        (REPO / "experiments/visual-v2/fixtures/buguruslan_corn.json").read_text(
            encoding="utf-8"
        )
    )
    payload["meta"]["case_id"] = case_dir.name
    payload["photos"] = []
    atomic_write_json(case_dir / "case.json", payload)
    atomic_write_text(
        case_dir / "intake.md",
        "культура: кукуруза\nрегион: Самарская область\nmax_user_id: 4242\n",
    )
    return case_dir


def _published_case(cases: Path, name: str = "case_001") -> Path:
    case_dir = _fixture_case(cases / name)
    conclusion = case_dir / f"{name}_zakluchenie.pdf"
    decision = case_dir / f"{name}_list.pdf"
    atomic_write_bytes(conclusion, b"%PDF-1.4\nconclusion\n")
    report = case_dir / f"{name}_otchet.pdf"
    atomic_write_bytes(decision, b"%PDF-1.4\nlist\n")
    atomic_write_bytes(report, b"%PDF-1.4\nreport\n")
    case_state.write_publication_manifest(
        case_dir,
        case_dir / "case.json",
        [("report_pdf", report), ("zakluchenie_pdf", conclusion), ("list_pdf", decision)],
    )
    return case_dir


def _classify(service: CaseCommandService, case_dir: Path, classification: str):
    before = observe_case(case_dir)
    return service.classify(
        operator="operator",
        case_id=case_dir.name,
        classification=classification,
        expected_state_token=before.state_token,
    )


def _approve(service: CaseCommandService, case_dir: Path):
    before = observe_case(case_dir)
    return service.approve(
        operator="operator",
        case_id=case_dir.name,
        expected_state_token=before.state_token,
        expected_revision=before.revision or "",
        expected_artifact_sha256=before.artifact_sha256 or "",
    )


def test_dashboard_media_routes_reject_case_and_artifact_symlinks(dashboard_env):
    cases = dashboard_env["cases"]
    client = dashboard_env["client"]
    case_dir = _published_case(cases, "contained_case")
    photos = case_dir / "photos"
    photos.mkdir()
    normal_photo = photos / "normal.jpg"
    Image.new("RGB", (12, 8), color="green").save(normal_photo, "JPEG")
    (case_dir / "voice.mp3").write_bytes(b"audio")
    outside = dashboard_env["state"] / "outside.jpg"
    outside.write_bytes(normal_photo.read_bytes())
    (photos / "escape.jpg").symlink_to(outside)
    outside_case = dashboard_env["state"] / "outside_case"
    outside_case.mkdir()
    (cases / "linked_case").symlink_to(outside_case, target_is_directory=True)

    assert _login(client).status_code == 303
    assert client.get("/cases/contained_case/photo/normal.jpg").status_code == 200
    assert client.get("/cases/contained_case/audio/1").status_code == 200
    assert client.get("/cases/contained_case/photo/escape.jpg").status_code == 404
    assert client.get("/cases/linked_case").status_code == 404

    publication = case_state.load_publication(case_dir)
    row = next(
        item for item in publication["artifacts"]
        if item["role"] == "zakluchenie_pdf"
    )
    artifact = case_dir / row["filename"]
    same_bytes_outside = dashboard_env["state"] / "published-copy.pdf"
    same_bytes_outside.write_bytes(artifact.read_bytes())
    artifact.unlink()
    artifact.symlink_to(same_bytes_outside)
    response = client.get(
        f"/cases/contained_case/artifact/{row['filename']}",
        params={"revision": publication["revision"]},
    )
    assert response.status_code == 404
    artifact.unlink()
    deleted = client.get(
        f"/cases/contained_case/artifact/{row['filename']}",
        params={"revision": publication["revision"]},
    )
    assert deleted.status_code in {404, 409}


def test_authentication_wrong_password_rate_limit_and_secure_cookie(dashboard_env):
    client = dashboard_env["client"]
    response = client.get("/cases", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"

    for attempt in range(5):
        wrong = _login(client, password="wrong password")
        assert wrong.status_code == (429 if attempt == 4 else 401)
        assert PASSWORD not in wrong.text

    source = "testclient\0operator"
    dashboard_env["app"].state.auth.limiter._locked_until[source] = 0
    success = _login(client)
    assert success.status_code == 303
    cookie = success.headers["set-cookie"]
    assert "HttpOnly" in cookie
    assert "SameSite=strict" in cookie
    assert "operator" not in cookie


def test_browser_favicon_request_does_not_rotate_login_csrf(dashboard_env):
    client = dashboard_env["client"]
    page = client.get("/login")
    token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
    assert client.get("/favicon.ico").status_code == 204
    response = client.post(
        "/login",
        data={"csrf_token": token, "username": "operator", "password": PASSWORD},
        follow_redirects=False,
    )
    assert response.status_code == 303


def test_secure_cookie_flag_is_available_for_tls(tmp_path, monkeypatch):
    cases = tmp_path / "cases"
    cases.mkdir()
    monkeypatch.setattr(dashboard_config, "CASES_DIR", cases)
    monkeypatch.setattr(dashboard_config, "DRAFTS_DIR", cases / "_draft")
    monkeypatch.setattr(dashboard_config, "AUDIT_LOG_PATH", tmp_path / "audit.jsonl")
    password_hash = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1).hash(PASSWORD)
    settings = AuthSettings("operator", password_hash, cookie_secure=True)
    client = TestClient(create_app(settings), base_url="https://testserver")
    response = _login(client)
    assert response.status_code == 303
    assert "Secure" in response.headers["set-cookie"]


def test_session_expiry_logout_and_csrf(dashboard_env):
    client = dashboard_env["client"]
    assert _login(client).status_code == 303
    assert client.get("/").status_code == 200

    rejected = client.post("/logout", data={"csrf_token": "wrong"})
    assert rejected.status_code == 403
    assert client.get("/").status_code == 200

    token = _csrf(client)
    logout = client.post("/logout", data={"csrf_token": token}, follow_redirects=False)
    assert logout.status_code == 303
    assert client.get("/", follow_redirects=False).status_code == 303

    assert _login(client).status_code == 303
    dashboard_env["clock"].value += 61
    assert client.get("/", follow_redirects=False).status_code == 303


def test_get_cannot_mutate_and_path_traversal_is_rejected(dashboard_env):
    case_dir = _published_case(dashboard_env["cases"])
    assert _login(dashboard_env["client"]).status_code == 303
    before = sha256_file(case_dir / "publication.json")
    assert dashboard_env["client"].get(f"/cases/{case_dir.name}/approve").status_code == 405
    assert sha256_file(case_dir / "publication.json") == before
    assert not (case_dir / "APPROVED").exists()
    for value in ("..", ".", "../etc", "_draft"):
        with pytest.raises(Exception):
            _safe_case_dir(value)
    for value in ("..", ".", "../../etc/passwd"):
        with pytest.raises(Exception):
            _safe_filename(value)


def test_case_list_detail_media_missing_and_present_stages(dashboard_env):
    cases = dashboard_env["cases"]
    empty = cases / "intake_only"
    empty.mkdir()
    atomic_write_text(empty / "intake.md", "комментарий: тест\n")
    published = _published_case(cases, "published")
    photos = published / "photos"
    photos.mkdir()
    Image.new("RGB", (24, 24), "green").save(photos / "frame.jpg", "JPEG")
    atomic_write_bytes(published / "voice.mp3", b"synthetic audio")
    atomic_write_text(published / "voice.txt", "Синтетическая расшифровка.")
    atomic_write_json(
        published / "extraction.json",
        json.loads((REPO / "fixtures/extraction_kukuruza_zerno.json").read_text()),
    )
    atomic_write_json(
        published / "reasoning.json",
        json.loads((REPO / "fixtures/reasoning_kukuruza_zerno.json").read_text()),
    )
    drafts = cases / "_draft" / "42"
    drafts.mkdir(parents=True)
    atomic_write_json(drafts / "meta.json", {"name": "Test", "photos": 0, "voice": 0, "texts": 1})

    client = dashboard_env["client"]
    _login(client)
    listing = client.get("/cases?q=published")
    assert listing.status_code == 200
    assert "published" in listing.text
    detail = client.get("/cases/published")
    assert detail.status_code == 200
    assert "Синтетическая расшифровка" in detail.text
    assert "Server B status: NOT_CONFIGURED" not in detail.text
    assert client.get("/cases/published/photo/frame.jpg").status_code == 200
    assert client.get("/cases/published/audio/1").status_code == 200
    assert client.get("/cases/intake_only").status_code == 200


def test_artifact_access_requires_auth_and_exact_revision(dashboard_env):
    case_dir = _published_case(dashboard_env["cases"])
    publication = case_state.load_publication(case_dir)
    filename = publication["artifacts"][0]["filename"]
    url = f"/cases/{case_dir.name}/artifact/{filename}?revision={publication['revision']}"
    assert dashboard_env["client"].get(url, follow_redirects=False).status_code == 303
    _login(dashboard_env["client"])
    assert dashboard_env["client"].get(url).status_code == 200
    assert dashboard_env["client"].get(
        f"/cases/{case_dir.name}/artifact/{filename}?revision=stale"
    ).status_code == 409
    assert dashboard_env["client"].get(
        f"/cases/{case_dir.name}/artifact/secret.env?revision={publication['revision']}"
    ).status_code == 404


def test_stale_and_double_submit_approval_are_server_side_safe(dashboard_env):
    case_dir = _published_case(dashboard_env["cases"])
    _classify(dashboard_env["app"].state.commands, case_dir, "client")
    client = dashboard_env["client"]
    _login(client)
    observation = observe_case(case_dir)
    csrf = _csrf(client)
    form = {
        "csrf_token": csrf,
        "confirm": "approve",
        "expected_state_token": observation.state_token,
        "expected_revision": observation.revision,
        "expected_artifact_sha256": observation.artifact_sha256,
    }
    first = client.post(f"/cases/{case_dir.name}/approve", data=form, follow_redirects=False)
    assert first.status_code == 303
    marker_hash = sha256_file(case_dir / "APPROVED")
    second = client.post(f"/cases/{case_dir.name}/approve", data=form, follow_redirects=False)
    assert second.status_code == 409
    assert sha256_file(case_dir / "APPROVED") == marker_hash

    other = _published_case(dashboard_env["cases"], "stale")
    _classify(dashboard_env["app"].state.commands, other, "client")
    stale = observe_case(other)
    atomic_write_text(other / "intake.md", "max_user_id: 4242\nизменено: да\n")
    response = client.post(
        f"/cases/{other.name}/approve",
        data={
            "csrf_token": csrf,
            "confirm": "approve",
            "expected_state_token": stale.state_token,
            "expected_revision": stale.revision,
            "expected_artifact_sha256": stale.artifact_sha256,
        },
    )
    assert response.status_code == 409
    assert not (other / "APPROVED").exists()


def test_send_requires_client_classification_and_double_submit_is_safe(dashboard_env):
    case_dir = _published_case(dashboard_env["cases"])
    service = dashboard_env["app"].state.commands
    _classify(service, case_dir, "test")
    with pytest.raises(CommandError, match="CLIENT"):
        _approve(service, case_dir)
    client = dashboard_env["client"]
    _login(client)
    before = observe_case(case_dir)
    csrf = _csrf(client)
    form = {
        "csrf_token": csrf,
        "confirm": "send",
        "expected_state_token": before.state_token,
        "expected_revision": before.revision,
        "expected_artifact_sha256": before.artifact_sha256,
    }
    blocked = client.post(f"/cases/{case_dir.name}/send", data=form)
    assert blocked.status_code == 422
    assert not (case_dir / "SEND_REQUESTED").exists()

    client_case = _published_case(dashboard_env["cases"], "client_case")
    _classify(service, client_case, "client")
    _approve(service, client_case)
    ready = observe_case(client_case)
    form.update({
        "expected_state_token": ready.state_token,
        "expected_revision": ready.revision,
        "expected_artifact_sha256": ready.artifact_sha256,
    })
    first = client.post(f"/cases/{client_case.name}/send", data=form, follow_redirects=False)
    assert first.status_code == 303
    request_hash = sha256_file(client_case / "SEND_REQUESTED")
    second = client.post(f"/cases/{client_case.name}/send", data=form)
    assert second.status_code == 409
    assert sha256_file(client_case / "SEND_REQUESTED") == request_hash


def test_dashboard_test_owner_flow_uses_one_exact_confirm_and_send_action(dashboard_env):
    case_dir = _published_case(dashboard_env["cases"], "owner_test")
    service = dashboard_env["app"].state.commands
    _classify(service, case_dir, "test")
    client = dashboard_env["client"]
    _login(client)

    page = client.get(f"/cases/{case_dir.name}")
    observation = observe_case(case_dir)
    assert "Подтвердить и отправить" in page.text
    assert f"/cases/{case_dir.name}/approve-and-send-test" in page.text
    assert observation.revision in page.text
    assert observation.artifact_sha256 in page.text
    assert "MAX owner chat ···4242" in page.text
    assert not (case_dir / "APPROVED").exists()

    csrf = _csrf(client)
    sent_request = client.post(
        f"/cases/{case_dir.name}/approve-and-send-test",
        data={
            "csrf_token": csrf,
            "confirm": "approve_and_send_test_owner",
            "expected_state_token": observation.state_token,
            "expected_revision": observation.revision,
            "expected_artifact_sha256": observation.artifact_sha256,
        },
        follow_redirects=False,
    )
    assert sent_request.status_code == 303
    request_hash = sha256_file(case_dir / "SEND_REQUESTED")
    duplicate = client.post(
        f"/cases/{case_dir.name}/approve-and-send-test",
        data={
            "csrf_token": csrf,
            "confirm": "approve_and_send_test_owner",
            "expected_state_token": observation.state_token,
            "expected_revision": observation.revision,
            "expected_artifact_sha256": observation.artifact_sha256,
        },
    )
    assert duplicate.status_code == 409
    assert sha256_file(case_dir / "SEND_REQUESTED") == request_hash
    request = case_state.load_workflow_marker(
        case_dir / "SEND_REQUESTED", "send_requested"
    )
    assert request["delivery_policy"] == case_state.TEST_OWNER_ONLY_POLICY
    assert request["destination_reference"] == "max_user_id:4242"
    approval = case_state.load_workflow_marker(case_dir / "APPROVED", "approved")
    assert request["approval_id"] == approval["approval_id"]


def test_requested_delivery_uses_existing_mock_boundary_exactly_once(dashboard_env, monkeypatch):
    case_dir = _published_case(dashboard_env["cases"])
    service = dashboard_env["app"].state.commands
    _classify(service, case_dir, "client")
    _approve(service, case_dir)
    ready = observe_case(case_dir)
    service.request_send(
        operator="operator",
        case_id=case_dir.name,
        expected_state_token=ready.state_token,
        expected_revision=ready.revision or "",
        expected_artifact_sha256=ready.artifact_sha256 or "",
    )
    monkeypatch.setattr(intake, "CASES_DIR", dashboard_env["cases"])
    monkeypatch.setattr(intake.backup_cases, "run_once", lambda: None)

    class FakeAPI:
        def __init__(self):
            self.files = 0

        async def upload_file(self, path):
            return "upload-token"

        async def send_file(self, user_id, token, text=""):
            self.files += 1
            return {"message": {"body": {"mid": "mock-mid"}}}

        async def send_text(self, user_id, text, buttons=None):
            return None

    api = FakeAPI()
    asyncio.run(intake._deliver_once(api, lambda kind, payload: None))
    asyncio.run(intake._deliver_once(api, lambda kind, payload: None))
    assert api.files == 1
    sent = case_state.load_workflow_marker(case_dir / "SENT", "sent")
    assert sent["case_revision"] == ready.revision
    assert sent["artifact_sha256"] == ready.artifact_sha256


def test_corrupt_case_isolated_and_stuck_has_no_retry(dashboard_env):
    good = _published_case(dashboard_env["cases"], "good")
    corrupt = _published_case(dashboard_env["cases"], "corrupt")
    atomic_write_text(corrupt / "outcome.json", "{")
    service = dashboard_env["app"].state.commands
    _classify(service, good, "client")
    _approve(service, good)
    approval = case_state.load_workflow_marker(good / "APPROVED", "approved")
    case_state.write_stuck(
        good,
        "ambiguous synthetic delivery",
        binding=approval,
        category="delivery_ambiguous",
    )
    client = dashboard_env["client"]
    _login(client)
    listing = client.get("/cases")
    assert listing.status_code == 200
    assert "CORRUPT" in listing.text
    detail = client.get("/cases/good")
    assert detail.status_code == 200
    assert "автоповтор запрещён" in detail.text
    assert ">Retry<" not in detail.text


def test_ambiguous_delivery_ui_only_allows_audited_mark_delivered(
    dashboard_env, monkeypatch
):
    case_dir = _published_case(dashboard_env["cases"], "ambiguous")
    service = dashboard_env["app"].state.commands
    _classify(service, case_dir, "client")
    _approve(service, case_dir)
    ready = observe_case(case_dir)
    service.request_send(
        operator="operator",
        case_id=case_dir.name,
        expected_state_token=ready.state_token,
        expected_revision=ready.revision or "",
        expected_artifact_sha256=ready.artifact_sha256 or "",
    )
    monkeypatch.setattr(intake, "CASES_DIR", dashboard_env["cases"])
    intake._last_attempt.clear()

    class AmbiguousAPI:
        async def upload_file(self, path):
            return "token"

        async def send_file(self, user_id, token, text=""):
            raise httpx.ReadTimeout(
                "accepted", request=httpx.Request("POST", "https://max.invalid")
            )

        async def send_text(self, user_id, text, buttons=None):
            return None

    asyncio.run(intake._deliver_once(AmbiguousAPI(), lambda kind, payload: None))
    sending = case_state.load_workflow_marker(case_dir / "SENDING", "sending")
    before = observe_case(case_dir)
    unauthenticated = dashboard_env["client"].post(
        f"/cases/{case_dir.name}/mark-delivered", data={}, follow_redirects=False
    )
    assert unauthenticated.status_code == 303
    _login(dashboard_env["client"])
    assert dashboard_env["client"].post(
        f"/cases/{case_dir.name}/mark-delivered",
        data={"csrf_token": "wrong", "confirm": "mark_delivered"},
    ).status_code == 403
    detail = dashboard_env["client"].get(f"/cases/{case_dir.name}")
    assert "MARK_DELIVERED" in detail.text
    assert "Resend" not in detail.text
    form = {
        "csrf_token": _csrf(dashboard_env["client"]),
        "confirm": "mark_delivered",
        "expected_state_token": before.state_token,
        "expected_revision": sending["case_revision"],
        "expected_artifact_sha256": sending["artifact_sha256"],
        "expected_attempt_id": sending["attempt_id"],
        "reason": "получатель подтвердил получение",
    }
    first = dashboard_env["client"].post(
        f"/cases/{case_dir.name}/mark-delivered",
        data=form,
        follow_redirects=False,
    )
    assert first.status_code == 303
    second = dashboard_env["client"].post(
        f"/cases/{case_dir.name}/mark-delivered", data=form
    )
    assert second.status_code == 409
    assert (case_dir / "SENT").is_file()


def test_ingress_scanner_system_and_audit_are_safe(dashboard_env):
    store = webhook_ingress.IngressStore(dashboard_config.INGRESS_DB_PATH)
    store.initialize()
    event = webhook_ingress.normalize_event({
        "update_type": "bot_started",
        "timestamp": 1,
        "user_id": 10,
        "chat_id": 20,
        "secret": "must-not-render",
    })
    accepted = store.accept(event)
    claimed = store.claim_next()
    assert claimed
    store.mark_processed(claimed.event_key)
    client = dashboard_env["client"]
    _login(client)
    inbox = client.get("/inbox")
    assert inbox.status_code == 200
    assert "bot_started" in inbox.text
    assert "must-not-render" not in inbox.text
    system = client.get("/system")
    assert system.status_code == 200
    assert "LOCAL ONLY / NOT DISASTER SAFE" in system.text
    csrf = _csrf(client)
    scan = client.post(
        "/system/scan",
        data={"csrf_token": csrf, "confirm": "scan"},
        follow_redirects=False,
    )
    assert scan.status_code == 303
    audit = client.get("/audit")
    assert audit.status_code == 200
    assert "run_integrity_scan" in audit.text

    audit_text = dashboard_config.AUDIT_LOG_PATH.read_text(encoding="utf-8")
    assert PASSWORD not in audit_text
    assert "must-not-render" not in audit_text
    rows = [json.loads(line) for line in audit_text.splitlines()]
    assert all(row.get("action_id") and row.get("entry_hash") for row in rows)


def test_verified_offhost_backup_is_visible_and_staleness_fails_safe(dashboard_env):
    now = datetime.now(timezone.utc)
    status_path = dashboard_config.OFFHOST_BACKUP_STATUS_PATH
    status = {
        "schema": "agro.offhost-backup-status/v1.0",
        "last_attempt_at": now.isoformat(),
        "last_attempt_result": "success",
        "last_error_code": None,
        "last_verified": {
            "backup_id": "agropipe_20260907T070000Z_12345678",
            "created_at": (now - timedelta(hours=1)).isoformat(),
            "verified_at": now.isoformat(),
            "destination_class": "operator_mac_off_host",
            "encrypted_size": 1234,
        },
    }
    atomic_write_json(status_path, status)
    current = dashboard_health.offhost_backup_status(now=now)
    assert current.safe is True
    assert current.state == "verified"

    client = dashboard_env["client"]
    _login(client)
    assert "OFF-HOST VERIFIED" in client.get("/system").text

    stale = dashboard_health.offhost_backup_status(
        now=now + timedelta(hours=27)
    )
    assert stale.safe is False
    assert stale.state == "stale"


def _failed_ingress_event(store: webhook_ingress.IngressStore):
    event = webhook_ingress.normalize_event({
        "update_type": "bot_started",
        "timestamp": 2,
        "user_id": 11,
        "chat_id": 22,
    })
    store.accept(event)
    claimed = store.claim_next()
    assert claimed is not None
    store.mark_mutation_started(claimed.event_key)
    store.mark_failed_terminal(claimed.event_key, "synthetic_transient_failure")
    return event


def test_ingress_requeue_requires_auth_csrf_and_writes_audit(dashboard_env):
    store = webhook_ingress.IngressStore(dashboard_config.INGRESS_DB_PATH)
    store.initialize()
    event = _failed_ingress_event(store)
    snapshot = dashboard_env["app"].state.ingress.snapshot()
    view = next(row for row in snapshot["events"] if row.opaque_id.startswith("evt_"))
    form = {
        "csrf_token": "missing",
        "confirm": "requeue",
        "opaque_id": view.opaque_id,
        "event_key_token": view.event_key_token,
        "expected_state_token": view.expected_state_token,
    }

    unauthenticated = dashboard_env["client"].post(
        "/inbox/requeue", data=form, follow_redirects=False
    )
    assert unauthenticated.status_code == 303
    assert store.event_state(event.event_key)["state"] == "failed_terminal"

    _login(dashboard_env["client"])
    rejected = dashboard_env["client"].post("/inbox/requeue", data=form)
    assert rejected.status_code == 403
    assert store.event_state(event.event_key)["state"] == "failed_terminal"

    form["csrf_token"] = _csrf(dashboard_env["client"])
    accepted = dashboard_env["client"].post(
        "/inbox/requeue", data=form, follow_redirects=False
    )
    assert accepted.status_code == 303
    state = store.event_state(event.event_key)
    assert state["state"] == "accepted"
    assert state["requeue_count"] == 1
    assert state["last_requeued_by"] == "operator"
    assert state["last_requeue_action_id"].startswith("action_")

    repeated = dashboard_env["client"].post("/inbox/requeue", data=form)
    assert repeated.status_code == 409
    assert store.event_state(event.event_key)["requeue_count"] == 1
    rows = [
        json.loads(line)
        for line in dashboard_config.AUDIT_LOG_PATH.read_text(encoding="utf-8").splitlines()
    ]
    action_rows = [row for row in rows if row["action"] == "requeue_failed_ingress"]
    assert [row["result"] for row in action_rows[:2]] == ["started", "completed"]
    assert action_rows[0]["target_id"] == view.opaque_id


def test_audit_start_failure_blocks_mutation(dashboard_env):
    case_dir = _published_case(dashboard_env["cases"], "audit_start_failure")
    client = dashboard_env["client"]
    _login(client)
    before = observe_case(case_dir)

    def fail_start(name, path):
        if name == "before_log_append":
            raise OSError("synthetic audit start failure")

    dashboard_env["app"].state.audit._fault_hook = fail_start
    response = client.post(
        f"/cases/{case_dir.name}/classify",
        data={
            "csrf_token": _csrf(client),
            "confirm": "classify",
            "classification": "test",
            "expected_state_token": before.state_token,
        },
    )
    assert response.status_code == 503
    assert not (case_dir / case_state.OPERATOR_METADATA_FILENAME).exists()


def test_state_change_with_audit_completion_failure_is_not_generic_failure(
    dashboard_env,
):
    case_dir = _published_case(dashboard_env["cases"], "audit_completion_failure")
    client = dashboard_env["client"]
    _login(client)
    before = observe_case(case_dir)
    calls = 0

    def fail_completion(name, path):
        nonlocal calls
        if name == "before_log_append":
            calls += 1
            if calls == 2:
                raise OSError("synthetic audit completion failure")

    audit = dashboard_env["app"].state.audit
    audit._fault_hook = fail_completion
    form = {
        "csrf_token": _csrf(client),
        "confirm": "classify",
        "classification": "client",
        "expected_state_token": before.state_token,
    }
    response = client.post(f"/cases/{case_dir.name}/classify", data=form)
    assert response.status_code == 200
    assert "STATE_CHANGED_AUDIT_COMPLETION_FAILED" in response.text
    assert "Не повторяйте действие" in response.text
    metadata = case_state.load_operator_metadata(
        case_dir / case_state.OPERATOR_METADATA_FILENAME
    )
    assert metadata["classification"] == "client"
    audit._fault_hook = None
    marker_hash = sha256_file(case_dir / case_state.OPERATOR_METADATA_FILENAME)
    stale_retry = client.post(f"/cases/{case_dir.name}/classify", data=form)
    assert stale_retry.status_code == 409
    assert sha256_file(case_dir / case_state.OPERATOR_METADATA_FILENAME) == marker_hash

    rows, error = audit.recent()
    assert error is None
    assert any(
        row["action"] == "classify_case"
        and row["result"] == "started"
        and row["action_id"] == metadata["operation_action_id"]
        for row in rows
    )


def test_failed_mutation_has_failed_before_mutation_audit(dashboard_env):
    case_dir = _published_case(dashboard_env["cases"], "audit_failed_mutation")
    service = dashboard_env["app"].state.commands
    before = observe_case(case_dir)
    with pytest.raises(Exception):
        service.request_send(
            operator="operator",
            case_id=case_dir.name,
            expected_state_token=before.state_token,
            expected_revision=before.revision or "",
            expected_artifact_sha256=before.artifact_sha256 or "",
        )
    rows, error = dashboard_env["app"].state.audit.recent()
    assert error is None
    assert any(
        row["action"] == "request_exact_delivery"
        and row["result"] == "failed_before_mutation"
        for row in rows
    )


def test_corrupt_audit_chain_blocks_dashboard_mutation_but_diagnostics_render(
    dashboard_env,
):
    case_dir = _published_case(dashboard_env["cases"], "audit_corruption_block")
    client = dashboard_env["client"]
    _login(client)
    audit_path = dashboard_config.AUDIT_LOG_PATH
    audit_path.write_text(
        audit_path.read_text(encoding="utf-8").replace("operator", "operat0r", 1),
        encoding="utf-8",
    )
    before = observe_case(case_dir)
    response = client.post(
        f"/cases/{case_dir.name}/classify",
        data={
            "csrf_token": _csrf(client),
            "confirm": "classify",
            "classification": "test",
            "expected_state_token": before.state_token,
        },
    )
    assert response.status_code == 503
    assert not (case_dir / case_state.OPERATOR_METADATA_FILENAME).exists()
    diagnostics = client.get("/audit")
    assert diagnostics.status_code == 200
    assert "Audit integrity failure" in diagnostics.text


def test_live_refresh_is_read_only_authenticated_and_does_not_repeat_post(dashboard_env):
    case_dir = _published_case(dashboard_env["cases"], "live_refresh")
    client = dashboard_env["client"]
    assert client.get("/cases", follow_redirects=False).status_code == 303
    _login(client)
    before = observe_case(case_dir)
    listing = client.get("/cases")
    assert listing.status_code == 200
    assert 'http-equiv="refresh" content="7"' in listing.text
    assert observe_case(case_dir).state_token == before.state_token
    overview = client.get("/")
    assert 'http-equiv="refresh" content="7"' in overview.text
    assert observe_case(case_dir).state_token == before.state_token
    assert 'http-equiv="refresh"' not in client.get(f"/cases/{case_dir.name}").text
    dashboard_env["clock"].value += 61
    assert client.get("/cases", follow_redirects=False).status_code == 303


def test_technical_status_has_no_mutation_route(dashboard_env):
    case_dir = _published_case(dashboard_env["cases"], "no_status_edit")
    client = dashboard_env["client"]
    _login(client)
    before = observe_case(case_dir)
    response = client.post(
        f"/cases/{case_dir.name}/status",
        data={"csrf_token": _csrf(client), "status": "SENT"},
    )
    assert response.status_code == 404
    assert observe_case(case_dir).state_token == before.state_token


def test_unresolved_audit_action_is_promoted_to_needs_attention(dashboard_env):
    case_dir = _published_case(dashboard_env["cases"], "audit_attention")
    dashboard_env["app"].state.audit.start(
        operator="operator",
        action="synthetic_interrupted_action",
        case_id=case_dir.name,
    )
    client = dashboard_env["client"]
    _login(client)
    listing = client.get("/cases?view=attention")
    assert listing.status_code == 200
    assert case_dir.name in listing.text
    assert "unresolved_audit_action" in listing.text
    detail = client.get(f"/cases/{case_dir.name}")
    assert detail.status_code == 200
    assert "AUDIT REQUIRED" in detail.text
