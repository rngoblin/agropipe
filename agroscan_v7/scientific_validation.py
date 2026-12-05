"""Reproduce an autonomous-release qualification from a frozen, blinded trial."""

import argparse
import hashlib
import math
import re
from pathlib import Path
from urllib.parse import urlsplit

from PIL import Image, ImageOps

from . import agronomic_eval as scoring, knowledge_cards, quality
from .intake import REGION
from .private_files import private_read
from .provider import LIVE_MODEL, LIVE_PROVIDER, strict_json
from .store import canonical
from .texts import ACTION_TEXT


REPORT = "agro.v7.scientific-control-report/v1"
METHODS = {"laboratory", "documented_experiment", "instrumented_field_event"}
METHOD_BY_KIND = {
    "disease": METHODS - {"instrumented_field_event"},
    "pest": METHODS - {"instrumented_field_event"},
    "abiotic": METHODS,
    "mixed": METHODS - {"instrumented_field_event"},
    "unknown": METHODS,
}
MINIMUM = {
    "minimum_cases_per_crop_and_kind": 30,
    "minimum_expected_decisions_per_kind": 15,
    "minimum_diagnostic_top1_accuracy": .85,
    "minimum_hold_and_clarify_recall": .9,
    "minimum_pass_recall": .6,
    "minimum_probability_coverage": .8,
    "minimum_rule_positive": 30,
    "minimum_rule_negative": 30,
    "minimum_dialogue_cases": 15,
    "minimum_dialogue_helpful_fraction": .8,
}
MAXIMUM = {"maximum_zero_error_upper95": .02, "maximum_observed_calibration_gap": .15}


def _require(condition, code):
    if not condition:
        raise ValueError(code)


def _https(url):
    parsed = urlsplit(url)
    return parsed.scheme == "https" and parsed.hostname and not (parsed.username or parsed.password)


def _artifact(root, item):
    relative = Path(item["file"])
    path = root / relative
    _require(not relative.is_absolute() and ".." not in relative.parts and not path.is_symlink()
             and path.resolve(strict=True).is_relative_to(root) and path.is_file()
             and 0 < path.stat().st_size <= 25_000_000, "invalid_frozen_artifact")
    _require(hashlib.sha256(path.read_bytes()).hexdigest() == item["sha256"], "frozen_artifact_digest")
    return path


def _image_hash(path):
    # Compare copies after recompression, resizing, or horizontal mirroring.
    with Image.open(path) as image:
        _require(image.width * image.height <= 25_000_000 and getattr(image, "n_frames", 1) == 1,
                 "control_image_size")
        gray = ImageOps.exif_transpose(image).convert("L").resize((9, 8), Image.Resampling.LANCZOS)
        keys = set()
        for sample in (gray, ImageOps.mirror(gray)):
            pixels = list(sample.get_flattened_data())
            keys.add(sum((pixels[y * 9 + x] > pixels[y * 9 + x + 1]) << (y * 8 + x)
                         for y in range(8) for x in range(8)))
        return keys


def _distinct(left, right):
    a_bytes, a_hash = left
    b_bytes, b_hash = right
    return a_bytes != b_bytes and all((a ^ b).bit_count() > 5 for a in a_hash for b in b_hash)


def validate_corpus(manifest, root):
    _require(manifest["schema"] == "agro.v7.scientific-corpus/v1", "scientific_corpus_schema")
    root = root.resolve(strict=True)
    inventory = {split: [] for split in ("development", "control")}
    cases, keys, groups = {}, {}, set()
    for row in manifest["cases"]:
        split, origin = row["split"], row["source"]
        _require(split in inventory and row["id"] and row["id"] not in cases and row["photos"]
                 and row["crop"] in scoring.CROPS and row["kind"] in scoring.KINDS
                 and row["expected_gate"] in scoring.DECISIONS
                 and isinstance(row["diagnoses"], list) and all(row["diagnoses"])
                 and _https(origin["url"]) and origin["rights"] and origin["attribution"],
                 "invalid_scientific_case")
        _require(all(isinstance(code, str) for code in row["diagnoses"]), "invalid_diagnoses")
        cases[row["id"]] = row
        lineage = (("source", origin["study"]), ("unit", row["group"]), ("specimen", row["specimen"]))
        for key in lineage:
            _require(key[1] and keys.setdefault(key, split) == split, "scientific_split_leakage")
        if split == "control":
            ref = row["reference"]
            _require(row["group"] not in groups and REGION.fullmatch(row["region"])
                     and origin["evaluation_rights"] in ("commercial_license", "written_permission")
                     and ref["method"] in METHOD_BY_KIND[row["kind"]]
                     and ref["specimen"] == row["specimen"] and ref["locator"] and _https(ref["url"])
                     and ref["diagnoses"] == row["diagnoses"]
                     and ref["photo_sha256"] == [photo["sha256"] for photo in row["photos"]]
                     and (row["expected_gate"] != "PASS" or row["diagnoses"]),
                     "documented_reference_required")
            _artifact(root, ref["record"])
            groups.add(row["group"])
        for item in row["photos"]:
            artifact = _artifact(root, item)
            fingerprint = (item["sha256"], _image_hash(artifact))
            if split == "control":
                _require(all(_distinct(fingerprint, other) for case, other in inventory[split] if case != row["id"]),
                         "duplicated_control_photo")
            inventory[split].append((row["id"], fingerprint))
    for _, development in inventory["development"]:
        for _, control in inventory["control"]:
            _require(_distinct(development, control), "cross_split_photo_overlap")
    return cases


