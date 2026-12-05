import base64
import hashlib
import json
import tempfile
import unittest
from copy import deepcopy
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import httpx
from PIL import Image

from agroscan_v7 import access, budget, client_report, intake, lifecycle, maintenance, quality, report, texts
from agroscan_v7.fixtures import envelope, synthetic_case, transport
from agroscan_v7.max_adapter import MAXAdapter, MockMAX
from agroscan_v7.max_pilot import Receiver, initialize
from agroscan_v7.pipeline import Pipeline, normalize
from agroscan_v7.provider import QwenConfig, QwenProvider
from agroscan_v7.store import Conflict, Store, canonical


ROOT = Path(__file__).parent / "fixtures"
CASE_TEXT = (
    "/case\nКультура: подсолнечник\nФаза: 4 листа\nПогода: дождь\n"
    "Обработки: неизвестно\nРаспределение: край поля\nРегион: RU-KDA\nСимптомы: пятна на листьях"
)


def release_fixture(catalog, config_sha256):
    from agroscan_v7 import release, scientific_validation
    from agroscan_v7.provider import LIVE_MODEL, LIVE_PROVIDER

    evidence = {
        "criteria_sha256": "2" * 64, "catalog_sha256": quality.digest(catalog),
        "system_sha256": release.system_digest(), "model_config_sha256": config_sha256,
    }
    return evidence, {
        **evidence, "schema": scientific_validation.REPORT, "split": "control",
        "model": LIVE_MODEL, "provider": LIVE_PROVIDER,
        "corpus_sha256": "1" * 64, "science_sha256": "3" * 64,
        "case_input_bundle_sha256": "4" * 64, "predictions_sha256": "5" * 64,
        "dialogue": {"pass": True},
        "rules": {code: {"RU-KDA": {"pass": True}} for code in catalog["rules"]},
        "control": {"outcome": "PASS", "blockers": []},
    }


def catalog_fixture():
    source = {
        "status": "verified", "title": "Синтетический контроль",
        "revision": "fixture-v1", "excerpt": "fixture",
        "snapshot_sha256": hashlib.sha256(b"fixture").hexdigest(),
    }

    def rule(label, required, excluding, alternative):
        return {
            "status": "reviewed", "crop": "sunflower", "label": label,
            "source_id": "test", "locator": "fixture row 1",
            "required_signs": [required], "excluding_signs": [excluding],
            "alternatives": [alternative],
        }

    return {
        "schema": "agro.v7.diagnostic-catalog/v1",
        "sources": {"test": source},
        "signs": {"a": "Синтетический признак А.", "b": "Синтетический признак Б."},
        "rules": {
            "control-a": rule("Учебная гипотеза А", "a", "b", "control-b"),
            "control-b": rule("Учебная гипотеза Б", "b", "a", "control-a"),
        },
    }


def control_input():
    payload = synthetic_case()
    _, _, ready = intake.parse(CASE_TEXT)
    return normalize({**ready, "photos": payload["photos"]})


def control_outputs():
    obs = {
        "schema": "agro.v7.observations/v1", "crop": "sunflower",
        "uncertainty": quality.NEUTRAL_UNCERTAINTY, "missing_evidence": [],
        "observations": [{
            "id": "o1", "kind": "OBSERVED", "text": "Синтетический признак А.",
            "source_refs": ["photo-1"],
        }, {
            "id": "o2", "kind": "OBSERVED", "text": "Синтетический признак А.",
            "source_refs": ["photo-2"],
        }],
    }
    reason = {
        "schema": "agro.v7.reasoning/v2",
        "hypotheses": [{
            "id": "h1", "label": "control-a", "kind": "HYPOTHESIS",
            "supporting_refs": ["o1", "o2"], "contradicting_refs": [], "confidence": "high",
        }],
        "actions": [{"code": "capture_whole_plant", "observation_refs": []}],
        "missing_information": [], "uncertainty": quality.NEUTRAL_UNCERTAINTY,
    }
    return obs, reason


