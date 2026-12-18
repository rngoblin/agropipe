from __future__ import annotations

import asyncio
import io
import json
import os
import sqlite3
import stat
import subprocess
import sys
import textwrap
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image


os.environ.setdefault("MAX_BOT_TOKEN", "webhook-test-token")
os.environ.setdefault("MAX_WEBHOOK_SECRET", "webhook-test-secret")

import bot  # noqa: E402
import intake  # noqa: E402
import webhook_ingress  # noqa: E402


SECRET = "webhook-test-secret"


def _message(
    mid: str,
    *,
    text: str | None = None,
    attachments: list[dict] | None = None,
    user_id: int = 910000001,
    timestamp: int = 1800000000000,
) -> dict:
    return {
        "update_type": "message_created",
        "timestamp": timestamp,
        "message": {
            "sender": {"user_id": user_id, "name": "Synthetic"},
            "recipient": {"chat_id": user_id},
            "timestamp": timestamp,
            "body": {
                "mid": mid,
                "text": text,
                "attachments": attachments or [],
            },
        },
    }


def _callback(callback_id: str = "callback-1") -> dict:
    return {
        "update_type": "message_callback",
        "timestamp": 1800000000100,
        "callback": {
            "callback_id": callback_id,
            "timestamp": 1800000000100,
            "payload": "unknown_action",
            "user": {"user_id": 910000002},
        },
    }


def _bot_started() -> dict:
    return {
        "update_type": "bot_started",
        "timestamp": 1800000000200,
        "user_id": 910000003,
        "chat_id": 910000003,
        "user": {"user_id": 910000003},
    }


def _store(tmp_path: Path, *, busy_timeout_ms: int = 2500) -> webhook_ingress.IngressStore:
    store = webhook_ingress.IngressStore(
        tmp_path / "state" / "ingress.sqlite3",
        busy_timeout_ms=busy_timeout_ms,
    )
    store.initialize()
    return store


class _Wakeup:
    def __init__(self):
        self.calls = 0

    def set(self):
        self.calls += 1


def _client(store) -> TestClient:
    bot.app.state.webhook_secret = SECRET
    bot.app.state.ingress_store = store
    bot.app.state.ingress_wakeup = _Wakeup()
    return TestClient(bot.app)


def _post(client: TestClient, body: dict, secret: str = SECRET):
    return client.post(
        "/webhook",
        headers={"X-Max-Bot-Api-Secret": secret},
        json=body,
    )


def test_qwen_only_webhook_never_starts_without_route_profile(tmp_path, monkeypatch):
    database = tmp_path / "ingress.sqlite3"
    monkeypatch.setenv("AGROPIPE_INGRESS_DB", str(database))
    monkeypatch.setenv("AGROSCAN_V7_REQUIRE_MAX_ROUTE", "1")
    monkeypatch.delenv("AGROSCAN_V7_MAX_ROUTE_PROFILE", raising=False)
    with pytest.raises(RuntimeError, match="qwen_only_route_profile_required"):
        with TestClient(bot.app):
            pytest.fail("webhook started without a verified route profile")
    assert not database.exists()


def test_bot_release_health_reports_process_loaded_code_identity(tmp_path):
    client = _client(_store(tmp_path))

    response = client.get("/health/release")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["release"] == bot.STARTUP_RELEASE_SHA
    assert set(payload["sources"]) == {
        "bot.py",
        "intake.py",
        "media_retention.py",
        "owner_workflow.py",
        "owner_workflow_state.py",
    }
    assert all(
        value.startswith("sha256:") and len(value) == 71
        for value in payload["sources"].values()
    )


class FakeAPI:
    def __init__(self, *, fail_download: bool = False, fail_download_at: int | None = None):
        self.fail_download = fail_download
        self.fail_download_at = fail_download_at
        self.downloads = 0
        self.sent = []
        self.answered = []

    async def download(self, url):
        self.downloads += 1
        if self.fail_download or self.downloads == self.fail_download_at:
            raise httpx.ConnectError("synthetic attachment failure")
        if "photo" in url:
            buffer = io.BytesIO()
            Image.new("RGB", (16, 16), color=(20, 80, 140)).save(buffer, "JPEG")
            return buffer.getvalue(), "image/jpeg"
        return b"synthetic voice", "audio/ogg"

    async def send_text(self, user_id, text, buttons=None):
        self.sent.append((user_id, text, bool(buttons)))
        return {"ok": True}

    async def answer_callback(self, callback_id, text):
        self.answered.append((callback_id, text))
        return {"ok": True}


def _prepare_business_sandbox(monkeypatch, tmp_path: Path) -> Path:
    cases = tmp_path / "cases"
    log = tmp_path / "webhook.log"
    monkeypatch.setattr(intake, "CASES_DIR", cases)
    monkeypatch.setattr(bot, "LOG", log)
    intake._user_locks.clear()
    return cases


