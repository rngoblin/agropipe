import asyncio
import base64
import hashlib
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
import httpx
from fastapi.testclient import TestClient
from agroscan_v7.store import Store, Conflict, canonical
from agroscan_v7.ingress_bridge import IngressBridge, MAXForwarder
from agroscan_v7.service import create_app
from agroscan_v7.max_pilot import Receiver, initialize
from agroscan_v7.max_adapter import MAXAdapter, MockMAX
from agroscan_v7.fixtures import synthetic_case, transport
from agroscan_v7.provider import QwenConfig, QwenProvider
from agroscan_v7.pipeline import Pipeline
from agroscan_v7.budget import authorize_offline, OfflinePolicy
from agroscan_v7 import report, lifecycle, delivery
from webhook_ingress import normalize_event

SECRET = "offline-bridge-secret-32-characters"
HEADERS = {"X-Max-Bot-Api-Secret": SECRET}
EVENT = json.loads((Path(__file__).parent / "fixtures/max-message.json").read_text())


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.s = Store.create(self.root / "v7.sqlite")
        self.mode = patch.dict("os.environ", {"AGROSCAN_ACCESS_MODE": "open_beta"})
        self.mode.start()
        self.addCleanup(self.mode.stop)

    def bridge(self, **kw):
        return IngressBridge(self.s, secret=SECRET, pilot_user="10001", **kw)

    def test_watchdog_pause_does_not_send_invited_voice_to_legacy(self):
        from agroscan_v7.pilot_hook import Pilot

        body = json.loads(canonical(EVENT))
        message = body["message"]
        bot_id, subject = (str(message[k]["user_id"]) for k in ("recipient", "sender"))
        message["body"]["attachments"][0]["type"] = "audio"
        paths = {"bridge-secret": "offline-internal-secret-32-characters",
                 "historical-v7-routes.json": canonical({"bot": bot_id, "routes": {}}),
                 "route.json": canonical({"schema": "agro.v7.max-route/v1", "accept_new_v7": False,
                        "route_db": str(self.s.path), "bot": bot_id, "v7_users": [subject],
                        "legacy_users": [], "internal_secret_file": str(self.root / "bridge-secret")})}
        for name, value in paths.items():
            path = self.root / name
            path.write_text(value)
            path.chmod(0o600)
        guard = Pilot(self.root / "route.json", SECRET)
        normalized = normalize_event(body)
        key = hashlib.sha256(canonical([bot_id, normalized.source_event_id]).encode()).hexdigest()
        calls = []

        def accepted(_):
            calls.append(key)
            return httpx.Response(200, json={"route": "v7", "status": "persisted", "event_id": key})

        guard.target.transport = httpx.MockTransport(accepted)
        self.assertTrue(guard.match(normalized, body))
        raw = canonical(body).encode()
        with self.assertRaisesRegex(Conflict, "v7_ingress_paused"):
            asyncio.run(guard.forward(raw, HEADERS, normalized, None))
        with self.s.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM bridge_routes").fetchone()[0], 0)
        ordinary = json.loads(raw)
        ordinary["message"]["sender"]["user_id"] = 20001
        self.assertFalse(guard.match(normalize_event(ordinary), ordinary))
        self.assertEqual(asyncio.run(guard.forward(raw, HEADERS, normalized, object())), "legacy_duplicate")
        self.assertEqual(calls, [])
        arm = self.root / "arm-until"
        arm.write_text(str(int(time.time()) + 600))
        arm.chmod(0o600)
        self.assertEqual(asyncio.run(guard.forward(raw, HEADERS, normalized, None)), "persisted")
        self.assertEqual(calls, [key])

    def test_selective_forwarder_preserves_the_legacy_ingress_contract(self):
        body = json.loads(canonical(EVENT))
        bot_id = str(body["message"]["recipient"]["user_id"])
        subject = str(body["message"]["sender"]["user_id"])
        bridge = IngressBridge(
            self.s, secret=SECRET, pilot_user=None, bot_id=bot_id,
            v7_users=[subject], enabled=True,
        )
        forwarder = MAXForwarder(bridge, "offline-internal-secret-32-characters")

        def forward(message, headers=HEADERS, target=forwarder):
            event = normalize_event(message)
            return asyncio.run(target.forward(
                canonical(message).encode(), headers, legacy_subject=event.serialization_key,
                legacy_event_type=event.event_type, legacy_message_id=event.source_event_id,
            ))

        ordinary = json.loads(canonical(body))
        ordinary["message"]["sender"]["user_id"] = 20001
        ordinary["message"]["recipient"] = {"chat_type": "group", "chat_id": 30001}
        ordinary["message"]["body"]["mid"] = "ordinary-large"
        ordinary["legacy_metadata"] = "x" * 100_001
        self.assertIsNone(forward(ordinary))
        callback = {
            "update_type": "message_callback", "timestamp": body["timestamp"],
            "callback": {"user": {"user_id": 20001}, "callback_id": "ordinary-callback"},
        }
        self.assertIsNone(forward(callback))
        with self.s.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM bridge_routes").fetchone()[0], 0)
        with self.assertRaisesRegex(Conflict, "webhook_unauthenticated"):
            forward(ordinary, headers={})

        self.assertEqual(bridge.route(canonical(body).encode(), HEADERS), "v7")
        event_key = hashlib.sha256(canonical([bot_id, body["message"]["body"]["mid"]]).encode()).hexdigest()
        paused = MAXForwarder(
            IngressBridge(self.s, secret=SECRET, pilot_user=None, bot_id=bot_id),
            "offline-internal-secret-32-characters",
            transport=httpx.MockTransport(lambda request: httpx.Response(200, json={
                "route": "v7", "status": "duplicate", "event_id": event_key,
            })),
        )
        self.assertEqual(forward(body, target=paused), "persisted")
        body["message"]["sender"]["user_id"] = 20001
        with self.assertRaisesRegex(Conflict, "event_content_conflict"):
            forward(body, target=paused)

    def test_pinning_legacy_and_no_fallback_after_unknown(self):
        raw = canonical(EVENT).encode()
        self.assertEqual(self.bridge(enabled=False).route(raw, HEADERS), "v66")
        self.assertEqual(self.bridge(enabled=True).route(raw, HEADERS), "v66")
        event = json.loads(raw)
        event["message"]["body"]["mid"] = "new"
        raw = canonical(event).encode()
        bridge = self.bridge(enabled=True, legacy_users=["10001"])
        self.assertEqual(bridge.route(raw, HEADERS), "v66")
        event["message"]["body"]["mid"] = "pilot"
        raw = canonical(event).encode()
        bridge = self.bridge(enabled=True)
        calls = []

        async def failed(*a):
            calls.append("v7")
            raise TimeoutError()

        async def legacy(*a):
            calls.append("v66")

        with self.assertRaises(TimeoutError):
            asyncio.run(
                bridge.dispatch(raw, HEADERS, forward_v7=failed, forward_v66=legacy)
            )
        self.assertEqual(calls, ["v7"])
        self.assertEqual(self.bridge(enabled=False).route(raw, HEADERS), "v7")
        with self.assertRaises(Conflict):
            bridge.route(raw, {})

    def test_legacy_intake_freeze_keeps_existing_owners(self):
        raw = canonical(EVENT).encode()
        self.assertEqual(self.bridge(enabled=False).route(raw, HEADERS), "v66")
        frozen = self.bridge(enabled=True, legacy_new_events=False, v7_users=["10001"])
        self.assertEqual(frozen.route(raw, HEADERS), "v66")

        event = json.loads(raw)
        event["message"]["body"]["mid"] = "new-v7"
        self.assertEqual(frozen.route(canonical(event).encode(), HEADERS), "v7")
        event["message"]["sender"]["user_id"] = 20002
        event["message"]["body"]["mid"] = "legacy-open-case"
        self.assertEqual(frozen.route(canonical(event).encode(), HEADERS, legacy_owned=True), "v66")
        event["message"]["body"]["mid"] = "new-legacy"
        with self.assertRaisesRegex(Conflict, "legacy_ingress_paused"):
            frozen.route(canonical(event).encode(), HEADERS)
        with self.s.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM bridge_routes").fetchone()[0], 3)

    def test_bridge_to_existing_pipeline_pdf_delivery_and_restore(self):
        initialize(self.s, "10001", "99999")
        remote = MockMAX(
            self.root / "max.sqlite",
            {
                f"https://fixtures.invalid/photo-{i + 1}": (
                    base64.b64decode(p["base64"]),
                    p["media_type"],
                )
                for i, p in enumerate(synthetic_case()["photos"])
            },
        )
        receiver = Receiver(self.s, MAXAdapter(self.s, remote, webhook_secret=SECRET))
        disabled = TestClient(create_app(self.s, receiver))
        self.assertEqual(
            disabled.post(
                "/internal/max", content=canonical(EVENT), headers=HEADERS
            ).status_code,
            503,
        )
        api = TestClient(create_app(self.s, receiver, enabled=True))

        async def v7(raw, headers):
            response = api.post("/internal/max", content=raw, headers=headers)
            self.assertEqual(response.status_code, 200)
            return response.json()

        async def legacy(*a):
            raise AssertionError("wrong route")

        bridge = self.bridge(enabled=True)
        for _ in range(2):
            asyncio.run(
                bridge.dispatch(
                    canonical(EVENT).encode(),
                    HEADERS,
                    forward_v7=v7,
                    forward_v66=legacy,
                )
            )
        self.assertTrue(receiver.work_once())
        self.assertFalse(receiver.work_once())
        with self.s.db() as db:
            case = db.execute("SELECT id FROM cases").fetchone()[0]
        cfg = QwenConfig()
        authorize_offline(self.s, OfflinePolicy(cfg.digest, int(self.s.now()) + 3600))
        pipeline = Pipeline(self.s, QwenProvider(cfg, transport=transport()))
        while pipeline.run_once():
            pass
        report.run_once(self.s)
        rid = self.s.checkpoint(case, "RENDERING")["report_id"]
        actor = lifecycle.Actor("offline", "admin")
        lifecycle.decide(self.s, actor, rid, "APPROVE")
        lifecycle.set_hold(self.s, actor, "delivery", False)
        self.assertTrue(delivery.run_once(self.s, remote))
        restored = self.s.backup(self.root / "restored.sqlite")
        self.assertEqual(restored.inspect(case)["state"], "SENT")
        self.assertFalse(delivery.run_once(restored, remote))
        self.assertEqual(remote.count(), 1)