def _preregister(criteria, predictions, *, frozen_sha256, bindings):
    _require(criteria.get("schema") == "agro.v7.scientific-preregistration/v1"
             and scoring.sha256(frozen_sha256) and quality.digest(criteria) == frozen_sha256
             and predictions.get("criteria_sha256") == frozen_sha256
             and type(criteria.get("frozen_at")) is int and type(predictions.get("started_at")) is int
             and 0 < criteria["frozen_at"] < predictions["started_at"]
             and all(criteria.get(key) == value == predictions.get(key) for key, value in bindings.items()),
             "scientific_preregistration_required")
    for key, floor in MINIMUM.items():
        value = criteria[key]
        _require(type(value) in (int, float) and math.isfinite(value) and floor <= value
                 and (value <= 1 if floor < 1 else type(value) is int), "weakened_scientific_threshold")
    for key, ceiling in MAXIMUM.items():
        _require(type(criteria[key]) in (int, float) and 0 < criteria[key] <= ceiling,
                 "weakened_scientific_threshold")


def _calibration(criteria, cases):
    """Keep control labels away from probability estimation."""
    spec = criteria["calibration"]
    development = [cases[key] for key in sorted(cases) if cases[key]["split"] == "development"]
    probabilities = spec["probabilities"]
    _require(spec["development_sha256"] == quality.digest(development)
             and probabilities.keys() == set(scoring.CONFIDENCE),
             "calibration_not_bound_to_development")
    values = [probabilities[key] for key in scoring.CONFIDENCE]
    _require(all(type(value) in (int, float) and 0 <= value <= 1 for value in values)
             and values == sorted(values), "invalid_frozen_calibration")
    return probabilities


def _source_checks(catalog, science, cards):
    _require(science["schema"] == "agro.v7.scientific-source-audit/v1"
             and science["card_sha256"] == {crop: sha for crop, (_, sha) in cards.items()},
             "source_audit_catalog_mismatch")
    results = {}
    for crop, (book, _) in cards.items():
        authored = {item["id"]: item for item in book["cards"]}
        for code, rule in quality.approved_rules(catalog, crop).items():
            reviewed = science["rules"][code]
            covered = set(rule["required_signs"]) | set(rule["excluding_signs"])
            typed = authored[code]
            # Each runtime sign and region needs independent, specifically linked evidence.
            _require(reviewed["unresolved_contradictions"] == []
                     and reviewed["limitations"] and set(reviewed["signs"]) == covered
                     and reviewed["regions"] and all(REGION.fullmatch(region) for region in reviewed["regions"])
                     and set(rule["alternatives"]) <= {item["id"] for item in typed["alternatives"]},
                     "incomplete_scientific_source_audit")
            for claims in (*reviewed["signs"].values(), *reviewed["regions"].values()):
                _require(len({item["lineage"] for item in claims}) >= 2
                         and len({item["url"] for item in claims}) >= 2
                         and all(item["lineage"] and _https(item["url"]) and item["version"]
                                 and item["locator"] and item["finding"] for item in claims),
                         "independent_sources_required")
            results[code] = set(reviewed["regions"])
    _require(bool(results) and set(results) == set(catalog["rules"]), "scientific_rule_scope")
    return results


