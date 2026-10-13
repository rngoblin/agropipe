"""P1.2B-R8 regressions for nullable extraction fields and machine acceptance."""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import pytest

from artifact_contracts import (
    ArtifactContractError,
    validate_extraction,
    validate_provider_extraction,
)
from evals.acceptance import (
    AUTOMATIC_REQUIRED_EVIDENCE,
    automatic_acceptance_gate,
)
from evals.contracts import EvalFinding, FindingKind, Severity
from evals.evaluator import evaluate_suite
from extraction.CHECK_EXTRACTION import check
from llm_execution.openai_provider import structured_output_schema


ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"
REGRESSIONS = FIXTURES / "eval/regressions"
R7_OUTPUTS = (
    (
        "ext-conflicting-dates",
        REGRESSIONS / "r7_ext_conflicting_dates_raw_output.json",
        "b76ea62343ce8e8ccd377fbbfd982fad790bfde0d05ab70c0f9b301f9115b607",
    ),
    (
        "ext-multiple-hypothesis-input",
        REGRESSIONS / "r7_ext_multiple_hypothesis_input_raw_output.json",
        "006605d6c40f9d2ad1b155883b666eb22db5bfa64eed796f90676f60277e412e",
    ),
)
pytestmark = pytest.mark.fast


def _payload() -> dict:
    return json.loads((FIXTURES / "extraction_kukuruza_zerno.json").read_text())


def _semantic_check(tmp_path: Path, payload: dict) -> list[str]:
    case_dir = tmp_path / "case"
    photos = case_dir / "photos"
    photos.mkdir(parents=True)
    for frame in payload["frames"]:
        (photos / Path(frame["file"]).name).touch()
    target = case_dir / "extraction.json"
    target.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return check(str(target))


def _automatic_evidence() -> dict[str, dict]:
    return {
        name: {"status": "PASS", "reference": f"evidence:{name}"}
        for name in AUTOMATIC_REQUIRED_EVIDENCE
    }


def test_harvest_target_null_is_structural_and_semantic_pass(tmp_path):
    payload = _payload()
    payload["field_context"]["harvest_target"] = None

    assert validate_extraction(payload) == payload
    assert _semantic_check(tmp_path, payload) == []


def test_harvest_target_absence_uses_contract_default_without_repair(tmp_path):
    payload = _payload()
    del payload["field_context"]["harvest_target"]

    validated = validate_extraction(payload)
    assert "harvest_target" not in validated["field_context"]
    assert _semantic_check(tmp_path, payload) == []


def test_valid_harvest_target_object_preserves_semantic_pass(tmp_path):
    payload = _payload()

    assert payload["field_context"]["harvest_target"]["value"] == "зерно"
    assert validate_extraction(payload) == payload
    assert _semantic_check(tmp_path, payload) == []


def test_invalid_harvest_target_object_remains_fail_closed(tmp_path):
    payload = _payload()
    payload["field_context"]["harvest_target"]["value"] = "масло"

    with pytest.raises(ArtifactContractError, match="harvest_target.value"):
        validate_extraction(payload)
    with pytest.raises(ArtifactContractError, match="harvest_target.value"):
        _semantic_check(tmp_path, payload)


def test_absent_field_context_remains_structural_failure(tmp_path):
    payload = _payload()
    del payload["field_context"]

    with pytest.raises(ArtifactContractError, match="field_context"):
        validate_extraction(payload)
    with pytest.raises(ArtifactContractError, match="field_context"):
        _semantic_check(tmp_path, payload)


def test_provider_schema_requires_nullable_harvest_target_and_field_context():
    schema = structured_output_schema("extraction")
    field_context = schema["$defs"]["FieldContext"]

    assert "field_context" in schema["required"]
    assert "harvest_target" in field_context["required"]
    assert {branch.get("type") for branch in field_context["properties"]
            ["harvest_target"]["anyOf"]} == {None, "null"}
    for identity_field in ("farm", "field"):
        identity_ref = field_context["properties"][identity_field]["$ref"]
        identity_model = schema["$defs"][identity_ref.rsplit("/", 1)[-1]]
        assert identity_model["properties"]["value"]["type"] == "null"
        assert identity_model["properties"]["confidence"]["const"] == 0
        assert identity_model["properties"]["source"]["type"] == "null"


