import unittest
from copy import deepcopy

from agroscan_v7 import phenology, quality, texts
from agroscan_v7.contracts import InvalidEvidence, observations
from test_intelligent_diagnostics import catalog_fixture, control_input, control_outputs


def visual_observation():
    obs, reason = control_outputs()
    obs["schema"] = "agro.v7.observations/v2"
    obs["visual"] = {
        "crop_signs": [
            {"crop": "sunflower", "marker": "broad_heart_leaf", "photo": "photo-1"},
            {"crop": "sunflower", "marker": "opposite_seedling_leaves", "photo": "photo-2"},
        ],
        "stage": {"crop": "sunflower", "marker": "expanded_leaves", "leaf_count": 4,
                  "code": "14", "photos": ["photo-1", "photo-2"], "confidence": "high"},
        "findings": [
            {"organ": "leaf", "pattern": "spot", "location": "edge", "pest": None,
             "photos": ["photo-1"], "confidence": "high"},
            {"organ": "leaf", "pattern": "insect", "location": "underside", "pest": "unidentified",
             "photos": ["photo-2"], "confidence": "medium"},
        ],
        "extent": {"photo": "photo-1", "affected": 2, "visible": 6, "unit": "leaf"},
        "missing_views": [],
    }
    return obs, reason


def pilot_sunflower_observation():
    # Redacted evidence shape from cycle zero. No pilot images or client data are included.
    obs, reason = visual_observation()
    visual = obs["visual"]
    visual.update(
        crop_signs=[
            {"crop": "sunflower", "marker": "sunflower_head", "photo": "photo-1"},
            {"crop": "sunflower", "marker": "sunflower_head", "photo": "photo-2"},
            {"crop": "sunflower", "marker": "broad_heart_leaf", "photo": "photo-2"},
        ],
        stage={"crop": "sunflower", "marker": "ray_flowers_open", "leaf_count": None, "code": "61",
               "photos": ["photo-1", "photo-2"], "confidence": "medium"},
        findings=[{"organ": "head", "pattern": "insect", "location": "surface", "pest": "caterpillar_like",
                   "photos": [photo], "confidence": "high"} for photo in ("photo-1", "photo-2")],
        extent=None, missing_views=["whole_plant", "field_view"],
    )
    obs["observations"] = [
        {"id": "obs-1", "kind": "OBSERVED", "text": "На корзинке видна личинка.", "source_refs": ["photo-1"]},
        {"id": "obs-2", "kind": "OBSERVED", "text": "На диске видна личинка с полосами.", "source_refs": ["photo-2"]},
    ]
    obs["missing_evidence"] = ["Не видна остальная часть растения."]
    reason["hypotheses"] = [{"id": "hyp-1", "label": "Питание личинок на корзинке", "kind": "HYPOTHESIS",
                            "supporting_refs": ["obs-1", "obs-2"], "contradicting_refs": [], "confidence": "low"}]
    reason["actions"][0]["observation_refs"] = ["obs-1"]
    reason["missing_information"] = ["Нужно проверить свежие следы питания."]
    return obs, reason


