"""Offline boundaries: startup imports, no-op provenance and lifecycle inspection."""
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace as NS
from datetime import timedelta
import subprocess
import sys
import pytest
import media_retention as media
from test_r08_reasoning_only import env, authorize

pytestmark = pytest.mark.integration
ROOT=Path(__file__).resolve().parents[1]


def test_narrow_guard_install_does_not_import_provider_sdk():
    program=r'''
import sys,runpy,builtins,socket
sys.path.insert(0,sys.argv[1])
def deny(*a,**k):raise AssertionError('NETWORK')
socket.socket.connect=socket.getaddrinfo=deny
original=builtins.__import__
def imports(name,*a,**k):
 if name=='openai' or name.startswith('openai.'):raise AssertionError('SDK_IMPORTED_DURING_STARTUP')
 return original(name,*a,**k)
builtins.__import__=imports
g=runpy.run_path(sys.argv[2]);g['install']({},'/unused-no-state')
assert not any(k=='openai' or k.startswith('openai.') for k in sys.modules)
'''
    r=subprocess.run([sys.executable,'-B','-c',program,str(ROOT),str(ROOT/'deploy/server-b/one_job_guard.py')],capture_output=True,text=True)
    assert r.returncode==0,r.stderr


def provenance(tmp_path, *, compact=False):
    p=tmp_path/'media_provenance.json'
    value={'schema':media.MEDIA_PROVENANCE_SCHEMA,'updated_at':'historical-fixed','items':[{'kind':'photo','position':1,'working_path':'photos/field.jpg','working_sha256':'sha256:'+'a'*64,'outbound_derivatives':[]}]}
    p.write_text(json.dumps(value,indent=None if compact else 2)+'\n')
    local=NS(position=1,relative_path='photos/field.jpg',sha256='sha256:'+'a'*64)
    derivative=NS(position=1,slot='field',sha256='sha256:'+'b'*64,size_bytes=3,sanitizer_version='v1')
    bundle=NS(ordered_media=(derivative,),manifest=NS(bundle_sha256='sha256:'+'c'*64))
    return p,NS(ordered_media=(local,)),bundle

@pytest.mark.parametrize('compact',[False,True])
@pytest.mark.parametrize('kind',['media_free','no_match','duplicate'])
def test_noop_outbound_provenance_is_byte_and_inode_identical(tmp_path,monkeypatch,compact,kind):
    p,request,bundle=provenance(tmp_path,compact=compact)
    if kind=='duplicate':media.record_outbound_derivatives(tmp_path,request,bundle)
    elif kind=='media_free':request.ordered_media=();bundle.ordered_media=()
    else:request.ordered_media=()
    before=p.read_bytes();stat=p.stat()
    monkeypatch.setattr(media,'_now',lambda:'must-not-update')
    for _ in range(2):media.record_outbound_derivatives(tmp_path,request,bundle)
    assert p.read_bytes()==before
    assert (p.stat().st_ino,p.stat().st_mtime_ns)==(stat.st_ino,stat.st_mtime_ns)


def test_new_derivative_still_updates_and_conflict_fails(tmp_path,monkeypatch):
    p,request,bundle=provenance(tmp_path)
    monkeypatch.setattr(media,'_now',lambda:'new-time')
    media.record_outbound_derivatives(tmp_path,request,bundle)
    value=json.loads(p.read_text());assert value['updated_at']=='new-time'
    assert value['items'][0]['outbound_derivatives'][0]['bundle_sha256']==bundle.manifest.bundle_sha256
    before=p.read_bytes();request.ordered_media[0].sha256='sha256:'+'f'*64
    with pytest.raises(RuntimeError,match='working media hash'):media.record_outbound_derivatives(tmp_path,request,bundle)
    assert p.read_bytes()==before


def test_repeated_reasoning_prepare_preserves_existing_provenance(env):
    p=env.case/'media_provenance.json'
    before=p.read_bytes();authorize(env)
    job=env.driver().prepare(now=env.now)
    assert env.driver().prepare(now=env.now)==job
    assert p.read_bytes()==before

@pytest.mark.parametrize('expired',[False,True])
def test_prepared_lifecycle_inspection_never_grants_reauthorization(env,expired):
    from server_boundary.reasoning_lifecycle import inspect_prepared
    authorize(env);job=env.driver().prepare(now=env.now)
    before={str(p):p.read_bytes() for p in env.case.rglob('*') if p.is_file()}
    now=job.expires_at+timedelta(seconds=1) if expired else env.now
    assessment=inspect_prepared(env.driver(),now=now)
    assert assessment['classification']==('EXPIRED_UNDISPATCHED_CANDIDATE' if expired else 'PREPARED_UNDISPATCHED')
    assert not assessment['dispatch_allowed'] and not assessment['supersession_allowed']
    assert assessment['external_non_dispatch_proof']=='REQUIRED'
    assert {str(p):p.read_bytes() for p in env.case.rglob('*') if p.is_file()}==before
    if expired:
        from server_boundary.reasoning_only import ReasoningOnlyError
        with pytest.raises(ReasoningOnlyError):env.driver().prepare(now=now)
        with pytest.raises(ReasoningOnlyError):env.driver().authorize(operator='replacement',now=now,expires_at=now+timedelta(minutes=30))
        assert {str(p):p.read_bytes() for p in env.case.rglob('*') if p.is_file()}==before

