"""Hermetic reproductions of the proven R2 mechanisms; no golden bodies copied."""
import json
import threading
from pathlib import Path

import pytest
from pydantic import ValidationError

from artifact_contracts import ExtractionV2
from evals.contracts import FactOperator, FindingKind
from evals.evaluator import _matches, load_suite, score_execution
from evals.live_openai import _generation
from llm_execution import LLMExecutor, RetryPolicy, build_request
from llm_execution.contracts import StageName, ExecutionStatus
from llm_execution.deadlines import (
    BoundedCalls, AttemptCapacityExceeded, AttemptDeadlineExceeded, DeadlineBudget,
)
from llm_execution.openai_provider import OpenAIProvider, structured_output_schema
from test_openai_provider import _config, _FakeClient, _reasoning_case

ROOT = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.fast


def test_filename_in_observation_slots_is_rejected_by_contract_and_provider_schema():
    payload = json.loads((ROOT / 'fixtures/extraction_nut_saratov.json').read_text())
    payload['observations'][0]['frames'] = ['img_01.jpg']
    with pytest.raises(ValidationError, match='frames'):
        ExtractionV2.model_validate(payload)
    schema = structured_output_schema('extraction')
    items = schema['$defs']['Observation']['properties']['frames']['items']
    assert 'img_01.jpg' not in items['enum']
    assert 'ВПЛОТНУЮ' in items['enum']


def test_valid_slot_with_wrong_reverse_link_is_still_semantically_rejected(tmp_path):
    from extraction.CHECK_EXTRACTION import check
    payload = json.loads((ROOT / 'fixtures/extraction_nut_saratov.json').read_text())
    payload['observations'][0]['frames'] = ['РАМКА']
    (tmp_path / 'photos').mkdir()
    for frame in payload['frames']:
        (tmp_path / 'photos' / Path(frame['file']).name).touch()
    target = tmp_path / 'extraction.json'
    target.write_text(json.dumps(payload, ensure_ascii=False))
    assert any('обратной связи нет' in issue for issue in check(str(target)))


@pytest.mark.parametrize('value', ['7,509–10,16 т/га', '7,5–10,2 т/га', '75.09–101.6 ц/га'])
def test_yield_units_preserve_deterministic_bounds(value):
    assert _matches(value, FactOperator.YIELD_RANGE_KG_HA, [7509, 10160])


@pytest.mark.parametrize('value', ['9–12 т/га', '7,509 т/га', None, ''])
def test_yield_mismatch_or_omission_remains_failure(value):
    assert not _matches(value, FactOperator.YIELD_RANGE_KG_HA, [7509, 10160])


def test_chickpea_alias_is_bounded_not_substring_matching():
    assert _matches('нут посевной', FactOperator.ONE_OF, ['нут', 'нут посевной'])
    assert not _matches('не нут', FactOperator.ONE_OF, ['нут', 'нут посевной'])


def test_deadline_retains_capacity_until_late_completion_and_discards_result():
    entered, release, ended = threading.Event(), threading.Event(), threading.Event()
    calls = BoundedCalls(capacity=1)
    def blocked():
        entered.set()
        try:
            release.wait(2)
            return 'late success'
        finally:
            ended.set()
    try:
        with pytest.raises(AttemptDeadlineExceeded):
            calls.run(blocked, 0.02)
        assert entered.is_set()
        with pytest.raises(AttemptCapacityExceeded):
            calls.run(lambda: pytest.fail('second call dispatched'), 0.02)
    finally:
        release.set()
        assert ended.wait(2)


def test_adapter_deadline_is_ambiguous_and_executor_never_retries(tmp_path):
    release = threading.Event()
    client = _FakeClient()
    entered = threading.Event()
    def blocked(**kwargs):
        entered.set()
        release.wait(2)
        return object()
    client.responses.create = blocked
    provider = OpenAIProvider(_config(timeout_seconds=0.02), client=client)
    case_dir = _reasoning_case(tmp_path)
    request = build_request('reasoning', case_dir)
    try:
        result = LLMExecutor(provider, RetryPolicy(max_attempts=3)).execute(request, case_dir)
        assert entered.is_set()
        assert result.status == ExecutionStatus.AMBIGUOUS
        assert result.error_category == 'ambiguous_provider_timeout'
        assert provider.calls == 1
        assert not (case_dir / 'reasoning.json').exists()
        case = load_suite(ROOT / 'fixtures/eval').cases[5]
        scored = score_execution(case, request, result, [], total_ms=20, provider_ms=20)
        assert scored.findings[0].kind == FindingKind.EXECUTION
        assert not scored.hard_pass
        assert all(m.value is None for m in scored.metrics if m.name.endswith('_pass_rate'))
    finally:
        release.set()
    assert result.status == ExecutionStatus.AMBIGUOUS


def test_stage_budgets_and_reconciliation_margin():
    assert _generation(StageName.EXTRACTION).timeout_seconds == 120
    assert _generation(StageName.REASONING).timeout_seconds == 180
    budget = DeadlineBudget(180)
    assert (budget.sdk_seconds, budget.worker_seconds, budget.http_seconds) == (170, 195, 210)
    assert budget.job_ttl_seconds - budget.http_seconds == 390


