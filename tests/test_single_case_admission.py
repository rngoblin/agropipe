"""Exact-case admission: synthetic data, no provider/network calls."""
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace as NS
from concurrent.futures import ThreadPoolExecutor
import sqlite3
import pytest
from server_boundary import test_authorization_budget as scopes
from server_boundary.cost_accounting import AccountingLedger
from server_boundary.multi_case_budget import PilotBudgetStop
from test_production_policy import ledger, history
from test_multi_case_budget import payload

CASE='2026-11-17_001'
IDENTITY='b'*64

def policy():
    now=datetime.now(timezone.utc)
    return dict(kind=scopes.SINGLE_CASE_KIND,provider='anthropic',model='claude-opus-5',case_id=CASE,
      sender_sha256=IDENTITY,release='a'*40,extraction_bundle_sha256='sha256:'+'c'*64,
      privacy_clearance_sha256='sha256:'+'d'*64,reserve_micro=12000000,ceiling_micro=15000000,
      global_micro=300000000,input_token_ceiling=1000000,output_caps={'extraction':16000,'reasoning':48000},
      input_micro=5,output_micro=25,rate_basis='owner-approved-standard-rate-assumption',
      rate_evidence_sha256='sha256:'+'e'*64,approved_at=now.isoformat(),expires_at=(now+timedelta(hours=1)).isoformat())

def enroll(l, p=None):
    scopes.authorize_single_case(l.path,authorization_id='single_case',owner_decision_sha256='f'*64,scope=p or policy())

@pytest.fixture
def single(ledger,monkeypatch):
    scopes.prepare_schema(ledger.path)
    scopes.prepare_single_case_schema(ledger.path)
    monkeypatch.setenv('AGROPIPE_V63_RUNTIME','1')
    monkeypatch.setenv('AGROPIPE_DEPLOYMENT_FINANCIAL_HOLD','1')
    monkeypatch.setenv('AGROPIPE_DEPLOYMENT_HOLD_REASON','token_cost_bound_unverified')
    enroll(ledger)
    return AccountingLedger(ledger.path,production=True)

def reserve(l,stage='extraction'):
    j=NS(job_id='single_'+stage,pilot_case_id=CASE,pilot_sender_commitment='sha256:'+IDENTITY,
      stage=NS(value=stage),request_checksum='sha256:'+'1'*64,created_at=datetime.now(timezone.utc),
      attempt_number=1,route=NS(release='a'*40),outbound_bundle=NS(bundle_sha256='sha256:'+'c'*64),
      privacy_clearance=NS(clearance_sha256='sha256:'+'d'*64))
    scopes.bind_job(l,j,already_registered=False)
    return l.reserve(case_id=CASE,identity_sha256=IDENTITY,stage=stage,job_id=j.job_id,payload=payload(stage),pricing_evidence={})

def totals(l):
    with l._db() as db:return scopes.balance(db,'single_case')

def dispatch(l,r):l.mark_dispatch(job_id=r['job_id'],payload_sha256=r['payload_sha256'])

def test_migration_preserves_old_grants_and_history(ledger):
    scopes.prepare_schema(ledger.path)
    scopes.authorize(ledger.path,authorization_id='old',owner_decision_sha256='e'*64,cases={'auth_test_old':IDENTITY})
    before=history(ledger.path)
    scopes.prepare_single_case_schema(ledger.path);scopes.prepare_single_case_schema(ledger.path)
    after=history(ledger.path)
    for key,value in before.items():
        assert ([(tuple(r[:4])) for r in after[key]] if key=='test_authorizations' else after[key])==value
    with ledger._db() as db:
        assert list(db.execute('PRAGMA foreign_key_check'))==[]
        assert db.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
        assert scopes.balance(db,'old')['ceiling_micro']==10000000

def test_complete_two_stage_reservation_and_reconciliation(single):
    r=reserve(single);assert totals(single)['reserved_micro']==12000000
    dispatch(single,r)
    single.settle(job_id=r['job_id'],input_tokens=1000000,output_tokens=16000,accepted=True)
    assert totals(single)['spent_micro']==5400000
    assert totals(single)['reserved_micro']==6600000
    r=reserve(AccountingLedger(single.path,production=True),'reasoning');dispatch(single,r)
    single.settle(job_id=r['job_id'],input_tokens=1000000,output_tokens=48000,accepted=True)
    assert totals(single)['spent_micro']==11600000 and totals(single)['reserved_micro']==0
    with pytest.raises(PilotBudgetStop):reserve(single)
    with single._db() as db:assert db.execute("SELECT spent_micro FROM cases WHERE case_id='history'").fetchone()[0]==5996715

