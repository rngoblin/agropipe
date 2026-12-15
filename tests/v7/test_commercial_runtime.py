import asyncio
import base64
import hashlib
import hmac
import json
import os
import time
import unittest
from contextlib import ExitStack
from dataclasses import asdict, replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from io import BytesIO
from PIL import Image, ImageOps
from pypdf import PdfReader

from agroscan_v7 import budget, closed_e2e, closed_pilot, commercial, lifecycle, quality, release, safe_report, service, texts
from agroscan_v7.fixtures import envelope, synthetic_case
from agroscan_v7.ingress_bridge import MAXForwarder
from agroscan_v7.max_adapter import MAXAdapter
from agroscan_v7.max_http import API, MAXHTTPTransport
from agroscan_v7.store import Conflict, Store, canonical
from test_commercial import CommercialTests, MockCRM
import test_intelligent_diagnostics as guided
import test_public_budget as public

# unittest discovery should only collect this module's runtime cases.
prepare_approval = CommercialTests.approval
del CommercialTests


def includes_pdf(message):
    return any(item["type"] == "file" for item in message.get("attachments", ()))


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
        self.reply_by_stage = False
        self.cached_input_tokens = 0
        self.attachment_failure = False
        self.fail_qwen = self.lose_notice = self.revoke_at_upload = False
        self.photos = {
            f"/photo-{i}": (base64.b64decode(photo["base64"]), photo["media_type"])
            for i, photo in enumerate(synthetic_case()["photos"], 1)
        }
        self.upload_host = "st.max.ru"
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
            body = json.loads(request.content)
            model = body["model"]
            self.assertEqual(model, "qwen/qwen4-max")
            self.models.append(request.content)
            if self.fail_qwen:
                raise httpx.ReadTimeout("synthetic Qwen response loss")
            index = (len(self.models) - 1) % 2
            if self.reply_by_stage:
                index = int(not any(item["type"] == "image_url" for item in body["messages"][1]["content"]))
            data = envelope(self.outputs[index],
                            ident=f"synthetic-{len(self.models)}")
            data["usage"]["prompt_tokens_details"] = {"cached_tokens": self.cached_input_tokens}
            return httpx.Response(200, json={**data, "model": model})
        if request.url.host in ("st.max.ru", "i.oneme.ru", "fu.oneme.ru"):
            self.assertNotIn("Authorization", request.headers)
            if request.method == "GET":
                if self.attachment_failure:
                    return httpx.Response(404)
                photo, mime = self.photos[request.url.path]
                return httpx.Response(200, content=photo, headers={"Content-Type": mime})
            self.assertEqual(request.url.host, self.upload_host)
            self.uploads.append(request.content)
            if self.revoke_at_upload:
                self.crm.blocked.add("10001")
            return httpx.Response(200, json={"token": "synthetic-pdf-upload-token"})
        self.assertEqual(request.url.host, httpx.URL(API).host)
        self.assertEqual(request.headers["Authorization"], self.max_token)
        if request.url.path == "/uploads":
            return httpx.Response(200, json={"url": "https://" + self.upload_host + "/upload"})
        self.assertEqual(request.url.path, "/messages")
        recipient = int(request.url.params["user_id"])
        data = json.loads(request.content)
        self.messages.append((recipient, data))
        if self.lose_notice and "text" in data:
            raise httpx.ReadTimeout("synthetic MAX response loss")
        return httpx.Response(200, json={"message": {
            "recipient": {"user_id": recipient},
            "body": {"mid": f"mid.{len(self.messages):032x}", "attachments": data.get("attachments", [])},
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

    def web(self, context=None):
        api = service.build_app(self.args)
        client = context.enter_context(TestClient(api)) if context else self.enterContext(TestClient(api))

        def loopback(request):
            response = client.post("/internal/max", headers=dict(request.headers), content=request.content)
            return httpx.Response(response.status_code, content=response.content)

        self.forwarder.transport = httpx.MockTransport(loopback)
        return client

    def forward(self, body, **kwargs):
        return asyncio.run(self.forwarder.forward(body, self.headers, **kwargs))

    def until(self, read, condition, *, timeout=20):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = read()
            if condition(value):
                return value
            time.sleep(0.05)
        case = self.query("SELECT state FROM cases")
        event = self.query("SELECT state FROM max_events ORDER BY rowid DESC LIMIT 1")
        self.fail(f"commercial fixture timed out: case={case[0] if case else None}, "
                  f"event={event[0] if event else None}, model_calls={len(self.models)}")

    def query(self, sql, args=()):
        with self.store.db() as db:
            return db.execute(sql, args).fetchone()

    def deliveries_allowed(self):
        lifecycle.set_hold(self.store, lifecycle.Actor("test", "admin"), "delivery", False)

    def use_crm_roster(self):
        self.route.update(admission_mode="crm", v7_users=[])
        self.route_path.write_text(canonical(self.route))
        self.forwarder = MAXForwarder.from_file(self.route_path, self.webhook)

    def prepare_closed(self, *, change=None, limit=250_000_000, iterative=False, doc_change=None):
        fresh = Store.create(self.root / "closed.sqlite", now=lambda: self.now[0])
        actor = lifecycle.Actor("test", "admin")
        for hold in ("inference", "delivery"):
            lifecycle.set_hold(fresh, actor, hold, True)
        policy = budget.BudgetPolicy(
            self.cfg.digest, expires=3000, global_micro=limit, daily_micro=limit,
            request_micro=40_000_000, case_micro=220_000_000 if iterative else 160_000_000,
            max_calls=6 if iterative else 4,
            budget_id=budget.ITERATIVE_E2E_BUDGET_ID if iterative else "legacy-offline",
            input_rate=300_000_000, output_rate=900_000_000, provider="proxyapi",
            model=self.cfg.model, currency="RUB", scope="closed_e2e", database_path=str(fresh.path),
            template_sha256=budget.template_digest(), external_headroom_micro=limit,
            evidence_expires=3100, maximum_exposure_verified=True,
            approval_reference="synthetic approval", permission_reference="synthetic one-time limit",
            exposure_review_reference="synthetic isolated key",
        )
        document = {
            "schema": closed_e2e.ITERATIVE_AUTHORITY if iterative else closed_e2e.STANDARD_AUTHORITY,
            "policy": asdict(policy),
            "bot": self.bot, "recipient": "10001", "crm_origin": self.origin,
            "key_sha256": hashlib.sha256(self.cfg.api_key.encode()).hexdigest(),
        }
        if doc_change:
            doc_change(document)
        path = self.private("closed-authority.json", canonical(document))

        def balance(_key, *, timeout):
            with fresh.db() as db:
                estimate, calls = db.execute(
                    "SELECT coalesce(sum(actual_micro),0),count(*) FROM call_settlements"
                ).fetchone()
            used = estimate - calls * self.cached_input_tokens * 285
            return {"source": "authenticated_balance", "limit_micro": limit, "used_micro": used,
                    "remaining_micro": limit - used}

        reported = self.enterContext(patch("agroscan_v7.proxyapi_balance.inspect", side_effect=change or balance))
        closed_e2e.install(fresh, path, hashlib.sha256(path.read_bytes()).hexdigest(), self.cfg)
        self.assertEqual(lifecycle.controls(fresh), {"inference_hold": 1, "delivery_hold": 1})
        self.assertFalse(service.public_authority_ready(fresh))
        self.assertTrue(service.public_authority_ready(fresh, closed_e2e=True))
        self.store = fresh
        self.args.db, self.args.closed_e2e = str(fresh.path), True
        service.Store.return_value = fresh
        self.document["database_path"] = str(fresh.path)
        self.profile.write_text(canonical(self.document))
        self.route.update(v7_users=["10001"], admission_mode="allowlist")
        self.route_path.write_text(canonical(self.route))
        self.forwarder = MAXForwarder.from_file(self.route_path, self.webhook)
        return reported

    def prepare_invited(self):
        self.store = Store.create(self.root / "invited.sqlite", now=lambda: self.now[0])
        service.Store.return_value = self.store
        self.args.db, self.args.closed_pilot = str(self.store.path), True
        self.document["database_path"] = str(self.store.path)
        self.profile.write_text(canonical(self.document))
        self.route["v7_users"] = ["10001"]
        self.route_path.write_text(canonical(self.route))
        self.private("historical-v7-routes.json", canonical({"bot": self.bot, "routes": {}}))
        admin = lifecycle.Actor("test", "admin")
        for hold in ("inference", "delivery"):
            lifecycle.set_hold(self.store, admin, hold, True)
        limit = budget.PILOT_LIMIT_MICRO
        expiry = int(self.store.now()) + closed_pilot.DURATION
        policy = budget.BudgetPolicy(self.cfg.digest, expiry, global_micro=limit, daily_micro=limit,
            request_micro=34_000_000, case_micro=203_000_000, max_calls=6, input_rate=300_000_000,
            output_rate=900_000_000, provider="proxyapi", model=self.cfg.model, currency="RUB",
            scope="closed_pilot", budget_id="fixture-pilot", database_path=str(self.store.path),
            template_sha256=budget.template_digest(), external_headroom_micro=limit,
            evidence_expires=expiry, maximum_exposure_verified=True, approval_reference="fixture",
            permission_reference="fixture", exposure_review_reference="fixture")
        authority = {"schema": closed_pilot.VERSION, "policy": asdict(policy), "bot": self.bot,
                     "members": {"10001": "org-a"}, "crm_origin": self.origin,
                     "key_sha256": hashlib.sha256(self.cfg.api_key.encode()).hexdigest()}

        def balance(_key, *, timeout):
            used = self.query("SELECT coalesce(sum(actual_micro),0) FROM call_settlements")[0]
            return {"source": "authenticated_balance", "limit_micro": limit, "used_micro": used,
                    "remaining_micro": limit - used}

        self.enterContext(patch("agroscan_v7.proxyapi_balance.inspect", side_effect=balance))
        path = self.private("pilot-authority.json", canonical(authority))
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        with patch("agroscan_v7.proxyapi_balance.inspect", return_value={
            "source": "authenticated_balance", "limit_micro": 250_000_000,
            "used_micro": 0, "remaining_micro": 250_000_000,
        }), self.assertRaisesRegex(budget.FinancialHold, "provider_budget_unconfirmed"):
            closed_pilot.install(self.store, path, digest, self.cfg)
        self.assertIsNone(self.query("SELECT name FROM sqlite_master WHERE name='closed_pilot_authority'"))
        closed_pilot.install(self.store, path, digest, self.cfg)

        self.forwarder = MAXForwarder.from_file(self.route_path, self.webhook)
        return admin, limit, expiry, policy

    def test_technical_status_in_max_is_read_only_scoped_and_revocable(self):
        admin, _, _, _ = self.prepare_invited()
        path = self.private("approved-members.json", canonical({"20002": "org-b"}))
        members = closed_pilot.extend_roster(self.store, admin, path,
                                             hashlib.sha256(path.read_bytes()).hexdigest(), self.crm_path)
        self.route["v7_users"] = sorted(members)
        self.route_path.write_text(canonical(self.route))
        self.forwarder = MAXForwarder.from_file(self.route_path, self.webhook)
        self.args.technical_profile = self.private("technical-recipient", "10001")
        self.web()
        lifecycle.set_hold(self.store, admin, "inference", False)
        self.deliveries_allowed()

        def request(mid, user):
            event = self.message(mid, subject=user, text="/v7_status", photos=False)
            self.assertEqual(self.forward(event), "persisted")
            self.assertEqual(self.forward(event), "persisted")
            state = self.until(
                lambda: self.query("SELECT q.kind,q.message,q.state FROM max_dialogue_replies q "
                                   "JOIN max_events e USING(event_key) WHERE json_extract(e.raw, "
                                   "'$.message.body.mid')=?", (mid,)),
                lambda row: row and row["state"] == "API_ACK",
            )
            return state["kind"], state["message"]

        other = self.message("other-private-case", subject=20002, text="/case", photos=False)
        self.assertEqual(self.forward(other), "persisted")
        self.until(lambda: self.query("SELECT count(*) FROM admissions WHERE identity='20002'")[0],
                   lambda n: n == 1)
        self.assertEqual(request("tech-empty", 10001),
                         ("technical_status", f"V7 · ревизия {self.sha[:7]}\nУ этого аккаунта пока нет обращений."))
        self.assertEqual(request("tech-denied", 20002)[0], "invalid_message")
        own = self.message("own-private-case", subject=10001, text="/case", photos=False)
        self.assertEqual(self.forward(own), "persisted")
        self.until(lambda: self.query("SELECT count(*) FROM admissions WHERE identity='10001'")[0],
                   lambda n: n == 1)
        own_case = self.query("SELECT case_id FROM admissions WHERE identity='10001'")[0]
        other_case = self.query("SELECT case_id FROM admissions WHERE identity='20002'")[0]
        kind, message = request("tech-own", 10001)
        self.assertEqual(kind, "technical_status")
        self.assertIn("INTAKE_CLARIFY", message)
        self.assertEqual(message.count("квота "), 1)
        self.assertNotIn(own_case, message)
        self.assertNotIn(other_case, message)
        self.args.technical_profile.unlink()
        self.assertEqual(request("tech-revoked", 10001)[0], "invalid_message")
        self.assertEqual(self.query("SELECT count(*) FROM cases")[0], 2)
        self.assertEqual((self.crm.charges, len(self.models)), (0, 0))

    def test_finance_dashboard_owner_window_requires_confirmation_and_fresh_balance(self):
        from agroscan_v7 import dashboard, dashboard_crm, dashboard_routes, pilot_finance
        from agroscan_v7.pilot_hook import Pilot
        from webhook_ingress import normalize_event

        first, limit, expiry, _ = self.prepare_invited()
        # The managed worker can start held after expiry, for the owners to renew.
        self.now[0] = expiry + 1
        self.crm.expiry = expiry + 7200
        self.assertFalse(service.public_authority_ready(self.store, closed_pilot=True))
        self.assertTrue(service.public_authority_ready(self.store, closed_pilot=True, manage_finance=True))
        self.route.update(dashboard_admission=True)
        self.route_path.write_text(canonical(self.route))
        self.args.manage_finance = True
        worker = self.web()
        self.until(lambda: worker.get("/health").json(), lambda health: health["status"] == "ready")
        self.assertTrue(worker.get("/health").json()["financial_hold"])
        pilot_finance.tick(self.store, self.cfg)
        dashboard_routes.publish(Store(self.route["route_db"]), "20002", "org-b")
        edge = self.private("edge.json", canonical({**self.route, "accept_new_v7": False,
                            "exclusive_v7": False, "legacy_new_events": True}))
        guard = Pilot(edge, self.webhook, closed_pilot=True, dashboard_finance=True)
        self.assertFalse(guard.arm.exists())
        health_available = True

        def loopback(request):
            if request.url.path == "/health":
                if not health_available:
                    raise httpx.ConnectError("worker unavailable")
                response = worker.get("/health")
            else:
                response = worker.post("/internal/max", headers=dict(request.headers), content=request.content)
            return httpx.Response(response.status_code, content=response.content)

        guard.target.transport = httpx.MockTransport(loopback)

        def send(mid, command=None):
            raw = self.message(mid, subject=20002, **({"text": command, "photos": False} if command else {}))
            return asyncio.run(guard.forward(raw, self.headers, normalize_event(json.loads(raw)), None))

        with self.assertRaisesRegex(Conflict, "v7_ingress_paused"):
            send("photo-before-dashboard-start")
        self.assertEqual(send("menu-before-dashboard-start", "Начать диагностику"), "persisted")
        self.until(lambda: len(self.messages), lambda n: n == 1)
        self.assertEqual(self.messages[-1][1]["text"], texts.TEXT["navigation_paused"])
        keys = {"a"*48: first, "b"*48: lifecycle.Actor("partner", "admin"),
                "c"*48: lifecycle.Actor("operator", "operator")}
        offline = httpx.MockTransport(lambda request: self.fail("Unexpected CRM or inference"))
        panel = TestClient(dashboard.create_app(
            self.store, None, keys, bot=self.bot, public_origin="https://dash.test",
            runtime_crm=commercial.CRM(offline), management=dashboard_crm.Management(offline),
            recovery_config=self.cfg,
        ), base_url="https://dash.test")

        def mutate(actor, action, revision, **fields):
            return panel.post("/api/finance", json={"action": action, "revision": revision, **fields},
                              headers={"Authorization": "Bearer " + actor * 48})

        self.assertEqual(mutate("c", "pause", 0, confirm=True).status_code, 403)
        self.assertEqual(mutate("a", "start", 0).status_code, 409)
        proposed = {"rubles": "70.00", "expires": expiry + 3600, "confirm": True}
        excess = mutate("a", "configure", 0, **{**proposed, "rubles": "6100.01"})
        self.assertEqual(excess.json()["error"], "finance_invalid_terms")
        receipt = mutate("a", "configure", 0, **proposed)
        self.assertEqual(receipt.status_code, 200, receipt.text)
        self.assertEqual(receipt.json()["limit_micro"], 70_000_000)
        self.assertEqual(self.query("SELECT inference_hold,delivery_hold FROM controls")[:], (1, 1))
        with patch("agroscan_v7.proxyapi_balance.inspect", return_value={
                "source": "authenticated_balance", "limit_micro": limit, "used_micro": 1,
                "remaining_micro": limit - 1}):
            failed = mutate("b", "start", 1, confirm=True)
        self.assertEqual(failed.json()["error"], "finance_balance_mismatch")
        self.assertEqual(self.query("SELECT inference_hold,delivery_hold FROM controls")[:], (1, 1))
        started = mutate("b", "start", 1, confirm=True)
        self.assertEqual(started.status_code, 200, started.text)
        self.assertTrue(started.json()["active"])
        self.assertTrue(worker.get("/health").json()["dashboard_intake_open"])
        self.assertEqual(send("menu-after-dashboard-start", "Начать диагностику"), "persisted")
        self.until(lambda: len(self.messages), lambda n: n == 2)
        self.assertEqual(self.messages[-1][1]["text"], texts.TEXT["start_new"])
        with self.store.db() as db:
            self.assertEqual(closed_pilot.members_for(db)["20002"], "org-b")
        self.assertEqual(self.query("SELECT count(*) FROM cases")[0], 0)
        health_available = False
        with self.assertRaisesRegex(Conflict, "v7_ingress_paused"):
            send("photo-while-worker-unavailable")
        self.assertEqual(send("access-while-worker-unavailable", "Мой доступ"), "persisted")
        health_available = True
        self.assertEqual(mutate("a", "pause", 1, confirm=True).json()["error"], "finance_stale_revision")
        # A pause can arrive between durable webhook acceptance and work.
        with patch.object(MAXAdapter, "receive", side_effect=Conflict("pilot_paused")):
            self.assertEqual(send("photo-during-dashboard-window"), "persisted")
            self.until(lambda: self.query("SELECT state,deadline FROM max_events WHERE raw LIKE ?",
                                          ("%photo-during-dashboard-window%",)),
                       lambda row: row and row[0] == "READY" and row[1] is not None)
            self.assertEqual(mutate("a", "pause", 2, confirm=True).status_code, 200)
        self.assertFalse(worker.get("/health").json()["dashboard_intake_open"])
        # An old marker must have no authority over the managed worker.
        self.private("pilot-until", str(int(time.time()) + 3600))
        with self.assertRaisesRegex(Conflict, "v7_ingress_paused"):
            send("photo-after-dashboard-pause")
        renewal = mutate("b", "extend", 3, **{**proposed, "expires": expiry + 7200})
        self.assertEqual(renewal.status_code, 200, renewal.text)
        self.assertFalse(renewal.json()["active"])
        self.assertEqual(self.query("SELECT actor FROM admin_audit WHERE action='FINANCE_STARTED'")[0], "partner")
        self.assertEqual(self.query("SELECT actor FROM admin_audit WHERE action='FINANCE_PAUSED'")[0], "test")
        self.assertEqual(self.query("SELECT inference_hold,delivery_hold FROM controls")[:], (1, 1))
        self.assertEqual(self.models, [])

    def test_managed_finance_checks_rounds_and_latches_expiry(self):
        from agroscan_v7 import pilot_finance

        admin, _, _, policy = self.prepare_invited()
        pilot_finance.install(self.store, self.cfg)
        pilot_finance.tick(self.store, self.cfg)
        expires = int(self.now[0]) + 1200
        data = {"action": "configure", "revision": 0, "confirm": True, "rubles": "50", "expires": expires}
        pilot_finance.command(self.store, admin, self.cfg, data)
        pilot_finance.command(self.store, admin, self.cfg, {"action": "start", "revision": 1, "confirm": True})
        with self.store.db() as db:
            with self.assertRaisesRegex(budget.FinancialHold, "finance_budget_exhausted"):
                budget.round_capacity(db, policy, self.cfg, "case", 2, self.now[0])
            self.assertGreater(budget.round_capacity(db, policy, self.cfg, "case", 1, self.now[0]), 0)
        self.now[0] = expires
        with self.store.db() as db, self.assertRaisesRegex(budget.FinancialHold, "finance_expired"):
            pilot_finance.require_active(db, self.now[0])
        pilot_finance.tick(self.store, self.cfg)
        self.assertEqual(self.query("SELECT inference_hold,delivery_hold FROM controls")[:], (1, 1))
        self.assertEqual(self.query("SELECT reference FROM admin_audit WHERE action='FINANCE_AUTO_PAUSED'")[0],
                         "finance_expired")
        pilot_finance.command(self.store, admin, self.cfg, {
            "action": "extend", "revision": 3, "confirm": True, "rubles": "50", "expires": expires + 1200,
        })
        pilot_finance.command(self.store, admin, self.cfg, {"action": "start", "revision": 4, "confirm": True})
        self.now[0] += 6
        with patch.object(pilot_finance, "_exposure", return_value=(50_000_000, False, False)):
            pilot_finance.tick(self.store, self.cfg)
        self.assertEqual(self.query("SELECT inference_hold,delivery_hold FROM controls")[:], (1, 1))
        self.assertEqual(self.query(
            "SELECT reference FROM admin_audit WHERE action='FINANCE_AUTO_PAUSED' ORDER BY seq DESC")[0],
            "finance_budget_exhausted")
        self.assertEqual(self.models, [])

    def test_verified_contact_routes_to_crm_before_financial_admission(self):
        from agroscan_v7 import dashboard_routes
        from agroscan_v7.pilot_hook import Pilot
        from webhook_ingress import normalize_event

        admin, _, _, _ = self.prepare_invited()
        dashboard_routes.publish(Store(self.route["route_db"]), "10001", "org-a")
        self.route.update(dashboard_admission=True, v7_users=[])
        self.route_path.write_text(canonical(self.route))
        edge = self.private("edge.json", canonical({**self.route, "accept_new_v7": False,
                            "exclusive_v7": False, "legacy_new_events": True}))
        guard = Pilot(edge, self.webhook, closed_pilot=True)
        self.assertFalse(guard._open())
        self.assertEqual(self.query("SELECT inference_hold,delivery_hold FROM controls")[:], (1, 1))
        signed = "BEGIN:VCARD\r\nVERSION:3.0\r\nTEL;TYPE=cell:8 (202) 555-0101\r\nFN:Fixture\r\nEND:VCARD\r\n"
        signature = hmac.new(self.max_token.encode(), signed.encode(), "sha256").hexdigest()
        authoritative, link_requests = {}, []

        def wire(request):
            if request.url.path.startswith("/messages/"):
                self.assertEqual(request.headers["Authorization"], self.max_token)
                return httpx.Response(200, json=authoritative[request.url.path.rsplit("/", 1)[1]])
            if request.url.params.get("resource") == "phone-link":
                value = json.loads(request.content)
                link_requests.append(value)
                if value["max_user"] == "30003":
                    if "30003" not in self.crm.members:
                        self.crm.members["30003"] = ("org-b", "employee-30003")
                    return httpx.Response(200, json={"schema": commercial.VERSION, "state": "LINKED",
                                                     "company": "org-b", "employee": "employee-30003"})
                return httpx.Response(403, json={"schema": commercial.VERSION, "error": "access_denied"})
            return real_wire(request)

        real_wire = self.wire
        self.wire = wire
        self.web()
        guard.target.transport = self.forwarder.transport

        def send(mid, subject, expected, *, proof=signature, actual_sender=None, forwarded=False):
            body = json.loads(self.message(mid, subject=subject, text=None, photos=False))
            message = body["message"]
            message["body"]["attachments"] = [{"type": "contact", "payload": {"vcf_info": signed, "hash": proof}}]
            if forwarded:
                message["link"] = {"type": "forward"}
            authoritative[mid] = json.loads(canonical(message))
            if actual_sender is not None:
                authoritative[mid]["sender"]["user_id"] = actual_sender
            event = normalize_event(body)
            self.assertTrue(guard.match(event, body))
            for _ in range(2):
                self.assertEqual(asyncio.run(guard.forward(canonical(body).encode(), self.headers, event, None)),
                                 "persisted")
            reply = self.until(lambda: self.query(
                "SELECT q.state,q.message,e.raw FROM max_dialogue_replies q JOIN max_events e USING(event_key) "
                "WHERE q.recipient=? ORDER BY q.rowid DESC LIMIT 1", (str(subject),)),
                lambda row: row and row["state"] == "API_ACK" and row["message"] == texts.TEXT[expected])
            self.assertIsNone(reply["raw"])

        send("no-proof", 31001, "phone_invalid", proof=None)
        send("wrong-proof", 31002, "phone_invalid", proof="0" * 64)
        send("other-sender", 31003, "phone_invalid", actual_sender=30003)
        send("forwarded-contact", 31004, "phone_invalid", forwarded=True)
        send("phone-first", 30003, "phone_deferred")
        send("taken-phone", 31005, "phone_denied")
        self.assertEqual([x["max_user"] for x in link_requests], ["30003", "31005"])
        self.assertEqual({x["phone"] for x in link_requests}, {"+72025550101"})
        self.assertTrue(guard.target.bridge.owns_user("30003"))
        self.assertFalse(guard.target.bridge.owns_user("31005"))
        self.assertEqual(self.query("SELECT COUNT(*) FROM cases")[0], 0)
        self.assertEqual((self.crm.charges, self.models), (0, []))
        self.assertNotIn("72025550101", canonical(self.messages))

        phone_reply = next(body for recipient, body in self.messages if recipient == 30003)
        self.assertNotIn("request_contact", canonical(phone_reply))
        actions = {
            "Главное меню": texts.TEXT["main_menu"],
            "Как пользоваться": texts.TEXT["help"],
            "Тарифы": texts.TEXT["tariff_link"],
            "Связаться с поддержкой": texts.TEXT["support_link"],
            "Мой доступ": "Доступно обращений:",
            "Мои обращения": texts.TEXT["no_history"],
            "Начать диагностику": texts.TEXT["navigation_paused"],
        }
        for number, (action, expected) in enumerate(actions.items()):
            raw = self.message(f"linked-{number}", subject=30003, text=action, photos=False)
            menu = json.loads(raw)
            event = normalize_event(menu)
            self.assertTrue(guard.linked_menu(event, menu))
            for _ in range(2):
                self.assertEqual(asyncio.run(guard.forward(raw, self.headers, event, None)), "persisted")
            self.until(lambda: len(self.messages), lambda n: n == 7 + number)
            recipient, reply = self.messages[-1]
            self.assertEqual(recipient, 30003)
            self.assertIn(expected, reply["text"])
            self.assertNotIn("request_contact", canonical(reply))
        raw = self.message("linked-case-still-paused", subject=30003, text="Пятна на листьях.", photos=False)
        with self.assertRaisesRegex(Conflict, "v7_ingress_paused"):
            asyncio.run(guard.forward(raw, self.headers, normalize_event(json.loads(raw)), None))
        raw = self.message("linked-menu-with-image", subject=30003, text="Мой доступ")
        with self.assertRaisesRegex(Conflict, "v7_ingress_paused"):
            asyncio.run(guard.forward(raw, self.headers, normalize_event(json.loads(raw)), None))
        with self.store.db() as db:
            self.assertNotIn("30003", closed_pilot.members_for(db))
        self.assertEqual(self.query("SELECT COUNT(*) FROM cases")[0], 0)
        self.assertEqual((self.crm.charges, self.models), (0, []))

    def test_onboarding_worker_operates_after_expiry_without_inference_credentials(self):
        from agroscan_v7 import dashboard_routes
        from agroscan_v7.pilot_hook import Pilot
        from webhook_ingress import normalize_event

        admin, _, expiry, _ = self.prepare_invited()
        dashboard_routes.publish(Store(self.route["route_db"]), "10001", "org-a")
        self.route.update(dashboard_admission=True, v7_users=[])
        self.route_path.write_text(canonical(self.route))
        with ExitStack() as context:
            self.web(context)
        self.now[0] = expiry + 1
        self.crm.expiry = expiry + 3600
        os.environ.pop("AGROSCAN_V7_QWEN_API_KEY")
        self.enterContext(patch.object(service, "worker_config", side_effect=AssertionError("provider configuration")))
        edge = self.private("edge.json", canonical({**self.route, "accept_new_v7": False,
                            "exclusive_v7": False, "legacy_new_events": True}))
        guard = Pilot(edge, self.webhook, closed_pilot=True)
        body = json.loads(self.message("phone-after-expiry", subject=30003, text=None, photos=False))
        signed = "BEGIN:VCARD\r\nVERSION:3.0\r\nTEL;TYPE=cell:72025550101\r\nFN:Fixture\r\nEND:VCARD\r\n"
        signature = hmac.new(self.max_token.encode(), signed.encode(), "sha256").hexdigest()
        body["message"]["body"]["attachments"] = [{"type": "contact", "payload": {
            "vcf_info": signed, "hash": signature,
        }}]
        real_wire = self.wire

        def wire(request):
            if request.url.path == "/messages/phone-after-expiry":
                return httpx.Response(200, json={"message": body["message"]})
            if request.url.params.get("resource") == "phone-link":
                self.assertEqual(json.loads(request.content)["phone"], "+72025550101")
                self.crm.members["30003"] = ("org-b", "employee-30003")
                return httpx.Response(200, json={"schema": commercial.VERSION, "state": "LINKED",
                                                 "company": "org-b", "employee": "employee-30003"})
            return real_wire(request)

        self.wire = wire
        app = service.build_onboarding_app(self.store, release=self.sha, commercial_config=self.profile,
                                           bot=self.bot, subject="10001", secret=self.secret, token=self.max_token)
        client = self.enterContext(TestClient(app))
        health = self.until(lambda: client.get("/health").json(), lambda r: r["status"] == "ready")
        self.assertTrue(health["onboarding_only"] and health["financial_hold"])
        self.assertFalse(any(health[key] for key in ("inference_executor", "delivery_executor", "intake_enabled")))

        def loopback(request):
            response = client.post("/internal/max", headers=dict(request.headers), content=request.content)
            return httpx.Response(response.status_code, content=response.content)

        guard.target.transport = httpx.MockTransport(loopback)
        self.assertEqual(asyncio.run(guard.forward(canonical(body).encode(), self.headers, normalize_event(body), None)),
                         "persisted")
        self.until(lambda: len(self.messages), lambda n: n == 1)
        self.assertEqual(self.messages[0][1]["text"], texts.TEXT["phone_deferred"])
        self.assertNotIn("request_contact", canonical(self.messages[0][1]))
        menu = self.message("check-access-after-expiry", subject=30003, text="Мой доступ", photos=False)
        self.assertEqual(asyncio.run(guard.forward(menu, self.headers, normalize_event(json.loads(menu)), None)),
                         "persisted")
        self.until(lambda: len(self.messages), lambda n: n == 2)
        self.assertIn("Доступно обращений:", self.messages[-1][1]["text"])
        self.assertEqual(client.post("/internal/max", content=self.message("cannot-start-after-expiry", subject=30003),
                                     headers={"X-Max-Bot-Api-Secret": self.secret}).status_code, 503)
        self.assertEqual((self.crm.charges, self.models), (0, []))
        self.assertEqual(self.query("SELECT COUNT(*) FROM cases")[0], 0)
        self.assertEqual(self.query("SELECT COUNT(*) FROM provider_calls")[0], 0)
        lifecycle.set_hold(self.store, admin, "inference", False)
        self.assertEqual(client.post("/internal/max", content=canonical(body).encode(),
                                     headers={"X-Max-Bot-Api-Secret": self.secret}).status_code, 503)

    def test_dashboard_links_active_crm_clients_to_the_existing_webhook(self):
        from agroscan_v7 import dashboard, dashboard_crm, dashboard_routes
        from agroscan_v7.pilot_hook import Pilot
        from webhook_ingress import normalize_event

        admin, _, _, policy = self.prepare_invited()
        dashboard_routes.publish(Store(self.route["route_db"]), "10001", "org-a")
        self.route.update(dashboard_admission=True, v7_users=[])
        self.route_path.write_text(canonical(self.route))
        edge = self.private("edge.json", canonical({**self.route, "accept_new_v7": False,
                            "exclusive_v7": False, "legacy_new_events": True}))
        guard = Pilot(edge, self.webhook, closed_pilot=True)
        client = self.web()
        guard.target.transport = self.forwarder.transport
        profile = client.app.state.commercial_profile
        directory = {}

        def manage(request):
            data = json.loads(request.content)
            action = data["action"]
            self.assertEqual(data["bot"], self.bot)
            company = data.get("company", "org-b")
            result = {"schema": dashboard_crm.Management.schema, "company": company}
            if action == "create_company":
                directory[company] = []
            elif action == "employee":
                user = data["max_user"]
                self.crm.members[user] = (company, "employee-" + user)
                directory.setdefault(company, []).append({"max_user": user, "active": True})
            elif action == "grant_trial":
                self.crm.remaining[company] = data["quota"]
            elif action == "employee_access":
                user = data["employee"]
                if not data["enabled"]:
                    self.crm.blocked.add(user)
                directory[company][0]["active"] = data["enabled"]
            elif action == "company":
                result.update(company={"id": company, "enabled": True}, members=directory[company],
                              entitlement={"remaining": self.crm.remaining.get(company, 0), "unlimited": False})
            return httpx.Response(200, json=result)

        panel = TestClient(dashboard.create_app(
            self.store, None, {"a"*48: admin, "b"*48: lifecycle.Actor("partner", "admin")},
            bot=self.bot, public_origin="https://dash.test", runtime_crm=profile.crm,
            management=dashboard_crm.Management(httpx.MockTransport(manage)), admission_profile=profile,
        ), base_url="https://dash.test", headers={"Authorization": "Bearer " + "a"*48})

        def save(action, **fields):
            response = panel.post("/api/clients", json={
                "action": action, "request_id": hashlib.sha256(canonical([action, fields]).encode()).hexdigest()[:32],
                **fields,
            })
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()

        def company(company_id):
            resp = panel.post("/api/clients", json={"action": "company", "company": company_id})
            self.assertEqual(resp.status_code, 200, resp.text)
            return resp.json()["members"][0]["v7_route"]

        def forward(mid, user, command="/start", *, photos=False):
            raw = self.message(mid, subject=user, text=command, photos=photos)
            body = json.loads(raw)
            event = normalize_event(body)
            if not guard.match(event, body):
                return "legacy"
            return asyncio.run(guard.forward(raw, self.headers, event, None))

        save("create_company", company_name="Test company", name="Test contact")
        self.crm.remaining["org-b"] = 0
        save("employee", company="org-b", name="Test", max_user="90002")
        self.assertEqual(company("org-b"), "quota_exhausted")
        self.assertEqual(forward("before-access", 90002), "legacy")
        save("grant_trial", company="org-b", plan="TRIAL", quota=1, expires_at=int(self.now[0])+3600)
        self.assertEqual(company("org-b"), "financial_hold")
        lifecycle.set_hold(self.store, admin, "inference", False)
        self.deliveries_allowed()
        self.private("pilot-until", str(int(time.time()) + 3600))
        self.assertEqual(save("grant_trial", company="org-b", plan="TRIAL", quota=1,
                              expires_at=int(self.now[0])+3600)["max_access_sync"], "checked")
        self.assertEqual(company("org-b"), "routed")
        self.assertNotIn("90002", guard.target.bridge.cutover_users)
        self.assertEqual(forward("dashboard-welcome", 90002), "persisted")
        self.assertEqual(forward("dashboard-welcome", 90002), "persisted")
        self.assertEqual(forward("dashboard-access", 90002, "Мой доступ"), "persisted")
        self.assertEqual(forward("dashboard-history", 90002, "Мои обращения"), "persisted")
        self.assertEqual(forward("ordinary-user", 91002), "legacy")
        self.until(lambda: self.query("SELECT count(*) FROM max_dialogue_replies WHERE state='API_ACK'")[0],
                   lambda count: count == 3)
        self.assertIn("Начать диагностику", canonical(self.messages))
        self.assertIn("1", next(message["text"] for _, message in self.messages
                               if "Доступно" in message.get("text", "")))
        self.assertTrue(all(recipient == 90002 for recipient, _ in self.messages))
        self.assertEqual(self.query("SELECT COUNT(*) FROM cases")[0], 0)
        self.assertEqual((self.crm.charges, len(self.models)), (0, 0))

        self.assertEqual(forward("new-customer-case", 90002, guided.CASE_TEXT, photos=True), "persisted")
        self.assertEqual(forward("new-customer-case", 90002, guided.CASE_TEXT, photos=True), "persisted")
        self.until(lambda: len(self.models), lambda count: count == 2, timeout=30)
        self.assertEqual(self.query("SELECT COUNT(*) FROM cases")[0], 1)
        self.assertEqual(self.crm.charges, 1)
        save("employee_access", company="org-b", employee="90002", enabled=False)
        self.assertEqual(company("org-b"), "crm_disabled")
        self.assertEqual(forward("revoked", 90002), "denied")
        self.crm.fail_resolve = True
        save("employee", company="org-b", name="Another contact", max_user="90003")
        with self.store.db() as db:
            self.assertNotIn("90003", closed_pilot.members_for(db))
        self.assertFalse(guard.target.bridge.owns_user("90003"))
        self.assertEqual(self.query("SELECT COUNT(*) FROM cases")[0], 1)
        self.assertEqual((self.crm.charges, len(self.models)), (1, 2))
        self.assertEqual(self.query(
            "SELECT count(*) FROM admin_audit WHERE action='DASHBOARD_MAX_ACCESS_GRANTED'"
        )[0], 1)
        with self.store.db() as db:
            self.assertEqual(closed_pilot.current_policy(db), policy)
            self.assertEqual(closed_pilot.members_for(db), {"10001": "org-a", "90002": "org-b"})

    def test_closed_pilot_keeps_four_companies_isolated_through_the_guarded_webhook(self):
        from agroscan_v7.pilot_hook import Pilot
        from test_phenology import visual_observation

        admin, limit, expiry, policy = self.prepare_invited()
        self.crm.members.update({"30003": ("org-c", "employee-4"), "40004": ("org-d", "employee-5"),
                                 "50005": ("org-e", "employee-6")})
        self.crm.remaining.update({"org-c": 1, "org-d": 1, "org-e": 1})

        def invite(extra):
            path = self.private("approved-members.json", canonical(extra))
            return closed_pilot.extend_roster(self.store, admin, path,
                                              hashlib.sha256(path.read_bytes()).hexdigest(), self.crm_path)

        members = invite({"20002": "org-b", "30003": "org-c", "40004": "org-d"})
        self.assertEqual(len(set(members.values())), 4)
        with self.assertRaisesRegex(budget.FinancialHold, "pilot_roster_limit"):
            invite({"50005": "org-e"})
        with self.store.db() as db:
            self.assertEqual(closed_pilot.current_policy(db), policy)
            self.assertEqual(closed_pilot.members_for(db), members)
        self.route["v7_users"] = sorted(members)
        self.route_path.write_text(canonical(self.route))
        edge = self.private("edge.json", canonical({**self.route, "accept_new_v7": False,
                            "exclusive_v7": False, "legacy_new_events": True}))
        guard = Pilot(edge, self.webhook, closed_pilot=True)
        self.assertTrue(service.public_authority_ready(self.store, closed_pilot=True))
        self.assertFalse(service.public_authority_ready(self.store, closed_e2e=True))
        os.environ[safe_report.FLAG] = "1"
        self.book["rules"] = {}
        self.outputs = visual_observation()
        self.reply_by_stage = True
        self.web()
        guard.target.transport = self.forwarder.transport

        def forward(mid, user, *, text=None, photos=True, attachment=None, legacy=None):
            event = SimpleNamespace(event_type="message_created", source_event_id=mid, serialization_key=str(user))
            body = json.loads(self.message(mid, subject=user, text=text, photos=photos))
            if attachment:
                body["message"]["body"]["attachments"] = [attachment]
            if not guard.match(event, body):
                return "legacy"
            return asyncio.run(guard.forward(canonical(body).encode(), self.headers, event, legacy))

        self.assertEqual(forward("ordinary-while-closed", 98888), "legacy")
        with self.assertRaisesRegex(Conflict, "v7_ingress_paused"):
            forward("paused-voice", 10001, photos=False, attachment={"type": "audio"})
        self.assertEqual(forward("already-accepted-by-legacy", 10001, legacy=object()), "legacy_duplicate")
        self.assertEqual(self.query("SELECT count(*) FROM max_events")[0], 0)
        self.assertEqual((self.crm.charges, len(self.models)), (0, 0))
        lifecycle.set_hold(self.store, admin, "inference", False)
        self.deliveries_allowed()
        self.private("pilot-until", str(int(time.time()) + 3600))
        self.assertEqual(forward("pilot-company-a", 10001), "persisted")
        self.assertEqual(forward("pilot-company-b", 20002), "persisted")
        self.assertEqual(forward("pilot-company-c", 30003), "persisted")
        self.assertEqual(forward("pilot-company-d", 40004), "persisted")
        self.until(lambda: self.query("SELECT count(*) FROM clarification_outbox WHERE state='API_ACK'")[0],
                   lambda count: count == 4, timeout=40)
        self.assertEqual((self.crm.charges, len(self.models)), (4, 8))
        with self.store.db() as db:
            self.assertEqual({(item[0],item[1]) for item in db.execute(
                "SELECT a.identity,c.company FROM admissions a JOIN commercial_cases c USING(case_id)"
            )}, set(members.items()))
        self.assertEqual({str(recipient) for recipient, msg in self.messages
                          if texts.PILOT_NOTICE in msg.get("text", "")}, set(members))
        case = self.query("SELECT case_id FROM admissions WHERE identity='10001'")[0]
        for participant in (20002, 30003, 40004):
            mid = f"cross-company-{participant}"
            self.assertEqual(forward(mid, participant, text=f"/supplement {case} Пятна на листьях.", photos=False), "persisted")
        self.until(lambda: self.query("SELECT count(*) FROM max_events WHERE state='REJECTED' AND case_id IS NULL")[0],
                   lambda count: count == 3)
        self.assertEqual(self.query("SELECT count(*) FROM intake_revisions WHERE case_id=?", (case,))[0], 1)
        (self.root / "pilot-until").unlink()
        with self.assertRaisesRegex(Conflict, "v7_ingress_paused"):
            forward("watchdog-gap", 10001, text="Заметны по всему полю.", photos=False)
        self.assertEqual(forward("ordinary-during-pause", 98888), "legacy")
        self.assertEqual(forward("pilot-company-a", 10001), "persisted")
        self.private("pilot-until", str(int(time.time()) + 3600))
        self.assertEqual(forward("watchdog-gap", 10001, text="Заметны по всему полю.", photos=False), "persisted")
        self.assertEqual(forward("watchdog-gap", 10001, text="Заметны по всему полю.", photos=False), "persisted")
        self.until(lambda: self.query("SELECT state FROM cases WHERE id=?", (case,))[0],
                   lambda state: state in ("QUALITY_HOLD", "QUALITY_PAUSED", "DELIVERY_ACCEPTED"), timeout=35)
        gate = self.store.checkpoint(case, "VALIDATING")
        self.assertIn(gate["quality_gate"]["reason"], safe_report.HOLD_REASONS)
        self.until(lambda: self.query("SELECT count(*) FROM outbox WHERE state='API_ACCEPTED' AND recipient='10001'")[0],
                   lambda count: count == 1, timeout=40)
        self.assertEqual((self.crm.charges, len(self.models), len(self.uploads)), (4, 10, 1))
        self.assertEqual([user for user, message in self.messages if includes_pdf(message)], [10001])
        with patch.object(budget, "PILOT_CASES", 4):
            with self.store.db(write=True) as db, self.assertRaisesRegex(budget.FinancialHold, "closed_pilot_case_limit"):
                closed_e2e.limit_new_case(self.store, db, "10001")
        self.crm.members["20002"] = ("org-a", "employee-2")
        self.assertEqual(forward("company-changed", 20002), "denied")

        # A paid, populated pilot remains the same authority after a release change.
        billed = self.query("SELECT sum(actual_micro) FROM call_settlements")[0]
        quota = dict(self.crm.remaining)
        for hold in ("inference", "delivery"):
            lifecycle.set_hold(self.store, admin, hold, True)
        self.until(lambda: self.query("SELECT count(*) FROM max_events WHERE state='RUNNING'")[0], lambda n: n == 0)
        next_template = "e" * 64
        with patch.object(budget, "template_digest", return_value=next_template):
            with patch("agroscan_v7.proxyapi_balance.inspect", return_value={"source": "authenticated_balance",
                       "limit_micro": limit, "used_micro": billed + 1, "remaining_micro": limit - billed - 1}):
                with self.assertRaisesRegex(budget.FinancialHold, "provider_budget_unconfirmed"):
                    closed_pilot.rebind_revision(self.store, admin, self.cfg, previous_template=policy.template_sha256,
                                                 release="a" * 40)
            receipt = closed_pilot.rebind_revision(self.store, admin, self.cfg, previous_template=policy.template_sha256,
                                                   release="a" * 40)
            self.assertEqual((receipt["limit_micro"], receipt["expires"], receipt["billed_micro"], receipt["calls"]),
                             (limit, expiry, billed, 10))
            with self.store.db() as db:
                effective = closed_pilot.current_policy(db)
                self.assertEqual(effective, replace(policy, template_sha256=next_template))
                self.assertEqual(closed_pilot.members_for(db), members)
                budget.require_worker_authority(self.store, db, effective, config=self.cfg)
            closed_pilot.rebind_revision(self.store, admin, self.cfg, previous_template=policy.template_sha256,
                                         release="b" * 40, rollback=True)
        with self.store.db() as db:
            self.assertEqual(closed_pilot.current_policy(db), policy)
            self.assertEqual(db.execute("SELECT count(*) FROM closed_pilot_revisions").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT count(*) FROM cases").fetchone()[0], 4)
            self.assertEqual(db.execute("SELECT count(*) FROM commercial_cases WHERE charged=1").fetchone()[0], 4)
        self.assertEqual((self.crm.remaining, self.crm.charges, len(self.models), len(self.uploads)), (quota, 4, 10, 1))

    def test_closed_e2e_single_recipient_one_case_and_four_calls(self):
        self.cached_input_tokens = 512
        reported = self.prepare_closed()
        self.outputs[0]["missing_evidence"] = ["Нужен дополнительный снимок."]
        self.outputs[1]["hypotheses"][0]["confidence"] = "medium"
        prepare_approval(self)
        lifecycle.set_hold(self.store, lifecycle.Actor("test", "admin"), "inference", False)
        self.deliveries_allowed()
        self.web()
        self.forward(self.message("closed-initial"))
        row = self.until(lambda: self.query("SELECT id,state FROM cases"),
                         lambda row: row and row["state"] == "QUALITY_CLARIFY")
        case = row["id"]
        self.until(lambda: self.query("SELECT state FROM clarification_outbox"),
                   lambda row: row and row[0] == "API_ACK")
        self.assertIn(texts.TEXT["q_photos"], self.messages[-1][1]["text"])
        self.assertNotIn(case, self.messages[-1][1]["text"])
        with self.assertRaisesRegex(Conflict, "legacy_ingress_paused"):
            self.forward(self.message("closed-foreign", subject=20002))
        with self.store.db(write=True) as db:
            with self.assertRaisesRegex(budget.FinancialHold, "closed_e2e_case_limit"):
                closed_e2e.limit_new_case(self.store, db, "10001")
        self.outputs = guided.control_outputs()
        note = self.message("closed-supplement-note", text="После дождя пятна стали заметнее.", photos=False)
        self.forward(note)
        self.until(lambda: len(self.messages), lambda count: count == 3)
        self.assertIn(texts.TEXT["partial_followup"], self.messages[-1][1]["text"])
        self.assertEqual(len(self.models), 2)

        def extra_photo(number, transform):
            with Image.open(BytesIO(self.photos["/photo-1"][0])) as image:
                data = BytesIO()
                transform(image).save(data, format="PNG")
            self.photos[f"/photo-{number}"] = data.getvalue(), "image/png"
            event = json.loads(self.message(f"closed-supplement-{number}", text=None))
            event["message"]["body"]["attachments"] = [
                {"type": "image", "payload": {"url": f"https://st.max.ru/photo-{number}"}}
            ]
            return canonical(event).encode()

        self.forward(extra_photo(3, ImageOps.mirror))
        self.until(lambda: len(self.messages), lambda count: count == 4)
        self.assertIn(texts.TEXT["q_remaining_photo"], self.messages[-1][1]["text"])
        self.assertEqual(len(self.models), 2)
        second = extra_photo(4, ImageOps.flip)
        self.forward(second)
        self.forward(second)
        # The second analysis normalizes four photos and renders a PDF on shared CI runners.
        self.until(lambda: self.crm.records.get(case), lambda row: row and row["status"] == "DELIVERED", timeout=45)
        self.assertEqual((len(self.models), len(self.uploads), self.crm.charges, reported.call_count),
                         (4, 1, 1, 7))
        self.assertEqual({recipient for recipient, _ in self.messages}, {10001})
        self.assertEqual(sum(includes_pdf(body) for _, body in self.messages), 1)
        self.assertEqual(self.query("SELECT COUNT(*) FROM cases")[0], 1)
        self.assertEqual(self.query("SELECT COUNT(*) FROM analysis_retries")[0], 1)
        self.assertEqual(self.query("SELECT COUNT(*) FROM intake_revisions")[0], 4)
        self.assertEqual(budget.summary(self.store)["cumulative_limit_micro"], 250_000_000)
        billing = self.store.checkpoint(case, "VALIDATING")["provider_billing"]
        estimate = self.query("SELECT sum(actual_micro) FROM call_settlements")[0]
        self.assertEqual(billing["billed_micro"], estimate - 4 * 512 * 285)

    def test_iterative_closed_authority_three_cycles_one_case_and_six_calls(self):
        self.prepare_closed(iterative=True)
        self.outputs[0]["missing_evidence"] = ["Нужен снимок нижней стороны листа."]
        self.outputs[1]["hypotheses"][0]["confidence"] = "medium"
        lifecycle.set_hold(self.store, lifecycle.Actor("test", "admin"), "inference", False)
        self.deliveries_allowed()
        self.web()
        self.forward(self.message("iterative-start"))
        case = self.until(lambda: self.query("SELECT id,state FROM cases"),
                          lambda row: row and row["state"] == "QUALITY_CLARIFY")["id"]
        self.until(lambda: self.query("SELECT state FROM clarification_outbox WHERE phase='QUALITY_CLARIFY'"),
                   lambda row: row and row[0] == "API_ACK")
        self.forward(self.message("iterative-no-photos", text="Дополнительных фотографий нет.", photos=False))
        self.until(lambda: [body.get("text", "") for _, body in self.messages],
                   lambda replies: any("края пятен" in reply for reply in replies))
        self.forward(self.message("iterative-observation",
                                  text="Пятна с чётким краем, на нижней стороне листа есть налёт.",
                                  photos=False))
        self.until(lambda: self.query("SELECT state FROM cases")[0], lambda state: state == "QUALITY_PAUSED")
        self.assertEqual(len(self.models), 4)
        self.outputs = guided.control_outputs()
        event = json.loads(self.message("iterative-more-photos", text=None))
        event["message"]["body"]["attachments"] = []
        for number, transform in ((3, ImageOps.flip), (4, ImageOps.mirror)):
            with Image.open(BytesIO(self.photos["/photo-1"][0])) as image:
                file = BytesIO()
                transform(image).save(file, format="PNG")
            self.photos[f"/photo-{number}"] = file.getvalue(), "image/png"
            event["message"]["body"]["attachments"].append({
                "type": "image", "payload": {"url": f"https://st.max.ru/photo-{number}"},
            })
        raw = canonical(event).encode()
        self.forward(raw)
        self.forward(raw)
        self.until(lambda: self.crm.records.get(case),
                   lambda row: row and row["status"] == "AWAITING_AUTHORITY", timeout=45)
        self.assertEqual((self.crm.charges, len(self.models), len(self.uploads)), (1, 6, 0))
        self.assertEqual(self.query("SELECT COUNT(*) FROM cases")[0], 1)
        self.assertEqual(self.query("SELECT MAX(cycle) FROM analysis_retries")[0], 2)
        with self.store.db() as db:
            policy = budget.policy_for(db)
            self.assertEqual((policy.max_calls, policy.global_micro), (6, 250_000_000))
            for change in ({"max_calls": 7}, {"global_micro": 251_000_000}, {"scope": "public_beta"}):
                with self.assertRaises(budget.FinancialHold):
                    replace(policy, **change).validate()
            with self.assertRaisesRegex(budget.FinancialHold, "case_call_limit"):
                budget.round_capacity(db, policy, self.cfg, case, 1, self.now[0])
        self.assertLess(self.store.checkpoint(case, "VALIDATING")["provider_billing"]["billed_micro"], 250_000_000)

    def test_iterative_authority_requires_its_own_document_and_cap(self):
        with self.assertRaisesRegex(budget.FinancialHold, "closed_e2e_authority_version_mismatch"):
            self.prepare_closed(iterative=True, doc_change=lambda doc: doc.update(schema=closed_e2e.STANDARD_AUTHORITY))
        self.assertIsNone(self.query("SELECT name FROM sqlite_master WHERE name='closed_e2e_authority'"))

    def restricted_dialogue(self, *, mismatch_at_upload=False):
        from test_phenology import visual_observation

        reported = self.prepare_closed(iterative=True)
        if mismatch_at_upload:
            normal_balance = reported.side_effect

            def balance(*args, **kwargs):
                result = normal_balance(*args, **kwargs)
                if self.uploads:
                    result["used_micro"] += 1
                    result["remaining_micro"] -= 1
                return result

            reported.side_effect = balance
        self.book["rules"] = {}
        self.outputs = visual_observation()
        lifecycle.set_hold(self.store, lifecycle.Actor("test", "admin"), "inference", False)
        self.deliveries_allowed()
        os.environ[safe_report.FLAG] = "1"
        self.web()
        self.forward(self.message("safe-pdf-photos", text=None))
        case = self.until(lambda: self.query("SELECT id,state FROM cases"),
                          lambda row: row and row["state"] == "QUALITY_CLARIFY")["id"]
        self.forward(self.message("safe-pdf-field", text="Заметны по всему полю.", photos=False))
        return case

    def start_with_settled_model_failure(self, *, repeated=False):
        from test_phenology import visual_observation

        actor, *_ = self.prepare_invited()
        self.book["rules"] = {}
        self.outputs = visual_observation()
        self.reply_by_stage = True
        original = self.wire

        def fail_observing(request):
            response = original(request)
            if str(request.url) == self.cfg.endpoint and (repeated or len(self.models) == 1):
                document = response.json()
                output = json.loads(document["choices"][0]["message"]["content"])
                output["visual"]["findings"][0]["pattern"] = "non-vocabulary-secret-marker"
                document["choices"][0]["message"]["content"] = canonical(output)
                return httpx.Response(200, json=document)
            return response

        self.wire = fail_observing
        lifecycle.set_hold(self.store, actor, "inference", False)
        self.deliveries_allowed()
        os.environ[safe_report.FLAG] = "1"
        self.web()
        self.forward(self.message("invalid-observations"))
        case = self.until(lambda: self.query("SELECT case_id FROM clarification_outbox WHERE phase='BLOCKED' AND state='API_ACK'"), bool)[0]
        self.assertIn(texts.TEXT["technical_retry_offer"], [m.get("text") for _, m in self.messages])
        return case

    def test_crm_replaces_a_definitively_rejected_old_projection_on_the_same_sequence(self):
        from test_phenology import visual_observation

        actor, *_ = self.prepare_invited()
        self.book["rules"] = {}
        self.outputs = visual_observation()
        visual = self.outputs[0]["visual"]
        visual["findings"][1]["pest_traits"] = ["visible_segments"]
        visual["findings"].append({**visual["findings"][0], "organ": "achene", "pattern": "unfilled"})
        visual["missing_views"].append("root_detail")
        self.reply_by_stage = True
        lifecycle.set_hold(self.store, actor, "inference", False)
        self.deliveries_allowed()
        rejected_sequences = []
        original = self.crm.respond

        def contract(request):
            if request.method == "PUT":
                document = json.loads(request.content)
                data = document.get("photo_assessment")
                if data and any("pest_traits" in item for item in data["findings"]):
                    if not rejected_sequences:
                        rejected_sequences.append(document["sequence"])
                        return httpx.Response(503)
                    rejected_sequences.append(document["sequence"])
                    return httpx.Response(400, json={"schema": commercial.VERSION, "error": "invalid_photo_assessment"})
            return original(request)

        self.crm.respond = contract
        self.crm.fail_before = "CLARIFY"
        self.web()
        self.forward(self.message("pending-photo-projection"))
        row = self.until(lambda: self.query("SELECT case_id,pending,sequence FROM commercial_cases WHERE error IS NOT NULL AND pending LIKE '%photo_assessment%'"), bool)
        case, pending, sequence = row
        updated = json.loads(pending)
        full = self.store.checkpoint(case, "VALIDATING")["photo_assessment"]
        self.assertNotEqual(updated["photo_assessment"], full)
        updated["photo_assessment"] = full
        with self.store.db(write=True) as db:
            db.execute("UPDATE commercial_cases SET pending=?,retry_at=0 WHERE case_id=?", (canonical(updated), case))
        self.crm.fail_before = None
        self.until(lambda: self.query("SELECT error FROM commercial_cases WHERE case_id=?", (case,)),
                   lambda row: row and row[0] == "crm_unavailable" and rejected_sequences == [sequence])
        self.assertIn("pest_traits", self.query("SELECT pending FROM commercial_cases WHERE case_id=?", (case,))[0])
        self.now[0] += 30
        self.until(lambda: self.crm.records.get(case), lambda item: item and item["sequence"] == sequence)
        delivered = self.crm.records[case]["photo_assessment"]
        self.assertEqual(rejected_sequences, [sequence, sequence])
        self.assertEqual(self.crm.records[case]["status"], "CLARIFY")
        self.assertEqual(self.crm.charges, 1)
        self.assertNotIn("root_detail", delivered["missing_views"])
        self.assertNotIn("achene", {f["organ"] for f in delivered["findings"]})
        self.assertFalse(any("pest_traits" in item for item in delivered["findings"]))
        self.assertEqual(self.store.checkpoint(case, "VALIDATING")["photo_assessment"], full)

    def test_explicit_technical_retry_reuses_materials_and_delivers_one_pdf_and_charge(self):
        case = self.start_with_settled_model_failure()
        with self.store.db() as db:
            old = dict(db.execute("SELECT * FROM call_settlements").fetchone())
        self.assertEqual(self.crm.charges, 1)
        retry = self.message("retry-same-case", text="Повторить проверку", photos=False)
        self.forward(retry)
        self.forward(retry)
        self.until(lambda: self.query("SELECT state FROM outbox"), lambda row: row and row[0] == "API_ACCEPTED", timeout=40)
        self.assertEqual((self.crm.charges, len(self.models), len(self.uploads)), (1, 3, 1))
        self.assertEqual(self.query("SELECT count(*) FROM cases")[0], 1)
        self.assertEqual(self.query("SELECT count(*) FROM intake_revisions")[0], 1)
        self.assertEqual(self.query("SELECT count(*) FROM technical_recoveries")[0], 1)
        self.assertEqual(self.store.checkpoint(case, "NORMALIZING", cycle=0),
                         self.store.checkpoint(case, "NORMALIZING", cycle=1))
        self.assertEqual(dict(self.query("SELECT * FROM call_settlements WHERE job_id=?", (old["job_id"],))), old)
        self.assertEqual(self.store.checkpoint(case, "VALIDATING")["quality_gate"]["status"], "HOLD")

    def test_failed_technical_retry_records_field_without_another_dispatch_or_report(self):
        case = self.start_with_settled_model_failure(repeated=True)
        self.forward(self.message("retry-once", text="Повторить проверку", photos=False))
        self.until(lambda: self.query("SELECT state FROM clarification_outbox WHERE phase='RECOVERY_BLOCKED'"),
                   lambda row: row and row[0] == "API_ACK")
        self.forward(self.message("retry-twice", text="Повторить проверку", photos=False))
        self.until(lambda: self.query("SELECT count(*) FROM max_dialogue_replies WHERE state='API_ACK'")[0],
                   lambda count: count >= 3)
        self.assertEqual((self.crm.charges, len(self.models), len(self.uploads)), (1, 2, 0))
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM technical_recoveries").fetchone()[0], 1)
            failed = db.execute("SELECT result FROM outcomes WHERE status='invalid_evidence'").fetchall()
        for item, in failed:
            failure = json.loads(item)
            self.assertEqual(failure["validation_code"], "invalid_visual_code")
            self.assertEqual(failure["validation_field"], "$.visual.findings[0].pattern")
            self.assertNotIn("non-vocabulary-secret-marker", item)
        self.assertEqual(self.store.inspect(case)["state"], "BLOCKED")

    def test_closed_restricted_pdf_uses_one_charge_and_existing_outbox(self):
        case = self.restricted_dialogue()
        record = self.until(lambda: self.crm.records.get(case),
                            lambda row: row and row["status"] == "DELIVERED", timeout=40)
        self.forward(self.message("safe-pdf-field", text="Заметны по всему полю.", photos=False))
        self.assertEqual(self.crm.charges, 1)
        self.assertEqual(len(self.uploads), 1)
        self.assertEqual(sum(includes_pdf(body) for _, body in self.messages), 1)
        self.assertEqual(self.query("SELECT actor FROM decisions")[0], safe_report.ACTOR)
        self.assertEqual(self.store.checkpoint(case, "VALIDATING")["quality_gate"]["status"], "HOLD")
        pdf = self.query("SELECT pdf,digest FROM reports")
        self.assertEqual(base64.b64decode(record["report"]["pdf_base64"]), pdf["pdf"])
        self.assertEqual(record["report"]["sha256"], pdf["digest"])
        page = PdfReader(BytesIO(pdf["pdf"])).pages[0]
        content = " ".join(page.extract_text().split())
        self.assertIn("Предварительная диагностическая оценка", content)
        self.assertIn("не подтверждает диагноз", content)
        self.assertNotIn("пероноспороз", content.lower())
        self.assertEqual(len(page.images), 4)
        self.forward(self.message("safe-pdf-history", text="Мои обращения", photos=False))
        history = self.until(
            lambda: next((body["text"] for _, body in self.messages
                          if "Ваши обращения." in body.get("text", "")), None),
            bool,
        )
        self.assertIn("Подсолнечник", history)
        self.assertIn("МСК", history)
        self.assertEqual(self.crm.charges, 1)

    def test_closed_e2e_resumes_same_case_after_expiry_and_delivers_one_pdf(self):
        from test_phenology import visual_observation

        actor = lifecycle.Actor("test", "admin")
        observed_balance = self.prepare_closed(iterative=True)
        self.book["rules"] = {}
        self.outputs = visual_observation()
        os.environ[safe_report.FLAG] = "1"
        initial = self.message("resume-original-photos", text=None)
        lifecycle.set_hold(self.store, actor, "inference", False)
        self.deliveries_allowed()
        with ExitStack() as context:
            self.web(context)
            self.forward(initial)
            self.until(lambda: self.query("SELECT state FROM clarification_outbox"), lambda row: row and row[0] == "API_ACK")
        case = self.query("SELECT id FROM cases")[0]
        self.assertEqual((self.crm.charges, len(self.models)), (1, 2))
        previous_policy = self.query("SELECT policy FROM closed_e2e_authority")[0]
        template = json.loads(previous_policy)["template_sha256"]
        materials = self.query("SELECT payload FROM intake_revisions WHERE revision=1")[0]
        outcome = self.store.checkpoint(case, "VALIDATING")
        with self.store.db() as db:
            requests = list(db.execute("SELECT * FROM dispatch_receipts ORDER BY created,job_id"))
        for hold in ("inference", "delivery"):
            lifecycle.set_hold(self.store, actor, hold, True)
        self.now[0] += 8 * 86400
        self.crm.expiry = self.now[0] + 86400
        self.assertFalse(service.public_authority_ready(self.store, closed_e2e=True))
        parked = MAXForwarder.from_file(self.private("max-parked.json", canonical({
            **self.route, "accept_new_v7": False, "exclusive_v7": False, "legacy_new_events": True,
        })), self.webhook)
        self.assertEqual(parked.bridge.route(initial, self.headers), "v7")

        normal_balance = observed_balance.side_effect
        observed_balance.side_effect = lambda *a, **kw: {
            **normal_balance(*a, **kw), "remaining_micro": 0,
        }
        with self.assertRaisesRegex(budget.FinancialHold, "provider_budget_unconfirmed"):
            closed_e2e.resume(self.store, case, self.cfg, seconds=1200, previous_template=template)
        self.assertFalse(service.public_authority_ready(self.store, closed_e2e=True))
        observed_balance.side_effect = normal_balance
        with self.assertRaisesRegex(budget.FinancialHold, "closed_e2e_case_denied"):
            closed_e2e.resume(self.store, "another-case", self.cfg, seconds=1200, previous_template=template)
        with self.assertRaisesRegex(budget.FinancialHold, "closed_e2e_key_mismatch"):
            closed_e2e.resume(self.store, case, replace(self.cfg, api_key="fixture-other-key"),
                              seconds=1200, previous_template=template)
        with self.assertRaisesRegex(budget.FinancialHold, "closed_e2e_resume_scope_mismatch"):
            closed_e2e.resume(self.store, case, self.cfg, seconds=1200, previous_template="0" * 64)
        self.assertIsNone(self.query("SELECT name FROM sqlite_master WHERE name='closed_e2e_renewals'"))

        next_template = "e" * 64
        self.enterContext(patch.object(budget, "template_digest", return_value=next_template))
        receipt = closed_e2e.resume(self.store, case, self.cfg, seconds=1200, previous_template=template)
        self.assertEqual(receipt["remaining_calls"], 4)
        self.assertEqual(receipt["billed_micro"], outcome["provider_billing"]["billed_micro"])
        self.assertEqual(self.query("SELECT policy FROM closed_e2e_authority")[0], previous_policy)
        self.assertEqual(self.query("SELECT payload FROM intake_revisions WHERE revision=1")[0], materials)
        self.assertEqual(self.store.checkpoint(case, "VALIDATING"), outcome)
        with self.store.db() as db:
            self.assertEqual(list(db.execute("SELECT * FROM dispatch_receipts ORDER BY created,job_id")), requests)
        self.assertEqual(lifecycle.controls(self.store), {"inference_hold": 1, "delivery_hold": 1})
        self.assertTrue(service.public_authority_ready(self.store, closed_e2e=True))
        with self.assertRaisesRegex(budget.FinancialHold, "closed_e2e_authority_still_active"):
            closed_e2e.resume(self.store, case, self.cfg, seconds=1200, previous_template=next_template)

        lifecycle.set_hold(self.store, actor, "inference", False)
        self.deliveries_allowed()
        self.web()
        self.forward(initial)
        answer = self.message("resume-new-information", text="Заметны по всему полю.", photos=False)
        self.forward(answer)
        self.forward(answer)
        self.until(lambda: self.crm.records.get(case),
                   lambda row: row and row["status"] == "DELIVERED", timeout=40)
        self.assertEqual((self.crm.charges, len(self.models), len(self.uploads)), (1, 4, 1))
        self.assertEqual(self.query("SELECT id FROM cases")[0], case)
        self.assertEqual(self.query("SELECT count(*) FROM cases")[0], 1)

    def test_closed_restricted_pdf_rechecks_entitlement_after_upload(self):
        self.revoke_at_upload = True
        case = self.restricted_dialogue()
        self.until(lambda: self.query("SELECT state FROM cases")[0],
                   lambda state: state == "UNKNOWN_DELIVERY_OUTCOME", timeout=40)
        self.assertEqual(self.crm.charges, 1)
        self.assertEqual(len(self.uploads), 1)
        self.assertFalse(any(includes_pdf(body) for _, body in self.messages))
        self.assertNotIn("report", self.crm.records[case])

    def test_explicit_finish_delivers_safe_pdf_and_can_amend_without_another_charge(self):
        from agroscan_v7 import conversation
        from test_phenology import visual_observation

        self.assertFalse(conversation.finish_requested("Не завершайте диагностику, я пришлю фото."))
        self.assertFalse(conversation.finish_requested("По имеющимся фото на листе виден налёт."))
        self.assertTrue(conversation.finish_requested("Пятна по всему полю. Завершите диагностику по имеющимся материалам."))
        self.assertTrue(conversation.finish_requested("Получить заключение"))
        self.prepare_closed(iterative=True)
        self.book["rules"] = {}
        obs, reason = visual_observation()
        obs["visual"]["missing_views"] = ["leaf_underside"]
        self.outputs = [obs, reason]
        os.environ[safe_report.FLAG] = "1"
        lifecycle.set_hold(self.store, lifecycle.Actor("test", "admin"), "inference", False)
        self.deliveries_allowed()
        self.web()
        self.forward(self.message("finalize-photos", text=None))
        case = self.until(lambda: self.query("SELECT id,state FROM cases"),
                          lambda row: row and row["state"] == "QUALITY_CLARIFY")["id"]
        self.until(lambda: self.query("SELECT state FROM clarification_outbox"),
                   lambda row: row and row[0] == "API_ACK")
        self.assertTrue(any(
            attachment["type"] == "inline_keyboard"
            and [row[0]["text"] for row in attachment["payload"]["buttons"]]
            == ["Дополнить обращение", "Получить заключение", "Отменить обращение", "Главное меню"]
            for _, body in self.messages for attachment in body.get("attachments", [])
        ))
        finish = self.message("explicit-finalize", text="Заметны по всему полю. Завершите диагностику по имеющимся материалам.", photos=False)
        self.forward(finish)
        self.forward(finish)
        self.until(lambda: self.query("SELECT count(*) FROM outbox WHERE state='API_ACCEPTED'")[0],
                   lambda count: count == 1, timeout=50)
        self.until(lambda: self.crm.records.get(case), lambda row: row and row["status"] == "HOLD")
        self.assertEqual((self.crm.charges, len(self.models), len(self.uploads)), (1, 4, 1))
        self.assertEqual(self.query("SELECT count(*) FROM clarification_outbox WHERE phase='QUALITY_CLARIFY'")[0], 1)
        self.assertNotEqual(self.store.checkpoint(case, "VALIDATING")["quality_gate"]["status"], "PASS")
        self.assertTrue(self.query("SELECT pdf FROM reports")[0].startswith(b"%PDF-"))

        self.forward(self.message("repeat-pdf-request-after-delivery", text="Получить заключение", photos=False))
        self.until(lambda: [body.get("text", "") for _, body in self.messages],
                   lambda replies: texts.TEXT["ready_restricted_pdf"] in replies)
        self.assertEqual((self.crm.charges, len(self.models), len(self.uploads)), (1, 4, 1))

        self.forward(self.message("select-amendment", text="Дополнить обращение", photos=False))
        more = self.message("amend-finalized", text="Края пятен бурые. Получить заключение.", photos=False)
        self.forward(more)
        self.forward(more)
        self.until(lambda: self.query("SELECT count(*) FROM outbox WHERE state='API_ACCEPTED'")[0],
                   lambda count: count == 2, timeout=50)
        self.assertEqual((self.crm.charges, len(self.models), len(self.uploads)), (1, 6, 2))
        self.assertEqual(self.query("SELECT count(*) FROM cases")[0], 1)
        self.assertEqual(self.query("SELECT count(DISTINCT digest) FROM reports")[0], 2)

    def test_closed_restricted_pdf_refuses_protective_hold(self):
        self.prepare_closed(iterative=True)
        self.outputs[1]["missing_information"] = ["Опрыскайте растения."]
        self.outputs[1]["hypotheses"][0]["confidence"] = "medium"
        lifecycle.set_hold(self.store, lifecycle.Actor("test", "admin"), "inference", False)
        self.deliveries_allowed()
        os.environ[safe_report.FLAG] = "1"
        self.web()
        self.forward(self.message("safe-pdf-denied"))
        row = self.until(lambda: self.query("SELECT id,state FROM cases"),
                         lambda row: row and row["state"] == "QUALITY_HOLD")
        self.until(lambda: self.crm.records.get(row["id"]), lambda result: result and result["status"] == "HOLD")
        self.assertEqual(self.store.checkpoint(row["id"], "VALIDATING")["quality_gate"]["reason"],
                         "unverified_treatment_text")
        self.assertFalse(self.uploads)
        self.assertEqual(self.query("SELECT COUNT(*) FROM outbox")[0], 0)

    def test_closed_restricted_pdf_stops_on_billing_discrepancy_at_send(self):
        case = self.restricted_dialogue(mismatch_at_upload=True)
        self.until(lambda: self.query("SELECT state FROM cases")[0],
                   lambda state: state == "UNKNOWN_DELIVERY_OUTCOME", timeout=40)
        self.assertEqual((len(self.uploads), self.crm.charges), (1, 1))
        self.assertFalse(any(includes_pdf(body) for _, body in self.messages))
        self.assertNotIn("report", self.crm.records[case])
        from agroscan_v7.delivery import recover_before_send

        admin = lifecycle.Actor("test", "admin")
        for hold in ("inference", "delivery"):
            lifecycle.set_hold(self.store, admin, hold, True)
        with self.assertRaisesRegex(Conflict, "max_recovery_not_proven"):
            recover_before_send(self.store, admin, self.query("SELECT id FROM outbox")[0])

    def test_denied_upload_origin_recovers_once_without_duplicate_max_send(self):
        from agroscan_v7.delivery import recover_before_send

        self.upload_host = "untrusted.invalid"
        case = self.restricted_dialogue()
        self.until(lambda: self.query("SELECT state FROM cases")[0],
                   lambda state: state == "UNKNOWN_DELIVERY_OUTCOME", timeout=45)
        self.assertEqual((self.crm.charges, len(self.models), len(self.uploads)), (1, 4, 0))
        oid, digest = self.query("SELECT o.id,r.digest FROM outbox o JOIN reports r ON r.id=o.report_id")
        actor = lifecycle.Actor("test", "admin")
        with self.assertRaisesRegex(Conflict, "max_recovery_requires_both_holds"):
            recover_before_send(self.store, actor, oid)
        for hold in ("inference", "delivery"):
            lifecycle.set_hold(self.store, actor, hold, True)
        recover_before_send(self.store, actor, oid)
        with self.assertRaisesRegex(Conflict, "not_unknown_delivery"):
            recover_before_send(self.store, actor, oid)
        self.upload_host = "fu.oneme.ru"
        lifecycle.set_hold(self.store, actor, "inference", False)
        self.deliveries_allowed()
        record = self.until(lambda: self.crm.records.get(case),
                            lambda r: r and r["status"] == "DELIVERED", timeout=45)
        self.assertEqual(record["report"]["sha256"], digest)
        self.assertEqual(self.query("SELECT id,state FROM outbox")[:], (oid, "API_ACCEPTED"))
        self.assertEqual((self.crm.charges, len(self.models), len(self.uploads)), (1, 4, 1))
        self.assertEqual(sum(includes_pdf(body) for _, body in self.messages), 1)

    def test_candidate_questions_on_max_do_not_issue_a_diagnosis_or_charge_again(self):
        from agroscan_v7 import knowledge_cards
        from test_phenology import visual_observation

        self.prepare_closed(iterative=True)
        obs, reason = visual_observation()
        obs["visual"]["missing_views"] = ["closeup"]
        common = {**reason["hypotheses"][0], "confidence": "medium"}
        reason["hypotheses"] = [
            {**common, "id": "h1", "label": "sunflower-rust"},
            {**common, "id": "h2", "label": "sunflower-septoria"},
            {**common, "id": "h3", "label": "sunflower-alternaria"},
        ]
        self.outputs = [obs, reason]
        self.args.voice_config = "offline-voice-fixture"
        self.photos["/voice"] = (b"OggS-audio-fixture", "audio/ogg")
        lifecycle.set_hold(self.store, lifecycle.Actor("test", "admin"), "inference", False)
        with patch("agroscan_v7.voice.LocalVoice.from_file",
                   return_value=lambda *_: "На листе отдельные выпуклые бугорки, тёмных точек внутри пятен нет."):
            self.deliveries_allowed()
            self.web()
        self.forward(self.message("differential-start", text="Подсолнечник, пятна очагами."))
        row = self.until(lambda: self.query("SELECT id,state FROM cases"),
                         lambda row: row and row["state"] == "QUALITY_CLARIFY")
        case = row["id"]
        first = self.store.checkpoint(case, "VALIDATING", cycle=0)
        question = knowledge_cards.resolve(first["differential_question"])
        self.assertEqual(first["assessment"]["hypotheses"], [])
        self.until(lambda: [body.get("text", "") for _, body in self.messages],
                   lambda replies: any(question["text"] in reply for reply in replies))
        self.forward(self.message("differential-no-photo", text="Дополнительных фотографий нет.", photos=False))
        self.until(lambda: [body.get("text", "") for _, body in self.messages],
                   lambda replies: any(question["without_photo"] in reply for reply in replies))
        narrower = {**reason, "hypotheses": [h for h in reason["hypotheses"]
                                          if h["label"] != first["differential_question"]["card"]]}
        self.outputs = [obs, narrower]
        followup = self.message("differential-description",
                                text="На нижней стороне листа отдельные выпуклые бугорки.", photos=False)
        self.forward(followup)
        self.forward(followup)
        self.until(lambda: self.store.checkpoint(case, "VALIDATING", cycle=1), bool)
        later = self.store.checkpoint(case, "VALIDATING", cycle=1)
        self.assertEqual(later["quality_gate"]["status"], "CLARIFY")
        next_question = knowledge_cards.resolve(later["differential_question"])
        self.assertNotEqual(first["differential_question"]["pair"], later["differential_question"]["pair"])
        self.until(lambda: [body.get("text", "") for _, body in self.messages],
                   lambda replies: any(next_question["without_photo"] in reply for reply in replies))
        self.outputs = [obs, {**narrower, "hypotheses": narrower["hypotheses"][:1]}]
        voice = json.loads(self.message("differential-voice", text=None, photos=False))
        voice["message"]["body"]["attachments"] = [{"type": "audio", "payload": {"url": "https://st.max.ru/voice"}}]
        raw = canonical(voice).encode()
        self.forward(raw)
        self.forward(raw)
        final = self.until(lambda: self.store.checkpoint(case, "VALIDATING", cycle=2), bool)
        self.assertNotIn("differential_question", final)
        self.assertEqual(final["assessment"]["hypotheses"], [])
        self.assertEqual((self.crm.charges, len(self.models), len(self.uploads)), (1, 6, 0))

    def test_attachment_error_notices_respect_hold_and_send_at_most_once(self):
        self.prepare_closed()
        self.attachment_failure = True
        self.web()
        first = self.message("photo-expired").replace(b"st.max.ru", b"i.oneme.ru")
        second = self.message("photo-expired-again").replace(b"st.max.ru", b"i.oneme.ru")
        state = lambda: self.query("SELECT state FROM max_dialogue_replies ORDER BY rowid DESC LIMIT 1")
        expected = lambda label: lambda row: row and row[0] == label
        self.forward(first)
        self.until(state, expected("READY"))
        self.assertEqual(self.messages, [])
        self.deliveries_allowed()
        self.until(state, expected("API_ACK"))
        self.assertEqual(self.forward(first), "persisted")
        self.assertEqual(len(self.messages), 1)
        recipient, message = self.messages[0]
        self.assertEqual(recipient, 10001)
        self.assertEqual(texts.TEXT["photo_error"], message["text"])

        self.lose_notice = True
        self.forward(second)
        self.until(state, lambda row: expected("UNKNOWN")(row) and len(self.messages) == 2)
        self.assertEqual(self.forward(second), "persisted")
        self.assertEqual(self.query("SELECT COUNT(*) FROM cases")[0], 0)
        self.assertEqual(self.query("SELECT COUNT(*) FROM dispatch_receipts")[0], 0)
        self.assertEqual(self.crm.charges, 0)
        self.assertEqual(self.models, [])
        self.assertEqual(len(self.messages), 2)

    def test_attachment_notice_is_blocked_after_crm_revocation(self):
        self.prepare_closed()
        self.attachment_failure = True
        self.web()
        self.forward(self.message("photo-before-revocation"))
        state = lambda: self.query("SELECT state FROM max_dialogue_replies")
        self.until(state, lambda row: row and row[0] == "READY")
        self.crm.blocked.add("10001")
        self.deliveries_allowed()
        self.until(state, lambda row: row and row[0] == "BLOCKED")
        self.assertEqual(self.messages, [])

    def test_closed_e2e_waits_for_matching_debit_and_rejects_larger_charge(self):
        policy = SimpleNamespace(global_micro=250_000_000)

        def observation(used):
            return {"source": "authenticated_balance", "limit_micro": policy.global_micro,
                    "used_micro": used, "remaining_micro": policy.global_micro - used}

        with patch("agroscan_v7.closed_e2e.time.sleep"), patch(
            "agroscan_v7.proxyapi_balance.inspect",
            side_effect=(observation(0), observation(1_819_980)),
        ) as inspect:
            result = closed_e2e._require_balance(self.cfg, policy, used=1_819_980)
            self.assertEqual(result["billed_micro"], 1_819_980)
            self.assertEqual(inspect.call_count, 2)
        with patch("agroscan_v7.proxyapi_balance.inspect",
                   return_value=observation(1_819_981)) as inspect:
            with self.assertRaisesRegex(budget.FinancialHold, "provider_budget_unconfirmed"):
                closed_e2e._require_balance(self.cfg, policy, used=1_819_980)
            inspect.assert_called_once()

    def test_closed_e2e_rejects_an_unlimited_key(self):
        with self.assertRaisesRegex(budget.FinancialHold, "provider_budget_unconfirmed"):
            self.prepare_closed(change=lambda _, **kwargs: {"source": "authenticated_balance",
                                                   "remaining_micro": 900_000_000})

    def test_closed_e2e_blocks_dispatch_when_provider_limit_changes(self):
        reported = self.prepare_closed()
        lifecycle.set_hold(self.store, lifecycle.Actor("test", "admin"), "inference", False)
        reported.side_effect = lambda _, **kwargs: {"source": "authenticated_balance", "limit_micro": 500_000_000,
                                          "used_micro": 0, "remaining_micro": 500_000_000}
        self.web()
        self.forward(self.message("closed-budget-changed"))
        self.until(lambda: self.query("SELECT state FROM cases"),
                   lambda row: row and row[0] == "UNKNOWN_PROVIDER_OUTCOME")
        self.assertEqual((self.query("SELECT COUNT(*) FROM dispatch_receipts")[0], self.models), (0, []))

    def test_closed_e2e_profile_blocks_production_origin_wrong_key_and_budget(self):
        self.prepare_closed()
        with self.assertRaisesRegex(budget.FinancialHold, "closed_e2e_route_denied"):
            closed_e2e.require_route(self.store, self.route, "https://agroscan.pro", "10001")
        with self.assertRaisesRegex(budget.FinancialHold, "closed_e2e_route_denied"):
            service_profile = {**self.route, "v7_users": ["10001", "20002"]}
            closed_e2e.require_route(self.store, service_profile, self.origin, "10001")
        with self.assertRaisesRegex(budget.FinancialHold, "closed_e2e_key_mismatch"):
            from agroscan_v7.provider import QwenProvider

            QwenProvider.for_closed_e2e(replace(self.cfg, api_key="different-key"), self.store)
        with self.store.db() as db:
            policy = budget.policy_for(db)
        with self.assertRaisesRegex(budget.FinancialHold, "invalid_closed_e2e_authority"):
            replace(policy, global_micro=300_000_000).validate()
        with self.assertRaisesRegex(budget.FinancialHold, "closed_e2e_fresh_database_required"):
            path = self.root / "closed-authority.json"
            closed_e2e.install(self.store, path, hashlib.sha256(path.read_bytes()).hexdigest(), self.cfg)

    def test_crm_roster_admits_new_members_and_discards_denials_without_materials(self):
        self.use_crm_roster()
        lifecycle.set_hold(self.store, lifecycle.Actor("test", "admin"), "inference", True)
        client = self.web()
        body = self.message("roster-active", subject=77777, text="/case", photos=False)
        self.crm.members["77777"] = ("org-a", "employee-77")
        self.assertEqual(self.query("SELECT COUNT(*) FROM grants")[0], 0)
        self.assertEqual(client.post("/internal/max", content=body,
                                    headers={"X-Max-Bot-Api-Secret": self.secret}).status_code, 403)
        self.assertEqual(self.forward(body), "persisted")
        self.assertEqual(self.forward(body), "persisted")
        self.until(lambda: self.query("SELECT state FROM max_events WHERE state='DONE'"), bool)
        self.assertEqual(self.query("SELECT employee FROM commercial_cases")[0], "employee-77")

        rejected = self.message("roster-outsider", subject=88888)
        self.assertEqual(self.forward(rejected), "denied")
        self.crm.members["88888"] = ("org-b", "employee-88")
        self.assertEqual(self.forward(rejected), "denied")
        self.crm.remaining["org-b"] = 0
        self.assertEqual(self.forward(self.message("roster-no-quota", subject=88888)), "persisted")
        self.until(lambda: self.query("SELECT message FROM max_dialogue_replies WHERE message=?", (texts.TEXT["quota"],)), bool)
        self.crm.blocked.add("77777")
        self.assertEqual(self.forward(self.message("roster-revoked", subject=77777)), "denied")
        activation = self.message("old-activation", subject=88888, text=" /ACTIVATE synthetic-secret")
        self.assertEqual(self.forward(activation), "denied")
        self.assertEqual(self.query("SELECT COUNT(*) FROM max_events WHERE state='DENIED' AND raw IS NULL")[0], 3)
        self.assertEqual(self.query("SELECT COUNT(*) FROM cases")[0], 1)
        self.assertEqual((self.crm.charges, self.models, self.messages), (0, [], []))

    def test_full_cutover_never_acknowledges_service_outage_as_denial(self):
        self.use_crm_roster()
        self.web()
        body = self.message("roster-crm-resume", text="/case", photos=False)
        original = self.crm.respond
        for status in (403, 404, 503):
            with self.subTest(status=status):
                with patch.object(self.crm, "respond", return_value=httpx.Response(status, text="gateway")):
                    with self.assertRaisesRegex(Conflict, "v7_ingress_retry_required"):
                        self.forward(body)
        self.assertEqual(self.query("SELECT COUNT(*) FROM max_events")[0], 0)
        with patch.object(self.crm, "respond", wraps=original):
            self.assertEqual(self.forward(body), "persisted")
        self.assertEqual(self.forward(canonical({"update_type": "bot_started"}).encode()), "ignored")
        with self.assertRaisesRegex(Conflict, "legacy_ingress_paused"):
            self.forward(self.message("still-owned-by-legacy"), legacy_owned=True)
        self.assertEqual(self.forward(self.message("legacy-completed"), legacy_owned=True,
                                      legacy_completed=True), "legacy_duplicate")
        with self.assertRaisesRegex(Conflict, "max_ingress_ownership_conflict"):
            self.forward(body, legacy_owned=True, legacy_completed=True)
        self.forwarder.bridge.enabled = False
        with self.assertRaisesRegex(Conflict, "v7_ingress_paused"):
            self.forward(self.message("roster-pause"))
        self.assertEqual(self.forward(body), "persisted")

    def test_crm_roster_is_exclusive_and_cannot_rebind_existing_database(self):
        service.build_app(self.args)
        self.use_crm_roster()
        with self.assertRaisesRegex(Conflict, "commercial_runtime_scope_changed"):
            service.build_app(self.args)
        for options in ({"exclusive_v7": False}, {"legacy_new_events": True},
                        {"v7_users": ["10001"]}, {"legacy_users": ["10001"]}):
            with self.subTest(options=options):
                self.route_path.write_text(canonical({**self.route, **options}))
                with self.assertRaisesRegex(Conflict, "invalid_local_route_profile"):
                    MAXForwarder.from_file(self.route_path, self.webhook)

    def test_queued_case_cannot_follow_a_member_to_another_company(self):
        self.use_crm_roster()
        receiver_type = service.Receiver
        receivers = []

        def capture_receiver(store, adapter, **options):
            instance = receiver_type(store, adapter, **options)
            receivers.append(instance)
            return instance

        with patch.object(service, "Receiver", side_effect=capture_receiver):
            service.build_app(self.args)
        receiver = receivers[0]
        body = self.message("roster-transferred")
        self.assertEqual(self.forwarder.bridge.route(body, self.headers), "v7")
        self.assertEqual(receiver.accept(body, {"X-Max-Bot-Api-Secret": self.secret})["status"], "persisted")
        self.crm.members["10001"] = ("org-b", "employee-9")
        self.assertTrue(receiver.work_once())
        self.assertEqual(self.query("SELECT state FROM max_events")[0], "FAILED")
        self.assertEqual(self.query("SELECT COUNT(*) FROM cases")[0], 0)
        self.assertEqual((self.crm.charges, self.models, self.messages, self.uploads), (0, [], [], []))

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
        self.assertEqual((self.crm.charges, len(self.models), len(self.messages)), (1, 2, 1))
        self.assertNotIn(b"user@example.invalid", b"".join(self.models))
        self.assertNotIn(b"employee-1", b"".join(self.models))
        prepare_approval(self)
        final = self.until(lambda: self.crm.records.get(case),
                           lambda row: row and row["status"] == "DELIVERED")
        pdf = base64.b64decode(final["report"]["pdf_base64"])
        self.assertIn(pdf, self.uploads[0])
        self.assertEqual(final["report"]["sha256"], hashlib.sha256(pdf).hexdigest())
        self.until(lambda: self.query("SELECT state FROM clarification_outbox WHERE phase='DELIVERY_ACCEPTED'"),
                   lambda row: row and row[0] == "API_ACK")
        pdf_copy = PdfReader(BytesIO(pdf)).pages[0].extract_text().casefold()
        max_copy = self.messages[-1][1]["text"]
        for key in ("inputs", "signs", "hypothesis", "alternatives", "confidence", "actions"):
            heading = texts.TEXT["report_" + key]
            self.assertIn(heading.casefold(), pdf_copy)
            self.assertIn(heading, max_copy)
        self.assertNotIn(case, pdf_copy + max_copy)
        self.assertEqual((len(self.uploads), sum(includes_pdf(m) for _, m in self.messages), self.crm.charges),
                         (1, 1, 1))
        self.assertEqual(self.query("SELECT actor FROM decisions")[0], release.ACTOR)
        self.assertTrue(client.get("/health").json()["commercial_executor"])

    def test_clarify_respects_hold_and_accepts_only_original_employee(self):
        self.web()
        self.forward(self.message("intake-clarify", text="/case", photos=False))
        row = self.until(lambda: self.query("SELECT case_id,state FROM max_dialogue_replies"),
                         lambda row: row and row["state"] == "READY")
        case = row["case_id"]
        self.assertEqual((self.crm.charges, self.models, self.messages), (0, [], []))
        self.deliveries_allowed()
        self.until(lambda: self.query("SELECT state FROM max_dialogue_replies"),
                   lambda row: row and row[0] == "API_ACK")
        self.assertNotIn(case, self.messages[0][1]["text"])
        self.assertIn(texts.TEXT["q_photos"], self.messages[0][1]["text"])
        supplement = f"/supplement {case}\n{guided.CASE_TEXT}"
        self.assertEqual(self.forward(self.message("foreign-supplement", subject=20002, text=supplement)), "persisted")
        self.until(lambda: len(self.messages), lambda count: count == 2)
        self.assertEqual(self.messages[-1], (20002, {"text": texts.TEXT["case_unavailable"]}))
        self.assertEqual(self.forward(self.message("owned-supplement", text=supplement)), "persisted")
        self.until(lambda: self.query("SELECT id,state FROM cases"),
                   lambda row: row and row["state"] == "AWAITING_APPROVAL")
        self.assertEqual(self.query("SELECT count(*) FROM cases")[0], 1)
        self.assertEqual(self.query("SELECT max(revision) FROM intake_revisions")[0], 2)
        self.assertEqual((self.crm.charges, len(self.models), len(self.messages)), (1, 2, 3))

    def test_dialogue_accepts_photos_and_text_in_sequence_without_repeating_known_fields(self):
        lifecycle.set_hold(self.store, lifecycle.Actor("test", "admin"), "inference", True)
        self.deliveries_allowed()
        self.web()

        def turn(mid, message=None, *, photos=()):
            event = json.loads(self.message(mid, text=message, photos=True))
            event["message"]["body"]["attachments"] = [
                event["message"]["body"]["attachments"][idx] for idx in photos
            ]
            raw = canonical(event).encode()
            self.forward(raw)
            self.until(lambda: self.query("SELECT COUNT(*) FROM max_dialogue_replies WHERE state='API_ACK'")[0],
                       lambda count: count == len(turn.responses) + 1)
            turn.responses.append(self.messages[-1][1]["text"])
            return raw

        turn.responses = []
        turn("ordinary-photo", photos=(0,))
        self.assertIn(texts.TEXT["q_photos"], turn.responses[-1])
        turn("ordinary-text", "Кукуруза. Бурые пятна по краю поля.")
        self.assertNotIn(texts.TEXT["q_growth_stage"], turn.responses[-1])
        self.assertNotIn(texts.TEXT["q_symptoms"], turn.responses[-1])
        turn("ordinary-stage", "3–4 листа")
        self.assertNotIn(texts.TEXT["q_photos"], turn.responses[-1])
        duplicate = turn("same-photo-new-message", photos=(0,))
        self.assertEqual(turn.responses[-1], texts.TEXT["unchanged"])
        self.forward(duplicate)
        turn("ordinary-second-photo", photos=(1,))
        self.assertEqual(turn.responses[-1], texts.TEXT["paused_processing"])
        self.assertEqual(self.query("SELECT COUNT(*) FROM cases")[0], 1)
        self.assertEqual(self.query("SELECT COUNT(*) FROM intake_revisions")[0], 4)
        result = json.loads(self.query("SELECT payload FROM intake_revisions ORDER BY revision DESC LIMIT 1")[0])
        self.assertEqual((result["crop"], result["text"], len(result["photos"])),
                         ("corn", "Бурые пятна по краю поля.", 2))
        self.assertEqual(result["context"], {"field_distribution": "по краю", "growth_stage": "3–4 листа"})
        video = json.loads(self.message("unsupported-video", text=None, photos=False))
        video["message"]["body"]["attachments"] = [{"type": "video", "payload": {}}]
        self.forward(canonical(video).encode())
        self.until(lambda: len(self.messages), lambda count: count == 6)
        self.assertEqual(self.messages[-1][1]["text"], texts.TEXT["unsupported"])
        self.assertEqual((self.crm.charges, self.models), (0, []))

    def test_max_measurement_record_is_attached_without_creating_a_second_job_or_charge(self):
        lifecycle.set_hold(self.store, lifecycle.Actor("test", "admin"), "inference", True)
        self.deliveries_allowed()
        self.web()
        self.forward(self.message("sample-corn-intake", text="Кукуруза. Бурые пятна на нижнем листе.", photos=True))
        self.until(lambda: self.query("SELECT COUNT(*) FROM cases")[0], lambda count: count == 1)
        self.until(lambda: self.query("SELECT COUNT(*) FROM max_dialogue_replies WHERE state='API_ACK'")[0],
                   lambda count: count == 1)
        event = self.message("sample-corn-measurement", photos=False, text=(
            "Замер урожайности: полевой журнал; 2026-10-10; площадка 1; 7; 14; 35; 300"
        ))
        self.forward(event)
        self.forward(event)
        self.until(lambda: self.query("SELECT COUNT(*) FROM max_dialogue_replies WHERE state='API_ACK'")[0],
                   lambda count: count == 2)
        revision = self.query("SELECT payload FROM intake_revisions ORDER BY revision DESC LIMIT 1")[0]
        self.assertEqual(json.loads(revision)["measurements"]["yield"]["площадка 1"]["values"], [7, 14, 35, 300])
        self.assertEqual((self.crm.charges, self.models), (0, []))
        self.assertEqual(self.query("SELECT COUNT(*) FROM cases")[0], 1)
        self.assertIn(texts.TEXT["measurement_saved"], self.messages[-1][1]["text"])

    def test_dialogue_case_choice_is_scoped_and_materials_wait_for_the_choice(self):
        self.use_crm_roster()
        lifecycle.set_hold(self.store, lifecycle.Actor("test", "admin"), "inference", True)
        self.deliveries_allowed()
        self.web()

        def send(mid, message, count, subject=10001, photos=False):
            self.forward(self.message(mid, subject=subject, text=message, photos=photos))
            self.until(lambda: len(self.messages), lambda size: size == count)
            return self.messages[-1][1]["text"]

        send("first-draft", "На кукурузе пятна.", 1)
        self.now[0] += 60
        send("new-draft", "Новое обращение", 2)
        send("second-draft", "На подсолнечнике отверстия.", 3)
        send("unrelated-draft", "На озимой пшенице пятна.", 4, subject=20002)
        listing = send("ambiguous-addition", "Симптомы усилились после дождя.", 5)
        self.assertIn("1. Подсолнечник", listing)
        self.assertIn("2. Кукуруза", listing)
        self.assertNotIn("Озимая пшеница", listing)
        self.assertEqual(self.query("SELECT COUNT(*) FROM intake_revisions")[0], 3)
        send("choose-draft", "2", 6)
        with self.store.db() as db:
            rows = [tuple(row) for row in db.execute(
                "SELECT json_extract(payload,'$.crop'),json_extract(payload,'$.text') "
                "FROM intake_revisions WHERE revision=2"
            )]
        self.assertEqual(rows, [("corn", "На кукурузе пятна.\n\nСимптомы усилились после дождя.")])
        self.assertEqual(self.crm.charges, 0)

    def test_native_start_is_idempotent_and_does_not_create_a_case(self):
        self.use_crm_roster()
        lifecycle.set_hold(self.store, lifecycle.Actor("test", "admin"), "delivery", True)
        self.web()
        raw = canonical({"update_type": "bot_started", "timestamp": 1800000000000, "chat_id": 10099,
                         "user": {"user_id": 10099, "is_bot": False}}).encode()
        self.assertEqual(self.forward(raw), "persisted")
        self.assertEqual(self.forward(raw), "persisted")
        self.until(lambda: len(self.messages), lambda count: count == 1)
        recipient, message = self.messages[0]
        self.assertEqual((recipient, message["text"], message["format"]),
                         (10099, texts.TEXT["welcome"], "markdown"))
        keyboard, = message["attachments"]
        self.assertEqual(keyboard["type"], "inline_keyboard")
        self.assertEqual(keyboard["payload"]["buttons"], [
            [{"type": "message", "text": title}] for title in
            ("Начать диагностику", "Мои обращения", "Мой доступ", "Тарифы",
             "Как пользоваться", "Связаться с поддержкой")
        ] + [[{"type": "request_contact", "text": "Поделиться номером телефона"}]])
        self.assertEqual((self.query("SELECT COUNT(*) FROM cases")[0], len(self.models), self.crm.charges),
                         (0, 0, 0))

    def test_navigation_keeps_case_and_cancel_requires_explicit_resume(self):
        self.use_crm_roster()
        lifecycle.set_hold(self.store, lifecycle.Actor("test", "admin"), "inference", True)
        self.deliveries_allowed()
        self.web()

        def send(label, recipient=10001):
            number = len(self.messages)
            self.forward(self.message(f"nav-{number}", subject=recipient, text=label, photos=False))
            self.until(lambda: len(self.messages), lambda count: count == number + 1)
            return self.messages[-1][1]

        self.assertIn("пока нет обращений", send("Мои обращения")["text"])
        self.assertIn("Доступно обращений:", send("Мой доступ")["text"])
        for label, url in (("Тарифы", "https://agroscan.pro/#pricing"),
                           ("Связаться с поддержкой", "https://agroscan.pro/#contact")):
            button = send(label)["attachments"][0]["payload"]["buttons"][0][0]
            self.assertEqual((button["type"], button["url"]), ("link", url))
        self.assertEqual(send("Как пользоваться")["text"], texts.TEXT["help"])
        self.assertEqual(send("Начать диагностику")["text"], texts.TEXT["start_new"])
        send("На кукурузе пятна.")
        initial = self.query("SELECT id,state FROM cases")
        send("Главное меню")
        history = send("Мои обращения")["text"]
        self.assertIn("Кукуруза", history)
        self.assertIn("МСК", history)
        self.assertNotIn("UTC", history)
        self.assertIn("пока нет обращений", send("Мои обращения", recipient=20002)["text"])
        send("Заметны очагами.")
        self.assertEqual(self.query("SELECT id,state FROM cases"), initial)
        self.assertEqual(self.query("SELECT COUNT(*) FROM intake_revisions")[0], 2)

        self.assertEqual(send("Отменить обращение")["text"], texts.TEXT["cancelled_detail"])
        self.assertEqual(self.query("SELECT id,state FROM cases")[1], "INTAKE_PAUSED")
        self.assertIn("обращение отменено", send("Мои обращения")["text"])
        self.assertEqual(send("1")["text"], texts.TEXT["cancelled_detail"])
        self.assertEqual(send("Дополнить обращение")["text"], texts.TEXT["selected"])
        send("Раньше пятна были только по краю.")
        self.assertEqual(self.query("SELECT id FROM cases")[0], initial["id"])
        self.assertEqual(self.query("SELECT COUNT(*) FROM cases")[0], 1)
        self.assertEqual(self.query("SELECT COUNT(*) FROM intake_revisions")[0], 3)
        self.assertEqual((self.crm.charges, self.models), (0, []))

    def test_photo_first_then_plain_text_reanalysis_and_crm_projection(self):
        from test_phenology import visual_observation

        self.prepare_closed(limit=200_000_000)
        self.outputs = visual_observation()
        prepare_approval(self)
        lifecycle.set_hold(self.store, lifecycle.Actor("test", "admin"), "inference", False)
        self.deliveries_allowed()
        self.web()
        initial = self.message("photo-first-visual", text=None)
        self.forward(initial)
        case = self.until(lambda: self.query("SELECT id,state FROM cases"),
                          lambda row: row and row["state"] == "QUALITY_CLARIFY")["id"]
        self.until(lambda: self.query("SELECT state FROM clarification_outbox WHERE phase='QUALITY_CLARIFY'"),
                   lambda row: row and row[0] == "API_ACK")
        self.assertEqual(len(self.models), 2)
        self.assertIn(texts.TEXT["q_field_distribution"], self.messages[-1][1]["text"])
        self.assertNotIn(texts.TEXT["q_crop"], self.messages[-1][1]["text"])
        self.assertNotIn(texts.TEXT["q_growth_stage"], self.messages[-1][1]["text"])
        self.assertIn(b"bbch_reference", self.models[1])
        self.assertEqual(self.crm.records[case]["photo_assessment"]["stage"]["code"], "14")
        answer = self.message("photo-first-field", text="Пятна встречаются очагами.\nРегион: RU-KDA", photos=False)
        self.forward(answer)
        self.forward(answer)
        record = self.until(lambda: self.crm.records.get(case),
                            lambda r: r and r["status"] == "DELIVERED", timeout=45)
        pdf = PdfReader(BytesIO(base64.b64decode(record["report"]["pdf_base64"])))
        self.assertIn("BBCH 14", pdf.pages[0].extract_text())
        self.assertEqual(record["photo_assessment"]["extent"]["visible"], 6)
        self.assertEqual((self.crm.charges, len(self.models), len(self.uploads)), (1, 4, 1))
        self.assertEqual(budget.summary(self.store)["cumulative_limit_micro"], 200_000_000)

    def test_no_photos_alternative_exhaustion_and_voice_resume_keep_one_charge(self):
        from test_phenology import visual_observation

        class VoiceFixture:
            def __call__(self, _audio, _media):
                return ("Четыре листа. Пятна по всему полю, края бурые. Вчера прошёл дождь. "
                        "Неделю назад была обработка.")

        self.prepare_closed(limit=200_000_000)
        obs, reason = visual_observation()
        obs["visual"]["missing_views"] = ["leaf_underside"]
        self.outputs = [obs, reason]
        self.photos["/voice"] = (b"OggS-audio-fixture", "audio/ogg")
        self.args.voice_config = "offline-voice-fixture"
        lifecycle.set_hold(self.store, lifecycle.Actor("test", "admin"), "inference", False)
        with patch("agroscan_v7.voice.LocalVoice.from_file", return_value=VoiceFixture()):
            self.deliveries_allowed()
            self.web()
        self.forward(self.message("iterative-start", text=None))
        case = self.until(lambda: self.query("SELECT id,state FROM cases"),
                          lambda row: row and row["state"] == "QUALITY_CLARIFY")["id"]
        self.until(lambda: self.query("SELECT state FROM clarification_outbox WHERE phase='QUALITY_CLARIFY'"),
                   lambda row: row and row[0] == "API_ACK")
        self.forward(self.message("field-note", text="Заметны по всему полю.", photos=False))
        self.forward(self.message("no-photos", text="Дополнительных фотографий нет.", photos=False))
        self.until(lambda: [body.get("text", "") for _, body in self.messages],
                   lambda replies: any("Сравните обе стороны" in reply for reply in replies))
        self.assertEqual(len(self.models), 2)
        self.forward(self.message("unable-to-check", text="Не могу проверить.", photos=False))
        self.until(lambda: self.query("SELECT state FROM cases")[0], lambda state: state == "QUALITY_PAUSED")
        self.assertEqual(len(self.models), 2)
        self.until(lambda: self.crm.records.get(case), lambda record: record and record["status"] == "HOLD")
        self.assertEqual(self.crm.charges, 1)
        self.assertEqual(self.query("SELECT COUNT(*) FROM reports")[0], 0)
        self.outputs = visual_observation()
        voice = json.loads(self.message("voice-return", text=None, photos=False))
        voice["message"]["body"]["attachments"] = [{"type": "audio", "payload": {"url": "https://st.max.ru/voice"}}]
        raw = canonical(voice).encode()
        self.forward(raw)
        self.forward(raw)
        record = self.until(lambda: self.crm.records.get(case),
                            lambda record: record and record["status"] == "AWAITING_AUTHORITY", timeout=45)
        self.assertEqual((self.crm.charges, len(self.models), len(record["voice_notes"])), (1, 4, 1))
        note = record["voice_notes"][0]
        self.assertIn("прошёл дождь", note["fields"]["weather"])
        self.assertIn("обработка", note["fields"]["management_history"])
        self.assertIn("4 листа", note["fields"]["growth_stage"])
        self.assertIn("по всему полю", note["fields"]["field_distribution"])
        self.assertEqual(self.query("SELECT COUNT(*) FROM cases")[0], 1)
        self.assertIn(b"earlier_visual_context", self.models[2])
        self.assertEqual(self.store.checkpoint(case, "VALIDATING", cycle=0)["quality_gate"]["status"], "CLARIFY")

    def test_visible_insects_get_targeted_questions_and_text_followup_without_another_charge(self):
        from test_phenology import pilot_sunflower_observation

        self.prepare_closed(limit=200_000_000)
        self.outputs = pilot_sunflower_observation()
        lifecycle.set_hold(self.store, lifecycle.Actor("test", "admin"), "inference", False)
        self.deliveries_allowed()
        self.web()
        self.forward(self.message("sunflower-pilot-photos", text=None))
        case = self.until(lambda: self.query("SELECT id,state FROM cases"),
                          lambda row: row and row["state"] == "QUALITY_CLARIFY")["id"]
        self.until(lambda: self.query("SELECT state FROM clarification_outbox WHERE phase='QUALITY_CLARIFY'"),
                   lambda row: row and row[0] == "API_ACK")
        result = self.store.checkpoint(case, "VALIDATING", cycle=0)
        self.assertEqual(result["quality_gate"]["status"], "CLARIFY")
        self.assertIsNone(result["photo_assessment"]["stage"])
        self.assertEqual(result["assessment"]["hypotheses"], [])
        reply = self.messages[-1][1]["text"]
        self.assertIn("На корзинке видны личинки, похожие на гусениц.", reply)
        self.assertIn(texts.PEST_LIMIT, reply)
        self.assertIn(texts.SUNFLOWER_FLOWERING, reply)
        for i, key in enumerate(("size", "feeding", "spread"), 1):
            self.assertIn(f"{i}. {texts.PEST_QUESTIONS[key]}", reply)
        for removed in ("BBCH 61", "уже видна корзинка", texts.TEXT["q_symptoms"], texts.VIEW_QUESTIONS["whole_plant"]):
            self.assertNotIn(removed, reply)

        answer = self.message("sunflower-pilot-size", text="Примерно 12 мм.", photos=False)
        self.forward(answer)
        self.until(lambda: self.messages[-1][1]["text"], lambda text: "Удалось ли увидеть" in text
                   and "Какова примерная длина" not in text)
        self.assertEqual(len(self.models), 2)
        answer = self.message("sunflower-pilot-feeding", text="Гусеницы едят цветки. Заметны очагами.", photos=False)
        self.forward(answer)
        self.forward(answer)
        self.until(lambda: self.store.checkpoint(case, "VALIDATING", cycle=1), bool)
        self.assertEqual((self.crm.charges, len(self.models), len(self.uploads)), (1, 4, 0))
        self.assertEqual(self.query("SELECT count(*) FROM cases")[0], 1)
        self.assertIn("12 мм", self.store.payload(case, cycle=1)["text"])
        self.assertIn(b"sunflower_reproductive_context", self.models[1])

    def test_idle_intake_pauses_without_spending_and_stays_resumable(self):
        from agroscan_v7.intake import DIALOGUE_IDLE_SECONDS

        self.deliveries_allowed()
        self.web()
        self.forward(self.message("idle-text", text="Подсолнечник. Пятна на листьях.", photos=False))
        case = self.until(lambda: self.query("SELECT id,state FROM cases"),
                          lambda row: row and row["state"] == "INTAKE_CLARIFY")["id"]
        with self.store.db(write=True) as db:
            db.execute("UPDATE cases SET updated=? WHERE id=?", (self.now[0] - DIALOGUE_IDLE_SECONDS, case))
        self.until(lambda: self.crm.records.get(case), lambda record: record and record["status"] == "HOLD")
        self.assertEqual((self.crm.charges, len(self.models)), (0, 0))
        self.forward(self.message("idle-return-with-photos", text=None))
        self.until(lambda: len(self.models), lambda length: length == 2)
        self.assertEqual(self.query("SELECT COUNT(*) FROM cases")[0], 1)
        self.assertEqual(self.crm.charges, 1)

    def test_hold_replay_rollback_and_no_provider_fallback(self):
        self.fail_qwen = self.lose_notice = True
        self.deliveries_allowed()
        self.web()
        sample = self.message("qwen-loss")
        self.assertEqual(self.forward(sample), "persisted")
        self.until(lambda: self.query("SELECT state FROM clarification_outbox"),
                   lambda row: row and row[0] == "UNKNOWN")
        self.assertEqual(self.query("SELECT state FROM cases")[0], "UNKNOWN_PROVIDER_OUTCOME")
        self.until(lambda: len(self.messages), lambda count: count == 2)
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
        self.assertEqual((len(self.models), len(self.messages)), (1, 2))

    def test_revocation_after_upload_stops_pdf_and_crm_report(self):
        self.revoke_at_upload = True
        self.deliveries_allowed()
        prepare_approval(self)
        self.web()
        self.forward(self.message("revoke-at-upload"))
        row = self.until(lambda: self.query("SELECT id,state FROM cases"),
                         lambda row: row and row["state"] == "UNKNOWN_DELIVERY_OUTCOME")
        self.assertEqual((len(self.uploads), self.crm.charges), (1, 1))
        self.assertEqual(len(self.messages), 1)
        body = self.messages[0][1]
        self.assertEqual(body["text"], texts.TEXT["queue"])
        self.assertEqual([attachment["type"] for attachment in body["attachments"]], ["inline_keyboard"])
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