class QualityScenarios(unittest.TestCase):
    def test_past_treatments_are_input_facts_and_cannot_become_model_recommendations(self):
        obs, reason = control_outputs()
        book = catalog_fixture()
        normalized = control_input()
        history = "В понедельник применяли гербицид на соседней полосе."
        _, _, intake_reply = intake.parse("Обработки: " + history)
        normalized["context"].update(intake_reply["context"])
        self.assertEqual(normalized["context"]["management_history"], history)
        reason["actions"] = [{"code": "ask_management_history", "observation_refs": []}]

        with patch.object(quality, "load_catalog", return_value=book):
            gate = quality.evaluate(normalized, obs, reason)
            self.assertEqual(gate["status"], "PASS")
            copy = client_report.message(
                normalized, {**gate["projection"], "quality_gate": gate},
            )
        self.assertIn(texts.ACTION_TEXT["ask_management_history"], copy)
        self.assertNotIn(history, copy)
        self.assertNotIn("гербицид", copy.casefold())

        reason["missing_information"] = ["Когда в последний раз работали на соседней полосе?"]
        gate = quality.evaluate(normalized, obs, reason, catalog=book)
        self.assertEqual((gate["status"], gate["reason"]), ("CLARIFY", "insufficient_evidence"))
        for unsafe in ("Примените 4 л/га.", "Какие гербициды применяли?"):
            with self.subTest(model_text=unsafe):
                reason["missing_information"] = [unsafe]
                gate = quality.evaluate(normalized, obs, reason, catalog=book)
                self.assertEqual((gate["status"], gate["reason"]), ("HOLD", "unverified_treatment_text"))
                self.assertNotIn("projection", gate)

    def test_sign_comparison_is_photo_bound_and_independent_of_model_order(self):
        obs, reason = control_outputs()
        book = catalog_fixture()
        initial = quality.evaluate(control_input(), obs, reason, catalog=book)
        matches = initial["rule_evidence"]
        self.assertEqual(matches["control-a"],
                         {"supporting_signs": ["a"], "excluding_signs": [], "missing_signs": [],
                          "supporting_refs": ["o1", "o2"], "excluding_refs": []})
        self.assertEqual(matches["control-b"],
                         {"supporting_signs": [], "excluding_signs": ["a"], "missing_signs": ["b"],
                          "supporting_refs": [], "excluding_refs": ["o1", "o2"]})
        self.assertEqual(initial["conclusion"]["rule_id"], "control-a")
        reason["hypotheses"].insert(0, {**reason["hypotheses"][0], "id": "h2", "label": "control-b"})
        with_alternative = quality.evaluate(control_input(), obs, reason, catalog=book)
        self.assertEqual(with_alternative["rule_evidence"], matches)
        self.assertEqual(with_alternative["status"], "HOLD")
        self.assertNotIn("conclusion", with_alternative)
        obs["observations"][0]["source_refs"] = ["client_text"]
        obs["observations"][1]["source_refs"] = ["client_text"]
        without_photo = quality.evaluate(control_input(), obs, reason, catalog=book)
        self.assertEqual(without_photo["rule_evidence"]["control-a"]["missing_signs"], ["a"])

    def test_unknown_crop_prompts_for_crop_even_if_declared(self):
        obs, reason = control_outputs()
        obs["crop"] = "UNKNOWN"
        result = quality.evaluate(control_input(), obs, reason, catalog=catalog_fixture())
        self.assertEqual(result["status"], "CLARIFY")
        self.assertIn("crop", result["requested_fields"])

    def test_unknown_crop_and_low_resolution_request_both_in_one_reply(self):
        capture = BytesIO()
        Image.new("RGB", (96, 69), "green").save(capture, format="PNG")
        payload = synthetic_case("corn")
        payload["photos"] = [{
            "id": "photo-1", "media_type": "image/png",
            "base64": base64.b64encode(capture.getvalue()).decode(),
        }]
        obs, reason = control_outputs()
        obs["crop"] = "UNKNOWN"
        obs["observations"] = obs["observations"][:1]
        result = quality.evaluate(normalize(payload), obs, reason)
        self.assertEqual((result["status"], result["reason"]), ("CLARIFY", "insufficient_evidence"))
        self.assertEqual(result["requested_fields"], ["crop", "photos"])
        reply = intake.response("test-case", "clarify", result["requested_fields"])
        self.assertIn(texts.TEXT["q_crop"], reply["request"])
        self.assertIn(texts.TEXT["q_photos"], reply["request"])

    def test_visual_crop_conflict_precedes_other_missing_inputs(self):
        normalized = control_input()
        normalized["context"]["growth_stage"] = "UNKNOWN"
        obs, reason = control_outputs()
        obs["crop"] = "corn"
        result = quality.evaluate(normalized, obs, reason, catalog=catalog_fixture())
        self.assertEqual((result["status"], result["reason"]), ("HOLD", "crop_conflict"))
        for item in obs["observations"]:
            item["source_refs"] = ["client_text"]
        result = quality.evaluate(normalized, obs, reason, catalog=catalog_fixture())
        self.assertEqual(result["status"], "CLARIFY")
        self.assertIn("crop", result["requested_fields"])

    def test_unreviewed_candidate_cannot_be_issued(self):
        obs, reason = control_outputs()
        reason["hypotheses"][0]["label"] = "sunflower-rust"
        result = quality.evaluate(control_input(), obs, reason)
        self.assertEqual((result["status"], result["reason"]), ("HOLD", "no_reviewed_rules"))
        self.assertNotIn("projection", result)

    def test_quality_matrix(self):
        matrix = json.loads((ROOT / "intelligent-diagnostics.json").read_text())
        for case in matrix["cases"]:
            with self.subTest(case=case["id"]):
                normalized, book = control_input(), catalog_fixture()
                obs, reason = control_outputs()
                h = reason["hypotheses"][0]
                scenario = case["id"]
                if scenario == "empty_production_catalog":
                    book = quality.load_catalog()
                elif scenario == "poor_photo":
                    normalized["images"] = normalized["images"][:1]
                elif scenario == "unknown_stage":
                    normalized["context"]["growth_stage"] = "UNKNOWN"
                elif scenario == "invented_hypothesis":
                    h["label"] = "Модель уверена"
                elif scenario == "invented_observation":
                    obs["observations"][0]["text"] = "Признак без источника"
                elif scenario == "free_text_treatment":
                    reason["uncertainty"] = "Примените 4 л/га."
                elif scenario == "unverified_free_text":
                    reason["uncertainty"] = "Есть необъяснённое противоречие."
                elif scenario == "observational_contradiction":
                    obs["observations"].append({
                        "id": "o3", "kind": "OBSERVED", "text": "Синтетический признак Б.",
                        "source_refs": ["photo-2"],
                    })
                elif scenario == "unresolved_alternative":
                    book["rules"]["control-b"]["excluding_signs"] = []
                elif scenario == "one_photo_support":
                    h["supporting_refs"] = ["o1"]
                elif scenario == "unverified_source":
                    book["sources"]["test"]["status"] = "unverified"
                elif scenario == "source_hash_mismatch":
                    book["sources"]["test"]["excerpt"] = "changed"
                elif scenario == "crop_conflict":
                    obs["crop"] = "corn"
                result = quality.evaluate(normalized, obs, reason, catalog=book)
                self.assertEqual(result["status"], case["expected"])
                if result["status"] == "PASS":
                    self.assertEqual(result["source"]["id"], "test")
                    self.assertEqual(result["projection"]["assessment"]["hypotheses"][0]["confidence"], "medium")
                    self.assertNotIn(reason["uncertainty"], canonical(result["projection"]))
                else:
                    self.assertNotIn("projection", result)


