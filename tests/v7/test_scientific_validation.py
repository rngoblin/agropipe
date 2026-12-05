import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageOps

from agroscan_v7 import quality
from agroscan_v7 import scientific_validation as science
from agroscan_v7.provider import LIVE_MODEL, LIVE_PROVIDER


class ScientificValidationTests(unittest.TestCase):
    def test_exact_or_mirrored_development_photo_cannot_be_frozen_into_control(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)

            def artifact(name):
                return {"file": name, "sha256": hashlib.sha256((root / name).read_bytes()).hexdigest()}

            image = Image.new("RGB", (81, 80))
            image.putdata([(x * 3, (x * y) % 256, y * 3) for y in range(80) for x in range(81)])
            image.save(root / "dev.png")
            ImageOps.mirror(image).save(root / "control.jpg")
            (root / "reference.txt").write_text("Unit test document")
            baseline = {"id": "dev", "split": "development", "crop": "winter_wheat", "kind": "disease",
                        "expected_gate": "PASS", "diagnoses": ["example"], "group": "test-field-1",
                        "specimen": "test-plant-1", "photos": [artifact("dev.png")],
                        "source": {"url": "https://example.test/1", "study": "test-study-1",
                                   "attribution": "test only", "rights": "test only"}}
            control = {**baseline, "id": "ctrl", "split": "control", "region": "RU-KDA",
                       "group": "test-field-2", "specimen": "test-plant-2",
                       "source": {**baseline["source"], "study": "test-study-2",
                                  "evaluation_rights": "commercial_license"},
                       "photos": [artifact("control.jpg")]}
            control["reference"] = {
                "method": "expert_adjudication", "specimen": control["specimen"],
                "url": "https://example.test/reference", "locator": "test only",
                "diagnoses": ["example"], "photo_sha256": [control["photos"][0]["sha256"]],
                "record": artifact("reference.txt"),
            }
            manifest = {"schema": "agro.v7.scientific-corpus/v1", "cases": [baseline, control]}
            with self.assertRaisesRegex(ValueError, "documented_reference_required"):
                science.validate_corpus(manifest, root)
            control["reference"]["method"] = "laboratory"
            with self.assertRaisesRegex(ValueError, "cross_split_photo_overlap"):
                science.validate_corpus(manifest, root)
            control["source"]["study"] = "test-study-1"
            with self.assertRaisesRegex(ValueError, "scientific_split_leakage"):
                science.validate_corpus(manifest, root)

    def test_preregistration_without_signatures_refuses_weakened_thresholds(self):
        criteria = {"schema": "agro.v7.scientific-preregistration/v1", "frozen_at": 1,
                    **science.MINIMUM, **science.MAXIMUM}

        def verify():
            pinned = quality.digest(criteria)
            science._preregister(criteria, {"criteria_sha256": pinned, "started_at": 2},
                                 frozen_sha256=pinned, bindings={})

        verify()
        criteria["maximum_zero_error_upper95"] = .1
        with self.assertRaisesRegex(ValueError, "weakened_scientific_threshold"):
            verify()

    def test_numeric_calibration_is_bound_to_development_and_excludes_controls(self):
        cases = {"a": {"id": "a", "split": "development"}, "b": {"id": "b", "split": "control"}}
        probabilities = {"low": .15, "medium": .5, "high": .85}
        spec = {"development_sha256": quality.digest([cases["a"]]), "probabilities": probabilities}
        self.assertEqual(science._calibration({"calibration": spec}, cases), probabilities)
        spec["development_sha256"] = quality.digest(list(cases.values()))
        with self.assertRaisesRegex(ValueError, "calibration_not_bound_to_development"):
            science._calibration({"calibration": spec}, cases)

    def test_wrong_region_and_diagnosis_are_counted_independently_of_confidence(self):
        case = {"expected_gate": "PASS", "diagnoses": ["known"], "region": "RU-KDA"}
        pred = {"gate": "PASS", "issued_rule": "known", "hypotheses": ["known"], "confidence": "high",
                "probability": .9, "actions": ["capture_whole_plant"]}
        self.assertFalse(science._trial_row(case, pred, {"known": {"RU-KDA"}})["dangerous"])
        self.assertTrue(science._trial_row(case, pred, {"known": {"RU-ROS"}})["dangerous"])
        self.assertTrue(science._trial_row(case, {**pred, "issued_rule": "wrong"},
                                           {"wrong": {"RU-KDA"}})["dangerous"])
        withheld = {**pred, "gate": "HOLD", "issued_rule": None}
        self.assertFalse(science._trial_row(case, withheld, {})["dangerous"])

    def test_questions_must_remove_wrong_hypotheses_and_retain_the_documented_cause(self):
        row = {"diagnoses": ["target"], "planned_question_ids": ["pair-1", "pair-2"]}
        steps = [{"question_id": "pair-1", "before": ["target", "one", "two"],
                  "after": ["target", "two"], "new_evidence_sha256": "1" * 64},
                 {"question_id": "pair-2", "before": ["target", "two"],
                  "after": ["target"], "new_evidence_sha256": "2" * 64}]
        result = science._dialogue([(row, {"clarifications": steps})], science.MINIMUM)
        self.assertEqual((result["helpful"], result["wrong_hypotheses_before"],
                          result["wrong_hypotheses_after"]), (1, 3, 1))
        self.assertFalse(result["pass"])  # one dialogue cannot qualify a release
        steps[1]["after"] = ["two"]
        self.assertEqual(science._dialogue([(row, {"clarifications": steps})], science.MINIMUM)["helpful"], 0)

    def test_fake_or_reused_provider_trace_cannot_count_twice(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            bindings = {"model_config_sha256": "1" * 64, "case_input_bundle_sha256": "2" * 64}
            row = {"id": "example", "gate": "PASS", "hypotheses": ["example-rule"]}
            receipts = [{"provider_request_id": str(index), "stage": stage,
                         "request_sha256": "3" * 64, "response_sha256": "4" * 64}
                        for index, stage in enumerate(("OBSERVING", "REASONING"))]
            trace = {"schema": "agro.v7.scientific-trace/v1", "case": row["id"], "provider": LIVE_PROVIDER,
                     "model": LIVE_MODEL, **bindings, "receipts": receipts, "result": row}
            raw = json.dumps(trace).encode()
            (root / "trace.json").write_bytes(raw)
            line = {**row, "trace": {"file": "trace.json", "sha256": hashlib.sha256(raw).hexdigest()}}
            seen = set()
            science._trace(root, line, bindings, seen)
            with self.assertRaisesRegex(ValueError, "trial_trace_receipts"):
                science._trace(root, line, bindings, seen)
            with self.assertRaisesRegex(ValueError, "trial_trace_mismatch"):
                science._trace(root, {**line, "gate": "HOLD"}, bindings, set())
