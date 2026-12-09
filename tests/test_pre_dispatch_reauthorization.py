from datetime import date,datetime,timedelta,timezone
from dataclasses import replace
import json,sqlite3
from types import SimpleNamespace
import pytest
import owner_test_e2e as e
import owner_workflow_state as ws
import pre_dispatch_reauthorization as r
from server_boundary.pre_dispatch_evidence import attest,sign,ReauthorizationStop
from server_boundary.durable_store import SQLiteBJobStore
from server_boundary.multi_case_budget import PilotLedger
from server_boundary.routes import RouteStore
from test_owner_test_e2e import _case,_configuration,_trust,OPERATOR,RELEASE

@pytest.fixture
def setup(tmp_path,monkeypatch):
    case=_case(tmp_path);config_path,hmac=_configuration(tmp_path);_trust(monkeypatch,case.parent)
    ws.initialize(case,policy_version='owner-bound-test-auto/v1.0',release=RELEASE)
    prepared=e.prepare(case.name,OPERATOR,config_path);oldconfig=e.load_route_config(config_path);keys=e.load_signing_material(hmac)
    req=e._request(oldconfig,e.StageName.EXTRACTION,case);e._client(keys).approve_owner_test_automated_clearance(req,case,actor=OPERATOR)
    e.authorize(case.name,OPERATOR,expected_case_revision=prepared['case_revision'],expected_bundle_sha256=prepared['bundle_sha256'],config_path=config_path)
    ws.set_blocked(case,category='NetworkTransportError',detail='synthetic readiness failure')
    oldbytes=(case/e.AUTHORIZATION_FILENAME).read_bytes();old=json.loads(oldbytes)
    newrelease='b'*40;route=oldconfig.route.model_copy(update={'release':newrelease,'route_id':'new-route'})
    RouteStore(oldconfig.route_store_path).install(route)
    newconfig=replace(oldconfig,expected_release=newrelease,route=route)
    monkeypatch.setattr(e,'load_route_config',lambda *a,**kw:newconfig)
    monkeypatch.setattr(e,'_release_head',lambda:newrelease)
    monkeypatch.setattr(r.owner_workflow,'load_policy',lambda:SimpleNamespace(enabled=False))
    jobs=tmp_path/'jobs.sqlite';SQLiteBJobStore(jobs).initialize()
    ledger=PilotLedger.initialize(tmp_path/'ledger.sqlite',per_case_micro=5_000_000,global_micro=30_000_000,valid_until=(date.today()+timedelta(days=1)).isoformat(),owner_decision_sha256='a'*64)
    bkid,bkey=next(iter(keys.b_keys.items()))
    def proof():return attest(jobs_path=jobs,ledger_path=ledger.path,case_id=case.name,previous_sha256=r.file_hash(case/e.AUTHORIZATION_FILENAME),authorized_at=old['authorized_at'],release=newrelease,route_sha256=route.sha256,key_id=bkid,key=bkey)
    decision=dict(action='reauthorize_only',case_id=case.name,previous_sha256=r.file_hash(case/e.AUTHORIZATION_FILENAME),new_release=newrelease,route_sha256=route.sha256,owner_approval_sha256='sha256:'+'c'*64)
    return SimpleNamespace(case=case,config=config_path,old=old,oldbytes=oldbytes,keys=keys,route=route,jobs=jobs,ledger=ledger,proof=proof,decision=decision,newconfig=newconfig)

def prepare(x):return r.prepare(x.case.name,OPERATOR,config_path=x.config,owner_decision=x.decision,b_attestation=x.proof())

def test_idempotent_signed_append_only_and_no_dispatch(setup,monkeypatch):
    x=setup;monkeypatch.setattr(e,'run',lambda *a,**kw:pytest.fail('preparation dispatched'))
    first=prepare(x);second=prepare(x)
    assert first==second and first['dispatch_authorized'] is False
    assert (x.case/e.AUTHORIZATION_FILENAME).read_bytes()==x.oldbytes
    assert not (x.case/r.CLAIM).exists()
    assert first['previous_sha256']==r.file_hash(x.case/e.AUTHORIZATION_FILENAME)
    assert first['new_authorization']['application_release']=='b'*40
    e._validate_authorization(x.case,first['new_authorization'],x.keys,execution_profile=x.newconfig.execution_profile)
    with pytest.raises(ReauthorizationStop):r.execute(x.case.name,OPERATOR,config_path=x.config,owner_decision=x.decision,b_attestation=x.proof())
    assert not (x.case/r.CLAIM).exists()

