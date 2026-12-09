"""Map accepted V7 evidence to the shared V3.1 assessment primitives."""

from types import SimpleNamespace

from . import agronomic_context, morphology, phenology, v31_standard

FEATURE_TEXT = {
    "green": ("лист", "зелёная листовая поверхность"),
    "shoots": ("растение_целиком", "видны боковые побеги"),
    "architecture": ("растение_целиком", "развёрнутые листья главного побега"),
    "cover": ("рядок_массив", "сомкнутый покров"),
    "roots": ("корень", "видимые корни и ветвление"),
    "adhesion": ("корень", "налипшая почва на корнях"),
    "reproductive_structure": ("растение_целиком", "виден репродуктивный орган"),
}
PHASES = {
    "winter_wheat": {"0": "emergence", "1": "emergence", "2": "tillering", "3": "stem_extension",
                     "4": "booting", "5": "heading", "6": "flowering", "7": "grain_fill", "8": "ripening", "9": "senescence"},
    "corn": {"0": "emergence", "1": "vegetative", "3": "stem_extension", "5": "tasseling",
             "6": "silking", "7": "grain_fill", "8": "ripening", "9": "senescence"},
    "sunflower": {"0": "emergence", "1": "vegetative", "3": "stem_extension", "5": "bud",
                  "6": "flowering", "7": "seed_fill", "8": "ripening", "9": "senescence"},
}
LOCUS = {"leaf": "лист", "root": "корень", "stem": "стебель", "growing_point": "стебель",
         "spike": "колос", "ear": "початок", "head": "корзинка", "head_back": "корзинка",
         "husk": "початок", "grain": "зерно", "achene": "зерно", "tassel": "соцветие"}
TIER = {"lower": "нижний", "middle": "средний", "upper": "молодой верхний"}


def profile(crop):
    return {entry["id"]: SimpleNamespace(**entry) for entry in morphology.reference()["profiles"][crop]}


def _phase(crop, visual, context, reference):
    if stage := visual["stage"]:
        code = stage["code"]
        return {"value": PHASES[crop].get(code[0], "unknown"), "label": "BBCH " + code,
                "kind": "INFERRED", "source": "accepted_visual_stage"}
    reported = context.get("growth_stage", "")
    code = phenology.reported_stage({"context": {"growth_stage": reported}}, crop)
    if code is not None:
        return {"value": PHASES[crop].get(code[0], "unknown"), "label": "BBCH " + code,
                "kind": "OWNER_REPORTED", "source": "client_report"}
    extraction = {"identification": {"phase": {"value": reported, "source": "text"}}}
    result = v31_standard.stage_of(extraction, crop, reference)
    # A reported phase can select a branch, but the report never echoes user prose.
    return {**result, "label": "Со слов клиента"} if result["value"] != "unknown" else result


def assess(normalized, accepted, visual):
    if not visual or visual["crop"] not in PHASES:
        return None
    crop = visual["crop"]
    if normalized["crop"] not in ("UNKNOWN", crop):
        return None
    reference = profile(crop)
    frames = {image["id"]: {"file": image["id"], "slot": image["id"], "usable": True, "contains": []}
              for image in normalized["images"]}
    observations = []
    features = {}

    def add(locus, label, appearance, refs, tag, *, location="", source="photo"):
        ident = f"v7-{len(observations) + 1}"
        observations.append({"id": ident, "what": label, "appearance": appearance,
                             "source": source, "locus": locus, "frames": list(refs), "location": location})
        features[ident] = [tag] if tag else []
        for ref in refs:
            frames[ref]["contains"].append(ident)

    allowed = morphology.reference()["crops"][crop]
    for item in visual.get("morphology", ()):
        code = item["feature"]
        if code in allowed:
            if code in FEATURE_TEXT:
                locus, label = FEATURE_TEXT[code]
                add(locus, label, "", item["photos"], code)
            else:
                locus = "корень" if allowed[code]["dimension"] == "roots" else "растение_целиком"
                add(locus, morphology.reference()["features"][code], "", item["photos"], None)
    for item in visual["findings"]:
        if item["organ"] not in LOCUS or item["pattern"] in ("insect", "webbing", "frass_like"):
            continue
        label = phenology.PATTERNS[item["pattern"]]
        trait = item.get("appearance")
        location = " ".join(filter(None, (TIER.get(item.get("leaf_tier")), phenology.LOCATIONS[item["location"]])))
        appearance = phenology.APPEARANCES.get(trait, label)
        add(LOCUS[item["organ"]], label, f"{location} {appearance}".strip(), item["photos"],
            "root_concern" if item["organ"] == "root" else "concern", location=location)
    field = agronomic_context.structured(normalized["context"])
    for key in ("soil_texture", "water_regime"):
        if key in field:
            add("иное", field[key]["value"] + (" почва" if key == "soil_texture" else ""), "", (), None, source="text")
    if not observations:
        return None
    context = {key: {"source": "text", "value": fact["value"]} for key, fact in field.items()}
    extraction = {"identification": {"crop": {"source": "text" if normalized["crop"] == crop else "photo"}},
                  "observations": observations, "frames": list(frames.values()), "field_context": context,
                  "timing": {"date_survey": field.get("survey_date", {}).get("value")}}
    stage = _phase(crop, visual, normalized["context"], reference)
    return v31_standard.assess_accepted(
        extraction, {}, case_id="v7", crop=crop, profile=reference, stage=stage,
        tags_for=lambda item: features[item["id"]],
    )
