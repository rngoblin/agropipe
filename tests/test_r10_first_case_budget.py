"""R10 offline admission and durable dispatch tests. All SDKs are in-memory fakes."""
from copy import deepcopy
from datetime import date, timedelta
from multiprocessing import get_context
from types import SimpleNamespace
import json
import sqlite3

import pytest

from server_boundary.first_case_budget import (
    BudgetClient, BudgetStop, CaseBudget, MODEL, INPUT_LIMIT, OUTPUTS,
    case_correlation, cost, payload_bound,
)

pytestmark = pytest.mark.fast
CASE = '2026-10-16_tuymazy_wheat_001'


def policy(tmp_path, limit=10_000_000):
    return CaseBudget.initialize(tmp_path/'budget.sqlite3', CASE,
        valid_until=(date.today()+timedelta(days=1)).isoformat(), limit_micro=limit)


def job(stage='extraction', suffix='a'):
    return SimpleNamespace(stage=SimpleNamespace(value=stage), correlation_id=case_correlation(CASE),
                           job_id='job_'+suffix*32, attempt_number=1)


def payload(stage='extraction'):
    content = [{'type':'text', 'text':'Synthetic offline fixture; not a real case.'}]
    if stage == 'extraction':
        content += [{'type':'image', 'source':{'type':'base64','media_type':'image/jpeg','data':'/9j/2Q=='}}]
    return dict(model=MODEL, system='synthetic prompt', messages=[{'role':'user','content':content}],
        max_tokens=OUTPUTS[stage], thinking={'type':'adaptive'},
        output_config={'effort':'low' if stage=='extraction' else 'high'})


def response(**usage):
    return SimpleNamespace(model=MODEL, stop_reason='end_turn', usage=SimpleNamespace(
        **dict({'input_tokens':1000,'output_tokens':100,'cache_read_input_tokens':0,
                'cache_creation_input_tokens':0}, **usage)))


class SDK:
    def __init__(self, value=None):
        self.value = value if value is not None else response()
        self.calls = []
        self.messages = self

    def with_options(self, **options):
        assert options['max_retries'] == 0
        return self

    def create(self, **kw):
        self.calls.append(deepcopy(kw))
        if isinstance(self.value, BaseException):
            raise self.value
        return self.value


def dispatch(ledger, j=None, p=None, sdk=None):
    sdk = sdk or SDK()
    BudgetClient(sdk, ledger, j or job()).with_options(timeout=10, max_retries=0).messages.create(**(p or payload()))
    return sdk


def test_normal_two_stages_restart_and_usage(tmp_path):
    ledger = policy(tmp_path)
    first = dispatch(ledger)
    ledger.finish(job(), True)
    # Re-open after process restart; no transient Python counter is authoritative.
    ledger = CaseBudget(ledger.path)
    second = dispatch(ledger, job('reasoning','b'), payload('reasoning'))
    ledger.finish(job('reasoning','b'), True)
    snap = ledger.snapshot()
    assert not snap['allowance']['stopped']
    assert [r['state'] for r in snap['stages']] == ['succeeded','succeeded']
    assert sum(r['actual_micro'] for r in snap['stages']) == 15000
    assert all(r['input_actual']==1000 and r['output_actual']==100 for r in snap['stages'])
    assert len(first.calls)==len(second.calls)==1
    assert first.calls[0] == payload()
    assert b'Synthetic offline' not in ledger.path.read_bytes()


def test_initial_reservation_covers_reasoning_maximum(tmp_path):
    ledger = policy(tmp_path, limit=2_200_000)
    sdk = SDK()
    with pytest.raises(BudgetStop, match='both stages'):
        dispatch(ledger, sdk=sdk)
    assert not sdk.calls and ledger.snapshot()['allowance']['stopped']
    assert cost(INPUT_LIMIT,16000)==1_400_000
    assert cost(INPUT_LIMIT,48000)==2_200_000


