import unittest
from io import BytesIO
from unittest.mock import patch

from pypdf import PdfReader

from agroscan_v7 import phenology, professional_assessment, quality, report, texts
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
        self.assertEqual(sum(report._painted_images(page) for page in pages), 4)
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

    def test_pest_observations_and_crop_specific_clarifications_reach_all_three_pdfs(self):
        for crop, organ, marker, other, label in (
            ("sunflower", "head", "sunflower_head", "broad_heart_leaf", "корзинка подсолнечника"),
            ("corn", "ear", "ear", "tassel", "початок кукурузы"),
            ("winter_wheat", "spike", "wheat_spike", "wheat_ligule_auricles", "колос пшеницы"),
        ):
            with self.subTest(crop=crop):
                self.normalized["crop"] = self.observed["crop"] = crop
                self.normalized["context"]["field_distribution"] = "группами"
                self.observed["visual"].update(stage=None, extent=None, missing_views=["reproductive"], crop_signs=[
                    {"crop": crop, "marker": marker, "photo": "photo-1"},
                    {"crop": crop, "marker": other, "photo": "photo-2"},
                ], findings=[
                    {"organ": organ, "pattern": kind, "location": "surface", "pest": pest,
                     "confidence": "high", "photos": [photo]}
                    for kind, pest, photo in (("holes", None, "photo-1"), ("insect", "unidentified", "photo-1"),
                                              ("insect", "unidentified", "photo-2"), ("webbing", None, "photo-2"),
                                              ("surface_loss", None, "photo-3"), ("tunnel", None, "photo-4"))
                ])
                visual = self.observed_visual()
                known = phenology.reproductive_context(visual, self.observed)
                question = texts.question(["growth_stage", "visual_description"], crop=crop,
                                          view="reproductive", reproductive=known)
                self.assertIn(texts.REPRODUCTIVE_DETAIL[known], question)
                self.assertNotIn("появились ли", question)
                self.assertIsNone(visual["stage"])
                text = self.pdf_text(self.evidence({"status": "HOLD", "requested_view": "reproductive"}), restricted=True)
                for expected in (label, "снимки F1, F2", "тонкие нити", "участок утраты ткани",
                                 "видимый ход в ткани", "группами"):
                    self.assertIn(expected, text)
                self.assertNotIn("появились ли", text)
                self.assertNotRegex(text, r"BBCH\s+\d{2}")

    def test_multi_page_projection_distinguishes_organs_uses_traits_and_asks_no_questions(self):
        self.normalized["crop"] = self.observed["crop"] = "corn"
        self.observed["visual"].update(stage=None, extent=None, crop_signs=[
            {"crop": "corn", "marker": "ear", "photo": "photo-1"},
            {"crop": "corn", "marker": "tassel", "photo": "photo-2"},
        ])
        self.observed["visual"]["findings"] = [
            {"organ": organ, "pattern": kind, "location": location, "pest": pest,
             "confidence": "high", "photos": [photo], **extra}
            for organ, kind, location, pest, photo, extra in (
                ("ear", "gall_like", "tip", None, "photo-1", {}),
                ("ear", "gall_like", "tip", None, "photo-2", {}),
                ("ear", "insect", "tip", "caterpillar_like", "photo-1", {"pest_traits": ["visible_segments"]}),
                ("ear", "tunnel", "tip", None, "photo-1", {}),
                ("husk", "necrosis", "edge", None, "photo-2", {}),
                ("grain", "unfilled", "central", None, "photo-3", {}),
                ("root", "holes", "base", None, "photo-4", {}),
                ("leaf", "discoloration", "edge", None, "photo-4", {}),
            )
        ]
        self.normalized["context"]["weather"] = "Посторонняя инструкция с вопросом?"
        evidence = self.evidence({"status": "HOLD", "reason": "contradictory_evidence"})
        text = self.pdf_text(evidence, restricted=True)
        pdf = report.render("private-test-case-id", 2, self.normalized, evidence, restricted=True)
        self.assertGreater(len(PdfReader(BytesIO(pdf)).pages), 2)
        for expected in ("Диагностические объекты", "различимые сегменты тела", "Недостающие доказательства",
                         "Методика полевого обследования", "Чего делать не следует", "CIMMYT", "доказывает питание"):
            self.assertIn(expected, text)
        objects, _ = professional_assessment.build(self.observed_visual())
        self.assertEqual([item["photos"] for item in objects if item["title"] == "Початок · вздутый нарост"],
                         [("photo-1",), ("photo-2",)])
        self.assertNotIn("Посторонняя инструкция", text)
        self.assertNotIn("?", text)

    def test_rejects_morphological_traits_without_an_insect(self):
        finding = {"organ": "ear", "pattern": "necrosis", "location": "tip", "pest": None,
                   "confidence": "high", "photos": ["photo-1"], "pest_traits": ["visible_segments"]}
        self.observed["visual"]["findings"] = [finding]
        with self.assertRaisesRegex(ValueError, "unseen_pest"):
            phenology.validate(self.observed["visual"], {"photo-1", "photo-2", "photo-3", "photo-4"})


if __name__ == "__main__":
    unittest.main()
