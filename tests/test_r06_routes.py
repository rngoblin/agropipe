"""R06: only synthetic cases/keys/adapters and temporary durable stores."""
import ast
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pytest

from llm_execution import MockLLMProvider, RetryPolicy
from llm_execution.stages import build_request, hydrate_request
from server_boundary.durable_store import SQLiteBJobStore, BJobState
from server_boundary.server_a import ServerAClient
from server_boundary.server_b import ServerBService
from server_boundary.store import AJobStore
from test_server_boundary import (_extraction_case, _create_cleared_job, A_KEY_ID, A_SECRET,
    B_KEY_ID, B_SECRET)

pytestmark = pytest.mark.fast
RELEASE = 'a' * 40


def setup(tmp_path):
    from server_boundary.routes import RouteStore
    from server_boundary.b_routes import BoundRoute, describe_route
    from llm_execution.openai_provider import OpenAIProvider
    from llm_execution.anthropic_provider import AnthropicProvider
    from test_openai_provider import _FakeClient, _config, _success, _payload
    from test_anthropic_provider import _FakeClient as AC, _config as ac, _success as success
    providers = [OpenAIProvider(_config(), client=_FakeClient(*[_success(_payload('extraction_kukuruza_zerno.json')) for _ in range(8)])),
                 AnthropicProvider(ac(), client=AC(*[success(_payload('extraction_kukuruza_zerno.json')) for _ in range(8)]))]
    case = _extraction_case(tmp_path, 'profile_fixture')
    request = build_request('extraction', case)
    # Descriptors are exported by B, not reconstructed by A.
    from test_server_boundary import _reasoning_case
    reasoning = _reasoning_case(tmp_path, 'reasoning_profile_fixture')
    rr = build_request('reasoning', reasoning)
    examples = [(request, hydrate_request(request, case)), (rr, hydrate_request(rr, reasoning))]
    routes = [describe_route('route-' + str(i), 'profile-' + str(i), p, examples, release=RELEASE)
              for i, p in enumerate(providers)]
    store = RouteStore(tmp_path/'routes.sqlite')
    for route in routes:
        store.install(route)
    bound = {r.route_id: BoundRoute(r, p, credential_configured=True) for r, p in zip(routes, providers)}
    def readiness(route):
        return bound[route.route_id].verify(release=RELEASE, database_schema=2)
    store.switch(routes[0].route_id, readiness=readiness, release=RELEASE)
    client = ServerAClient(signing_key_id=A_KEY_ID, signing_secret=A_SECRET,
        b_verification_keys={B_KEY_ID:B_SECRET}, route_store=store)
    db = SQLiteBJobStore(tmp_path/'jobs.sqlite')
    service = ServerBService(a_verification_keys={A_KEY_ID:A_SECRET}, signing_key_id=B_KEY_ID,
        signing_secret=B_SECRET, temporary_root=tmp_path/'temporary', state_store=db,
        routes=bound, release=RELEASE)
    return store, client, service, routes, readiness, providers


def new_job(tmp_path, client, name):
    case = _extraction_case(tmp_path, name)
    job = _create_cleared_job(client, build_request('extraction', case), case)
    return case, job


def test_S1_A_provider_independent():
    import owner_test_e2e
    fields = owner_test_e2e.RouteConfig.__dataclass_fields__
    assert not {'expected_provider','expected_model','expected_reasoning_effort','expected_store'} & fields.keys()