@pytest.mark.parametrize('outcome',['success','timeout','death'])
def test_lazy_sdk_interception_still_consumes_once_across_clients(tmp_path,monkeypatch,outcome):
    from datetime import datetime,timezone
    from llm_execution.openai_provider import OpenAIProvider
    from llm_execution.anthropic_provider import AnthropicProvider
    from server_boundary.server_b import ServerBService
    from server_boundary.network_server import BoundaryRequestHandler
    specmod=importlib.util.spec_from_file_location('guard_under_test',ROOT/'deploy/server-b/one_job_guard.py')
    guard=importlib.util.module_from_spec(specmod);specmod.loader.exec_module(guard)
    # Register global hooks for restoration; native SDK itself is never imported.
    for cls,names in [(OpenAIProvider,['execute','_client_for_request']),(AnthropicProvider,['execute']),(ServerBService,['handle','reconcile','cancel_pending']),(BoundaryRequestHandler,['do_POST'])]:
        for name in names:monkeypatch.setattr(cls,name,getattr(cls,name))
    fence_root=tmp_path/'lineage';fence_root.mkdir()
    monkeypatch.setenv('AGROPIPE_RONLY_FENCE_ROOT',str(fence_root))
    calls=[];payload={'model':'synthetic'}
    def create(**kwargs):
        calls.append(kwargs)
        if outcome=='timeout':raise TimeoutError()
        if outcome=='death':raise KeyboardInterrupt()
        return NS(usage=None,service_tier='default',model='synthetic',id='fake',_request_id='fake',status='completed')
    def client(*a):
        result=NS(max_retries=0,base_url='https://api.openai.com/v1/')
        result.responses=NS(_client=result,create=create);return result
    monkeypatch.setattr(OpenAIProvider,'_client_for_request',client)
    spec={'job_id':'synthetic','expires_at':(datetime.now(timezone.utc)+timedelta(minutes=5)).isoformat(),'payload_sha256':guard.digest(payload)}
    scope=guard.install(spec,tmp_path)
    resource=OpenAIProvider._client_for_request(None,890).responses
    with pytest.raises(guard.Closed):resource.create(**payload)
    assert not calls
    scope.publish('provider-entry.json',{'synthetic':True});scope.provider_entered=True
    if outcome=='success':resource.create(**payload)
    else:
        with pytest.raises(TimeoutError if outcome=='timeout' else KeyboardInterrupt):resource.create(**payload)
    with pytest.raises(FileExistsError):OpenAIProvider._client_for_request(None,890).responses.create(**payload)
    with pytest.raises(guard.Closed):guard.Scope(spec,tmp_path).available()
    assert len(calls)==1 and (tmp_path/'sdk-intent.json').exists() and (tmp_path/'native-terminal.json').exists()

@pytest.mark.parametrize('mutation',['intent','state','binding','clock'])
def test_lifecycle_unsafe_or_corrupt_state_never_becomes_renewable(env,mutation):
    from server_boundary.reasoning_lifecycle import inspect_prepared
    from server_boundary.store import AJobStore
    from server_boundary.contracts import RemoteJobStatus
    from server_boundary.reasoning_only import ReasoningOnlyError
    authorize(env);job=env.driver().prepare(now=env.now);driver=env.driver()
    if mutation=='intent':(driver.root/'dispatch-intent.json').write_text('unknown marker')
    if mutation=='state':
        AJobStore(env.case).append_event(job.job_id,RemoteJobStatus.SENT)
        AJobStore(env.case).append_event(job.job_id,RemoteJobStatus.UNKNOWN_AMBIGUOUS)
    if mutation=='binding':(driver.root/'prepared.json').write_text('{}')
    if mutation in ['binding','clock']:
        with pytest.raises((ReasoningOnlyError,ValueError,KeyError)):
            inspect_prepared(driver,now=env.now.replace(tzinfo=None) if mutation=='clock' else env.now)
    else:
        result=inspect_prepared(driver,now=env.now)
        assert result['classification']=='CONSUMED_OR_UNSAFE'
        assert not result['supersession_allowed'] and not result['dispatch_allowed']