def test_secret_validation_matches_documented_max_shape():
    assert webhook_ingress.validate_secret("Abcde_123-x") == "Abcde_123-x"
    for bad in (None, "", "four", "space is invalid", "x" * 257):
        with pytest.raises(ValueError):
            webhook_ingress.validate_secret(bad)


def test_missing_and_wrong_auth_write_nothing(tmp_path):
    store = _store(tmp_path)
    before = store.status()
    client = _client(store)
    try:
        missing = client.post("/webhook", json=_message("auth-1", text="secret text"))
        wrong = _post(client, _message("auth-1", text="secret text"), "wrong-secret")
    finally:
        client.close()
    assert missing.status_code == 401
    assert wrong.status_code == 401
    assert store.status() == before


def test_auth_is_checked_before_malformed_body_is_read(tmp_path):
    store = _store(tmp_path)
    client = _client(store)
    try:
        response = client.post(
            "/webhook",
            headers={"Content-Type": "application/json"},
            content=b"not json",
        )
    finally:
        client.close()
    assert response.status_code == 401
    assert store.status()["metrics"]["accepted"] == 0


def test_valid_authenticated_event_and_duplicate_ack_after_commit(tmp_path):
    store = _store(tmp_path)
    client = _client(store)
    body = _message("duplicate-1", text="one logical line")
    try:
        first = _post(client, body)
        duplicate = _post(client, body)
    finally:
        client.close()
    assert first.status_code == 200
    assert first.json()["status"] == "accepted"
    assert duplicate.status_code == 200
    assert duplicate.json()["status"] == "duplicate"
    status = store.status()
    assert status["states"]["accepted"] == 1
    assert status["metrics"]["duplicates"] == 1


def test_authenticated_acceptance_does_not_write_raw_request_log(tmp_path, monkeypatch):
    store = _store(tmp_path)
    log = tmp_path / "request.log"
    monkeypatch.setattr(bot, "LOG", log)
    client = _client(store)
    try:
        response = _post(client, _message("no-raw-log-1", text="private body"))
    finally:
        client.close()
    assert response.status_code == 200
    assert not log.exists()


def test_same_identity_with_different_payload_is_quarantined(tmp_path):
    store = _store(tmp_path)
    client = _client(store)
    try:
        first = _post(client, _message("conflict-1", text="original"))
        conflict = _post(client, _message("conflict-1", text="changed"))
    finally:
        client.close()
    assert first.status_code == 200
    assert conflict.status_code == 409
    assert conflict.json()["error"] == "event_identity_conflict"
    assert store.status()["metrics"]["conflicts"] == 1


@pytest.mark.parametrize(
    ("raw_body", "content_type", "expected"),
    [
        (b"{", "application/json", 400),
        (b"[]", "application/json", 422),
        (b"{}", "application/json", 422),
        (json.dumps({"update_type": "message_created", "timestamp": 1}).encode(),
         "application/json", 422),
        (json.dumps(_message("type-1")).encode(), "text/plain", 415),
    ],
)
def test_malformed_and_missing_fields_are_controlled_4xx(
    tmp_path, raw_body, content_type, expected
):
    store = _store(tmp_path)
    client = _client(store)
    try:
        response = client.post(
            "/webhook",
            headers={"X-Max-Bot-Api-Secret": SECRET, "Content-Type": content_type},
            content=raw_body,
        )
    finally:
        client.close()
    assert response.status_code == expected
    assert store.status()["metrics"]["accepted"] == 0


def test_payload_size_limit_is_controlled_413(tmp_path, monkeypatch):
    store = _store(tmp_path)
    client = _client(store)
    monkeypatch.setattr(bot, "MAX_WEBHOOK_BODY_BYTES", 64)
    try:
        response = _post(client, _message("large-1", text="x" * 100))
    finally:
        client.close()
    assert response.status_code == 413
    assert store.status()["metrics"]["accepted"] == 0


def test_selective_v7_profile_preserves_ordinary_max_webhook_responses(tmp_path, monkeypatch):
    from agroscan_v7.ingress_bridge import IngressBridge, MAXForwarder
    from agroscan_v7.store import Store

    legacy = _store(tmp_path)
    ledger = Store.create(tmp_path / "route.sqlite")
    secret = "offline-selective-router-test-secret"
    bridge = IngressBridge(
        ledger, secret=secret, pilot_user=None, bot_id="99999", enabled=True,
        v7_users=["910000009"],
    )
    monkeypatch.setattr(bot.app.state, "v7_max_forwarder",
                        MAXForwarder(bridge, "offline-pilot-target-secret"), raising=False)
    client = _client(legacy)
    monkeypatch.setattr(bot.app.state, "webhook_secret", secret)
    ordinary = _message("ordinary-large", text="x" * 100_001)
    try:
        for event in (ordinary, _callback(), _bot_started()):
            first = _post(client, event, secret=secret)
            duplicate = _post(client, event, secret=secret)
            assert (first.status_code, first.json()) == (200, {"ok": True, "status": "accepted"})
            assert (duplicate.status_code, duplicate.json()) == (200, {"ok": True, "status": "duplicate"})
    finally:
        client.close()
    with ledger.db() as db:
        assert db.execute("SELECT COUNT(*) FROM bridge_routes").fetchone()[0] == 0