class PhenologyTests(unittest.TestCase):
    def test_sunflower_is_inferred_and_only_field_distribution_is_requested(self):
        data = {**control_input(), "crop": "UNKNOWN", "client_text": "", "visual_first": True}
        data["context"].update(growth_stage="UNKNOWN", field_distribution="UNKNOWN")
        observed, reason = visual_observation()
        observed = observations(observed, photo_ids=["photo-1", "photo-2"], has_client_text=False)
        accepted = phenology.select(data, observed)
        self.assertEqual((accepted["crop"], accepted["stage"]["code"]), ("sunflower", "14"))
        self.assertEqual(accepted["extent"]["affected"], 2)
        self.assertEqual(accepted["findings"][1]["pest"], "unidentified")
        verdict = quality.evaluate(data, observed, reason, catalog=catalog_fixture())
        self.assertEqual((verdict["status"], verdict["requested_fields"]), ("CLARIFY", ["field_distribution"]))
        data["context"]["field_distribution"] = "очагами"
        self.assertEqual(quality.evaluate(data, observed, reason)["reason"], "no_reviewed_rules")
        reason["missing_information"] = ["Примените 4 л/га."]
        self.assertEqual(quality.evaluate(data, observed, reason)["reason"], "unverified_treatment_text")

    def test_reported_and_visible_leaf_counts_must_agree(self):
        data = {**control_input(), "visual_first": True}
        data["context"]["growth_stage"] = "6 листьев"
        obs, reason = visual_observation()
        verdict = quality.evaluate(data, obs, reason, catalog=catalog_fixture())
        self.assertEqual((verdict["status"], verdict["reason"], verdict["requested_view"]),
                         ("CLARIFY", "photo_stage_conflict", "whole_plant"))

    def test_incomplete_or_conflicting_visual_markers_cannot_confirm_crop_or_bbch(self):
        data = {**control_input(), "crop": "UNKNOWN", "visual_first": True}
        observed, _ = visual_observation()
        for signs in (observed["visual"]["crop_signs"][:1],
                      [observed["visual"]["crop_signs"][0],
                       {"crop": "corn", "marker": "tassel", "photo": "photo-2"}]):
            with self.subTest(signs=signs):
                copy = deepcopy(observed)
                copy["visual"]["crop_signs"] = signs
                accepted = phenology.select(data, copy)
                self.assertEqual(accepted["crop"], "UNKNOWN")
                self.assertIsNone(accepted["stage"])

    def test_wheat_season_requires_client_confirmation_and_corn_has_its_own_scale(self):
        data = {**control_input(), "crop": "UNKNOWN", "visual_first": True}
        obs, reason = visual_observation()
        for crop, signs, marker, code in (
            ("winter_wheat", ("wheat_spike", "wheat_ligule_auricles"), "whole_spike_emerged", "59"),
            ("corn", ("broad_sheathed_leaf", "tassel"), "tassel_mid_emerged", "55"),
        ):
            obs["crop"] = crop
            obs["visual"]["crop_signs"] = [
                {"crop": crop, "marker": sign, "photo": f"photo-{index}"}
                for index, sign in enumerate(signs, 1)
            ]
            obs["visual"]["stage"].update(crop=crop, marker=marker, code=code, leaf_count=None)
            observations(obs, photo_ids=["photo-1", "photo-2"])
            if crop == "winter_wheat":
                gate = quality.evaluate(data, obs, reason)
                self.assertEqual(gate["requested_fields"], ["crop"])
                self.assertEqual(texts.question(gate["requested_fields"], crop=gate["clarification_crop"]),
                                 texts.WHEAT_TYPE_QUESTION)
            selected = phenology.select({**data, "crop": crop}, obs)
            self.assertEqual((selected["crop"], selected["stage"]["code"]), (crop, code))

    def test_view_enumeration_is_strict_and_pinpoints_the_invalid_item(self):
        obs, _ = visual_observation()
        obs["visual"]["missing_views"] = ["whole_plant", "unlisted_view", "root_detail"]
        with self.assertRaises(InvalidEvidence) as rejected:
            observations(obs, photo_ids=["photo-1", "photo-2"])
        self.assertEqual(str(rejected.exception), "invalid_visual_code")
        self.assertEqual(rejected.exception.field, "$.visual.missing_views[1]")
        obs["visual"]["missing_views"] = ["whole_plant", "root_detail"]
        observations(obs, photo_ids=["photo-1", "photo-2"])

    def test_out_of_scope_photo_and_invalid_measurements_are_refused(self):
        obs, _ = visual_observation()
        for delta in ({"photos": ["photo-1", "private"]}, {"code": "19"}, {"leaf_count": True}):
            with self.subTest(delta=delta):
                copy = deepcopy(obs)
                copy["visual"]["stage"].update(delta)
                with self.assertRaises(InvalidEvidence):
                    observations(copy, photo_ids=["photo-1", "photo-2"])
        obs["visual"]["extent"]["visible"] = 1
        with self.assertRaises(InvalidEvidence):
            observations(obs, photo_ids=["photo-1", "photo-2"])

    def test_flowering_context_needs_two_matching_usable_head_photos_and_does_not_confirm_bbch(self):
        normalized = {**control_input(), "crop": "UNKNOWN", "visual_first": True, "client_text": ""}
        obs, reason = pilot_sunflower_observation()
        observed = observations(obs, photo_ids=["photo-1", "photo-2"])
        selected = phenology.select(normalized, observed)
        self.assertIsNone(selected["stage"])
        self.assertEqual(phenology.sunflower_reproductive_context(selected, observed), "flowering")
        self.assertNotEqual(quality.evaluate(normalized, observed, reason)["status"], "PASS")

        observed["visual"]["stage"]["photos"] = ["photo-1"]
        selected = phenology.select(normalized, observed)
        self.assertEqual(phenology.sunflower_reproductive_context(selected, observed), "head_visible")
        observed["visual"]["crop_signs"].pop()
        self.assertIsNone(phenology.sunflower_reproductive_context(phenology.select(normalized, observed), observed))
