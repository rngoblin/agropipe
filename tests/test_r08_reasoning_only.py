"""R08-RONLY: synthetic history/keys, disposable state, no provider network."""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from server_boundary import reasoning_only as ro
from server_boundary.security import sha256_bytes, canonical_json_bytes
from server_boundary.store import AJobStore
from server_boundary.routes import RouteStore
from server_boundary.route_contracts import ExecutionRoute
from test_server_boundary import _job_and_response, A_SECRET, B_SECRET, A_KEY_ID, B_KEY_ID

pytestmark = pytest.mark.integration

@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    import socket
    def denied(*a, **k):
        pytest.fail('RONLY tests may not use network')
    monkeypatch.setattr(socket.socket, 'connect', denied)
    monkeypatch.setattr(socket, 'getaddrinfo', denied)

@pytest.fixture
def env(tmp_path, monkeypatch):
    # Build unrelated synthetic accepted history with the existing in-process
    # mock fixture; never read, alter or re-sign historical Call 1R artifacts.
    case, client, service, old, response = _job_and_response(tmp_path)
    client.accept_result(response, case)
    submitted = tmp_path/'synthetic-submitted.bin'
    result = tmp_path/'synthetic-result.bin'
    submitted.write_bytes(client.serialize_job(old)); result.write_bytes(response)
    monkeypatch.setattr(ro, 'ORIGIN_JOB_ID', old.job_id)
    monkeypatch.setattr(ro, 'ORIGIN_ENVELOPE_SHA256', sha256_bytes(submitted.read_bytes()))
    monkeypatch.setattr(ro, 'ORIGIN_RESULT_SHA256', sha256_bytes(response))
    monkeypatch.setattr(ro, 'ORIGIN_OUTPUT_SHA256', sha256_bytes((case/'extraction.json').read_bytes()))
    import geo, CROPCALC
    from reasoning.SCORE import score
    from artifact_contracts import load_extraction, validate_geo, validate_cropcalc
    from state_atomicity import pretty_json_bytes
    location=geo.resolve(case); location.update(geo.resolve_date(case))
    (case/'geo.json').write_bytes(pretty_json_bytes(validate_geo(location)))
    extraction=load_extraction(case/'extraction.json')
    calc=CROPCALC.calc(extraction); calc['vegetation']=CROPCALC.calc_vegetation(extraction,None,location)
    (case/'cropcalc.json').write_bytes(pretty_json_bytes(validate_cropcalc(calc)))
    (case/'score.json').write_bytes(pretty_json_bytes(score(extraction,case_dir=case)))
    route=ExecutionRoute.model_validate({
        'route_id':'r08-ronly-fixture','execution_profile_id':'r08-cost-profile-1',
        'release':'b'*40,
        'stages':[
            {'stage':'extraction','execution_profile_sha256':'sha256:d5708726c2b428ea3941460ff91c76ae0a38e23f07ce0588cfe279b80be02d1b','generation':{'max_output_tokens':16000,'timeout_seconds':310,'temperature':None}},
            {'stage':'reasoning','execution_profile_sha256':'sha256:08711712520a133a24be602ed60fe6fa76e825cba05f48145af4e1cfbaef37e0','generation':{'max_output_tokens':48000,'timeout_seconds':900,'temperature':None}}
        ]})
    routes=RouteStore(tmp_path/'routes.sqlite'); routes.install(route)
    now=datetime.now(timezone.utc)
    import shutil
    source=Path(ro.__file__).resolve().parent.parent
    runtime=tmp_path/'releases'/route.release
    files={}
    for name in ro.REQUIRED_SOURCE_FILES:
        p=runtime/name;p.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(source/name,p);files[name]=sha256_bytes(p.read_bytes())
    monkeypatch.setattr(ro,'_source_root',lambda:runtime)
    manifest=tmp_path/'deployment-acceptance.json'
    material=dict(schema_id='agro.r08-deployment-acceptance/v1',domain='agro.r08-deployment-acceptance',
        stage='reasoning',scope='isolated-r08-8445',signer_key_id=A_KEY_ID,
        source_release=route.release,source_files=files,
        source_manifest_sha256=sha256_bytes(canonical_json_bytes(files)),
        driver_sha256=files['server_boundary/reasoning_only.py'],route=route.model_dump(mode='json'),
        route_sha256=route.sha256,profile_id=route.execution_profile_id,
        reasoning_profile_sha256=ro.PROFILE_SHA256,compatibility=route.compatibility.model_dump(mode='json'))
    manifest.write_bytes(canonical_json_bytes(ro.seal_deployment_acceptance(material,A_SECRET)))
    kwargs=dict(case_dir=case, submitted_envelope=submitted, signed_result=result,
        a_keys={A_KEY_ID:A_SECRET}, b_keys={B_KEY_ID:B_SECRET}, route=route,
        signing_key_id=A_KEY_ID, signing_secret=A_SECRET, route_store=routes,
        deployment_manifest=manifest,expected_release=route.release)
    def driver(**extra):return ro.ReasoningOnlyDriver(**kwargs,**extra)
    before={str(p.relative_to(case)):p.read_bytes() for p in AJobStore(case).job_dir(old.job_id).rglob('*') if p.is_file()}
    return SimpleNamespace(case=case,old=old,driver=driver,now=now,route=route,routes=routes,
        before=before,submitted=submitted,result=result,kwargs=kwargs)

