import base64
import hashlib
import json
import os
import sqlite3
import unittest
from unittest.mock import patch
import httpx

from agroscan_v7 import (
    completed_handoff as handoff,
    budget,
    lifecycle,
    public_worker,
)
from agroscan_v7.fixtures import (
    synthetic_case,
    envelope,
)
from agroscan_v7.max_adapter import MockMAX
from agroscan_v7.max_pilot import initialize
from agroscan_v7.pipeline import Pipeline
from agroscan_v7.provider import QwenProvider, _exchange
from agroscan_v7.store import Store, Conflict
from test_intelligent_diagnostics import CASE_TEXT, catalog_fixture, control_outputs


class CompletedHandoffTests(unittest.TestCase):
    def setUp(self):
        from test_public_budget import PublicBudgetTests

        helper = PublicBudgetTests()
        helper.setUp()
        self.addCleanup(helper.doCleanups)
        helper.install()
        self.store = helper.store
        self.cfg = helper.cfg
        self.clock = helper.now
        self.root = self.store.path.parent / "legacy"
        self.root.mkdir(mode=0o700)
        self.cases = self.root / "cases"
        self.cases.mkdir()
        self.ingress = self.root / "ingress.sqlite"
        with sqlite3.connect(self.ingress) as db:
            db.executescript(
                "CREATE TABLE ingress_events(event_key TEXT PRIMARY KEY,source_event_id TEXT,serialization_key TEXT,event_type TEXT);CREATE TABLE ingress_attachment_items(event_key TEXT,content_sha256 TEXT);"
            )
        self.env = patch.dict(os.environ, {"AGROSCAN_ACCESS_MODE": "open_beta"})
        self.env.start()
        self.addCleanup(self.env.stop)
        handoff.prepare(self.store, self.cases, self.ingress)

    def source(self, name):
        case = self.cases / name
        case.mkdir()
        (case / "photos").mkdir()
        ident = "assembly_" + hashlib.sha256(name.encode()).hexdigest()
        assembly = {
            "schema": "agro.case-assembly/v1.0",
            "status": "committed",
            "case_id": name,
            "assembly_id": ident,
            "user_id": "10001",
            "photos": 4,
            "voice": 0,
            "media_slots": [],
        }
        index = self.root / ".state" / "case-assembly"
        index.mkdir(parents=True, exist_ok=True)
        (case / "assembly.json").write_text(json.dumps(assembly))
        (index / (ident + ".json")).write_text(json.dumps(assembly))
        (case / "intake.md").write_text(
            "max_user_id: 10001\nСинтетические пятна на листьях.\n"
        )
        items = []
        with sqlite3.connect(self.ingress) as db:
            for i, p in enumerate(synthetic_case()["photos"], 1):
                raw = base64.b64decode(p["base64"])
                digest = hashlib.sha256(raw).hexdigest()
                rel = f"photos/{i}.jpg"
                (case / rel).write_bytes(raw)
                items.append(
                    {
                        "kind": "photo",
                        "position": i,
                        "working_path": rel,
                        "working_sha256": "sha256:" + digest,
                        "original_sha256": "sha256:" + digest,
                    }
                )
                db.execute(
                    "INSERT INTO ingress_events VALUES(?,?,?,?)",
                    (name + str(i), f"mid.{name}.{i}", "10001", "message_created"),
                )
                db.execute(
                    "INSERT INTO ingress_attachment_items VALUES(?,?)",
                    (name + str(i), digest),
                )
        (case / "media_provenance.json").write_text(json.dumps({"items": items}))
        return case

    def activate(self):
        handoff.activate(self.store, guard_verified=True)

    def test_inactive_and_preexisting_drafts_untouched(self):
        old = self.source("old")
        draft = self.cases / "_draft" / "10001"
        draft.mkdir(parents=True)
        (draft / "text.txt").write_text("Unfinished original")
        bridge = handoff.Bridge(self.store, guard_verified=lambda: True)
        self.assertFalse(bridge.run_once())
        self.activate()
        self.source("new")
        self.assertTrue(bridge.run_once())
        self.assertFalse((old / handoff.MARKER).exists())
        self.assertEqual((draft / "text.txt").read_text(), "Unfinished original")
        self.assertFalse(bridge.run_once())

    def test_unavailable_restart_and_duplicate_ownership(self):
        self.activate()
        case = self.source("new")

        def unavailable(doc):
            raise ConnectionError("offline")

        bridge = handoff.Bridge(
            self.store, guard_verified=lambda: True, acceptor=unavailable
        )
        with self.assertRaises(ConnectionError):
            bridge.run_once()
        self.assertTrue((case / handoff.MARKER).is_file())
        with sqlite3.connect(self.ingress) as source:
            digest = source.execute(
                "SELECT content_sha256 FROM ingress_attachment_items LIMIT 1"
            ).fetchone()[0]
            source.execute(
                "INSERT INTO ingress_events VALUES(?,?,?,?)",
                ("later", "mid.later", "10001", "message_created"),
            )
            source.execute(
                "INSERT INTO ingress_attachment_items VALUES(?,?)", ("later", digest)
            )
        handoff.stop(self.store)
        self.assertFalse(bridge.run_once())
        self.activate()  # A claimed, unacknowledged case must survive rollback.
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM cases").fetchone()[0], 0)
        bridge = handoff.Bridge(
            Store(self.store.path, now=lambda: self.clock[0]),
            guard_verified=lambda: True,
        )
        self.assertTrue(bridge.run_once())
        self.assertFalse(bridge.run_once())
        from server_boundary.intake_manifest import (
            assert_outbound_media_admissible,
            OutboundMediaRejected,
        )

        with self.assertRaisesRegex(OutboundMediaRejected, "owned by v7"):
            assert_outbound_media_admissible(case)
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM cases").fetchone()[0], 1)
            doc = json.loads(
                db.execute("SELECT document FROM completed_handoffs").fetchone()[0]
            )
            self.assertEqual(doc["original_case_id"], "new")
            self.assertEqual(len(doc["source_photos"]), 4)
            self.assertTrue(
                all(p["matching_source_message_ids"] for p in doc["source_photos"])
            )
            self.assertNotIn("mid.later", str(doc["source_photos"]))

    def test_guard_expiry_and_changed_photo_stop(self):
        with self.assertRaises(Conflict):
            handoff.activate(self.store, guard_verified=False)
        self.activate()
        case = self.source("new")
        bridge = handoff.Bridge(self.store, guard_verified=lambda: False)
        with self.assertRaises(Conflict):
            bridge.run_once()
        (case / "photos/1.jpg").write_bytes(b"bad")
        bridge = handoff.Bridge(self.store, guard_verified=lambda: True)
        self.assertFalse(bridge.run_once())
        self.assertEqual(bridge.rejected, 1)
        self.assertFalse((case / handoff.MARKER).exists())
        handoff.stop(self.store)
        self.clock[0] = 4600
        with self.assertRaises(Conflict):
            self.activate()

    def test_corrupt_manifest_isolated_across_ticks(self):
        self.activate()
        broken = self.source("a-broken")
        (broken / "assembly.json").write_text("{")
        good = self.source("b-good")
        bridge = handoff.Bridge(self.store, guard_verified=lambda: True)
        self.assertTrue(bridge.run_once())
        self.assertEqual(bridge.rejected, 1)
        self.assertTrue((good / handoff.MARKER).exists())
        self.assertFalse((broken / handoff.MARKER).exists())
        self.assertFalse(bridge.run_once())
        self.assertEqual(bridge.rejected, 1)
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM cases").fetchone()[0], 1)

    def test_completed_case_to_pdf_approved_mock_delivery(self):
        self.activate()
        source = self.source("new")
        (source / "intake.md").write_text(CASE_TEXT)
        catalog = patch("agroscan_v7.quality.load_catalog", return_value=catalog_fixture())
        catalog.start()
        self.addCleanup(catalog.stop)
        bridge = handoff.Bridge(self.store, guard_verified=lambda: True)
        bridge.run_once()
        initialize(self.store, "130068606", "390349358")
        calls = []

        def respond(req):
            calls.append(1)
            v = envelope(
                control_outputs()[len(calls) - 1],
                ident="fixture-" + str(len(calls)),
            )
            v["model"] = self.cfg.model
            return httpx.Response(200, json=v)

        class MockPublic(QwenProvider):
            def execute_reserved(obj, store, lease, request):
                budget.dispatch(store, lease, request, obj.config, live=True)
                return _exchange(obj.config, request, obj._transport)

        provider = MockPublic(self.cfg, transport=httpx.MockTransport(respond))
        provider.live = True
        pipeline = Pipeline(self.store, provider)
        unrelated = self.store.accept(
            source="old-local", message_id="do-not-process", payload=synthetic_case()
        )
        remote = MockMAX(self.root / "remote.sqlite", {})
        while public_worker.run_once(
            self.store, pipeline, lambda _: remote, handoff_only=True
        ):
            pass
        self.assertEqual(len(calls), 2)
        with self.store.db() as db:
            self.assertEqual(
                db.execute(
                    "SELECT state FROM jobs WHERE case_id=?", (unrelated,)
                ).fetchone()[0],
                "READY",
            )
        with self.store.db() as db:
            row = db.execute("SELECT id,pdf FROM reports").fetchone()
            rid = row["id"]
            self.assertTrue(row["pdf"].startswith(b"%PDF"))
        self.assertFalse(
            public_worker.run_once(
                self.store, pipeline, lambda _: remote, handoff_only=True
            )
        )
        actor = lifecycle.Actor("offline-review", "admin")
        lifecycle.decide(self.store, actor, rid, "APPROVE")
        lifecycle.set_hold(self.store, actor, "delivery", False)
        self.assertTrue(
            public_worker.run_once(
                self.store, pipeline, lambda _: remote, handoff_only=True
            )
        )
        restored = self.store.backup(self.root / "restored.sqlite")
        self.assertFalse(
            handoff.Bridge(restored, guard_verified=lambda: True).run_once()
        )
        self.assertFalse(
            public_worker.run_once(
                self.store, pipeline, lambda _: remote, handoff_only=True
            )
        )
        self.assertEqual(remote.count(), 1)
