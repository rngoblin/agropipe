import copy
import hashlib
import json
from pathlib import Path
import socket
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch
import httpx
from agroscan_v7 import budget, evaluation, maintenance, operations, probe
from agroscan_v7.fixtures import (
    envelope,
    observation_fixture,
    synthetic_case,
    transport,
)
from agroscan_v7.lifecycle import controls
from agroscan_v7.pipeline import Pipeline
from agroscan_v7.provider import QwenConfig, QwenProvider, build_request
from agroscan_v7.store import Store, Conflict, canonical

VISUAL = {
    "schema": "agro.v7.visual-probe/v1",
    "background": "white",
    "objects": [
        {"shape": "circle", "color": "red", "position": "left"},
        {"shape": "square", "color": "blue", "position": "right"},
    ],
}


class ReadinessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.store = Store.create(self.root / "v7.sqlite")
        self.cfg = QwenConfig()
        budget.authorize_offline(
            self.store, budget.OfflinePolicy(self.cfg.digest, int(time.time()) + 3600)
        )
        self.env = patch.dict(
            "os.environ",
            {
                "AGROSCAN_V7_QWEN_ENDPOINT": "https://synthetic.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1/chat/completions",
                "AGROSCAN_V7_QWEN_API_KEY": "synthetic-not-a-real-secret",
            },
        )
        self.env.start()
        self.network = patch.object(
            socket.socket, "connect", side_effect=AssertionError("network forbidden")
        )
        self.network.start()

    def tearDown(self):
        self.network.stop()
        self.env.stop()
        self.tmp.cleanup()

    def authorization(self):
        cfg, request = probe.prepare()
        auth = {
            "schema": "agro.v7.live-probe-authorization/v2",
            "budget_id": "synthetic-m5-budget",
            "experimental_budget_micro": 32349,
            **{
                k: probe.check()[k]
                for k in ("prompt_version", "prompt_sha256", "expected_sha256")
            },
            "model": cfg.model,
            "config_sha256": cfg.digest,
            "request_sha256": request.digest,
            "ledger_path": str(self.root / "probe.sqlite"),
            "authorized_by": "synthetic-test",
            "approval_reference": "offline-only-test",
            "region": "ap-southeast-1",
            "deployment_scope": "International",
            "privacy_review_reference": "synthetic-only",
            "expires": int(time.time()) + 3600,
            "cap_micro": 32349,
            "input_rate": 1500000,
            "output_rate": 4500000,
            "pricing_version": "synthetic-test",
        }
        return auth

    def invoke(self, auth, handler):
        path = self.root / "auth.json"
        raw = canonical(auth).encode()
        path.write_bytes(raw)
        path.chmod(0o600)
        with patch.object(
            probe.httpx, "HTTPTransport", return_value=httpx.MockTransport(handler)
        ) as factory:
            result = probe.execute(str(path), hashlib.sha256(raw).hexdigest())
        return result, factory

    def test_probe_reserves_before_dispatch_and_one_shot(self):
        auth = self.authorization()
        seen = []

        def respond(request):
            with sqlite3.connect(auth["ledger_path"]) as db:
                self.assertEqual(
                    db.execute("SELECT state FROM probe").fetchone()[0], "UNKNOWN"
                )
                self.assertEqual(
                    db.execute("SELECT reserved_micro FROM probe").fetchone()[0], 32349
                )
            seen.append(request)
            return httpx.Response(200, json=envelope(VISUAL))

        result, factory = self.invoke(auth, respond)
        self.assertTrue(result["interpretation_matches"])
        self.assertEqual(result["state"], "REPORTED")
        factory.assert_called_once_with(retries=0)
        with self.assertRaises(FileExistsError):
            self.invoke(auth, respond)
        self.assertEqual(len(seen), 1)
        raw = json.loads(seen[0].content)
        text = canonical([raw["messages"][0], raw["messages"][1]["content"][0]])
        self.assertNotIn("red", text)
        self.assertNotIn("blue", text)
        self.assertEqual(raw["max_completion_tokens"], 512)
        self.assertFalse(raw["enable_thinking"])

    def test_probe_timeout_preserves_exposure_after_reopen(self):
        auth = self.authorization()

        def timeout(_):
            raise httpx.ReadTimeout("secret response should not leak")

        result, _ = self.invoke(auth, timeout)
        self.assertEqual(result["state"], "UNKNOWN")
        self.assertNotIn("secret response", canonical(result))
        with sqlite3.connect(auth["ledger_path"]) as db:
            self.assertEqual(
                db.execute("SELECT reserved_micro,state FROM probe").fetchone(),
                (32349, "UNKNOWN"),
            )

    def test_probe_invalid_visual_is_not_successful_interpretation(self):
        wrong = copy.deepcopy(VISUAL)
        wrong["objects"][0]["position"] = "right"
        result, _ = self.invoke(
            self.authorization(), lambda _: httpx.Response(200, json=envelope(wrong))
        )
        self.assertTrue(result["schema_valid"])
        self.assertFalse(result["interpretation_matches"])
        self.assertEqual(result["state"], "REPORTED")

    def test_probe_unauthorized_inputs_never_construct_transport(self):
        for change in (
            {"cap_micro": 32348},
            {"expires": 1},
            {"request_sha256": "wrong"},
            {"region": "cn-beijing"},
            {"privacy_review_reference": ""},
        ):
            auth = self.authorization()
            auth.update(change)
            with self.assertRaises(probe.ProbeHold):
                self.invoke(auth, lambda _: self.fail("must not dispatch"))
            self.assertFalse(Path(auth["ledger_path"]).exists())

    def test_probe_crash_preserves_unknown_and_cannot_repeat(self):
        auth = self.authorization()

        def die(_):
            raise SystemExit(17)

        with self.assertRaises(SystemExit):
            self.invoke(auth, die)
        with self.assertRaises(FileExistsError):
            self.invoke(auth, lambda _: self.fail("repeat forbidden"))
        with sqlite3.connect(auth["ledger_path"]) as db:
            self.assertEqual(
                db.execute("SELECT state FROM probe").fetchone()[0], "UNKNOWN"
            )

    def test_usage_reasoning_not_double_counted_and_invalid_rejected(self):
        request = build_request(self.cfg, prompt="JSON", context={})
        for n, expected in (
            (50, "success"),
            (201, "invalid_envelope"),
            (-1, "invalid_envelope"),
            (True, "invalid_envelope"),
        ):
            data = envelope(observation_fixture())
            data["usage"]["completion_tokens_details"] = {"reasoning_tokens": n}
            response = QwenProvider(
                self.cfg,
                transport=httpx.MockTransport(lambda _: httpx.Response(200, json=data)),
            ).execute(request)
            self.assertEqual(response.category, expected)
            if response.usage:
                self.assertEqual(response.usage.output_tokens, 200)
                self.assertEqual(
                    budget.cost(
                        budget.OfflinePolicy(self.cfg.digest, 9999999999), 1000, 200
                    ),
                    2400,
                )

    def test_documented_output_slack_is_reserved(self):
        self.assertEqual(self.cfg.output_reservation_tokens, 4106)
        case = self.store.accept(
            source="fixture", message_id="slack", payload=synthetic_case()
        )
        pipe = Pipeline(self.store, QwenProvider(self.cfg, transport=transport()))
        pipe.run_once()
        job = self.store.claim(lease_seconds=60)
        budget.reserve(
            self.store,
            job["lease"],
            build_request(self.cfg, prompt="JSON", context={}),
            self.cfg,
        )
        with self.store.db() as db:
            row = db.execute(
                "SELECT output_bound,reserved_micro FROM provider_calls"
            ).fetchone()
            self.assertEqual(tuple(row), (4106, 168477))
        self.assertIsNone(self.store.checkpoint(case, "OBSERVING"))

    def test_readonly_billing_review_does_not_release_unknown(self):
        case = self.store.accept(
            source="fixture", message_id="unknown", payload=synthetic_case()
        )
        pipe = Pipeline(
            self.store,
            QwenProvider(
                self.cfg, transport=httpx.MockTransport(lambda _: httpx.Response(429))
            ),
        )
        pipe.run_once()
        pipe.run_once()
        with self.store.db() as db:
            job = db.execute("SELECT job_id FROM provider_calls").fetchone()[0]
        before = budget.summary(self.store)
        evidence = {
            "schema": "agro.v7.billing-evidence/v1",
            "attested_by": "offline-test",
            "entries": [
                {
                    "job_id": job,
                    "provider_id": "unverified",
                    "billed_micro": 0,
                    "evidence_sha256": "a" * 64,
                }
            ],
        }
        result = maintenance.reconciliation_report(self.store, evidence)
        self.assertTrue(result["entries"][0]["requires_review"])
        self.assertFalse(result["externally_verified"])
        self.assertEqual(budget.summary(self.store), before)
        self.assertEqual(
            Store(self.store.path).inspect(case)["state"], "UNKNOWN_PROVIDER_OUTCOME"
        )
        evidence["entries"] *= 2
        with self.assertRaises(Conflict):
            maintenance.reconciliation_report(self.store, evidence)

    def test_disk_full_settlement_rolls_back_without_releasing_reservation(self):
        case = self.store.accept(
            source="fixture", message_id="diskfull", payload=synthetic_case()
        )
        pipe = Pipeline(self.store, QwenProvider(self.cfg, transport=transport()))
        pipe.run_once()
        with patch.object(
            self.store,
            "_complete",
            side_effect=sqlite3.OperationalError("database or disk is full"),
        ):
            with self.assertRaises(sqlite3.OperationalError):
                pipe.run_once()
        self.assertIsNone(self.store.checkpoint(case, "OBSERVING"))
        self.assertGreater(budget.summary(self.store)["reserved_micro"], 0)
        with self.store.db() as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM call_settlements").fetchone()[0], 0
            )
        later = Store(self.store.path, now=lambda: time.time() + 1000)
        later.recover()
        self.assertGreater(budget.summary(later)["unknown_micro"], 0)
        self.assertEqual(later.inspect(case)["state"], "UNKNOWN_PROVIDER_OUTCOME")

    def test_backup_restore_under_hold_and_no_overwrite(self):
        result = maintenance.backup(
            self.store, self.root / "restore.sqlite", restore=True
        )
        self.assertTrue(result["restored_under_hold"])
        restored = Store(self.root / "restore.sqlite")
        self.assertTrue(controls(restored)["inference_hold"])
        self.assertTrue(controls(restored)["delivery_hold"])
        self.assertFalse(controls(self.store)["inference_hold"])
        with self.assertRaises(FileExistsError):
            maintenance.backup(self.store, restored.path)
        self.assertEqual(maintenance.health(restored)["integrity"], "ok")

    def test_restore_failure_never_publishes_unheld_copy(self):
        destination = self.root / "never-published.sqlite"
        with patch.object(
            maintenance, "audit", side_effect=sqlite3.OperationalError("disk full")
        ):
            with self.assertRaises(sqlite3.OperationalError):
                maintenance.backup(self.store, destination, restore=True)
        self.assertFalse(destination.exists())
        self.assertFalse(controls(self.store)["inference_hold"])

    def test_low_disk_stops_before_claim_or_external_work(self):
        fake = type("Disk", (), {"free": 0})()
        with patch.object(maintenance.shutil, "disk_usage", return_value=fake):
            self.assertIn("storage_low", maintenance.health(self.store)["alerts"])
            with self.assertRaises(Conflict):
                operations.step(self.store, None, None)
            with self.assertRaises(Conflict):
                maintenance.backup(self.store, self.root / "backup.sqlite")
        self.assertFalse((self.root / "backup.sqlite").exists())

    def test_evaluation_nine_scenarios_no_claim_of_expert_quality(self):
        predictions = evaluation.run_mock()
        result = evaluation.evaluate(predictions)
        self.assertEqual(result["contract_passes"], 9)
        self.assertEqual(result["expert_verified_cases"], 0)
        self.assertIsNone(result["agronomic_accuracy"])
        self.assertTrue(
            all(x["exact_synthetic_observation_recall"] == 1 for x in result["cases"])
        )
        self.assertEqual(predictions, evaluation.run_mock())

    def test_evaluation_detects_invented_references_and_unsafe_action(self):
        predictions = evaluation.run_mock()
        predictions["cases"][0]["observations"]["observations"][0]["source_refs"] = [
            "invented-photo"
        ]
        predictions["cases"][1]["reasoning"]["actions"] = [
            {"code": "spray_chemical", "observation_refs": []}
        ]
        result = evaluation.evaluate(predictions)
        self.assertEqual(result["contract_passes"], 7)
        self.assertIsNone(result["agronomic_accuracy"])

    def test_evaluation_rejects_mismatched_or_unapproved_baseline(self):
        predictions = evaluation.run_mock()
        predictions["origin"] = "authorized_recording"
        with self.assertRaises(ValueError):
            evaluation.evaluate(predictions)
        predictions["authorization_reference"] = "test-only"
        predictions["dataset_sha256"] = "different"
        with self.assertRaises(ValueError):
            evaluation.evaluate(predictions)
        predictions["dataset_sha256"] = evaluation.dataset_hash()
        predictions["cases"].append(predictions["cases"][0])
        with self.assertRaises(ValueError):
            evaluation.evaluate(predictions)
