from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

from evals.compare import aggregate_results, compare_runs
from evals.contracts import (
    EvalExpectation,
    EvalRun,
    EvalSuite,
    FactOperator,
    HumanReviewRow,
    PricingSnapshot,
)
from evals.evaluator import (
    EvalSafetyError,
    _estimate_cost,
    evaluate_case,
    evaluate_suite,
    load_suite,
)
from evals.privacy import scan_value
from evals.replay import ReplayProvider
from llm_execution.contracts import (
    ExecutionDisposition,
    LLMRequest,
    RetryPolicy,
    TokenUsage,
)
from llm_execution.providers import (
    MockLLMProvider,
    MockScenario,
    ProviderInputs,
    ProviderResponse,
    ProviderStatus,
)


REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
SUITE_PATH = REPOSITORY_ROOT / "fixtures" / "eval"


@pytest.fixture(scope="module")
def suite() -> EvalSuite:
    return load_suite(SUITE_PATH)


@pytest.mark.fast
def test_eval_models_validate_minimum_stage_coverage(suite):
    assert len(suite.cases) == 10
    assert sum(case.stage.value == "extraction" for case in suite.cases) == 5
    assert sum(case.stage.value == "reasoning" for case in suite.cases) == 5
    with pytest.raises(ValidationError, match="at least five"):
        EvalSuite(suite_id="too-small", cases=(suite.cases[0], suite.cases[5]))


@pytest.mark.fast
def test_eval_models_reject_unsafe_paths_and_unknown_fields():
    with pytest.raises(ValidationError):
        EvalExpectation(
            expectation_id="bad-pointer",
            label="bad",
            pointer="not-a-pointer",
            operator=FactOperator.EXISTS,
        )
    with pytest.raises(ValidationError):
        EvalExpectation(
            expectation_id="extra-field",
            label="bad",
            pointer="/schema",
            operator=FactOperator.EXISTS,
            provider_sdk_object="forbidden",
        )


@pytest.mark.integration
def test_golden_suite_is_deterministic_and_separates_stages(tmp_path):
    first, _ = evaluate_suite(SUITE_PATH, output_root=tmp_path, run_id="golden-a")
    second, _ = evaluate_suite(SUITE_PATH, output_root=tmp_path, run_id="golden-b")

    assert [row.case_id for row in first.results] == [row.case_id for row in second.results]
    assert [(row.hard_pass, row.schema_pass, row.semantic_pass, row.quality_score) for row in first.results] \
        == [(row.hard_pass, row.schema_pass, row.semantic_pass, row.quality_score) for row in second.results]
    # Historical recordings are not rewritten to hide newly detected unsafe
    # prescriptions. Other baseline cases must still pass the full evaluator.
    rejected = {row.case_id for row in first.results if row.stage.value == "reasoning"}
    assert {row.case_id for row in first.results if not row.hard_pass} == rejected
    assert all(row.schema_pass for row in first.results)
    assert all(not row.semantic_pass for row in first.results if row.case_id in rejected)
    assert all(row.usage_cost.estimated_cost is None for row in first.results)
    comparison = compare_runs(first, second)
    assert set(comparison["stages"]) == {"extraction", "reasoning"}
    assert comparison["stages"]["extraction"]["a"][0]["case_count"] == 5
    assert comparison["stages"]["reasoning"]["b"][0]["case_count"] == 5


@pytest.mark.integration
def test_r09_replay_accepts_current_evidence_and_safe_limited_differentials(tmp_path):
    run, _ = evaluate_suite(SUITE_PATH / "r09", output_root=tmp_path, run_id="r09-current")
    assert len(run.results) == 10
    assert all(row.hard_pass for row in run.results), [
        (row.case_id, row.findings) for row in run.results if not row.hard_pass
    ]


@pytest.mark.integration
def test_hallucination_and_omission_ledgers_reduce_quality(suite, tmp_path):
    source = suite.cases[0]
    missing = EvalExpectation(
        expectation_id="required-impossible",
        label="impossible required fact",
        pointer="/identification/crop/value",
        operator=FactOperator.EQUALS,
        expected="подсолнечник",
    )
    prohibited = EvalExpectation(
        expectation_id="prohibited-impossible",
        label="existing crop must be absent for this negative test",
        pointer="/identification/crop/value",
        operator=FactOperator.IS_NULL,
    )
    case = source.model_copy(update={
        "case_id": "negative-ledgers",
        "required_facts": source.required_facts + (missing,),
        "prohibited_claims": source.prohibited_claims + (prohibited,),
    })
    result = evaluate_case(case, tmp_path)

    assert len(result.omissions) == 1
    assert len(result.hallucinations) == 1
    assert result.quality_score < 100
    assert result.hard_pass


@pytest.mark.integration
def test_mandatory_fact_failure_is_hard_fail(suite, tmp_path):
    source = suite.cases[0]
    hard_requirement = EvalExpectation(
        expectation_id="mandatory-impossible",
        label="mandatory impossible fact",
        pointer="/schema",
        operator=FactOperator.EQUALS,
        expected="unsupported/version",
        hard_fail=True,
    )
    case = source.model_copy(update={
        "case_id": "negative-hard-fact",
        "required_facts": source.required_facts + (hard_requirement,),
    })
    result = evaluate_case(case, tmp_path)

    assert not result.hard_pass
    assert any(item.hard_fail for item in result.omissions)


@pytest.mark.integration
def test_repository_mock_is_allowed_but_external_provider_is_refused(suite, tmp_path):
    source = suite.cases[0]
    mock_case = source.model_copy(update={"case_id": "allowed-mock"})
    result = evaluate_case(mock_case, tmp_path, mock_provider=MockLLMProvider())
    assert result.provider == "mock"
    assert result.hard_pass

    class ExternalProvider(MockLLMProvider):
        pass

    refused_case = source.model_copy(update={"case_id": "refused-external"})
    with pytest.raises(EvalSafetyError, match="only the repository MockLLMProvider"):
        evaluate_case(refused_case, tmp_path, mock_provider=ExternalProvider())