def test_public_max_menu_is_independent_of_client_admission(tmp_path, monkeypatch):
    from agroscan_v7 import navigation, texts
    from agroscan_v7.ingress_bridge import MAXForwarder
    from agroscan_v7.pilot_hook import Pilot
    from agroscan_v7.store import Store, canonical
    import client_access

    _prepare_business_sandbox(monkeypatch, tmp_path)
    monkeypatch.setattr(client_access, "enabled", lambda: pytest.fail("welcome consulted client access"))
    bot_id = "900000001"
    directory = tmp_path / "edge"
    directory.mkdir(mode=0o700)
    ledger = Store.create(directory / "route.sqlite")
    private = {
        "secret": "offline-internal-max-secret-32-characters",
        "historical-v7-routes.json": canonical({"bot": bot_id, "routes": {}}),
        "route.json": canonical({
            "schema": "agro.v7.max-route/v1", "accept_new_v7": False, "dashboard_admission": True,
            "route_db": str(ledger.path), "bot": bot_id, "v7_users": [], "legacy_users": [],
            "internal_secret_file": str(directory / "secret"),
        }),
    }
    for name,value in private.items():
        path = directory / name
        path.write_text(value)
        path.chmod(0o600)
    key = "offline-webhook-secret-32-characters"
    pilot = Pilot(directory / "route.json", key, closed_pilot=True)
    monkeypatch.setattr(bot.app.state, "exclusive_test_route", pilot, raising=False)

    async def no_forward(*args, **kwargs):
        pytest.fail("welcome entered the diagnostic webhook")

    monkeypatch.setattr(MAXForwarder, "forward", no_forward)
    store = _store(tmp_path)
    client = _client(store)
    monkeypatch.setattr(bot.app.state, "webhook_secret", key)
    started = _bot_started()
    started.pop("user_id")
    started["user"]["is_bot"] = False
    message = _message("welcome-command", text="/start", user_id=started["user"]["user_id"])
    message["message"]["sender"]["is_bot"] = False
    message["message"]["recipient"].update(chat_type="dialog", user_id=int(bot_id))

    class MenuAPI:
        sent = []

        async def send_text(self, user_id, text, **options):
            self.sent.append((user_id, text, options))
            return {"message": {"recipient": {"user_id": int(user_id)},
                                "body": {"mid": "mid." + "a"*32}}}

    api = MenuAPI()
    try:
        for body in (started, message):
            assert _post(client, body, secret="wrong-secret").status_code == 401
            assert _post(client, body, secret=key).json()["status"] == "accepted"
            assert asyncio.run(bot.process_one_ingress_event(store, api, public_menu_bot=bot_id))
            assert _post(client, body, secret=key).json()["status"] == "duplicate"
            assert not asyncio.run(bot.process_one_ingress_event(store, api, public_menu_bot=bot_id))
        invalid = {**started, "user_id": started["user"]["user_id"]+1}
        assert _post(client, invalid, secret=key).status_code == 422
        # A paused V7 recipient still records a human interaction exactly once.
        pilot.target.bridge.v7_users.add(str(started["user"]["user_id"]))
        paused = _message("paused-activity", text="observation", user_id=started["user"]["user_id"])
        paused["message"]["sender"]["is_bot"] = False
        paused["message"]["recipient"].update(chat_type="dialog", user_id=int(bot_id))
        assert _post(client, paused, secret=key).status_code == 503
        assert _post(client, paused, secret=key).status_code == 503
    finally:
        client.close()
    assert api.sent == [(str(started["user"]["user_id"]), texts.TEXT["welcome"],
                         navigation.options(navigation.WELCOME, phone_onboarding=True))] * 2
    assert [row[0]["type"] for row in api.sent[0][2]["buttons"]] == ["message"] * 6 + ["request_contact"]
    with ledger.db() as db:
        assert db.execute("SELECT COUNT(*) FROM bridge_routes").fetchone()[0] == 0
        assert tuple(db.execute("SELECT COUNT(*),SUM(launch) FROM max_client_activity").fetchone()) == (3, 2)


