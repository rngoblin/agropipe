"""Hermetic regressions for the P1.2B-R4 remediation mechanisms."""
from __future__ import annotations

import copy
import hashlib
import json
import shutil
from pathlib import Path

import pytest
from pydantic import ValidationError

from artifact_contracts import ReasoningV2
from build_case import active_protection_rows, protection_note_for_report
from evals.contracts import FactOperator
from evals.evaluator import _matches
from evals.replay import ArchivedProviderResponseReplay
from llm_execution import LLMExecutor, build_request
from llm_execution.contracts import ExecutionDisposition, StageName
from llm_execution.normalization import (
    NormalizationError,
    _assert_order_only,
    normalize_stage_output,
)
from llm_execution.providers import ProviderResponse, ProviderStatus
from llm_execution.storage import canonical_json_bytes


ROOT = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.fast


def _reasoning() -> dict:
    return json.loads((ROOT / "fixtures/r09/reasoning_nut_limited.json").read_text())


def _nut_reasoning_case(tmp_path: Path) -> Path:
    case_dir = tmp_path / "sanitized_reasoning_nut"
    case_dir.mkdir()
    sources = {
        ROOT / "fixtures/extraction_nut_saratov.json": case_dir / "extraction.json",
        ROOT / "fixtures/r09/score_nut_saratov.json": case_dir / "score.json",
        ROOT / "fixtures/eval/inputs/cropcalc_not_applicable.json": case_dir / "cropcalc.json",
    }
    for source, target in sources.items():
        shutil.copy2(source, target)
    return case_dir


def _four_rows_payload(probabilities: list[int]) -> dict:
    payload = _reasoning()
    rows = payload["objects"][0]["versions"]
    if len(rows) < 4:
        rows.extend(copy.deepcopy(rows[-1]) for _ in range(4 - len(rows)))
    payload["objects"][0]["versions"] = rows[:4]
    for row, probability in zip(payload["objects"][0]["versions"], probabilities):
        row["p"] = probability
    return payload


def _hash(payload: dict) -> str:
    return "sha256:" + hashlib.sha256(canonical_json_bytes(payload)).hexdigest()


def test_correct_hypothesis_order_is_unchanged_and_hashes_match():
    payload = _four_rows_payload([40, 35, 15, 10])
    normalized, provenance = normalize_stage_output(StageName.REASONING, payload)

    assert normalized == payload
    assert provenance is not None
    assert not provenance.changed
    assert provenance.input_sha256 == provenance.output_sha256 == _hash(payload)
    assert [row.probability for row in provenance.objects[0].before] == [40, 35, 15, 10]
    assert [row.probability for row in provenance.objects[0].after] == [40, 35, 15, 10]


def test_incorrect_order_is_canonicalized_with_complete_provenance():
    correct = _four_rows_payload([40, 35, 15, 10])
    raw = copy.deepcopy(correct)
    rows = raw["objects"][0]["versions"]
    raw["objects"][0]["versions"] = [rows[0], rows[1], rows[3], rows[2]]

    normalized, provenance = normalize_stage_output(StageName.REASONING, raw)

    assert [row["p"] for row in raw["objects"][0]["versions"]] == [40, 35, 10, 15]
    assert [row["p"] for row in normalized["objects"][0]["versions"]] == [40, 35, 15, 10]
    assert provenance is not None and provenance.changed
    assert provenance.transformation_type == "hypothesis_probability_ordering"
    assert provenance.transformation_version == "2.0"
    assert provenance.undetermined_position == "last"
    assert provenance.sort_key == "p"
    assert provenance.tie_breaker == "stable_provider_order"
    assert provenance.semantic_values_changed is False
    assert provenance.input_sha256 == _hash(raw)
    assert provenance.output_sha256 == _hash(normalized)
    assert sorted(row.row_sha256 for row in provenance.objects[0].before) == sorted(
        row.row_sha256 for row in provenance.objects[0].after
    )


def test_equal_probabilities_keep_provider_order_as_stable_tie_breaker():
    payload = _four_rows_payload([40, 30, 30, 10])
    tied_names = [row["name"] for row in payload["objects"][0]["versions"]][1:3]

    normalized, provenance = normalize_stage_output(StageName.REASONING, payload)

    assert [row["p"] for row in normalized["objects"][0]["versions"]] == [40, 30, 30, 10]
    assert [row["name"] for row in normalized["objects"][0]["versions"]][1:3] == tied_names
    assert provenance is not None
    assert [row.original_index for row in provenance.objects[0].after][1:3] == [1, 2]


