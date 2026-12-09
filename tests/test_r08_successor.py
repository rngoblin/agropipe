"""Scratch successor issuance: synthetic authority, no production or network."""
from datetime import timedelta
import pytest
from test_r08_reasoning_only import env
from test_r08_supersession import ceremony
from test_r08_scope_migration import migration

pytestmark=pytest.mark.integration

@pytest.fixture
def issuer(migration,monkeypatch,tmp_path):
    from types import SimpleNamespace as NS
    from server_boundary import reasoning_successor as su
    x=migration;x.finish()
    # Real B factory with synthetic guard/environment/profile evidence only.
    import copy
    from server_boundary import b_routes
    catalog=tmp_path/'synthetic-catalog.json';catalog.write_text('{}')
    policy=copy.deepcopy(x.c.plan['material']['b_paths']['runtime'])
    policy.update(release=x.c.e.route.release,config_files={str(catalog):su.sha256_bytes(catalog.read_bytes())})
    monkeypatch.setattr(b_routes,'verify_offline_catalog',lambda *a,**k:x.c.e.route)
    x.b=x.m.store_b(x.chain,a_keys=x.a.a_keys,b_keys=x.a.b_keys,key_id=x.c.bid,secret=x.c.bkey,
        current_manifest=x.args['target'],source_root=su.ro._source_root(),catalog_path=catalog,runtime_policy=policy)
    a=su.AIssuer(x.c.e.driver(),x.a);b=su.BIssuer(x.b)
    now=x.c.now+timedelta(seconds=1)
    def auth(**kw):
        args=dict(operator='scratch explicit live authority',action='scratch-action',now=now,expires_at=now+timedelta(minutes=30),cost_cap_usd='2.00')
        return a.authorization(**dict(args,**kw))
    def consume(record=None):
        nonce='scratch-successor-challenge-'+'n'*32
        observation=x.b.observe(nonce=nonce,now=now,target=x.args['target'])
        return a.consume(record or auth(),observation=observation,nonce=nonce,now=now)
    def finish():return a.publish(b.reserve(consume(),now=now),now=now)
    return NS(x=x,su=su,a=a,b=b,now=now,auth=auth,consume=consume,finish=finish)

def test_complete_issuance_is_one_slot_and_no_execution(issuer):
    i=issuer;done=i.finish();job=i.a.prepared(now=i.now)
    assert job.stage.value=='reasoning' and job.attempt_number==1 and not job.ordered_media
    assert job.job_id!=i.x.c.job.job_id
    assert i.a.publish(i.b.reserve(i.a.consumed(),now=i.now),now=i.now)==done
    assert i.a.prepared(now=i.now)==job
    assert not (i.a.root/'dispatch-intent.json').exists()
    with pytest.raises(ValueError):i.x.resolve()
    with pytest.raises(ValueError):i.x.c.e.driver().dispatch(object(),now=i.now)

def test_different_authority_does_not_choose_identity(issuer):
    i=issuer;a=i.auth();b=i.auth(action='another',now=i.now+timedelta(seconds=1))
    assert a['material']['successor_id']==b['material']['successor_id']
    i.consume(a)
    with pytest.raises(ValueError):i.a.consume(b,observation={},nonce='x'*32,now=i.now)

@pytest.mark.parametrize('field',['stage','scope','profile_sha256','a_input_manifest_hash','provenance_sha256','release'])
def test_authenticated_wrong_scope_rejected(issuer,field):
    i=issuer;auth=i.auth();auth['material']['scope'][field]='wrong'
    auth=i.su.seal('authorization',auth['material'],i.x.a.key_id,i.x.a.secret)
    with pytest.raises((ValueError,KeyError)):i.consume(auth)

