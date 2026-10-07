"""M2 acceptance evidence: synthetic providers, no external calls."""
import json
import shutil
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from llm_execution import LLMExecutor, RetryPolicy
from llm_execution.contracts import GenerationRequirements, StageName
from llm_execution.openai_provider import OpenAIProvider, _usage as openai_usage
from llm_execution.anthropic_provider import _usage as anthropic_usage
from llm_execution.stages import build_request, hydrate_request
from test_openai_provider import _config, _extraction_case, _FakeClient, _payload, _success

pytestmark = pytest.mark.fast


def setup(tmp_path, **config):
    case = _extraction_case(tmp_path)
    request = build_request(StageName.EXTRACTION, case)
    client = _FakeClient(_success(_payload('extraction_kukuruza_zerno.json')))
    provider = OpenAIProvider(_config(**config), client=client)
    return case, request, provider, client


def test_P1_P9_P10_binding(tmp_path):
    from llm_execution.evidence import prepare_execution, digest, ExecutionProfile
    case, request, provider, client = setup(tmp_path, max_output_tokens=16000)
    request = request.model_copy(update={'generation': GenerationRequirements(max_output_tokens=48000)})
    plan = prepare_execution(provider, request, hydrate_request(request, case), RetryPolicy())
    assert plan.profile.requested_max_output_tokens == 48000
    assert plan.profile.effective_max_output_tokens == 16000
    data = plan.profile.model_dump(mode='json', by_alias=True)
    assert digest(data) == digest(dict(reversed(list(data.items())))) == plan.profile.sha256
    provider.config = replace(provider.config, model='changed-model', max_output_tokens=100)
    plan.execute()
    assert client.responses.calls[0]['model'] == plan.profile.configured_model
    assert client.responses.calls[0]['max_output_tokens'] == 16000
    assert ExecutionProfile.model_validate(data) == plan.profile


@pytest.mark.parametrize('field,value', [('configured_model','different'), ('reasoning_effort','high'),
    ('effective_max_output_tokens',111), ('output_schema_sha256','sha256:'+'1'*64),
    ('prompt_sha256','sha256:'+'2'*64), ('image_detail','low'), ('retry_max_attempts',2)])
def test_P2_P7_profile_mutations(tmp_path, field, value):
    from llm_execution.evidence import prepare_execution
    case, request, provider, _ = setup(tmp_path)
    profile = prepare_execution(provider, request, hydrate_request(request, case), RetryPolicy()).profile
    assert profile.model_copy(update={field:value}).sha256 != profile.sha256


def test_P8_unsupported_override(tmp_path):
    case, request, provider, client = setup(tmp_path)
    request = request.model_copy(update={'generation': GenerationRequirements(temperature=1.25)})
    response = provider.execute(request, hydrate_request(request, case))
    assert not client.responses.calls
    assert response.error_category == 'provider_input_rejected'


@pytest.mark.parametrize('cached', [0, 100])
def test_U1_U3_openai(cached):
    usage = openai_usage({'usage':{'input_tokens':200, 'output_tokens':80, 'total_tokens':280,
        'input_tokens_details':{'cached_tokens':cached}, 'output_tokens_details':{'reasoning_tokens':60}}})
    canonical = usage.canonical
    assert canonical.input_total_tokens == 200
    assert canonical.input_uncached_tokens == 200-cached
    assert canonical.input_cache_read_tokens == cached
    assert canonical.output_total_tokens == 80
    assert canonical.output_reasoning_tokens == 60
    assert canonical.output_visible_tokens == 20


def test_U4_U6_anthropic():
    canonical = anthropic_usage({'usage':{'input_tokens':10, 'output_tokens':20,
        'cache_read_input_tokens':100, 'cache_creation_input_tokens':40}}).canonical
    assert canonical.input_total_tokens == 150
    assert canonical.input_uncached_tokens == 10
    assert canonical.input_cache_read_tokens == 100
    assert canonical.input_cache_write_tokens == 40
    assert canonical.output_reasoning_tokens is None


def test_U7_unknown():
    assert openai_usage({'usage':{}}).canonical.input_uncached_tokens is None
    assert anthropic_usage({'usage':{}}).canonical.input_total_tokens is None


