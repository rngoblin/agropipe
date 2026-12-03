import copy
import unittest
from agroscan_v7.contracts import observations, reasoning, reasoning_v2, InvalidEvidence


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.photos = ["photo-1", "photo-2", "photo-3", "photo-4"]
        self.obs = {
            "schema": "agro.v7.observations/v1",
            "crop": "UNKNOWN",
            "uncertainty": "Синтетическая проверка, не диагноз.",
            "observations": [
                {
                    "id": "o1",
                    "kind": "OBSERVED",
                    "text": "Тестовое наблюдение.",
                    "source_refs": self.photos.copy(),
                }
            ],
            "missing_evidence": ["История поля"],
        }
        self.reason = {
            "schema": "agro.v7.reasoning/v1",
            "hypotheses": [
                {
                    "label": "Тестовая гипотеза",
                    "kind": "HYPOTHESIS",
                    "supporting_refs": ["o1"],
                    "contradicting_refs": [],
                    "confidence": "low",
                }
            ],
            "next_steps": ["Получить дополнительные данные."],
            "uncertainty": "Причина не подтверждена.",
        }

    def test_four_distinct_photos_and_detached_result(self):
        value = observations(self.obs, photo_ids=self.photos)
        self.obs["observations"][0]["text"] = "changed"
        self.assertNotEqual(value["observations"][0]["text"], "changed")
        reasoning(self.reason, accepted_observations=value)

    def test_unknown_and_duplicate_sources_fail(self):
        for refs in (["invented-photo"], ["photo-1", "photo-1"]):
            self.obs["observations"][0]["source_refs"] = refs
            with self.assertRaises(InvalidEvidence):
                observations(self.obs, photo_ids=self.photos)

    def test_inference_cannot_rewrite_observations(self):
        self.reason["observations"] = copy.deepcopy(self.obs["observations"])
        with self.assertRaises(InvalidEvidence):
            reasoning(self.reason, accepted_observations=self.obs)

    def test_invented_and_conflicting_support_fail(self):
        self.reason["hypotheses"][0]["supporting_refs"] = ["invented"]
        with self.assertRaises(InvalidEvidence):
            reasoning(self.reason, accepted_observations=self.obs)
        self.reason["hypotheses"][0]["supporting_refs"] = ["o1"]
        self.reason["hypotheses"][0]["contradicting_refs"] = ["o1"]
        with self.assertRaises(InvalidEvidence):
            reasoning(self.reason, accepted_observations=self.obs)

    def test_schema_and_observation_type_fail(self):
        self.obs["observations"][0]["kind"] = "INFERRED"
        with self.assertRaises(InvalidEvidence):
            observations(self.obs, photo_ids=self.photos)
        self.reason["schema"] = "v999"
        with self.assertRaises(InvalidEvidence):
            reasoning(self.reason, accepted_observations=self.obs)

    def test_observation_cannot_invent_crop_code_or_absent_text_source(self):
        self.obs["crop"] = "озимая пшеница"
        with self.assertRaisesRegex(InvalidEvidence, "unsupported_observed_crop"):
            observations(self.obs, photo_ids=self.photos)
        self.obs["crop"] = "UNKNOWN"
        self.obs["observations"][0]["source_refs"] = ["client_text"]
        with self.assertRaisesRegex(InvalidEvidence, "unknown_source"):
            observations(self.obs, photo_ids=self.photos, has_client_text=False)

    def test_intake_question_is_not_a_supported_hypothesis(self):
        assessment = {
            "schema": "agro.v7.reasoning/v2",
            "hypotheses": [{**self.reason["hypotheses"][0], "id": "h1", "label": "история поля?"}],
            "actions": [{"code": "capture_whole_plant", "observation_refs": []}],
            "uncertainty": self.reason["uncertainty"],
            "missing_information": [],
        }
        with self.assertRaisesRegex(InvalidEvidence, "missing_fact_as_hypothesis"):
            reasoning_v2(assessment, accepted_observations=self.obs)
        assessment["hypotheses"] = []
        self.assertEqual(reasoning_v2(assessment, accepted_observations=self.obs)["hypotheses"], [])