def test_S2_S3_S6_S7_S10_S14_S18_roundtrip(tmp_path):
    from server_boundary.routes import RouteStore
    from server_boundary.contracts import parse_remote_result
    from server_boundary.security import verify_and_open_envelope
    store, client, service, routes, ready, providers = setup(tmp_path)
    ca, a = new_job(tmp_path, client, 'a')
    store.switch(routes[1].route_id, readiness=ready, release=RELEASE)
    # Recreating the same logical job after switch must return its original bytes.
    assert _create_cleared_job(client, build_request('extraction',ca), ca) == a
    cb, b = new_job(tmp_path, client, 'b')
    store = RouteStore(store.path)
    assert store.status()['current']['route_id'] == routes[1].route_id
    assert store.binding(a.job_id) == a.route
    assert store.binding(b.job_id) == b.route
    results = []
    for case, job in [(ca,a),(cb,b)]:
        if job == b:
            # Production pilot guard rejects legacy Anthropic jobs without a budget.
            # Authorized protocol1.3 success is covered by test_v31_integration.
            from server_boundary.first_case_budget import BudgetStop
            with pytest.raises(BudgetStop, match='no authorized budget identity'):
                service.handle(client.serialize_job(job))
            assert providers[1].calls == 0
            continue
        raw = service.handle(client.serialize_job(job))
        client.accept_result(raw,case)
        record = AJobStore(case).accepted_result(job.job_id)
        assert record.route == job.route
        telemetry = service.state_store.read_telemetry(job.job_id)
        assert telemetry[0].route_id == job.route.route_id
        assert telemetry[0].execution_profile_sha256 == job.route.execution_profile_sha256
        results.append(raw)
    store.switch(routes[0].route_id, readiness=ready, release=RELEASE)
    cc,c = new_job(tmp_path, client,'c')
    assert [j.route.route_id for j in [a,b,c]] == [r.route_id for r in [routes[0],routes[1],routes[0]]]
    third = service.handle(client.serialize_job(c))
    client.accept_result(third,cc)
    assert AJobStore(cc).accepted_result(c.job_id).route == c.route
    assert service.state_store.read_telemetry(c.job_id)[0].execution_profile_sha256 == c.route.execution_profile_sha256
    assert service.handle(client.serialize_job(a)) == results[0]
    assert len(store.audit()) == 3
    assert store.audit()[-1]['old_route_id'] == routes[1].route_id
    assert service.state_store.get(a.job_id).signed_result == results[0]
    assert providers[0].calls == 2 and providers[1].calls == 0


def test_S4_config_drift_rejected_before_dispatch(tmp_path):
    store,client,service,routes,ready,providers = setup(tmp_path)
    _,job = new_job(tmp_path,client,'drift')
    providers[0].config = replace(providers[0].config, max_output_tokens=17)
    with pytest.raises(Exception, match='profile'):
        service.handle(client.serialize_job(job))
    assert providers[0].calls == 0


def test_S5_wrong_signed_result_binding(tmp_path):
    from server_boundary.security import verify_and_open_envelope, calculate_result_checksum, sign_payload
    store,client,service,routes,ready,providers = setup(tmp_path)
    case,job = new_job(tmp_path,client,'wrong_result')
    raw = service.handle(client.serialize_job(job))
    payload = verify_and_open_envelope(raw,expected_direction='b_to_a',expected_payload_type='remote_result',keyring={B_KEY_ID:B_SECRET})
    payload['route']['execution_profile_sha256'] = 'sha256:'+'f'*64
    payload['result_checksum'] = calculate_result_checksum(payload)
    wrong = sign_payload(payload,direction='b_to_a',payload_type='remote_result',key_id=B_KEY_ID,secret=B_SECRET)
    with pytest.raises(Exception,match='route'):
        client.accept_result(wrong,case)
    assert AJobStore(case).accepted_result(job.job_id) is None


def test_S8_RUNNING_does_not_migrate(tmp_path):
    from threading import Event
    store,client,service,routes,ready,providers = setup(tmp_path)
    case,job = new_job(tmp_path,client,'running')
    started, proceed = Event(), Event()
    original = service._checkpoint
    def checkpoint(name,job):
        if name == 'after_running':
            started.set()
            assert proceed.wait(10)
    service._checkpoint = checkpoint
    with ThreadPoolExecutor() as pool:
        future = pool.submit(service.handle,client.serialize_job(job))
        assert started.wait(10)
        store.switch(routes[1].route_id,readiness=ready,release=RELEASE)
        _,second = new_job(tmp_path,client,'second')
        assert second.route.route_id == routes[1].route_id
        original_binding = store.binding(job.job_id)
        proceed.set()
        assert original_binding == job.route
        client.accept_result(future.result(),case)
    assert providers[0].calls == 1 and providers[1].calls == 0