@pytest.mark.parametrize('point',['consume_file_fsync','consume_dir_fsync','b_ack_file_fsync','b_ack_dir_fsync','job_directory','job_mapping','job_request','job_snapshot','job_event','job_dir_fsync','route_binding','binding_file_fsync','binding_dir_fsync','complete_file_fsync','complete_dir_fsync','authorization_file_fsync','authorization_dir_fsync','job_mapping_file_fsync','job_mapping_dir_fsync','job_request_file_fsync','job_request_dir_fsync','job_snapshot_file_fsync','job_snapshot_dir_fsync','job_event_file_fsync','job_event_dir_fsync'])
def test_crash_resume_exact_identity(issuer,point):
    i=issuer;auth=i.auth()
    def crash(name):
        if name==point:raise KeyboardInterrupt(point)
    i.a.hook=i.b.hook=crash
    with pytest.raises(KeyboardInterrupt):i.a.publish(i.b.reserve(i.consume(auth),now=i.now),now=i.now)
    i.a.hook=i.b.hook=None
    consumed=i.a.resume(now=i.now);reserved=i.b.reserve(consumed,now=i.now)
    done=i.a.publish(reserved,now=i.now)
    assert i.a.prepared(now=i.now).job_id==auth['material']['successor_id']
    assert done==i.a.publish(reserved,now=i.now)


def test_fresh_authorization_binds_canonical_persisted_bundle(issuer):
    i=issuer;auth=i.auth();old=i.x.c.job
    assert auth['material']['inspection']['bundle_sha256']==old.outbound_bundle.bundle_sha256
    assert auth['material']['inspection']['request']['created_at']!=i.x.c.e.now.isoformat()
    assert i.finish()

@pytest.mark.parametrize('seconds',[-1,959])
def test_expired_or_short_permission_rejected(issuer,seconds):
    i=issuer;auth=i.auth(expires_at=i.now+timedelta(seconds=seconds))
    with pytest.raises(ValueError):i.consume(auth)
    assert not i.a.consume_path.exists()

def test_partial_ack_not_execution_and_generic_apis_closed(issuer):
    i=issuer;consumed=i.consume();i.b.reserve(consumed,now=i.now)
    with pytest.raises((ValueError,FileNotFoundError)):i.a.prepared(now=i.now)
    i.a.publish(i.b.reserve(consumed,now=i.now),now=i.now)
    job=i.a.prepared(now=i.now);client=i.x.c.e.driver()._client()
    from server_boundary.reasoning_only import LLMRequest
    request=LLMRequest.model_validate(consumed['material']['plan']['request'])
    for fn in [lambda:client.create_job(request,i.x.c.e.case),lambda:client.run_remote(job,i.x.c.e.case,object(),now=i.now),lambda:client.reconcile_remote(job,i.x.c.e.case,object(),now=i.now),lambda:client.cancel_remote(job,i.x.c.e.case,object(),now=i.now)]:
        with pytest.raises(ValueError):fn()

@pytest.mark.parametrize('point',['dispatch_intent_file_fsync','dispatch_intent_dir_fsync','transport_launch_file_fsync','transport_launch_dir_fsync','timeout','death'])
def test_successor_transport_claim_and_crash_never_resend(issuer,point):
    i=issuer;i.finish();sends=[]
    def hook(name):
        if name==point:raise KeyboardInterrupt(point)
    i.a.hook=hook
    class Transport:
        def send(self,data):
            sends.append(data)
            if point=='death':raise KeyboardInterrupt()
            raise TimeoutError()
    with pytest.raises((KeyboardInterrupt,TimeoutError)):
        i.a.driver.dispatch_successor(i.a,Transport(),now=i.now)
    i.a.hook=None
    with pytest.raises(ValueError):i.a.driver.dispatch_successor(i.a,Transport(),now=i.now)
    job=i.a.prepared(now=i.now)
    with pytest.raises(ValueError):i.a.driver._client().run_remote(job,i.a.driver.case,Transport(),now=i.now)
    assert len(sends)==(1 if point in ['death','timeout'] else 0)

