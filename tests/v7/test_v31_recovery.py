import unittest
from copy import deepcopy
from io import BytesIO

from pypdf import PdfReader

from agroscan_v7 import knowledge_cards, morphology, phenology, professional_assessment, quality, report, report_differential
from agroscan_v7.commercial import _crm_photo_assessment
from agroscan_v7.contracts import InvalidEvidence, observations
from agroscan_v7.pipeline import inference_request
from agroscan_v7.provider import QwenConfig
from test_intelligent_diagnostics import control_input
from test_phenology import visual_observation


class V31RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.normalized = {**control_input(), "visual_first": True}
        self.observed, self.reason = visual_observation()
        self.ids = [photo["id"] for photo in self.normalized["images"]]

    def test_existing_checkpoint_and_crm_contract_are_stable(self):
        old = phenology.select(self.normalized, self.observed)
        self.assertNotIn("morphology", old)
        new_data = deepcopy(self.observed)
        new_data["visual"]["morphology"] = [{"feature": "green", "photos": ["photo-1"]}]
        parsed = observations(new_data, photo_ids=self.ids)
        new = phenology.select(self.normalized, parsed)
        self.assertEqual(_crm_photo_assessment(new), _crm_photo_assessment(old))
        self.assertIn("morphology", new)

    def test_no_invented_source_feature_or_mixed_crop_interpretation(self):
        feature = {"feature": "green", "photos": ["photo-1"]}
        self.observed["visual"]["morphology"] = [feature]
        photos = self.ids
        for changes, code in (({"photos": ["other-case-photo"]}, "invalid_visual_code"),
                              ({"feature": "healthy_yield"}, "invalid_visual_code"),
                              ({"photos": ["photo-1", "photo-1"]}, "duplicate_visual_refs")):
            with self.subTest(changes=changes):
                invalid = deepcopy(self.observed)
                invalid["visual"]["morphology"] = [{**feature, **changes}]
                with self.assertRaisesRegex(InvalidEvidence, code):
                    observations(invalid, photo_ids=photos)
        self.observed["visual"]["crop_signs"][1] = {
            "crop": "corn", "marker": "ear", "photo": "photo-2",
        }
        rows = morphology.project(phenology.select(self.normalized, self.observed))
        self.assertTrue(rows)
        self.assertFalse(any(row.get("relationship") or row["positive"] for row in rows))

    def test_same_photo_crop_support_and_source_limits_reach_qwen_without_changing_gate(self):
        before = quality.evaluate(self.normalized, self.observed, self.reason)
        self.observed["visual"]["morphology"] = [
            {"feature": "green", "photos": ["photo-1"]},
            {"feature": "roots", "photos": ["photo-3"]},
        ]
        config = QwenConfig()
        _, first, _, _ = inference_request(config, self.normalized)
        _, second, _, _ = inference_request(config, self.normalized, accepted=self.observed)
        self.assertEqual(first["knowledge"]["version_sha256"], second["knowledge"]["version_sha256"])
        rows = second["morphology_context"]["relationships"]
        self.assertTrue(any(row["photos"] == ["photo-1"] and "питанием" in row["limitations"] for row in rows))
        self.assertFalse(any(row["dimension"] == "roots" for row in rows))
        after = quality.evaluate(self.normalized, self.observed, self.reason)
        self.assertEqual((after["status"], after["reason"]), (before["status"], before["reason"]))

    def test_pdf_renders_structure_and_limits_from_the_same_evidence(self):
        self.observed["visual"]["morphology"] = [{"feature": "green", "photos": ["photo-1"]}]
        case = {
            "schema": "agro.v7.validated-assessment/v1",
            "observations": self.observed,
            "assessment": self.reason,
            "photos": [{key: photo[key] for key in ("id", "sha256", "source_sha256")}
                       for photo in self.normalized["images"]],
            "quality_gate": {"status": "HOLD"},
        }
        pdf = report.render("control", 1, self.normalized, case, restricted=True)
        extracted = " ".join(" ".join(page.extract_text() for page in PdfReader(BytesIO(pdf)).pages).split())
        for clause in ("Положительные признаки", "Зелёная листовая поверхность (F1)",
                       "Цвет не устанавливает обеспеченность питанием"):
            self.assertIn(clause, extracted)

    def test_catalog_is_tied_to_organ_and_culture_and_cannot_invent_counterevidence(self):
        found = {"organ": "head", "pattern": "insect"}
        versions, sources = report_differential.comparisons("sunflower", found)
        self.assertGreaterEqual(len(versions), 2)
        self.assertTrue(all(not row["supports"] and not row["against"] for row in versions))
        self.assertTrue(all(not quality._TREATMENT.search(row["needed"]) for row in versions))
        self.assertTrue(all(link.startswith("https://") for _, link in sources))
        self.assertEqual(report_differential.comparisons("UNKNOWN", found), ((), ()))
        self.assertEqual(report_differential.comparisons("corn", found), ((), ()))

    def test_lower_tier_changes_differential_only_when_source_proves_the_tier(self):
        found = {"organ": "leaf", "pattern": "necrosis", "location": "tip", "pest": None,
                 "confidence": "high", "photos": ["photo-1"], "leaf_tier": "lower"}
        self.observed["visual"]["findings"] = [found]
        observations(self.observed, photo_ids=self.ids)
        visual = phenology.select(self.normalized, self.observed)
        objects, _ = professional_assessment.build(visual)
        self.assertIn("нижний ярус", objects[0]["location"])
        self.assertTrue(any("Старение листа" in row["label"] for row in objects[0]["versions"]))
        self.assertNotIn("leaf_tier", _crm_photo_assessment(visual)["findings"][0])
        del found["leaf_tier"]
        objects, _ = professional_assessment.build(phenology.select(self.normalized, self.observed))
        self.assertFalse(any("Старение листа" in row["label"] for row in objects[0]["versions"]))
        found.update(organ="root", leaf_tier="lower")
        with self.assertRaisesRegex(InvalidEvidence, "leaf_tier_without_leaf"):
            observations(self.observed, photo_ids=self.ids)

    def test_unranked_candidates_suggest_a_discriminating_question_but_do_not_admit_a_report(self):
        self.observed["visual"]["findings"] = [
            {"organ": "head", "pattern": "insect", "location": "surface", "pest": "unidentified",
             "confidence": "high", "photos": ["photo-1"]},
        ]
        visual = phenology.select(self.normalized, self.observed)
        self.reason["hypotheses"] = []
        gate = {"status": "CLARIFY", "reason": "insufficient_evidence", "requested_fields": ["photos"]}
        args = ("sunflower", self.observed, self.reason, gate, set(self.ids))
        chosen = knowledge_cards.select(*args, visual=visual)
        self.assertIsNotNone(chosen)
        self.assertTrue(knowledge_cards.resolve(chosen)["without_photo"])
        self.assertIsNone(knowledge_cards.select(*args, [chosen["pair"]], visual=visual))
        gate["status"] = "HOLD"
        self.assertIsNone(knowledge_cards.select(*args, visual=visual))