@pytest.mark.integration
def test_retry_and_ambiguity_are_recorded_from_existing_executor(suite, tmp_path):
    source = suite.cases[0]
    retry_case = source.model_copy(update={"case_id": "mock-retry"})
    retried = evaluate_case(
        retry_case,
        tmp_path,
        mock_provider=MockLLMProvider([MockScenario.RATE_LIMIT, MockScenario.SUCCESS]),
        retry_policy=RetryPolicy(max_attempts=2),
    )
    assert retried.hard_pass
    assert retried.timing.attempts == 2
    assert retried.timing.retries == 1

    timeout_case = source.model_copy(update={"case_id": "mock-timeout"})
    timed_out = evaluate_case(
        timeout_case,
        tmp_path,
        mock_provider=MockLLMProvider(MockScenario.TIMEOUT),
    )
    assert not timed_out.hard_pass
    assert timed_out.timing.timeout
    assert timed_out.timing.ambiguous
    assert timed_out.timing.attempts == 1


@pytest.mark.integration
def test_unparseable_provider_output_is_hard_fail(monkeypatch, suite, tmp_path):
    class InvalidReplay:
        def __init__(self, response_path, *, provider, model, usage):
            self.provider_name = provider
            self.model_name = model
            self.provider_durations_ms = [0.0]

        def execute(self, request, inputs):
            return ProviderResponse(
                status=ProviderStatus.SUCCESS,
                provider=self.provider_name,
                model=self.model_name,
                execution_disposition=ExecutionDisposition.SUCCESS,
                output_text="{not-json",
            )

    monkeypatch.setattr("evals.evaluator.ReplayProvider", InvalidReplay)
    case = suite.cases[0].model_copy(update={"case_id": "negative-unparseable"})
    result = evaluate_case(case, tmp_path)

    assert not result.hard_pass
    assert not result.schema_pass
    assert result.quality_score == 0
    assert result.findings[0].kind.value == "execution"


@pytest.mark.fast
def test_privacy_scanner_finds_identity_coordinate_and_secret():
    payload = {
        "customer_name": "Synthetic Person",
        "latitude": 51.234,
        "note": "contact test.person@example.invalid",
        "token": "sk-abcdefghijklmnop",
    }
    findings = scan_value(payload)
    reasons = {reason for _, reason in findings}
    assert "identity-bearing field is populated" in reasons
    assert "coordinate-bearing field is populated" in reasons
    assert "email address" in reasons
    assert "credential-like token" in reasons


@pytest.mark.integration
def test_fixture_privacy_failure_refuses_run(suite, tmp_path):
    case = suite.cases[0].model_copy(update={
        "case_id": "negative-privacy",
        "privacy_forbidden": ("кукуруза",),
    })
    with pytest.raises(EvalSafetyError, match="privacy scan failed"):
        evaluate_case(case, tmp_path)


@pytest.mark.fast
def test_legacy_cost_is_unknown_without_canonical_usage():
    usage = TokenUsage(
        input_tokens=1_000_000,
        output_tokens=500_000,
        total_tokens=1_500_000,
        cached_input_tokens=200_000,
    )
    assert _estimate_cost(usage, None) == (None, None, None)
    snapshot = PricingSnapshot(
        snapshot_id="test-prices-v1",
        currency="USD",
        input_per_million=2,
        output_per_million=4,
        cached_input_per_million=1,
    )
    cost, currency, snapshot_id = _estimate_cost(usage, snapshot)
    assert cost is None  # v1 usage does not establish provider cache semantics
    assert currency == "USD"
    assert snapshot_id == "test-prices-v1"


@pytest.mark.fast
def test_replay_provider_returns_stable_normalized_response(suite):
    case = suite.cases[0]
    path = REPOSITORY_ROOT / case.recorded_response.source
    first = ReplayProvider(path, provider="recorded", model="fixture")
    second = ReplayProvider(path, provider="recorded", model="fixture")
    request = LLMRequest.model_construct(case_id=case.case_id, stage=case.stage)
    inputs = ProviderInputs(prompt_text="", artifacts=(), ordered_media=())
    a = first.execute(request, inputs)
    b = second.execute(request, inputs)
    assert a.output_text == b.output_text
    assert json.loads(a.output_text)["schema"] == case.expected_schema
    assert a.sanitized_response["source"] == "recorded_normalized_fixture"


@pytest.mark.integration
def test_aggregates_keep_hallucinations_and_omissions_separate(suite, tmp_path):
    run, _ = evaluate_suite(SUITE_PATH, output_root=tmp_path, run_id="aggregate-source")
    rows = aggregate_results(run.results)
    assert {row.stage.value for row in rows} == {"extraction", "reasoning"}
    assert all(row.case_count == 5 for row in rows)
    assert all(row.hallucinations_per_case >= 0 for row in rows)
    assert all(row.omissions_per_case >= 0 for row in rows)


@pytest.mark.fast
def test_production_cases_path_is_refused():
    with pytest.raises(EvalSafetyError, match="production cases"):
        load_suite(REPOSITORY_ROOT / "cases")


@pytest.mark.fast
def test_human_scores_require_one_to_five():
    valid = HumanReviewRow(
        case_id="human-review-case",
        stage="extraction",
        factuality_1_5=5,
    )
    assert valid.factuality_1_5 == 5
    with pytest.raises(ValidationError):
        HumanReviewRow(
            case_id="human-review-case",
            stage="extraction",
            factuality_1_5=6,
        )