def test_message_callback_and_bot_started_have_stable_identity(tmp_path):
    store = _store(tmp_path)
    for body in (_callback(), _bot_started()):
        normalized = webhook_ingress.normalize_event(body)
        assert webhook_ingress.normalize_event(body).event_key == normalized.event_key
        assert store.accept(normalized).outcome == "accepted"
        assert store.accept(normalized).outcome == "duplicate"

    changed = _bot_started()
    changed["user_locale"] = "ru"
    assert store.accept(webhook_ingress.normalize_event(changed)).outcome == "conflict"


@pytest.mark.parametrize(
    "storage_message",
    [
        "attempt to write a readonly database",
        "database or disk is full",
        "database is locked",
        "unable to open database file",
    ],
)
def test_storage_failures_are_retryable_503_without_acceptance(
    tmp_path, monkeypatch, storage_message
):
    store = _store(tmp_path)

    def fail_connect():
        raise sqlite3.OperationalError(storage_message)

    monkeypatch.setattr(store, "_connect", fail_connect)
    client = _client(store)
    try:
        response = _post(client, _message(f"storage-{hash(storage_message)}", text="x"))
    finally:
        client.close()
    assert response.status_code == 503
    assert response.headers["retry-after"] == "60"


def test_commit_failure_returns_503_and_rolls_back(tmp_path, monkeypatch):
    store = _store(tmp_path)

    def fail_commit(connection):
        raise sqlite3.OperationalError("synthetic commit failure")

    monkeypatch.setattr(store, "_commit", fail_commit)
    client = _client(store)
    try:
        response = _post(client, _message("commit-1", text="not accepted"))
    finally:
        client.close()
    assert response.status_code == 503
    assert webhook_ingress.IngressStore(store.path).status()["states"]["accepted"] == 0


def test_unexpected_precommit_exception_never_returns_success(tmp_path, monkeypatch):
    store = _store(tmp_path)
    monkeypatch.setattr(store, "accept", lambda event: (_ for _ in ()).throw(RuntimeError("boom")))
    client = _client(store)
    try:
        response = _post(client, _message("unexpected-1", text="not accepted"))
    finally:
        client.close()
    assert response.status_code == 503


def test_real_sqlite_lock_returns_503(tmp_path):
    store = _store(tmp_path, busy_timeout_ms=10)
    blocker = sqlite3.connect(store.path, isolation_level=None)
    blocker.execute("BEGIN EXCLUSIVE")
    client = _client(store)
    try:
        response = _post(client, _message("lock-1", text="not accepted"))
    finally:
        blocker.rollback()
        blocker.close()
        client.close()
    assert response.status_code == 503
    assert store.status()["states"]["accepted"] == 0


def test_real_sqlite_read_only_connection_returns_503(tmp_path):
    writable = _store(tmp_path)

    def read_only_connect(path, **kwargs):
        return sqlite3.connect(f"file:{path}?mode=ro", uri=True, **kwargs)

    read_only = webhook_ingress.IngressStore(
        writable.path,
        connection_factory=read_only_connect,
    )
    client = _client(read_only)
    try:
        response = _post(client, _message("readonly-1", text="not accepted"))
    finally:
        client.close()
    assert response.status_code == 503
    assert writable.status()["states"]["accepted"] == 0


def test_real_sqlite_full_fault_returns_503_without_partial_commit(tmp_path):
    writable = _store(tmp_path)
    page_count = sqlite3.connect(writable.path).execute("PRAGMA page_count").fetchone()[0]

    def size_limited_connect(path, **kwargs):
        connection = sqlite3.connect(path, **kwargs)
        connection.execute(f"PRAGMA max_page_count={page_count}")
        return connection

    full_store = webhook_ingress.IngressStore(
        writable.path,
        connection_factory=size_limited_connect,
    )
    client = _client(full_store)
    try:
        response = _post(client, _message("full-1", text="x" * 200000))
    finally:
        client.close()
    assert response.status_code == 503
    assert writable.status()["states"]["accepted"] == 0


@pytest.mark.parametrize(
    ("kind", "attachments", "expected_glob"),
    [
        ("text", [], "text.txt"),
        ("voice", [{"type": "audio", "payload": {"url": "https://invalid/voice"}}], "voice*.ogg"),
        ("photo", [{"type": "image", "payload": {"url": "https://invalid/photo"}}], "photos/*.jpg"),
    ],
)
def test_duplicate_text_voice_and_photo_are_processed_once(
    tmp_path, monkeypatch, kind, attachments, expected_glob
):
    cases = _prepare_business_sandbox(monkeypatch, tmp_path)
    store = _store(tmp_path)
    body = _message(
        f"once-{kind}",
        text="one line" if kind == "text" else None,
        attachments=attachments,
    )
    event = webhook_ingress.normalize_event(body)
    assert store.accept(event).outcome == "accepted"
    assert asyncio.run(bot.process_one_ingress_event(store, FakeAPI())) is True
    assert store.accept(event).outcome == "duplicate"

    restarted = webhook_ingress.IngressStore(store.path)
    restarted.initialize()
    assert restarted.recover_interrupted() == {"requeued": 0, "ambiguous": 0}
    assert restarted.accept(event).outcome == "duplicate"
    assert asyncio.run(bot.process_one_ingress_event(restarted, FakeAPI())) is False

    draft = cases / "_draft" / "910000001"
    assert len(list(draft.glob(expected_glob))) == 1
    state = restarted.event_state(event.event_key)
    assert state["state"] == "processed"
    assert state["attempt"] == 1


