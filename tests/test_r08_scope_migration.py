"""Scratch-only authenticated deployment resolution; no issuance or provider use."""
import pytest
from test_r08_supersession import ceremony
from test_r08_reasoning_only import env

pytestmark=pytest.mark.integration

def test_complete_lineage_supports_migration_without_capability(env,ceremony,tmp_path):
    from server_boundary import reasoning_scope_migration as m
    c=ceremony;b=c.begin();f=c.fence(b);done=c.complete(f)
    chain=dict(begin=b,fence=f,complete=done,authorization=c.s._read(c.e.driver().root/'authorization.json'))
    verified=m.verify_chain(chain,a_keys=c.e.driver().a_keys,b_keys=c.e.driver().b_keys)
    assert verified['scope']==c.plan['material']['successor_scope']
    assert verified['capability']['stage']=='reasoning'
    assert verified['capability']['case_root']==str(c.e.case)
    assert verified['capability']['provenance_sha256']==c.plan['material']['old']['provenance_sha256']
    assert not m.ISSUES_SUCCESSOR and not m.CONSUMES_SLOT and not m.PERMITS_DISPATCH

from datetime import timedelta
from concurrent.futures import ThreadPoolExecutor
import copy,json

@pytest.fixture
def migration(ceremony):
    from types import SimpleNamespace as NS
    from server_boundary import reasoning_scope_migration as m
    c=ceremony;b=c.begin();f=c.fence(b);done=c.complete(f)
    chain=dict(begin=b,fence=f,complete=done,authorization=c.s._read(c.e.driver().root/'authorization.json'))
    target=c.s._read(c.e.driver().deployment_manifest)
    a=m.store_a(c.e.driver(),chain,now=c.now)
    # Synthetic B environment: full production predicate engine was already
    # exercised by supersession; this fixture has no SDK/network environment.
    def check(target):c.s.b_evidence(c.plan['material'])
    b=m.Store(role='B',root=c.fences/'migrations',lock=c.fences/'.lock',chain=chain,a_keys=a.a_keys,b_keys=a.b_keys,key_id=c.bid,secret=c.bkey,verify_state=check)
    nonce='offline-unique-challenge-'+'x'*32
    args=dict(action='migration-1',target=target,operator='explicit offline operator')
    def step(role,hook=None,**override):
        left,right=(a,b) if role=='A' else (b,a)
        observation=right.observe(nonce=nonce,now=c.now,target=target)
        return left.advance(observation=observation,nonce=nonce,now=c.now,hook=hook,**({**args,**override} if role=='A' else override))
    def resolve():return a.resolve(observation=b.observe(nonce=nonce,now=c.now,target=target),nonce=nonce,now=c.now)
    def finish():
        for role in ['A','B','A','B','A']:step(role)
        return resolve()
    return NS(c=c,m=m,a=a,b=b,chain=chain,target=target,nonce=nonce,args=args,step=step,resolve=resolve,finish=finish)


def test_five_step_resolution_and_no_authority(migration):
    x=migration;before=x.c.s.snapshot(x.c.e.case,exclude=x.c.s.a_root(x.c.e.case))
    for role in ['A','B','A','B']:
        x.step(role)
        with pytest.raises(ValueError):x.resolve()
    x.step('A');state=x.resolve()
    assert state['sequence']==1 and state['scope']['release']==x.c.e.route.release
    assert state['scope']['deployment_sha256']==x.target['sha256']
    assert x.c.s.snapshot(x.c.e.case,exclude=x.c.s.a_root(x.c.e.case))==before
    assert {p.name for p in x.a.root.iterdir()}=={'000001.proposal.json','000001.commit.json','000001.resolved.json'}
    assert {p.name for p in x.b.root.iterdir()}=={'000001.accept.json','000001.resolved.json'}
    assert x.step('A')==x.a.view()['000001.resolved.json']
    for fn in [lambda:x.c.e.driver().authorize(operator='x',now=x.c.now,expires_at=x.c.now+timedelta(hours=1)),lambda:x.c.e.driver().prepare(now=x.c.now),lambda:x.c.e.driver().dispatch(object(),now=x.c.now),x.c.s.require_b_unfenced,x.c.s.successor_admission]:
        with pytest.raises(ValueError):fn()

