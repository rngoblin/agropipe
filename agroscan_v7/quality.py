"""Conservative, independently versioned gate for diagnostic reports."""

import hashlib
import json
import re
import unicodedata
from pathlib import Path

from .intake import ascertain, usable_photo
from .store import Conflict, canonical


VERSION = "agro.v7.quality-gate/v1"
NEUTRAL_UNCERTAINTY = "Неопределённость сохраняется."
CATALOG = Path(__file__).parent / "knowledge" / "diagnostic-rules-v1.json"
_TREATMENT = re.compile(
    r"(?i)\b(?:фунгицид\w*|инсектицид\w*|пестицид\w*|гербицид\w*|"
    r"протравител\w*|баковая смесь|действующ\w+ веществ\w*|"
    r"опрыска\w*|обработайте|примените|внесите|apply|spray|fungicide|insecticide|"
    r"glyphosate|глифосат\w*)\b|\d+(?:[.,]\d+)?\s*(?:л|мл|г|кг|l|ml|g|kg)\s*/\s*(?:га|ha|л|l)\b"
)


def load_catalog():
    from .provider import strict_json

    return strict_json(CATALOG.read_bytes())


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def approved_rules(book, crop):
    if book.get("schema") != "agro.v7.diagnostic-catalog/v1":
        raise ValueError("quality_catalog_schema")
    result = {}
    for code, rule in book["rules"].items():
        if rule["crop"] != crop or rule.get("status") != "reviewed":
            continue
        source = book["sources"].get(rule.get("source_id"), {})
        excerpt = source.get("excerpt")
        if (
            source.get("status") != "verified"
            or not source.get("title")
            or not source.get("revision")
            or not isinstance(excerpt, str)
            or not excerpt.strip()
            or hashlib.sha256(excerpt.encode()).hexdigest() != source.get("snapshot_sha256")
            or not rule.get("locator")
            or not rule.get("required_signs")
            or not rule.get("alternatives")
            or _TREATMENT.search(rule["label"])
        ):
            continue
        signs = set(rule["required_signs"]) | set(rule["excluding_signs"])
        if any(sign not in book["signs"] or _TREATMENT.search(book["signs"][sign]) for sign in signs):
            continue
        result[code] = rule
    return result


def _result(book, normalized, obs, reason, status, code, **extra):
    return {
        "schema": VERSION,
        "catalog_sha256": digest(book),
        "input_sha256": digest([normalized, obs, reason]),
        "status": status,
        "reason": code,
        **extra,
    }


def compare_rules(rules, signs_by_observation):
    """Compare reviewed rules to photo-backed sign codes, with no model ranking."""
    present = set(signs_by_observation.values())
    return {
        rule_id: {
            "supporting_signs": sorted(present.intersection(rule["required_signs"])),
            "excluding_signs": sorted(present.intersection(rule["excluding_signs"])),
            "missing_signs": sorted(set(rule["required_signs"]) - present),
            "supporting_refs": sorted(
                ref for ref, sign in signs_by_observation.items() if sign in rule["required_signs"]
            ),
            "excluding_refs": sorted(
                ref for ref, sign in signs_by_observation.items() if sign in rule["excluding_signs"]
            ),
        }
        for rule_id, rule in sorted(rules.items())
    }