def test_input_limit_and_non_ascii_bytes(tmp_path):
    ledger = policy(tmp_path)
    p = payload();p['system']='я'*100000
    sdk=SDK()
    with pytest.raises(BudgetStop, match='200000'):
        dispatch(ledger,p=p,sdk=sdk)
    assert not sdk.calls


@pytest.mark.parametrize('change', ['tools','cache','model','output','effort','images','thinking','system'])
def test_unknown_billable_features_stop_before_send(tmp_path, change):
    ledger=policy(tmp_path);p=payload();sdk=SDK()
    if change=='tools': p['tools']=[]
    elif change=='cache': p['messages'][0]['content'][0]['cache_control']={'type':'ephemeral'}
    elif change=='model': p['model']='other'
    elif change=='output': p['max_tokens']=48000
    elif change=='effort': p['output_config']={'effort':'high'}
    elif change=='thinking': p['thinking']={'type':'disabled'}
    elif change=='system': p['system']=[]
    else: p['messages'][0]['content']*=6
    with pytest.raises(BudgetStop): dispatch(ledger,p=p,sdk=sdk)
    assert not sdk.calls


def test_insufficient_remaining_stops_before_reasoning(tmp_path):
    ledger=policy(tmp_path,limit=7_000_000)
    dispatch(ledger);ledger.finish(job(),True)
    # A persisted debit near the case ceiling, e.g. externally reconciled usage.
    # There is deliberately no production CLI to edit/reset this debit.
    with ledger.connect() as db:
        db.execute("UPDATE stages SET actual_micro=900000 WHERE stage='extraction'")
    sdk=SDK()
    with pytest.raises(BudgetStop,match='remaining'):
        dispatch(ledger,job('reasoning','b'),payload('reasoning'),sdk)
    assert not sdk.calls


@pytest.mark.parametrize('usage', [None, {}, {'input_tokens':None}, {'output_tokens':True},
    {'cache_creation_input_tokens':None}, {'cache_read_input_tokens':1}, {'input_tokens':200001}])
def test_unknown_or_invalid_usage_is_never_zero(tmp_path,usage):
    ledger=policy(tmp_path)
    value=response(**usage) if usage else SimpleNamespace(model=MODEL,stop_reason='end_turn',usage=usage)
    sdk=SDK(value)
    with pytest.raises(BudgetStop): dispatch(ledger,sdk=sdk)
    assert len(sdk.calls)==1
    ledger=CaseBudget(ledger.path)
    assert ledger.snapshot()['allowance']['stopped']
    second=SDK()
    with pytest.raises(BudgetStop): dispatch(ledger,job('reasoning','b'),payload('reasoning'),second)
    assert not second.calls


@pytest.mark.parametrize('outcome',[TimeoutError('synthetic timeout'),ConnectionError('synthetic loss'),RuntimeError('synthetic')])
def test_ambiguous_or_error_never_retries(tmp_path,outcome):
    ledger=policy(tmp_path);sdk=SDK(outcome)
    with pytest.raises(type(outcome)): dispatch(ledger,sdk=sdk)
    assert ledger.snapshot()['stages'][0]['state']=='reserved'
    with pytest.raises(BudgetStop): dispatch(CaseBudget(ledger.path),sdk=sdk)
    assert len(sdk.calls)==1


def test_crash_after_reservation_never_redispatches(tmp_path):
    ledger=policy(tmp_path)
    ledger.claim(job(),payload())  # crash before/after network send is indistinguishable
    reopened=CaseBudget(ledger.path);sdk=SDK()
    with pytest.raises(BudgetStop,match='reserved'): dispatch(reopened,sdk=sdk)
    assert not sdk.calls
    with pytest.raises(FileExistsError):
        CaseBudget.initialize(ledger.path,CASE,valid_until=(date.today()+timedelta(days=1)).isoformat())


def test_repeated_case_new_job_identity_still_cannot_pay_again(tmp_path):
    ledger=policy(tmp_path);dispatch(ledger);ledger.finish(job(),True)
    sdk=SDK()
    with pytest.raises(BudgetStop,match='reserved'): dispatch(ledger,job(suffix='c'),sdk=sdk)
    assert not sdk.calls


