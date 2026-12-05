"""One customer projection for a cleared MAX result and for its PDF."""

from . import quality, texts
from .texts import ACTION_TEXT


def sections(normalized, result):
    gate = result["quality_gate"]
    catalog = quality.load_catalog()
    crop = normalized["crop"]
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
    support = tuple(dict.fromkeys(observations_by_ref[ref] for ref in gate["conclusion"]["supporting_refs"]))
    source = gate["source"]
    return (
        ("report_inputs", (texts.text("report_crop", crop=texts.CROPS[crop]),
                           texts.text("report_photos", photos=len(normalized["images"])))),
        ("report_signs", signs),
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
