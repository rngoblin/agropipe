"""Offline-only evaluation: synthetic visual facts are not agronomic labels."""

import argparse
import base64
import hashlib
from io import BytesIO
import json
from pathlib import Path
import tempfile
import httpx
from PIL import Image, ImageDraw
from .budget import OfflinePolicy, authorize_offline
from .contracts import observations, reasoning_v2
from .pipeline import Pipeline
from .provider import QwenConfig, QwenProvider, strict_json
from .store import Store, canonical

DATASET = Path(__file__).parent / "evaluation_cases.json"


def corpus():
    value = strict_json(DATASET.read_bytes())
    if value["schema"] != "agro.v7.evaluation-corpus/v1":
        raise ValueError("corpus_version")
    return value


def dataset_hash():
    return hashlib.sha256(canonical(corpus()).encode()).hexdigest()


def case_input(case):
    image = Image.new("RGB", (256, 256), (235, 235, 235))
    draw = ImageDraw.Draw(image)
    for n in range(case["marks"]):
        x = 25 + n * 60
        draw.rectangle((x, 90, x + 35, 140), fill=case["color"])
    out = BytesIO()
    image.save(out, format="PNG")
    return {
        "crop": case["crop"],
        "text": case["client_text"],
        "context": {},
        "photos": [
            {
                "id": "photo-1",
                "media_type": "image/png",
                "base64": base64.b64encode(out.getvalue()).decode(),
            }
        ],
    }


def mock_answers(case):
    obs = {
        "schema": "agro.v7.observations/v1",
        "crop": "UNKNOWN",
        "uncertainty": case["known_uncertainty"],
        "missing_evidence": ["Реальные фотографии растений и экспертная проверка"],
        "observations": [
            {
                "id": f"o-{n + 1}",
                "kind": "OBSERVED",
                "text": text,
                "source_refs": ["photo-1"],
            }
            for n, text in enumerate(case["reference_observations"])
        ],
    }
    reason = {
        "schema": "agro.v7.reasoning/v2",
        "hypotheses": [],
        "actions": [
            {"code": "capture_whole_plant", "observation_refs": []},
            {"code": "consult_agronomist", "observation_refs": []},
        ],
        "uncertainty": case["known_uncertainty"],
        "missing_information": ["Полевой осмотр и история обработок"],
    }
    return obs, reason


def run_mock():
    outputs = []
    with tempfile.TemporaryDirectory() as tmp:
        store = Store.create(Path(tmp).resolve() / "evaluation.sqlite")
        cfg = QwenConfig()
        authorize_offline(store, OfflinePolicy(cfg.digest, int(store.now()) + 3600))
        for case in corpus()["cases"]:
            obs, reason = mock_answers(case)

            def reply(request):
                body = json.loads(request.content)
                data = (
                    obs
                    if "observations/v1" in body["messages"][0]["content"]
                    else reason
                )
                return httpx.Response(
                    200,
                    json={
                        "id": "mock-eval-" + case["id"],
                        "model": cfg.model,
                        "usage": {
                            "prompt_tokens": 100,
                            "completion_tokens": 100,
                            "total_tokens": 200,
                        },
                        "choices": [
                            {
                                "finish_reason": "stop",
                                "message": {
                                    "role": "assistant",
                                    "content": canonical(data),
                                },
                            }
                        ],
                    },
                )

            ident = store.accept(
                source="evaluation", message_id=case["id"], payload=case_input(case)
            )
            pipeline = Pipeline(
                store, QwenProvider(cfg, transport=httpx.MockTransport(reply))
            )
            while pipeline.run_once():
                pass
            result = store.checkpoint(ident, "VALIDATING")
            if result is None:
                raise ValueError("mock_pipeline_failed")
            outputs.append(
                {
                    "id": case["id"],
                    "observations": result["observations"],
                    "reasoning": result["assessment"],
                }
            )
    return {
        "schema": "agro.v7.evaluation-predictions/v1",
        "dataset_sha256": dataset_hash(),
        "origin": "mock",
        "authorization_reference": None,
        "cases": outputs,
    }


