import base64
import hashlib
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from agroscan_v7 import commercial, delivery, lifecycle, operations, public_worker, quality, release, texts
from agroscan_v7.fixtures import envelope, synthetic_case
from agroscan_v7.max_adapter import MAXAdapter, MockMAX
from agroscan_v7.max_pilot import Receiver, app, initialize
from agroscan_v7.pipeline import Pipeline
from agroscan_v7.provider import QwenProvider
from agroscan_v7.store import Conflict, Store, canonical
import test_intelligent_diagnostics as guided
import test_public_budget as public


class MockCRM:
    """Authoritative test double. No production pricing or credentials."""

    def __init__(self):
        self.members = {"10001": ("org-a", "employee-1"), "10002": ("org-a", "employee-2"),
                        "20002": ("org-b", "employee-3")}
        self.remaining = {"org-a": 1, "org-b": 1}
        self.expiry, self.blocked = 3000, set()
        self.records, self.requests, self.acks = {}, [], {}
        self.charges, self.fail_resolve = 0, False
        self.fail_before, self.lose_after, self.wrong_ack = None, None, False
        self.transport = httpx.MockTransport(self.respond)

    def respond(self, request):
        data = json.loads(request.content)
        assert data["schema"] == commercial.VERSION and data["bot"] == "90001"
        subject = data["max_user"]
        binding = self.members.get(subject)
        if not binding or subject in self.blocked:
            return httpx.Response(403, json={"schema": commercial.VERSION, "error": "access_denied"})
        company, employee = binding
        if request.method == "POST":
            assert request.url.params["resource"] == "entitlement"
            assert set(data) == {"schema", "max_user", "bot"}
            if self.fail_resolve:
                return httpx.Response(503)
            return httpx.Response(200, json={
                "schema": commercial.VERSION, "state": "ACTIVE", "company": company,
                "employee": employee, "plan": "test", "remaining": self.remaining[company],
                "expires_at": self.expiry,
            })
        assert request.method == "PUT"
        assert request.url.params["resource"] == "case"
        case = request.url.params["key"]
        assert set(data) <= {"schema", "max_user", "bot", "company", "employee", "sequence",
                             "revision", "status", "charge", "report", "photo_assessment", "voice_notes"}
        if (data["company"], data["employee"]) != binding:
            return httpx.Response(403, json={"schema": commercial.VERSION, "error": "access_denied"})
        self.requests.append((case, data))
        if self.fail_before == data["status"]:
            return httpx.Response(503)
        key = request.headers["Idempotency-Key"]
        assert key == f'{case}:{data["sequence"]}'
        if key in self.acks:
            previous, reply = self.acks[key]
            assert previous == data
        else:
            record = self.records.get(case)
            if record and (record["company"], record["employee"]) != binding:
                return httpx.Response(403, json={"schema": commercial.VERSION, "error": "access_denied"})
            assert data["sequence"] == (record["sequence"] + 1 if record else 1)
            if data["charge"] and not (record and record["charge"]):
                if self.remaining[company] < 1:
                    return httpx.Response(422)
                self.remaining[company] -= 1
                self.charges += 1
            if data["status"] == "DELIVERED":
                pdf = base64.b64decode(data["report"]["pdf_base64"], validate=True)
                assert pdf.startswith(b"%PDF-")
                assert hashlib.sha256(pdf).hexdigest() == data["report"]["sha256"]
            else:
                assert "report" not in data
            self.records[case] = data
            reply = {
                "schema": commercial.VERSION, "company": company, "employee": employee,
                "case": "crm-" + case, "sequence": data["sequence"], "charged": data["charge"],
            }
            self.acks[key] = (data, reply)
        if self.lose_after == data["status"]:
            self.lose_after = None
            raise httpx.ReadTimeout("simulated lost reply")
        if self.wrong_ack:
            reply = {**reply, "company": "unexpected"}
        return httpx.Response(200, json=reply)