def test_S9_S16_ambiguous_no_fallback(tmp_path):
    store,client,service,routes,ready,providers = setup(tmp_path)
    _,job = new_job(tmp_path,client,'ambiguous')
    now = datetime.now(timezone.utc)
    service.state_store.register(job,now)
    service.state_store.claim(job.job_id,job.request_checksum,'batt_test','worker_test',now)
    service.state_store.recover_running(now)
    store.switch(routes[1].route_id,readiness=ready,release=RELEASE)
    with pytest.raises(Exception,match='ambiguous'):
        service.handle(client.serialize_job(job))
    assert store.binding(job.job_id) == job.route
    assert all(p.calls == 0 for p in providers)
    assert service.state_store.get(job.job_id).state == BJobState.AMBIGUOUS


@pytest.mark.parametrize('failure',['digest','disabled','release','database','credential','missing','crash'])
def test_S11_S12_S13_switch_failure_atomic(tmp_path,failure):
    store,client,service,routes,ready,providers = setup(tmp_path)
    before = store.status(), store.audit()
    def invalid(route):
        result = ready(route)
        if failure == 'crash':
            return result
        if failure == 'missing':
            raise ValueError('missing profile')
        return {**result, failure: False, 'compatible':False}
    if failure == 'crash':
        def crash(name):
            if name == 'after_update':
                raise RuntimeError('synthetic crash')
        store.fault_hook = crash
    with pytest.raises(Exception):
        store.switch(routes[1].route_id,readiness=invalid,release=RELEASE)
    assert (store.status(),store.audit()) == before


def test_concurrent_binding_has_no_hybrid(tmp_path):
    store,client,service,routes,ready,providers = setup(tmp_path)
    def bind(i):
        return store.bind('job_'+f'{i:032x}','extraction')
    before = [bind(i) for i in range(2)]
    with ThreadPoolExecutor() as pool:
        fs = [pool.submit(bind,i) for i in range(2,22)]
        store.switch(routes[1].route_id,readiness=ready,release=RELEASE)
        values = [f.result() for f in fs]
    after = [bind(i) for i in range(22,24)]
    assert all(v.route_id == routes[0].route_id for v in before)
    assert all(v.route_id == routes[1].route_id for v in after)
    assert all(v in [r.binding('extraction') for r in routes] for v in values)


def test_S15_legacy_readable_never_rebound(tmp_path):
    from test_server_boundary import _components
    from server_boundary.contracts import parse_remote_job, parse_remote_result
    from server_boundary.security import verify_and_open_envelope
    old_client, old_service, _ = _components(tmp_path/'legacy')
    case,job = new_job(tmp_path,old_client,'legacy_case')
    old_bytes = AJobStore(case).job_dir(job.job_id).joinpath('remote_job.json').read_bytes()
    result = old_service.handle(old_client.serialize_job(job))
    old_client.accept_result(result,case)
    store,client,service,routes,ready,providers = setup(tmp_path/'routed')
    recovered = _create_cleared_job(client,build_request('extraction',case),case)
    assert recovered == job and not hasattr(recovered,'route')
    assert store.binding(job.job_id) is None
    assert AJobStore(case).job_dir(job.job_id).joinpath('remote_job.json').read_bytes() == old_bytes
    assert parse_remote_job(old_bytes) == job
    old_result = AJobStore(case).accepted_result(job.job_id)
    assert not hasattr(old_result,'route')
    with pytest.raises(Exception,match='legacy'):
        service.handle(client.serialize_job(job))
    assert all(p.calls == 0 for p in providers)