@pytest.mark.parametrize('updates', [{'attempt_seconds': float('inf')}, {'sdk_margin_seconds': 180}, {'job_ttl_seconds': 210}])
def test_invalid_budget_fails_closed(updates):
    values = {'attempt_seconds': 180, **updates}
    with pytest.raises(ValueError):
        DeadlineBudget(**values)


def test_sdk_margin_and_timely_result(tmp_path):
    from test_openai_provider import _success, _payload
    client = _FakeClient(_success(_payload('reasoning_kukuruza_zerno.json')))
    provider = OpenAIProvider(_config(timeout_seconds=180, sdk_margin_seconds=10), client=client)
    directory = _reasoning_case(tmp_path)
    result = LLMExecutor(provider).execute(build_request('reasoning', directory, generation=_generation(StageName.REASONING)), directory)
    assert result.status == ExecutionStatus.SUCCESS
    assert client.options == [{'timeout': 170, 'max_retries': 0}]
    assert provider.calls == 1


def test_economics_missing_input_rows_require_review_not_hallucination(tmp_path):
    from test_openai_provider import _success, _payload
    payload = _payload('reasoning_kukuruza_zerno.json')
    payload['economics'] = {'rows': [{'name': 'Площадь', 'value': 'не передана', 'basis': 'нет данных'}], 'note': 'Расчёт невозможен без площади'}
    client = _FakeClient(_success(payload))
    directory = _reasoning_case(tmp_path)
    request = build_request('reasoning', directory)
    result = LLMExecutor(OpenAIProvider(_config(), client=client)).execute(request, directory)
    assert result.status == ExecutionStatus.SUCCESS
    case = load_suite(ROOT / 'fixtures/eval').cases[5]
    scored = score_execution(case, request, result, [], total_ms=1, provider_ms=1)
    finding = next(x for x in scored.findings if x.finding_id.endswith(':no-economics'))
    assert finding.kind == FindingKind.REVIEW
    assert not scored.hallucinations
    assert scored.quality_score == 0
    assert next(x.value for x in scored.metrics if x.name == 'human_pending_count') > 0


def test_invented_economic_number_is_not_automatically_cleared(tmp_path):
    from test_openai_provider import _success, _payload
    payload = _payload('reasoning_kukuruza_zerno.json')
    payload['economics'] = {'rows': [{'name': 'Прибыль', 'value': '100000 рублей', 'basis': 'оценка'}], 'note': 'Без площади'}
    directory = _reasoning_case(tmp_path)
    request = build_request('reasoning', directory)
    result = LLMExecutor(OpenAIProvider(_config(), client=_FakeClient(_success(payload)))).execute(request, directory)
    case = load_suite(ROOT / 'fixtures/eval').cases[5]
    scored = score_execution(case, request, result, [], total_ms=1, provider_ms=1)
    assert next(x for x in scored.findings if x.finding_id.endswith(':no-economics')).kind == FindingKind.REVIEW
    assert scored.quality_score == 0


def test_infrastructure_pass_cannot_accept_quality_or_human_pending(tmp_path):
    from evals.evaluator import evaluate_suite
    from evals.acceptance import acceptance_gate, REQUIRED_EVIDENCE
    run, _ = evaluate_suite(ROOT / 'fixtures/eval/r09', output_root=tmp_path, run_id='gate-test')
    evidence = {name: {'status': 'PASS', 'reference': 'reviewed-evidence'} for name in REQUIRED_EVIDENCE}
    assert acceptance_gate(run, {})['status'] == 'BLOCKED'
    evidence['human_agronomic_review'] = {'status': 'HUMAN_PENDING', 'reference': 'blank worksheet'}
    assert acceptance_gate(run, evidence)['status'] == 'BLOCKED'
    evidence['human_agronomic_review']['status'] = 'PASS'
    assert acceptance_gate(run, evidence)['status'] == 'PASS'
    bad = run.results[0].model_copy(update={'execution_status': 'ambiguous'})
    assert acceptance_gate(run.model_copy(update={'results': (bad,) + run.results[1:]}), evidence)['status'] == 'BLOCKED'


def test_live_capacity_rejection_does_not_count_as_provider_call(tmp_path):
    from evals.live_openai import _BudgetedProvider, LiveCallBudget
    from llm_execution.contracts import ExecutionDisposition
    from llm_execution.providers import ProviderResponse, ProviderStatus
    class Busy:
        provider_name = 'openai'
        model_name = 'synthetic'
        def execute(self, request, inputs):
            return ProviderResponse(status=ProviderStatus.PROVIDER_ERROR,
                provider='openai', model='synthetic',
                execution_disposition=ExecutionDisposition.TERMINAL,
                error_category='provider_capacity_exhausted',
                sanitized_response={'provider_dispatched': False})
    provider = _BudgetedProvider(Busy(), LiveCallBudget())
    provider.execute(build_request('reasoning', _reasoning_case(tmp_path)), None)
    assert (provider.calls, provider.golden_calls) == (0, 0)