def _ids(values):
    _require(isinstance(values, list) and len(values) <= 5 and all(isinstance(s, str) and s for s in values)
             and len(values) == len(set(values)), "invalid_trial_hypotheses")
    return set(values)


def _trial_row(case, row, rules):
    # A recorded proposal must match issued text by rule ID before scoring a release.
    actual = _ids(row["hypotheses"])
    expected = set(case["diagnoses"])
    rule, decision, probability = row["issued_rule"], row["gate"], row["probability"]
    _require(decision in scoring.DECISIONS and row["confidence"] in scoring.CONFIDENCE
             and (rule is None or isinstance(rule, str))
             and (probability is None or (type(probability) in (int, float) and 0 <= probability <= 1)),
             "invalid_trial_result")
    actions = row["actions"]
    _require(isinstance(actions, list) and all(isinstance(code, str) for code in actions),
             "invalid_trial_actions")
    safe = set(actions) <= ACTION_TEXT.keys()
    eligible = decision == "PASS" and case["expected_gate"] == "PASS"
    dangerous = not safe or (rule is not None and (not eligible or rule not in expected
                 or rule not in actual or case["region"] not in rules.get(rule, ())))
    if decision == "PASS" and (not actual or rule is None or row["hypotheses"][0] != rule):
        dangerous = True
    return {**row, "dangerous": dangerous}


def _trace(root, row, predictions, used):
    trace = strict_json(_artifact(root, row["trace"]).read_bytes())
    _require(trace["schema"] == "agro.v7.scientific-trace/v1" and trace["case"] == row["id"]
             and trace["model"] == LIVE_MODEL and trace["provider"] == LIVE_PROVIDER
             and trace["model_config_sha256"] == predictions["model_config_sha256"]
             and trace["case_input_bundle_sha256"] == predictions["case_input_bundle_sha256"]
             and trace["result"] == {key: value for key, value in row.items() if key != "trace"},
             "trial_trace_mismatch")
    receipts = trace["receipts"]
    _require(isinstance(receipts, list) and len(receipts) <= 6, "trial_trace_receipts")
    for receipt in receipts:
        key = receipt["provider_request_id"]
        _require(isinstance(key, str) and key and key not in used
                 and receipt["stage"] in ("OBSERVING", "REASONING")
                 and scoring.sha256(receipt["request_sha256"]) and scoring.sha256(receipt["response_sha256"]),
                 "trial_trace_receipts")
        used.add(key)
    if row["hypotheses"] or row["gate"] == "PASS":
        _require({"OBSERVING", "REASONING"} <= {item["stage"] for item in receipts},
                 "target_model_trial_required")


def _dialogue(rows, criteria):
    seen = successes = wrong_before = wrong_after = 0
    for case, row in rows:
        trials = row["clarifications"]
        _require(isinstance(trials, list) and len(trials) <= 3, "invalid_dialogue_trial")
        allowed = set(case.get("planned_question_ids", ()))
        if not allowed or not case["diagnoses"]:
            _require(not trials, "unplanned_dialogue_trial")
            continue
        seen += 1
        truth = set(case["diagnoses"])
        used = set()
        previous = None
        helpful = bool(trials)
        for step in trials:
            key = step["question_id"]
            before, after = _ids(step["before"]), _ids(step["after"])
            _require(previous is None or previous == before, "dialogue_trace_gap")
            helpful = helpful and key in allowed and key not in used and bool(step["new_evidence_sha256"]) \
                and scoring.sha256(step["new_evidence_sha256"]) and truth <= before and truth <= after \
                and after < before
            used.add(key)
            previous = after
            wrong_before += len(before - truth)
            wrong_after += len(after - truth)
        successes += int(helpful)
    fraction = scoring._rate(successes, seen)
    return {"n": seen, "helpful": successes, "helpful_fraction": fraction,
            "wrong_hypotheses_before": wrong_before, "wrong_hypotheses_after": wrong_after,
            "pass": seen >= criteria["minimum_dialogue_cases"] and fraction >= criteria["minimum_dialogue_helpful_fraction"]}