def test_duplicate_while_processing_has_one_execution(tmp_path, monkeypatch):
    cases = _prepare_business_sandbox(monkeypatch, tmp_path)
    store = _store(tmp_path)
    body = _message("inflight-1", text="single execution", user_id=910000010)
    event = webhook_ingress.normalize_event(body)
    store.accept(event)
    claimed = store.claim_next()
    assert claimed is not None
    assert store.accept(event).outcome == "duplicate"
    store.mark_mutation_started(event.event_key)
    asyncio.run(bot._dispatch_durable_event(claimed.payload, FakeAPI()))
    store.mark_processed(event.event_key)
    assert (cases / "_draft" / "910000010" / "text.txt").read_text().count(
        "single execution"
    ) == 1


def test_restart_before_mutation_requeues_and_processes_once(tmp_path, monkeypatch):
    cases = _prepare_business_sandbox(monkeypatch, tmp_path)
    store = _store(tmp_path)
    body = _message("restart-safe-1", text="recovered line", user_id=910000011)
    event = webhook_ingress.normalize_event(body)
    store.accept(event)
    assert store.claim_next() is not None

    restarted = webhook_ingress.IngressStore(store.path)
    restarted.initialize()
    assert restarted.recover_interrupted() == {"requeued": 1, "ambiguous": 0}
    assert asyncio.run(bot.process_one_ingress_event(restarted, FakeAPI())) is True
    assert (cases / "_draft" / "910000011" / "text.txt").read_text().count(
        "recovered line"
    ) == 1


def test_restart_after_mutation_is_terminal_ambiguous_without_duplicate(
    tmp_path, monkeypatch
):
    cases = _prepare_business_sandbox(monkeypatch, tmp_path)
    store = _store(tmp_path)
    body = _message("restart-ambiguous-1", text="do not repeat", user_id=910000012)
    event = webhook_ingress.normalize_event(body)
    store.accept(event)
    claimed = store.claim_next()
    store.mark_mutation_started(event.event_key)
    asyncio.run(bot._dispatch_durable_event(claimed.payload, FakeAPI()))

    restarted = webhook_ingress.IngressStore(store.path)
    restarted.initialize()
    assert restarted.recover_interrupted() == {"requeued": 0, "ambiguous": 1}
    assert restarted.accept(event).outcome == "duplicate"
    assert asyncio.run(bot.process_one_ingress_event(restarted, FakeAPI())) is False
    assert (cases / "_draft" / "910000012" / "text.txt").read_text().count(
        "do not repeat"
    ) == 1
    state = restarted.event_state(event.event_key)
    assert state["state"] == "failed_terminal"
    assert state["result_category"] == "ambiguous"


def test_real_sigkill_windows_preserve_ledger_contract(tmp_path):
    database = tmp_path / "sigkill" / "ingress.sqlite3"
    store = webhook_ingress.IngressStore(database)
    store.initialize()

    before_commit = textwrap.dedent(
        f"""
        import os, signal
        from pathlib import Path
        import webhook_ingress as w
        store = w.IngressStore(Path({str(database)!r}))
        event = w.normalize_event({repr(_message('kill-precommit', text='uncommitted'))})
        store._commit = lambda connection: os.kill(os.getpid(), signal.SIGKILL)
        store.accept(event)
        """
    )
    result = subprocess.run([sys.executable, "-c", before_commit], cwd=Path(__file__).parent.parent)
    assert result.returncode == -9
    assert store.status()["states"]["accepted"] == 0

    after_commit = textwrap.dedent(
        f"""
        import os, signal
        from pathlib import Path
        import webhook_ingress as w
        store = w.IngressStore(Path({str(database)!r}))
        event = w.normalize_event({repr(_message('kill-postcommit', text='durable'))})
        store.accept(event)
        os.kill(os.getpid(), signal.SIGKILL)
        """
    )
    result = subprocess.run([sys.executable, "-c", after_commit], cwd=Path(__file__).parent.parent)
    assert result.returncode == -9
    assert store.status()["states"]["accepted"] == 1
    committed = store.claim_next()
    store.mark_mutation_started(committed.event_key)
    store.mark_processed(committed.event_key)

    mutation_marker = tmp_path / "sigkill" / "mutation.marker"
    during_processing = textwrap.dedent(
        f"""
        import os, signal
        from pathlib import Path
        import webhook_ingress as w
        store = w.IngressStore(Path({str(database)!r}))
        event = w.normalize_event({repr(_message('kill-processing', text='ambiguous'))})
        store.accept(event)
        claimed = store.claim_next()
        store.mark_mutation_started(claimed.event_key)
        marker = Path({str(mutation_marker)!r})
        marker.write_text('one logical mutation', encoding='utf-8')
        with marker.open('rb') as stream:
            os.fsync(stream.fileno())
        os.kill(os.getpid(), signal.SIGKILL)
        """
    )
    result = subprocess.run(
        [sys.executable, "-c", during_processing], cwd=Path(__file__).parent.parent
    )
    assert result.returncode == -9
    recovered = store.recover_interrupted()
    assert recovered == {"requeued": 0, "ambiguous": 1}
    assert mutation_marker.read_text() == "one logical mutation"

    postcommit = webhook_ingress.normalize_event(_message("kill-postcommit", text="durable"))
    processing = webhook_ingress.normalize_event(_message("kill-processing", text="ambiguous"))
    assert store.event_state(postcommit.event_key)["state"] == "processed"
    assert store.event_state(processing.event_key)["state"] == "failed_terminal"


