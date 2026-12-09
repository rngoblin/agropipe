import base64
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from io import BytesIO
import json
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from pypdf import PdfReader
from agroscan_v7 import access, delivery, lifecycle, report, operations
from agroscan_v7.budget import OfflinePolicy, authorize_offline, summary
from agroscan_v7.dashboard import create_app
from agroscan_v7.fixtures import synthetic_case, transport
from agroscan_v7.max_adapter import MAXAdapter, MockMAX
from agroscan_v7.pipeline import Pipeline
from agroscan_v7.provider import QwenConfig, QwenProvider
from agroscan_v7.store import Store, Conflict, canonical

ADMIN = lifecycle.Actor("test-admin", "admin")
OPERATOR = lifecycle.Actor("test-operator", "operator")
HEADERS = {"X-Max-Bot-Api-Secret": "synthetic-webhook-secret-32-characters"}
EVENT = json.loads((Path(__file__).parent / "fixtures/max-message.json").read_text())


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.clock = [1000.0]
        self.store = Store.create(self.root / "v7.sqlite", now=lambda: self.clock[0])
        self.config = QwenConfig()
        authorize_offline(self.store, OfflinePolicy(self.config.digest, 10000))
        images = synthetic_case()["photos"]
        attachments = {
            f"https://fixtures.invalid/photo-{n + 1}": (
                base64.b64decode(p["base64"]),
                p["media_type"],
            )
            for n, p in enumerate(images)
        }
        self.max = MockMAX(self.root / "mock-remote.sqlite", attachments)
        self.adapter = MAXAdapter(
            self.store, self.max, webhook_secret=HEADERS["X-Max-Bot-Api-Secret"]
        )
        self.pipeline = Pipeline(
            self.store, QwenProvider(self.config, transport=transport())
        )
        self.grant = access.issue(self.store, ADMIN, "10001", quota=10, expires=9000)
        access.activate(self.store, self.grant["token"], "10001")

    def tearDown(self):
        self.temp.cleanup()

    def receive(self, event=None):
        return self.adapter.receive(canonical(event or EVENT).encode(), HEADERS)

    def rendered(self, event=None):
        case = self.receive(event)["case_id"]
        while self.pipeline.run_once():
            pass
        report.run_once(self.store)
        self.assertEqual(self.store.inspect(case)["state"], "AWAITING_APPROVAL")
        with self.store.db() as db:
            rid = db.execute(
                "SELECT id FROM reports WHERE case_id=? ORDER BY revision DESC", (case,)
            ).fetchone()[0]
        return case, rid

    def approve(self, case, rid):
        lifecycle.decide(self.store, OPERATOR, rid, "APPROVE")
        lifecycle.set_hold(self.store, ADMIN, "delivery", False)

    def test_full_mock_max_e2e_three_crops_backup_restart(self):
        with patch.object(
            socket.socket, "connect", side_effect=AssertionError("network forbidden")
        ):
            for crop in ("sunflower", "corn", "winter_wheat"):
                event = deepcopy(EVENT)
                event["message"]["body"]["mid"] = crop
                event["message"]["body"]["text"] = crop + "\nСинтетический пример"
                case, rid = self.rendered(event)
                self.assertEqual(self.receive(event)["case_id"], case)
                self.approve(case, rid)
                restarted = Store(self.store.path, now=lambda: self.clock[0])
                self.assertTrue(delivery.run_once(restarted, self.max))
                self.assertFalse(delivery.run_once(restarted, self.max))
                self.assertEqual(restarted.inspect(case)["state"], "SENT")
                self.assertEqual(self.receive(event)["case_id"], case)
            backup = self.store.backup(self.root / "restore.sqlite")
            self.assertEqual(backup.inspect(case), self.store.inspect(case))
            self.assertEqual(summary(backup), summary(self.store))
            self.assertEqual(self.max.count(), 3)
            self.assertFalse(delivery.run_once(backup, self.max))
            with backup.db() as db:
                self.assertEqual(
                    db.execute("SELECT count(*) FROM reports").fetchone()[0], 3
                )

    def test_pdf_reproducible_structure_and_four_photos(self):
        case, rid = self.rendered()
        with self.store.db() as db:
            pdf = db.execute("SELECT pdf FROM reports WHERE id=?", (rid,)).fetchone()[0]
        reader = PdfReader(BytesIO(pdf))
        text = reader.pages[0].extract_text()
        self.assertEqual(len(reader.pages), 1)
        self.assertEqual(len(reader.pages[0].images), 4)
        for heading in (
            "Агрономическое заключение",
            "Подсолнечник",
            "КЛЮЧЕВЫЕ НАБЛЮДЕНИЯ",
            "ВОЗМОЖНЫЕ ПРИЧИНЫ",
            "ПРАКТИЧЕСКИЕ ДЕЙСТВИЯ",
            "Ограничения оценки",
        ):
            self.assertIn(heading, text)
        self.assertNotIn("ЧЕРНОВИК", text)
        self.assertNotIn("photo-1", text)
        again = report.render(
            case,
            1,
            self.store.checkpoint(case, "NORMALIZING"),
            self.store.checkpoint(case, "VALIDATING"),
        )
        self.assertEqual(PdfReader(BytesIO(again)).pages[0].extract_text(), text)

    def test_report_overflow_and_external_fetch_denied(self):
        case = self.receive()["case_id"]
        while self.pipeline.run_once():
            pass
        result = self.store.checkpoint(case, "VALIDATING")
        large = deepcopy(result)
        large["observations"]["uncertainty"] = "Длинное пояснение. " * 100
        large["assessment"]["uncertainty"] = " ".join(
            f"Неизвестное ограничение {i}." for i in range(40)
        )
        large["assessment"]["missing_information"] = [
            f"{i}: " + "Необходимо уточнение. " * 40 for i in range(20)
        ]
        with self.assertRaises(report.ReportError):
            report.render(case, 1, self.store.checkpoint(case, "NORMALIZING"), large)
        with self.assertRaises(report.ReportError):
            report.fetch("file:///etc/passwd")
        with self.assertRaises(report.ReportError):
            report.fetch("https://example.com/image")

    def test_composition_failure_is_visible_and_preserves_analysis(self):
        case = self.receive()["case_id"]
        while self.pipeline.run_once():
            pass
        original = self.store.checkpoint(case, "VALIDATING")
        with patch(
            "agroscan_v7.report.ReportComposer.compose",
            side_effect=report.CompositionError(
                "composition_requires_review:uncertainty"
            ),
        ):
            report.run_once(self.store, case_id=case)
        self.assertEqual(self.store.checkpoint(case, "VALIDATING"), original)
        with self.store.db() as db:
            job = db.execute(
                "SELECT * FROM jobs WHERE case_id=? AND stage='RENDERING'", (case,)
            ).fetchone()
            outcome = db.execute(
                "SELECT o.status FROM outcomes o JOIN attempts a ON a.id=o.attempt_id WHERE a.job_id=?",
                (job["id"],),
            ).fetchone()[0]
            self.assertEqual(outcome, "report_composition_requires_review")
            self.assertEqual(
                db.execute(
                    "SELECT count(*) FROM reports WHERE case_id=?", (case,)
                ).fetchone()[0],
                0,
            )

    def test_missing_rendered_photos_cannot_publish(self):
        case = self.receive()["case_id"]
        while self.pipeline.run_once():
            pass
        original_fetch = report.fetch

        def missing_image(url, *args, **kwargs):
            if url.startswith("data:"):
                return report.URLFetcherResponse(
                    url, body=b"", headers={"Content-Type": "image/jpeg"}
                )
            return original_fetch(url, *args, **kwargs)

        with patch.object(report, "fetch", side_effect=missing_image):
            with self.assertRaises(report.ReportError):
                report.render(
                    case,
                    1,
                    self.store.checkpoint(case, "NORMALIZING"),
                    self.store.checkpoint(case, "VALIDATING"),
                )
        self.assertEqual(self.store.inspect(case)["state"], "RENDERING")

    def test_malformed_webhook_and_oversized_commands_fail_closed(self):
        with self.assertRaises(Conflict):
            self.adapter.receive(
                canonical(EVENT).encode(), {"X-Max-Bot-Api-Secret": "неверный"}
            )
        token = "synthetic-admin-token-not-real-0001"
        client = TestClient(
            create_app(self.store, self.max, {token: ADMIN}, max_adapter=self.adapter)
        )
        self.assertEqual(
            client.post(
                "/webhook", headers={**HEADERS, "Content-Length": "bad"}, content=b"{}"
            ).status_code,
            400,
        )
        self.assertEqual(
            client.post(
                "/api/command",
                headers={
                    "Authorization": "Bearer " + token,
                    "Content-Type": "application/json",
                },
                content=b"x" * 4097,
            ).status_code,
            413,
        )

    def test_render_failure_operator_retry_and_crash(self):
        case = self.receive()["case_id"]
        while self.pipeline.run_once():
            pass
        report.run_once(self.store, renderer=lambda *_: b"not pdf")
        self.assertEqual(self.store.inspect(case)["state"], "BLOCKED")
        lifecycle.retry_local(self.store, OPERATOR, case)

        def die(*_):
            raise SystemExit("crash")

        with self.assertRaises(SystemExit):
            report.run_once(self.store, renderer=die)
        self.clock[0] += 121
        self.assertEqual(self.store.recover(), 1)
        self.clock[0] += 10
        report.run_once(self.store)
        self.assertEqual(self.store.inspect(case)["state"], "AWAITING_APPROVAL")
        with self.store.db() as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM reports").fetchone()[0], 1
            )

    def test_approval_race_and_rejected_revision(self):
        case, rid = self.rendered()

        def decide(action):
            try:
                lifecycle.decide(self.store, OPERATOR, rid, action)
                return action
            except Conflict:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(decide, ["APPROVE", "REJECT"]))
        self.assertEqual(sum(r is not None for r in results), 1)
        with self.store.db() as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM decisions").fetchone()[0], 1
            )
        if "REJECT" in results:
            self.assertFalse(delivery.run_once(self.store, self.max))
            lifecycle.revise(self.store, OPERATOR, case)
            report.run_once(self.store)
            with self.store.db() as db:
                self.assertEqual(
                    db.execute("SELECT count(*) FROM reports").fetchone()[0], 2
                )
        else:
            with self.assertRaises(Conflict):
                lifecycle.revise(self.store, OPERATOR, case)

    def test_rejection_never_delivers_revision_has_new_identity(self):
        case, rid = self.rendered()
        lifecycle.decide(self.store, OPERATOR, rid, "REJECT")
        lifecycle.set_hold(self.store, ADMIN, "delivery", False)
        self.assertFalse(delivery.run_once(self.store, self.max))
        lifecycle.revise(self.store, OPERATOR, case)
        report.run_once(self.store)
        with self.store.db() as db:
            rows = db.execute(
                "SELECT id,digest FROM reports ORDER BY revision"
            ).fetchall()
        self.assertNotEqual(rows[0]["id"], rows[1]["id"])
        self.assertNotEqual(rows[0]["digest"], rows[1]["digest"])
        with self.assertRaises(Conflict):
            lifecycle.decide(self.store, OPERATOR, rid, "APPROVE")
        lifecycle.decide(self.store, OPERATOR, rows[1]["id"], "APPROVE")
        delivery.run_once(self.store, self.max)
        self.assertEqual(self.max.count(), 1)

    def test_delivery_hold_and_inference_hold(self):
        case = self.receive()["case_id"]
        lifecycle.set_hold(self.store, ADMIN, "inference", True)
        self.assertFalse(self.pipeline.run_once())
        self.assertEqual(self.store.inspect(case)["state"], "RECEIVED")
        lifecycle.set_hold(self.store, ADMIN, "inference", False)
        while self.pipeline.run_once():
            pass
        report.run_once(self.store)
        rid = self.store.checkpoint(case, "RENDERING")["report_id"]
        lifecycle.decide(self.store, OPERATOR, rid, "APPROVE")
        self.assertFalse(delivery.run_once(self.store, self.max))
        self.assertTrue(summary(self.store)["live_hold"])
        with self.assertRaises(Conflict):
            lifecycle.set_hold(self.store, OPERATOR, "delivery", False)

    def test_revoked_delivery_does_not_block_other_clients(self):
        old_case, old_report = self.rendered()
        self.approve(old_case, old_report)
        access.revoke(self.store, ADMIN, self.grant["id"])
        grant = access.issue(self.store, ADMIN, "20002", quota=1, expires=9000)
        access.activate(self.store, grant["token"], "20002")
        event = deepcopy(EVENT)
        event["message"]["sender"]["user_id"] = 20002
        event["message"]["body"]["mid"] = "second-client"
        case, rid = self.rendered(event)
        self.approve(case, rid)
        self.assertTrue(delivery.run_once(self.store, self.max))
        self.assertEqual(self.store.inspect(case)["state"], "SENT")
        self.assertEqual(self.store.inspect(old_case)["state"], "DELIVERING")
        self.assertFalse(delivery.run_once(self.store, self.max))
        self.assertEqual(self.max.count(), 1)

    def test_ambiguous_delivery_reconcile_no_resend(self):
        case, rid = self.rendered()
        self.approve(case, rid)
        self.max.mode = "lose_ack"
        delivery.run_once(self.store, self.max)
        self.assertEqual(self.store.inspect(case)["state"], "UNKNOWN_DELIVERY_OUTCOME")
        self.assertFalse(delivery.run_once(self.store, self.max))
        self.assertEqual(self.max.count(), 1)
        restored = self.store.backup(self.root / "unknown.sqlite")
        with restored.db() as db:
            oid = db.execute("SELECT id FROM outbox").fetchone()[0]
        delivery.reconcile(restored, OPERATOR, oid, self.max)
        self.assertEqual(restored.inspect(case)["state"], "SENT")
        self.assertFalse(delivery.run_once(restored, self.max))
        with restored.db() as db:
            self.assertEqual(
                db.execute("SELECT status FROM delivery_outcomes").fetchone()[0],
                "UNKNOWN",
            )

    def test_delivery_crash_restart_and_unresolved_failure(self):
        case, rid = self.rendered()
        self.approve(case, rid)
        self.max.mode = "crash_after_send"
        with self.assertRaises(SystemExit):
            delivery.run_once(self.store, self.max)
        self.clock[0] += 61
        delivery.recover(self.store)
        self.assertEqual(self.max.count(), 1)
        self.assertFalse(delivery.run_once(self.store, self.max))
        with self.store.db() as db:
            oid = db.execute("SELECT id FROM outbox").fetchone()[0]
        delivery.reconcile(self.store, OPERATOR, oid, self.max)
        self.assertEqual(self.store.inspect(case)["state"], "SENT")

    def test_failure_before_send_is_conservatively_unknown(self):
        case, rid = self.rendered()
        self.approve(case, rid)
        self.max.mode = "fail_before_send"
        delivery.run_once(self.store, self.max)
        with self.store.db() as db:
            oid = db.execute("SELECT id FROM outbox").fetchone()[0]
        with self.assertRaises(Conflict):
            delivery.reconcile(self.store, OPERATOR, oid, self.max)
        self.assertEqual(self.max.count(), 0)
        self.assertFalse(delivery.run_once(self.store, self.max))

    def test_stale_render_and_delivery_workers(self):
        case = self.receive()["case_id"]
        while self.pipeline.run_once():
            pass

        def late(*args):
            pdf = report.render(*args)
            self.clock[0] += 121
            self.store.recover()
            return pdf

        with self.assertRaises(Conflict):
            report.run_once(self.store, renderer=late)
        with self.store.db() as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM reports").fetchone()[0], 0
            )
        self.clock[0] += 10
        report.run_once(self.store)
        rid = self.store.checkpoint(case, "RENDERING")["report_id"]
        self.approve(case, rid)
        send = self.max.send_pdf

        def late_send(*args):
            ack = send(*args)
            self.clock[0] += 61
            delivery.recover(self.store)
            return ack

        with (
            patch.object(self.max, "send_pdf", side_effect=late_send),
            self.assertRaises(Conflict),
        ):
            delivery.run_once(self.store, self.max)
        self.assertEqual(self.store.inspect(case)["state"], "UNKNOWN_DELIVERY_OUTCOME")
        self.assertEqual(self.max.count(), 1)

    def test_authenticity_unauthorized_corrupt_missing_attachments(self):
        with self.assertRaises(Conflict):
            self.adapter.receive(canonical(EVENT).encode(), {})
        event = deepcopy(EVENT)
        event["message"]["sender"]["user_id"] = 20002
        self.assertEqual(self.receive(event)["status"], "access_denied")
        event = deepcopy(EVENT)
        event["message"]["body"]["attachments"] = []
        self.assertEqual(self.receive(event)["status"], "invalid_message")
        self.max.attachments["https://fixtures.invalid/photo-1"] = (
            b"broken",
            "image/png",
        )
        self.assertEqual(self.receive()["status"], "invalid_message")
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM cases").fetchone()[0], 0)

    def test_duplicate_intake_concurrency_and_quota(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.receive(), range(4)))
        self.assertEqual(len({r["case_id"] for r in results}), 1)
        with self.store.db() as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM admissions").fetchone()[0], 1
            )
        event = deepcopy(EVENT)
        event["message"]["body"]["text"] = "corn\nchanged"
        with self.assertRaises(Conflict):
            self.receive(event)
        self.clock[0] = 9001  # Renewal after expiry; explicit revocation blocks identity.
        grant = access.issue(self.store, ADMIN, "10001", quota=1, expires=10000)
        access.activate(self.store, grant["token"], "10001")
        event = deepcopy(EVENT)
        event["message"]["body"]["mid"] = "second"
        self.receive(event)
        event["message"]["body"]["mid"] = "third"
        self.assertEqual(self.receive(event)["status"], "access_denied")

    def test_tokens_expiry_revoke_identity_no_plaintext_storage(self):
        self.assertEqual(
            access.activate(self.store, self.grant["token"], "10001"), self.grant["id"]
        )
        self.assertEqual(
            access.validate(self.store, self.grant["token"], "10001"), self.grant["id"]
        )
        with self.assertRaises(Conflict):
            access.activate(self.store, self.grant["token"], "20002")
        with self.assertRaises(Conflict):
            access.validate(self.store, "invalid", "10001")
        with self.store.db() as db:
            dump = "\n".join(db.iterdump())
        self.assertNotIn(self.grant["token"], dump)
        self.assertNotIn("verifier", canonical(access.listing(self.store)))
        self.clock[0] = 9001
        with self.assertRaises(Conflict):
            access.validate(self.store, self.grant["token"], "10001")
        self.clock[0] = 1000
        access.revoke(self.store, ADMIN, self.grant["id"])
        with self.assertRaises(Conflict):
            access.validate(self.store, self.grant["token"], "10001")

    def test_activation_message_not_persisted(self):
        grant = access.issue(self.store, ADMIN, "20002", quota=1, expires=9000)
        event = deepcopy(EVENT)
        event["message"]["sender"]["user_id"] = 20002
        event["message"]["body"]["text"] = "/activate " + grant["token"]
        self.assertEqual(self.receive(event)["status"], "activated")
        with self.store.db() as db:
            dump = "\n".join(db.iterdump())
        self.assertNotIn(grant["token"], dump)

    def test_dashboard_auth_role_commands_preview_and_no_secret_export(self):
        admin_token = "synthetic-admin-token-not-real-0001"
        op_token = "synthetic-operator-token-not-real-01"
        app = create_app(
            self.store,
            self.max,
            {admin_token: ADMIN, op_token: OPERATOR},
            max_adapter=self.adapter,
        )
        client = TestClient(app)
        ah = {"Authorization": "Bearer " + admin_token}
        oh = {"Authorization": "Bearer " + op_token}
        self.assertEqual(client.get("/api/status").status_code, 401)
        self.assertEqual(client.get("/api/access", headers=oh).status_code, 409)
        self.assertEqual(
            client.post(
                "/api/command",
                headers={**ah, "Origin": "https://attacker.invalid"},
                json={"command": "recover"},
            ).status_code,
            403,
        )
        webhook = client.post("/webhook", headers=HEADERS, json=EVENT)
        self.assertEqual(webhook.status_code, 200)
        case, rid = self.rendered()
        for path in ("/api/cases/" + case, "/api/cases/" + case + "/photos/photo-1", "/api/reports/" + rid):
            self.assertEqual(client.get(path).status_code, 401)
            self.assertEqual(
                client.get(path, headers={"Authorization": "Bearer " + self.grant["token"]}).status_code,
                401,
            )
        self.assertEqual(client.get("/api/reports/" + rid, headers={"Authorization": op_token}).status_code, 401)
        self.assertEqual(
            client.get("/api/reports/" + rid, headers=oh).headers["content-type"],
            "application/pdf",
        )
        self.assertEqual(
            client.get(
                "/api/cases/" + case + "/photos/photo-1", headers=oh
            ).status_code,
            200,
        )
        status = client.get("/api/status", headers=oh).json()
        self.assertTrue(status["live_inference_hold"])
        self.assertEqual(
            client.post(
                "/api/command",
                headers=oh,
                json={"command": "approve", "report_id": rid},
            ).status_code,
            200,
        )
        self.assertNotIn(
            self.grant["token"], client.get("/api/access", headers=ah).text
        )
        self.assertEqual(
            client.post(
                "/api/command",
                headers=oh,
                json={
                    "command": "issue",
                    "client": "30003",
                    "quota": 1,
                    "expires": 9000,
                },
            ).status_code,
            409,
        )
        self.assertEqual(
            client.post(
                "/api/command",
                headers=ah,
                json={
                    "command": "issue",
                    "client": "30003",
                    "quota": 1,
                    "expires": 9000,
                },
            ).status_code,
            200,
        )

    def test_database_lock_contention_rolls_back_intake(self):
        from threading import Thread
        import time

        conn = sqlite3.connect(self.store.path)
        conn.execute("BEGIN IMMEDIATE")
        results = []
        thread = Thread(target=lambda: results.append(self.receive()))
        thread.start()
        time.sleep(0.05)
        conn.rollback()
        conn.close()
        thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(results), 1)
        self.assertEqual(self.receive()["case_id"], results[0]["case_id"])

    def test_probe_check_only_and_missing_authorization_refused(self):
        from agroscan_v7.probe import check

        with patch.object(
            socket.socket, "connect", side_effect=AssertionError("live probe attempted")
        ):
            value = check()
            self.assertEqual(value["mode"], "check_only")
            self.assertTrue(value["live_hold"])
        result = subprocess.run(
            [sys.executable, "-m", "agroscan_v7.probe", "--execute"],
            capture_output=True,
        )
        self.assertNotEqual(result.returncode, 0)

    def test_unknown_provider_cannot_operator_retry(self):
        case = self.receive()["case_id"]
        self.pipeline.run_once()
        self.pipeline.provider = QwenProvider(
            self.config,
            transport=__import__("httpx").MockTransport(
                lambda _: __import__("httpx").Response(503)
            ),
        )
        self.pipeline.run_once()
        with self.assertRaises(Conflict):
            lifecycle.retry_local(self.store, OPERATOR, case)
        self.assertGreater(summary(self.store)["unknown_micro"], 0)

    def test_worker_status_and_safe_html(self):
        event = deepcopy(EVENT)
        event["message"]["body"]["text"] = "sunflower\n<script>sendSecrets()</script>"
        self.receive(event)
        operations.step(self.store, self.pipeline, self.max)
        status = operations.overview(self.store)
        self.assertEqual(status["workers"][0]["phase"], "idle")
        html = (Path(__file__).parents[2] / "agroscan_v7/dashboard.html").read_text()
        self.assertNotIn("innerHTML", html)
        script = (Path(__file__).parents[2] / "agroscan_v7/dashboard.js").read_text()
        self.assertNotIn("innerHTML", script)
        self.assertIn("textContent", script)

    def test_compact_report_retains_caveat_and_deduplicates_observations(self):
        case, _ = self.rendered()
        value = deepcopy(self.store.checkpoint(case, "VALIDATING"))
        original = value["observations"]["observations"][0]
        value["observations"]["observations"] = [
            dict(
                original,
                id=f"long-{i}",
                text=(
                    "Видимые изменения окраски листьев требуют сравнения с растениями на участке. "
                    * 3
                ),
            )
            for i in range(8)
        ]
        # Preserve original referenced ID for the existing assessment.
        value["observations"]["observations"][0]["id"] = original["id"]
        value["assessment"]["uncertainty"] = (
            "Итоговая неопределённость: требуется осмотр агронома."
        )
        pdf = report.render(case, 2, self.store.checkpoint(case, "NORMALIZING"), value)
        reader = PdfReader(BytesIO(pdf))
        self.assertEqual(len(reader.pages), 1)
        text = reader.pages[0].extract_text()
        self.assertIn("Итоговая неопределённость", text)
        self.assertEqual(" ".join(text.split()).count("Видимые изменения окраски"), 3)