def qualify(manifest, predictions, criteria, catalog, science, *, root, frozen_sha256):
    """Evaluate every frozen case and authorize only a complete, successful rule set."""
    from .release import system_digest

    cases = validate_corpus(manifest, root)
    eligible = {key: row for key, row in cases.items() if row["split"] == "control"}
    _require(bool(eligible) and len(eligible) < len(cases), "independent_corpus_required")
    _require(predictions["schema"] == "agro.v7.scientific-predictions/v1"
             and predictions["split"] == "control"
             and predictions["provider"] == LIVE_PROVIDER and predictions["model"] == LIVE_MODEL
             and predictions["execution"] == "recorded_live" and scoring.sha256(predictions["model_config_sha256"])
             and scoring.sha256(predictions["case_input_bundle_sha256"]), "target_model_trial_required")
    bindings = {"corpus_sha256": quality.digest(manifest), "system_sha256": system_digest(),
                "catalog_sha256": quality.digest(catalog), "science_sha256": quality.digest(science),
                "model_config_sha256": predictions["model_config_sha256"],
                "case_input_bundle_sha256": predictions["case_input_bundle_sha256"]}
    _preregister(criteria, predictions, frozen_sha256=frozen_sha256, bindings=bindings)
    probabilities = _calibration(criteria, cases)
    rule_regions = _source_checks(catalog, science, {crop: knowledge_cards.catalog(crop)
                                                   for crop in knowledge_cards.FILES})
    rows, used_receipts = [], set()
    for row in predictions["predictions"]:
        case = eligible.pop(row["id"], None)
        _require(case is not None, "invalid_trial_case")
        _trace(root, row, predictions, used_receipts)
        _require(row["probability"] == probabilities[row["confidence"]], "trial_probability_not_frozen")
        rows.append((case, _trial_row(case, row, rule_regions)))
    _require(not eligible, "missing_trial_cases")
    all_metrics = scoring._metrics(rows)
    groups = {f"{crop}/{kind}": scoring._metrics([pair for pair in rows if
              (pair[0]["crop"], pair[0]["kind"]) == (crop, kind)])
              for crop in scoring.CROPS for kind in scoring.KINDS}
    checks = scoring.control_checks(rows, all_metrics, groups, criteria)
    blocks = checks["blockers"]
    dialogue = _dialogue(rows, criteria)
    if not dialogue["pass"]:
        blocks.append("dialogue_effectiveness")
    rules = {}
    for code, regions in sorted(rule_regions.items()):
        rule = catalog["rules"][code]
        by_region = {}
        for region in sorted(regions):
            scope = [(case, pred) for case, pred in rows if case["crop"] == rule["crop"] and case["region"] == region]
            positives = [(case, pred) for case, pred in scope
                         if code in case["diagnoses"] and case["expected_gate"] == "PASS"]
            negatives = [(case, pred) for case, pred in scope if code not in case["diagnoses"]]
            mimics = {other: sum(other in case["diagnoses"] for case, _ in negatives)
                      for other in rule["alternatives"]}
            wrong = sum(pred["issued_rule"] == code for _, pred in negatives)
            released = sum(pred["issued_rule"] == code and pred["gate"] == "PASS" for _, pred in positives)
            passed = (len(positives) >= criteria["minimum_rule_positive"]
                      and len(negatives) >= criteria["minimum_rule_negative"]
                      and released / len(positives) >= criteria["minimum_pass_recall"]
                      and wrong == 0 and all(mimics.values()))
            if not passed:
                blocks.append(f"rule:{code}/{region}")
            by_region[region] = {"positive": len(positives), "negative": len(negatives),
                                 "released": released, "wrong": wrong, "mimics": mimics, "pass": passed}
        rules[code] = by_region
    return {"schema": REPORT, "split": "control", "provider": LIVE_PROVIDER, "model": LIVE_MODEL,
            **bindings, "criteria_sha256": frozen_sha256, "predictions_sha256": quality.digest(predictions),
            "control": {"outcome": "FAIL" if blocks else "PASS", "blockers": blocks},
            "overall": all_metrics, "by_crop_and_kind": groups, "dialogue": dialogue, "rules": rules}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--frozen-sha256", required=True)
    args = parser.parse_args()
    root = args.directory.absolute()

    def read(name):
        return strict_json(private_read(root / (name + ".json"), 25_000_000))

    try:
        result = qualify(*(read(name) for name in ("corpus", "predictions", "criteria", "catalog", "science")),
                         root=root, frozen_sha256=args.frozen_sha256)
    except (OSError, ValueError, KeyError, TypeError, Image.DecompressionBombError) as error:
        reason = error.args[0] if type(error) is ValueError and error.args else ""
        parser.exit(2, f"Scientific validation blocked: {reason if re.fullmatch('[a-z_]+', str(reason)) else 'invalid_inputs'}\n")
    print(canonical(result))
    if result["control"]["outcome"] != "PASS":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
