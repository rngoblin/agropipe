"""Offline only: authenticated abandonment, crash recovery and admission fences."""
from datetime import timedelta
from pathlib import Path
import json
import runpy
import pytest
from test_r08_reasoning_only import env, authorize
from server_boundary.store import AJobStore
from server_boundary import reasoning_only as ro

pytestmark=pytest.mark.integration

def test_A_fence_denies_dispatch_before_transport(env,monkeypatch):
    authorize(env);env.driver().prepare(now=env.now)
    (env.case/'r08_reasoning_only/supersession').mkdir()
    calls=[]
    monkeypatch.setattr(ro.ServerAClient,'run_remote',lambda *a,**kw:calls.append(1))
    with pytest.raises(ValueError):env.driver().dispatch(object(),now=env.now)
    assert not calls

def test_A_fence_denies_prepare_and_authorize(env):
    authorize(env);env.driver().prepare(now=env.now)
    (env.case/'r08_reasoning_only/supersession').mkdir()
    with pytest.raises(ValueError):env.driver().prepare(now=env.now)
    with pytest.raises(ValueError):authorize(env)

def test_B_operator_fence_denies_admission(tmp_path,monkeypatch):
    guard=runpy.run_path(str(Path(__file__).resolve().parents[1]/'deploy/server-b/one_job_guard.py'))
    from datetime import datetime,timezone
    root=tmp_path/'fences';root.mkdir();(root/'begin.json').write_text('corrupt is also HOLD')
    monkeypatch.setenv('AGROPIPE_RONLY_FENCE_ROOT',str(root))
    spec={'expires_at':(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat()}
    with pytest.raises((ValueError,RuntimeError)):guard['Scope'](spec,tmp_path).available()

@pytest.fixture
def ceremony(env,tmp_path,monkeypatch):
    from types import SimpleNamespace as NS
    from server_boundary import reasoning_supersession as s
    from server_boundary.durable_store import SQLiteBJobStore
    from test_server_boundary import A_SECRET,B_SECRET,B_KEY_ID
    auth=authorize(env);job=env.driver().prepare(now=env.now)
    now=job.expires_at+timedelta(seconds=1)
    aop=tmp_path/'a-operator';aop.mkdir()
    old=auth['material']
    (aop/'operator-scope.json').write_text(json.dumps(dict(deployment_sha256=old['deployment_sha256'],
        release=job.route.release,a_input_manifest=old['request']['input_manifest_hash'],b_input_manifest=old['b_input_manifest_hash'])))
    prepared=dict(job_id=job.job_id,authorization_sha256=auth['sha256'],request_checksum=job.request_checksum,
        route_binding=job.route.model_dump(mode='json'),a_input_manifest_hash=old['request']['input_manifest_hash'],
        b_input_manifest_hash=old['b_input_manifest_hash'])
    (aop/'prepared-evidence.json').write_text(json.dumps(prepared))
    bop=tmp_path/'b-operator';bop.mkdir()
    (bop/'job-scope.json').write_text(json.dumps(prepared))
    for n in ['original.service','one_job_guard.py']:(bop/n).write_text('synthetic historical '+n)
    ledger=tmp_path/'provider-ledger';ledger.mkdir()
    fences=tmp_path/'b-lineage';fences.mkdir();monkeypatch.setenv('AGROPIPE_RONLY_FENCE_ROOT',str(fences))
    db=tmp_path/'b.sqlite';store=SQLiteBJobStore(db);store.initialize()
    from server_boundary.replay import SQLiteReplayStore
    SQLiteReplayStore(db).initialize()
    successor=dict(stage='reasoning',scope='isolated-r08-8445',release='c'*40,route_id='successor-route',
        route_sha256='sha256:'+'d'*64,profile_id='r08-cost-profile-1',profile_sha256=ro.PROFILE_SHA256,
        deployment_sha256='sha256:'+'e'*64,a_input_manifest_hash=old['request']['input_manifest_hash'],b_input_manifest_hash=old['b_input_manifest_hash'])
    runtime=dict(unit='synthetic',unit_sha256='sha256:'+'1'*64,guard='synthetic',guard_sha256='sha256:'+'2'*64,release='c'*40,config_files={'synthetic-env':'sha256:'+'3'*64})
    monkeypatch.setattr(s,'_runtime_evidence',lambda policy:dict(policy=policy,full_guard='ON',systemd=dict(ActiveState='inactive',User='agropipe-b',IPAddressAllow='10.77.0.1/32',IPAddressDeny='0.0.0.0/0 ::/0',ExecStart=policy['guard']+' '+policy['release'],DropInPaths='',MainPID='0',WorkingDirectory='/opt/agropipe/server-b/releases/'+policy['release'])))
    empty=s.sha256_bytes(b'[]')
    tables={t:empty for t in ['jobs','attempts','llm_telemetry','job_tombstones','envelope_nonces']}
    args=dict(operator='offline explicit abandonment',action_id='action-1',successor_scope=successor,
        a_operator_state=aop,a_operator_files=s.snapshot(aop),a_files=s.snapshot(env.case),
        b_paths=dict(database=str(db),database_tables=tables,runtime=runtime,ledger=str(ledger),operator_config=str(bop),operator_files=s.snapshot(bop)))
    plan=s.make_plan(env.driver(),now=now,**args)
    def observe():return s.observe_b(plan,a_secret=A_SECRET,b_secret=B_SECRET,b_key_id=B_KEY_ID,now=now)
    def begin(hook=None):return s.begin_abandonment(env.driver(),plan,observe(),now=now,b_keys={B_KEY_ID:B_SECRET},hook=hook)
    def fence(b,hook=None):return s.fence_b(b,a_secret=A_SECRET,b_secret=B_SECRET,b_key_id=B_KEY_ID,now=now,hook=hook)
    def complete(r,hook=None):return s.complete_abandonment(env.driver(),plan,r,b_keys={B_KEY_ID:B_SECRET},now=now,hook=hook)
    return NS(s=s,e=env,job=job,now=now,plan=plan,args=args,observe=observe,begin=begin,fence=fence,complete=complete,
        ledger=ledger,fences=fences,db=db,store=store,aop=aop,bop=bop,akey=A_SECRET,bkey=B_SECRET,bid=B_KEY_ID)

def test_exact_abandonment_happy_path_and_duplicate(ceremony):
    c=ceremony;b=c.begin();r=c.fence(b);done=c.complete(r)
    assert done['material']['reason']=='expired_undispatched' and done['material']['successor_issued'] is False
    assert c.s.begin_abandonment(c.e.driver(),c.plan,b['material']['b_observation'],now=c.now,b_keys={c.bid:c.bkey})==b
    assert c.fence(b)==r and c.complete(r)==done
    assert c.s.snapshot(c.e.case,exclude=c.s.a_root(c.e.case))==c.args['a_files']
    with pytest.raises(ValueError):c.e.driver().dispatch(object(),now=c.e.now)
    with pytest.raises(ValueError):c.s.require_b_unfenced()
    with pytest.raises(ValueError):c.s.successor_admission(done)

@pytest.mark.parametrize('predicate',['not_expired','intent','launch','transport','driver','sent','running','ambiguous','binding','missing_history','unknown_case'])
def test_A_unsafe_predicates_hold(ceremony,predicate):
    c=ceremony;from server_boundary.contracts import RemoteJobStatus as R
    now=c.now
    if predicate=='not_expired':now=c.e.now
    elif predicate=='intent':(c.e.driver().root/'dispatch-intent.json').write_text('{}')
    elif predicate in ['launch','transport','driver']:(c.aop/(predicate+'-entry.json')).write_text('{}')
    elif predicate in ['sent','running','ambiguous']:
        st=AJobStore(c.e.case);st.append_event(c.job.job_id,R.SENT)
        if predicate=='running':st.append_event(c.job.job_id,R.ACCEPTED_BY_B);st.append_event(c.job.job_id,R.RUNNING)
        if predicate=='ambiguous':st.append_event(c.job.job_id,R.UNKNOWN_AMBIGUOUS)
    elif predicate=='binding':(c.e.driver().root/'prepared.json').write_text('{}')
    elif predicate=='missing_history':c.e.result.unlink()
    else:(c.e.case/'unknown-evidence').write_text('unknown')
    with pytest.raises((ValueError,KeyError,OSError)):
        c.s.begin_abandonment(c.e.driver(),c.plan,c.observe(),now=now,b_keys={c.bid:c.bkey})
    assert not c.s.a_root(c.e.case).exists()

@pytest.mark.parametrize('predicate',['b_job','provider-entry.json','sdk-intent.json','native-terminal.json','unknown','missing_ledger','missing_db','bad_scope'])
def test_B_unsafe_predicates_hold(ceremony,predicate):
    c=ceremony
    if predicate=='b_job':c.store.register(c.job,c.e.now)
    elif predicate=='missing_ledger':c.ledger.rmdir()
    elif predicate=='missing_db':c.db.unlink()
    elif predicate=='bad_scope':(c.bop/'job-scope.json').write_text('{}')
    else:(c.ledger/predicate).write_text('evidence exists')
    with pytest.raises((ValueError,OSError)):c.observe()
    assert not c.s.a_root(c.e.case).exists()

@pytest.mark.parametrize('point',['fence_directory','begin.json','fence.json','complete.json'])
def test_crash_each_durable_boundary_and_restart(ceremony,point):
    c=ceremony
    def crash(name):
        if name==point:raise KeyboardInterrupt('process death')
    with pytest.raises(KeyboardInterrupt):
        b=c.begin(crash);r=c.fence(b,crash);c.complete(r,crash)
    with pytest.raises(ValueError):c.e.driver().dispatch(object(),now=c.e.now)
    with pytest.raises(ValueError):c.s.successor_admission()
    if point=='fence_directory':
        with pytest.raises(ValueError):c.begin()
        return  # Missing authenticated begin remains HOLD, never inferred/repaired.
    b=c.s._read(c.s.a_root(c.e.case)/'begin.json')
    r=c.fence(b);done=c.complete(r)
    assert c.complete(r)==done

@pytest.mark.parametrize('mutation',['missing_observation','bad_signature','stale','wrong_plan','partial_b_proof'])
def test_evidence_rejection_before_begin(ceremony,mutation):
    c=ceremony;obs=c.observe()
    if mutation=='missing_observation':obs={}
    elif mutation=='bad_signature':obs['signature']='0'*64
    else:
        material=obs['material'];material.pop('schema');material.pop('kind')
        if mutation=='stale':material['at']=(c.now-timedelta(seconds=61)).isoformat()
        if mutation=='wrong_plan':material['plan_sha256']='sha256:'+'f'*64
        if mutation=='partial_b_proof':material['evidence']={}
        obs=c.s.sealed('b-observation',material,c.bkey)
    with pytest.raises((ValueError,KeyError)):
        c.s.begin_abandonment(c.e.driver(),c.plan,obs,now=c.now,b_keys={c.bid:c.bkey})
    assert not c.s.a_root(c.e.case).exists()

def test_dispatch_and_supersession_share_one_lock(ceremony,monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    import threading
    c=ceremony;entered=threading.Event();release=threading.Event();calls=[]
    # Test the generic A boundary too: it must hold the RONLY lock during send.
    class Transport:
        def send(self,raw):
            calls.append(1);entered.set();assert release.wait(4);raise TimeoutError('offline transport')
    def dispatch():
        try:c.e.driver().dispatch(Transport(),now=c.e.now)
        except TimeoutError:pass
    with ThreadPoolExecutor(2) as ex:
        d=ex.submit(dispatch);assert entered.wait(4)
        f=ex.submit(c.begin);release.set();d.result()
        with pytest.raises(ValueError):f.result()
    assert len(calls)==1 and not c.s.a_root(c.e.case).exists()

def test_supersession_wins_race_before_dispatch(ceremony):
    c=ceremony;c.begin()
    with pytest.raises(ValueError):c.e.driver().dispatch(object(),now=c.e.now)
    with pytest.raises(ValueError):c.e.driver().prepare(now=c.e.now)
    assert not (c.e.driver().root/'dispatch-intent.json').exists()

def test_B_admission_and_fence_share_one_lock(ceremony):
    from concurrent.futures import ThreadPoolExecutor
    import threading
    c=ceremony;b=c.begin();entered=threading.Event();leave=threading.Event()
    def incoming():
        with c.s.b_admission():
            entered.set();assert leave.wait(4);c.store.register(c.job,c.e.now)
    with ThreadPoolExecutor(2) as ex:
        a=ex.submit(incoming);assert entered.wait(4)
        f=ex.submit(c.fence,b);leave.set();a.result()
        with pytest.raises(ValueError):f.result()
    assert not (c.fences/'fence.json').exists()
    with pytest.raises(ValueError):c.s.successor_admission()

@pytest.mark.parametrize('method',['run_remote','reconcile_remote','cancel_remote'])
def test_generic_A_transport_cannot_bypass_fence(ceremony,method):
    c=ceremony;c.begin()
    class NeverTransport:
        def send(self,*a):pytest.fail('transport reached')
        reconcile=cancel=send
    with pytest.raises(ValueError):getattr(c.e.driver()._client(),method)(c.job,c.e.case,NeverTransport(),now=c.e.now)

@pytest.mark.parametrize('target',['observation','receipt','complete'])
def test_corrupt_authenticated_records_never_recover(ceremony,target):
    c=ceremony
    if target=='observation':
        o=c.observe();o['sha256']='sha256:'+'0'*64
        with pytest.raises(ValueError):c.s.begin_abandonment(c.e.driver(),c.plan,o,now=c.now,b_keys={c.bid:c.bkey})
    else:
        b=c.begin();r=c.fence(b)
        if target=='receipt':
            r['signature']='0'*64
            with pytest.raises(ValueError):c.complete(r)
        else:
            c.complete(r);(c.s.a_root(c.e.case)/'complete.json').write_text('{}')
            with pytest.raises((ValueError,KeyError)):c.complete(r)
        with pytest.raises(ValueError):c.e.driver().dispatch(object(),now=c.e.now)

def test_different_action_cannot_replace_lineage(ceremony):
    c=ceremony;c.begin()
    m=dict(c.plan['material']);m.pop('schema');m.pop('kind');m['action_id']='action-2'
    other=c.s.sealed('plan',m,c.akey)
    with pytest.raises(ValueError):c.s.begin_abandonment(c.e.driver(),other,c.observe(),now=c.now,b_keys={c.bid:c.bkey})

def test_missing_B_boundary_stays_closed(ceremony):
    c=ceremony;c.fences.rmdir()
    with pytest.raises(ValueError):c.observe()
    assert not c.fences.exists()

def test_concurrent_prepare_and_begin_have_safe_outcome(ceremony):
    from concurrent.futures import ThreadPoolExecutor
    c=ceremony
    def prepare():
        try:return c.e.driver().prepare(now=c.e.now)
        except ValueError:return 'HOLD'
    with ThreadPoolExecutor(2) as ex:
        a=ex.submit(prepare);b=ex.submit(c.begin)
        assert a.result() in [c.job,'HOLD'];assert b.result()['material']['plan']==c.plan
    with pytest.raises(ValueError):c.e.driver().prepare(now=c.e.now)
    assert not (c.e.driver().root/'dispatch-intent.json').exists()

@pytest.mark.parametrize('mutation',['none','unit_bytes','guard_bytes','user','egress','dropin','activating','missing'])
def test_runtime_evidence_full_guard_required(tmp_path,monkeypatch,mutation):
    from server_boundary import reasoning_supersession as s
    import subprocess
    unit=tmp_path/'service';unit.write_text('ExecStart=/synthetic/no_dispatch.py\n')
    guard=tmp_path/'no_dispatch.py';guard.write_text('synthetic immutable full guard')
    policy=dict(unit=str(unit),unit_sha256=s.sha256_bytes(unit.read_bytes()),guard=str(guard),guard_sha256=s.sha256_bytes(guard.read_bytes()),release='c'*40,config_files={str(guard):s.sha256_bytes(guard.read_bytes())})
    props=dict(ActiveState='inactive',User='agropipe-b',IPAddressAllow='10.77.0.1/32',IPAddressDeny='0.0.0.0/0 ::/0',ExecStart=str(guard)+' '+'c'*40,DropInPaths='',MainPID='0',WorkingDirectory='/opt/agropipe/server-b/releases/'+'c'*40)
    if mutation=='unit_bytes':unit.write_text('drift')
    if mutation=='guard_bytes':guard.write_text('drift')
    if mutation=='user':props['User']='wrong'
    if mutation=='egress':props['IPAddressAllow']='0.0.0.0/0'
    if mutation=='dropin':props['DropInPaths']='unexpected'
    if mutation=='activating':props['ActiveState']='activating'
    if mutation=='missing':props.pop('IPAddressDeny')
    monkeypatch.setattr(subprocess,'check_output',lambda *a,**k:'\n'.join(k+'='+v for k,v in props.items()))
    if mutation=='none':assert s._runtime_evidence(policy)['full_guard']=='ON'
    else:
        with pytest.raises((ValueError,KeyError)):s._runtime_evidence(policy)

def test_signed_partial_runtime_evidence_is_hold(ceremony):
    c=ceremony;o=c.observe();m=o['material'];m.pop('schema');m.pop('kind')
    m['evidence']['runtime']['systemd']={}
    o=c.s.sealed('b-observation',m,c.bkey)
    with pytest.raises((ValueError,KeyError)):
        c.s.begin_abandonment(c.e.driver(),c.plan,o,now=c.now,b_keys={c.bid:c.bkey})
    assert not c.s.a_root(c.e.case).exists()

@pytest.mark.parametrize('where',['launch','r08_state','job','b_scope'])
def test_unknown_empty_directory_is_not_negative_evidence(ceremony,where):
    c=ceremony
    target={'launch':c.aop/'launch-intent.json','r08_state':c.e.driver().root/'unknown',
            'job':c.e.case/'remote_jobs/job_unknown','b_scope':c.bop/'unknown'}[where]
    target.mkdir()
    with pytest.raises((ValueError,KeyError,OSError)):c.begin()
    assert not c.s.a_root(c.e.case).exists()
