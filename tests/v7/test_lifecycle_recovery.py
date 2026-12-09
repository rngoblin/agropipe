from datetime import date, timedelta
import base64
from io import BytesIO
import unittest
from unittest.mock import patch

from PIL import Image

from agroscan_v7 import intake, knowledge_cards, lifecycle_knowledge, max_measurements
from agroscan_v7 import measured_calculations, phenology, pipeline, report_differential



def normalize_with_photo(payload):
    photo = BytesIO()
    Image.new("RGB", (170, 170)).save(photo, "JPEG")
    items = [{"id": "photo-1", "media_type": "image/jpeg",
              "base64": base64.b64encode(photo.getvalue()).decode()}]
    return pipeline.normalize({**payload, "photos": items})


class LifecycleRecoveryTests(unittest.TestCase):
    def test_twenty_catalog_groups_have_visible_discriminators_and_no_imputed_absence(self):
        groups = set()
        for crop in knowledge_cards.FILES:
            book, _ = knowledge_cards.catalog(crop)
            indexed = {card["id"]: card for card in book["cards"]}
            for feature, (support, counter, organs, patterns, caption) in report_differential.EVIDENCE.items():
                if support not in indexed:
                    continue
                group = indexed[support]["group"]
                self.assertIn(group, knowledge_cards.GROUPS[crop])
                groups.add(group)
                for organ in organs.split():
                    for pattern in patterns.split():
                        finding = {"organ": organ, "pattern": pattern, "appearance": feature}
                        versions, references = report_differential.comparisons(crop, finding)
                        labels = {item["label"]: item for item in versions}
                        self.assertEqual(labels[indexed[support]["label"]]["supports"], caption)
                        if counter:
                            self.assertTrue(labels[indexed[counter]["label"]]["against"])
                        self.assertTrue(references)
                        versions, _ = report_differential.comparisons(crop, {"organ": organ, "pattern": pattern})
                        self.assertTrue(all(not v["supports"] and not v["against"] for v in versions))
        self.assertEqual(groups, {group for catalog in knowledge_cards.GROUPS.values() for group in catalog})
        self.assertEqual(len(groups), 20)
        self.assertFalse(report_differential.appearance_context("windowpane_strips", "root", "surface_loss"))

    def test_development_context_is_explicit_from_emergence_to_harvest(self):
        for crop, intermediate in {
            "winter_wheat": "22 32 47 51 65 75 87",
            "corn": "10 32 53 69 75 87",
            "sunflower": "10 32 55 67 75 87",
        }.items():
            for code in f"00 07 09 {intermediate} 97 99".split():
                facts = {"context": {"growth_stage": "BBCH " + code}}
                self.assertEqual(phenology.reported_stage(facts, crop), code)
                note = lifecycle_knowledge.phase_note(crop, code)
                self.assertTrue(note["nutrition"])
                self.assertTrue(note["source"][1].startswith("https://"))
        self.assertIsNone(phenology.reported_stage({"context": {"growth_stage": "BBCH 13"}}, "sunflower"))
        self.assertIsNone(lifecycle_knowledge.phase_note("UNKNOWN", "09"))

    def test_max_measurements_require_provenance_and_complete_time_series(self):
        _, _, initial = intake.parse(
            "Культура: кукуруза\nДата сева: 2026-06-01\nДата осмотра: 2026-06-10\nФаза: BBCH 71"
        )
        lines = [
            f"Замер погоды: метеостанция поля; пост 01; {date(2026, 6, 1) + timedelta(days=index)}; 10; 22; 10"
            for index in range(10)
        ]
        lines.append("Паспорт спелости: паспорт сорта; гибрид 1; 10; 120; 180")
        _, _, first = intake.parse("\n".join(lines[:7]))
        _, _, rest = intake.parse("\n".join(lines[7:]))
        self.assertFalse(intake.new_evidence(initial, intake.merge_payload(initial, first)))
        normalized = normalize_with_photo(intake.merge_payload(initial, first))
        self.assertNotIn("measurements", normalized)
        data = first["measurements"]
        self.assertEqual(max_measurements.results(data, normalized), {})
        data = max_measurements.merge(data, rest["measurements"])
        result = max_measurements.results(data, normalized)
        self.assertEqual(result["gdd_c_days"], 60)
        self.assertEqual(result["maturity_days"], [10, 20])
        self.assertEqual(result["origin"], "authenticated_client")
        with self.assertRaisesRegex(ValueError, "weather_source"):
            intake.parse("Замер погоды: взято из сети; пост 01; 2026-06-01; 10; 22; 10")
        other = intake.parse(lines[0].replace("22", "23"))[2]
        with self.assertRaisesRegex(ValueError, "measurement_conflict"):
            max_measurements.merge(data, other["measurements"])
        wrong_base = intake.parse(lines[-1].replace("; 10;", "; 15;"))[2]["measurements"]
        self.assertNotIn("maturity_days", max_measurements.results({**data, **wrong_base}, normalized))

    def test_source_rows_do_not_reach_provider_and_yield_needs_five_plots_after_filling(self):
        text = "Культура: кукуруза\nДата сева: 2026-04-04\nДата осмотра: 2026-10-10\nФаза: BBCH 89"
        _, _, payload = intake.parse(text + "\n" + "\n".join(
            f"Замер урожайности: полевой журнал; 2026-10-10; SECRET-{idx}; 7; 14; 35; 300"
            for idx in range(5)
        ) + "\nУчёт уборки: журнал уборки; 2026-10-10; 10000; 8000; 40000")
        normalized = normalize_with_photo(payload)
        data = payload["measurements"]
        result = max_measurements.results(data, normalized)
        self.assertEqual(result["measured_yield_kg_ha"], 10290)
        self.assertEqual(result["gross_margin_rub_ha"], 40000)
        premature = {**normalized, "context": {**normalized["context"], "growth_stage": "BBCH 63"}}
        self.assertFalse(max_measurements.results(data, premature))
        self.assertNotIn("secret", str(normalized).lower())
        bounded = {**data, "yield": dict(list(data["yield"].items())[:4])}
        self.assertNotIn("measured_yield_kg_ha", max_measurements.results(bounded, normalized))

    def test_two_distinct_configured_evidence_roots_fail_closed(self):
        with patch.dict("os.environ", {measured_calculations.FLAG: "/canonical",
                                       measured_calculations.LEGACY_FLAG: "/previous"}):
            self.assertEqual(measured_calculations.load("a" * 32, {}), {})