class IntakeRegressions(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name).resolve()
        env = patch.dict("os.environ", {"AGROSCAN_ACCESS_MODE": "invite_only"})
        env.start()
        self.addCleanup(env.stop)
        self.store = Store.create(self.path / "intake.sqlite", now=lambda: 1000)
        actor = lifecycle.Actor("test", "admin")
        for identity in ("10001", "20002"):
            grant = access.issue(self.store, actor, identity, quota=1, expires=3000)
            access.activate(self.store, grant["token"], identity)
        self.event = json.loads((ROOT / "max-message.json").read_text())
        photos = synthetic_case()["photos"]
        attachments = {
            f"https://fixtures.invalid/photo-{index}": (base64.b64decode(photo["base64"]), photo["media_type"])
            for index, photo in enumerate(photos, 1)
        }
        grey = BytesIO()
        Image.new("RGB", (640, 480), "white").save(grey, "PNG")
        attachments["https://fixtures.invalid/flat"] = (grey.getvalue(), "image/png")
        self.remote = MockMAX(self.path / "max.sqlite", attachments)
        self.secret = "synthetic-intake-only-webhook-secret"
        self.adapter = MAXAdapter(self.store, self.remote, webhook_secret=self.secret)

    def receive(self, mid, command, photos, identity=10001):
        event = deepcopy(self.event)
        event["message"]["sender"]["user_id"] = identity
        event["message"]["body"] = {
            "mid": mid, "text": command,
            "attachments": [
                {"type": "image", "payload": {"url": "https://fixtures.invalid/" + name}}
                for name in photos
            ],
        }
        return self.adapter.receive(canonical(event).encode(), {"X-Max-Bot-Api-Secret": self.secret})

    def test_clarify_supplement_dedup_quota_and_restore(self):
        first = self.receive("first", CASE_TEXT, ["flat", "photo-1"])
        self.assertEqual(first["status"], "clarify")
        case = first["case_id"]
        self.assertEqual(self.store.inspect(case)["state"], "INTAKE_CLARIFY")
        self.assertIsNone(self.store.claim(case_id=case))
        self.assertEqual(self.receive("first", CASE_TEXT, ["flat", "photo-1"]), first)
        command = "/supplement " + case
        self.assertEqual(self.receive("foreign", command, ["photo-2"], 20002)["status"], "access_denied")
        result = self.receive("second", command, ["photo-1", "photo-2"])
        self.assertEqual(result["case_id"], case)
        self.assertEqual(result["status"], "accepted")
        self.assertEqual(self.receive("second", command, ["photo-1", "photo-2"]), result)
        with self.assertRaisesRegex(Conflict, "event_content_conflict"):
            self.receive("second", command, ["photo-3"])
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM admissions").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM intake_revisions").fetchone()[0], 2)
        backup = self.store.backup(self.path / "backup.sqlite")
        restored = self.path / "restored.sqlite"
        maintenance.backup(backup, restored, restore=True)
        recovered = Store(restored, now=lambda: 1000)
        recovered.migrate()
        self.assertEqual(recovered.payload(case), self.store.payload(case))
        with recovered.db() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 7)
            self.assertEqual(db.execute("SELECT inference_hold,delivery_hold FROM controls").fetchone()[:], (1, 1))
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
        pipeline = Pipeline(self.store, QwenProvider(QwenConfig(), transport=transport()))
        self.assertTrue(pipeline.run_once())
        normalized = self.store.checkpoint(case, "NORMALIZING")
        self.assertEqual(normalized["context"]["field_distribution"], "край поля")
        self.assertEqual(len(normalized["images"]), 2)
        self.assertEqual(self.remote.count(), 0)

    def test_quality_clarification_preserves_case_and_never_redispatches(self):
        created = self.receive("first", CASE_TEXT, ["photo-1", "photo-2"])
        case = created["case_id"]
        self.assertEqual(created["status"], "accepted")
        config = QwenConfig()
        budget.authorize_offline(self.store, budget.OfflinePolicy(config.digest, 2000))
        obs, reason = control_outputs()
        obs["missing_evidence"] = ["Нужна дополнительная информация о поле."]
        reason["hypotheses"][0]["confidence"] = "medium"
        answers = iter([envelope(obs), envelope(reason, "request-2")])
        mock = httpx.MockTransport(lambda _: httpx.Response(200, json=next(answers)))
        pipeline = Pipeline(self.store, QwenProvider(config, transport=mock))
        while pipeline.run_once():
            pass
        self.assertEqual(self.store.inspect(case)["state"], "QUALITY_CLARIFY")
        result = self.store.checkpoint(case, "VALIDATING")
        self.assertEqual(result["quality_gate"]["status"], "CLARIFY")
        self.assertFalse(report.run_once(self.store))
        original = self.store.payload(case)
        addition = self.receive("after-quality", "/supplement " + case + "\nПогода: сухо", ["photo-3"])
        self.assertEqual(addition["status"], "review_pending")
        self.assertEqual(addition["case_id"], case)
        self.assertFalse(pipeline.run_once())
        self.assertEqual(self.store.payload(case), original)
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM provider_calls").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT count(*) FROM outbox").fetchone()[0], 0)
        self.assertEqual(self.remote.count(), 0)

    def test_async_max_ack_exposes_clarification_after_processing(self):
        initialize(self.store, "10001", "99999")
        receiver = Receiver(self.store, self.adapter)
        event = deepcopy(self.event)
        event["message"]["recipient"]["user_id"] = 99999
        event["message"]["body"] = {"mid": "async-clarify", "text": "/case"}
        raw = canonical(event).encode()
        headers = {"X-Max-Bot-Api-Secret": self.secret}
        self.assertEqual(receiver.accept(raw, headers)["status"], "persisted")
        self.assertTrue(receiver.work_once())
        reply = receiver.accept(raw, headers)["clarification"]
        self.assertEqual(reply["status"], "clarify")
        self.assertEqual(reply["reply_command"], "/supplement " + reply["case_id"])
        self.assertEqual(self.remote.count(), 0)

    def test_existing_stage1_schema5_migration_is_additive(self):
        case = self.store.accept(source="fixture", message_id="stage-one", payload=synthetic_case())
        with self.store.db(write=True) as db:
            db.execute("DROP TABLE intake_revisions")
        self.store.migrate()
        self.store.migrate()
        self.assertEqual(self.store.inspect(case)["state"], "RECEIVED")
        self.assertEqual(self.store.payload(case)["crop"], "sunflower")
        with self.store.db() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 7)
            self.assertEqual(db.execute("SELECT count(*) FROM intake_revisions").fetchone()[0], 0)
