from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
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
from dashboard.services import CaseCommandService, observe_case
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
    atomic_write_bytes(decision, b"%PDF-1.4\nlist\n")
    case_state.write_publication_manifest(
        case_dir,
        case_dir / "case.json",
        [("zakluchenie_pdf", conclusion), ("list_pdf", decision)],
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
    assert "LLM execution unavailable" in detail.text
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
    approval = case_state.write_approval(good)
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