def evaluate(normalized, obs, reason, *, catalog=None):
    """Only vetted phrases and rule IDs can reach the outbound projection."""
    book = load_catalog() if catalog is None else catalog

    free = [
        obs["crop"], obs["uncertainty"], reason["uncertainty"],
        *obs["missing_evidence"], *reason["missing_information"],
        *(item["text"] for item in obs["observations"]),
        *(item["label"] for item in reason["hypotheses"]),
    ]
    from . import phenology

    visual = phenology.select(normalized, obs)
    crop = normalized["crop"]
    if crop == "UNKNOWN" and visual is not None:
        crop = visual["crop"]
    suitable = {image["id"] for image in normalized["images"] if usable_photo(image)}
    observed_crop = obs["crop"]
    rules = approved_rules(book, crop) if crop != "UNKNOWN" and crop == observed_crop else {}
    vocabulary = {label: code for code, label in book["signs"].items()}
    by_id = {}
    for item in obs["observations"]:
        code = vocabulary.get(item["text"])
        photos = set(item["source_refs"])
        if code is not None and photos and photos <= suitable:
            by_id[item["id"]] = (code, photos)
    comparisons = compare_rules(rules, {key: value[0] for key, value in by_id.items()})

    def outcome(status, code, **extra):
        return _result(book, normalized, obs, reason, status, code,
                       rule_evidence=comparisons, **extra)

    if any(_TREATMENT.search(unicodedata.normalize("NFKC", value)) for value in free):
        return outcome("HOLD", "unverified_treatment_text")
    context = dict(normalized["context"])
    symptoms = normalized["client_text"]
    if visual:
        if visual["stage"] and visual["crop"] == crop and context["growth_stage"] == "UNKNOWN":
            context["growth_stage"] = visual["stage"]["code"]
        if not symptoms.strip() and any(f["pattern"] != "insect" and f["confidence"] == "high" for f in visual["findings"]):
            symptoms = "photo_bound_findings"
    issues = ascertain({"crop": crop, "context": context, "text": symptoms, "photos": suitable})

    def clarify(reason, fields):
        extra = {}
        if normalized.get("visual_first"):
            extra["clarification_crop"] = crop if crop != "UNKNOWN" else normalized["crop"]
            if visual:
                extra["requested_view"] = next(iter(visual["missing_views"]), None)
                if (fields == ["crop"] and observed_crop == "winter_wheat"
                        and normalized["crop"] == "UNKNOWN"
                        and len({s["photo"] for s in visual["crop_signs"]}) >= 2
                        and len({s["marker"] for s in visual["crop_signs"]}) >= 2
                        and {s["crop"] for s in visual["crop_signs"]} == {"winter_wheat"}):
                    extra["clarification_crop"] = "winter_wheat"
            if not fields:
                fields = ["photos"]
        return outcome("CLARIFY", reason, requested_fields=fields, **extra)

    if (crop != observed_crop and "UNKNOWN" not in (crop, observed_crop)
            and any(suitable.intersection(item["source_refs"]) for item in obs["observations"])):
        return outcome("HOLD", "crop_conflict")
    if crop != observed_crop or crop == "UNKNOWN":
        fields = ["crop"] if suitable else ["crop", "photos"]
        return clarify("insufficient_evidence", fields)
    if visual and visual["crop"] != crop:
        return clarify("insufficient_crop_evidence", ["photos"])
    if visual and phenology.conflicts_with_reported_stage(normalized, visual):
        return outcome("CLARIFY", "photo_stage_conflict", requested_fields=["photos"],
                       clarification_crop=crop, requested_view="whole_plant")
    if issues or obs["missing_evidence"] or reason["missing_information"] or (visual and visual["missing_views"]):
        if visual and (obs["missing_evidence"] or reason["missing_information"] or visual["missing_views"]):
            issues = list(dict.fromkeys([*issues, "photos"]))
        return clarify("insufficient_evidence", issues)
    if not rules:
        return outcome("HOLD", "no_reviewed_rules")
    if not reason["hypotheses"]:
        return outcome("HOLD", "no_supported_hypothesis")
    if obs["uncertainty"] != NEUTRAL_UNCERTAINTY or reason["uncertainty"] != NEUTRAL_UNCERTAINTY:
        return outcome("HOLD", "unverified_free_text")
    for item in obs["observations"]:
        code = vocabulary.get(item["text"])
        photos = set(item["source_refs"]) - {"client_text"}
        if code is None or not photos or "client_text" in item["source_refs"]:
            return outcome("HOLD", "unverified_observation")
        if not photos <= suitable:
            return clarify("unsupported_photo_reference", ["photos"])
        if item["id"] not in by_id:
            return outcome("HOLD", "unverified_observation")
    candidates = []
    for h in reason["hypotheses"]:
        rule = rules.get(h["label"])
        if rule is None:
            return outcome("HOLD", "unverified_hypothesis")
        match = comparisons[h["label"]]
        if h["contradicting_refs"] or match["excluding_signs"]:
            return outcome("HOLD", "contradictory_evidence")
        relevant = set(h["supporting_refs"]).intersection(match["supporting_refs"])
        supports = [by_id[ident] for ident in relevant]
        individually_cited = {next(iter(photos)) for _, photos in supports if len(photos) == 1}
        if (
            match["missing_signs"]
            or not set(rule["required_signs"]) <= {code for code, _ in supports}
            or len(individually_cited) < 2
        ):
            return clarify("insufficient_hypothesis_support", ["photos"])
        candidates.append((h, rule))
    if len(candidates) != 1:
        return outcome("HOLD", "unresolved_alternatives")
    hypothesis, rule = candidates[0]
    alternatives = list(rule["alternatives"])
    if any(
        alternative == hypothesis["label"] or alternative not in comparisons
        or not comparisons[alternative]["excluding_signs"]
        for alternative in alternatives
    ):
        return outcome("HOLD", "unresolved_alternatives")
    caveat = "Предварительная гипотеза по представленным материалам. Диагноз не подтверждён."
    safe_observations = {**obs, "uncertainty": caveat}
    confirmed_refs = sorted(set(hypothesis["supporting_refs"]).intersection(
        comparisons[hypothesis["label"]]["supporting_refs"]
    ))
    safe_reason = {
        **reason,
        "hypotheses": [{**hypothesis, "label": rule["label"], "confidence": "medium",
                        "supporting_refs": confirmed_refs}],
        "uncertainty": caveat,
    }
    source = book["sources"][rule["source_id"]]
    return outcome(
        "PASS", "reviewed_evidence",
        conclusion={
            "kind": "SUPPORTED_PRELIMINARY_HYPOTHESIS",
            "rule_id": hypothesis["label"],
            "supporting_refs": confirmed_refs,
        },
        source={
            "id": rule["source_id"],
            "locator": rule["locator"],
            "title": source["title"],
            "revision": source["revision"],
            "snapshot_sha256": source["snapshot_sha256"],
        },
        rejected_alternatives=alternatives,
        projection={"observations": safe_observations, "assessment": safe_reason},
    )


def require_report(db, report_id):
    row = db.execute(
        "SELECT r.evidence_digest,o.result FROM reports r "
        "JOIN jobs j ON j.case_id=r.case_id AND j.stage='VALIDATING' "
        "JOIN attempts a ON a.job_id=j.id JOIN outcomes o ON o.attempt_id=a.id "
        "WHERE r.id=? AND o.status='SUCCEEDED' ORDER BY j.cycle DESC,a.number DESC LIMIT 1",
        (report_id,),
    ).fetchone()
    if not row:
        raise Conflict("quality_gate_required")
    evidence = json.loads(row["result"])
    gate = evidence.get("quality_gate", {})
    if (
        row["evidence_digest"] != digest(evidence)
        or gate.get("schema") != VERSION
        or gate.get("status") != "PASS"
        or gate.get("catalog_sha256") != digest(load_catalog())
    ):
        raise Conflict("quality_gate_required")
    return evidence
