import asyncio
import base64
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from agroscan_v7.store import Store, Conflict, canonical
from agroscan_v7.ingress_bridge import IngressBridge
from agroscan_v7.service import create_app
from agroscan_v7.max_pilot import Receiver, initialize
from agroscan_v7.max_adapter import MAXAdapter, MockMAX
from agroscan_v7.fixtures import synthetic_case, transport
from agroscan_v7.provider import QwenConfig, QwenProvider
from agroscan_v7.pipeline import Pipeline
from agroscan_v7.budget import authorize_offline, OfflinePolicy
from agroscan_v7 import report, lifecycle, delivery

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