def authorize(e):
    return e.driver().authorize(operator='offline-test-owner',now=e.now,expires_at=e.now+timedelta(minutes=30))

def test_prepare_immutable_link_and_restart(env):
    auth=authorize(env); job=env.driver().prepare(now=env.now)
    assert job.stage.value=='reasoning' and job.route==env.route.binding('reasoning')
    assert env.driver().prepare(now=env.now+timedelta(seconds=1))==job
    binding=json.loads((AJobStore(env.case).job_dir(job.job_id)/'r08_ronly_binding.json').read_bytes())['material']
    assert binding['authorization_sha256']==auth['sha256']
    assert binding['request_checksum']==job.request_checksum
    assert binding['provenance']['job_id']==env.old.job_id
    assert binding['reasoning_input_manifest_hash']==auth['material']['request']['input_manifest_hash']
    assert env.before=={str(p.relative_to(env.case)):p.read_bytes() for p in AJobStore(env.case).job_dir(env.old.job_id).rglob('*') if p.is_file()}

@pytest.mark.parametrize('point',['after_job','after_binding','after_prepared'])
def test_prepare_crash_resume_same_identity(env,point):
    authorize(env)
    def crash(name):
        if name==point:raise KeyboardInterrupt(point)
    with pytest.raises(KeyboardInterrupt):env.driver(fault_hook=crash).prepare(now=env.now)
    job=env.driver().prepare(now=env.now)
    assert env.driver().prepare(now=env.now)==job
    assert len(list((env.case/'remote_jobs').glob('job_*')))==2

def test_route_transaction_crash_recovers(env):
    authorize(env)
    def crash(name):
        if name=='after_bind':raise KeyboardInterrupt(name)
    env.routes.fault_hook=crash
    with pytest.raises(KeyboardInterrupt):env.driver().prepare(now=env.now)
    env.routes.fault_hook=None
    assert env.driver().prepare(now=env.now)==env.driver().prepare(now=env.now)

def test_concurrent_prepare(env):
    authorize(env)
    with ThreadPoolExecutor(2) as pool:
        jobs=list(pool.map(lambda _:env.driver().prepare(now=env.now),range(2)))
    assert jobs[0]==jobs[1]

@pytest.mark.parametrize('file',['extraction.json','score.json','cropcalc.json','geo.json'])
def test_input_drift_rejected_before_job(env,file):
    authorize(env); p=env.case/file;p.write_bytes(p.read_bytes()+b' ')
    with pytest.raises((ValueError,ro.ReasoningOnlyError)):env.driver().prepare(now=env.now)
    assert len(list((env.case/'remote_jobs').glob('job_*')))==1

def test_history_tamper_and_expiry(env):
    authorize(env)
    with pytest.raises(ValueError):env.driver().prepare(now=env.now+timedelta(hours=1))
    env.result.write_bytes(env.result.read_bytes()+b' ')
    with pytest.raises(ValueError):env.driver().prepare(now=env.now)

@pytest.mark.parametrize('mutation',['stage','route','profile','generation'])
def test_signed_wrong_scope_fails_closed(env,mutation):
    auth=authorize(env); material=auth['material']
    if mutation=='stage':material['stage']='extraction'
    if mutation=='route':material['route']['route_id']='r08-route-1'
    if mutation=='profile':material['route']['execution_profile_sha256']='sha256:'+'0'*64
    if mutation=='generation':material['request']['generation']['max_output_tokens']=16
    # Even a correctly re-signed synthetic malformed scope is invalid.
    record=ro._seal(material,A_SECRET)
    (env.case/'r08_reasoning_only/authorization.json').write_bytes(canonical_json_bytes(record))
    with pytest.raises(ValueError):env.driver().prepare(now=env.now)