def test_U9_U12_pricing():
    from llm_execution.usage import Pricing, estimate, aggregate
    usage = anthropic_usage({'usage':{'input_tokens':10,'output_tokens':20,
        'cache_read_input_tokens':100,'cache_creation_input_tokens':40}}).canonical
    pricing = Pricing(snapshot_id='synthetic-v1', provider='anthropic', model='test', currency='USD',
        effective_date='2026-01-01', input_uncached_per_million='1', input_cache_read_per_million='0.1',
        input_cache_write_per_million='2', output_per_million='1')
    cost = estimate(usage, pricing, provider='anthropic', model='test')
    assert cost.amount == Decimal('0.00012')
    unknown = estimate(usage, None, provider='anthropic', model='test')
    assert unknown.amount is None
    assert aggregate([cost,cost]).amount == Decimal('0.00024')
    partial = aggregate([cost,unknown])
    assert partial.amount is None and partial.known_subtotal == cost.amount
    assert partial.completeness == 'PARTIAL'


def test_T3_T4_T6_T8_T9_telemetry(tmp_path):
    from llm_execution.evidence import Telemetry
    case, request, provider, client = setup(tmp_path)
    sentinel = 'PRIVATE_SENTINEL_GEO_TRANSCRIPT_SECRET'
    client.responses.outcomes[0].output_text = '```json\n'+json.dumps({'private':sentinel})+'\n```'
    result = LLMExecutor(provider).execute(request, case)
    path = next((case/'llm_attempts').rglob('telemetry.json'))
    raw = path.read_text()
    record = Telemetry.model_validate_json(raw)
    assert sentinel not in raw
    assert record.profile.sha256 == record.execution_profile_sha256
    assert record.structural == 'failed'
    assert record.raw_sha256 != record.normalized_sha256
    assert record.transformations[0].transformation_id == 'STRIP_MARKDOWN_FENCE'
    assert record.usage.input_total_tokens == 120
    assert record.attempt_id == result.attempt_id


def test_T7_ids(tmp_path):
    _, _, provider, _ = setup(tmp_path)
    response = _success({})
    response._request_id = None
    result = provider._normalize_response(response, 0)
    assert result.sanitized_response.get('provider_request_id') is None
    assert result.sanitized_response['provider_response_id'] == response.id


def test_T1_T2_durable_B_cleanup_restart(tmp_path):
    from server_boundary.durable_store import SQLiteBJobStore
    from server_boundary.server_b import ServerBService
    from server_boundary.transport import SerializedInProcessTransport
    from test_server_boundary import (_components, _extraction_case as boundary_case,
        _create_cleared_job, A_KEY_ID, A_SECRET, B_KEY_ID, B_SECRET)
    case = boundary_case(tmp_path)
    client, _, _ = _components(tmp_path)
    store = SQLiteBJobStore(tmp_path/'evidence.sqlite')
    service = ServerBService(a_verification_keys={A_KEY_ID:A_SECRET}, signing_key_id=B_KEY_ID,
        signing_secret=B_SECRET, temporary_root=tmp_path/'temporary', state_store=store)
    job = _create_cleared_job(client, build_request('extraction',case), case)
    SerializedInProcessTransport(service).send(client.serialize_job(job))
    assert list(service.temporary_root.iterdir()) == []
    del service, store
    restarted = SQLiteBJobStore(tmp_path/'evidence.sqlite')
    restarted.initialize()
    evidence = restarted.read_telemetry(job.job_id)
    assert len(evidence) == 1
    assert evidence[0].status == 'success'
    assert evidence[0].profile.sha256 == evidence[0].execution_profile_sha256


def test_T3_no_transform(tmp_path):
    from llm_execution.providers import MockLLMProvider
    case = _extraction_case(tmp_path)
    LLMExecutor(MockLLMProvider()).execute(build_request('extraction',case),case)
    row = json.loads(next((case/'llm_attempts').rglob('telemetry.json')).read_text())
    assert row['raw_sha256'] == row['normalized_sha256']
    assert row['normalization_changed'] is False


def test_T5_order_semantics(tmp_path):
    from llm_execution.normalization import normalize_stage_output
    from collections import Counter
    from llm_execution.evidence import digest
    payload = _payload('reasoning_nut_saratov.json')
    for obj in payload['objects']:
        obj['versions'].reverse()
    normalized, provenance = normalize_stage_output(StageName.REASONING, payload)
    assert provenance.changed
    for before, after in zip(payload['objects'], normalized['objects']):
        assert Counter(map(digest,before['versions'])) == Counter(map(digest,after['versions']))


@pytest.mark.parametrize('status', ['incomplete','completed'])
def test_U8_failure_usage(tmp_path,status):
    _, _, provider, _ = setup(tmp_path)
    response = _success({})
    response.status = status
    if status == 'completed':
        response.output = [{'type':'message','content':[{'type':'refusal','refusal':'SECRET'}]}]
    else:
        response.incomplete_details = {'reason':'max_output_tokens'}
    outcome = provider._normalize_response(response,0)
    assert outcome.status != 'success'
    assert outcome.usage.canonical.input_total_tokens == 120


