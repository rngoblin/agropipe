"""Hermetic regressions for the P1.2B-R5 observation-reference contract."""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import pytest
from pydantic import StrictStr, TypeAdapter

from artifact_contracts import (
    OBSERVATION_REFS,
    ArtifactContractError,
    validate_extraction,
)
from extraction.CHECK_EXTRACTION import _check_observation_references, check
from llm_execution.openai_provider import structured_output_schema


ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"
ARCHIVED_R5_OUTPUT = (
    FIXTURES / "eval/regressions/r5_ext_conflicting_dates_raw_output.json"
)
ARCHIVED_R5_SHA256 = "0d3ba0cf8dd60ec57db9aa98da6eb4227ab95fe4471fae37553b202bd4d1913c"
pytestmark = pytest.mark.fast


def _payload() -> dict:
    return json.loads((FIXTURES / "extraction_kukuruza_zerno.json").read_text())


def _with_tension(payload: dict, a: str, b: str) -> dict:
    payload["raw_tensions"] = [{
        "a": a,
        "b": b,
        "fact": "два наблюдения относятся к разным участкам растения",
        "note": "связь по материалу не установлена",
    }]
    return payload


def _semantic_check(tmp_path: Path, payload: dict) -> list[str]:
    case_dir = tmp_path / "case"
    photos = case_dir / "photos"
    photos.mkdir(parents=True)
    for frame in payload["frames"]:
        (photos / Path(frame["file"]).name).touch()
    target = case_dir / "extraction.json"
    target.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return check(str(target))


def test_valid_observation_references_pass_structure_and_semantics(tmp_path):
    payload = _with_tension(_payload(), "obs_01", "obs_02")

    assert validate_extraction(payload) == payload
    assert _semantic_check(tmp_path, payload) == []


def test_descriptive_tension_reference_fails_structural_contract():
    payload = _with_tension(_payload(), "поврежденный лист", "obs_02")

    with pytest.raises(ArtifactContractError, match=r"raw_tensions\.0\.a"):
        validate_extraction(payload)


def test_descriptive_frame_reference_fails_structural_contract():
    payload = _payload()
    payload["frames"][0]["contains"] = ["поврежденный лист"]

    with pytest.raises(ArtifactContractError, match=r"frames\.0\.contains\.0"):
        validate_extraction(payload)


def test_unknown_valid_shaped_reference_passes_structure_but_fails_semantics(tmp_path):
    payload = _with_tension(_payload(), "obs_01", "obs_03")

    assert validate_extraction(payload) == payload
    assert "raw_tensions ссылается на несуществующее obs_03" in _semantic_check(
        tmp_path, payload
    )


def test_self_tension_fails_semantics(tmp_path):
    payload = _with_tension(_payload(), "obs_01", "obs_01")

    assert validate_extraction(payload) == payload
    assert any("само с собой" in problem for problem in _semantic_check(tmp_path, payload))


def test_duplicate_observation_ids_fail_semantics(tmp_path):
    payload = _payload()
    payload["observations"].append(copy.deepcopy(payload["observations"][0]))

    assert validate_extraction(payload) == payload
    assert any(
        "повторяются идентификаторы observations" in problem
        for problem in _semantic_check(tmp_path, payload)
    )


def test_observation_order_does_not_change_id_reference_meaning(tmp_path):
    payload = _with_tension(_payload(), "obs_01", "obs_02")
    payload["observations"].reverse()

    assert validate_extraction(payload) == payload
    assert _semantic_check(tmp_path, payload) == []


def test_provider_schema_uses_one_closed_observation_reference_vocabulary():
    schema = structured_output_schema("extraction")
    ref = {"$ref": "#/$defs/ObservationRef"}

    assert schema["$defs"]["ObservationRef"]["enum"] == list(OBSERVATION_REFS)
    assert schema["$defs"]["Observation"]["properties"]["id"] == ref
    assert schema["$defs"]["Frame"]["properties"]["contains"]["items"] == ref
    assert schema["$defs"]["RawTension"]["properties"]["a"] == ref
    assert schema["$defs"]["RawTension"]["properties"]["b"] == ref
    assert "поврежденный лист" not in schema["$defs"]["ObservationRef"]["enum"]
    assert "obs_03" in schema["$defs"]["ObservationRef"]["enum"]


def test_exact_r5_failure_keeps_legacy_error_and_is_now_structural_invalid():
    before = ARCHIVED_R5_OUTPUT.read_bytes()
    assert hashlib.sha256(before).hexdigest() == ARCHIVED_R5_SHA256
    payload = json.loads(before)

    # R5's old contract declared both fields as StrictStr. The archived values
    # therefore passed its structural layer; only the membership check failed.
    legacy_reference = TypeAdapter(StrictStr)
    assert legacy_reference.validate_python(payload["raw_tensions"][0]["a"])
    assert legacy_reference.validate_python(payload["raw_tensions"][0]["b"])

    assert _check_observation_references(payload) == [
        "raw_tensions ссылается на несуществующее "
        "крылатые объекты в верхней части полога",
        "raw_tensions ссылается на несуществующее "
        "неровные следы выедания листьев",
    ]
    with pytest.raises(ArtifactContractError, match=r"raw_tensions\.0\.(a|b)"):
        validate_extraction(payload, "immutable R5 provider output")

    assert ARCHIVED_R5_OUTPUT.read_bytes() == before