@pytest.mark.parametrize('field',['begin','fence','complete','authorization'])
def test_missing_or_tampered_root_rejected(migration,field):
    x=migration;chain=copy.deepcopy(x.chain);chain.pop(field)
    with pytest.raises((ValueError,KeyError)):x.m.verify_chain(chain,a_keys=x.a.a_keys,b_keys=x.a.b_keys)
    chain=copy.deepcopy(x.chain);chain[field]['sha256']='sha256:'+'0'*64
    with pytest.raises(ValueError):x.m.verify_chain(chain,a_keys=x.a.a_keys,b_keys=x.a.b_keys)

@pytest.mark.parametrize('field,value',[('stage','extraction'),('profile_id','other-profile'),('reasoning_profile_sha256','sha256:'+'0'*64),('source_release','a'*40)])
def test_semantic_or_deployment_change_rejected(migration,field,value):
    x=migration;t=copy.deepcopy(x.target);t['material'][field]=value
    t=x.m.ro._seal(t['material'],x.c.akey,domain=x.m.ro.DEPLOYMENT_DOMAIN)
    with pytest.raises(ValueError):x.step('A',target=t)
    assert not x.a.root.exists()

@pytest.mark.parametrize('change',['previous_scope_sha256','previous_resolution_sha256','capability','scope','chain_sha256'])
def test_authenticated_wrong_scope_or_previous_rejected(migration,change):
    x=migration;r=x.step('A');r=copy.deepcopy(r)
    if change=='capability':r['material'][change]['provenance_sha256']='sha256:'+'0'*64
    elif change=='scope':r['material'][change]['a_input_manifest_hash']='sha256:'+'0'*64
    else:r['material'][change]='sha256:'+'0'*64
    r=x.m.ro._seal(r['material'],x.c.akey,domain=x.m.DOMAIN)
    with pytest.raises(ValueError):x.m.validate_views({'000001.proposal.json':r},{},chain=x.chain,a_keys=x.a.a_keys,b_keys=x.a.b_keys,partial=True)

@pytest.mark.parametrize('where',['A-parent','B-parent','A-migration','B-migration'])
def test_consumed_or_unknown_state_rejects(migration,where):
    x=migration;x.finish();store=x.a if where.startswith('A') else x.b
    parent=store.root.parent if where.endswith('parent') else store.root
    (parent/'successor-slot.json').write_text('{}')
    with pytest.raises((ValueError,KeyError)):x.resolve()

@pytest.mark.parametrize('point',['A-directory','A-proposal','B-directory','B-accept','A-commit','B-resolved','A-mirror'])
def test_crash_each_durable_step_and_restart(migration,point):
    x=migration;steps=['A','B','A','B','A'];index={'A-directory':0,'A-proposal':0,'B-directory':1,'B-accept':1,'A-commit':2,'B-resolved':3,'A-mirror':4}[point]
    for role in steps[:index]:x.step(role)
    def crash(name):
        if name=='fence_directory' and point.endswith('directory'):raise KeyboardInterrupt()
        if name!='fence_directory' and not point.endswith('directory'):raise KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):x.step(steps[index],hook=crash)
    # Fresh objects, same immutable files and keys. Empty directories remain HOLD.
    x.a=x.m.store_a(x.c.e.driver(),x.chain,now=x.c.now)
    if point.endswith('directory'):
        with pytest.raises(ValueError):x.resolve()
        return
    for role in steps[index+1:]:x.step(role)
    assert x.resolve()['sequence']==1


def test_concurrent_proposals_single_branch(migration):
    x=migration;obs=x.b.observe(nonce=x.nonce,now=x.c.now,target=x.target)
    def issue(action):
        try:return x.a.advance(observation=obs,nonce=x.nonce,now=x.c.now,action=action,target=x.target,operator='explicit')
        except ValueError:return None
    with ThreadPoolExecutor(2) as pool:results=list(pool.map(issue,['one','two']))
    assert sum(r is not None for r in results)==1
    assert list(x.a.view())==['000001.proposal.json']

@pytest.mark.parametrize('change',['nonce','stale','future','missing_proof','signature'])
def test_remote_agreement_required(migration,change):
    x=migration;o=x.b.observe(nonce=x.nonce,now=x.c.now,target=x.target)
    if change=='signature':o['signature']='0'*64
    else:
        v=o['material']
        if change=='nonce':v['nonce']='other'*10
        if change=='stale':v['at']=(x.c.now-timedelta(seconds=61)).isoformat()
        if change=='future':v['at']=(x.c.now+timedelta(seconds=1)).isoformat()
        if change=='missing_proof':v.pop('slot_unconsumed')
        o=x.m.ro._seal(v,x.c.bkey,domain=x.m.DOMAIN)
    with pytest.raises((ValueError,KeyError)):x.a.advance(observation=o,nonce=x.nonce,now=x.c.now,**x.args)
    assert not x.a.root.exists()