def test_reasoning_before_accepted_result_and_late_timeout(tmp_path):
    ledger=policy(tmp_path)
    ledger.claim(job(),payload())
    ledger.finish(job(),False)  # bounded provider wait expired; call may still run
    ledger.account(job(),response())  # late usage is accounting evidence only
    ledger.finish(job(),True)
    assert ledger.snapshot()['allowance']['stopped']
    with pytest.raises(BudgetStop): dispatch(ledger,job('reasoning','b'),payload('reasoning'))


def _contender(path, barrier, queue):
    ledger=CaseBudget(path)
    class SharedSDK(SDK):
        def create(self, **kw):
            queue.put('dispatch')
            return response()
    barrier.wait(timeout=15)
    try: dispatch(ledger,sdk=SharedSDK())
    except BudgetStop: pass
    queue.put('done')


def test_two_processes_cannot_double_dispatch(tmp_path):
    ledger=policy(tmp_path)
    ctx=get_context('spawn');barrier=ctx.Barrier(2);queue=ctx.Queue()
    processes=[ctx.Process(target=_contender,args=(ledger.path,barrier,queue)) for _ in range(2)]
    for p in processes:p.start()
    for p in processes:p.join(20);assert p.exitcode==0
    events=[queue.get(timeout=5) for _ in range(3)]
    assert events.count('dispatch')==1 and events.count('done')==2


def test_deleted_or_corrupt_ledger_never_creates_budget(tmp_path):
    ledger=policy(tmp_path);path=ledger.path;path.unlink()
    with pytest.raises(BudgetStop):CaseBudget(path)
    path.write_bytes(b'not a database')
    with pytest.raises(sqlite3.DatabaseError):CaseBudget(path)


def test_wrong_case_or_retry_refused(tmp_path):
    ledger=policy(tmp_path);j=job();j.attempt_number=2;sdk=SDK()
    with pytest.raises(BudgetStop):dispatch(ledger,j,sdk=sdk)
    assert not sdk.calls


def test_a_requires_matching_live_b_budget_and_only_one_eligible_case(tmp_path,monkeypatch):
    from server_boundary.first_case_budget import verify_budget_readiness
    from test_owner_workflow import _policy,_assembled,OWNER
    import owner_workflow as w
    ledger=policy(tmp_path)
    verify_budget_readiness(ledger.readiness(),CASE)
    for wrong in [None, {}, {**ledger.readiness(),'ready':False},
                  {**ledger.readiness(),'correlation_id':case_correlation('different-case')}]:
        with pytest.raises(BudgetStop):verify_budget_readiness(wrong,CASE)
    p=_policy(tmp_path)
    target=_assembled(p.cases_root,CASE);_assembled(p.cases_root,'another_case')
    monkeypatch.setenv('AGROPIPE_R10_CASE_ID',CASE)
    assert w.eligible_cases(p,{'cutoff_mtime_ns':0},owner_user_id=OWNER)==[target]
    import owner_test_e2e
    with pytest.raises(BudgetStop,match='not ready'):
        owner_test_e2e._verify_readiness(None,{},'unused')
    monkeypatch.setenv('AGROPIPE_R10_CASE_ID','')
    with pytest.raises(BudgetStop):w.eligible_cases(p,{'cutoff_mtime_ns':0},owner_user_id=OWNER)


def test_accounted_but_uncommitted_result_cannot_admit_reasoning(tmp_path):
    ledger=policy(tmp_path);dispatch(ledger)
    assert not ledger.readiness()['ready']
    with pytest.raises(BudgetStop,match='durably accounted'):
        dispatch(CaseBudget(ledger.path),job('reasoning','b'),payload('reasoning'))