def test_exception_usage_is_preserved(tmp_path):
    from test_openai_provider import _SDKError
    _, _, provider, _ = setup(tmp_path)
    exc = _SDKError(status_code=429, code='rate_limit_exceeded', body={'usage':{
        'input_tokens':20,'output_tokens':10,'total_tokens':30,'input_tokens_details':{'cached_tokens':0}}})
    response = provider._normalize_exception(exc,0)
    assert response.usage.canonical.input_uncached_tokens == 20


def test_late_usage_callback():
    import threading
    from llm_execution.deadlines import BoundedCalls, AttemptDeadlineExceeded
    release, observed = threading.Event(), threading.Event()
    results = []
    def call():
        release.wait(2)
        return 'known-late-result'
    def late(value, error):
        results.append((value,error))
        observed.set()
    with pytest.raises(AttemptDeadlineExceeded):
        BoundedCalls(1).run(call, 0.01, on_late=late)
    release.set()
    assert observed.wait(2)
    assert results == [('known-late-result',None)]


def test_eval_uses_canonical_usage():
    from evals.evaluator import _estimate_cost
    from llm_execution.usage import Pricing
    usage = anthropic_usage({'usage':{'input_tokens':10,'output_tokens':20,
        'cache_read_input_tokens':100,'cache_creation_input_tokens':40}}).canonical
    pricing = Pricing(snapshot_id='synthetic',provider='anthropic',model='test',currency='USD',
        effective_date='2026-01-01',input_uncached_per_million='1', input_cache_read_per_million='0.1',
        input_cache_write_per_million='2',output_per_million='1')
    amount, currency, snapshot = _estimate_cost(usage,pricing)
    assert amount == pytest.approx(0.00012)
    assert currency == 'USD' and snapshot == 'synthetic'


@pytest.mark.parametrize('config', [dict(reasoning_effort='high'), dict(image_detail='low'),
    dict(max_output_tokens=777), dict(model='other-model')])
def test_profile_tracks_actual_payload(tmp_path, config):
    from llm_execution.evidence import prepare_execution, digest
    case, request, provider, client = setup(tmp_path, **config)
    plan = prepare_execution(provider,request,hydrate_request(request,case),RetryPolicy())
    plan.execute()
    payload = client.responses.calls[0]
    assert plan.profile.configured_model == payload['model']
    assert plan.profile.effective_max_output_tokens == payload['max_output_tokens']
    assert plan.profile.reasoning_effort == payload.get('reasoning',{}).get('effort')
    assert plan.profile.output_schema_sha256 == digest(payload['text']['format']['schema'])
    image = next(x for x in payload['input'][0]['content'] if x['type']=='input_image')
    assert plan.profile.image_detail == image['detail']


def test_profile_digest_and_versions_fail_closed(tmp_path):
    from llm_execution.evidence import Telemetry
    case, request, provider, _ = setup(tmp_path)
    LLMExecutor(provider).execute(request,case)
    row = json.loads(next((case/'llm_attempts').rglob('telemetry.json')).read_text())
    for mutation in ({'schema_id':'agro.llm.telemetry/v99'},
                     {'execution_profile_sha256':'sha256:'+'0'*64}):
        with pytest.raises(ValueError):
            Telemetry.model_validate({**row,**mutation})


