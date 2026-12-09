"""Temporary operator guard: narrow the existing runtime to one exact job.

No provider settings change. No new wire/authorization protocol. Durable guards
consume permission before native SDK access; restart never resets them.
"""
import json, os, pathlib, hashlib, threading, datetime, socket, ipaddress
from contextlib import contextmanager

def digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()

class Closed(RuntimeError): pass

class Scope:
    def __init__(self,spec,state,*,clock=None,a_keys=None,b_keys=None):
        self.spec=spec;self.state=pathlib.Path(state);self.lock=threading.Lock()
        self.clock=clock or (lambda:datetime.datetime.now(datetime.timezone.utc))
        self.a_keys,self.b_keys=a_keys,b_keys
        self.provider_entered=False
        self.local=threading.local()
    @contextmanager
    def admission(self):
        from server_boundary.reasoning_supersession import b_admission
        if getattr(self.local,'admitted',False):
            yield
            return
        from server_boundary.reasoning_scope_migration import existing_lineage_lock
        from server_boundary.reasoning_supersession import b_root
        boundary=existing_lineage_lock(b_root()/'.lock') if 'successor_complete' in self.spec else b_admission()
        with boundary:
            self.local.admitted=True
            try:yield
            finally:self.local.admitted=False
    def check_time(self):
        if self.clock()>=datetime.datetime.fromisoformat(self.spec['expires_at'].replace('Z','+00:00')):raise Closed('expired one-job window')
    def available(self):
        from server_boundary.reasoning_supersession import require_b_unfenced
        if 'successor_complete' in self.spec:
            self.successor()
            if (self.state.is_symlink() or self.state.resolve()!=self.state.absolute()
                or not self.state.is_dir() or any(self.state.iterdir())):raise Closed('unknown or consumed successor execution ledger')
        else:
            try:require_b_unfenced()
            except ValueError as exc:raise Closed('lineage admission closed') from exc
        self.check_time()
        if any((self.state/n).exists() for n in ('provider-entry.json','sdk-intent.json','native-terminal.json')):raise Closed('one-job window consumed')
    def successor(self):
        from server_boundary.reasoning_successor import verify_b_completion
        from server_boundary.reasoning_only import _source_root
        ak=self.a_keys if self.a_keys is not None else {k:bytes.fromhex(v) for k,v in json.loads(os.environ['AGROPIPE_A_HMAC_KEYS']).items()}
        bk=self.b_keys if self.b_keys is not None else {os.environ['AGROPIPE_B_SIGNING_KEY_ID']:bytes.fromhex(os.environ['AGROPIPE_B_SIGNING_SECRET_HEX'])}
        self.a_keys,self.b_keys=ak,bk
        c,a=verify_b_completion(self.spec['successor_complete'],a_keys=ak,b_keys=bk,now=self.clock(),source_root=_source_root())
        job=c['plan']['job'];scope=a['scope'];spec=self.spec
        if (spec['job_id']!=job['job_id'] or spec['request_checksum']!=job['request_checksum']
            or spec['route_binding']!=job['route'] or spec['release']!=scope['release']
            or spec['profile_sha256']!=scope['profile_sha256'] or spec['b_input_manifest_hash']!=scope['b_input_manifest_hash']
            or datetime.datetime.fromisoformat(spec['expires_at'].replace('Z','+00:00'))!=datetime.datetime.fromisoformat(a['expires_at'])):
            raise Closed('operator scope outside complete successor issuance')
        return c,a
    def publish(self,name,value):
        p=self.state/name
        with p.open('xb') as f:
            f.write(json.dumps(value,sort_keys=True).encode());f.flush();os.fsync(f.fileno())
        fd=os.open(self.state,os.O_RDONLY)
        try:os.fsync(fd)
        finally:os.close(fd)
    def job(self,job):
        if 'successor_complete' in self.spec:
            c,_=self.successor()
            if job.model_dump(mode='json',by_alias=True)!=c['plan']['job']:raise Closed('job outside complete issuance')
        s=self.spec
        if (job.job_id!=s['job_id'] or job.request_checksum!=s['request_checksum']
            or job.stage.value!='reasoning' or job.attempt_number!=1 or job.ordered_media
            or job.route.model_dump(mode='json')!=s['route_binding']):raise Closed('outside exact Reasoning job')
        self.available()
    def provider(self,provider,request,inputs):
        if 'successor_complete' in self.spec:
            from server_boundary.reasoning_successor import require_b_context
            require_b_context()
        self.available()
        s=self.spec
        if request.stage.value!='reasoning' or request.attempt_number!=1 or request.ordered_media:raise Closed('only media-free Reasoning attempt 1')
        payload,timeout=provider._request_payload(request,inputs)
        if (request.stage.value!='reasoning' or request.attempt_number!=1 or request.ordered_media
            or request.request_id!='req_'+s['job_id'].removeprefix('job_')
            or request.input_manifest_hash!=s['b_input_manifest_hash']
            or digest(payload)!=s['payload_sha256'] or timeout!=900):raise Closed('provider inputs outside scope')
        from llm_execution.evidence import prepare_execution
        from llm_execution.contracts import RetryPolicy
        p=prepare_execution(provider,request,inputs,RetryPolicy(),profile_id='r08-cost-profile-1').profile
        if p.sha256!=s['profile_sha256']:raise Closed('profile drift')
        self.publish('provider-entry.json',{'job_id':s['job_id'],'at':datetime.datetime.now(datetime.timezone.utc).isoformat()})
        self.provider_entered=True
    def native(self,resource,kwargs,call):
        with self.admission():
            return self._native_admitted(resource,kwargs,call)
    def _native_admitted(self,resource,kwargs,call):
        if 'successor_complete' in self.spec:
            from server_boundary.reasoning_successor import require_b_context
            require_b_context()
            self.successor()
        with self.lock:
            self.check_time()
            if not self.provider_entered or digest(kwargs)!=self.spec['payload_sha256']:raise Closed('SDK request outside scope')
            if resource._client.max_retries!=0 or str(resource._client.base_url)!='https://api.openai.com/v1/':raise Closed('unexpected SDK endpoint/retries')
            self.publish('sdk-intent.json',{'job_id':self.spec['job_id'],'payload_sha256':self.spec['payload_sha256'],'at':datetime.datetime.now(datetime.timezone.utc).isoformat()})
        record={'job_id':self.spec['job_id'],'provider_requests_reserved':1}
        try:
            response=call()
            usage=getattr(response,'usage',None)
            record.update(native_usage=usage.model_dump(mode='json') if usage is not None else None,
                actual_service_tier=getattr(response,'service_tier',None),returned_model=getattr(response,'model',None),
                provider_response_id=getattr(response,'id',None),provider_http_request_id=getattr(response,'_request_id',None),
                response_status=getattr(response,'status',None),native_returned=True)
            return response
        except BaseException as exc:
            record.update(native_returned=False,exception_type=type(exc).__name__)
            raise
        finally:
            record['at']=datetime.datetime.now(datetime.timezone.utc).isoformat()
            self.publish('native-terminal.json',record)