def test_signed_job_route_tampering_and_changed_route_replay(tmp_path):
    from server_boundary.contracts import parse_remote_job
    from server_boundary.security import calculate_job_checksum, canonical_json_bytes
    store,client,service,routes,ready,providers = setup(tmp_path)
    _,job = new_job(tmp_path,client,'tampered')
    signed = json.loads(client.serialize_job(job))
    signed['payload']['route']['route_id'] = routes[1].route_id
    with pytest.raises(Exception):
        service.handle(canonical_json_bytes(signed))
    service.handle(client.serialize_job(job))
    changed = job.model_dump(mode='json',by_alias=True)
    changed['route'] = routes[1].binding(job.stage).model_dump(mode='json')
    changed['request_checksum'] = calculate_job_checksum(changed)
    with pytest.raises(Exception):
        service.handle(client.serialize_job(parse_remote_job(changed)))
    assert providers[0].calls == 1 and providers[1].calls == 0


def test_restart_fresh_process_recovers_default_and_bindings(tmp_path):
    import subprocess,sys
    store,client,service,routes,ready,providers = setup(tmp_path)
    _,a = new_job(tmp_path,client,'restart_a')
    store.switch(routes[1].route_id,readiness=ready,release=RELEASE)
    _,b = new_job(tmp_path,client,'restart_b')
    code = '''import json,sys
from server_boundary.routes import RouteStore
s=RouteStore(sys.argv[1])
print(json.dumps([s.route().route_id,s.binding(sys.argv[2]).route_id,s.binding(sys.argv[3]).route_id]))
'''
    result = subprocess.run([sys.executable,'-B','-c',code,str(store.path),a.job_id,b.job_id],check=True,capture_output=True,text=True)
    assert json.loads(result.stdout) == [routes[1].route_id,routes[0].route_id,routes[1].route_id]


@pytest.mark.parametrize('point',['after_update','after_audit'])
def test_process_death_during_switch_rolls_back(tmp_path,point):
    import subprocess,sys
    store,client,service,routes,ready,providers = setup(tmp_path)
    before = store.status(),store.audit()
    code = '''import os,sys
from server_boundary.routes import RouteStore
s=RouteStore(sys.argv[1],fault_hook=lambda name:os._exit(71) if name==sys.argv[4] else None)
s.switch(sys.argv[2],readiness=lambda r:r.readiness(),release=sys.argv[3])
'''
    result = subprocess.run([sys.executable,'-B','-c',code,str(store.path),routes[1].route_id,RELEASE,point])
    assert result.returncode == 71
    assert (store.status(),store.audit()) == before


def test_disabled_route_missing_profile_and_immutable_definition(tmp_path):
    store,client,service,routes,ready,providers = setup(tmp_path)
    before = store.status(),store.audit()
    disabled = routes[1].model_copy(update={'route_id':'disabled','enabled':False})
    store.install(disabled)
    with pytest.raises(ValueError):
        store.switch('disabled',readiness=lambda r:r.readiness(),release=RELEASE)
    with pytest.raises(ValueError):
        store.switch('missing',readiness=ready,release=RELEASE)
    with pytest.raises(ValueError):
        store.install(routes[0].model_copy(update={'release':'b'*40}))
    assert (store.status(),store.audit()) == before


def test_B_missing_credential_and_wrong_sdk_configuration(tmp_path):
    from server_boundary.b_routes import BoundRoute
    store,client,service,routes,ready,providers = setup(tmp_path)
    before = store.status(),store.audit()
    missing = BoundRoute(routes[1],providers[1],False)
    with pytest.raises(ValueError,match='credential'):
        store.switch(routes[1].route_id,readiness=lambda r:missing.verify(release=RELEASE,database_schema=2),release=RELEASE)
    with pytest.raises(ValueError,match='database'):
        store.switch(routes[1].route_id,readiness=lambda r:service.routes[r.route_id].verify(release=RELEASE,database_schema=1),release=RELEASE)
    assert (store.status(),store.audit()) == before