def test_durable_late_usage_and_legacy_migration(tmp_path):
    import sqlite3
    import threading
    import subprocess
    import sys
    from server_boundary.durable_store import SQLiteBJobStore
    from server_boundary.server_b import ServerBService
    from server_boundary.transport import SerializedInProcessTransport
    from test_server_boundary import (_components, _extraction_case as boundary_case,
        _create_cleared_job, A_KEY_ID, A_SECRET, B_KEY_ID, B_SECRET)
    case = boundary_case(tmp_path)
    client, _, _ = _components(tmp_path)
    release, observed = threading.Event(), threading.Event()
    _, _, provider, fake = setup(tmp_path/'adapter', timeout_seconds=0.02)
    def delayed(**kwargs):
        release.wait(3)
        return _success({})
    fake.responses.create = delayed
    path = tmp_path/'late.sqlite'
    store = SQLiteBJobStore(path)
    service = ServerBService(a_verification_keys={A_KEY_ID:A_SECRET}, signing_key_id=B_KEY_ID,
        signing_secret=B_SECRET, temporary_root=tmp_path/'temporary', state_store=store,provider=provider)
    job = _create_cleared_job(client,build_request('extraction',case),case)
    original_save = store.save_telemetry
    def capture(row):
        original_save(row)
        if row.phase == 'late':
            observed.set()
    store.save_telemetry = capture
    SerializedInProcessTransport(service).send(client.serialize_job(job))
    assert list(service.temporary_root.iterdir()) == []
    assert store.read_telemetry(job.job_id)[0].usage is None
    release.set()
    assert observed.wait(3)
    assert list(service.temporary_root.iterdir()) == []
    late = store.read_telemetry(job.job_id)[0]
    assert late.phase == 'late' and late.disposition == 'ambiguous'
    assert late.usage.input_total_tokens == 120
    assert late.provider_http_request_id != late.provider_response_id
    script = ('from server_boundary.durable_store import SQLiteBJobStore; '
              'import sys; s=SQLiteBJobStore(sys.argv[1]); s.initialize(); '
              'print(s.read_telemetry(sys.argv[2])[0].execution_profile_sha256)')
    result = subprocess.run([sys.executable,'-c',script,str(path),job.job_id],
        check=True,capture_output=True,text=True)
    assert result.stdout.strip() == late.execution_profile_sha256
    signed_before = store.get(job.job_id).signed_result
    with sqlite3.connect(path) as connection:
        connection.execute('DROP TABLE llm_telemetry')
        connection.execute('PRAGMA user_version=1')
    reopened = SQLiteBJobStore(path)
    reopened.initialize()
    assert reopened.read_telemetry(job.job_id) == ()
    assert reopened.get(job.job_id).signed_result == signed_before
    assert path.stat().st_mode & 0o777 == 0o600


def test_eval_aggregates_attempts_and_unknown(tmp_path):
    from types import SimpleNamespace
    from llm_execution.evidence import Telemetry
    from llm_execution.usage import Pricing
    from evals.evaluator import _attempt_costs
    case, request, provider, _ = setup(tmp_path)
    result = LLMExecutor(provider).execute(request,case)
    root = case/'llm_attempts'/request.request_id/'attempts'
    original = next(root.glob('*/telemetry.json'))
    record = Telemetry.model_validate_json(original.read_bytes())
    second_id = 'att_'+'1'*32
    second_dir = root/('0002_'+second_id)
    second_dir.mkdir()
    second = record.model_copy(update={'attempt_id':second_id,'attempt_number':2})
    (second_dir/'telemetry.json').write_text(second.model_dump_json())
    attempts = [SimpleNamespace(attempt_id=result.attempt_id),SimpleNamespace(attempt_id=second_id)]
    pricing = Pricing(snapshot_id='test-v1',provider='openai',model=provider.model_name,currency='USD',
        effective_date='2026-01-01',input_uncached_per_million='1',input_cache_read_per_million='0.1',output_per_million='1')
    historical = _attempt_costs(case,request.request_id,attempts,pricing)
    # A v1 flat OpenAI snapshot cannot prove cache-write/tier/regional prices.
    assert historical.amount is None and historical.completeness == 'PARTIAL'
    (second_dir/'telemetry.json').write_text(second.model_copy(update={'usage':None}).model_dump_json())
    partial = _attempt_costs(case,request.request_id,attempts,pricing)
    assert partial.amount is None and partial.known_subtotal == 0
    assert partial.completeness == 'PARTIAL'


def test_ordering_provenance_is_durable_and_content_minimized(tmp_path):
    from test_p1_2b_r4 import _nut_reasoning_case, _reasoning
    from llm_execution.evidence import Telemetry
    case = _nut_reasoning_case(tmp_path)
    payload = _reasoning()
    for obj in payload['objects']:
        obj['versions'].reverse()
    provider = OpenAIProvider(_config(),client=_FakeClient(_success(payload)))
    LLMExecutor(provider).execute(build_request('reasoning',case),case)
    path = next((case/'llm_attempts').rglob('telemetry.json'))
    record = Telemetry.model_validate_json(path.read_bytes())
    assert record.structural == 'passed' and record.semantic == 'passed'
    assert record.normalization_changed
    assert record.transformations[0].transformation_id == 'STABLE_HYPOTHESIS_ORDER'
    assert record.transformations[0].semantic_values_changed is False
    assert 'object_label' not in path.read_text()
    assert payload['objects'][0]['label'] not in path.read_text()


