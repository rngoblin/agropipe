import base64
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import httpx
from fastapi.testclient import TestClient
from agroscan_v7 import access, report, lifecycle, delivery
from agroscan_v7.budget import OfflinePolicy, authorize_offline
from agroscan_v7.fixtures import synthetic_case, transport
from agroscan_v7.provider import QwenConfig, QwenProvider
from agroscan_v7.pipeline import Pipeline
from agroscan_v7.store import Store, Conflict, canonical
from agroscan_v7.max_adapter import MAXAdapter, MockMAX
from agroscan_v7.max_http import MAXHTTPTransport
from agroscan_v7.max_pilot import initialize, Receiver, app, authorize_delivery
from agroscan_v7.max_pilot_cli import prepare

ADMIN = lifecycle.Actor("test", "admin")
SECRET = "synthetic-webhook-secret-32-characters"
HEADERS = {"X-Max-Bot-Api-Secret": SECRET}
EVENT = json.loads((Path(__file__).parent / "fixtures/max-message.json").read_text())


class PilotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.clock = [1000.0]
        self.s = Store.create(self.root / "source.sqlite", now=lambda: self.clock[0])
        initialize(self.s, "10001", "99999")
        grant = access.issue(self.s, ADMIN, "10001", quota=10, expires=90000)
        access.activate(self.s, grant["token"], "10001")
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
        self.adapter = MAXAdapter(
            self.s, self.max, webhook_secret=SECRET, pilot_user="10001"
        )
        self.receiver = Receiver(self.s, self.adapter)

    def test_durable_ack_dedup_restart_and_foreign_forward(self):
        seen = []

        async def legacy(request, raw):
            self.assertEqual(await request.body(), raw)
            seen.append(raw)
            return {"legacy": "committed"}

        api = TestClient(app(self.receiver, forward_v66=legacy))
        with patch.object(
            self.max, "attachment", side_effect=AssertionError("ACK downloaded photos")
        ):
            self.assertEqual(
                api.post(
                    "/webhook", content=canonical(EVENT), headers=HEADERS
                ).status_code,
                200,
            )
        self.assertEqual(
            api.post("/webhook", content=canonical(EVENT), headers=HEADERS).json()[
                "status"
            ],
            "duplicate",
        )
        restarted = Receiver(
            Store(self.s.path, now=lambda: self.clock[0]), self.adapter
        )
        self.assertTrue(restarted.work_once())
        self.assertFalse(restarted.work_once())
        with self.s.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM cases").fetchone()[0], 1)
        foreign = deepcopy(EVENT)
        foreign["message"]["sender"]["user_id"] = 777
        foreign["message"]["body"]["mid"] = "foreign"
        self.assertEqual(
            api.post("/webhook", content=canonical(foreign), headers=HEADERS).json(),
            {"legacy": "committed"},
        )
        self.assertEqual(len(seen), 1)
        with self.s.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM cases").fetchone()[0], 1)
        self.assertEqual(
            TestClient(app(self.receiver))
            .post("/webhook", content=canonical(foreign), headers=HEADERS)
            .status_code,
            503,
        )

    def test_auth_storage_failure_and_lost_ack(self):
        api = TestClient(app(self.receiver))
        self.assertEqual(
            api.post("/webhook", content=canonical(EVENT)).status_code, 403
        )
        with patch.object(self.s, "db", side_effect=OSError("disk")):
            self.assertEqual(
                api.post(
                    "/webhook", content=canonical(EVENT), headers=HEADERS
                ).status_code,
                503,
            )
        # Original ACK lost: same retry returns the committed identity.
        a = self.receiver.accept(canonical(EVENT).encode(), HEADERS)
        b = self.receiver.accept(canonical(EVENT).encode(), HEADERS)
        self.assertEqual(a["event_id"], b["event_id"])
        altered = deepcopy(EVENT)
        altered["message"]["body"]["text"] = "changed"
        with self.assertRaises(Conflict):
            self.receiver.accept(canonical(altered).encode(), HEADERS)

    def test_crash_after_case_commit_before_event_completion(self):
        self.receiver.accept(canonical(EVENT).encode(), HEADERS)
        original = self.adapter.receive

        def crash(*args):
            original(*args)
            raise SystemExit("crash")

        with patch.object(self.adapter, "receive", side_effect=crash):
            with self.assertRaises(SystemExit):
                self.receiver.work_once()
        self.clock[0] += 121
        self.assertTrue(self.receiver.work_once())
        with self.s.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM cases").fetchone()[0], 1)

    def prepared(self):
        # Stored result produced offline once; delivery path never invokes Pipeline.
        c = self.s.accept(
            source="fixture", message_id="saved", payload=synthetic_case()
        )
        config = QwenConfig()
        authorize_offline(self.s, OfflinePolicy(config.digest, 10000))
        pipeline = Pipeline(self.s, QwenProvider(config, transport=transport()))
        while pipeline.run_once():
            pass
        report.run_once(self.s)
        with self.s.db() as db:
            pdf = db.execute(
                "SELECT pdf FROM reports WHERE case_id=?", (c,)
            ).fetchone()[0]
        path = self.root / "existing.pdf"
        path.write_bytes(pdf)
        result = prepare(self.s, self.root / "pilot.sqlite", c, path, "10001", "99999")
        s = Store(self.root / "pilot.sqlite", now=lambda: self.clock[0])
        lifecycle.decide(s, ADMIN, result["report_id"], "APPROVE")
        with s.db() as db:
            o = db.execute("SELECT id FROM outbox").fetchone()[0]
        permit = authorize_delivery(s, ADMIN, o, expires=2000)
        return s, permit

    def wire(self, mode="ok", pdf_size=None):
        calls = []

        def handler(r):
            calls.append(r.url.path)
            if r.url.path == "/uploads":
                return httpx.Response(200, json={"url": "https://media.test/file"})
            if r.url.path == "/file":
                return httpx.Response(200, json={"token": "pdf-token"})
            if mode == "timeout":
                raise httpx.ReadTimeout("lost")
            if mode == "crash":
                raise SystemExit("after send")
            if mode == "500":
                return httpx.Response(500)
            attachment = {"type": "file", "payload": {"token": "pdf-token"}}
            if mode == "processed":
                attachment = {
                    "type": "file",
                    "filename": "agroscan.pdf",
                    "size": pdf_size,
                    "payload": {
                        "token": "download-token",
                        "url": "https://fd.oneme.ru/file",
                        "fileId": 5848433997,
                    },
                }
            return httpx.Response(
                200,
                json={
                    "message": {
                        "recipient": {"user_id": 10001},
                        "body": {
                            "mid": "accepted-1",
                            "attachments": [attachment],
                        },
                    }
                },
            )

        clock = [0.0]
        return MAXHTTPTransport(
            "test",
            client=httpx.Client(transport=httpx.MockTransport(handler)),
            media_hosts={"media.test"},
            recipient="10001",
            clock=lambda: clock[0],
            sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds),
        ), calls

    def test_processed_ack_persists_mid_and_never_resends_after_restart(self):
        s, permit = self.prepared()
        with s.db() as db:
            size = db.execute(
                "SELECT length(pdf) FROM reports ORDER BY revision DESC LIMIT 1"
            ).fetchone()[0]
        wire, calls = self.wire("processed", pdf_size=size)
        self.assertTrue(delivery.run_once(s, wire, permit_id=permit))
        with s.db() as db:
            self.assertEqual(
                tuple(
                    db.execute(
                        "SELECT status,receipt FROM delivery_outcomes"
                    ).fetchone()
                ),
                ("API_ACCEPTED", "accepted-1"),
            )
            self.assertEqual(
                db.execute("SELECT delivery_hold FROM controls").fetchone()[0], 1
            )
        restarted = Store(s.path, now=lambda: self.clock[0])
        self.assertFalse(delivery.run_once(restarted, wire, permit_id=permit))
        self.assertEqual(calls.count("/messages"), 1)

    def test_readiness_timeout_persists_upload_and_unknown_without_send(self):
        s, permit = self.prepared()
        wire, calls = self.wire()
        clock = [0.0]
        wire.clock = lambda: clock[0]
        wire.sleep = lambda _: clock.__setitem__(0, 31.0)
        self.assertTrue(delivery.run_once(s, wire, permit_id=permit))
        with s.db() as db:
            self.assertEqual(
                db.execute("SELECT state FROM outbox").fetchone()[0], "UNKNOWN"
            )
            self.assertEqual(
                db.execute("SELECT count(*) FROM max_upload_receipts").fetchone()[0], 1
            )
            events = [
                json.loads(r[0])
                for r in db.execute(
                    "SELECT reference FROM audit WHERE event='MAX_TRANSPORT_EVENT'"
                )
            ]
            self.assertEqual(events[-1]["category"], "processing_wait_timeout")
            self.assertEqual(
                tuple(
                    db.execute(
                        "SELECT inference_hold,delivery_hold FROM controls"
                    ).fetchone()
                ),
                (1, 1),
            )
        self.assertNotIn("/messages", calls)
        self.assertFalse(delivery.run_once(s, wire, permit_id=permit))

    def test_scoped_saved_pdf_delivery_restart_and_global_hold(self):
        s, permit = self.prepared()
        wire, calls = self.wire()
        with patch.object(
            QwenProvider, "__init__", side_effect=AssertionError("inference forbidden")
        ):
            with self.assertRaises(Conflict):
                delivery.run_once(s, wire)
            self.assertTrue(delivery.run_once(s, wire, permit_id=permit))
            restarted = Store(s.path, now=lambda: self.clock[0])
            self.assertFalse(delivery.run_once(restarted, wire, permit_id=permit))
        self.assertEqual(len(calls), 3)
        with s.db() as db:
            self.assertEqual(
                db.execute("SELECT state FROM outbox").fetchone()[0], "API_ACCEPTED"
            )
            self.assertEqual(
                db.execute("SELECT delivery_hold FROM controls").fetchone()[0], 1
            )
            self.assertEqual(
                db.execute("SELECT count(*) FROM max_delivery_use").fetchone()[0], 1
            )

    def test_timeout_retains_unknown_no_retry(self):
        s, permit = self.prepared()
        wire, calls = self.wire("timeout")
        delivery.run_once(s, wire, permit_id=permit)
        self.assertFalse(delivery.run_once(s, wire, permit_id=permit))
        with s.db() as db:
            self.assertEqual(
                db.execute("SELECT state FROM outbox").fetchone()[0], "UNKNOWN"
            )
            outbox = db.execute("SELECT id FROM outbox").fetchone()[0]
        with self.assertRaises(Conflict):
            authorize_delivery(s, ADMIN, outbox, expires=3000)
        self.assertEqual(len(calls), 3)

    def test_expired_permit_migration_and_concurrent_renewal(self):
        s, expired = self.prepared()
        # Reconstruct the v4 uniqueness rule with its real permit row intact.
        with s.db(write=True) as db:
            db.execute("ALTER TABLE max_delivery_permits RENAME TO v5_permits")
            db.execute(
                "CREATE TABLE max_delivery_permits(id TEXT PRIMARY KEY,outbox_id TEXT UNIQUE,"
                "recipient TEXT,digest TEXT,bot_id TEXT,expires REAL,actor TEXT)"
            )
            db.execute("INSERT INTO max_delivery_permits SELECT * FROM v5_permits")
            db.execute("DROP TABLE v5_permits")
            db.execute("PRAGMA user_version=4")
            outbox = db.execute("SELECT id FROM outbox").fetchone()[0]
        s.migrate()
        s.migrate()
        self.clock[0] = 2000
        wire, calls = self.wire()
        self.assertFalse(delivery.run_once(s, wire, permit_id=expired))
        self.assertEqual(calls, [])
        with ThreadPoolExecutor(max_workers=2) as pool:
            permits = list(pool.map(
                lambda _: authorize_delivery(s, ADMIN, outbox, expires=3000), range(2)
            ))
        self.assertEqual(len(set(permits)), 1)
        self.assertNotEqual(permits[0], expired)
        self.assertFalse(delivery.run_once(s, wire, permit_id=expired))
        self.assertTrue(delivery.run_once(s, wire, permit_id=permits[0]))
        self.assertFalse(delivery.run_once(s, wire, permit_id=permits[0]))
        self.assertEqual(calls.count("/messages"), 1)
        with s.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM max_delivery_permits").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT count(*) FROM max_delivery_use").fetchone()[0], 1)
        with s.db(write=True) as db, self.assertRaisesRegex(sqlite3.IntegrityError, "immutable"):
            db.execute("UPDATE max_delivery_permits SET expires=9999")

    def test_pdf_dispatch_rejects_recipient_different_from_admission(self):
        s, permit = self.prepared()
        with s.db(write=True) as db:
            db.execute("UPDATE outbox SET recipient='20002'")
        wire, calls = self.wire()
        self.assertFalse(delivery.run_once(s, wire, permit_id=permit))
        self.assertEqual(calls, [])

    def test_revocation_after_upload_stops_message_and_prevents_replay(self):
        s, permit = self.prepared()
        wire, calls = self.wire()
        with s.db() as db:
            grant = db.execute("SELECT grant_id FROM admissions").fetchone()[0]
        with patch.object(wire, "_wait_for_processing", side_effect=lambda: access.revoke(s, ADMIN, grant)):
            self.assertTrue(delivery.run_once(s, wire, permit_id=permit))
        self.assertEqual(calls, ["/uploads", "/file"])
        self.assertFalse(delivery.run_once(s, wire, permit_id=permit))
        with s.db() as db:
            self.assertEqual(db.execute("SELECT state FROM outbox").fetchone()[0], "UNKNOWN")

    def test_crash_delivery_recovery_no_resend(self):
        s, permit = self.prepared()
        wire, calls = self.wire("crash")
        with self.assertRaises(SystemExit):
            delivery.run_once(s, wire, permit_id=permit)
        self.clock[0] += 181
        delivery.recover(s)
        self.assertFalse(delivery.run_once(s, wire, permit_id=permit))
        with s.db() as db:
            self.assertEqual(
                db.execute("SELECT state FROM outbox").fetchone()[0], "UNKNOWN"
            )
        self.assertEqual(len(calls), 3)

    def test_http_error_and_expired_permit_are_not_retried(self):
        s, permit = self.prepared()
        wire, calls = self.wire("500")
        delivery.run_once(s, wire, permit_id=permit)
        self.assertFalse(delivery.run_once(s, wire, permit_id=permit))
        self.assertEqual(len(calls), 3)
        with s.db() as db:
            self.assertEqual(
                db.execute("SELECT state FROM outbox").fetchone()[0], "UNKNOWN"
            )

    def test_expired_authority_makes_no_http_call(self):
        s, permit = self.prepared()
        self.clock[0] = 2001
        wire, calls = self.wire()
        self.assertFalse(delivery.run_once(s, wire, permit_id=permit))
        self.assertEqual(calls, [])

    def test_http_metadata_is_durable_even_when_send_fails(self):
        s, permit = self.prepared()
        wire, calls = self.wire("500")
        delivery.run_once(s, wire, permit_id=permit)
        with s.db() as db:
            events = [
                json.loads(r[0])
                for r in db.execute(
                    "SELECT reference FROM audit WHERE event='MAX_TRANSPORT_EVENT' ORDER BY seq"
                )
            ]
            self.assertEqual(events[-1]["phase"], "send_message")
            self.assertEqual(events[-1]["http_status"], 500)
            self.assertEqual(
                db.execute("SELECT state FROM outbox").fetchone()[0], "UNKNOWN"
            )
        self.assertFalse(delivery.run_once(s, wire, permit_id=permit))
        self.assertEqual(len(calls), 3)
