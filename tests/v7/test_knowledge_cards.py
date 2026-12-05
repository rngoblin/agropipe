import json
import unittest
from pathlib import Path

from agroscan_v7 import knowledge_cards, quality, texts


ROOT = Path(__file__).resolve().parents[2]
VALIDATION = ROOT / "docs/v7/agronomic-validation"


class KnowledgeCardsTests(unittest.TestCase):
    def setUp(self):
        controls = json.loads((VALIDATION / "knowledge-dialogue-controls-v1.json").read_bytes())
        self.controls = controls["cases"]
        self.assertEqual(controls["status"], "synthetic_development_only")

    @staticmethod
    def evidence(case):
        return {
            "crop": case["crop"], "observations": [{
                "id": "o1", "source_refs": ["photo-1"], "text": case["observation"],
            }],
        }, {
            "hypotheses": [
                {"label": code, "supporting_refs": ["o1"], "contradicting_refs": []}
                for code in case["hypotheses"]
            ],
        }

    def test_inventory_preserves_ids_and_approved_catalog_is_independent(self):
        old = json.loads((ROOT / "agroscan_v7/knowledge/candidate-rules-v1.json").read_bytes())
        original = {entry["id"]: entry["crop"] for entry in old["rules"]}
        all_ids = {}
        for crop in knowledge_cards.FILES:
            book, _ = knowledge_cards.catalog(crop)
            self.assertEqual((len(book["cards"]), book["status"]), (10, "scientific_validation_required"))
            self.assertEqual(quality.approved_rules(quality.load_catalog(), crop), {})
            for card in book["cards"]:
                self.assertNotIn(card["id"], all_ids)
                self.assertNotIn("verified", (card.get("status"), card.get("review_status")))
                all_ids[card["id"]] = crop
                for item in card["questions"]:
                    self.assertFalse(quality._TREATMENT.search(item["text"]))
                    self.assertFalse(quality._TREATMENT.search(item.get("without_photo", "")))
        self.assertEqual(len(all_ids), 30)
        self.assertEqual({key: all_ids[key] for key in original}, original)

    def test_all_groups_have_reciprocal_comparisons_and_a_photo_or_text_path(self):
        from itertools import combinations

        group_count = pair_count = 0
        for crop in knowledge_cards.FILES:
            book, _ = knowledge_cards.catalog(crop)
            groups = {item["group"] for item in book["cards"]}
            group_count += len(groups)
            for group in groups:
                cards = [item for item in book["cards"] if item["group"] == group]
                for left, right in combinations(cards, 2):
                    pair_count += 1
                    for a, b in ((left, right), (right, left)):
                        self.assertIn(b["id"], {alt["id"] for alt in a["alternatives"]})
                        self.assertIn(b["id"], {question["against"] for question in a["questions"]})
                    questions = [question for a, b in ((left, right), (right, left))
                                 for question in a["questions"] if question["against"] == b["id"]]
                    self.assertTrue(any(question.get("without_photo") for question in questions))
        self.assertEqual((group_count, pair_count), (11, 30))

    def test_controls_choose_one_authored_question_and_photo_free_alternative(self):
        self.assertEqual(len(self.controls), 12)
        for case in self.controls:
            with self.subTest(case=case["id"]):
                obs, reason = self.evidence(case)
                gate = {"status": "CLARIFY", "requested_fields": [case["expected_field"]]}
                picked = knowledge_cards.select(case["crop"], obs, reason, gate, {"photo-1"})
                item = knowledge_cards.resolve(picked)
                self.assertEqual(item["field"], case["expected_field"])
                self.assertTrue({picked["against"], picked["card"]} <= set(case["hypotheses"]))
                self.assertIn(item["text"], texts.question(["photos"], differential=item))
                self.assertIn(item["without_photo"], texts.question(["visual_description"], differential=item))

                reason["hypotheses"].reverse()
                self.assertEqual(knowledge_cards.select(case["crop"], obs, reason, gate, {"photo-1"}), picked)
                next_question = knowledge_cards.select(
                    case["crop"], obs, reason, gate, {"photo-1"}, (picked["pair"], *picked["prompts"]),
                )
                if len(case["hypotheses"]) > 2:
                    self.assertIsNotNone(next_question)
                    self.assertNotEqual(picked["pair"], next_question["pair"])
                    self.assertFalse(set(picked["prompts"]).intersection(next_question["prompts"]))
                else:
                    self.assertIsNone(next_question)
                self.assertIsNone(knowledge_cards.resolve({**picked, "sha256": "stale"}))

    def test_unknown_crop_unsuitable_photos_and_gate_decisions_are_unchanged(self):
        case = self.controls[0]
        obs, reason = self.evidence(case)
        inquiry = {"status": "CLARIFY", "requested_fields": ["photos"]}
        self.assertIsNone(knowledge_cards.select("UNKNOWN", obs, reason, inquiry, {"photo-1"}))
        self.assertIsNone(knowledge_cards.select("sunflower", obs, reason, inquiry, {"photo-1"}))
        self.assertIsNone(knowledge_cards.select(case["crop"], obs, reason, inquiry, set()))
        for gate in (
            {"status": "HOLD"}, {"status": "PASS"}, {**inquiry, "reason": "insufficient_crop_evidence"},
            {**inquiry, "requested_view": "whole_plant"}, {**inquiry, "requested_fields": ["crop", "photos"]},
        ):
            self.assertIsNone(knowledge_cards.select(case["crop"], obs, reason, gate, {"photo-1"}))
        for unusable in (
            {"label": "unregistered-hypothesis"}, {"label": "corn-gls"},
            {"contradicting_refs": ["o2"]}, {"supporting_refs": ["unknown"]},
        ):
            obs, reason = self.evidence(case)
            reason["hypotheses"][0].update(unusable)
            self.assertIsNone(knowledge_cards.select(case["crop"], obs, reason, inquiry, {"photo-1"}))