def test_content_and_credentials_absent_from_route_state(tmp_path):
    store,client,service,routes,ready,providers = setup(tmp_path)
    secret = 'sk-test-PRIVATE_SENTINEL_DO_NOT_LOG'
    providers[0].config = replace(providers[0].config,api_key=secret)
    case,job = new_job(tmp_path,client,'privacy')
    service.handle(client.serialize_job(job))
    emitted = json.dumps([store.status(),store.audit(),job.route.model_dump(mode='json'),
        [t.model_dump(mode='json') for t in service.state_store.read_telemetry(job.job_id)]])
    for sentinel in [secret,case.name,'voice.txt','Authorization','hidden_reasoning_sentinel']:
        assert sentinel not in emitted
    assert 'api_key' not in emitted
    assert (store.path.stat().st_mode & 0o777) == 0o600


def test_route_cli_switch_verify_status_and_rollback(tmp_path,monkeypatch,capsys):
    from server_boundary.route_cli import main
    import owner_test_e2e
    from types import SimpleNamespace
    store,client,service,routes,ready,providers = setup(tmp_path)
    monkeypatch.setattr(owner_test_e2e,'load_route_config',lambda p,route_id=None:SimpleNamespace(
        route_store_path=store.path,route=store.route(route_id)))
    monkeypatch.setattr(owner_test_e2e,'_transport',lambda c:SimpleNamespace(health_status=lambda e:{'routes':{r.route_id:ready(r) for r in routes}}))
    monkeypatch.setattr(owner_test_e2e,'_verify_readiness',lambda *args:None)
    args=['--store',str(store.path),'--config',str(tmp_path/'synthetic.env'),'--release',RELEASE]
    assert main(['verify',*args,'--route',routes[1].route_id]) == 0
    assert store.route() == routes[0]
    assert main(['switch',*args,'--route',routes[1].route_id,'--dry-run']) == 0
    assert store.route() == routes[0]
    assert main(['switch',*args,'--route',routes[1].route_id]) == 0
    assert main(['switch',*args,'--route',routes[0].route_id,'--rollback']) == 0
    assert store.audit()[-1]['action'] == 'operator-rollback'
    assert main(['list','--store',str(store.path)]) == 0
    assert main(['status','--store',str(store.path)]) == 0
    assert main(['switch',*args,'--route','missing']) == 1
    assert 'credential' not in capsys.readouterr().out


def test_compatibility_versions_rejected():
    from server_boundary.route_contracts import Compatibility
    for key in Compatibility.model_fields:
        with pytest.raises(ValueError):
            Compatibility(**{key:'unsupported'})


def test_sqlite_v2_old_binary_refuses_without_downgrade(tmp_path):
    import sqlite3,subprocess,sys
    from contextlib import closing

    route_store,client,service,routes,ready,providers = setup(tmp_path)
    case,job = new_job(tmp_path,client,'old_reader_guard')
    signed_result = service.handle(client.serialize_job(job))
    store = service.state_store
    assert store.get(job.job_id).signed_result == signed_result
    assert store.read_telemetry(job.job_id)
    assert [provider.calls for provider in providers] == [1,0]

    def logical_snapshot(path):
        # Include all schema objects and every persisted row (including BLOB
        # results/telemetry and the separate route registry/bindings/audit).
        # Sorted SQL statements ignore row/statement order and WAL placement.
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
            db.execute('BEGIN')
            return {
                'user_version': db.execute('PRAGMA user_version').fetchone()[0],
                'integrity': db.execute('PRAGMA integrity_check').fetchone()[0],
                'dump': tuple(sorted(db.iterdump())),
            }

    before = logical_snapshot(store.path)
    routes_before = logical_snapshot(route_store.path)
    assert before['user_version'] == 2 and before['integrity'] == 'ok'
    assert routes_before['integrity'] == 'ok'
    with closing(sqlite3.connect(store.path.as_uri()+'?mode=ro',uri=True)) as db:
        assert db.execute('SELECT count(*) FROM jobs').fetchone()[0] == 1
        assert db.execute('SELECT count(*) FROM attempts').fetchone()[0] == 1
    # M2 preserves schema=2; pre-M2's declared reader schema=1 refuses it.
    code = '''import sys
from server_boundary.durable_store import SQLiteBJobStore
SQLiteBJobStore.SCHEMA_VERSION=1
print('OLD_READER_OPEN_ATTEMPT',flush=True)
SQLiteBJobStore(sys.argv[1]).initialize()
'''
    result = subprocess.run([sys.executable,'-B','-c',code,str(store.path)],
                            capture_output=True,text=True,timeout=10)
    assert result.returncode == 1
    assert result.stdout.strip() == 'OLD_READER_OPEN_ATTEMPT'
    assert ('ProtocolError: Server B database schema 2 is incompatible with '
            'runtime schema 1') in result.stderr
    after = logical_snapshot(store.path)
    assert after['user_version'] == 2 and after['integrity'] == 'ok'
    assert after == before
    assert logical_snapshot(route_store.path) == routes_before