def test_driver_cannot_create_extraction_even_if_request_builder_is_compromised(env,monkeypatch):
    authorize(env)
    from llm_execution.stages import build_request
    extraction=build_request('extraction',env.case)
    monkeypatch.setattr(ro,'build_request',lambda *a,**k:extraction)
    calls=[]
    monkeypatch.setattr(ro.ServerAClient,'create_job',lambda *a,**k:calls.append(a))
    with pytest.raises(ValueError):env.driver().prepare(now=env.now)
    assert calls==[]

def test_driver_rejects_extraction_job_before_binding_or_transport(env,monkeypatch):
    authorize(env)
    monkeypatch.setattr(ro.ServerAClient,'create_job',lambda *a,**k:env.old)
    with pytest.raises(ValueError):env.driver().prepare(now=env.now)
    assert not (env.case/'r08_reasoning_only/prepared.json').exists()

@pytest.mark.parametrize('point',['after_intent','transport_crash','transport_timeout','returned_ambiguous'])
def test_never_resend_after_dispatch_boundary(env,point,monkeypatch):
    authorize(env); job=env.driver().prepare(now=env.now); sends=[]
    def crash(name):
        if point=='after_intent' and name=='after_intent':raise KeyboardInterrupt(name)
    class Transport:
        def send(self,raw):
            assert (env.case/'r08_reasoning_only/dispatch-intent.json').is_file()
            sends.append(raw)
            if point=='transport_crash':raise KeyboardInterrupt('process death')
            raise TimeoutError('ambiguous response loss')
    if point=='returned_ambiguous':
        def ambiguous(client,j,case,transport,**kw):
            try:transport.send(b'synthetic')
            except TimeoutError:pass
            return None
        monkeypatch.setattr(ro.ServerAClient,'run_remote',ambiguous)
        assert env.driver().dispatch(Transport(),now=env.now) is None
    else:
        with pytest.raises((KeyboardInterrupt,TimeoutError)):
            env.driver(fault_hook=crash).dispatch(Transport(),now=env.now)
    for _ in range(2):
        with pytest.raises(ro.DispatchConsumed):env.driver().dispatch(Transport(),now=env.now)
    assert len(sends)==(0 if point=='after_intent' else 1)
    assert env.driver().prepare(now=env.now)==job

def test_concurrent_dispatch_one_send(env):
    authorize(env);env.driver().prepare(now=env.now);sends=[]
    class Transport:
        def send(self,raw):sends.append(raw);raise TimeoutError()
    def run(_):
        try:env.driver().dispatch(Transport(),now=env.now)
        except (TimeoutError,ro.DispatchConsumed):pass
    with ThreadPoolExecutor(2) as pool:list(pool.map(run,range(2)))
    assert len(sends)==1

def test_missing_binding_and_foreign_job_state_fail_closed(env):
    authorize(env);job=env.driver().prepare(now=env.now)
    p=AJobStore(env.case).job_dir(job.job_id)/'r08_ronly_binding.json'
    p.unlink()
    with pytest.raises((ValueError,FileNotFoundError)):env.driver().prepare(now=env.now)
    class Transport:
        def send(self,raw):pytest.fail('missing binding must not send')
    with pytest.raises((ValueError,FileNotFoundError)):env.driver().dispatch(Transport(),now=env.now)


def test_historical_wrong_hmac_key_rejected(env):
    from server_boundary.errors import AuthenticationError
    kwargs=dict(env.kwargs);kwargs['b_keys']={B_KEY_ID:b'z'*32}
    with pytest.raises(AuthenticationError):ro.ReasoningOnlyDriver(**kwargs).inspect(at=env.now)
    assert not (env.case/'r08_reasoning_only/authorization.json').exists()


def test_authorization_signature_tamper_and_immutable_renewal(env):
    auth=authorize(env)
    with pytest.raises(ValueError):env.driver().authorize(operator='different-owner',now=env.now,expires_at=env.now+timedelta(minutes=30))
    auth['signature']='0'*64
    (env.case/'r08_reasoning_only/authorization.json').write_bytes(canonical_json_bytes(auth))
    with pytest.raises(ValueError):env.driver().prepare(now=env.now)