def install(spec,state):
    from server_boundary.network_server import BoundaryRequestHandler
    from server_boundary.server_b import ServerBService
    from llm_execution.openai_provider import OpenAIProvider
    from llm_execution.anthropic_provider import AnthropicProvider
    scope=Scope(spec,state)
    handle,execute,client_for_request,post=ServerBService.handle,OpenAIProvider.execute,OpenAIProvider._client_for_request,BoundaryRequestHandler.do_POST
    def no(*a,**k):raise Closed('unrelated dispatch forbidden')
    def narrow_handle(self,serialized,**kwargs):
        with scope.admission():
            job,*_=self._open_job(serialized,now=kwargs.get('now'),content=True)
            scope.job(job)
            if 'successor_complete' in spec:
                from server_boundary.reasoning_successor import b_request
                from server_boundary.reasoning_only import _source_root
                with b_request(job,complete=spec['successor_complete'],a_keys=scope.a_keys,b_keys=scope.b_keys,now=scope.clock(),source_root=_source_root()):
                    return handle(self,serialized,**kwargs)
            return handle(self,serialized,**kwargs)
    def narrow_execute(self,request,inputs):
        with scope.admission():
            with scope.lock:scope.provider(self,request,inputs)
            return execute(self,request,inputs)
    def narrow_client(self, timeout_seconds):
        # Native SDK imports occur only inside the authorized provider execution.
        client = client_for_request(self, timeout_seconds)
        resource = client.responses
        create = resource.create
        resource.create = lambda **kwargs: scope.native(resource, kwargs, lambda: create(**kwargs))
        return client
    def narrow_post(self):
        try:
            if self.path!='/v1/jobs/execute':raise Closed('only execute path')
            scope.available()
        except (Closed, ValueError):
            self.close_connection=True;self._send_json(503,{'error':'one_job_guard_closed'});return
        return post(self)
    ServerBService.handle=narrow_handle
    ServerBService.reconcile=ServerBService.cancel_pending=no
    OpenAIProvider.execute=narrow_execute
    AnthropicProvider.execute=no
    OpenAIProvider._client_for_request=narrow_client
    BoundaryRequestHandler.do_POST=narrow_post
    return scope

def pin_network(spec):
    addresses=set(spec['openai_ipv4'])
    for ip in addresses:
        if not ipaddress.ip_address(ip).is_global:raise Closed('nonpublic provider address')
    connect=socket.socket.connect
    def guarded_connect(self,address):
        if not isinstance(address,tuple) or address[0] not in addresses or address[1]!=443:raise Closed('outbound address forbidden')
        return connect(self,address)
    def guarded_dns(host,port,*a,**kw):
        if host not in ('api.openai.com',b'api.openai.com') or port!=443:raise Closed('DNS target forbidden')
        return [(socket.AF_INET,socket.SOCK_STREAM,socket.IPPROTO_TCP,'',(ip,443)) for ip in sorted(addresses)]
    socket.socket.connect=guarded_connect
    socket.socket.connect_ex=lambda *a,**k: (_ for _ in ()).throw(Closed('connect_ex forbidden'))
    socket.getaddrinfo=guarded_dns

if __name__=='__main__':
    import sys,runpy
    release=pathlib.Path(sys.argv[1]).resolve(strict=True)
    spec=json.loads(pathlib.Path(sys.argv[2]).read_bytes())
    if release.name!=spec['release'] or os.environ.get('AGROPIPE_B_EXPECTED_RELEASE_SHA')!=release.name:raise Closed('release mismatch')
    sys.path.insert(0,str(release))
    scope=install(spec,sys.argv[3]);pin_network(spec)
    sys.argv=['server_boundary.b_service','serve']
    runpy.run_module('server_boundary.b_service',run_name='__main__')
