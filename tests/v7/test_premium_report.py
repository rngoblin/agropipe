import unittest
from io import BytesIO
from unittest.mock import patch

from pypdf import PdfReader

from agroscan_v7 import quality, report
from test_intelligent_diagnostics import catalog_fixture, control_input
from test_phenology import visual_observation


class PremiumReportTests(unittest.TestCase):
    def setUp(self):
        self.normalized = {**control_input(), "visual_first": True}
        self.observed, self.reason = visual_observation()
        self.catalog = catalog_fixture()
        self.enterContext(patch.object(quality, "load_catalog", return_value=self.catalog))

    def evidence(self, result, *, projected=False):
        photos = [
            {key: photo[key] for key in ("id", "sha256", "source_sha256")}
            for photo in self.normalized["images"]
        ]
        evidence = result.pop("projection") if projected else {
            "observations": self.observed, "assessment": self.reason,
        }
        return {
            "schema": "agro.v7.validated-assessment/v1",
            "photos": photos,
            "quality_gate": result,
            "photo_assessment": self.observed_visual() if projected else None,
            **evidence,
        }

    def observed_visual(self):
        from agroscan_v7.phenology import select

        return select(self.normalized, self.observed)

    def pdf_text(self, evidence, *, restricted=False):
        pdf = report.render("private-test-case-id", 1, self.normalized, evidence, restricted=restricted)
        pages = PdfReader(BytesIO(pdf)).pages
        self.assertEqual(sum(len(page.images) for page in pages), 4)
        extracted = " ".join(" ".join(page.extract_text() for page in pages).split())
        self.assertNotIn("private-test-case-id", extracted)
        self.assertNotIn("photo-1", extracted)
        for label in ("AGROSCAN", "F1", "F2", "F3", "F4", "Основания и границы вывода"):
            self.assertIn(label, extracted)
        return extracted

    def test_pass_prints_reviewed_comparison_and_qualified_bbch(self):
        gate = quality.evaluate(self.normalized, self.observed, self.reason)
        self.assertEqual(gate["status"], "PASS")
        text = self.pdf_text(self.evidence(gate, projected=True))
        for item in ("Агрономическое заключение", "Диагностические альтернативы", "Учебная гипотеза А",
                     "Учебная гипотеза Б", "За.", "Против.", "Проверить.", "BBCH 14"):
            self.assertIn(item, text)

    def test_preliminary_drops_hypotheses_private_text_and_treatment(self):
        self.normalized["client_text"] = "Личный номер +7 000 000-00-00"
        self.reason["hypotheses"][0]["label"] = "Выдуманная причина"
        self.normalized["context"]["management_history"] = "Не переносить частный текст в PDF"
        text = self.pdf_text(self.evidence({"status": "HOLD"}), restricted=True)
        for item in ("Предварительная диагностическая оценка", "Условная перспектива", "Приоритетные действия"):
            self.assertIn(item, text)
        for item in ("Диагностические альтернативы", "Выдуманная причина", "Личный номер", "частный текст"):
            self.assertNotIn(item, text)

    def test_visual_report_does_not_infer_sowing_type_from_photos(self):
        self.normalized["crop"] = "UNKNOWN"
        self.observed.update(crop="winter_wheat", observations=[])
        self.observed["visual"].update(crop_signs=[], stage=None, findings=[], extent=None)
        self.reason["hypotheses"] = []
        text = self.pdf_text(self.evidence({"status": "HOLD"}), restricted=True)
        self.assertIn("Отчёт визуального обследования", text)
        self.assertIn("Культура пока не определена", text)
        self.assertNotIn("Озимая", text)
        self.assertNotIn("Условная перспектива", text)


if __name__ == "__main__":
    unittest.main()