def test_B_complete_admission_and_extraction_denial(issuer,tmp_path,monkeypatch):
    import runpy
    from pathlib import Path
    i=issuer;done=i.finish();job=i.a.prepared(now=i.now)
    mod=runpy.run_path(str(Path(__file__).resolve().parents[1]/'deploy/server-b/one_job_guard.py'))
    spec=dict(successor_complete=done,release=job.route.release,expires_at=job.expires_at.isoformat(),job_id=job.job_id,
              request_checksum=job.request_checksum,route_binding=job.route.model_dump(mode='json'),
              profile_sha256=job.route.execution_profile_sha256,b_input_manifest_hash=done['material']['consume']['material']['authorization']['material']['scope']['b_input_manifest_hash'])
    state=tmp_path/'execution-ledger';state.mkdir()
    scope=mod['Scope'](spec,state,clock=lambda:i.now,a_keys=i.x.a.a_keys,b_keys=i.x.a.b_keys)
    with scope.admission():scope.job(job)
    with pytest.raises((ValueError,RuntimeError)):scope.job(i.x.c.e.old)
    from server_boundary.reasoning_successor import require_b_context
    with pytest.raises(ValueError):require_b_context(job)
    # A valid completed slot alone cannot enter a provider or the SDK.
    with pytest.raises((ValueError,RuntimeError)):scope.provider(object(),object(),{})
    with pytest.raises((ValueError,RuntimeError)):scope.native(object(),{},lambda:pytest.fail('SDK reached'))


def test_generic_B_context_cannot_be_fabricated_from_job_alone(issuer):
    i=issuer;i.finish();job=i.a.prepared(now=i.now)
    with pytest.raises(ValueError):
        with i.su.b_request(job):i.su.require_b_context(job)


def test_unknown_job_file_holds_before_dispatch(issuer):
    i=issuer;i.finish();job=i.a.prepared(now=i.now)
    (i.a.driver.case/'remote_jobs'/job.job_id/'unknown.json').write_text('{}')
    with pytest.raises(ValueError):i.a.prepared(now=i.now)


def test_future_authenticated_B_ack_is_rejected_by_B_boundary(issuer):
    i=issuer;done=i.finish();ack=done['material']['ack']
    ack['material']['at']=(i.now+timedelta(hours=1)).isoformat()
    ack=i.su.seal('ack',ack['material'],i.x.b.key_id,i.x.b.secret)
    done['material']['ack']=ack
    binding=done['material']['binding'];binding['material']['ack_sha256']=ack['sha256']
    done['material']['binding']=i.su.seal('binding',binding['material'],i.x.a.key_id,i.x.a.secret)
    done=i.su.seal('complete',done['material'],i.x.a.key_id,i.x.a.secret)
    from llm_execution.storage import canonical_json_bytes
    i.b.path.write_bytes(canonical_json_bytes(ack))
    with pytest.raises(ValueError):i.su.verify_b_completion(done,a_keys=i.x.a.a_keys,b_keys=i.x.a.b_keys,now=i.now,source_root=i.su.ro._source_root())


def test_concurrent_identical_issuance_and_different_action(issuer):
    from concurrent.futures import ThreadPoolExecutor
    i=issuer;auth=i.auth();other=i.auth(action='second-action')
    nonce='fresh-concurrent-'+'x'*32
    observation=i.x.b.observe(nonce=nonce,now=i.now,target=i.x.args['target'])
    def issue(_):
        c=i.a.consume(auth,observation=observation,nonce=nonce,now=i.now)
        return i.a.publish(i.b.reserve(c,now=i.now),now=i.now)
    with ThreadPoolExecutor(3) as pool:results=list(pool.map(issue,range(3)))
    assert results[0]==results[1]==results[2]
    with pytest.raises(ValueError):i.a.consume(other,observation=observation,nonce=nonce,now=i.now)
    assert len(list((i.a.driver.case/'remote_jobs').glob('job_*')))==3

