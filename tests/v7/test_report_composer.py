from copy import deepcopy
import unittest
from agroscan_v7.report_composer import ReportComposer, CompositionError, words


class ComposerTests(unittest.TestCase):
    def setUp(self):
        self.obs = {
            "crop": "UNKNOWN",
            "uncertainty": "Точная причина неизвестна.",
            "observations": [
                {
                    "id": f"o{i}",
                    "text": f"Видимый признак {i}.",
                    "source_refs": [f"photo-{i}"],
                }
                for i in range(1, 5)
            ],
        }
        self.reason = {
            "uncertainty": "Нельзя выбирать обработку без проверки причины.",
            "missing_information": [],
            "actions": [{"code": "consult_agronomist", "observation_refs": ["o1"]}],
            "hypotheses": [
                {
                    "id": "h1",
                    "label": "Возможный стресс: детали",
                    "confidence": "low",
                    "supporting_refs": ["o1", "o2"],
                    "contradicting_refs": ["o4"],
                },
                {
                    "id": "h2",
                    "label": "Редкая причина",
                    "confidence": "low",
                    "supporting_refs": ["o1"],
                    "contradicting_refs": [],
                },
            ],
        }

    def test_deterministic_extractive_view_keeps_confidence_refs_and_full_source(self):
        original = deepcopy((self.obs, self.reason))
        m = ReportComposer().compose(self.obs, self.reason)
        self.assertEqual(m, ReportComposer().compose(self.obs, self.reason))
        self.assertEqual((self.obs, self.reason), original)
        self.assertLessEqual(words(m.summary), 45)
        self.assertEqual(len(m.observations), 4)
        self.assertEqual(len(m.hypotheses), 1)
        self.assertEqual(m.hypotheses[0]["confidence"], "low")
        self.assertEqual(m.hypotheses[0]["contradicting_refs"], ["o4"])
        self.assertEqual(m.omitted_hypothesis_ids, ("h2",))
        self.assertIn("Нельзя", m.uncertainty)
        for o in m.observations:
            source = next(x for x in self.obs["observations"] if x["id"] == o["id"])
            self.assertIn(o["text"], source["text"])
            self.assertEqual(list(o["source_refs"]), source["source_refs"])

    def test_warning_in_omitted_item_is_preserved(self):
        self.obs["observations"].append(
            {
                "id": "meta",
                "text": "Печатный логотип. Нельзя применять препарат.",
                "source_refs": ["photo-1"],
            }
        )
        m = ReportComposer().compose(self.obs, self.reason)
        self.assertIn("meta", m.omitted_observation_ids)
        self.assertIn("Нельзя применять препарат.", m.uncertainty)

    def test_unknown_long_caveat_or_summary_requires_operator(self):
        self.reason["uncertainty"] = " ".join(
            f"Ограничение {i} не выяснено." for i in range(40)
        )
        with self.assertRaisesRegex(CompositionError, "uncertainty"):
            ReportComposer().compose(self.obs, self.reason)
        self.reason["uncertainty"] = "Причина неизвестна."
        self.reason["hypotheses"][0]["label"] = "Возможный стресс " * 30
        with self.assertRaisesRegex(CompositionError, "summary"):
            ReportComposer().compose(self.obs, self.reason)

    def test_ranking_is_not_array_prefix(self):
        self.obs["observations"].insert(
            0, {"id": "scene", "text": "Растение на фоне.", "source_refs": ["photo-1"]}
        )
        self.obs["observations"][-1]["text"] = (
            "На листьях бледные пятна и подсохшие кончики."
        )
        result = ReportComposer().compose(self.obs, self.reason)
        self.assertIn("o4", [o["id"] for o in result.observations])
        self.assertNotEqual(result.observations[0]["id"], "scene")

    def test_reviewed_actions_are_bound_to_entire_analysis(self):
        import hashlib, json
        from unittest.mock import patch
        from agroscan_v7.report_composer import reviewed_edition

        model = ReportComposer().compose(self.obs, self.reason)
        digest = hashlib.sha256(
            json.dumps(
                [self.obs, self.reason],
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        edition = {
            "analysis_sha256": digest,
            "summary": "Проверенная редакция.",
            "observations": list(model.observations),
            "labels": {"h1": "Возможный стресс"},
            "counter_evidence": {},
            "actions": ["Проверить признаки."],
            "uncertainty": self.reason["uncertainty"],
            "action_sources": [["assessment.actions[0]"]],
        }
        with patch(
            "agroscan_v7.report_composer.Path.read_text",
            return_value=json.dumps(edition),
        ):
            self.assertEqual(
                reviewed_edition(model, self.obs, self.reason).actions,
                ("Проверить признаки.",),
            )
            changed = deepcopy(self.reason)
            changed["uncertainty"] += " Срочно требуется осмотр."
            self.assertEqual(reviewed_edition(model, self.obs, changed), model)