def test_calculation_exception_and_sdk_retry_override_stop(tmp_path):
    ledger=policy(tmp_path);sdk=SDK();p=payload();p['system']='\ud800'
    with pytest.raises(UnicodeEncodeError):dispatch(ledger,p=p,sdk=sdk)
    assert not sdk.calls and ledger.snapshot()['allowance']['stopped']
    with pytest.raises(BudgetStop):BudgetClient(sdk,ledger,job()).with_options(max_retries=1)


def test_known_usage_preserved_on_truncation_and_unknown_never_zero(tmp_path):
    ledger=policy(tmp_path);value=response();value.stop_reason='max_tokens'
    with pytest.raises(BudgetStop):dispatch(ledger,sdk=SDK(value))
    row=ledger.snapshot()['stages'][0]
    assert row['actual_micro']==7500 and row['input_actual']==1000
    assert row['state']=='blocked'


def test_financial_safety_does_not_depend_on_local_input_estimate(tmp_path):
    # Extraction at the full model input ceiling can cost $5.40, then MUST stop.
    ledger=policy(tmp_path)
    with pytest.raises(BudgetStop):
        dispatch(ledger,sdk=SDK(response(input_tokens=1_000_000,output_tokens=16000)))
    first=ledger.snapshot()['stages'][0]
    assert first['actual_micro']==first['risk_micro']==5_400_000
    with pytest.raises(BudgetStop):dispatch(ledger,job('reasoning','b'),payload('reasoning'))


def test_reasoning_full_context_overrun_still_within_money_budget(tmp_path):
    ledger=policy(tmp_path)
    dispatch(ledger);ledger.finish(job(),True)
    with pytest.raises(BudgetStop):
        dispatch(ledger,job('reasoning','b'),payload('reasoning'),
            SDK(response(input_tokens=1_000_000,output_tokens=48000)))
    rows=ledger.snapshot()['stages']
    assert rows[1]['risk_micro']==6_200_000
    assert sum(row['actual_micro'] for row in rows)==6_207_500
    assert ledger.snapshot()['allowance']['stopped']