def test_runtime_readiness_is_provider_blind(tmp_path,reasoning_keys):
    from types import SimpleNamespace
    from server_boundary.b_service import _routed_readiness
    from server_boundary.network_server import BoundaryApplication
    from server_boundary.limits import BoundaryLimits
    store,client,service,routes,ready,providers = setup(tmp_path)
    config = SimpleNamespace(provider_name='mock',temporary_root=service.temporary_root,
        database_path=service.state_store.path,minimum_free_bytes=0,execution_profile='default-mock',
        expected_release_sha=RELEASE,limits=BoundaryLimits())
    application = BoundaryApplication(service,config.limits,
        readiness_check=lambda:_routed_readiness(config,service.state_store,service.routes))
    try:
        value = application.readiness()
        assert value['ok'] and len(value['routes']) == 2
        assert not {'provider','model','reasoning_effort','store'} & value.keys()
    finally:
        application.close()


def test_B_catalog_preflight_is_local_and_checks_actual_pins(tmp_path,monkeypatch):
    from dataclasses import asdict
    import importlib.metadata
    from server_boundary.b_routes import load_catalog, describe_route, profile_examples
    from llm_execution.contracts import GenerationRequirements
    from llm_execution.openai_provider import OpenAIProvider, OPENAI_SDK_VERSION
    from test_openai_provider import _config
    pin = OPENAI_SDK_VERSION
    monkeypatch.setattr(importlib.metadata,'version',lambda name:pin)
    monkeypatch.setenv('OPENAI_API_KEY','sk-test-CATALOG_SECRET')
    config = _config(api_key=None,sdk_margin_seconds=10,max_concurrent_calls=1)
    generations = {name:GenerationRequirements() for name in ['extraction','reasoning']}
    route = describe_route('native-route','native-profile',OpenAIProvider(config),profile_examples(generations),release=RELEASE)
    body = asdict(config)
    body.pop('api_key')
    body['stage_generation'] = {name:{'max_output_tokens':config.max_output_tokens,'reasoning_effort':config.reasoning_effort} for name in generations}
    row = dict(route=route.model_dump(mode='json'),adapter='openai',sdk_version=pin,credential_env='OPENAI_API_KEY',config=body)
    path = tmp_path/'catalog.json'
    def write(value):
        path.write_text(json.dumps({'schema':'agro.b-route-catalog/v1.0','routes':[value]}))
        path.chmod(0o600)
    write(row)
    catalog = load_catalog(path,release=RELEASE)
    assert catalog[route.route_id].provider.calls == 0
    assert 'sk-test-CATALOG_SECRET' not in path.read_text()
    monkeypatch.setattr(importlib.metadata,'version',lambda name:'wrong')
    with pytest.raises(ValueError,match='SDK'):
        load_catalog(path,release=RELEASE)
    monkeypatch.setattr(importlib.metadata,'version',lambda name:pin)
    monkeypatch.delenv('OPENAI_API_KEY')
    with pytest.raises(ValueError,match='credential'):
        load_catalog(path,release=RELEASE)