@pytest.mark.parametrize('failure',['signature','route','active','owner','source','proof','reservation','job','attempt'])
def test_fail_closed(setup,monkeypatch,failure):
    x=setup
    if failure=='signature':
        old=dict(x.old,signature='hmac-sha256:'+'0'*64);(x.case/e.AUTHORIZATION_FILENAME).write_text(json.dumps(old))
    if failure=='route':
        bad=x.route.model_copy(update={'execution_profile_id':'wrong'})
        monkeypatch.setattr(e,'load_route_config',lambda *a,**kw:replace(x.newconfig,route=bad))
    if failure=='active':monkeypatch.setattr(r.owner_workflow,'load_policy',lambda:SimpleNamespace(enabled=True))
    if failure=='owner':x.decision['owner_approval_sha256']=''
    if failure=='source':(x.case/'intake.md').write_text('changed material')
    if failure=='reservation':
        with sqlite3.connect(x.ledger.path) as db:db.execute("INSERT INTO cases VALUES (?,?,?,?,?)",('other','a'*64,0,1,'ACTIVE'))
    if failure in {'job','attempt'}:
        now=datetime.now(timezone.utc).isoformat()
        with sqlite3.connect(x.jobs) as db:
            db.execute("INSERT INTO jobs(job_id,idempotency_key,request_checksum,stage,state,created_at,updated_at,expires_at) VALUES (?,?,?,?,?,?,?,?)",('job_existing','key','checksum','extraction','failed',now,now,now))
            if failure=='attempt':
                old='2020-01-01T00:00:00+00:00';db.execute('UPDATE jobs SET created_at=?,updated_at=?',(old,old))
                db.execute('INSERT INTO attempts(attempt_reference,job_id,state,started_at,finished_at) VALUES (?,?,?,?,?)',('attempt','job_existing','failed',now,now))
    with pytest.raises(Exception):
        proof=x.proof()
        if failure=='proof':proof['no_jobs_or_attempts']=False
        r.prepare(x.case.name,OPERATOR,config_path=x.config,owner_decision=x.decision,b_attestation=proof)
    assert not (x.case/r.FILENAME).exists()

def test_explicit_execution_claim_is_once_only(setup,monkeypatch):
    x=setup;record=prepare(x);calls=[]
    def runner(*args,**kwargs):
        r.validate_execution(x.case,x.newconfig,x.keys,kwargs['pre_dispatch_reauthorization']);calls.append(1);return {'fake':'no provider'}
    monkeypatch.setattr(e,'run',runner)
    decision={**x.decision,'action':'dispatch_once','previous_sha256':r.digest(record)}
    assert r.execute(x.case.name,OPERATOR,config_path=x.config,owner_decision=decision,b_attestation=x.proof())=={'fake':'no provider'}
    with pytest.raises(Exception):r.execute(x.case.name,OPERATOR,config_path=x.config,owner_decision=decision,b_attestation=x.proof())
    assert calls==[1]
    assert (x.case/e.AUTHORIZATION_FILENAME).read_bytes()==x.oldbytes

def test_stale_proof_and_rollback_release_rejected(setup,monkeypatch):
    x=setup;record=prepare(x)
    proof=x.proof();material={k:v for k,v in proof.items() if k!='signature'}
    material['issued_at']=(datetime.now(timezone.utc)-timedelta(seconds=61)).isoformat()
    key=x.keys.b_keys[material['key_id']];stale=sign(material,key)
    with pytest.raises(ReauthorizationStop,match='stale'):
        r.prepare(x.case.name,OPERATOR,config_path=x.config,owner_decision=x.decision,b_attestation=stale)
    monkeypatch.setattr(e,'_release_head',lambda:RELEASE)
    with pytest.raises(ReauthorizationStop,match='release'):
        r.prepare(x.case.name,OPERATOR,config_path=x.config,owner_decision=x.decision,b_attestation=x.proof())
    assert (x.case/e.AUTHORIZATION_FILENAME).read_bytes()==x.oldbytes
    assert json.loads((x.case/r.FILENAME).read_text())==record


def test_configured_b_attestation_uses_service_identity(setup, monkeypatch):
    from server_boundary import b_service, b_routes, release
    from server_boundary import pre_dispatch_evidence as evidence
    x=setup;key_id,key=next(iter(x.keys.b_keys.items()))
    config=SimpleNamespace(port=8444,limits=SimpleNamespace(max_concurrent_jobs=1,max_pending_jobs=0),
        release_manifest=x.case/'manifest',expected_release_sha=x.newconfig.expected_release,
        database_path=x.jobs,signing_key_id=key_id,signing_secret=key)
    monkeypatch.setattr(b_service,'_runtime_config',lambda:config)
    monkeypatch.setattr(b_service,'_absolute_path',lambda name:x.ledger.path if name=='AGROPIPE_PILOT_BUDGET_DB' else x.case/'catalog')
    checked=[]
    monkeypatch.setattr(release,'load_release_identity',lambda path,sha:checked.append(sha))
    monkeypatch.setattr(b_routes,'load_catalog',lambda *a,**kw:{x.route.route_id:SimpleNamespace(route=x.route,verify=lambda **kw:checked.append(kw))})
    result=evidence.configured_attestation(case_id=x.case.name,previous_sha256=x.decision['previous_sha256'],authorized_at=x.old['authorized_at'],route_id=x.route.route_id)
    assert result['release']==x.newconfig.expected_release and len(checked)==2
    assert evidence.verify(result,x.keys.b_keys)['no_jobs_or_attempts'] is True
    config.port=8443
    with pytest.raises(ReauthorizationStop,match='isolated'):
        evidence.configured_attestation(case_id=x.case.name,previous_sha256=x.decision['previous_sha256'],authorized_at=x.old['authorized_at'],route_id=x.route.route_id)