def test_route_profile_unchanged_and_real_server_b_dispatch(tmp_path):
    from dataclasses import replace
    from test_r06_routes import setup, RELEASE
    from test_server_boundary import _extraction_case
    from llm_execution.stages import build_request, hydrate_request
    from server_boundary.b_routes import BoundRoute, describe_route, profile_examples
    from server_boundary.routes import RouteStore
    from server_boundary.durable_store import SQLiteBJobStore
    from server_boundary.server_b import ServerBService
    from test_server_boundary import A_KEY_ID,A_SECRET,B_KEY_ID,B_SECRET

    store,client,service,routes,ready,providers=setup(tmp_path)
    provider=providers[1]
    provider.config=replace(provider.config,model=MODEL)
    for value in provider._client.messages.outcomes:
        value.model=MODEL;value.usage.cache_read_input_tokens=0
        output=json.loads(value.content[0].text)
        output['frames']=[frame for frame in output['frames'] if frame['file']!='frame.jpg']
        output['evidence_flags']['angles_count']=5
        output['media_meta']['photo_count']=5
        value.content[0].text=json.dumps(output,ensure_ascii=False)
    # Isolated synthetic route with production-equivalent token/effort settings.
    generations={s.stage.value:s.generation for s in routes[1].stages}
    route=describe_route('r10-test','r10-test',provider,profile_examples(generations),release=RELEASE)
    store.install(route)
    bound=BoundRoute(route,provider,True)
    store.switch(route.route_id,readiness=lambda r:bound.verify(release=RELEASE,database_schema=2),release=RELEASE)
    service.routes={route.route_id:bound}
    service.case_budget=policy(tmp_path)
    from intake_case_builder import solid_jpeg
    case=_extraction_case(tmp_path,CASE,photos=[(name,solid_jpeg((24,24),(10,20,30)))
        for name in ('paper.jpg','field.jpg','row.jpg','split.jpg','ruler.jpg')])
    request=build_request('extraction',case)
    clearance=client.approve_privacy_clearance(request,case,actor='offline-test')
    # Protection is intrinsic to this case, even if A loses its env setting.
    j=client.create_job(request,case,privacy_clearance_id=clearance.clearance_id)
    assert j.correlation_id == case_correlation(CASE)
    ledger=service.case_budget
    service.case_budget=None
    with pytest.raises(BudgetStop,match='requires a persistent'):
        service.handle(client.serialize_job(j))
    assert not provider._client.messages.calls
    service.case_budget=ledger
    result=service.handle(client.serialize_job(j))
    assert len(provider._client.messages.calls)==1
    assert service.case_budget.snapshot()['stages'][0]['state']=='succeeded'
    assert bound.route==route
    assert bound.verify(release=RELEASE,database_schema=2)==route.readiness()
    # A durable replay after B restart returns cached result, not a second SDK call.
    restarted=ServerBService(a_verification_keys={A_KEY_ID:A_SECRET},signing_key_id=B_KEY_ID,
        signing_secret=B_SECRET,temporary_root=tmp_path/'restart-tmp',
        state_store=SQLiteBJobStore(service.state_store.path),routes=service.routes,
        release=RELEASE,case_budget=CaseBudget(service.case_budget.path))
    assert restarted.handle(client.serialize_job(j))==result
    assert len(provider._client.messages.calls)==1
    assert client.create_job(request,case,privacy_clearance_id=clearance.clearance_id,budget_case_id=CASE)==j
    client.accept_result(result,case)
    # Restart between stages; actual reasoning job uses the same opaque case key.
    from pathlib import Path
    from test_anthropic_provider import _success
    root=Path(__file__).resolve().parents[1]
    for source,target in [('r09/score_kukuruza_zerno.json','score.json'),
                          ('cropcalc_kukuruza_zerno.json','cropcalc.json')]:
        (case/target).write_bytes((root/'fixtures'/source).read_bytes())
    reasoning=_success(json.loads((root/'fixtures/reasoning_kukuruza_zerno.json').read_text()))
    reasoning.model=MODEL;reasoning.usage.cache_read_input_tokens=0
    provider._client.messages.outcomes[1:]=[reasoning]
    rj=client.create_job(build_request('reasoning',case),case,budget_case_id=CASE)
    assert rj.correlation_id==j.correlation_id
    rr=restarted.handle(client.serialize_job(rj))
    assert len(provider._client.messages.calls)==2
    assert [row['state'] for row in restarted.case_budget.snapshot()['stages']]==['succeeded','succeeded']
    assert restarted.handle(client.serialize_job(rj))==rr
    assert len(provider._client.messages.calls)==2


def test_missing_env_cannot_disable_protected_case(monkeypatch):
    from server_boundary.first_case_budget import required_case, require_runtime_ledger
    import owner_test_e2e
    monkeypatch.delenv('AGROPIPE_R10_CASE_ID',raising=False)
    assert required_case(CASE)==CASE
    with pytest.raises(BudgetStop,match='not ready'):
        owner_test_e2e._verify_readiness(None,{},'unused',CASE)
    with pytest.raises(BudgetStop):required_case(CASE,'another-case')
    with pytest.raises(BudgetStop,match='requires a persistent'):
        require_runtime_ledger(8444,'anthropic',{'route':object()},None)
    require_runtime_ledger(8443,'mock',{},None)
    require_runtime_ledger(8445,'openai',{'route':object()},None)


@pytest.mark.parametrize('state',['reserved','accounted','succeeded'])
def test_reasoning_restart_never_redispatches_any_reserved_stage(tmp_path,state):
    ledger=policy(tmp_path)
    dispatch(ledger);ledger.finish(job(),True)
    j=job('reasoning','b');p=payload('reasoning')
    ledger.claim(j,p)
    if state in ('accounted','succeeded'):ledger.account(j,response())
    if state=='succeeded':ledger.finish(j,True)
    sdk=SDK()
    with pytest.raises(BudgetStop):dispatch(CaseBudget(ledger.path),j,p,sdk)
    assert not sdk.calls
