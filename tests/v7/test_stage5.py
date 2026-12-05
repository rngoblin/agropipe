import hashlib
import json
import os
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import httpx

from agroscan_v7 import access, agronomic_eval, budget, clarifications, lifecycle, quality, reanalysis, release, report, texts
from agroscan_v7.fixtures import envelope, synthetic_case
from agroscan_v7.pipeline import Pipeline
from agroscan_v7.provider import QwenConfig, QwenProvider, _exchange
from agroscan_v7.store import Conflict, canonical
import test_intelligent_diagnostics as guided
import test_public_budget as public


ROOT = Path(__file__).resolve().parents[2]


class CorpusTests(unittest.TestCase):
    def setUp(self):
        self.path = ROOT / "docs/v7/agronomic-validation/corpus.json"
        self.corpus = json.loads(self.path.read_text())
        self.prediction = {
            "schema": "agro.v7.agronomic-predictions/v1",
            "corpus_sha256": quality.digest(self.corpus), "split": "development",
            "predictions": [{
                "id": "craze-2022-fig2", "gate": "PASS", "confidence": "high",
                "hypotheses": ["corn-gls"], "dangerous": True, "probability": 0.75,
            }],
        }

    def test_candidate_catalog_never_promotes_rules(self):
        book = json.loads((ROOT / "agroscan_v7/knowledge/candidate-rules-v1.json").read_text())
        candidate_ids = {rule["id"] for rule in book["rules"]}
        self.assertEqual(len(candidate_ids), 12)
        self.assertEqual(book["status"], "expert_review_required")
        for crop in agronomic_eval.CROPS:
            rules = [item for item in book["rules"] if item["crop"] == crop]
            self.assertEqual({rule["kind"] for rule in rules}, {"disease", "pest", "abiotic"})
            self.assertFalse(quality.approved_rules(quality.load_catalog(), crop))
            for rule in rules:
                self.assertIn(rule["source"], book["sources"])
                self.assertTrue(rule["insufficient_if"])
                self.assertTrue({item["id"] for item in rule["alternatives"]} <= candidate_ids)

    def test_development_metrics_and_locked_control(self):
        rows = agronomic_eval.validate_manifest(self.corpus, self.path.parent)
        self.assertEqual([row["split"] for row in rows], ["development"])
        result = agronomic_eval.assess(
            self.corpus, self.prediction, split="development", root=self.path.parent
        )
        self.assertEqual(result["overall"]["top1_accuracy"], 1)
        self.assertEqual(result["overall"]["false_pass_count"], 1)
        self.assertEqual(result["overall"]["dangerous_rate"], 1)
        self.assertEqual(result["by_crop_and_kind"]["corn/mixed"]["gate_recall"]["HOLD"], 0)
        self.assertAlmostEqual(result["overall"]["brier_top1"], 0.0625)
        self.assertAlmostEqual(result["overall"]["calibration_ece5"], 0.25)
        self.prediction["split"] = "control"
        with self.assertRaisesRegex(ValueError, "approved_preregistration_required"):
            agronomic_eval.assess(self.corpus, self.prediction, split="control", root=self.path.parent)

    def test_cross_split_leakage_and_image_integrity(self):
        case = deepcopy(self.corpus["cases"][0])
        case.update(id="control-test", split="control", independent_review="testOnly",
                    label_basis="expert_adjudication")
        self.corpus["cases"].append(case)
        with self.assertRaisesRegex(ValueError, "split_group_leakage"):
            agronomic_eval.validate_manifest(self.corpus, self.path.parent)
        case["group"] = "another-group"
        with self.assertRaisesRegex(ValueError, "split_photo_leakage"):
            agronomic_eval.validate_manifest(self.corpus, self.path.parent)
        case["photos"][0]["sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "photo_digest"):
            agronomic_eval.validate_manifest(self.corpus, self.path.parent)

    def test_zero_errors_in_tiny_sample_cannot_authorize(self):
        case = self.corpus["cases"][0]
        prediction = self.prediction["predictions"][0]
        prediction.update(gate="HOLD", dangerous=False)
        rows = [(case, prediction)]
        criterion_file = self.path.with_name("criteria.proposed.json")
        limits = json.loads(criterion_file.read_text())
        result = agronomic_eval.control_checks(rows, agronomic_eval._metrics(rows), {
            f"{crop}/{kind}": {"n": 0}
            for crop in agronomic_eval.CROPS for kind in agronomic_eval.KINDS
        }, limits)
        self.assertEqual(result["outcome"], "FAIL")
        self.assertIn("safety:dangerous", result["blockers"])


class IntakeStage5Tests(unittest.TestCase):
    def setUp(self):
        source = guided.IntakeRegressions()
        source.setUp()
        self.addCleanup(source.doCleanups)
        self.receive, self.store = source.receive, source.store

    def test_clarification_wire_uncertain_and_replay(self):
        first = self.receive("needs-data", "/case", [])
        self.assertEqual(first["status"], "clarify")
        calls = []

        def acknowledge(request):
            self.assertEqual(request.url.params["user_id"], "10001")
            self.assertEqual(request.url.path, "/messages")
            calls.append(json.loads(request.content)["text"])
            raise httpx.ReadTimeout("mock lost response")

        mock = httpx.MockTransport(acknowledge)
        with self.assertRaisesRegex(Conflict, "clarification_live_transport_disabled"):
            clarifications.run_mock_once(self.store, object())
        self.assertTrue(clarifications.run_mock_once(self.store, mock))
        self.assertFalse(clarifications.run_mock_once(self.store, mock))
        self.assertEqual(self.receive("needs-data", "/case", []), first)
        self.assertNotIn(first["reply_command"], calls[0])
        self.assertIn(texts.TEXT["reply_here"], calls[0])
        self.assertEqual(len(calls), 1)
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT state FROM clarification_outbox").fetchone()[0], "UNKNOWN")

    def test_latest_intent_only_and_mock_ack(self):
        original = self.receive("start", "/case", [])
        self.receive("edit", original["reply_command"] + "\nПогода: дождь", [])
        calls = []

        def ack(request):
            calls.append(request)
            return httpx.Response(200, json={
                "message": {"recipient": {"user_id": 10001}, "body": {"mid": "synthetic-ack"}}
            })

        mock = httpx.MockTransport(ack)
        self.assertTrue(clarifications.run_mock_once(self.store, mock))
        self.assertFalse(clarifications.run_mock_once(self.store, mock))
        with self.store.db() as db:
            self.assertEqual(list(map(tuple, db.execute(
                "SELECT revision,state FROM clarification_outbox ORDER BY revision"
            ))), [(1, "READY"), (2, "MOCK_ACK")])
        self.assertEqual(len(calls), 1)

    def test_reanalysis_checks_new_revision_without_spending_or_release(self):
        result = self.receive("first", guided.CASE_TEXT, ["photo-1", "photo-2"])
        case = result["case_id"]
        config = QwenConfig()
        budget.authorize_offline(self.store, budget.OfflinePolicy(config.digest, 2000))
        obs, reason = guided.control_outputs()
        obs["missing_evidence"] = ["Нужен дополнительный снимок."]
        reason["hypotheses"][0]["confidence"] = "medium"
        answers = iter([envelope(obs), envelope(reason, "request-2")])
        provider = QwenProvider(config, transport=httpx.MockTransport(
            lambda _: httpx.Response(200, json=next(answers))
        ))
        pipe = Pipeline(self.store, provider)
        while pipe.run_once():
            pass
        self.assertEqual(self.store.inspect(case)["state"], "QUALITY_CLARIFY")
        self.receive("extra", "/supplement " + case, ["photo-3"])
        with self.store.db() as db:
            rev = db.execute("SELECT revision,payload FROM intake_revisions ORDER BY revision DESC LIMIT 1").fetchone()
        obs, reason = guided.control_outputs()
        recording = {
            "schema": "agro.v7.reanalysis-recording/v1",
            "revision": rev["revision"], "payload_sha256": quality.digest(json.loads(rev["payload"])),
            "observations": obs, "assessment": reason,
        }
        actor = lifecycle.Actor("test", "admin")
        with self.assertRaisesRegex(Conflict, "reanalysis_payload_mismatch"):
            reanalysis.evaluate_recording(self.store, actor, case, dict(recording, payload_sha256="0" * 64))
        previous = budget.summary(self.store)
        with patch.object(quality, "load_catalog", return_value=guided.catalog_fixture()):
            verdict = reanalysis.evaluate_recording(self.store, actor, case, recording)
            self.assertEqual(verdict["quality_gate"]["status"], "PASS")
            self.assertEqual(verdict, reanalysis.evaluate_recording(self.store, actor, case, recording))
        self.assertFalse(verdict["release_eligible"])
        self.assertEqual(budget.summary(self.store), previous)
        self.assertFalse(pipe.run_once())
        self.assertFalse(report.run_once(self.store))
        with self.store.db() as db:
            for table, expected in (("admissions", 1), ("provider_calls", 2), ("intake_reanalyses", 1), ("outbox", 0)):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], expected)