@pytest.mark.parametrize('where',['chain','scope','plan','authorization','b_view','target'])
def test_corrupted_consume_never_repairs_or_reserves(issuer,where):
    import copy
    i=issuer;record=i.consume();bad=copy.deepcopy(record)
    if where=='chain':bad['material']['chain'].pop('complete')
    else:bad['material'][where]={}
    bad=i.su.seal('consume',bad['material'],i.x.a.key_id,i.x.a.secret)
    with pytest.raises((ValueError,KeyError)):i.b.reserve(bad,now=i.now)
    assert not i.b.path.exists()
    assert i.a.consumed()==record

@pytest.mark.parametrize('which',['begin.json','complete.json'])
def test_tampered_or_missing_root_is_hold(issuer,which):
    i=issuer;auth=i.auth();path=i.a.parent/which;path.write_text('{}')
    with pytest.raises((ValueError,KeyError)):i.consume(auth)
    assert not i.a.consume_path.exists()


def test_canonical_bundle_missing_or_tampered_holds(issuer):
    i=issuer;auth=i.auth();bundle=auth['material']['bundle']['manifest']['bundle_sha256']
    path=i.a.driver.case/'remote_bundles'/bundle[7:]/'bundle.json'
    path.write_bytes(path.read_bytes()+b' ')
    # Whitespace still parses but old exact audit bytes must reject consume.
    with pytest.raises(ValueError):i.consume(auth)
    assert not i.a.consume_path.exists()


def test_partial_consumption_closes_migration_both_roles(issuer):
    i=issuer;record=i.consume()
    with pytest.raises(ValueError):i.x.a.observe(nonce='x'*32,now=i.now)
    with pytest.raises(ValueError):i.x.step('A')
    i.b.reserve(record,now=i.now)
    with pytest.raises(ValueError):i.x.b.observe(nonce='x'*32,now=i.now)
    with pytest.raises(ValueError):i.x.step('B')


def test_migration_lock_races_consume_fail_closed(issuer):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    i=issuer;auth=i.auth();nonce='x'*32
    observation=i.x.b.observe(nonce=nonce,now=i.now,target=i.x.args['target'])
    acquired=Event();release=Event()
    def partial_migration():
        with i.x.a._locked():
            i.x.a.view()
            # An interrupted next migration is durable unknown/partial state.
            (i.x.a.root/'000002.proposal.json').write_text('{}')
            acquired.set();release.wait(5)
    with ThreadPoolExecutor(2) as pool:
        migration=pool.submit(partial_migration);assert acquired.wait(5)
        consumption=pool.submit(i.a.consume,auth,observation=observation,nonce=nonce,now=i.now)
        release.set();migration.result()
        with pytest.raises((ValueError,KeyError)):consumption.result()
    assert not i.a.consume_path.exists()


def test_signed_successor_result_end_to_end_fake_transport(issuer,tmp_path):
    from types import SimpleNamespace as NS
    from test_server_boundary import _components
    from server_boundary.reasoning_only import _source_root
    i=issuer;done=i.finish();job=i.a.prepared(now=i.now)
    _,service,provider=_components(tmp_path)
    from dataclasses import replace
    service.limits=replace(service.limits,max_provider_timeout_seconds=900,execution_timeout_seconds=910)
    # Fake route adapter only; real serialization, B job storage, schema,
    # signatures, A receipt validation, binding and publication all run.
    service.routes={job.route.route_id:NS(route=i.a.driver.route,verify=lambda **kw:None,prepare=lambda *a:None)}
    service.release=job.route.release
    sent=[]
    class Transport:
        def send(self,raw):
            sent.append(raw)
            with i.su.b_request(job,complete=done,a_keys=i.x.a.a_keys,b_keys=i.x.a.b_keys,now=i.now,source_root=_source_root()):
                return service.handle(raw,now=i.now)
    target=i.a.driver.dispatch_successor(i.a,Transport(),now=i.now,receipt_clock=lambda:i.now)
    assert target==i.a.driver.case/'reasoning.json' and target.is_file()
    assert len(sent)==1 and service.provider.calls==1  # Mock only.
    with pytest.raises((ValueError,RuntimeError)):i.a.driver.dispatch_successor(i.a,Transport(),now=i.now)
    assert len(sent)==1

