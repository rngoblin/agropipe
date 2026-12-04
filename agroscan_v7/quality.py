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


def evaluate(normalized, obs, reason, *, catalog=None):
    """Only vetted phrases and rule IDs can reach the outbound projection."""
    book = load_catalog() if catalog is None else catalog

    def outcome(status, code, **extra):
        return _result(book, normalized, obs, reason, status, code, **extra)

    free = [
        obs["crop"], obs["uncertainty"], reason["uncertainty"],
        *obs["missing_evidence"], *reason["missing_information"],
        *(item["text"] for item in obs["observations"]),
        *(item["label"] for item in reason["hypotheses"]),
    ]
    if any(_TREATMENT.search(unicodedata.normalize("NFKC", value)) for value in free):
        return outcome("HOLD", "unverified_treatment_text")
    crop = normalized["crop"]
    suitable = {image["id"] for image in normalized["images"] if usable_photo(image)}
    issues = ascertain({
        **normalized, "text": normalized["client_text"],
        "photos": suitable,
    })
    observed_crop = obs["crop"]
    if observed_crop == "UNKNOWN" and "crop" not in issues:
        issues.insert(0, "crop")
    if crop != observed_crop and "UNKNOWN" not in (crop, observed_crop):
        if any(suitable.intersection(item["source_refs"]) for item in obs["observations"]):
            return outcome("HOLD", "crop_conflict")
        issues.insert(0, "crop")
    if issues or obs["missing_evidence"] or reason["missing_information"]:
        return outcome("CLARIFY", "insufficient_evidence", requested_fields=issues)
    rules = approved_rules(book, crop)
    if not rules:
        return outcome("HOLD", "no_reviewed_rules")
    if not reason["hypotheses"]:
        return outcome("HOLD", "no_supported_hypothesis")
    if obs["uncertainty"] != NEUTRAL_UNCERTAINTY or reason["uncertainty"] != NEUTRAL_UNCERTAINTY:
        return outcome("HOLD", "unverified_free_text")
    vocabulary = {label: code for code, label in book["signs"].items()}
    by_id = {}
    for item in obs["observations"]:
        code = vocabulary.get(item["text"])
        photos = set(item["source_refs"]) - {"client_text"}
        if code is None or not photos or "client_text" in item["source_refs"]:
            return outcome("HOLD", "unverified_observation")
        if not photos <= suitable:
            return outcome("CLARIFY", "unsupported_photo_reference", requested_fields=["photos"])
        by_id[item["id"]] = (code, photos)
    observed_codes = {code for code, _ in by_id.values()}
    candidates = []
    for h in reason["hypotheses"]:
        rule = rules.get(h["label"])
        if rule is None:
            return outcome("HOLD", "unverified_hypothesis")
        if h["contradicting_refs"] or observed_codes.intersection(rule["excluding_signs"]):
            return outcome("HOLD", "contradictory_evidence")
        supports = [by_id[ident] for ident in h["supporting_refs"]]
        individually_cited = {next(iter(photos)) for _, photos in supports if len(photos) == 1}
        if (
            not set(rule["required_signs"]) <= {code for code, _ in supports}
            or len(individually_cited) < 2
        ):
            return outcome("CLARIFY", "insufficient_hypothesis_support", requested_fields=["photos"])
        candidates.append((h, rule))
    if len(candidates) != 1:
        return outcome("HOLD", "unresolved_alternatives")
    hypothesis, rule = candidates[0]
    alternatives = list(rule["alternatives"])
    if any(
        alternative == hypothesis["label"] or alternative not in rules
        or not observed_codes.intersection(rules[alternative]["excluding_signs"])
        for alternative in alternatives
    ):
        return outcome("HOLD", "unresolved_alternatives")
    caveat = "Предварительная гипотеза по представленным материалам. Диагноз не подтверждён."
    safe_observations = {**obs, "uncertainty": caveat}
    safe_reason = {
        **reason,
        "hypotheses": [{**hypothesis, "label": rule["label"], "confidence": "medium"}],
        "uncertainty": caveat,
    }
    source = book["sources"][rule["source_id"]]
    return outcome(
        "PASS", "reviewed_evidence",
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