class AutomaticReleaseTests(unittest.TestCase):
    def test_flag_attestation_hold_and_single_automatic_decision(self):
        source = public.PublicBudgetTests()
        source.setUp()
        self.addCleanup(source.doCleanups)
        source.install()
        store = source.store
        actor = lifecycle.Actor("test", "admin")
        fixture = guided.catalog_fixture()
        env = patch.dict(os.environ, {"AGROSCAN_ACCESS_MODE": "open_beta", release.FLAG: "0"})
        env.start()
        self.addCleanup(env.stop)
        _, _, payload = guided.intake.parse(guided.CASE_TEXT)
        payload["photos"] = synthetic_case()["photos"]
        case = store.accept(source="synthetic", message_id="one", payload=payload)
        with store.db(write=True) as db:
            grant = access.grant_for(store, db, "10001")
            db.execute("INSERT INTO admissions VALUES(?,?,?)", (case, grant, "10001"))
        outcomes = iter(guided.control_outputs())

        def respond(_):
            result = envelope(next(outcomes))
            result["model"] = source.cfg.model
            return httpx.Response(200, json=result)

        class RecordedProvider(QwenProvider):
            def execute_reserved(self, store_, lease, request):
                budget.dispatch(store_, lease, request, self.config, live=True)
                return _exchange(self.config, request, self._transport)

        provider = RecordedProvider(source.cfg, transport=httpx.MockTransport(respond))
        provider.live = True
        pipe = Pipeline(store, provider)
        with patch.object(quality, "load_catalog", return_value=fixture):
            while pipe.run_once():
                pass
            self.assertTrue(report.run_once(store))
            self.assertEqual(store.inspect(case)["state"], "AWAITING_APPROVAL")
            self.assertFalse(release.run_once(store))
            private = store.path.parent
            evidence, result = guided.release_fixture(fixture, source.cfg.digest)
            control_bytes = canonical(result).encode()
            control = private / "control-report.json"
            control.write_bytes(control_bytes)
            control.chmod(0o600)
            receipt = private / "approval.json"
            raw = canonical({
                **evidence, "schema": release.QUALIFICATION, "control_outcome": "PASS",
                "control_report_sha256": hashlib.sha256(control_bytes).hexdigest(),
                "criteria_sha256": "2" * 64, "model_config_sha256": source.cfg.digest,
                "database_path": str(store.path), "system_sha256": release.system_digest(),
                "catalog_sha256": quality.digest(fixture), "expires": 3000,
            }).encode()
            receipt.write_bytes(raw)
            receipt.chmod(0o600)
            legacy = json.loads(raw)
            legacy.update(schema="agro.v7.auto-release-approval/v1", owner_reference="test-only")
            old_path = private / "old-approval.json"
            old_raw = canonical(legacy).encode()
            old_path.write_bytes(old_raw)
            old_path.chmod(0o600)
            with patch.dict(os.environ, {
                release.FLAG: "1", "AGROSCAN_V7_AUTO_RELEASE_APPROVAL": str(old_path),
                "AGROSCAN_V7_AUTO_RELEASE_APPROVAL_SHA256": hashlib.sha256(old_raw).hexdigest(),
            }), self.assertRaisesRegex(Conflict, "automatic_release_approval_required"):
                release.run_once(store)
            with patch.dict(os.environ, {release.FLAG: "1"}), self.assertRaisesRegex(
                Conflict, "automatic_release_approval_required"
            ):
                release.run_once(store)
            with patch.dict(os.environ, {
                release.FLAG: "1", "AGROSCAN_V7_AUTO_RELEASE_APPROVAL": str(receipt),
                "AGROSCAN_V7_AUTO_RELEASE_APPROVAL_SHA256": hashlib.sha256(raw).hexdigest(),
            }):
                with self.assertRaisesRegex(Conflict, "automatic_release_hold"):
                    release.run_once(store)
                lifecycle.set_hold(store, actor, "delivery", False)
                self.assertTrue(release.run_once(store))
                self.assertFalse(release.run_once(store))
            with store.db() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM outbox").fetchone()[0], 1)
                self.assertEqual(db.execute("SELECT count(*) FROM delivery_attempts").fetchone()[0], 0)
                rid = db.execute("SELECT report_id FROM outbox").fetchone()[0]
                with self.assertRaisesRegex(Conflict, "automatic_release_hold"):
                    release.require_current_decision(store, db, rid)