@pytest.mark.parametrize('unknown',[True,False])
def test_timeout_unknown_restart_never_retries(single,unknown):
    r=reserve(single);dispatch(single,r)
    if unknown:single.settle(job_id=r['job_id'],input_tokens=0,output_tokens=0,accepted=False,usage_unknown=True)
    else:single.ambiguous(job_id=r['job_id'],reason='synthetic timeout')
    restarted=AccountingLedger(single.path,production=True)
    assert totals(restarted)['reserved_micro']==12000000
    with pytest.raises(PilotBudgetStop):dispatch(restarted,r)
    with pytest.raises(PilotBudgetStop):reserve(restarted,'reasoning')

def test_concurrent_duplicate_only_one_reservation(single):
    def attempt(_):
        try:reserve(AccountingLedger(single.path,production=True));return 1
        except PilotBudgetStop:return 0
    with ThreadPoolExecutor(2) as pool:assert sum(pool.map(attempt,range(2)))==1
    assert totals(single)['reserved_micro']==12000000

def test_other_cases_and_reauthorization_rejected(single):
    with pytest.raises(PilotBudgetStop):single.scoped_admission('ordinary')
    with pytest.raises(PilotBudgetStop):enroll(single)
    assert totals(single)['reserved_micro']==0

def test_global_exhaustion_atomic(single):
    with single._db() as db:
        db.execute("INSERT INTO cases VALUES('other',?,290000000,0,'COMPLETE')",(IDENTITY,));db.commit()
    with pytest.raises(PilotBudgetStop):reserve(single)
    assert totals(single)['reserved_micro']==0

@pytest.mark.parametrize('key,value',[('reserve_micro',15000000),('ceiling_micro',30000000),('model','different'),('input_micro',4)])
def test_policy_cannot_silently_change(key,value):
    p=policy();p[key]=value
    with pytest.raises(PilotBudgetStop):scopes.validate_single_case(p)


def test_sender_after_header_is_redacted_without_losing_diagnostic_text():
    from server_boundary.privacy import sanitize_intake
    raw='обращение: 17.11.2026\nтип: обращение\n\nкультура: пшеница\nотправитель: Алексей\nсимптом: пожелтение листьев\n'
    clean,_=sanitize_intake(raw.encode(),CASE)
    assert 'Алексей' not in clean.decode()
    assert 'пожелтение листьев' in clean.decode()

def test_scope_never_claims_global_deployment_ready(single,tmp_path):
    from server_boundary.deployment_readiness import describe
    from server_boundary.durable_store import SQLiteBJobStore
    store=SQLiteBJobStore(tmp_path/'jobs.sqlite');store.initialize()
    budget=single.status(pricing_evidence={})
    assert budget['single_case_admission']['ready'] and not budget['ready']
    d=describe(infrastructure_ok=True,budget=budget,ledger=single,state_store=store)
    assert d['state']=='NOT_DEPLOYABLE' and d['paid_dispatch_disabled'] is False

def test_interrupted_reservation_atomic(single):
    with single._db() as db:
        db.execute("CREATE TRIGGER interrupt BEFORE INSERT ON audit WHEN NEW.event='SINGLE_CASE_SCOPE' BEGIN SELECT RAISE(ABORT,'synthetic'); END");db.commit()
    with pytest.raises(sqlite3.IntegrityError):reserve(single)
    assert totals(single)['reserved_micro']==0
    with single._db() as db:assert db.execute('SELECT count(*) FROM stages').fetchone()[0]==0


def test_expired_authorization_denies_dispatch_but_preserves_reservation(single,monkeypatch):
    r=reserve(single)
    original=scopes.validate_single_case
    def expired(scope,*,check_time=True):
        if check_time:raise PilotBudgetStop('expired')
        return original(scope,check_time=False)
    monkeypatch.setattr(scopes,'validate_single_case',expired)
    with pytest.raises(PilotBudgetStop):dispatch(single,r)
    assert totals(single)['reserved_micro']==12000000