@pytest.mark.parametrize('state',['sent','unknown_ambiguous','running'])
def test_advanced_state_without_latch_cannot_send(env,state):
    from server_boundary.contracts import RemoteJobStatus
    authorize(env);job=env.driver().prepare(now=env.now)
    store=AJobStore(env.case);store.append_event(job.job_id,RemoteJobStatus.SENT)
    if state=='unknown_ambiguous':store.append_event(job.job_id,RemoteJobStatus.UNKNOWN_AMBIGUOUS)
    if state=='running':
        store.append_event(job.job_id,RemoteJobStatus.ACCEPTED_BY_B)
        store.append_event(job.job_id,RemoteJobStatus.RUNNING)
    class Transport:
        def send(self,raw):pytest.fail('advanced durable state must not send')
    with pytest.raises(ro.DispatchConsumed):env.driver().dispatch(Transport(),now=env.now)


def test_success_return_consumes_permission_too(env,monkeypatch):
    authorize(env);env.driver().prepare(now=env.now);sends=[]
    class Transport:
        def send(self,raw):sends.append(raw);return b'synthetic-response'
    # Only the transport/latch policy is under test here; existing boundary
    # suites independently verify signed response acceptance/publication.
    def success(client,job,case,transport,**kw):
        transport.send(client.serialize_job(job,now=env.now))
        return case/'reasoning.json'
    monkeypatch.setattr(ro.ServerAClient,'run_remote',success)
    assert env.driver().dispatch(Transport(),now=env.now)==env.case/'reasoning.json'
    with pytest.raises(ro.DispatchConsumed):env.driver().dispatch(Transport(),now=env.now)
    assert len(sends)==1


def test_intent_publication_failure_cannot_send(env,monkeypatch):
    authorize(env);env.driver().prepare(now=env.now)
    real=ro.write_json_exclusive
    def failure(path,payload):
        if path.name=='dispatch-intent.json':raise OSError('fsync unavailable')
        return real(path,payload)
    monkeypatch.setattr(ro,'write_json_exclusive',failure)
    class Transport:
        def send(self,raw):pytest.fail('uncommitted intent must not send')
    with pytest.raises(OSError):env.driver().dispatch(Transport(),now=env.now)


def test_driver_has_no_extraction_execution_or_transport_factory():
    import ast,inspect
    tree=ast.parse(inspect.getsource(ro))
    imports=[n.module or '' for n in ast.walk(tree) if isinstance(n,ast.ImportFrom)]
    assert not any('owner_test_e2e' in n or 'provider' in n or 'transport' in n for n in imports)
    stage_builds=[n for n in ast.walk(tree) if isinstance(n,ast.Call) and isinstance(n.func,ast.Name) and n.func.id=='build_request']
    assert stage_builds and all(isinstance(n.args[0],ast.Constant) and n.args[0].value=='reasoning' for n in stage_builds)


def test_orphan_state_cannot_issue_replacement_authorization(env):
    authorize(env);env.driver().prepare(now=env.now)
    (env.case/'r08_reasoning_only/authorization.json').unlink()
    with pytest.raises(ValueError):authorize(env)


def test_different_signer_cannot_authorize_pinned_history(env):
    kwargs=dict(env.kwargs)
    kwargs.update(signing_key_id='different-signer',signing_secret=b'x'*32,
                  a_keys={A_KEY_ID:A_SECRET,'different-signer':b'x'*32})
    with pytest.raises(ValueError):ro.ReasoningOnlyDriver(**kwargs).inspect(at=env.now)


def test_dispatch_cannot_send_extraction_even_with_signed_pointer(env):
    authorize(env);env.driver().prepare(now=env.now)
    pointer=env.case/'r08_reasoning_only/prepared.json'
    material=json.loads(pointer.read_bytes())['material'];material['job_id']=env.old.job_id
    pointer.write_bytes(canonical_json_bytes(ro._seal(material,A_SECRET)))
    class Transport:
        def send(self,raw):pytest.fail('Extraction transport is technically forbidden')
    with pytest.raises(ValueError):env.driver().dispatch(Transport(),now=env.now)
    assert not (env.case/'r08_reasoning_only/dispatch-intent.json').exists()


def test_uncertain_intent_durability_consumes_permission(env,monkeypatch):
    authorize(env);env.driver().prepare(now=env.now)
    real=ro.write_json_exclusive
    def uncertain(path,payload):
        real(path,payload)
        if path.name=='dispatch-intent.json':raise OSError('directory fsync uncertain')
    monkeypatch.setattr(ro,'write_json_exclusive',uncertain)
    class Transport:
        def send(self,raw):pytest.fail('uncertain durable intent must never send')
    with pytest.raises(OSError):env.driver().dispatch(Transport(),now=env.now)
    with pytest.raises(ro.DispatchConsumed):env.driver().dispatch(Transport(),now=env.now)