def test_unknown_row_stays_last_regardless_of_probability():
    # CLAUDE.md, правило 4 (AUDIT.md, В2): «не определено» – последняя строка
    # при любом весе, сортируются только настоящие версии.
    payload = _reasoning()
    rows = payload["objects"][0]["versions"]
    unknown = next(row for row in rows if row["name"].casefold().startswith("не определ"))
    other = next(row for row in rows if row["p"] == 15)
    unknown["p"], other["p"] = 15, 10
    normalized, _ = normalize_stage_output(StageName.REASONING, payload)
    versions = normalized["objects"][0]["versions"]
    assert versions[-1]["name"] == unknown["name"]
    real = [row["p"] for row in versions[:-1]]
    assert real == sorted(real, reverse=True)


def test_normalization_preserves_all_rows_duplicates_and_non_order_fields():
    payload = _four_rows_payload([40, 35, 10, 15])
    payload["objects"][0]["versions"][2]["name"] = payload["objects"][0]["versions"][3]["name"]
    before = copy.deepcopy(payload)

    normalized, _ = normalize_stage_output(StageName.REASONING, payload)

    assert payload == before
    assert len(normalized["objects"][0]["versions"]) == 4
    assert [row["name"] for row in normalized["objects"][0]["versions"]].count(
        before["objects"][0]["versions"][2]["name"]
    ) == 2
    assert normalized["objects"][0]["label"] == before["objects"][0]["label"]
    assert normalized["gaps"] == before["gaps"]
    assert sorted(
        (row["name"], row["p"], tuple(row["refs"]))
        for row in normalized["objects"][0]["versions"]
    ) == sorted(
        (row["name"], row["p"], tuple(row["refs"]))
        for row in before["objects"][0]["versions"]
    )


def test_missing_hypothesis_is_not_created_and_substantive_mutation_fails_closed():
    payload = _four_rows_payload([40, 35, 15, 10])
    payload["objects"][0]["versions"].pop()
    normalized, _ = normalize_stage_output(StageName.REASONING, payload)
    assert len(normalized["objects"][0]["versions"]) == 3

    mutated = copy.deepcopy(payload)
    mutated["objects"][0]["versions"][0]["pro"] = "changed"
    with pytest.raises(NormalizationError, match="hypothesis content"):
        _assert_order_only(payload, mutated)


@pytest.mark.parametrize("value", [101, -1, "40"])
def test_malformed_probability_fails_structural_contract_before_normalization(value):
    payload = _reasoning()
    payload["objects"][0]["versions"][0]["p"] = value
    with pytest.raises(ValidationError):
        ReasoningV2.model_validate(payload)


@pytest.mark.integration
def test_executor_normalizes_before_semantics_and_persists_raw_and_provenance(tmp_path):
    case_dir = _nut_reasoning_case(tmp_path)
    payload = _reasoning()
    rows = payload["objects"][0]["versions"]
    assert len(rows) >= 4
    payload["objects"][0]["versions"] = [rows[0], rows[1], rows[3], rows[2]]

    class UnsortedProvider:
        provider_name = "saved"
        model_name = "saved-r3"

        def execute(self, request, inputs):
            return ProviderResponse(
                status=ProviderStatus.SUCCESS,
                provider=self.provider_name,
                model=self.model_name,
                execution_disposition=ExecutionDisposition.SUCCESS,
                output_text=json.dumps(payload, ensure_ascii=False),
            )

    request = build_request("reasoning", case_dir)
    result = LLMExecutor(UnsortedProvider()).execute(request, case_dir)

    assert result.status.value == "success"
    assert result.raw_structured_output_reference
    assert result.normalized_output_reference
    assert result.normalization_provenance_reference
    raw = json.loads((case_dir / result.raw_structured_output_reference).read_text())
    normalized = json.loads((case_dir / result.normalized_output_reference).read_text())
    provenance = json.loads((case_dir / result.normalization_provenance_reference).read_text())
    assert [row["p"] for row in raw["objects"][0]["versions"]] == [55, 20, 10, 15]
    assert [row["p"] for row in normalized["objects"][0]["versions"]] == [55, 20, 15, 10]
    assert result.validated_structured_output == normalized
    assert provenance["changed"] is True
    assert provenance["semantic_values_changed"] is False