def test_legacy_release_activation_refuses_routed_socket(tmp_path):
    from test_install_release import Server
    server = Server(tmp_path,installed=('openai',),keys=('openai',),enabled=())
    # The sandbox systemctl stub reads these state entries.
    for kind in ['enabled','active']:
        (server.state/kind/'agropipe-server-b-routes.socket').touch()
    before = server.snapshot()
    result = server.run(activate=True)
    assert result.returncode == 1
    assert 'Routed runtime' in result.stderr
    assert server.snapshot() == before


def test_binary_rollback_guard_refuses_active_scope_without_mutation(tmp_path):
    import subprocess
    source = Path('deploy/server-b/rollback_release.sh').read_text()
    block = source[source.index('# Route rollback'):source.index('previous="$(readlink')]
    # Executes the real guard, with only systemd replaced; no host paths are reached.
    code = 'systemctl() { return 0; }\n'+block+'\necho MUTATED\n'
    result = subprocess.run(['bash','-c',code],capture_output=True,text=True,cwd=tmp_path)
    assert result.returncode == 1
    assert 'Binary rollback refused' in result.stderr
    assert 'MUTATED' not in result.stdout
    assert list(tmp_path.iterdir()) == []


def test_generation_mismatch_and_wrong_digest_no_calls(tmp_path):
    from server_boundary.contracts import parse_remote_job
    from server_boundary.security import calculate_job_checksum
    store,client,service,routes,ready,providers = setup(tmp_path)
    for field in ['execution_profile_sha256','route_sha256','release']:
        _,job = new_job(tmp_path,client,'bad_'+field)
        data = job.model_dump(mode='json',by_alias=True)
        data['route'][field] = 'b'*40 if field=='release' else 'sha256:'+'b'*64
        data['request_checksum'] = calculate_job_checksum(data)
        with pytest.raises(Exception,match='route'):
            service.handle(client.serialize_job(parse_remote_job(data)))
    assert all(p.calls==0 for p in providers)


def test_job_binding_survives_crash_before_A_publication(tmp_path):
    store,client,service,routes,ready,providers = setup(tmp_path)
    def crash(name):
        if name=='after_bind':
            raise RuntimeError('before commit')
    store.fault_hook=crash
    with pytest.raises(RuntimeError):
        store.bind('job_'+'0'*32,'extraction')
    assert store.binding('job_'+'0'*32) is None
    store.fault_hook=None
    binding=store.bind('job_'+'0'*32,'extraction')
    store.switch(routes[1].route_id,readiness=ready,release=RELEASE)
    assert store.bind('job_'+'0'*32,'extraction') == binding


def test_full_B_restart_preserves_completed_and_ambiguous(tmp_path):
    store,client,service,routes,ready,providers = setup(tmp_path)
    case,done = new_job(tmp_path,client,'done_restart')
    original=service.handle(client.serialize_job(done))
    _,running = new_job(tmp_path,client,'running_restart')
    now=datetime.now(timezone.utc)
    service.state_store.register(running,now)
    service.state_store.claim(running.job_id,running.request_checksum,'batt_restart','worker_restart',now)
    store.switch(routes[1].route_id,readiness=ready,release=RELEASE)
    fresh=SQLiteBJobStore(service.state_store.path)
    fresh.initialize()
    fresh.recover_running(now)
    restarted=ServerBService(a_verification_keys={A_KEY_ID:A_SECRET},signing_key_id=B_KEY_ID,
        signing_secret=B_SECRET,temporary_root=tmp_path/'restarted',state_store=fresh,routes=service.routes,release=RELEASE)
    assert restarted.handle(client.serialize_job(done)) == original
    with pytest.raises(Exception,match='ambiguous'):
        restarted.handle(client.serialize_job(running))
    assert providers[0].calls == 1 and providers[1].calls == 0
    assert fresh.read_telemetry(done.job_id)[0].route_id == done.route.route_id


