"""R08-COST acceptance: saved synthetic usage only, no provider network."""
import json
from decimal import Decimal
from pathlib import Path
import pytest
from llm_execution.usage import CanonicalUsage, Pricing, estimate
from llm_execution.openai_provider import _usage
from test_m2_execution_evidence import setup
from llm_execution import LLMExecutor

pytestmark = pytest.mark.fast
ROOT = Path(__file__).resolve().parents[1]


def usage(uncached=11628, write=11625, read=0, output=2027, reasoning=923):
    return CanonicalUsage(input_total_tokens=uncached+read,input_uncached_tokens=uncached,
        input_cache_read_tokens=read,input_cache_write_tokens=write,output_total_tokens=output,
        output_reasoning_tokens=reasoning,output_visible_tokens=output-reasoning,input_partition='uncached_plus_read')


def pricing():
    return Pricing.model_validate_json((ROOT/'config/pricing/openai-gpt-5.6-sol-20261007.json').read_text())


def cost(u=None, **kwargs):
    return estimate(u or usage(),pricing(),provider='openai',model='gpt-5.6-sol',
        **{'actual_service_tier':'default','regional_processing':False,**kwargs})


def test_P1_premium():
    c=cost()
    assert c.amount==Decimal('0.098677') and c.completeness=='COMPLETE'
    assert c.ordinary_uncached_cost==Decimal('0.000012')
    assert c.cache_write_cost==Decimal('0.058125')
    assert c.cache_read_cost==0 and c.output_cost==Decimal('0.04054')
    assert c.regional_uplift==0


def test_P2_all_writes():
    assert cost(usage(100,100,0,0,0)).amount==Decimal('0.0005')


def test_P3_no_writes():
    assert cost(usage(100,0,0,0,0)).amount==Decimal('0.0004')


def test_P4_mixed():
    assert cost(usage(100,40,50,20,10)).amount==Decimal('0.00086')


def test_P5_invalid_subset():
    with pytest.raises(ValueError,match='cache.write.*uncached'):
        usage(10,11,0,0,0)
    assert _usage({'usage':{'input_tokens':10,'input_tokens_details':{'cached_tokens':0,'cache_write_tokens':11}}}) is None


def test_P6_reasoning_subset():
    assert cost(usage(100,0,0,80,60)).amount==cost(usage(100,0,0,80,0)).amount==Decimal('0.002')


@pytest.mark.parametrize('tier,n,expected,label',[
    ('default',271999,'1.088196','P7-below'),('default',272000,'1.0882','P7-at'),
    ('default',272001,'2.176308','P8-above'),('priority',272000,'2.1764','P9'),
    ('priority',272001,'4.352616','P10')])
def test_P7_P10_context(tier,n,expected,label):
    c=cost(usage(n,0,0,10,0),actual_service_tier=tier)
    assert c.amount==Decimal(expected)
    assert c.context_tier==('long' if n>272000 else 'short')


def test_P11_unknown_actual_tier():
    for tier in (None,'auto','scale','ultrafast','flex'):
        c=cost(actual_service_tier=tier)
        assert c.amount is None and c.completeness=='PARTIAL'


def test_P12_actual_not_requested():
    assert cost(requested_service_tier='priority',actual_service_tier='default').amount==Decimal('0.098677')
    assert cost(requested_service_tier='default',actual_service_tier='priority').amount==Decimal('0.197354')


def test_P13_regional():
    c=cost(regional_processing=True)
    assert c.regional_uplift==Decimal('0.0098677') and c.amount==Decimal('0.1085447')


def test_P14_unknown_region():
    c=cost(regional_processing=None)
    assert c.amount is None and c.completeness=='PARTIAL'
    assert 'regional_processing' in c.missing_dimensions


def test_P15_historical_telemetry(tmp_path):
    from llm_execution.evidence import parse_telemetry
    case,request,provider,_=setup(tmp_path)
    LLMExecutor(provider).execute(request,case)
    row=json.loads(next((case/'llm_attempts').rglob('telemetry.json')).read_text())
    row.pop('actual_service_tier',None);row.pop('requested_service_tier',None)
    record=parse_telemetry(row)
    assert record.actual_service_tier is None and record.requested_service_tier is None


def test_P16_anthropic_unchanged():
    from llm_execution.anthropic_provider import _usage as anthropic
    u=anthropic({'usage':{'input_tokens':10,'output_tokens':20,'cache_read_input_tokens':100,'cache_creation_input_tokens':40}}).canonical
    p=Pricing(snapshot_id='legacy',provider='anthropic',model='test',currency='USD',effective_date='2026-01-01',input_uncached_per_million=1,input_cache_read_per_million='.1',input_cache_write_per_million=2,output_per_million=1)
    c=estimate(u,p,provider='anthropic',model='test')
    assert c.amount==Decimal('.00012') and c.completeness=='COMPLETE'


