from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agroscan_v7 import commercial, dashboard, dashboard_crm, lifecycle, unsubmitted_evidence
from agroscan_v7.store import Conflict


class DashboardManagementTests(unittest.TestCase):
    def test_company_card_separates_crm_access_from_v7_route(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE grants(identity TEXT,revoked INTEGER)")
        db.execute("INSERT INTO grants VALUES('10003',1)")
        policy = SimpleNamespace(scope="closed_pilot", expires=200)
        company = {"id": 7, "enabled": True}
        members = [
            {"max_user": "10001", "active": True},
            {"max_user": "10002", "active": True},
            {"max_user": "10003", "active": True},
            {"max_user": "10004", "active": False},
            {"max_user": None, "active": True},
        ]
        with patch.object(dashboard_crm.closed_pilot, "members_for", return_value={"10001": "7", "10002": "8"}):
            routed = dashboard_crm.member_routes(db, policy, 100, company, members)
            self.assertEqual([row["v7_route"] for row in routed],
                             ["routed", "not_routed", "local_block", "crm_disabled", "no_max"])
            expired = dashboard_crm.member_routes(db, policy, 200, company, members[:1])
            self.assertEqual(expired[0]["v7_route"], "expired")
        self.assertNotIn("v7_route", members[0])

    def test_management_is_admin_only_and_makes_no_request_for_invalid_parameters(self):
        requests = []
        service = dashboard_crm.Management(httpx.MockTransport(
            lambda request: requests.append(request) or httpx.Response(200, json={
                "schema": dashboard_crm.Management.schema, "company": "1",
            })
        ))
        actor = lifecycle.Actor("operator", "operator")
        with self.assertRaises(Conflict):
            service.request(actor, "90001", {"action": "directory"})
        actor = lifecycle.Actor("owner-one", "admin")
        with self.assertRaises(Conflict):
            service.request(actor, "90001", {"action": "directory", "actor": "another-owner"})
        with self.assertRaises(Conflict):
            service.request(actor, "90001", {"action": "confirm_payment", "company": "1",
                                               "payment": "1", "received": True})
        self.assertEqual(requests, [])
        request = {"action": "confirm_payment", "company": "1", "payment": "1",
                   "received": True, "request_id": "a" * 32}
        self.assertEqual(service.request(actor, "90001", request)["company"], "1")
        self.assertEqual(requests[0].url.path, "/api/agroscan-admin-v1.php")
        self.assertEqual(json.loads(requests[0].content)["actor"], actor.name)

    def test_protected_dashboard_needs_two_distinct_owners_and_exact_https_origin(self):
        manager = dashboard_crm.Management(httpx.MockTransport(lambda _: httpx.Response(503)))
        crm = commercial.CRM(httpx.MockTransport(lambda _: httpx.Response(503)))
        first = lifecycle.Actor("owner-one", "admin")
        second = lifecycle.Actor("owner-two", "admin")
        supplied = {"management": manager, "runtime_crm": crm, "bot": "90001"}
        for configured in ({32 * "a": first}, {32 * "a": first, 32 * "b": first}):
            with self.assertRaises(ValueError):
                dashboard.create_app(None, None, configured, public_origin="https://dash.test", **supplied)
        keys = {32 * "a": first, 32 * "b": second}
        with self.assertRaises(ValueError):
            dashboard.create_app(None, None, keys, public_origin="http://dash.test", **supplied)
        app = dashboard.create_app(None, None, keys, public_origin="https://dash.test", **supplied)
        self.assertEqual(TestClient(app, base_url="http://dash.test").get("/").status_code, 403)
        self.assertEqual(TestClient(app, base_url="https://other.test").get("/").status_code, 403)
        response = TestClient(app, base_url="https://dash.test").get("/")
        self.assertIn("script-src 'self';", response.headers["content-security-policy"])
        self.assertIn("max-age=", response.headers["strict-transport-security"])

        parent = FastAPI()
        parent.mount("/dashboard-v7", app)
        mounted = TestClient(parent, base_url="https://dash.test")
        self.assertIn('src="dashboard.js"', mounted.get("/dashboard-v7/").text)
        self.assertEqual(mounted.get("/dashboard-v7/dashboard.js").status_code, 200)
        self.assertEqual(mounted.get("/dashboard-v7/api/clients").status_code, 401)
        self.assertEqual(mounted.post("/dashboard-v7/api/clients", json={"action": "directory"},
                                      headers={"Authorization": "Bearer " + 32 * "a",
                                               "Origin": "https://bad.test"}).status_code, 403)

    def test_unknown_reserved_and_unreconciled_are_not_confirmed_or_subtracted(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        db = sqlite3.connect(Path(folder.name) / "finance.sqlite")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE cases(id TEXT,state TEXT);
            CREATE TABLE jobs(id TEXT,case_id TEXT,stage TEXT,cycle INT,tracked_dispatch INT);
            CREATE TABLE commercial_cases(case_id TEXT,company TEXT);
            CREATE TABLE provider_calls(job_id TEXT,attempt_id TEXT,provider TEXT,model TEXT,currency TEXT,scope TEXT,
                                        pricing_version TEXT,reserved_micro INT);
            CREATE TABLE dispatch_receipts(job_id TEXT);
            CREATE TABLE provider_metadata(job_id TEXT,document TEXT);
            CREATE TABLE call_settlements(job_id TEXT,status TEXT,actual_micro INT,provider_id TEXT,
                                         input_tokens INT,output_tokens INT,category TEXT);
            INSERT INTO cases VALUES('case-a','DELIVERY_ACCEPTED'),('case-b','QUALITY_HOLD'),('case-c','RECEIVED');
            INSERT INTO jobs VALUES('a','case-a','OBSERVING',0,1),('b','case-b','REASONING',0,1),
                                   ('c','case-c','OBSERVING',0,1);
            INSERT INTO commercial_cases VALUES('case-a','1'),('case-b','2'),('case-c','2');
            INSERT INTO provider_calls SELECT id,'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb','proxyapi','qwen/qwen4-max','RUB','closed_pilot',
                'proxyapi-qwen4-max-rub',20000 FROM jobs;
            INSERT INTO dispatch_receipts VALUES('a');
            INSERT INTO call_settlements VALUES('a','REPORTED',7500,'proof-a',10,5,'success');
            INSERT INTO call_settlements VALUES('b','UNKNOWN',NULL,NULL,NULL,NULL,'worker_interrupted');
        """)
        db.execute("INSERT INTO provider_metadata VALUES('a',?)", (json.dumps({
            "request_id": "proof-a", "reported_model": "qwen/qwen4-max",
            "usage": {"input_tokens": 10, "output_tokens": 5, "cached_input_tokens": 5},
        }),))

        @contextmanager
        def connection():
            yield db

        store = SimpleNamespace(db=connection)
        policy = SimpleNamespace(scope="closed_pilot", global_micro=100_000)
        with patch.object(dashboard_crm.budget, "policy_for", return_value=policy):
            data = dashboard_crm.financial_view(store, balance={"limit_micro": 100_000, "used_micro": 6075,
                                                              "remaining_micro": 93_925})
            self.assertEqual(data["totals"]["confirmed_micro"], 6075)
            self.assertEqual(data["totals"]["unknown_micro"], 20_000)
            self.assertEqual(data["totals"]["reserved_micro"], 20_000)
            self.assertFalse(data["fully_reconciled"])
            self.assertIsNone(data["confirmed_average_micro"])
            denied = dashboard_crm.financial_view(store, company="1")
            self.assertEqual(denied["totals"]["reported_unreconciled_micro"], 6075)
            self.assertEqual(denied["totals"]["confirmed_micro"], 0)
            self.assertEqual(set(denied["by_case"]), {"case-a"})
            db.execute("CREATE TABLE unsubmitted_proofs(job_id TEXT,proof_sha256 TEXT)")
            digest = unsubmitted_evidence.proof_digest(db, "b")
            db.execute("INSERT INTO unsubmitted_proofs VALUES('b',?)", (digest,))
            voided = dashboard_crm.financial_view(store, company="2")
            self.assertEqual(voided["totals"]["voided_calls"], 1)
            self.assertEqual(voided["totals"]["unknown_micro"], 0)
            self.assertEqual(voided["totals"]["reserved_micro"], 20_000)
            self.assertFalse(voided["proof_verification_failed"])
            receipt = Path(folder.name) / "response-diagnostics" / ("b" * 32 + ".receipt.json")
            receipt.parent.mkdir()
            receipt.write_text("{}")
            disputed = dashboard_crm.financial_view(store, company="2")
            self.assertTrue(disputed["proof_verification_failed"])
            self.assertEqual(disputed["totals"]["voided_calls"], 0)
            self.assertEqual(disputed["totals"]["unknown_micro"], 20_000)


if __name__ == "__main__":
    unittest.main()
