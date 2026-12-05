import base64
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from agroscan_v7 import access, delivery, lifecycle, report, texts
from agroscan_v7.dashboard import create_app
from agroscan_v7.fixtures import synthetic_case, transport
from agroscan_v7.budget import OfflinePolicy, authorize_offline, summary
from agroscan_v7.max_adapter import MAXAdapter, MockMAX
from agroscan_v7.pipeline import Pipeline
from agroscan_v7.provider import QwenProvider, QwenConfig
from agroscan_v7.store import Store, Conflict, canonical


class OpenBetaTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"AGROSCAN_ACCESS_MODE": "open_beta"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.s = Store.create(self.root / "db.sqlite", now=lambda: 1000.0)
        self.secret = "test-webhook-secret-with-32-characters"
        self.headers = {"X-Max-Bot-Api-Secret": self.secret}
        self.event = json.loads(
            (Path(__file__).parent / "fixtures/max-message.json").read_text()
        )
        self.event["message"]["body"]["text"] = "На листьях появились пятна."
        photos = synthetic_case()["photos"]
        self.max = MockMAX(
            self.root / "remote.sqlite",
            {
                f"https://fixtures.invalid/photo-{i + 1}": (
                    base64.b64decode(p["base64"]),
                    p["media_type"],
                )
                for i, p in enumerate(photos)
            },
        )
        self.adapter = MAXAdapter(self.s, self.max, webhook_secret=self.secret)
        self.admin = lifecycle.Actor("test", "admin")

    def receive(self, event=None):
        return self.adapter.receive(
            canonical(event or self.event).encode(), self.headers
        )

    def test_new_user_welcome_and_freeform_photos(self):
        event = deepcopy(self.event)
        event["message"]["body"]["text"] = "/start"
        result = self.receive(event)
        self.assertEqual(result["status"], "open_beta")
        self.assertEqual(texts.TEXT["welcome"], result["message"])
        accepted = self.receive()
        self.assertEqual(accepted["status"], "accepted")
        with self.s.db() as db:
            payload = json.loads(db.execute("SELECT payload FROM cases").fetchone()[0])
            self.assertEqual(payload["crop"], "UNKNOWN")
            self.assertEqual(
                db.execute("SELECT identity FROM admissions").fetchone()[0], "10001"
            )
        self.assertEqual(self.receive()["case_id"], accepted["case_id"])

    def test_invalid_old_invite_ignored_without_mutating_history(self):
        g = access.issue(self.s, self.admin, "10001", quota=1, expires=self.s.now() + 1)
        with self.s.db() as db:
            before = dict(
                db.execute("SELECT * FROM grants WHERE id=?", (g["id"],)).fetchone()
            )
        event = deepcopy(self.event)
        event["message"]["body"]["text"] = "/activate expired-invalid-code"
        self.assertEqual(self.receive(event)["status"], "open_beta")
        self.assertEqual(self.receive()["status"], "accepted")
        with self.s.db() as db:
            self.assertEqual(
                dict(
                    db.execute("SELECT * FROM grants WHERE id=?", (g["id"],)).fetchone()
                ),
                before,
            )
            self.assertNotIn(
                "expired-invalid-code",
                str([dict(r) for r in db.execute("SELECT * FROM cases")]),
            )

    def test_unlimited_sequential_cases_and_mode_rollback(self):
        for i in range(12):
            event = deepcopy(self.event)
            event["message"]["body"]["mid"] = f"beta-{i}"
            self.assertEqual(self.receive(event)["status"], "accepted")
        with self.s.db() as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM admissions").fetchone()[0], 12
            )
            self.assertEqual(db.execute("SELECT count(*) FROM grants").fetchone()[0], 1)
        with patch.dict(os.environ, {"AGROSCAN_ACCESS_MODE": "invite_only"}):
            self.assertEqual(self.receive()["status"], "access_denied")
            event = deepcopy(self.event)
            event["message"]["body"]["text"] = "/activate invalid"
            self.assertEqual(self.receive(event)["status"], "access_denied")

    def test_webhook_dashboard_and_invalid_images_stay_protected(self):
        with self.assertRaises(Conflict):
            self.adapter.receive(canonical(self.event).encode(), {})
        client = TestClient(
            create_app(
                self.s, self.max, {"x" * 32: self.admin}, max_adapter=self.adapter
            )
        )
        self.assertEqual(client.get("/api/status").status_code, 401)
        self.max.attachments["https://fixtures.invalid/photo-1"] = (
            b"not image",
            "image/png",
        )
        self.assertEqual(self.receive()["status"], "invalid_message")
        with self.s.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM cases").fetchone()[0], 0)

    def test_financial_hold_is_not_opened_by_public_access(self):
        self.assertEqual(self.receive()["status"], "accepted")
        self.assertTrue(summary(self.s)["live_hold"])
        provider = QwenProvider(QwenConfig(), transport=transport())
        with patch.object(
            provider,
            "execute_reserved",
            side_effect=AssertionError("provider forbidden"),
        ):
            pipeline = Pipeline(self.s, provider)
            while pipeline.run_once():
                pass
        self.assertTrue(summary(self.s)["live_hold"])
        with self.s.db() as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM provider_calls").fetchone()[0], 0
            )

    def test_existing_pipeline_to_pdf_and_mock_delivery(self):
        config = QwenConfig()
        authorize_offline(self.s, OfflinePolicy(config.digest, 10000))
        self.event["message"]["body"]["text"] = "sunflower\nНа листьях появились пятна."
        case = self.receive()["case_id"]
        pipeline = Pipeline(self.s, QwenProvider(config, transport=transport()))
        while pipeline.run_once():
            pass
        report.run_once(self.s)
        with self.s.db() as db:
            rid = db.execute(
                "SELECT id FROM reports WHERE case_id=?", (case,)
            ).fetchone()[0]
        lifecycle.decide(self.s, self.admin, rid, "APPROVE")
        self.assertFalse(delivery.run_once(self.s, self.max))
        lifecycle.set_hold(
            self.s, self.admin, "delivery", False
        )  # isolated mock DB only
        self.assertTrue(delivery.run_once(self.s, self.max))
        self.assertEqual(self.max.count(), 1)

    def test_unknown_mode_fails_closed(self):
        with patch.dict(os.environ, {"AGROSCAN_ACCESS_MODE": "typo"}):
            with self.assertRaises(Conflict):
                self.receive()

    def test_bot_started_does_not_store_deeplink_token(self):
        event = {
            "update_type": "bot_started",
            "chat_id": 123,
            "user": {"user_id": 10001, "is_bot": False},
            "payload": "old-invite-secret",
        }
        self.assertEqual(self.receive(event)["status"], "open_beta")
        self.assertEqual(self.receive(event)["status"], "open_beta")
        with self.s.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM grants").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM cases").fetchone()[0], 0)
            self.assertNotIn(
                "old-invite-secret",
                str([dict(r) for r in db.execute("SELECT * FROM admin_audit")]),
            )

    def test_historical_expired_invite_does_not_block_pending_delivery(self):
        with patch.dict(os.environ, {"AGROSCAN_ACCESS_MODE": "invite_only"}):
            g = access.issue(self.s, self.admin, "10001", quota=1, expires=1001)
            access.activate(self.s, g["token"], "10001")
            config = QwenConfig()
            authorize_offline(self.s, OfflinePolicy(config.digest, 10000))
            event = deepcopy(self.event)
            event["message"]["body"]["text"] = "corn\nПятна"
            case = self.receive(event)["case_id"]
            pipeline = Pipeline(self.s, QwenProvider(config, transport=transport()))
            while pipeline.run_once():
                pass
            report.run_once(self.s)
        original_now = self.s.now()
        self.s.now = lambda: original_now + 2
        with self.s.db() as db:
            rid = db.execute(
                "SELECT id FROM reports WHERE case_id=?", (case,)
            ).fetchone()[0]
        lifecycle.decide(self.s, self.admin, rid, "APPROVE")
        lifecycle.set_hold(self.s, self.admin, "delivery", False)
        self.assertTrue(delivery.run_once(self.s, self.max))

    def test_revocation_blocks_replay_new_grants_and_delivery_in_both_modes(self):
        config = QwenConfig()
        authorize_offline(self.s, OfflinePolicy(config.digest, 10000))
        self.event["message"]["body"]["text"] = "sunflower\nНа листьях появились пятна."
        case = self.receive()["case_id"]
        pipeline = Pipeline(self.s, QwenProvider(config, transport=transport()))
        while pipeline.run_once():
            pass
        report.run_once(self.s)
        rid = self.s.checkpoint(case, "RENDERING")["report_id"]
        lifecycle.decide(self.s, self.admin, rid, "APPROVE")
        lifecycle.set_hold(self.s, self.admin, "delivery", False)
        invitation = access.issue(self.s, self.admin, "10001", quota=1, expires=9000)
        access.revoke(self.s, self.admin, invitation["id"])
        for mode in ("invite_only", "open_beta"):
            with self.subTest(mode=mode), patch.dict(os.environ, {"AGROSCAN_ACCESS_MODE": mode}):
                with self.assertRaisesRegex(Conflict, "client_blocked"):
                    self.receive()
                with self.assertRaisesRegex(Conflict, "client_blocked"):
                    access.issue(self.s, self.admin, "10001", quota=1, expires=9000)
                self.assertFalse(delivery.run_once(self.s, self.max))
        self.assertEqual(self.max.count(), 0)