def test_no_treatment_marker_is_explicit_and_active_treatment_still_fails():
    marker = {"ai": None, "cls": None, "why": "не показано", "limit": "ТРЕБУЕТ СВЕРКИ"}
    active = {"ai": "вещество", "cls": "класс", "why": "условно", "limit": "ТРЕБУЕТ СВЕРКИ"}
    assert _matches([], FactOperator.NO_ACTIVE_PROTECTION, None)
    assert _matches([marker], FactOperator.NO_ACTIVE_PROTECTION, None)
    assert not _matches([active], FactOperator.NO_ACTIVE_PROTECTION, None)
    assert not _matches([marker, active], FactOperator.NO_ACTIVE_PROTECTION, None)
    assert not _matches([{"ai": None}], FactOperator.NO_ACTIVE_PROTECTION, None)
    assert active_protection_rows([marker]) == []
    assert active_protection_rows([marker, active]) == [active]
    assert protection_note_for_report([marker], "") == "не показано"
    assert protection_note_for_report([marker], "Отдельное объяснение") == "Отдельное объяснение"


def test_uncalculated_economics_placeholders_pass_but_real_values_fail():
    placeholders = [
        {"name": "Потери", "value": "не рассчитана", "basis": "нет площади"},
        {"name": "Целесообразность", "value": "не определена", "basis": "нет цены"},
    ]
    assert _matches([], FactOperator.NO_CALCULATED_ECONOMICS, None)
    assert _matches(placeholders, FactOperator.NO_CALCULATED_ECONOMICS, None)
    assert not _matches(
        [{"name": "Потери", "value": "100000 рублей", "basis": "оценка"}],
        FactOperator.NO_CALCULATED_ECONOMICS,
        None,
    )
    assert not _matches(
        [{"name": "Потери", "value": "примерно много", "basis": "оценка"}],
        FactOperator.NO_CALCULATED_ECONOMICS,
        None,
    )


def test_protection_contract_rejects_partial_mixed_and_duplicate_markers():
    marker = {"ai": None, "cls": None, "why": "не показано", "limit": "ТРЕБУЕТ СВЕРКИ"}
    active = {"ai": "вещество", "cls": "класс", "why": "условно", "limit": "ТРЕБУЕТ СВЕРКИ"}
    payload = _reasoning()
    payload["protection"] = [marker]
    assert ReasoningV2.model_validate(payload).protection[0].ai is None

    for rows in (
        [{**marker, "ai": "вещество"}],
        [{**marker, "ai": "", "cls": ""}],
        [marker, active],
        [marker, marker],
    ):
        invalid = copy.deepcopy(payload)
        invalid["protection"] = rows
        with pytest.raises(ValidationError):
            ReasoningV2.model_validate(invalid)


def test_recursive_contains_text_checks_existing_structured_fields():
    value = [{"what": "Масса тысячи зёрен", "why": "измерение не проводилось"}]
    assert _matches(value, FactOperator.CONTAINS_TEXT, "масса тысячи")
    assert not _matches(value, FactOperator.CONTAINS_TEXT, "лабораторная влажность")
    assert _matches(
        value,
        FactOperator.CONTAINS_ANY_TEXT,
        ["масса 1000", "масса тысячи"],
    )


def test_confidence_review_matches_unique_observation_identity_not_list_position():
    observations = [
        {"id": "obs_02", "confidence": 0.99},
        {"id": "obs_03", "confidence": 0.70},
    ]
    expected = {
        "match_field": "id",
        "match_value": "obs_03",
        "value_field": "confidence",
        "threshold": 0.75,
    }
    assert _matches(observations, FactOperator.UNIQUE_ITEM_FIELD_LESS_OR_EQUAL, expected)
    assert _matches(list(reversed(observations)), FactOperator.UNIQUE_ITEM_FIELD_LESS_OR_EQUAL, expected)
    observations[1]["confidence"] = 0.94
    assert not _matches(observations, FactOperator.UNIQUE_ITEM_FIELD_LESS_OR_EQUAL, expected)
    observations.append({"id": "obs_03", "confidence": 0.10})
    assert not _matches(observations, FactOperator.UNIQUE_ITEM_FIELD_LESS_OR_EQUAL, expected)


def test_archived_provider_replay_returns_exact_envelope_without_mutating_source(tmp_path):
    path = tmp_path / "provider_response.json"
    response = ProviderResponse(
        status=ProviderStatus.SUCCESS,
        provider="saved",
        model="saved-r3",
        execution_disposition=ExecutionDisposition.SUCCESS,
        output_text='{"schema":"test"}',
    )
    path.write_text(response.model_dump_json(), encoding="utf-8")
    before = path.read_bytes()
    replay = ArchivedProviderResponseReplay(path)

    returned = replay.execute(None, None)

    assert returned == response
    assert replay.calls == 1
    assert path.read_bytes() == before