@pytest.mark.parametrize('index',[0,1])
def test_both_routed_adapters_reasoning_preserves_evidence(tmp_path,index,reasoning_keys):
    from test_server_boundary import _reasoning_case
    from test_openai_provider import _success,_payload
    from test_anthropic_provider import _success as a_success
    store,client,service,routes,ready,providers=setup(tmp_path)
    store.switch(routes[index].route_id,readiness=ready,release=RELEASE)
    payload=_payload('reasoning_kukuruza_zerno.json')
    provider=providers[index]
    if index==0:
        provider._client.responses.outcomes[:]=[_success(payload)]
    else:
        provider._client.messages.outcomes[:]=[a_success(payload)]
    case=_reasoning_case(tmp_path,'reasoning_bound_'+str(index))
    job=client.create_job(build_request('reasoning',case),case)
    if index == 1:
        from server_boundary.first_case_budget import BudgetStop
        with pytest.raises(BudgetStop, match='no authorized budget identity'):
            service.handle(client.serialize_job(job))
        assert provider.calls == 0
        return
    result=service.handle(client.serialize_job(job))
    client.accept_result(result,case)
    record=AJobStore(case).accepted_result(job.job_id)
    assert record.route==job.route
    assert record.status.value=='succeeded'
    assert provider.calls==1
    assert service.state_store.read_telemetry(job.job_id)[0].execution_profile_sha256==job.route.execution_profile_sha256


def test_new_jobs_use_default_within_pre_authorized_catalog(tmp_path):
    store,client,service,routes,ready,providers=setup(tmp_path)
    client.authorized_routes=tuple(routes)
    _,a=new_job(tmp_path,client,'authorized_a')
    store.switch(routes[1].route_id,readiness=ready,release=RELEASE)
    _,b=new_job(tmp_path,client,'authorized_b')
    assert a.route==routes[0].binding('extraction')
    assert b.route==routes[1].binding('extraction')
    client.authorized_routes=(routes[0],)
    with pytest.raises(ValueError,match='authorization'):
        new_job(tmp_path,client,'unapproved_default')


def test_owner_workflow_switch_between_stages(tmp_path,monkeypatch,reasoning_keys):
    import test_owner_test_e2e as owner_tests
    from server_boundary.routes import RouteStore
    from server_boundary.b_routes import BoundRoute
    original_config=owner_tests._configuration
    holder={}
    def configuration(*args,**kwargs):
        config,hmac=original_config(*args,**kwargs)
        store=RouteStore(config.parent/'routes.sqlite')
        reserve=owner_tests._test_route('anthropic')
        store.install(reserve)
        holder.update(store=store,reserve=reserve)
        return config,hmac
    monkeypatch.setattr(owner_tests,'_configuration',configuration)
    original=ServerBService.handle
    seen=[]
    def handle(self,serialized,**kwargs):
        job=self._open_job(serialized,now=None,content=False)[0]
        seen.append((job.stage.value,job.route.route_id))
        reserve=holder['reserve']
        self.routes[reserve.route_id]=BoundRoute(reserve,self.provider,True)
        result=original(self,serialized,**kwargs)
        if job.stage.value=='extraction':
            holder['store'].switch(reserve.route_id,readiness=lambda r:self.routes[r.route_id].verify(
                release=owner_tests.RELEASE,database_schema=2),release=owner_tests.RELEASE)
        return result
    monkeypatch.setattr(ServerBService,'handle',handle)
    # Existing complete intake/authorization/publication/exact-approval/delivery test.
    owner_tests.test_autonomous_owner_workflow_mock_replay_reaches_dashboard_delivery_sent(tmp_path,monkeypatch,reasoning_keys)
    assert seen==[('extraction','route-primary'),('reasoning','route-reserve')]