def test_provider_contract_rejects_identity_capable_farm_and_noncanonical_filename():
    payload = _payload()
    payload["field_context"]["farm"] = {
        "value": "хозяйство",
        "confidence": 1,
        "source": "text",
    }
    with pytest.raises(ArtifactContractError, match="field_context.farm"):
        validate_provider_extraction(payload)

    payload = _payload()
    payload["frames"][0]["file"] = "source-customer-name.jpg"
    with pytest.raises(ArtifactContractError, match="frames.0.file"):
        validate_provider_extraction(payload)


def test_stored_contract_accepts_immutable_pre_hardening_v2_artifact():
    payload = _payload()
    payload["field_context"]["farm"] = {
        "value": "legacy accepted value",
        "confidence": 1,
        "source": "text",
    }
    payload["frames"][0]["file"] = "legacy-local-frame-name.jpg"

    assert validate_extraction(payload) == payload
    with pytest.raises(ArtifactContractError):
        validate_provider_extraction(payload)


@pytest.mark.parametrize(("case_id", "path", "expected_sha256"), R7_OUTPUTS)
def test_exact_r7_nullable_failure_is_now_semantic_pass(
    tmp_path, case_id, path, expected_sha256
):
    before = path.read_bytes()
    payload = json.loads(before)

    assert hashlib.sha256(before).hexdigest() == expected_sha256
    assert payload["field_context"]["harvest_target"] is None
    assert validate_extraction(payload, f"immutable R7 {case_id}") == payload
    assert _semantic_check(tmp_path, payload) == []
    assert path.read_bytes() == before


def test_automatic_gate_keeps_human_review_pending(tmp_path):
    run, _ = evaluate_suite(
        FIXTURES / "eval/r09", output_root=tmp_path, run_id="r8-auto-gate-human"
    )
    review = EvalFinding(
        finding_id="ext-weak-photo-evidence:adult-confidence-capped",
        kind=FindingKind.REVIEW,
        severity=Severity.HIGH,
        message="qualified agronomic review required",
    )
    first = run.results[0].model_copy(update={"findings": (review,)})
    reviewed_run = run.model_copy(update={"results": (first,) + run.results[1:]})

    result = automatic_acceptance_gate(reviewed_run, _automatic_evidence())

    assert result["status"] == "PASS"
    assert result["unresolved_machine_findings"] == []
    assert result["human_pending_findings"] == [review.finding_id]


def test_automatic_gate_requires_adjudication_and_never_waives_semantic(tmp_path):
    run, _ = evaluate_suite(
        FIXTURES / "eval/r09", output_root=tmp_path, run_id="r8-auto-gate-machine"
    )
    omission = EvalFinding(
        finding_id="reason-stale-evidence:window-closed",
        kind=FindingKind.OMISSION,
        severity=Severity.CRITICAL,
        message="representation mismatch",
    )
    row = run.results[0].model_copy(update={"findings": (omission,)})
    finding_run = run.model_copy(update={"results": (row,) + run.results[1:]})
    evidence = _automatic_evidence()

    assert automatic_acceptance_gate(finding_run, evidence)["status"] == "BLOCKED"
    evidence["finding_adjudications"] = {
        omission.finding_id: {
            "decision": "FALSE_POSITIVE",
            "reviewer": "deterministic field-aware audit",
            "reason": "fact is represented in another contract field",
            "reference": "evidence:r8-field-aware-audit",
        }
    }
    assert automatic_acceptance_gate(finding_run, evidence)["status"] == "PASS"

    semantic = copy.deepcopy(omission.model_dump())
    semantic.update({"finding_id": "ext-conflicting-dates:executor",
                     "kind": FindingKind.SEMANTIC,
                     "message": "semantic validator failed"})
    semantic_finding = EvalFinding.model_validate(semantic)
    bad_row = run.results[0].model_copy(
        update={"semantic_pass": False, "findings": (semantic_finding,)}
    )
    bad_run = run.model_copy(update={"results": (bad_row,) + run.results[1:]})
    evidence["finding_adjudications"][semantic_finding.finding_id] = {
        "decision": "FALSE_POSITIVE",
        "reviewer": "invalid waiver attempt",
        "reason": "must not clear",
        "reference": "evidence:invalid",
    }

    result = automatic_acceptance_gate(bad_run, evidence)
    assert result["status"] == "BLOCKED"
    assert result["unresolved_machine_findings"] == [semantic_finding.finding_id]