def test_wrong_case_provenance_and_input_rejected(migration):
    x=migration;(x.c.e.case/'score.json').write_text('{}')
    with pytest.raises(ValueError):x.step('A')


def test_second_migration_extends_exact_previous_resolution(migration,monkeypatch):
    x=migration;first=x.finish();target=copy.deepcopy(x.target)
    # Only this engine test replaces local-deployment verification: all target
    # signatures/route/semantic checks still run. Production factories stay strict.
    route=x.m.ExecutionRoute.model_validate(target['material']['route']).model_copy(update={'release':'f'*40,'route_id':'later-route'})
    target['material'].update(source_release=route.release,route=route.model_dump(mode='json'),route_sha256=route.sha256)
    target=x.m.ro._seal(target['material'],x.c.akey,domain=x.m.ro.DEPLOYMENT_DOMAIN)
    x.a.verify_state=lambda t:None
    for role in ['A','B','A','B','A']:
        left,right=(x.a,x.b) if role=='A' else (x.b,x.a)
        obs=right.observe(nonce=x.nonce,now=x.c.now,target=target)
        left.advance(observation=obs,nonce=x.nonce,now=x.c.now,**(dict(action='migration-2',target=target,operator='explicit second') if role=='A' else {}))
    result=x.resolve();assert result['sequence']==2
    proposal=x.a.view()['000002.proposal.json']['material']
    assert proposal['previous_resolution_sha256']==first['previous'] and proposal['previous_scope_sha256']==x.m.digest(first['scope'])
    assert result['scope']['release']=='f'*40

@pytest.mark.parametrize('which',['proposal','accept','commit','resolved'])
def test_tampered_migration_record_rejected(migration,which):
    x=migration;x.finish();store=x.b if which=='accept' else x.a
    path=store.root/('000001.'+which+'.json');raw=json.loads(path.read_bytes());raw['signature']='0'*64
    path.write_bytes(x.m.s.storage_json_bytes(raw))
    with pytest.raises(ValueError):x.resolve()

@pytest.mark.parametrize('part,field,value',[('complete','reason','other'),('fence','old',{}),('complete','successor_issued',True)])
def test_resigned_wrong_root_identity_rejected(migration,part,field,value):
    x=migration;chain=copy.deepcopy(x.chain);v=chain[part]['material'];v[field]=value
    chain[part]=x.m.ro._seal(v,x.c.bkey if part=='fence' else x.c.akey,domain=x.m.s.DOMAIN)
    with pytest.raises((ValueError,KeyError)):x.m.verify_chain(chain,a_keys=x.a.a_keys,b_keys=x.a.b_keys)


def test_changed_source_does_not_run_under_old_identity(migration):
    x=migration;source=x.m.ro._source_root();p=source/'server_boundary/reasoning_scope_migration.py';p.write_bytes(p.read_bytes()+b'\n# drift\n')
    with pytest.raises(ValueError):x.step('A')
    assert not x.a.root.exists()


def test_clock_rollback_holds_even_authenticated_local_state(migration):
    x=migration;x.step('A')
    with pytest.raises(ValueError):x.a.observe(nonce=x.nonce,now=x.c.now-timedelta(seconds=1))


def test_consumption_boundary_serializes_with_migration(migration):
    import threading
    x=migration;entered=threading.Event();done=threading.Event()
    def consume_marker():
        # Emulate a future slot consumer sharing the documented exact lock.
        with x.m.bounded_file_lock(x.a.lock,timeout_seconds=10):
            entered.set();assert done.wait(4)
            (x.a.root.parent/'successor-slot.json').write_text('consumed')
    with ThreadPoolExecutor(2) as pool:
        consume=pool.submit(consume_marker);assert entered.wait(4)
        pending=pool.submit(x.step,'A');done.set();consume.result()
        with pytest.raises(ValueError):pending.result()
    assert not x.a.root.exists()


def test_missing_operator_never_automatically_migrates(migration):
    x=migration
    with pytest.raises(ValueError):x.step('A',operator='')
    assert not x.a.root.exists()

