"""One customer projection for a cleared MAX result and for its PDF."""

from . import phenology, quality, texts
from .texts import ACTION_TEXT


def _visual_rows(visual, crop, photo_labels=None, *, observation=None):
    def photo_numbers(refs):
        if photo_labels is not None:
            return ", ".join(photo_labels[ref] for ref in refs)
        return ", ".join(ref.removeprefix("photo-") for ref in refs)

    wording = texts.VISUAL_TEXT
    inputs, signs = [], []
    if stage := visual["stage"]:
        catalog = phenology.reference()["crops"][crop]
        description = (wording["leaves"].format(count=stage["leaf_count"]) if stage["leaf_count"] is not None
                       else catalog["stages"][stage["code"]][1].lower())
        inputs.append(wording["stage"].format(description=description, code=stage["code"],
                                              photos=photo_numbers(stage["photos"])))
    elif observation is not None:
        reproductive = phenology.reproductive_context(visual, observation)
        if reproductive == "flowering":
            inputs.append(texts.SUNFLOWER_FLOWERING)
        elif reproductive in texts.REPRODUCTIVE_OBSERVATIONS:
            inputs.append(texts.REPRODUCTIVE_OBSERVATIONS[reproductive])
    findings = {}
    for item in sorted(visual["findings"], key=lambda f: (f["pattern"] != "insect", f["confidence"] != "high")):
        group = (item["organ"], item["pattern"], item["pest"], item["location"])
        findings.setdefault(group, set()).update(item["photos"])
    for (organ, pattern, pest, location), refs in findings.items():
        label = phenology.PESTS[pest] if pest else phenology.PATTERNS[pattern]
        location = phenology.LOCATIONS[location]
        signs.append(wording["finding"].format(organ=phenology.ORGANS[organ].capitalize(),
                     pattern=label, location=f" {location}" if location else "", photos=photo_numbers(sorted(refs))))
    if extent := visual["extent"]:
        signs.append(wording["extent"].format(affected=extent["affected"], visible=extent["visible"],
                     unit={"leaf": "листья", "plant": "растения"}[extent["unit"]],
                     photos=photo_numbers([extent["photo"]])))
    return tuple(inputs), tuple(signs)


def visual_actions(visual):
    if not visual:
        return ()
    organs = {item["organ"] for item in visual["findings"] if item["pattern"] == "insect"}
    if not organs:
        return ()
    traces = {item["organ"] for item in visual["findings"] if item["pattern"] in phenology.TRACE_PATTERNS}
    actions = [texts.pest_feeding_question(organ, organ in traces) for organ in sorted(organs)]
    return tuple(dict.fromkeys([*actions, texts.PEST_QUESTIONS["spread"]]))


def preliminary(normalized, result, *, financial=False, can_resume=True):
    """Client-safe fallback. Only bounded visual evidence, with no causal claims."""
    lines = [texts.TEXT["preliminary_title"]]
    inputs, signs = (), ()
    known_crop, actions = False, ()
    if normalized and result:
        visual = result.get("photo_assessment")
        if visual and visual == phenology.select(normalized, result["observations"]):
            crop = visual["crop"]
            if crop != "UNKNOWN":
                known_crop = True
                lines.append(texts.text("report_crop", crop=texts.CROPS[crop]))
            inputs, signs = _visual_rows(visual, crop, observation=result["observations"])
            actions = visual_actions(visual)
        if not signs:
            labels = set(quality.load_catalog()["signs"].values())
            signs = tuple(dict.fromkeys(item["text"] for item in result["observations"]["observations"]
                                       if item["text"] in labels))[:3]
    if not known_crop:
        lines.append(texts.TEXT["unknown"] + ".")
    lines.extend(inputs or (texts.TEXT["preliminary_stage_unknown"],))
    lines.extend(signs)
    from . import working_differential
    working = working_differential.view(normalized, result) if normalized and result else None
    if working:
        lines.extend(working_differential.message_lines(working))
        from . import agronomic_act
        act = agronomic_act.build(normalized, result)
        if act:
            lines.extend((act['verdict'], act['treatment_need'], act['decision']))
        if act and act['options']:
            lines.append('Действующие вещества при подтверждении соответствующей версии:')
            lines.extend(agronomic_act.ingredient_lines(act))
            if act['flowering']:
                lines.append('Цветение: применимость выбранного препарата для этой фазы и ограничения для опылителей проверить до обработки.')
    else:
        lines.append(texts.TEXT["preliminary_limit"])
    if financial:
        lines.append(texts.TEXT["preliminary_budget"])
    if not working:
        lines.extend(actions or (ACTION_TEXT["compare_affected_healthy"] if signs else texts.TEXT["hold"],))
    if can_resume:
        lines.append(texts.TEXT["preliminary_next"])
    return "\n".join(lines)