def test_attachment_download_failure_is_persisted_and_retried_without_partial_file(
    tmp_path, monkeypatch
):
    cases = _prepare_business_sandbox(monkeypatch, tmp_path)
    store = _store(tmp_path)
    body = _message(
        "attachment-retry-1",
        attachments=[
            {"type": "audio", "payload": {"url": "https://invalid/voice-one"}},
            {"type": "audio", "payload": {"url": "https://invalid/voice-two"}},
        ],
        user_id=910000013,
    )
    event = webhook_ingress.normalize_event(body)
    store.accept(event)
    assert asyncio.run(bot.process_one_ingress_event(store, FakeAPI(fail_download_at=2))) is True
    draft = cases / "_draft" / "910000013"
    assert not draft.exists()
    state = store.event_state(event.event_key)
    assert state["state"] == "failed_retryable"
    assert state["attempt"] == 1
    assert state["last_error_category"] == "attachment_download"

    connection = sqlite3.connect(store.path)
    connection.execute(
        "UPDATE ingress_events SET next_attempt_at = '2000-01-01T00:00:00+00:00' WHERE event_key = ?",
        (event.event_key,),
    )
    connection.commit()
    connection.close()
    assert asyncio.run(bot.process_one_ingress_event(store, FakeAPI())) is True
    assert len(list(draft.glob("voice*.ogg"))) == 2
    assert store.event_state(event.event_key)["state"] == "processed"


@pytest.mark.parametrize("attachment_type", ["file", "location", "sticker"])
def test_unsupported_meaningful_attachments_are_deduplicated(
    tmp_path, monkeypatch, attachment_type
):
    _prepare_business_sandbox(monkeypatch, tmp_path)
    store = _store(tmp_path)
    body = _message(
        f"unsupported-{attachment_type}",
        attachments=[{"type": attachment_type, "payload": {"url": "https://invalid/item"}}],
        user_id=910000020,
    )
    event = webhook_ingress.normalize_event(body)
    store.accept(event)
    api = FakeAPI()
    asyncio.run(bot.process_one_ingress_event(store, api))
    assert store.accept(event).outcome == "duplicate"
    assert asyncio.run(bot.process_one_ingress_event(store, api)) is False
    assert len(api.sent) == 1


def test_owner_command_and_bot_started_are_each_executed_once(tmp_path, monkeypatch):
    _prepare_business_sandbox(monkeypatch, tmp_path)
    monkeypatch.setattr(intake, "OWNER_USER_ID", "910000030")
    store = _store(tmp_path)
    api = FakeAPI()

    command = _message(
        "owner-command-1",
        text="повторить absent_case",
        user_id=910000030,
    )
    started = _bot_started()
    for body in (command, started):
        event = webhook_ingress.normalize_event(body)
        assert store.accept(event).outcome == "accepted"
        assert asyncio.run(bot.process_one_ingress_event(store, api)) is True
        assert store.accept(event).outcome == "duplicate"
        assert asyncio.run(bot.process_one_ingress_event(store, api)) is False

    assert len(api.sent) == 2


