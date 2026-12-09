"""Offline deployment HOLD: no real SDK, customer data or delivery."""
import json
import sqlite3
from types import SimpleNamespace
import pytest
from server_boundary import deployment_readiness as d
from server_boundary.durable_store import SQLiteBJobStore
from server_boundary.test_authorization_budget import prepare_schema
from server_boundary.cost_accounting import AccountingLedger
from server_boundary.multi_case_budget import PilotBudgetStop
from test_production_policy import ledger, reserve, history, settle
from test_multi_case_budget import pricing
from test_v63_runtime import bound, ready_case, close

@pytest.fixture
def hold(monkeypatch):
    monkeypatch.setenv('AGROPIPE_DEPLOYMENT_FINANCIAL_HOLD','1')
    monkeypatch.setenv('AGROPIPE_DEPLOYMENT_HOLD_REASON','token_cost_bound_unverified')
    monkeypatch.setenv('AGROPIPE_V63_RUNTIME','1')

@pytest.fixture
def deployment(ledger,hold,tmp_path):
    prepare_schema(ledger.path)
    l=AccountingLedger(ledger.path,production=True)
    store=SQLiteBJobStore(tmp_path/'jobs.sqlite');store.initialize()
    def check(**overrides):
        try:budget=l.status(pricing_evidence=pricing())
        except PilotBudgetStop:budget={'ready':False}
        args=dict(infrastructure_ok=True,budget=budget,ledger=l,state_store=store)
        args.update(overrides)
        return d.describe(**args)
    return l,store,check

def test_known_hold_deployable_without_mutating_ledger(deployment):
    l,store,check=deployment;before=history(l.path)
    assert check()['state']==d.STATE
    assert check()['paid_dispatch_disabled'] is True
    assert history(l.path)==before
    assert not l.status(pricing_evidence=pricing())['ready']

@pytest.mark.parametrize('failure',['reason','flag','infrastructure','migration','pending','unknown_cost','budget','ready','runtime'])
def test_unknown_or_nonfinancial_failure_denied(deployment,monkeypatch,failure):
    l,store,check=deployment;kw={}
    if failure=='reason':monkeypatch.setenv('AGROPIPE_DEPLOYMENT_HOLD_REASON','unrecognized')
    elif failure=='flag':monkeypatch.setenv('AGROPIPE_DEPLOYMENT_FINANCIAL_HOLD','invalid')
    elif failure=='runtime':monkeypatch.setenv('AGROPIPE_V63_RUNTIME','0')
    elif failure=='infrastructure':kw['infrastructure_ok']=False
    elif failure=='migration':
        with l._db() as db:db.execute('DROP TRIGGER test_authorizations_immutable_update')
    else:
        b=l.status(pricing_evidence=pricing());b[{'pending':'unresolved_stages','unknown_cost':'unknown_cost_jobs','budget':'global_micro','ready':'ready'}[failure]]=True if failure=='ready' else 1
        kw['budget']=b
    assert check(**kw)['state']=='NOT_DEPLOYABLE'

def test_bound_cannot_override_hold_and_reservation_intact(ledger,bound,monkeypatch):
    l=AccountingLedger(ledger.path,production=True);r=reserve(l)
    monkeypatch.setenv('AGROPIPE_DEPLOYMENT_FINANCIAL_HOLD','1')
    monkeypatch.setenv('AGROPIPE_DEPLOYMENT_HOLD_REASON','owner_financial_hold')
    before=history(l.path)
    with pytest.raises(PilotBudgetStop,match='deployment_financial_hold'):reserve(l,'new')
    with pytest.raises(PilotBudgetStop,match='deployment_financial_hold'):l.mark_dispatch(job_id=r['job_id'],payload_sha256=r['payload_sha256'])
    assert history(l.path)==before
    assert l.status(pricing_evidence=pricing())['reserved_micro']==5_000_000

def test_reconciliation_remains_available(ledger,bound,monkeypatch):
    l=AccountingLedger(ledger.path,production=True);r=reserve(l)
    l.mark_dispatch(job_id=r['job_id'],payload_sha256=r['payload_sha256'])
    monkeypatch.setenv('AGROPIPE_DEPLOYMENT_FINANCIAL_HOLD','1')
    monkeypatch.setenv('AGROPIPE_DEPLOYMENT_HOLD_REASON','owner_financial_hold')
    l.settle(job_id=r['job_id'],input_tokens=1000,output_tokens=100,accepted=False)
    assert l.status(pricing_evidence=pricing())['spent_micro']==5996715+7500
    assert not l.status(pricing_evidence=pricing())['ready']

def test_paid_recovery_rejected_without_touching_records(hold):
    from server_boundary.reasoning_recovery_budget import RecoveryLedger
    r=object.__new__(RecoveryLedger)
    with pytest.raises(PilotBudgetStop,match='deployment_financial_hold'):
        r.mark_dispatch(job_id='synthetic',payload_sha256='b'*64)

def test_manual_review_no_automatic_delivery(hold,ready_case):
    case,_=ready_case
    assert close(case)['status']=='MANUAL_REVIEW'
    assert not (case/'APPROVED').exists() and not (case/'SEND_REQUESTED').exists()

