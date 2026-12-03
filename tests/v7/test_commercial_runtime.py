import asyncio
import base64
import hashlib
import json
import os
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from agroscan_v7 import commercial, lifecycle, quality, release, service
from agroscan_v7.fixtures import envelope, synthetic_case
from agroscan_v7.ingress_bridge import MAXForwarder
from agroscan_v7.max_http import API, MAXHTTPTransport
from agroscan_v7.store import Conflict, Store, canonical
from test_commercial import CommercialTests, MockCRM
import test_intelligent_diagnostics as guided
import test_public_budget as public

# unittest discovery should only collect this module's runtime cases.
prepare_approval = CommercialTests.approval
del CommercialTests


class CommercialRuntimeTests(unittest.TestCase):
    def setUp(self):
        source = public.PublicBudgetTests()
        source.setUp()
        self.addCleanup(source.doCleanups)
        source.install()
        self.cfg, self.store, self.now = source.cfg, source.store, source.now
        self.root = self.store.path.parent
        self.bot = "90001"
        self.secret = "offline-commercial-internal-secret"
        self.webhook = "offline-commercial-gateway-secret"
        self.max_token = "offline-max-runtime-token"
        self.crm_token = "a" * 48
        self.origin = "https://isolated-crm.invalid"
        self.sha = "1" * 40
        self.book = guided.catalog_fixture()
        self.crm = MockCRM()
        self.models, self.messages, self.uploads = [], [], []
        self.outputs = guided.control_outputs()
        self.fail_qwen = self.lose_notice = self.revoke_at_upload = False
        self.photos = {
            f"/photo-{i}": (base64.b64decode(photo["base64"]), photo["media_type"])
            for i, photo in enumerate(synthetic_case()["photos"], 1)
        }
        ledger = Store.create(self.root / "route.sqlite")
        self.route = {
            "schema": "agro.v7.max-route/v1", "accept_new_v7": True,
            "legacy_new_events": False, "exclusive_v7": True, "route_db": str(ledger.path),
            "bot": self.bot, "v7_users": ["10001", "10002", "20002"], "legacy_users": [],
            "internal_secret_file": str(self.private("max-secret", self.secret)),
        }
        self.route_path = self.private("max-route.json", canonical(self.route))
        self.crm_doc = {
            "schema": commercial.VERSION, "endpoint": self.origin + commercial.CRM_PATH,
            "token_file": str(self.private("crm-secret", self.crm_token)),
        }
        self.crm_path = self.private("crm-profile.json", canonical(self.crm_doc))
        self.document = {
            "schema": "agro.v7.commercial-runtime/v1", "database_path": str(self.store.path),
            "release": self.sha, "bot": self.bot, "route_profile": str(self.route_path),
            "crm_profile": str(self.crm_path), "crm_origin": self.origin,
        }
        self.profile = self.private("commercial.json", canonical(self.document))
        self.args = SimpleNamespace(db=str(self.store.path), release=self.sha, voice_config=None,
                                    commercial_config=str(self.profile))
        self.env = {
            "AGROSCAN_ACCESS_MODE": "open_beta",
            "AGROSCAN_V7_COMMERCIAL_RUNTIME": "1", "AGROSCAN_V7_DIRECT_MAX": "1",
            "AGROSCAN_V7_PUBLIC_WORKER": "1", "AGROSCAN_V7_AUTO_RELEASE": "0",
            "AGROSCAN_V7_MAX_USER_ID": "10001", "AGROSCAN_V7_MAX_BOT_ID": self.bot,
            "AGROSCAN_V7_BRIDGE_SECRET": self.secret, "AGROSCAN_V7_MAX_BOT_TOKEN": self.max_token,
            "AGROSCAN_V7_QWEN_API_KEY": self.cfg.api_key,
        }
        self.enterContext(patch.dict(os.environ, self.env, clear=True))
        self.enterContext(patch.object(service, "Store", return_value=self.store))
        self.enterContext(patch.object(quality, "load_catalog", return_value=self.book))
        real_create = service.create_app
        self.enterContext(patch.object(service, "create_app",
                                     side_effect=lambda *a, **kw: real_create(*a, **kw, worker_interval=0.01)))
        self.enterContext(patch.object(MAXHTTPTransport, "_wait_for_processing"))
        self.enterContext(patch("httpx.HTTPTransport", side_effect=self.http_transport))
        self.forwarder = MAXForwarder.from_file(self.route_path, self.webhook)
        self.headers = {"X-Max-Bot-Api-Secret": self.webhook}

    def private(self, name, content):
        path = self.root / name
        path.write_text(content)
        path.chmod(0o600)
        return path

    def http_transport(self, *, retries, trust_env=False):
        self.assertEqual(retries, 0)
        self.assertFalse(trust_env)
        return httpx.MockTransport(self.wire)

    def wire(self, request):
        if request.url.host == "isolated-crm.invalid":
            self.assertEqual(request.headers["Authorization"], "Bearer " + self.crm_token)
            self.assertEqual(request.url.path, commercial.CRM_PATH)
            return self.crm.respond(request)
        if str(request.url) == self.cfg.endpoint:
            self.assertEqual(request.headers["Authorization"], "Bearer " + self.cfg.api_key)
            model = json.loads(request.content)["model"]
            self.assertEqual(model, "qwen/qwen4-max")
            self.models.append(request.content)
            if self.fail_qwen:
                raise httpx.ReadTimeout("synthetic Qwen response loss")
            data = envelope(self.outputs[(len(self.models) - 1) % 2],
                            ident=f"synthetic-{len(self.models)}")
            return httpx.Response(200, json={**data, "model": model})
        if request.url.host == "st.max.ru":
            self.assertNotIn("Authorization", request.headers)
            if request.method == "GET":
                photo, mime = self.photos[request.url.path]
                return httpx.Response(200, content=photo, headers={"Content-Type": mime})
            self.uploads.append(request.content)
            if self.revoke_at_upload:
                self.crm.blocked.add("10001")
            return httpx.Response(200, json={"token": "synthetic-pdf-upload-token"})
        self.assertEqual(request.url.host, httpx.URL(API).host)
        self.assertEqual(request.headers["Authorization"], self.max_token)
        if request.url.path == "/uploads":
            return httpx.Response(200, json={"url": "https://st.max.ru/upload"})
        self.assertEqual(request.url.path, "/messages")
        recipient = int(request.url.params["user_id"])
        data = json.loads(request.content)
        self.messages.append((recipient, data))
        if self.lose_notice and "text" in data:
            raise httpx.ReadTimeout("synthetic MAX response loss")
        return httpx.Response(200, json={"message": {
            "recipient": {"user_id": recipient},
            "body": {"mid": "synthetic-message-ack", "attachments": data.get("attachments", [])},
        }})

    def message(self, mid, subject=10001, text=guided.CASE_TEXT, *, photos=True):
        event = json.loads((Path(__file__).parent / "fixtures/max-message.json").read_text())
        m = event["message"]
        m["sender"]["user_id"] = subject
        m["recipient"]["user_id"] = int(self.bot)
        m["body"].update(mid=mid, text=text)
        for attachment in m["body"]["attachments"]:
            attachment["payload"]["url"] = attachment["payload"]["url"].replace(
                "fixtures.invalid", "st.max.ru",
            )
        if not photos:
            m["body"]["attachments"] = []
        return canonical(event).encode()

    def web(self):
        api = service.build_app(self.args)
        client = self.enterContext(TestClient(api))

        def loopback(request):
            response = client.post("/internal/max", headers=dict(request.headers), content=request.content)
            return httpx.Response(response.status_code, content=response.content)

        self.forwarder.transport = httpx.MockTransport(loopback)
        return client

    def forward(self, body, **kwargs):
        return asyncio.run(self.forwarder.forward(body, self.headers, **kwargs))

    def until(self, read, condition):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            value = read()
            if condition(value):
                return value
            time.sleep(0.01)
        self.fail("commercial fixture did not reach expected state")

    def query(self, sql):
        with self.store.db() as db:
            return db.execute(sql).fetchone()

    def deliveries_allowed(self):
        lifecycle.set_hold(self.store, lifecycle.Actor("test", "admin"), "delivery", False)

    def test_scoped_http_pipeline_reaches_crm_with_same_pdf(self):
        self.deliveries_allowed()
        client = self.web()
        body = self.message("commercial-pass", text=guided.CASE_TEXT + "\nПочта user@example.invalid")
        self.assertEqual(client.post("/internal/max", content=body,
                                    headers={"X-Max-Bot-Api-Secret": self.secret}).status_code, 403)
        self.crm.lose_after = "RUNNING"
        self.assertEqual(self.forward(body), "persisted")
        self.assertEqual(self.forward(body), "persisted")
        self.until(lambda: self.query("SELECT error FROM commercial_cases"),
                   lambda row: row and row[0] == "crm_unavailable")
        self.assertEqual((self.crm.charges, len(self.models)), (1, 0))
        self.now[0] += 3
        case = self.until(lambda: self.query("SELECT id,state FROM cases"),
                          lambda x: x and x["state"] == "AWAITING_APPROVAL")["id"]
        self.assertEqual((self.crm.charges, len(self.models), len(self.messages)), (1, 2, 0))
        self.assertNotIn(b"user@example.invalid", b"".join(self.models))
        self.assertNotIn(b"employee-1", b"".join(self.models))
        prepare_approval(self)
        final = self.until(lambda: self.crm.records.get(case),
                           lambda row: row and row["status"] == "DELIVERED")
        pdf = base64.b64decode(final["report"]["pdf_base64"])
        self.assertIn(pdf, self.uploads[0])
        self.assertEqual(final["report"]["sha256"], hashlib.sha256(pdf).hexdigest())
        self.assertEqual((len(self.uploads), len(self.messages), self.crm.charges), (1, 1, 1))
        self.assertEqual(self.query("SELECT actor FROM decisions")[0], release.ACTOR)
        self.assertTrue(client.get("/health").json()["commercial_executor"])

    def test_clarify_respects_hold_and_accepts_only_original_employee(self):
        self.web()
        self.forward(self.message("intake-clarify", text="/case", photos=False))
        row = self.until(lambda: self.query("SELECT case_id,state FROM clarification_outbox"),
                         lambda row: row and row["state"] == "READY")
        case = row["case_id"]
        self.assertEqual((self.crm.charges, self.models, self.messages), (0, [], []))
        self.deliveries_allowed()
        self.until(lambda: self.query("SELECT state FROM clarification_outbox"),
                   lambda row: row and row[0] == "API_ACK")
        self.assertIn(f"/supplement {case}", self.messages[0][1]["text"])
        supplement = f"/supplement {case}\n{guided.CASE_TEXT}"
        with self.assertRaisesRegex(Conflict, "v7_ingress_retry_required"):
            self.forward(self.message("foreign-supplement", subject=20002, text=supplement))
        self.assertEqual(self.forward(self.message("owned-supplement", text=supplement)), "persisted")
        self.until(lambda: self.query("SELECT id,state FROM cases"),
                   lambda row: row and row["state"] == "AWAITING_APPROVAL")
        self.assertEqual(self.query("SELECT count(*) FROM cases")[0], 1)
        self.assertEqual(self.query("SELECT max(revision) FROM intake_revisions")[0], 2)
        self.assertEqual((self.crm.charges, len(self.models), len(self.messages)), (1, 2, 1))

    def test_hold_replay_rollback_and_no_provider_fallback(self):
        self.fail_qwen = self.lose_notice = True
        self.deliveries_allowed()
        self.web()
        sample = self.message("qwen-loss")
        self.assertEqual(self.forward(sample), "persisted")
        self.until(lambda: self.query("SELECT state FROM clarification_outbox"),
                   lambda row: row and row[0] == "UNKNOWN")
        self.assertEqual(self.query("SELECT state FROM cases")[0], "UNKNOWN_PROVIDER_OUTCOME")
        self.until(lambda: len(self.messages), lambda count: count == 1)
        self.assertEqual((len(self.models), self.crm.charges, self.uploads), (1, 1, []))
        self.assertEqual(self.forward(sample), "persisted")
        self.route["accept_new_v7"] = False
        self.route_path.write_text(canonical(self.route))
        self.forwarder.bridge.enabled = False
        with self.assertRaisesRegex(Conflict, "v7_ingress_paused"):
            self.forward(self.message("new-after-pause"))
        with self.assertRaisesRegex(Conflict, "legacy_ingress_paused"):
            self.forward(self.message("legacy-case"), legacy_owned=True)
        self.assertEqual(self.forward(sample), "persisted")
        self.assertEqual((len(self.models), len(self.messages)), (1, 1))

    def test_revocation_after_upload_stops_pdf_and_crm_report(self):
        self.revoke_at_upload = True
        self.deliveries_allowed()
        prepare_approval(self)
        self.web()
        self.forward(self.message("revoke-at-upload"))
        row = self.until(lambda: self.query("SELECT id,state FROM cases"),
                         lambda row: row and row["state"] == "UNKNOWN_DELIVERY_OUTCOME")
        self.assertEqual((len(self.uploads), self.messages, self.crm.charges), (1, [], 1))
        self.assertNotIn("report", self.crm.records[row["id"]])
        self.assertEqual(self.query("SELECT state FROM outbox")[0], "UNKNOWN")

    def test_origin_requires_exact_opt_in_and_disallows_rebinding(self):
        for origin in ("http://isolated-crm.invalid", "https://isolated-crm.invalid:443",
                       "https://isolated-crm.invalid/", "https://user@isolated-crm.invalid",
                       "https://unexpected.invalid", "https://isolated-crm.invalid?other"):
            with self.subTest(origin=origin):
                self.profile.write_text(canonical({**self.document, "crm_origin": origin}))
                with self.assertRaisesRegex(Conflict, "crm_profile_invalid"):
                    service.build_app(self.args)
        self.profile.write_text(canonical(self.document))
        service.build_app(self.args)
        replacement = "https://other.invalid"
        self.crm_path.write_text(canonical({**self.crm_doc, "endpoint": replacement + commercial.CRM_PATH}))
        self.profile.write_text(canonical({**self.document, "crm_origin": replacement}))
        with self.assertRaisesRegex(Conflict, "scope_changed"):
            service.build_app(self.args)

    def test_profile_is_off_by_default_and_rejects_legacy_route(self):
        with patch.dict(os.environ, {
            "AGROSCAN_V7_COMMERCIAL_RUNTIME": "0", "AGROSCAN_V7_DIRECT_MAX": "0",
            "AGROSCAN_V7_PUBLIC_WORKER": "0",
        }):
            with self.assertRaisesRegex(Conflict, "explicit_commercial_profile_required"):
                service.build_app(self.args)
            closed = TestClient(service.build_app(SimpleNamespace(**{
                **vars(self.args), "commercial_config": None,
            })))
            self.assertEqual(closed.post("/internal/max", json={}).status_code, 503)
            self.assertFalse(closed.get("/health").json()["commercial_executor"])
        for setting in ({"exclusive_v7": False}, {"accept_new_v7": False}, {"bot": "90002"}):
            self.route_path.write_text(canonical({**self.route, **setting}))
            with self.assertRaisesRegex(Conflict, "commercial_profile_invalid"):
                service.build_app(self.args)