def restricted_sections(normalized, result, *, photo_labels=None):
    """Project photo-bound descriptions without using model hypotheses or free text."""
    from .intake import usable_photo

    suitable = {photo["id"] for photo in normalized["images"] if usable_photo(photo)}
    observation = result["observations"]
    visual = phenology.select(normalized, observation)
    declared = normalized["crop"]
    confirmed = visual["crop"] if visual else "UNKNOWN"
    if declared != "UNKNOWN" and confirmed not in (declared, "UNKNOWN"):
        raise ValueError("restricted_report_crop_conflict")
    crop = confirmed if confirmed != "UNKNOWN" else declared
    title = "visual_report_title"
    inputs = [texts.text("report_photos", photos=len(normalized["images"]))]
    if crop == "UNKNOWN":
        inputs.append(texts.TEXT["unknown"] + ".")
    elif confirmed != "UNKNOWN":
        inputs.append(texts.text("report_crop", crop=texts.CROPS[crop]))
    else:
        inputs.append(texts.text("report_declared_crop", crop=texts.CROPS[crop]))
    if normalized["client_text"]:
        inputs.append(texts.TEXT["report_submitted_description"])
    stages, findings = _visual_rows(visual, confirmed, photo_labels, observation=observation) if visual else ((), ())
    labels = set(quality.load_catalog()["signs"].values())
    observed = tuple(dict.fromkeys(item["text"] for item in observation["observations"]
                                  if item["kind"] == "OBSERVED" and item["text"] in labels
                                  and item["source_refs"] and set(item["source_refs"]) <= suitable))
    signs = (*findings, *observed[:3])
    if crop != "UNKNOWN" and signs:
        title = "preliminary_report_title"
    limitation = texts.TEXT["preliminary_limit"]
    actions = [ACTION_TEXT["compare_affected_healthy"] if signs else ACTION_TEXT["capture_whole_plant"]]
    if not stages and confirmed != "UNKNOWN":
        actions.append(texts.TEXT["report_request_stage_view"])
    sources = [texts.TEXT["report_source_photos"]]
    if stages:
        sources.append(texts.TEXT["report_source_bbch"])
    return title, (
        ("report_inputs", (*inputs, *(stages or (texts.TEXT["preliminary_stage_unknown"],)))),
        ("report_signs", signs or (texts.TEXT["report_findings_unknown"],)),
        ("report_confidence", (limitation, texts.TEXT["report_restricted_use"])),
        ("report_actions", tuple(actions)),
        ("report_sources", tuple(sources)),
    )


def sections(normalized, result, *, photo_labels=None):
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
        stage_lines, finding_lines = _visual_rows(visual, crop, photo_labels, observation=result["observations"])
    support = tuple(dict.fromkeys(observations_by_ref[ref] for ref in gate["conclusion"]["supporting_refs"]))
    source = gate["source"]
    return (
        ("report_inputs", (texts.text("report_crop", crop=texts.CROPS[crop]),
                           texts.text("report_photos", photos=len(normalized["images"])),
                           *(stage_lines or (texts.TEXT["preliminary_stage_unknown"],)))),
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