@pytest.mark.parametrize('where',['issuer','A','B','SDK'])
def test_extraction_impossible_at_each_successor_boundary(issuer,where):
    import copy
    i=issuer;done=i.finish();extraction=i.x.c.e.old;called=[]
    class Transport:
        def send(self,raw):called.append(raw)
    if where=='issuer':
        bad=copy.deepcopy(done['material']['consume'])
        a=bad['material']['authorization'];a['material']['inspection']['request']['stage']='extraction'
        bad['material']['authorization']=i.su.seal('authorization',a['material'],i.x.a.key_id,i.x.a.secret)
        bad=i.su.seal('consume',bad['material'],i.x.a.key_id,i.x.a.secret)
        with pytest.raises((ValueError,RuntimeError)):i.b.reserve(bad,now=i.now)
    elif where=='A':
        with pytest.raises((ValueError,RuntimeError)):i.a.driver._client().run_remote(extraction,i.a.driver.case,Transport(),now=i.now)
    else:
        with pytest.raises(ValueError):
            with i.su.b_request(extraction,complete=done,a_keys=i.x.a.a_keys,b_keys=i.x.a.b_keys,now=i.now,source_root=i.su.ro._source_root()):
                called.append('native SDK' if where=='SDK' else 'B execution')
    assert not called

@pytest.mark.parametrize('file',['authorization.json','binding.json'])
def test_corrupted_published_issuer_record_holds_without_repair(issuer,file):
    i=issuer;i.finish();path=i.a.root/file;path.write_text('{}');before=path.read_bytes()
    with pytest.raises((ValueError,KeyError)):i.a.prepared(now=i.now)
    assert path.read_bytes()==before


def test_tampered_job_bytes_cannot_be_normalized_away(issuer):
    i=issuer;i.finish();job=i.a.prepared(now=i.now)
    path=i.a.driver.case/'remote_jobs'/job.job_id/'remote_job.json';path.write_bytes(path.read_bytes()+b' ')
    with pytest.raises(ValueError):i.a.prepared(now=i.now)


def test_historical_deployment_evidence_does_not_require_future_source_files(issuer):
    # Required inventory is a runtime floor, not a retroactive rewrite of v1
    # historical signed manifests. Unknown current source remains forbidden.
    i=issuer;target=i.x.args['target'];cap=i.x.m.verify_chain(i.x.chain,a_keys=i.x.a.a_keys,b_keys=i.x.a.b_keys)['capability']
    import copy
    old=copy.deepcopy(target['material'])
    for key in set(old['source_files'])-i.su.ro.DEPLOYMENT_V1_BASE_FILES:old['source_files'].pop(key)
    old['source_manifest_sha256']=i.su.m.digest(old['source_files'])
    old=i.su.ro.seal_deployment_acceptance(old,i.x.a.secret)
    i.x.m.verify_target(old,cap,a_keys=i.x.a.a_keys)
    with pytest.raises(ValueError):i.x.m.verify_target(old,cap,a_keys=i.x.a.a_keys,source_root=i.su.ro._source_root())


def test_wrong_lineage_lock_cannot_construct_issuer(issuer,tmp_path):
    import copy
    i=issuer;wrong=copy.copy(i.x.a);wrong.lock=tmp_path/'other-lock'
    with pytest.raises(ValueError):i.su.AIssuer(i.a.driver,wrong)


def test_operator_callback_cannot_skip_A_production_predicates(issuer):
    i=issuer;auth=i.auth();i.x.a.verify_state=lambda target:None
    (i.a.driver.root/'prepared.json').write_text('{}')
    with pytest.raises(ValueError):i.consume(auth)
    assert not i.a.consume_path.exists()


def test_operator_callback_cannot_skip_B_production_predicates(issuer):
    i=issuer;record=i.consume();i.x.b.verify_state=lambda target:None
    (i.x.c.ledger/'provider-entry.json').write_text('{}')
    with pytest.raises(ValueError):i.b.reserve(record,now=i.now)
    assert not i.b.path.exists()