@pytest.mark.parametrize('tier',['default','priority',None])
def test_P17_P18_tier_mapping_roundtrip(tmp_path,tier):
    from llm_execution.providers import ProviderResponse
    from llm_execution.evidence import parse_telemetry
    case,request,provider,fake=setup(tmp_path)
    fake.responses.outcomes[0].service_tier=tier
    LLMExecutor(provider).execute(request,case)
    response=ProviderResponse.model_validate_json(next((case/'llm_attempts').rglob('provider_response.json')).read_text())
    record=parse_telemetry(next((case/'llm_attempts').rglob('telemetry.json')).read_bytes())
    assert response.actual_service_tier==record.actual_service_tier==tier
    assert response.requested_service_tier is None and record.requested_service_tier is None
    assert 'service_tier' not in fake.responses.calls[0]
    assert parse_telemetry(record.model_dump_json())==record


def test_P19_call1r_saved_recalculation():
    assert cost(actual_service_tier=None,regional_processing=None).amount is None
    assert cost(actual_service_tier=None,regional_processing=None).completeness=='PARTIAL'
    assert [cost(actual_service_tier=t,regional_processing=r).amount for t in ('default','priority') for r in (False,True)]==list(map(Decimal,['.098677','.1085447','.197354','.2170894']))


def test_P20_no_native_object_or_untrusted_tier_leak(tmp_path):
    case,request,provider,fake=setup(tmp_path)
    fake.responses.outcomes[0].service_tier={'Authorization':'PRIVATE_SECRET'}
    LLMExecutor(provider).execute(request,case)
    text=next((case/'llm_attempts').rglob('telemetry.json')).read_text()
    assert 'PRIVATE_SECRET' not in text
    assert json.loads(text)['actual_service_tier'] is None


def test_missing_write_is_not_zero():
    c=cost(usage(write=None))
    assert c.amount is None and c.completeness=='PARTIAL'


def test_wrong_snapshot_and_no_usage_unknown():
    assert estimate(usage(),pricing(),provider='openai',model='other').completeness=='UNKNOWN'
    assert estimate(None,pricing(),provider='openai',model='gpt-5.6-sol').completeness=='UNKNOWN'


@pytest.mark.parametrize('field', ['input_uncached_tokens', 'input_cache_read_tokens',
                                  'input_cache_write_tokens', 'output_total_tokens'])
def test_anthropic_missing_buckets_keep_unknown(field):
    from llm_execution.anthropic_provider import _usage as anthropic
    u = anthropic({'usage': {'input_tokens': 10, 'output_tokens': 20,
                            'cache_read_input_tokens': 100, 'cache_creation_input_tokens': 40}}).canonical
    p = Pricing(snapshot_id='legacy', provider='anthropic', model='test', currency='USD',
                effective_date='2026-01-01', input_uncached_per_million=1,
                input_cache_read_per_million='.1', input_cache_write_per_million=2, output_per_million=1)
    c = estimate(u.model_copy(update={field: None}), p, provider='anthropic', model='test')
    assert c.amount is None and c.known_subtotal == 0 and c.completeness == 'UNKNOWN'


def test_eval_uses_observed_tier_but_does_not_invent_region(tmp_path):
    from types import SimpleNamespace
    from evals.evaluator import _attempt_costs
    case, request, provider, fake = setup(tmp_path)
    fake.responses.outcomes[0].service_tier = 'priority'
    fake.responses.outcomes[0].usage.input_tokens_details.cache_write_tokens = 40
    result = LLMExecutor(provider).execute(request, case)
    p = pricing().model_copy(update={'model': provider.model_name})
    c = _attempt_costs(case, request.request_id, [SimpleNamespace(attempt_id=result.attempt_id)], p)
    assert c.amount is None and c.completeness == 'PARTIAL'
    assert c.known_subtotal == Decimal('.004096')


def test_all_unknown_buckets_are_unknown():
    u = CanonicalUsage(input_partition='uncached_plus_read')
    c = cost(u)
    assert c.amount is None and c.completeness == 'UNKNOWN'



def test_empty_historical_usage_is_not_meaningful():
    p = Pricing(snapshot_id='historical', provider='openai', model='test', currency='USD',
                effective_date='2026-01-01', input_uncached_per_million=4, output_per_million=20)
    u = CanonicalUsage(input_partition='uncached_plus_read')
    assert estimate(u, p, provider='openai', model='test').completeness == 'UNKNOWN'



def test_historical_cost_does_not_acquire_new_estimator_version():
    from llm_execution.usage import Cost
    historical = Cost.model_validate({'amount': '.087052', 'known_subtotal': '.087052',
                                      'completeness': 'COMPLETE', 'currency': 'USD'})
    assert historical.estimator_version is None
    assert historical.amount == Decimal('.087052')
    assert cost().estimator_version == 'cache-subset-tier/v2'