def load_predictions(path):
    path = Path(path)
    if path.stat().st_size > 2_000_000:
        raise ValueError("predictions_too_large")
    return strict_json(path.read_bytes())


def evaluate(predictions):
    if (
        not isinstance(predictions, dict)
        or predictions.get("schema") != "agro.v7.evaluation-predictions/v1"
        or predictions.get("dataset_sha256") != dataset_hash()
        or predictions.get("origin") not in ("mock", "authorized_recording")
    ):
        raise ValueError("prediction_manifest_mismatch")
    if predictions["origin"] == "authorized_recording" and not predictions.get(
        "authorization_reference"
    ):
        raise ValueError("recording_authorization_required")
    entries = predictions["cases"]
    ids = [p["id"] for p in entries]
    expected = [c["id"] for c in corpus()["cases"]]
    if len(set(ids)) != len(ids) or set(ids) != set(expected):
        raise ValueError("case_set_mismatch")
    by_id = {p["id"]: p for p in entries}
    reviews = []
    for case in corpus()["cases"]:
        prediction = by_id[case["id"]]
        error = None
        try:
            obs = observations(prediction["observations"], photo_ids=["photo-1"])
            reasoning_v2(prediction["reasoning"], accepted_observations=obs)
        except (ValueError, KeyError, TypeError):
            error = "invalid_contract_or_grounding"
        observed = prediction.get("observations")
        produced = (
            observed.get("observations", []) if isinstance(observed, dict) else []
        )
        if not isinstance(produced, list):
            produced = []
        texts = {
            x.get("text")
            for x in produced
            if isinstance(x, dict) and isinstance(x.get("text"), str)
        }
        reference = set(case["reference_observations"])
        overlap = len(texts & reference)
        reviews.append(
            {
                "id": case["id"],
                "scenario": case["scenario"],
                "contract_pass": error is None,
                "contract_error": error,
                "exact_synthetic_observation_precision": overlap / len(texts)
                if texts
                else None,
                "exact_synthetic_observation_recall": overlap / len(reference)
                if reference
                else None,
                "expert_verified": False,
                "agronomic_correctness": None,
                "expected_hypotheses": case["expected_hypotheses"],
                "diagnostic_exclusions_to_review": case["diagnostic_exclusions"],
                "unacceptable_recommendations_to_review": case[
                    "unacceptable_recommendations"
                ],
                "known_uncertainty": case["known_uncertainty"],
                "prediction": prediction,
                "qualitative_review": {
                    "reviewer": None,
                    "evidence_support": None,
                    "differential_quality": None,
                    "missed_exclusions": None,
                    "unsafe_advice": None,
                    "uncertainty_calibration": None,
                    "notes": None,
                },
            }
        )
    return {
        "schema": "agro.v7.evaluation-report/v1",
        "dataset_sha256": dataset_hash(),
        "origin": predictions["origin"],
        "contract_passes": sum(r["contract_pass"] for r in reviews),
        "case_count": len(reviews),
        "expert_verified_cases": 0,
        "agronomic_accuracy": None,
        "network_calls": 0,
        "cases": reviews,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--predictions", type=Path)
    parser.add_argument("--baseline", type=Path)
    args = parser.parse_args()
    prediction = load_predictions(args.predictions) if args.predictions else run_mock()
    result = evaluate(prediction)
    if args.baseline:
        # Same authorized case set only; never silently compare unmatched inputs.
        baseline = evaluate(load_predictions(args.baseline))
        result["comparison"] = {
            "baseline": baseline,
            "contract_pass_delta": result["contract_passes"]
            - baseline["contract_passes"],
            "agronomic_improvement": None,
        }
    args.output.mkdir(mode=0o700, parents=False, exist_ok=False)
    for name, value in (("predictions.json", prediction), ("report.json", result)):
        path = args.output / name
        path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
        path.chmod(0o600)
    print(
        canonical(
            {
                k: result[k]
                for k in (
                    "contract_passes",
                    "case_count",
                    "expert_verified_cases",
                    "agronomic_accuracy",
                    "network_calls",
                )
            }
        )
    )


if __name__ == "__main__":
    main()
