from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
import json
import base64
import os
from unittest.mock import patch
from pathlib import Path
import tempfile
import unittest
import httpx
from agroscan_v7 import budget
from agroscan_v7.store import Store
from agroscan_v7.provider import QwenConfig, QwenProvider, build_request, _exchange
from agroscan_v7.pipeline import Pipeline, normalize
from agroscan_v7.fixtures import (
    synthetic_case,
    envelope,
)


class PublicBudgetTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now = [1000]
        self.store = Store.create(
            Path(self.tmp.name).resolve() / "public.sqlite", now=lambda: self.now[0]
        )
        self.cfg = QwenConfig(
            provider="proxyapi",
            model="qwen/qwen4-max",
            endpoint="https://api.proxyapi.ru/v1/chat/completions",
            api_key="synthetic-secret",
            max_input_tokens=100000,
            max_output_tokens=4096,
            connect_timeout_seconds=10,
            read_timeout_seconds=180,
            write_timeout_seconds=30,
            pool_timeout_seconds=10,
        )
        self.old = budget.BudgetPolicy(
            self.cfg.digest,
            10000,
            provider="proxyapi",
            model=self.cfg.model,
            currency="RUB",
            global_micro=200000000,
            daily_micro=200000000,
            request_micro=33695400,
            case_micro=67390800,
            opening_exposure_micro=172947400,
            input_rate=300000000,
            output_rate=900000000,
        )
        budget.authorize_offline(self.store, self.old)
        self.policy = replace(
            self.old,
            scope="public_beta",
            global_micro=3000000000,
            daily_micro=3000000000,
            expires=4600,
            evidence_expires=4600,
            activation_exposure_micro=172947400,
            external_headroom_micro=985635580,
            database_path=str(self.store.path),
            template_sha256=budget.template_digest(),
            approval_reference="owner-3000",
            authorization_basis="local_limit_with_accepted_external_risk",
            external_overspend_risk_accepted=True,
            risk_acceptance_reference="owner",
            provider_key_budget_status="OWNER_REPORTED",
        )

    def install(self, **kw):
        p = replace(self.policy, **kw)
        with self.store.db(write=True) as db:
            db.execute("UPDATE controls SET inference_hold=1,delivery_hold=1")
        budget.authorize_public_beta(self.store, p, expected_exposure_micro=172947400)
        with self.store.db(write=True) as db:
            db.execute("UPDATE controls SET inference_hold=0")
        return p

    def request(self):
        return build_request(
            self.cfg,
            prompt="observation stage JSON",
            context={},
            images=normalize(synthetic_case())["images"],
        )

    def job(self, mid):
        case = self.store.accept(
            source="public", message_id=mid, payload=synthetic_case()
        )
        job = self.store.claim(case_id=case, lease_seconds=260)
        self.store.complete(job["lease"], normalize(synthetic_case()))
        return self.store.claim(case_id=case, lease_seconds=260)

    def test_history_and_immutable_authority(self):
        self.install()
        with self.store.db() as db:
            self.assertEqual(
                json.loads(
                    db.execute("SELECT policy FROM budget_authority").fetchone()[0]
                )["scope"],
                "offline",
            )
        self.assertEqual(
            budget.summary(self.store)["retained_exposure_micro"], 172947400
        )
        reopened = Store(self.store.path, now=lambda: self.now[0])
        with reopened.db() as db:
            self.assertEqual(budget.policy_for(db).global_micro, 3000000000)

    def test_external_budget_and_expiry_prevent_dispatch(self):
        self.install(external_headroom_micro=1)
        job = self.job("a")
        with self.assertRaises(budget.FinancialHold):
            budget.reserve(
                self.store, job["lease"], self.request(), self.cfg, live=True
            )
        self.now[0] = 4600
        with self.assertRaises(budget.FinancialHold):
            QwenProvider.for_public_beta(self.cfg, self.store)

    def test_client_revocation_prevents_reservation_and_dispatch(self):
        from agroscan_v7 import access, lifecycle

        self.install()
        actor = lifecycle.Actor("test", "admin")
        grant = access.issue(self.store, actor, "10001", quota=2, expires=3000)
        first, second = [self.job(name) for name in ("reserved", "unreserved")]
        with self.store.db(write=True) as db:
            for job in (first, second):
                db.execute("INSERT INTO admissions VALUES(?,?,?)",
                           (job["case_id"], grant["id"], "10001"))
        request = self.request()
        budget.reserve(self.store, first["lease"], request, self.cfg, live=True)
        access.revoke(self.store, actor, grant["id"])
        with self.assertRaisesRegex(budget.FinancialHold, "client_blocked"):
            budget.reserve(self.store, second["lease"], request, self.cfg, live=True)
        with self.assertRaisesRegex(budget.FinancialHold, "client_blocked"):
            budget.dispatch(self.store, first["lease"], request, self.cfg, live=True)
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM dispatch_receipts").fetchone()[0], 0)

    def test_expired_authority_keeps_health_available_without_executors(self):
        from agroscan_v7.service import public_authority_ready, create_app
        from fastapi.testclient import TestClient

        self.install()
        self.assertTrue(public_authority_ready(self.store))
        self.now[0] = 4600
        self.assertFalse(public_authority_ready(self.store))
        with TestClient(create_app(self.store, None)) as client:
            response = client.get("/health")
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.json()["financial_hold"])
            self.assertFalse(response.json()["inference_executor"])
            self.assertFalse(response.json()["delivery_executor"])
        self.assertEqual(
            budget.summary(self.store)["retained_exposure_micro"], 172947400
        )

    def test_external_headroom_must_cover_both_stages(self):
        self.install(external_headroom_micro=40_000_000)
        job = self.job("two-stage-budget")
        with self.assertRaisesRegex(budget.FinancialHold, "external_budget_exhausted"):
            budget.reserve(
                self.store, job["lease"], self.request(), self.cfg, live=True
            )
        with self.store.db() as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM provider_calls").fetchone()[0], 0
            )

    def test_concurrent_reservations_and_restart_no_duplicate(self):
        self.install()
        jobs = [self.job(str(i)) for i in range(2)]
        req = self.request()

        def reserve(job):
            try:
                budget.reserve(self.store, job["lease"], req, self.cfg, live=True)
                return True
            except budget.FinancialHold:
                return False

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(reserve, jobs)), 1)
        with self.store.db() as db:
            row = db.execute(
                "SELECT j.lease FROM provider_calls c JOIN jobs j ON c.job_id=j.id"
            ).fetchone()
        budget.dispatch(self.store, row[0], req, self.cfg, live=True)
        with self.assertRaises(budget.FinancialHold):
            budget.dispatch(
                Store(self.store.path, now=lambda: self.now[0]),
                row[0],
                req,
                self.cfg,
                live=True,
            )
        self.now[0] += 261
        self.store.recover()
        self.assertGreater(budget.summary(self.store)["unknown_micro"], 0)
        self.assertGreater(
            budget.summary(self.store)["retained_exposure_micro"], 172947400
        )

    def test_owner_cap_and_historical_mismatch(self):
        with self.assertRaises(budget.FinancialHold):
            self.install(global_micro=3000000001)
        with self.assertRaises(budget.FinancialHold):
            self.install(opening_exposure_micro=0)
        self.install(global_micro=3000000000, daily_micro=3000000000)
        with self.store.db() as db:
            self.assertEqual(budget.policy_for(db).global_micro, 3000000000)

    def test_two_stage_mock_pipeline(self):
        from test_intelligent_diagnostics import CASE_TEXT, catalog_fixture, control_outputs

        self.install()
        catalog = patch("agroscan_v7.quality.load_catalog", return_value=catalog_fixture())
        catalog.start()
        self.addCleanup(catalog.stop)
        calls = []

        def respond(req):
            calls.append(1)
            content = json.loads(req.content)["messages"][1]["content"]
            context = json.loads(content[0]["text"])["context"]
            self.assertEqual(context["field_distribution"], "край поля")
            self.assertEqual(context["weather"], "дождь")
            value = envelope(
                control_outputs()[len(calls) - 1],
                ident="mock-" + str(len(calls)),
            )
            value["model"] = self.cfg.model
            return httpx.Response(200, json=value)

        class MockPublic(QwenProvider):
            def execute_reserved(obj, store, lease, request):
                budget.dispatch(store, lease, request, obj.config, live=True)
                return _exchange(obj.config, request, obj._transport)

        provider = MockPublic(self.cfg, transport=httpx.MockTransport(respond))
        provider.live = True
        from agroscan_v7.max_adapter import MAXAdapter, MockMAX
        from agroscan_v7.max_pilot import initialize, Receiver, authorize_delivery
        from agroscan_v7.store import canonical
        from agroscan_v7 import report, lifecycle, public_worker

        env = patch.dict(os.environ, {"AGROSCAN_ACCESS_MODE": "open_beta"})
        env.start()
        self.addCleanup(env.stop)
        initialize(self.store, "130068606", "390349358")
        event = json.loads(
            (Path(__file__).parent / "fixtures/max-message.json").read_text()
        )
        event["message"]["recipient"]["user_id"] = 390349358
        event["message"]["body"]["mid"] = "mid.public.1"
        event["message"]["body"]["text"] = CASE_TEXT
        photos = synthetic_case()["photos"]
        remote = MockMAX(
            Path(self.tmp.name).resolve() / "max.sqlite",
            {
                f"https://fixtures.invalid/photo-{i + 1}": (
                    base64.b64decode(p["base64"]),
                    p["media_type"],
                )
                for i, p in enumerate(photos)
            },
        )
        secret = "public-webhook-secret-32-characters"
        receiver = Receiver(
            self.store,
            MAXAdapter(self.store, remote, webhook_secret=secret, public_beta=True),
        )
        headers = {"X-Max-Bot-Api-Secret": secret}
        self.assertEqual(
            receiver.accept(canonical(event).encode(), headers)["route"], "v7"
        )
        receiver.accept(canonical(event).encode(), headers)
        self.assertTrue(receiver.work_once())
        self.assertFalse(receiver.work_once())
        with self.store.db() as db:
            case = db.execute("SELECT id FROM cases").fetchone()[0]
        pipe = Pipeline(self.store, provider, case_id=case)
        while pipe.run_once():
            pass
        self.assertEqual(len(calls), 2)
        self.assertIsNotNone(self.store.checkpoint(case, "VALIDATING"))
        self.assertGreater(budget.summary(self.store)["reported_micro"], 0)
        self.assertTrue(report.run_once(self.store))
        rid = self.store.checkpoint(case, "RENDERING")["report_id"]
        actor = lifecycle.Actor("reviewer", "admin")
        self.assertFalse(public_worker.run_once(self.store, pipe, lambda _: remote))
        lifecycle.decide(self.store, actor, rid, "APPROVE")
        lifecycle.set_hold(self.store, actor, "delivery", False)
        with self.store.db() as db:
            outbox = db.execute("SELECT id FROM outbox").fetchone()[0]
        old = authorize_delivery(self.store, actor, outbox, expires=1001, public_beta=True)
        self.now[0] = 1001
        self.assertTrue(public_worker.run_once(self.store, pipe, lambda _: remote))
        self.assertEqual(remote.count(), 1)
        self.assertFalse(public_worker.run_once(self.store, pipe, lambda _: remote))
        with self.store.db() as db:
            self.assertNotEqual(db.execute("SELECT permit_id FROM max_delivery_use").fetchone()[0], old)