def test_route_postcheck_failure_rolls_back_and_keeps_job_binding(tmp_path,hold):
    from test_r06_routes import setup,RELEASE
    store,client,service,routes,ready,providers=setup(tmp_path)
    job_id='job_'+'a'*32
    binding=store.bind(job_id,'extraction')
    old=store.status();audit=store.audit()
    def fail():raise ValueError('synthetic post-switch health failure')
    with pytest.raises(ValueError):store.switch(routes[1].route_id,readiness=ready,release=RELEASE,post_verify=fail)
    assert store.status()==old and store.audit()==audit and store.binding(job_id)==binding
    store.switch(routes[1].route_id,readiness=ready,release=RELEASE,post_verify=lambda: None)
    with pytest.raises(PilotBudgetStop):d.reject_paid_dispatch()
    assert store.binding(job_id)==binding

@pytest.mark.parametrize('failure',[None,'postcheck','route','timeout','reason'])
def test_real_cli_restricted_verification(tmp_path,monkeypatch,hold,failure):
    from test_r06_routes import setup,RELEASE
    from server_boundary.route_cli import main
    import owner_test_e2e as owner
    store,client,service,routes,ready,providers=setup(tmp_path)
    routes=[r.model_copy(update={'route_id':r.route_id+'-deployment', 'stages':tuple(s.model_copy(update={'generation':s.generation.model_copy(update={'temperature':None})}) for s in r.stages)}) for r in routes]
    for r in routes:store.install(r)
    ready=lambda r:r.readiness()
    def config(path,route_id=None):
        r=store.route(route_id)
        return SimpleNamespace(route_store_path=store.path,route=r,
            stage_max_output_tokens=lambda stage:r.for_stage(stage).generation.max_output_tokens,
            stage_timeout_seconds=lambda stage:r.for_stage(stage).generation.timeout_seconds,
            extraction_timeout_seconds=r.for_stage('extraction').generation.timeout_seconds,
            reasoning_timeout_seconds=r.for_stage('reasoning').generation.timeout_seconds,
            response_timeout_seconds=930,job_ttl_seconds=1200)
    response={'status':d.STATE,'release':RELEASE,'routes':{r.route_id:ready(r) for r in routes},
        'provider_timeout_seconds':900,'execution_timeout_seconds':920,
        'pilot_budget':{'ready':False},'deployment':{'state':d.STATE,'financial_hold':'owner_financial_hold',
        'paid_dispatch_disabled':True,'migration_ready':True,'quiescent':True}}
    if failure=='route':response['routes']={}
    if failure=='timeout':response['execution_timeout_seconds']=1
    if failure=='reason':response['deployment']['financial_hold']='unknown'
    calls=[]
    def health(kind):
        calls.append(kind)
        if failure=='postcheck' and len(calls)>1:raise ValueError('post-switch failure')
        return response
    monkeypatch.setattr(owner,'load_route_config',config)
    monkeypatch.setattr(owner,'_transport',lambda _:SimpleNamespace(health_status=health))
    if failure is None:d.verify(config(None,routes[1].route_id),response,RELEASE)
    old=store.status();audit=store.audit()
    args=['switch','--deployment-hold','--store',str(store.path),'--config','synthetic','--release',RELEASE,'--route',routes[1].route_id]
    assert main(args)==(0 if failure is None else 1)
    if failure is None:
        assert calls==['deployment','deployment']
        assert store.audit()[-1]['deployment']['financial_hold']=='owner_financial_hold'
    else:assert store.status()==old and store.audit()==audit
    with pytest.raises(PilotBudgetStop):d.reject_paid_dispatch()

def test_http_deployment_never_becomes_operational_ready(deployment,monkeypatch,reasoning_keys):
    from http.client import HTTPConnection
    from http.server import HTTPServer
    import threading
    from server_boundary import b_service
    from server_boundary.network_server import BoundaryApplication,BoundaryRequestHandler
    from server_boundary.limits import BoundaryLimits
    l,store,check=deployment
    budget=SimpleNamespace(ledger=l,readiness=lambda:l.status(pricing_evidence=pricing()))
    monkeypatch.setattr(b_service,'_runtime_readiness',lambda *a:dict(ok=True,database={'ok':True},directories='ready',free_bytes=1000000))
    limits=BoundaryLimits();config=SimpleNamespace(limits=limits,expected_release_sha='a'*40)
    routes={'test':SimpleNamespace(verify=lambda **k:dict(available=True,compatible=True))}
    app=BoundaryApplication(SimpleNamespace(state_store=store,provider=SimpleNamespace(provider_name='fake'),routes=routes),limits,
        readiness_check=lambda:b_service._routed_readiness(config,store,routes,pilot_budget=budget))
    server=HTTPServer(('127.0.0.1',0),BoundaryRequestHandler);server.application=app
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:
        for kind,code,status in [('deployment',200,d.STATE),('ready',503,'not_ready'),('live',200,'live')]:
            c=HTTPConnection(*server.server_address,timeout=3);c.request('GET','/health/'+kind);r=c.getresponse();v=json.loads(r.read());c.close()
            assert r.status==code and v['status']==status
    finally:server.shutdown();server.server_close();thread.join();app.close()