class CommercialTests(unittest.TestCase):
    def setUp(self):
        source = public.PublicBudgetTests()
        source.setUp()
        self.addCleanup(source.doCleanups)
        source.install(**getattr(self, "policy_overrides", {}))
        self.store, self.now, self.cfg = source.store, source.now, source.cfg
        self.actor = lifecycle.Actor("test", "admin")
        lifecycle.set_hold(self.store, self.actor, "delivery", False)
        env = patch.dict(os.environ, {"AGROSCAN_ACCESS_MODE": "open_beta", release.FLAG: "0"})
        env.start()
        self.addCleanup(env.stop)
        self.book = guided.catalog_fixture()
        book = patch.object(quality, "load_catalog", return_value=self.book)
        book.start()
        self.addCleanup(book.stop)
        initialize(self.store, "10001", "90001")
        self.remote = MockMAX(self.store.path.parent / "max.sqlite", {
            f"https://fixtures.invalid/{photo['id']}": (
                base64.b64decode(photo["base64"]), photo["media_type"],
            ) for photo in synthetic_case()["photos"]
        })
        self.crm = MockCRM()
        self.bridge = commercial.CRM(self.crm.transport)
        secret = "synthetic-webhook-secret-for-commercial-test"
        self.headers = {"X-Max-Bot-Api-Secret": secret}
        self.receiver = Receiver(self.store, MAXAdapter(
            self.store, self.remote, webhook_secret=secret, bot_scope="90001",
            public_beta=True, crm=self.bridge,
        ))
        self.web = self.enterContext(TestClient(app(self.receiver)))
        self.model_calls = []
        self.outputs = guided.control_outputs()
        self.provider = QwenProvider(self.cfg, transport=httpx.MockTransport(self.model))
        # Exercise the public financial ledger with a synthetic scope and a mock wire.
        self.provider.live = True
        self.messages = []
        self.notice_lost = False
        self.flow = commercial.Flow(
            self.store, self.bridge, self.provider, self.remote, httpx.MockTransport(self.notice)
        )

    def model(self, request):
        self.model_calls.append(request.content)
        data = envelope(self.outputs[(len(self.model_calls) - 1) % 2],
                        ident=f"mock-{len(self.model_calls)}")
        data["model"] = self.cfg.model
        return httpx.Response(200, json=data)

    def notice(self, request):
        recipient = int(request.url.params["user_id"])
        self.messages.append((recipient, json.loads(request.content)["text"]))
        if self.notice_lost:
            raise httpx.ReadTimeout("simulated uncertain send")
        return httpx.Response(200, json={
            "message": {"recipient": {"user_id": recipient}, "body": {"mid": "synthetic-notice"}}
        })

    def post(self, mid, *, subject=10001, text=guided.CASE_TEXT, photos=True, status=200):
        event = json.loads((Path(__file__).parent / "fixtures/max-message.json").read_text())
        event["message"]["sender"]["user_id"] = subject
        event["message"]["recipient"]["user_id"] = 90001
        event["message"]["body"].update(mid=mid, text=text)
        if not photos:
            event["message"]["body"]["attachments"] = []
        response = self.web.post("/webhook", headers=self.headers, json=event)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def accept(self, mid, **fields):
        event = self.post(mid, **fields)
        self.assertTrue(self.receiver.work_once())
        with self.store.db() as db:
            return db.execute("SELECT case_id FROM max_events WHERE event_key=?",
                              (event["event_id"],)).fetchone()[0]

    def advance(self, case):
        for _ in range(25):
            if not self.flow.tick(case):
                return
        self.fail("commercial queue did not become idle")

    def approval(self):
        private = self.store.path.parent
        evidence, result = guided.release_fixture(self.book, self.cfg.digest)
        control = private / "control-report.json"
        control.write_text(canonical(result))
        control.chmod(0o600)
        approval = private / "approval.json"
        approval.write_text(canonical({
            **evidence, "schema": release.QUALIFICATION, "control_outcome": "PASS",
            "control_report_sha256": hashlib.sha256(control.read_bytes()).hexdigest(),
            "model_config_sha256": self.cfg.digest, "database_path": str(self.store.path),
            "expires": 3000,
        }))
        approval.chmod(0o600)
        self.enterContext(patch.dict(os.environ, {
            release.FLAG: "1", "AGROSCAN_V7_AUTO_RELEASE_APPROVAL": str(approval),
            "AGROSCAN_V7_AUTO_RELEASE_APPROVAL_SHA256": hashlib.sha256(approval.read_bytes()).hexdigest(),
        }))

    def test_operational_failure_is_bounded_and_resumes_the_same_pending_charge(self):
        from agroscan_v7 import case_status

        case = self.accept("operational-failure")
        self.crm.fail_before = "RUNNING"
        for attempt in range(case_status.RETRY_LIMIT):
            self.assertFalse(self.flow.tick(case))
            with self.store.db() as db:
                row = commercial.binding_for(db, case)
                self.assertEqual(row["failures"], attempt + 1)
                if attempt:
                    self.assertEqual((row["pending"], row["sequence"]), saved)
                saved = row["pending"], row["sequence"]
            self.now[0] += 60
        self.assertEqual(operations.detail(self.store, case)["status"], "SERVICE_PAUSED")
        self.assertEqual(operations.overview(self.store)["cases"][0]["status"], "SERVICE_PAUSED")
        self.assertEqual((self.crm.charges, self.model_calls), (0, []))

        self.crm.fail_before = None
        self.assertFalse(self.flow.run_once())
        entitlement = self.bridge.resolve("90001", "10001", self.store.now())
        with self.store.db(write=True) as db:
            args = dict(entitlement=entitlement, bot="90001", recipient="10001", actor="test")
            self.assertEqual(commercial.retry_operation(self.store, db, case, self.cfg, **args), "operation")
            with self.assertRaisesRegex(Conflict, "technical_recovery_unavailable"):
                commercial.retry_operation(self.store, db, case, self.cfg, **args)
            row = commercial.binding_for(db, case)
            self.assertEqual((row["pending"], row["sequence"]), saved)
        self.advance(case)
        self.assertEqual((self.crm.charges, len(self.model_calls)), (1, 2))

    def test_autonomous_max_to_crm_and_restart_after_lost_crm_ack(self):
        case = self.accept("full", text=guided.CASE_TEXT + "\nПочта user@example.invalid")
        self.assertEqual(self.post("full", text=guided.CASE_TEXT + "\nПочта user@example.invalid")["status"],
                         "duplicate")
        self.crm.lose_after = "RUNNING"
        self.advance(case)
        self.assertEqual((self.crm.charges, self.model_calls), (1, []))
        self.assertFalse(Pipeline(self.store, self.provider).run_once())
        self.now[0] += 3
        self.flow.store = Store(self.store.path, now=lambda: self.now[0])
        self.advance(case)
        self.assertEqual(self.store.inspect(case)["state"], "AWAITING_APPROVAL")
        self.assertEqual(self.remote.count(), 0)
        with self.assertRaisesRegex(Conflict, "commercial_release_authority_required"):
            lifecycle.decide(self.store, self.actor, self.store.checkpoint(case, "RENDERING")["report_id"], "APPROVE")
        self.assertEqual(len(self.model_calls), 2)
        self.assertNotIn(b"user@example.invalid", b"".join(self.model_calls))
        self.assertNotIn(b"employee-1", b"".join(self.model_calls))
        self.approval()
        self.crm.fail_before = "DELIVERED"
        self.advance(case)
        self.assertEqual(self.remote.count(), 1)
        self.assertEqual(self.store.inspect(case)["state"], "DELIVERY_ACCEPTED")
        self.assertEqual(self.crm.records[case]["status"], "AWAITING_AUTHORITY")
        self.crm.fail_before = None
        self.now[0] += 3
        self.crm.lose_after = "DELIVERED"
        self.advance(case)
        self.now[0] += 3
        self.advance(case)
        self.assertEqual(self.crm.records[case]["status"], "DELIVERED")
        self.assertEqual((self.remote.count(), self.crm.charges), (1, 1))
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT actor FROM decisions").fetchone()[0], release.ACTOR)
            self.assertEqual(db.execute("SELECT count(*) FROM max_delivery_use").fetchone()[0], 1)
        metrics = operations.overview(self.store)["commercial"]
        self.assertEqual(metrics["crm_charged"], 1)
        self.assertTrue(metrics["provider_cost"][0]["reported_micro"] > 0)
        self.assertNotIn("employee-1", canonical(metrics))

    def test_clarify_and_supplement_are_isolated_and_charge_once(self):
        case = self.accept("draft", text="/case", photos=False)
        self.notice_lost = True
        self.advance(case)
        self.assertEqual(self.crm.records[case]["status"], "CLARIFY")
        self.assertNotIn(case, self.messages[0][1])
        self.assertIn(texts.TEXT["q_crop"], self.messages[0][1])
        self.assertEqual(self.crm.charges, 0)
        for subject in (10002, 20002):
            self.post(f"alien-{subject}", subject=subject, text=f"/supplement {case}", status=403)
        self.crm.members["10001"] = ("org-b", "employee-3")
        self.post("moved", text=f"/supplement {case}", status=403)
        self.crm.members["10001"] = ("org-a", "employee-1")
        self.assertEqual(self.accept("supplement", text=f"/supplement {case}\n{guided.CASE_TEXT}"), case)
        self.advance(case)
        self.assertEqual(self.crm.charges, 1)
        self.assertEqual(len(self.messages), 1)
        self.assertEqual(self.crm.records[case]["revision"], 2)
        self.assertEqual(self.post("supplement", text=f"/supplement {case}\n{guided.CASE_TEXT}")["status"],
                         "duplicate")
        self.assertEqual(self.accept("exhausted", subject=10002), None)

    def test_hold_sends_safe_notice_and_never_issues_pdf(self):
        self.outputs[1]["uncertainty"] = "Примените 4 л/га."
        case = self.accept("hold")
        self.advance(case)
        self.assertEqual(self.store.inspect(case)["state"], "QUALITY_HOLD")
        self.assertEqual(self.crm.records[case]["status"], "HOLD")
        (recipient, notice), = self.messages
        self.assertEqual(recipient, 10001)
        self.assertIn(texts.TEXT["preliminary_title"], notice)
        self.assertIn(texts.TEXT["hold_treatment"], notice)
        self.assertNotIn("4 л/га", notice)
        self.assertEqual(self.remote.count(), 0)
        self.assertEqual(self.crm.charges, 1)
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM reports").fetchone()[0], 0)

    def test_quality_clarification_keeps_revision_and_does_not_restart_spending(self):
        self.outputs[0]["missing_evidence"] = ["Нужен дополнительный снимок."]
        self.outputs[1]["hypotheses"][0]["confidence"] = "medium"
        case = self.accept("quality-clarify")
        self.advance(case)
        self.assertEqual(self.store.inspect(case)["state"], "QUALITY_CLARIFY")
        self.assertEqual(self.crm.records[case]["status"], "CLARIFY")
        self.assertNotIn(case, self.messages[0][1])
        self.assertIn(texts.TEXT["q_alternatives"], self.messages[0][1])
        self.assertEqual(self.accept("quality-more", text=f"/supplement {case}\nПогода: ясно"), case)
        self.advance(case)
        self.assertEqual(self.crm.records[case]["revision"], 2)
        self.assertEqual(self.store.inspect(case)["state"], "QUALITY_PAUSED")
        self.assertEqual(self.crm.records[case]["status"], "HOLD")
        self.assertEqual((self.crm.charges, len(self.model_calls), self.remote.count()), (1, 2, 0))

    def test_expiry_revocation_and_limit_race_fail_closed(self):
        a = self.accept("first")
        b = self.accept("second", subject=10002)
        other = self.accept("other", subject=20002)
        self.assertTrue(self.flow.tick(a))
        self.assertFalse(self.flow.tick(b))
        self.assertEqual(commercial_binding(self.store, b)["error"], "crm_quota_exhausted")
        self.assertTrue(self.flow.tick(other))
        self.crm.blocked.add("10001")
        self.advance(a)
        self.assertEqual(commercial_binding(self.store, a)["error"], "crm_access_denied")
        self.crm.expiry = self.now[0]
        self.advance(other)
        self.assertEqual(commercial_binding(self.store, other)["error"], "crm_access_denied")
        self.assertEqual(self.crm.charges, 2)
        self.assertEqual(self.model_calls, [])

    def test_uncertain_max_delivery_is_never_retried_or_mirrored_as_delivered(self):
        case = self.accept("lost-max")
        self.remote.mode = "lose_ack"
        self.approval()
        self.advance(case)
        self.advance(case)
        self.assertEqual(self.remote.count(), 1)
        self.assertEqual(self.crm.records[case]["status"], "DELIVERY_UNKNOWN")
        self.assertNotIn("report", self.crm.records[case])
        self.assertFalse(delivery.run_once(self.store, self.remote))
        self.assertFalse(public_worker.run_once(
            self.store, Pipeline(self.store, self.provider), lambda _: self.remote
        ))
        self.flow.reconcile_mock_delivery(case, self.actor)
        self.advance(case)
        self.assertEqual(self.crm.records[case]["status"], "DELIVERED")
        self.assertEqual((self.remote.count(), self.crm.charges), (1, 1))

    def test_expiry_after_automatic_approval_prevents_pdf_send(self):
        case = self.accept("expire-before-send")
        self.approval()
        for _ in range(16):
            self.assertTrue(self.flow.tick(case))
            if self.store.inspect(case)["state"] == "DELIVERING":
                break
        self.assertEqual(self.store.inspect(case)["state"], "DELIVERING")
        self.crm.expiry = self.now[0]
        self.advance(case)
        self.assertEqual(self.remote.count(), 0)
        self.assertEqual(commercial_binding(self.store, case)["error"], "crm_access_denied")

    def test_crm_outage_and_bad_ack_do_not_allow_inference(self):
        case = self.accept("outage")
        self.crm.fail_resolve = True
        self.advance(case)
        self.assertEqual(commercial_binding(self.store, case)["error"], "crm_unavailable")
        self.crm.fail_resolve = False
        self.crm.wrong_ack = True
        self.now[0] += 3
        self.advance(case)
        self.assertEqual(commercial_binding(self.store, case)["error"], "crm_ack_mismatch")
        self.assertEqual((self.crm.charges, self.model_calls), (1, []))
        with self.assertRaisesRegex(Conflict, "commercial_live_transport_disabled"):
            commercial.CRM(httpx.HTTPTransport())


def commercial_binding(store, case):
    with store.db() as db:
        return commercial.binding_for(db, case)