def test_status_and_retained_tombstone_do_not_expose_payload(tmp_path):
    store = _store(tmp_path)
    body = _message("private-mid", text="private payload")
    event = webhook_ingress.normalize_event(body)
    store.accept(event)
    claimed = store.claim_next()
    store.mark_mutation_started(claimed.event_key)
    store.mark_processed(claimed.event_key)

    connection = sqlite3.connect(store.path)
    connection.execute(
        "UPDATE ingress_events SET processed_at = '2000-01-01T00:00:00+00:00' WHERE event_key = ?",
        (event.event_key,),
    )
    connection.commit()
    connection.close()
    assert store.redact_processed_payloads(30) == 1
    rendered = json.dumps(store.status(), ensure_ascii=False)
    assert "private-mid" not in rendered
    assert "private payload" not in rendered
    assert store.accept(event).outcome == "duplicate"

    result = subprocess.run(
        [sys.executable, "webhook_status.py", str(store.path)],
        cwd=Path(__file__).parent.parent,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "private-mid" not in result.stdout
    assert "private payload" not in result.stdout
    assert '"failed_terminal": 0' in result.stdout


def test_store_permissions_and_durability_settings(tmp_path):
    store = _store(tmp_path)
    status = store.status()
    assert stat.S_IMODE(store.path.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    assert str(status["settings"]["journal_mode"]).lower() == "wal"
    assert status["settings"]["synchronous"] == 2
    assert status["settings"]["schema_version"] == "2"


def _terminal_event(store, body):
    event = webhook_ingress.normalize_event(body)
    store.accept(event)
    claimed = store.claim_next()
    assert claimed is not None
    store.mark_mutation_started(event.event_key)
    store.mark_failed_terminal(event.event_key, "synthetic_transient_failure")
    return event


def test_operator_requeue_preserves_identity_and_survives_restart(
    tmp_path, monkeypatch
):
    cases = _prepare_business_sandbox(monkeypatch, tmp_path)
    store = _store(tmp_path)
    event = _terminal_event(
        store,
        _message("operator-requeue", text="recovered once", user_id=910000030),
    )
    before = store.event_state(event.event_key)
    result = store.requeue_failed_terminal(
        event.event_key,
        expected_state_token=webhook_ingress.ingress_state_token(before),
        operator="operator",
        action_id="action_" + "1" * 32,
    )
    assert result.state == "accepted"
    assert result.retry_count == 1

    restarted = webhook_ingress.IngressStore(store.path)
    restarted.initialize()
    assert asyncio.run(bot.process_one_ingress_event(restarted, FakeAPI())) is True
    after = restarted.event_state(event.event_key)
    assert after["state"] == "processed"
    assert after["payload_hash"] == event.payload_hash
    assert after["last_error_category"] == "synthetic_transient_failure"
    assert after["requeue_count"] == 1
    assert (cases / "_draft" / "910000030" / "text.txt").read_text().count(
        "recovered once"
    ) == 1


def test_operator_requeue_rejects_stale_illegal_and_conflicting_events(tmp_path):
    store = _store(tmp_path)
    failed = _terminal_event(store, _message("requeue-guards", text="original"))
    state = store.event_state(failed.event_key)
    token = webhook_ingress.ingress_state_token(state)
    first = store.requeue_failed_terminal(
        failed.event_key,
        expected_state_token=token,
        operator="operator",
        action_id="action_" + "2" * 32,
    )
    assert first.retry_count == 1
    with pytest.raises(webhook_ingress.IngressRequeueError, match="stale_ingress_state"):
        store.requeue_failed_terminal(
            failed.event_key,
            expected_state_token=token,
            operator="operator",
            action_id="action_" + "3" * 32,
        )

    pending_state = store.event_state(failed.event_key)
    with pytest.raises(webhook_ingress.IngressRequeueError, match="illegal_ingress_state"):
        store.requeue_failed_terminal(
            failed.event_key,
            expected_state_token=webhook_ingress.ingress_state_token(pending_state),
            operator="operator",
            action_id="action_" + "4" * 32,
        )
    pending_claim = store.claim_next()
    assert pending_claim is not None and pending_claim.event_key == failed.event_key
    store.mark_mutation_started(pending_claim.event_key)
    store.mark_processed(pending_claim.event_key)

    processed = webhook_ingress.normalize_event(_bot_started())
    store.accept(processed)
    claimed = store.claim_next()
    assert claimed is not None
    store.mark_mutation_started(claimed.event_key)
    store.mark_processed(claimed.event_key)
    processed_state = store.event_state(processed.event_key)
    with pytest.raises(webhook_ingress.IngressRequeueError, match="illegal_ingress_state"):
        store.requeue_failed_terminal(
            processed.event_key,
            expected_state_token=webhook_ingress.ingress_state_token(processed_state),
            operator="operator",
            action_id="action_" + "5" * 32,
        )

    running = webhook_ingress.normalize_event(
        _message("requeue-running", text="still running", user_id=910000032)
    )
    store.accept(running)
    running_claim = store.claim_next()
    assert running_claim is not None and running_claim.event_key == running.event_key
    running_state = store.event_state(running.event_key)
    with pytest.raises(webhook_ingress.IngressRequeueError, match="illegal_ingress_state"):
        store.requeue_failed_terminal(
            running.event_key,
            expected_state_token=webhook_ingress.ingress_state_token(running_state),
            operator="operator",
            action_id="action_" + "0" * 32,
        )
    store.mark_failed_terminal(running.event_key, "cleanup_after_guard_test")

    conflicting = _terminal_event(
        store,
        _message("requeue-conflict", text="first", user_id=910000031),
    )
    changed = _message("requeue-conflict", text="changed", user_id=910000031)
    assert store.accept(webhook_ingress.normalize_event(changed)).outcome == "conflict"
    conflict_state = store.event_state(conflicting.event_key)
    with pytest.raises(webhook_ingress.IngressRequeueError, match="ingress_payload_conflict"):
        store.requeue_failed_terminal(
            conflicting.event_key,
            expected_state_token=webhook_ingress.ingress_state_token(conflict_state),
            operator="operator",
            action_id="action_" + "6" * 32,
        )


def test_concurrent_operator_requeue_has_one_cas_winner(tmp_path):
    store = _store(tmp_path)
    event = _terminal_event(store, _message("requeue-race", text="one winner"))
    token = webhook_ingress.ingress_state_token(store.event_state(event.event_key))

    def requeue(index):
        contender = webhook_ingress.IngressStore(store.path)
        try:
            contender.requeue_failed_terminal(
                event.event_key,
                expected_state_token=token,
                operator=f"operator-{index}",
                action_id="action_" + str(index) * 32,
            )
            return "accepted"
        except webhook_ingress.IngressRequeueError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(requeue, (7, 8)))
    assert outcomes.count("accepted") == 1
    assert store.event_state(event.event_key)["requeue_count"] == 1


def test_log_redaction_removes_auth_secrets_and_tokens():
    safe = bot._redact_log_payload(
        {
            "Authorization": "bot token",
            "X-Max-Bot-Api-Secret": "shared secret",
            "headers": {"anything": "sensitive"},
            "nested": {"upload_token": "temporary", "state": "accepted"},
        }
    )
    rendered = json.dumps(safe)
    for secret in ("bot token", "shared secret", "sensitive", "temporary"):
        assert secret not in rendered
    assert safe["nested"]["state"] == "accepted"


def test_exclusive_v7_router_does_not_start_or_recover_legacy_workers(tmp_path, monkeypatch):
    from unittest.mock import Mock

    from agroscan_v7.store import Store

    root = tmp_path.resolve() / "commercial"
    root.mkdir(mode=0o700)
    ledger = Store.create(root / "route.sqlite")
    private_secret = root / "internal.secret"
    private_secret.write_text("offline-commercial-internal-secret")
    private_secret.chmod(0o600)
    profile = root / "route.json"
    profile.write_text(json.dumps({
        "schema": "agro.v7.max-route/v1", "accept_new_v7": True,
        "exclusive_v7": True, "legacy_new_events": False,
        "route_db": str(ledger.path), "bot": "99999",
        "v7_users": ["910000001"], "legacy_users": [],
        "internal_secret_file": str(private_secret),
    }))
    profile.chmod(0o600)
    secret = "offline-commercial-router-secret"
    store = _store(tmp_path)
    old = _message("already-owned")
    old["message"]["sender"]["is_bot"] = False
    old["message"]["recipient"].update(user_id=99999, chat_type="dialog")
    event = webhook_ingress.normalize_event(old)
    store.accept(event)
    before = store.event_state(event.event_key)
    monkeypatch.setenv("AGROPIPE_INGRESS_DB", str(store.path))
    monkeypatch.setenv("MAX_WEBHOOK_SECRET", secret)
    monkeypatch.setenv("AGROSCAN_V7_REQUIRE_MAX_ROUTE", "1")
    monkeypatch.setenv("AGROSCAN_V7_MAX_ROUTE_PROFILE", str(profile))
    legacy = Mock(side_effect=AssertionError("legacy invoked in exclusive mode"))
    monkeypatch.setattr(bot, "_recover_ingress_on_start", legacy)
    monkeypatch.setattr(bot, "startup_recovery_scan", legacy)
    monkeypatch.setattr(bot, "_run_ingress_worker", legacy)
    monkeypatch.setattr(intake, "MaxAPI", legacy)
    monkeypatch.setattr(bot.owner_workflow, "run_owner_workflow_loop", legacy)
    with TestClient(bot.app) as client:
        try:
            assert _post(client, old, secret=secret).status_code == 503
            assert store.event_state(event.event_key) == before
        finally:
            bot.app.state.v7_max_forwarder = None
    legacy.assert_not_called()