def test_even_authenticated_permission_cannot_choose_other_semantic_identity(issuer):
    import copy
    from server_boundary.contracts import OutboundBundleV1
    from server_boundary.reasoning_only import LLMRequest
    i=issuer;consume=copy.deepcopy(i.consume());a=consume['material']['authorization']['material']
    a['inspection']['request']['case_id']='operator-selected-other-case'
    request=LLMRequest.model_validate(a['inspection']['request'])
    bundle=OutboundBundleV1.model_validate(a['bundle'])
    a['identity_sha256']=i.su._identity(a['chain_sha256'],a['scope'],request,bundle)
    a['successor_id']='job_'+a['identity_sha256'][7:39]
    consume['material']['authorization']=i.su.seal('authorization',a,i.x.a.key_id,i.x.a.secret)
    consume['material']['plan']=i.su.job_plan(a,i.a.driver.route,consume['material']['plan']['case_operation_identity'])
    consume=i.su.seal('consume',consume['material'],i.x.a.key_id,i.x.a.secret)
    with pytest.raises(ValueError):i.b.reserve(consume,now=i.now)
    assert not i.b.path.exists()


def test_resume_after_file_fsync_reestablishes_file_and_directory_durability(tmp_path,monkeypatch):
    from server_boundary import reasoning_successor as su
    import os,stat
    path=tmp_path/'consume.json';value={'canonical':'exact plan'}
    def crash(point):
        if point=='consume_file_fsync':raise KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):su.publish(path,value,hook=crash,label='consume')
    original=os.fsync;observed=[]
    def sync(fd):observed.append(stat.S_ISDIR(os.fstat(fd).st_mode));original(fd)
    monkeypatch.setattr(os,'fsync',sync)
    su.publish(path,value,label='consume')
    assert observed==[False,True]


def test_changed_created_event_is_corruption_not_permission(issuer):
    import json
    from llm_execution.storage import canonical_json_bytes
    i=issuer;i.finish();job=i.a.prepared(now=i.now)
    p=i.a.driver.case/'remote_jobs'/job.job_id/'events/0001_created.json'
    value=json.loads(p.read_bytes());value['occurred_at']=(i.now+timedelta(seconds=1)).isoformat()
    p.write_bytes(canonical_json_bytes(value))
    with pytest.raises(ValueError):i.a.prepared(now=i.now)


def test_R06_route_body_drift_holds_before_transport(issuer):
    from server_boundary.security import canonical_json_bytes
    i=issuer;i.finish();route=i.a.driver.route.model_copy(update={'enabled':False})
    with i.a.driver.routes.connect() as db:
        db.execute('UPDATE routes SET body=? WHERE id=?',(canonical_json_bytes(route.model_dump(mode='json')),route.route_id))
    with pytest.raises(ValueError):i.a.prepared(now=i.now)


def test_unknown_B_execution_ledger_holds(issuer,tmp_path):
    import runpy
    from pathlib import Path
    i=issuer;done=i.finish();job=i.a.prepared(now=i.now)
    guard=runpy.run_path(str(Path(__file__).resolve().parents[1]/'deploy/server-b/one_job_guard.py'))
    a=done['material']['consume']['material']['authorization']['material']
    spec=dict(successor_complete=done,release=job.route.release,expires_at=job.expires_at.isoformat(),job_id=job.job_id,
        request_checksum=job.request_checksum,route_binding=job.route.model_dump(mode='json'),profile_sha256=job.route.execution_profile_sha256,
        b_input_manifest_hash=a['scope']['b_input_manifest_hash'])
    ledger=tmp_path/'execution-ledger';ledger.mkdir();(ledger/'unknown.json').write_text('{}')
    scope=guard['Scope'](spec,ledger,clock=lambda:i.now,a_keys=i.x.a.a_keys,b_keys=i.x.a.b_keys)
    with pytest.raises((ValueError,RuntimeError)):scope.available()
