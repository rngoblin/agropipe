import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient
from agroscan_v7 import activity, commercial, dashboard, dashboard_crm, lifecycle
from agroscan_v7.store import Store, canonical
from webhook_ingress import normalize_event


class ActivityTests(unittest.TestCase):
    now = 1800000000
    bot = "90001"

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.route = Store.create(self.root / "route.sqlite", now=lambda: self.now)
        self.store = Store.create(self.root / "cases.sqlite", now=lambda: self.now)
        with self.store.db(write=True) as db:
            commercial.migrate(db)
            db.execute("CREATE TABLE commercial_runtime_scope(id INTEGER PRIMARY KEY,scope TEXT)")
            db.execute("INSERT INTO commercial_runtime_scope VALUES(1,?)", (canonical([self.bot, str(self.route.path)]),))
        with self.route.db(write=True) as db:
            activity.initialize(db, self.now)
        self.companies = [
            {"id": "1", "name": "A", "category": "test", "members": [
                {"id": "1", "identity": "101", "name": "A1"}, {"id": "2", "identity": "102", "name": "A2"}]},
            {"id": "2", "name": "B", "category": "commercial", "members": [
                {"id": "3", "identity": "103", "name": "B1"}, {"id": "4", "identity": None, "name": "B2"}]},
        ]

    def message(self, mid, subject, when, *, is_bot=False, text="test"):
        return {"update_type": "message_created", "timestamp": when * 1000,
                "message": {"sender": {"user_id": int(subject), "is_bot": is_bot},
                            "recipient": {"user_id": int(self.bot), "chat_type": "dialog"},
                            "body": {"mid": mid, "text": text}}}

    def record(self, body):
        return activity.record(self.route, normalize_event(body), body, self.bot)

    def case(self, ident, company, employee, created, completed=None):
        case = "case-" + ident + "-" + str(created)
        with self.store.db(write=True) as db:
            db.execute("INSERT INTO cases VALUES(?,?,?,?,?,?,?)", (case, case, "hash", "{}", "DELIVERY_ACCEPTED", created, created))
            db.execute("INSERT OR IGNORE INTO grants VALUES(?,?,?,0,0,1,0)", (ident, ident, ident))
            db.execute("INSERT INTO admissions VALUES(?,?,?)", (case, ident, ident))
            db.execute("INSERT INTO commercial_cases(case_id,company,employee,bot) VALUES(?,?,?,?)", (case, company, employee,self.bot))
            if completed:
                for revision in (1, 2):
                    report = case + str(revision)
                    db.execute("INSERT INTO reports VALUES(?,?,?,?,?,?,?)", (report,case,revision,"digest",b"pdf","hash",completed))
                    db.execute("INSERT INTO outbox VALUES(?,?,?,'API_ACCEPTED',NULL,NULL,'receipt')", (report,report,ident))
                    db.execute("INSERT INTO audit(case_id,event,reference,occurred) VALUES(?,?,?,?)", (case,"DELIVERY_API_ACCEPTED",report,completed+revision-1))

    def test_metrics_deduplicate_exclude_bot_and_keep_filters_and_periods(self):
        self.record(self.message("old", "101", self.now - 2*86400))
        start = {"update_type": "bot_started", "timestamp": (self.now-600)*1000,
                 "user": {"user_id": 101, "is_bot": False}, "chat_id": 11}
        self.assertTrue(self.record(start))
        self.assertFalse(self.record(start))
        self.assertTrue(self.record(self.message("m1", "101", self.now-590)))
        self.assertTrue(self.record(self.message("m2", "102", self.now-580)))
        self.assertTrue(self.record(self.message("new", "104", self.now-570, text="/start")))
        self.assertFalse(self.record(self.message("out", "90001", self.now-580, is_bot=True)))
        self.assertFalse(self.record(self.message("bot", "105", self.now-580, is_bot=True)))
        self.assertTrue(self.record({"update_type": "message_callback", "timestamp": (self.now-565)*1000,
                                     "callback": {"callback_id": "c", "user": {"user_id": 103, "is_bot": False}}}))
        self.case("101", "1", "1", self.now-500, self.now-400)
        self.case("102", "1", "2", self.now-300)
        self.case("103", "2", "3", self.now-2*86400, self.now-200)
        data = activity.snapshot(self.store, self.bot, self.companies, period="hour")
        self.assertEqual(data["metrics"], {"daily":4,"weekly":4,"monthly":4,"active":4,"interactions":5,
            "new":3,"returning":1,"started":2,"completed":2,"average":0.5,"conversion":50.0,
            "launch_users":2,"completion":50.0})
        self.assertEqual(sum(row[2] for row in data["series"]), 5)
        self.assertEqual(sum(row[4] for row in data["series"]), 2)
        filtered = activity.snapshot(self.store, self.bot, self.companies, company="1", employee="1")
        self.assertEqual(filtered["metrics"]["active"], 1)
        self.assertEqual(filtered["metrics"]["conversion"], 100)
        self.assertEqual(filtered["metrics"]["completion"], 100)
        self.assertEqual(filtered["companies"][0]["members"][0]["last"], self.now-590)
        self.assertEqual(activity.snapshot(self.store,self.bot,self.companies,category="commercial")["metrics"]["active"], 1)
        self.assertEqual(activity.snapshot(self.store,self.bot,self.companies,company="unlinked")["metrics"]["active"], 1)

    def test_historical_recovery_uses_same_key_and_never_recovers_missing_payload(self):
        event = self.message("same", "101", self.now-600, text="irrelevant private material")
        normalized = normalize_event(event)
        legacy = self.root / "legacy.sqlite"
        with sqlite3.connect(legacy) as db:
            db.execute("CREATE TABLE ingress_events(event_key,payload_json,received_at)")
            db.execute("INSERT INTO ingress_events VALUES(?,?,?)", (normalized.event_key,json.dumps(event),"2027-01-15T08:10:00+00:00"))
            db.execute("INSERT INTO ingress_events VALUES('redacted',NULL,'2027-01-15T08:10:00+00:00')")
        from agroscan_v7 import max_pilot
        from agroscan_v7.ingress_bridge import _route_key
        max_pilot.initialize(self.store, "101", self.bot)
        with self.store.db(write=True) as db:
            db.execute("INSERT INTO max_events VALUES(?,?, 'v7',?, 'READY',NULL,NULL,NULL)", (_route_key(self.bot,"same"),"digest",canonical(event)))
        counts = activity.backfill(self.route, legacy, self.store, self.bot)
        self.assertEqual(counts["legacy"] + counts["v7"], 1)
        self.assertEqual(counts["unavailable"], 1)
        self.assertFalse(self.record(event))
        again = activity.backfill(self.route,legacy,self.store,self.bot)
        self.assertEqual(again["legacy"] + again["v7"], 0)
        with self.route.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM max_client_activity").fetchone()[0], 1)
            self.assertNotIn("irrelevant private material", str(tuple(db.execute("SELECT * FROM max_client_activity").fetchone())))

    def test_endpoint_admin_only_and_read_only(self):
        import httpx
        manager = dashboard_crm.Management(httpx.MockTransport(lambda _: httpx.Response(503)))
        crm = commercial.CRM(httpx.MockTransport(lambda _: httpx.Response(503)))
        app = dashboard.create_app(self.store,None,{"a"*32:lifecycle.Actor("one","admin"),
            "b"*32:lifecycle.Actor("two","admin"),"c"*32:lifecycle.Actor("op","operator")},
            management=manager,runtime_crm=crm,bot=self.bot,public_origin="https://dash.test")
        client = TestClient(app,base_url="https://dash.test")
        self.assertEqual(client.get("/api/activity").status_code,401)
        self.assertEqual(client.get("/api/activity",headers={"Authorization":"Bearer "+"c"*32}).status_code,403)
        with patch.object(activity,"directory",return_value=self.companies):
            self.assertEqual(client.get("/api/activity?category=test", headers={"Authorization":"Bearer "+"a"*32}).status_code,200)
            self.assertEqual(client.get("/api/activity?period=bad", headers={"Authorization":"Bearer "+"a"*32}).status_code,422)