def test_signed_extraction_scope_with_fake_provider(tmp_path,monkeypatch,reasoning_keys):
    import hmac,hashlib,json
    from intake_case_builder import build_intake_case,solid_jpeg
    from llm_execution.stages import build_request
    from server_boundary.b_routes import BoundRoute,describe_route,profile_examples
    from server_boundary.route_contracts import Compatibility
    from server_boundary.multi_case_budget import PilotLedger,RoutedPilotBudget
    from server_boundary.cost_accounting import prepare_schema
    from server_boundary.production_policy import migrate
    from test_r06_routes import setup,RELEASE
    from test_multi_case_budget import pricing
    store,client,service,routes,ready,providers=setup(tmp_path)
    provider=providers[1]
    from dataclasses import replace
    from test_anthropic_provider import _success
    from pathlib import Path
    provider.config=replace(provider.config,model='claude-opus-5')
    extraction=json.loads((Path(__file__).resolve().parents[1]/'fixtures/extraction_kukuruza_zerno.json').read_text())
    extraction['frames']=[f for f in extraction['frames'] if f['file']!='frame.jpg']
    extraction['evidence_flags']['angles_count']=5;extraction['media_meta']['photo_count']=5
    response=_success(extraction);response.model='claude-opus-5';response.usage.cache_read_input_tokens=0
    provider._client.messages.outcomes=[response]
    route=describe_route('single-case','single-case',provider,
        profile_examples({s.stage.value:s.generation for s in routes[1].stages}),
        release=RELEASE,compatibility=Compatibility(job_protocol='1.3'))
    store.install(route);bound=BoundRoute(route,provider,True)
    store.switch(route.route_id,readiness=lambda r:bound.verify(release=RELEASE,database_schema=2),release=RELEASE)
    service.routes={route.route_id:bound}
    private=tmp_path/'private';private.mkdir(mode=0o700)
    from datetime import date
    l=PilotLedger.initialize(private/'ledger.sqlite',per_case_micro=5000000,global_micro=30000000,
        valid_until=(date.today()+timedelta(days=1)).isoformat(),owner_decision_sha256='a'*64)
    prepare_schema(l.path);migrate(l.path,owner_decision_sha256='a'*64,expected_spent_micro=0)
    scopes.prepare_schema(l.path);scopes.prepare_single_case_schema(l.path)
    case=build_intake_case(tmp_path/'cases',CASE,photos=[(n,solid_jpeg((24,24),(10,20,30))) for n in ('paper.jpg','field.jpg','row.jpg','split.jpg','ruler.jpg')],
        files={'intake.md':'max_user_id: 900000001\nкультура: кукуруза\n'})
    from state_atomicity import atomic_write_json
    from case_state import OPERATOR_METADATA_SCHEMA
    atomic_write_json(case/'operator_metadata.json',{'schema':OPERATOR_METADATA_SCHEMA,'classification':'test',
        'classified_at':'2026-11-17T00:00:00+00:00','classified_by':'offline'},expected_sha256=None)
    request=build_request('extraction',case)
    clearance=client.approve_privacy_clearance(request,case,actor='offline')
    p=policy();p.update(sender_sha256=hmac.new(client.signing_secret,b'agro.pilot.sender/v1:900000001',hashlib.sha256).hexdigest(),
        extraction_bundle_sha256=clearance.bundle_sha256,privacy_clearance_sha256=clearance.public_proof.clearance_sha256)
    enroll(l,p)
    monkeypatch.setenv('AGROPIPE_COST_ACCOUNTING_MODE','production-v1')
    monkeypatch.setenv('AGROPIPE_V63_RUNTIME','1')
    monkeypatch.setenv('AGROPIPE_DEPLOYMENT_FINANCIAL_HOLD','1')
    monkeypatch.setenv('AGROPIPE_DEPLOYMENT_HOLD_REASON','token_cost_bound_unverified')
    monkeypatch.setenv('AGROPIPE_PILOT_SENDER_IDS','900000001')
    evidence=private/'pricing.json';evidence.write_text(json.dumps(pricing()));evidence.chmod(0o600)
    service.pilot_budget=RoutedPilotBudget(l.path,evidence,'a'*64)
    job=client.create_job(request,case,privacy_clearance_id=clearance.clearance_id,pilot_case_id=CASE)
    raw=service.handle(client.serialize_job(job));result=client.accept_result(raw,case)
    assert result.is_file()
    assert service.handle(client.serialize_job(job))==raw
    assert totals(AccountingLedger(l.path,production=True))['reserved_micro']>6000000