def test_privacy_sentinels_never_enter_evidence(tmp_path):
    sentinels = ['sk-M2_SECRET_KEY', 'M2_PRIVATE_TRANSCRIPT', 'M2_HIDDEN_REASONING',
                 'M2_PRIVATE_GEO', 'M2_PRIVATE_FILENAME.jpg']
    case, _, provider, client = setup(tmp_path,api_key=sentinels[0])
    (case/'voice.txt').write_text(sentinels[1])
    response = client.responses.outcomes[0]
    response.output_text = json.dumps({'rejected':sentinels[3:]})
    response.output = [{'type':'reasoning','text':sentinels[2]}]
    response.secret_body = {'Authorization':sentinels[0]}
    LLMExecutor(provider).execute(build_request('extraction',case),case)
    files = list((case/'llm_attempts').rglob('telemetry*.json'))
    assert len(files) == 2
    for file in files:
        assert file.stat().st_mode & 0o777 == 0o600
        assert all(sentinel not in file.read_text() for sentinel in sentinels)


def test_telemetry_retention_and_immutable_phase(tmp_path):
    from datetime import datetime, timezone, timedelta
    from server_boundary.durable_store import SQLiteBJobStore
    from server_boundary.server_b import ServerBService
    from server_boundary.transport import SerializedInProcessTransport
    from server_boundary.errors import ProtocolError
    from test_server_boundary import (_components, _extraction_case as boundary_case,
        _create_cleared_job, A_KEY_ID, A_SECRET, B_KEY_ID, B_SECRET)
    case = boundary_case(tmp_path)
    client, _, _ = _components(tmp_path)
    store = SQLiteBJobStore(tmp_path/'retention.sqlite')
    service = ServerBService(a_verification_keys={A_KEY_ID:A_SECRET},signing_key_id=B_KEY_ID,
        signing_secret=B_SECRET,temporary_root=tmp_path/'temporary',state_store=store)
    job = _create_cleared_job(client,build_request('extraction',case),case)
    SerializedInProcessTransport(service).send(client.serialize_job(job))
    record = store.read_telemetry(job.job_id)[0]
    with pytest.raises(ProtocolError,match='immutable'):
        store.save_telemetry(record.model_copy(update={'total_ms':9999}))
    store.cleanup_terminal(datetime.now(timezone.utc)+timedelta(days=31),
        terminal_retention_days=30,tombstone_retention_days=90)
    assert store.read_telemetry(job.job_id) == ()


def test_timeout_exception_retains_known_usage(tmp_path):
    case, request, provider, fake = setup(tmp_path)
    failure = TimeoutError('private provider details')
    failure.body = {'usage':{'input_tokens':20,'output_tokens':10,'total_tokens':30,
        'input_tokens_details':{'cached_tokens':0}}}
    fake.responses.outcomes = [failure]
    outcome = provider.execute(request,hydrate_request(request,case))
    assert outcome.usage.canonical.input_uncached_tokens == 20


def test_live_ledger_does_not_drop_unknown_attempt():
    from types import SimpleNamespace
    from llm_execution.contracts import TokenUsage
    from evals.live_openai import _usage
    attempts = [SimpleNamespace(usage=TokenUsage(input_tokens=10)),SimpleNamespace(usage=None)]
    assert _usage(attempts)['input_tokens'] is None


@pytest.mark.parametrize('refusal,category,layer', [
    (False,'structural_validation','structural'), (True,'provider_refusal','provider')])
def test_failure_category_and_layer_are_durable(tmp_path,refusal,category,layer):
    from llm_execution.evidence import Telemetry
    case, request, provider, fake = setup(tmp_path)
    response = _success({})
    if refusal:
        response.output = [{'type':'message','content':[{'type':'refusal','refusal':'SECRET'}]}]
    fake.responses.outcomes = [response]
    LLMExecutor(provider).execute(request,case)
    record = Telemetry.model_validate_json(next((case/'llm_attempts').rglob('telemetry.json')).read_bytes())
    assert record.failure_category == category
    assert record.failure_layer == layer


@pytest.mark.parametrize('completeness', ['COMPLETE','PARTIAL','UNKNOWN'])
def test_legacy_estimate_cannot_become_complete_aggregate(completeness):
    from types import SimpleNamespace as Row
    from evals.compare import aggregate_results
    from evals.live_openai import _stage_stats
    row = Row(stage=StageName.EXTRACTION,provider='mock',model='fixture',hard_pass=True,
        schema_pass=True,semantic_pass=True,hallucinations=(),omissions=(),quality_score=100,
        timing=Row(total_ms=10,provider_ms=5),
        usage_cost=Row(estimated_cost=1.0,currency='USD',cost_completeness=completeness))
    expected = 1.0 if completeness == 'COMPLETE' else None
    assert aggregate_results([row])[0].cost_per_case == expected
    assert _stage_stats([row])['cost_usd']['mean'] == expected