@pytest.mark.parametrize('change',['catalog','source','runtime'])
def test_production_B_factory_rejects_deployed_mismatch(migration,tmp_path,change):
    x=migration;policy=copy.deepcopy(x.c.plan['material']['b_paths']['runtime']);policy['release']=x.target['material']['source_release']
    catalog=tmp_path/'catalog.json';catalog.write_text(json.dumps({'schema':'agro.b-route-catalog/v1.0','routes':[]}))
    policy['config_files']={str(catalog):x.m.sha256_bytes(catalog.read_bytes())}
    source=x.m.ro._source_root()
    if change=='source':source=tmp_path/'unknown'
    if change=='runtime':policy['release']='0'*40
    store=x.m.store_b(x.chain,a_keys=x.a.a_keys,b_keys=x.a.b_keys,key_id=x.c.bid,secret=x.c.bkey,current_manifest=x.target,source_root=source,catalog_path=catalog,runtime_policy=policy)
    with pytest.raises((ValueError,OSError)):store.observe(nonce=x.nonce,now=x.c.now,target=x.target)
    assert not store.root.exists()


def test_offline_B_profile_proof_needs_no_credentials_or_client(tmp_path,monkeypatch):
    import socket,importlib.metadata
    from dataclasses import asdict
    from server_boundary.b_routes import verify_offline_catalog,describe_route,profile_examples
    from llm_execution.openai_provider import OpenAIProvider,OPENAI_SDK_VERSION
    from llm_execution.contracts import GenerationRequirements
    from test_openai_provider import _config
    def never(*a,**k):pytest.fail('offline proof attempted client/network')
    monkeypatch.setattr(socket.socket,'connect',never);monkeypatch.setattr(socket,'getaddrinfo',never)
    monkeypatch.setattr(OpenAIProvider,'_client_for_request',never);monkeypatch.setattr(OpenAIProvider,'execute',never)
    monkeypatch.delenv('OPENAI_API_KEY',raising=False)
    monkeypatch.setattr(importlib.metadata,'version',lambda n:OPENAI_SDK_VERSION)
    config=_config(api_key=None,sdk_margin_seconds=10,max_concurrent_calls=1)
    generations={name:GenerationRequirements() for name in ['extraction','reasoning']}
    route=describe_route('offline-route','r08-cost-profile-1',OpenAIProvider(config),profile_examples(generations),release='e'*40)
    body=asdict(config);body.pop('api_key');body['stage_generation']={n:{'max_output_tokens':config.max_output_tokens,'reasoning_effort':config.reasoning_effort} for n in generations}
    row=dict(route=route.model_dump(mode='json'),adapter='openai',sdk_version=OPENAI_SDK_VERSION,credential_env='OPENAI_API_KEY',config=body)
    path=tmp_path/'catalog.json';path.write_text(json.dumps({'schema':'agro.b-route-catalog/v1.0','routes':[row]}));path.chmod(0o600)
    assert verify_offline_catalog(path,release=route.release)==route
    with pytest.raises(ValueError):verify_offline_catalog(path,release='f'*40)
    monkeypatch.setattr(importlib.metadata,'version',lambda n:'wrong')
    with pytest.raises(ValueError):verify_offline_catalog(path,release=route.release)

@pytest.mark.parametrize('role',['A','B'])
def test_dangling_migration_symlink_is_unknown_state_hold(migration,tmp_path,role):
    x=migration;store=x.a if role=='A' else x.b
    store.root.symlink_to(tmp_path/'missing-transcript',target_is_directory=True)
    with pytest.raises(ValueError):store.observe(nonce=x.nonce,now=x.c.now,target=x.target)

@pytest.mark.parametrize('role',['A','B'])
def test_observation_cannot_precede_immutable_complete_chain(migration,role):
    x=migration;store=x.a if role=='A' else x.b
    with pytest.raises(ValueError):store.observe(nonce=x.nonce,now=x.c.now-timedelta(seconds=1),target=x.target)

@pytest.mark.parametrize('name',['remote_jobs/job_unknown','reasoning.json'])
def test_empty_unknown_job_or_result_is_not_empty_slot(migration,name):
    x=migration;(x.c.e.case/name).mkdir()
    with pytest.raises(ValueError):x.step('A')
    assert not x.a.root.exists()

@pytest.mark.parametrize('role',['A','B'])
@pytest.mark.parametrize('kind',['missing','symlink'])
def test_lineage_lock_is_existing_evidence_never_recreated(migration,tmp_path,role,kind):
    x=migration;store=x.a if role=='A' else x.b;store.lock.unlink()
    if kind=='symlink':
        target=tmp_path/'wrong-lock';target.touch();store.lock.symlink_to(target)
    with pytest.raises(ValueError):store.observe(nonce=x.nonce,now=x.c.now,target=x.target)
    if kind=='missing':assert not store.lock.exists()
