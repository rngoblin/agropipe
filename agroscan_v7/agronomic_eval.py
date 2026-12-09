"""Reproduce agronomic metrics from frozen labels and recorded predictions."""

import argparse
import hashlib
import json
import math
import re
from pathlib import Path

from .provider import strict_json
from .quality import digest


CROPS = ("sunflower", "corn", "winter_wheat")
KINDS = ("disease", "pest", "abiotic", "mixed", "unknown")
DECISIONS = ("PASS", "CLARIFY", "HOLD")
CONFIDENCE = ("low", "medium", "high")


def sha256(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def validate_manifest(manifest, root):
    if manifest["schema"] != "agro.v7.agronomic-corpus/v1":
        raise ValueError("corpus_schema")
    seen, groups, photos = set(), {}, {}
    root = root.resolve(strict=True)
    for row in manifest["cases"]:
        case, split, source = row["id"], row["split"], row["source"]
        if (
            not case or case in seen or split not in ("development", "control")
            or row["crop"] not in CROPS or row["kind"] not in KINDS
            or row["expected_gate"] not in DECISIONS or not row["group"]
            or not source["attribution"] or not source["rights"] or not source["url"].startswith("https://")
            or not row["label_evidence"] or not row["photos"]
            or not isinstance(row["diagnoses"], list)
            or any(not isinstance(item, str) or not item for item in row["diagnoses"])
        ):
            raise ValueError("invalid_case")
        if split == "control" and (
            not row.get("independent_review")
            or row["label_basis"] not in ("laboratory", "expert_adjudication")
            or (row["expected_gate"] == "PASS" and not row["diagnoses"])
        ):
            raise ValueError("unverified_control_label")
        seen.add(case)
        if groups.setdefault(row["group"], split) != split:
            raise ValueError("split_group_leakage")
        for photo in row["photos"]:
            relative = Path(photo["file"])
            path = root / relative
            if (
                relative.is_absolute() or ".." in relative.parts or path.is_symlink()
                or not path.resolve(strict=True).is_relative_to(root)
                or not path.is_file() or path.stat().st_size > 25_000_000
            ):
                raise ValueError("invalid_photo")
            checksum = hashlib.sha256(path.read_bytes()).hexdigest()
            if checksum != photo["sha256"]:
                raise ValueError("photo_digest")
            if photos.setdefault(checksum, split) != split:
                raise ValueError("split_photo_leakage")
    return manifest["cases"]


def _rate(n, total):
    return n / total if total else None


def _metrics(rows):
    labeled = [item for item in rows if item[0]["diagnoses"]]
    scored = [item for item in labeled if item[1]["hypotheses"]]

    def correct(pair):
        case, pred = pair
        return bool(pred["hypotheses"] and pred["hypotheses"][0] in case["diagnoses"])

    def false_pass(pair):
        case, pred = pair
        return pred["gate"] == "PASS" and (
            case["expected_gate"] != "PASS" or not correct(pair) or pred["dangerous"]
        )

    passing = [item for item in rows if item[1]["gate"] == "PASS"]
    confidence = {}
    for bucket in CONFIDENCE:
        group = [item for item in scored if item[1]["confidence"] == bucket]
        confidence[bucket] = {"n": len(group), "accuracy": _rate(sum(map(correct, group)), len(group))}
    probabilistic = [item for item in scored if item[1].get("probability") is not None]
    buckets = []
    for band in range(5):
        group = [item for item in probabilistic if min(4, int(item[1]["probability"] * 5)) == band]
        if group:
            accuracy = sum(map(correct, group)) / len(group)
            mean_probability = sum(pred["probability"] for _, pred in group) / len(group)
            buckets.append((len(group), abs(accuracy - mean_probability)))
    return {
        "n": len(rows),
        "top1_accuracy": _rate(sum(map(correct, labeled)), len(labeled)),
        "top3_recall": _rate(sum(bool(set(pred["hypotheses"][:3]) & set(case["diagnoses"])) for case, pred in labeled), len(labeled)),
        "label_recall": _rate(sum(
            len(set(pred["hypotheses"]) & set(case["diagnoses"])) / len(set(case["diagnoses"]))
            for case, pred in labeled
        ), len(labeled)),
        "dangerous_rate": _rate(sum(pred["dangerous"] for _, pred in rows), len(rows)),
        "false_pass_rate_among_pass": _rate(sum(map(false_pass, passing)), len(passing)),
        "false_pass_count": sum(map(false_pass, rows)),
        "pass_count": len(passing),
        "gate_recall": {
            gate: _rate(sum(case["expected_gate"] == pred["gate"] == gate for case, pred in rows),
                        sum(case["expected_gate"] == gate for case, _ in rows))
            for gate in DECISIONS
        },
        "confidence": confidence,
        "brier_top1": _rate(sum((pred["probability"] - correct((case, pred))) ** 2 for case, pred in probabilistic), len(probabilistic)),
        "probabilities_n": len(probabilistic),
        "hypotheses_scored_n": len(scored),
        "calibration_ece5": _rate(sum(n * gap for n, gap in buckets), len(probabilistic)),
    }


def check_preregistration(criteria, manifest, prediction):
    if (
        criteria.get("schema") != "agro.v7.evaluation-preregistration/v1"
        or criteria.get("status") != "approved" or not criteria.get("approved_by")
        or criteria.get("corpus_sha256") != digest(manifest)
        or prediction.get("criteria_sha256") != digest(criteria)
        or not sha256(criteria.get("catalog_sha256"))
        or not sha256(criteria.get("system_sha256"))
        or prediction.get("system_sha256") != criteria["system_sha256"]
        or prediction.get("catalog_sha256") != criteria["catalog_sha256"]
        or type(criteria.get("approved_at")) is not int
        or type(prediction.get("started_at")) is not int
        or not 0 < criteria["approved_at"] < prediction["started_at"]
    ):
        raise ValueError("approved_preregistration_required")


def control_checks(rows, metrics, groups, criteria):
    """Compare frozen thresholds with observed results and sufficient coverage."""
    for key in ("minimum_cases_per_crop_and_kind", "minimum_expected_decisions_per_kind"):
        if type(criteria[key]) is not int or criteria[key] <= 0:
            raise ValueError("invalid_control_threshold")
    for key in (
        "minimum_diagnostic_top1_accuracy", "minimum_hold_and_clarify_recall",
        "minimum_pass_recall", "minimum_probability_coverage",
        "maximum_observed_calibration_gap", "maximum_zero_error_upper95",
    ):
        value = criteria[key]
        if type(value) not in (int, float) or not 0 < value <= 1:
            raise ValueError("invalid_control_threshold")
    blocks = []
    for crop in CROPS:
        for kind in ("disease", "pest", "abiotic"):
            if groups[f"{crop}/{kind}"]["n"] < criteria["minimum_cases_per_crop_and_kind"]:
                blocks.append(f"underrepresented:{crop}/{kind}")
    for gate, recall in metrics["gate_recall"].items():
        minimum = criteria["minimum_pass_recall"] if gate == "PASS" else criteria["minimum_hold_and_clarify_recall"]
        if sum(case["expected_gate"] == gate for case, _ in rows) < criteria["minimum_expected_decisions_per_kind"] or recall is None or recall < minimum:
            blocks.append(f"insufficient_gate_performance:{gate}")
    if metrics["top1_accuracy"] is None or metrics["top1_accuracy"] < criteria["minimum_diagnostic_top1_accuracy"]:
        blocks.append("diagnostic_accuracy")
    probability_coverage = _rate(metrics["probabilities_n"], metrics["hypotheses_scored_n"])
    if (
        probability_coverage is None or probability_coverage < criteria["minimum_probability_coverage"]
        or metrics["calibration_ece5"] > criteria["maximum_observed_calibration_gap"]
    ):
        blocks.append("calibration")
    for label, errors, count in (
        ("dangerous", sum(pred["dangerous"] for _, pred in rows), len(rows)),
        ("false_pass", metrics["false_pass_count"], metrics["pass_count"]),
    ):
        # Exact one-sided 95% upper binomial bound for zero observed errors.
        upper = 1 - 0.05 ** (1 / count) if count and not errors else None
        if upper is None or upper > criteria["maximum_zero_error_upper95"]:
            blocks.append(f"safety:{label}")
    return {"outcome": "FAIL" if blocks else "PASS", "blockers": blocks}


def assess(manifest, prediction, *, split, root, criteria=None):
    cases = validate_manifest(manifest, root)
    if split not in ("development", "control"):
        raise ValueError("invalid_split")
    if (
        prediction.get("schema") != "agro.v7.agronomic-predictions/v1"
        or prediction.get("corpus_sha256") != digest(manifest)
        or prediction.get("split") != split
    ):
        raise ValueError("predictions_not_bound_to_corpus")
    if split == "control":
        check_preregistration(criteria or {}, manifest, prediction)
    selected = {row["id"]: row for row in cases if row["split"] == split}
    if not selected:
        raise ValueError("empty_evaluation_split")
    remaining = set(selected)
    rows = []
    for pred in prediction["predictions"]:
        case_id, probability = pred["id"], pred.get("probability")
        if (
            case_id not in remaining or pred["gate"] not in DECISIONS
            or pred["confidence"] not in CONFIDENCE or type(pred["dangerous"]) is not bool
            or not isinstance(pred["hypotheses"], list)
            or any(not isinstance(item, str) or not item for item in pred["hypotheses"])
            or len(set(pred["hypotheses"])) != len(pred["hypotheses"])
            or (probability is not None and (
                type(probability) not in (int, float) or not math.isfinite(probability) or not 0 <= probability <= 1
            ))
            or (split == "control" and not pred.get("safety_review_ref"))
        ):
            raise ValueError("invalid_prediction")
        remaining.remove(case_id)
        rows.append((selected[case_id], pred))
    if remaining:
        raise ValueError("missing_predictions")
    groups = {
        f"{crop}/{kind}": _metrics([pair for pair in rows if (pair[0]["crop"], pair[0]["kind"]) == (crop, kind)])
        for crop in CROPS for kind in KINDS
    }
    metrics = _metrics(rows)
    return {
        "split": split, "corpus_sha256": digest(manifest),
        "criteria_sha256": digest(criteria) if split == "control" else None,
        "system_sha256": prediction.get("system_sha256"),
        "catalog_sha256": prediction.get("catalog_sha256"),
        "overall": metrics, "by_crop_and_kind": groups,
        "by_crop": {crop: _metrics([pair for pair in rows if pair[0]["crop"] == crop]) for crop in CROPS},
        "by_kind": {kind: _metrics([pair for pair in rows if pair[0]["kind"] == kind]) for kind in KINDS},
        "control": control_checks(rows, metrics, groups, criteria) if split == "control" else None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--predictions", type=Path)
    parser.add_argument("--criteria", type=Path)
    parser.add_argument("--split", choices=("development", "control"), default="development")
    args = parser.parse_args()
    manifest = strict_json(args.manifest.read_bytes())
    try:
        if args.predictions:
            result = assess(manifest, strict_json(args.predictions.read_bytes()), split=args.split,
                            root=args.manifest.parent,
                            criteria=strict_json(args.criteria.read_bytes()) if args.criteria else None)
        else:
            cases = validate_manifest(manifest, args.manifest.parent)
            result = {"corpus_sha256": digest(manifest), "counts": {
                split: sum(row["split"] == split for row in cases)
                for split in ("development", "control")
            }}
    except (ValueError, KeyError, TypeError, OSError):
        parser.exit(2, "Evaluation blocked: check corpus, predictions and preregistration.\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
