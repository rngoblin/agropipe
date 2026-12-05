"""One customer projection for a cleared MAX result and for its PDF."""

from . import phenology, quality, texts
from .texts import ACTION_TEXT


def _visual_rows(visual, crop):
    def photo_numbers(refs):
        return ", ".join(ref.removeprefix("photo-") for ref in refs)

    wording = texts.VISUAL_TEXT
    inputs, signs = [], []
    if stage := visual["stage"]:
        catalog = phenology.reference()["crops"][crop]
        description = (wording["leaves"].format(count=stage["leaf_count"]) if stage["leaf_count"] is not None
                       else catalog["stages"][stage["code"]][1].lower())
        inputs.append(wording["stage"].format(description=description, code=stage["code"],
                                              photos=photo_numbers(stage["photos"])))
    for item in visual["findings"][:2]:
        pattern = phenology.PESTS[item["pest"]] if item["pest"] else phenology.PATTERNS[item["pattern"]]
        location = phenology.LOCATIONS[item["location"]]
        signs.append(wording["finding"].format(organ=phenology.ORGANS[item["organ"]].capitalize(),
                     pattern=pattern, location=f" {location}" if location else "",
                     photos=photo_numbers(item["photos"])))
    if extent := visual["extent"]:
        signs.append(wording["extent"].format(affected=extent["affected"], visible=extent["visible"],
                     unit={"leaf": "листья", "plant": "растения"}[extent["unit"]],
                     photos=photo_numbers([extent["photo"]])))
    return tuple(inputs), tuple(signs)


def preliminary(normalized, result, *, financial=False):
    """Client-safe fallback. Only bounded visual evidence, with no causal claims."""
    lines = [texts.TEXT["preliminary_title"]]
    inputs, signs = (), ()
    known_crop = False
    if normalized and result:
        visual = result.get("photo_assessment")
        if visual and visual == phenology.select(normalized, result["observations"]):
            crop = visual["crop"]
            if crop != "UNKNOWN":
                known_crop = True
                lines.append(texts.text("report_crop", crop=texts.CROPS[crop]))
                inputs, signs = _visual_rows(visual, crop)
        if not signs:
            labels = set(quality.load_catalog()["signs"].values())
            signs = tuple(dict.fromkeys(item["text"] for item in result["observations"]["observations"]
                                       if item["text"] in labels))[:3]
    if not known_crop:
        lines.append(texts.TEXT["unknown"] + ".")
    lines.extend(inputs or (texts.TEXT["preliminary_stage_unknown"],))
    lines.extend(signs)
    lines.append(texts.TEXT["preliminary_limit"])
    if financial:
        lines.append(texts.TEXT["preliminary_budget"])
    lines.append(ACTION_TEXT["compare_affected_healthy"] if signs else texts.TEXT["hold"])
    lines.append(texts.TEXT["preliminary_next"])
    return "\n".join(lines)


def sections(normalized, result):
    gate = result["quality_gate"]
    catalog = quality.load_catalog()
    crop = phenology.effective_crop(normalized, result["observations"])
    rules = quality.approved_rules(catalog, crop)
    if (gate["status"] != "PASS" or gate["schema"] != quality.VERSION
            or gate["catalog_sha256"] != quality.digest(catalog)):
        raise ValueError("quality_gate_required")
    observation_labels = set(catalog["signs"].values())
    observations = result["observations"]["observations"]
    hypothesis, = result["assessment"]["hypotheses"]
    rule = rules[gate["conclusion"]["rule_id"]]
    alternatives = [rules[key]["label"] for key in gate["rejected_alternatives"]]
    if (hypothesis["label"] != rule["label"]
            or any(item["text"] not in observation_labels for item in observations)):
        raise ValueError("report_projection_mismatch")
    observations_by_ref = {item["id"]: item["text"] for item in observations}
    signs = tuple(dict.fromkeys(item["text"] for item in observations))
    stage_lines, finding_lines = (), ()
    if visual := result.get("photo_assessment"):
        if visual != phenology.select(normalized, result["observations"]) or visual["crop"] != crop:
            raise ValueError("visual_projection_mismatch")
        stage_lines, finding_lines = _visual_rows(visual, crop)
    support = tuple(dict.fromkeys(observations_by_ref[ref] for ref in gate["conclusion"]["supporting_refs"]))
    source = gate["source"]
    return (
        ("report_inputs", (texts.text("report_crop", crop=texts.CROPS[crop]),
                           texts.text("report_photos", photos=len(normalized["images"])), *stage_lines)),
        ("report_signs", signs + finding_lines),
        ("report_hypothesis", (rule["label"], texts.text("report_support", signs=", ".join(support)))),
        ("report_alternatives", tuple(texts.text("report_alternative", label=label) for label in alternatives)
         or (texts.TEXT["no_alternatives"],)),
        ("report_confidence", (texts.text("report_level", level=texts.CONFIDENCE[hypothesis["confidence"]],
                                          limit=texts.TEXT["remote_limit"]),
                               texts.text("report_source", **source))),
        ("report_actions", tuple(ACTION_TEXT[action["code"]] for action in result["assessment"]["actions"])),
    )


def message(normalized, result):
    return texts.TEXT["ready_pdf"] + "\n\n" + "\n\n".join(
        texts.TEXT[title] + "\n" + "\n".join("• " + item for item in items)
        for title, items in sections(normalized, result)
    )
