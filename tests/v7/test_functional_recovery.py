import base64
from datetime import date, timedelta
from io import BytesIO
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image, ImageOps

from agroscan_v7 import agronomic_context, intake, measured_calculations, phenology, pipeline, report_differential
from agroscan_v7 import v31_adapter
from agroscan_v7.commercial import _crm_photo_assessment
from agroscan_v7.contracts import InvalidEvidence, observations
from test_intelligent_diagnostics import control_input
from test_phenology import visual_observation


class FunctionalRecoveryTests(unittest.TestCase):
    def test_shared_core_phase_root_state_and_nutrition_use_accepted_features(self):
        normalized = {**control_input(), "visual_first": True}
        normalized["context"]["soil_texture"] = "песчаная"
        obs, reason = visual_observation()
        obs["visual"]["morphology"] = [{"feature": "roots", "photos": ["photo-1"]}]
        obs["visual"]["findings"] = [
            {"organ": "leaf", "pattern": "discoloration", "appearance": "yellow",
             "leaf_tier": "lower", "location": "surface", "pest": None,
             "confidence": "high", "photos": ["photo-1"]},
        ]
        obs = observations(obs, photo_ids=[item["id"] for item in normalized["images"]])
        visual = phenology.select(normalized, obs)
        result = v31_adapter.assess(normalized, obs, visual)
        self.assertEqual(result["standard_version"], "3.1.0")
        self.assertEqual(result["stage"]["value"], "vegetative")
        self.assertIn("укоренение", result["condition"]["dimensions"]["roots"]["note"])
        nutrients = {row["nutrient"]: row for row in result["nutrition"]}
        self.assertGreater(nutrients["N"]["level"], 0)
        self.assertGreater(nutrients["B"]["level"], 0)
        self.assertTrue(all(not row["application_justified_now"] for row in nutrients.values()))
        self.assertFalse(result["publication"]["delivery_authority"])

    def test_an_expanded_bbch_code_does_not_change_the_legacy_crm_payload(self):
        original = {**control_input(), "visual_first": True}
        obs, _ = visual_observation()
        obs["visual"]["stage"].update(code="65", marker="middle_disc_flowering", leaf_count=None)
        sent = observations(obs, photo_ids=["photo-1", "photo-2", "photo-3", "photo-4"])
        selected = phenology.select(original, sent)
        self.assertEqual(selected["stage"]["code"], "65")
        self.assertIsNone(_crm_photo_assessment(selected)["stage"])
        self.assertNotEqual(pipeline.knowledge("sunflower", visual=True)["version_sha256"],
                            pipeline.knowledge("sunflower", visual=True, extended=True)["version_sha256"])
        obs["visual"]["stage"].update(code="89", marker="fully_hard_seed")
        with self.assertRaisesRegex(InvalidEvidence, "bbch_marker_mismatch"):
            observations(obs, photo_ids=["photo-1", "photo-2", "photo-3", "photo-4"])

    def test_arguments_use_the_same_visible_object_and_do_not_infer_absence(self):
        lack, _ = report_differential.comparisons("corn", {"organ": "ear", "pattern": "gall_like"})
        self.assertTrue(all(not v["against"] for v in lack))
        specific, _ = report_differential.comparisons(
            "corn", {"organ": "ear", "pattern": "gall_like", "appearance": "galls_with_normal_kernels"},
        )
        self.assertEqual(sum(bool(v["supports"]) for v in specific), 1)
        self.assertEqual(sum(bool(v["against"]) for v in specific), 1)
        self.assertIn("не показано", " ".join(line for v in specific for line in v["against"]))

    def test_archive_survives_window_rotation_and_rejected_duplicate_is_not_new_evidence(self):
        def payload(photos):
            return {"crop": "UNKNOWN", "context": {}, "photos": photos, "text": ""}

        items = control_input()["images"]
        initial = [{"id": item["id"], "media_type": "image/jpeg", "base64": item["data_uri"].split(",", 1)[1]}
                   for item in items]
        initial = intake.merge_payload(payload([]), payload(initial))["photos"]
        source = BytesIO(base64.b64decode(initial[0]["base64"]))
        out = BytesIO()
        with Image.open(source) as image:
            ImageOps.mirror(image).save(out, "JPEG")
        extra = {"id": "photo-1", "media_type": "image/jpeg", "base64": base64.b64encode(out.getvalue()).decode()}
        with sqlite3.connect(":memory:") as db:
            db.execute("CREATE TABLE cases(id TEXT PRIMARY KEY, payload TEXT)")
            db.execute("CREATE TABLE intake_revisions(case_id TEXT, revision INTEGER, payload TEXT)")
            db.execute("INSERT INTO cases VALUES(?,?)", ("case", json.dumps(payload(initial))))
            second = intake.merge_case_payload(db, "case", payload([extra]), prior=payload(initial))
            db.execute("INSERT INTO intake_revisions VALUES(?,?,?)", ("case", 1, json.dumps(second)))
            self.assertEqual(len(second["photos"]), 4)
            self.assertEqual(len(intake.archived_photos(db, "case")), 5)
            third = intake.merge_case_payload(db, "case", payload(initial[:1]), prior=second)
            self.assertFalse(intake.new_evidence(second, third))
            self.assertEqual(third, second)
            self.assertEqual(intake.archived_photos(db, "foreign"), ())

    def test_reported_context_is_attributed_and_conflicting_dates_are_dropped(self):
        context = {"sowing_date": "2026-11-02", "survey_date": "2026-10-02", "soil_texture": "Супесь",
                   "field_operation": "Неопознанный текст"}
        self.assertEqual(agronomic_context.structured(context),
                         {"soil_texture": {"value": "супесь", "source": "client_report"}})

    def test_calculations_require_matching_case_and_complete_measured_inputs(self):
        normalized = {**control_input(), "crop": "corn"}
        start = date(2026, 6, 1)
        normalized["context"].update(sowing_date=start.isoformat(), survey_date="2026-06-10")
        days = [{"date": (start + timedelta(days=index)).isoformat(), "tmin_c": 10, "tmax_c": 22}
                for index in range(10)]
        record = {"schema": measured_calculations.SCHEMA, "case": "case", "crop": "corn",
                  "input_sha256": measured_calculations.input_digest(normalized),
                  "measurements": {
                      "yield": {"plants_m2": 7, "rows_per_ear": 14, "kernels_per_row": 35,
                                "thousand_grain_g": 300, "samples": 5, "evidence_sha256": "a" * 64},
                      "weather": {"from": "2026-06-01", "to": "2026-06-10", "base_c": 10,
                                  "days": days, "source_sha256": "b" * 64},
                      "maturity": {"gdd_min": 180, "gdd_max": 240, "reference_sha256": "c" * 64},
                      "economics": {"sale_rub_t": 10000, "direct_rub_ha": 30000,
                                    "harvest_kg_ha": 7000, "source_sha256": "d" * 64},
                  }}
        outcome = measured_calculations.evaluate(record, "case", normalized)
        self.assertEqual(outcome, {"measured_yield_kg_ha": 10290.0, "gdd_c_days": 60,
                                   "maturity_days": [20, 30], "gross_margin_rub_ha": 40000})
        with self.assertRaisesRegex(ValueError, "measurement_binding"):
            measured_calculations.evaluate(record, "other", normalized)
        days.pop(3)
        with self.assertRaisesRegex(ValueError, "weather_coverage"):
            measured_calculations.evaluate(record, "case", normalized)

    def test_measurement_sidecar_depends_on_hashes_of_private_source_files(self):
        def write(path, data):
            path.write_bytes(data)
            path.chmod(0o600)

        normalized = {**control_input(), "crop": "corn"}
        case = "1" * 32
        raw_source = b"operator-accepted test evidence"
        source_digest = sha256(raw_source).hexdigest()
        record = {"schema": measured_calculations.SCHEMA, "case": case, "crop": "corn",
                  "input_sha256": measured_calculations.input_digest(normalized),
                  "measurements": {"economics": {"sale_rub_t": 10000, "direct_rub_ha": 30000,
                                                  "harvest_kg_ha": 7000, "source_sha256": source_digest}}}
        raw = json.dumps(record).encode()
        with tempfile.TemporaryDirectory() as tmp, patch.dict("os.environ", {measured_calculations.FLAG: tmp}):
            root = Path(tmp)
            sources = root / "sources"
            sources.mkdir(mode=0o700)
            evidence = sources / source_digest
            write(root / (case + ".sha256"), sha256(raw).hexdigest().encode())
            write(root / (case + ".json"), raw)
            self.assertEqual(measured_calculations.load(case, normalized), {})
            write(evidence, raw_source)
            self.assertEqual(measured_calculations.load(case, normalized)["gross_margin_rub_ha"], 40000)
            write(evidence, b"tampered")
            self.assertEqual(measured_calculations.load(case, normalized), {})

    def test_ripening_by_inspection_is_reported_with_its_source_and_cannot_override_a_photo(self):
        data = {**control_input(), "visual_first": True}
        data["context"]["growth_stage"] = "BBCH 89"
        obs, reason = visual_observation()
        visual = phenology.select(data, obs)
        self.assertTrue(phenology.conflicts_with_reported_stage(data, visual))
        obs["visual"]["stage"] = None
        visual = phenology.select(data, obs)
        assessed = v31_adapter.assess(data, obs, visual)
        self.assertEqual((assessed["stage"]["value"], assessed["stage"]["kind"]), ("ripening", "OWNER_REPORTED"))
