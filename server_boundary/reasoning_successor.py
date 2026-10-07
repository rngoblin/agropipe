"""Bounded operator issuance. No transport, provider, cleanup or implicit issuance.

A consume is irreversible. All subsequent publications resume its exact plan.
The old RONLY root remains immutable; this module never grants an old job access.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from decimal import Decimal
import os
from pathlib import Path

from llm_execution.contracts import LLMRequest, StageName
from llm_execution.storage import canonical_json_bytes as disk_bytes
from . import reasoning_only as ro, reasoning_scope_migration as m
from . import reasoning_supersession as s
from .bundle import OutboundBundleStore
from .contracts import AJobEventV1, AJobMappingV1, RemoteJobStatus, parse_remote_job
from .security import (calculate_job_checksum, calculate_job_payload_hash,
                       canonical_json_bytes, sha256_bytes, verify_job_integrity)
from .server_a import _build_media_bindings, _media_binding_hash
from .store import AJobStore

DOMAIN=b'agro.r08-successor/v1\x00'
A_RECORDS=frozenset({'successor-consume.json','successor-complete.json','successor'})
B_RECORDS=frozenset({'successor-ack.json'})
_A_LAUNCH=ContextVar('r08_successor_A_launch',default=None)
_B_LAUNCH=ContextVar('r08_successor_B_launch',default=None)


def seal(kind,material,key_id,secret):
    material=dict(material,kind=kind,schema='agro.r08-successor/v1',signer_key_id=key_id)
    return ro._seal(material,secret,domain=DOMAIN)


def opened(record,kind,keys):
    key=record['material']['signer_key_id']
    if key not in keys:raise s.Hold('unknown successor signer')
    material=ro._open(record,keys[key],domain=DOMAIN)
    if material.get('kind')!=kind or material.get('schema')!='agro.r08-successor/v1':
        raise s.Hold('wrong successor record domain/kind')
    return material


def publish(path,record,*,hook=None,label):
    """Never replace, truncate, renew or repair an existing record."""
    path=Path(path)
    if path.parent.is_symlink() or not path.parent.is_dir():raise s.Hold('missing publication parent')
    if os.path.lexists(path):
        if s._record(path)!=record:raise s.Hold('immutable publication conflict')
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
        try:
            os.fsync(fd)
            if hook:hook(label+'_file_fsync')
        finally:os.close(fd)
        fd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(fd)
        finally:os.close(fd)
        if hook:hook(label+'_dir_fsync')
        return
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    try:
        with os.fdopen(fd,'wb',closefd=False) as f:f.write(disk_bytes(record));f.flush()
        os.fsync(fd)
        if hook:hook(label+'_file_fsync')
    finally:os.close(fd)
    fd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
    try:os.fsync(fd)
    finally:os.close(fd)
    if hook:hook(label+'_dir_fsync')


def _scope(chain,scope,a_keys,b_keys):
    root=m.verify_chain(chain,a_keys=a_keys,b_keys=b_keys)
    return dict(scope,**{k:root['capability'][k] for k in ['case_root','provenance_sha256','historical_job_id']})


def _identity(root,scope,request,bundle):
    # No action, clock, authorization, route or deployment can select ordinal 2.
    semantic=request.model_dump(mode='json')
    for name in ['created_at','request_id']:semantic.pop(name)
    return m.digest(dict(domain='agro.r08-successor-identity/v1',lineage=root,
        ordinal=1,request=semantic,bundle_sha256=bundle.manifest.bundle_sha256,
        capability={k:scope[k] for k in ['stage','scope','profile_id','profile_sha256',
            'a_input_manifest_hash','b_input_manifest_hash','case_root','provenance_sha256','historical_job_id']}))


def validate_authorization(record,*,chain,state,a_keys,b_keys,now):
    a=opened(record,'authorization',a_keys)
    if set(a)!={'kind','schema','signer_key_id','operator','action','authorized_at','expires_at',
                'cost_cap_usd','scope','resolution_sha256','chain_sha256','inspection','bundle',
                'clearance','successor_id','identity_sha256'}:raise s.Hold('authorization fields')
    root=m.verify_chain(chain,a_keys=a_keys,b_keys=b_keys)
    if (a['scope']!=_scope(chain,state['scope'],a_keys,b_keys)
            or a['resolution_sha256']!=state['previous'] or a['chain_sha256']!=root['chain_sha256']
            or state['pending'] is not None or not a['operator'].strip() or not a['action'].strip()):
        raise s.Hold('live authorization lineage/scope')
    start=ro._time(datetime.fromisoformat(a['authorized_at']));end=ro._time(datetime.fromisoformat(a['expires_at']))
    if not start<=ro._time(now)<end or not 960<=(end-start).total_seconds()<=3600:
        raise s.Hold('live authorization expired/future/invalid lifetime')
    if not (end-start).total_seconds().is_integer() or (end-ro._time(now)).total_seconds()<960:
        raise s.Hold('insufficient full stage lifetime')
    cap=Decimal(a['cost_cap_usd'])
    if not cap.is_finite() or cap<=0:raise s.Hold('invalid operator risk cap')
    from .contracts import OutboundBundleV1, PrivacyClearanceRecordV1
    from .bundle import verify_clearance
    bundle=OutboundBundleV1.model_validate(a['bundle'])
    clearance=PrivacyClearanceRecordV1.model_validate(a['clearance'])
    ro.verify_outbound_bundle(bundle);ro.verify_outbound_content_clear(bundle);verify_clearance(bundle,clearance)
    i=a['inspection'];r=LLMRequest.model_validate(i['request']);ro._reasoning(r)
    original=chain['authorization']['material']
    def immutable_request(value):
        value=LLMRequest.model_validate(value).model_dump(mode='json')
        value.pop('created_at')
        return value
    if immutable_request(i['request'])!=immutable_request(original['request']):
        raise s.Hold('permission cannot select different immutable request material')
    if bundle.manifest.bundle_sha256!=original['bundle_sha256']:
        raise s.Hold('permission cannot select a different historical bundle')
    prefix='remote_bundles/'+bundle.manifest.bundle_sha256[7:]+'/'
    for filename,value in [('bundle.json',a['bundle']),('privacy_clearance.json',a['clearance'])]:
        if root['plan']['a_files'].get(prefix+filename)!=sha256_bytes(disk_bytes(value)):
            raise s.Hold('canonical bundle/clearance differs from authenticated root inventory')
    identity=_identity(root['chain_sha256'],a['scope'],r,bundle)
    if (a['identity_sha256']!=identity or a['successor_id']!='job_'+identity[7:39]
        or a['successor_id']==root['plan']['old']['job_id']
        or m.digest(i['provenance'])!=a['scope']['provenance_sha256']
        or r.input_manifest_hash!=a['scope']['a_input_manifest_hash']
        or i['b_input_manifest_hash']!=a['scope']['b_input_manifest_hash']
        or i['bundle_sha256']!=bundle.manifest.bundle_sha256
        or i['deployment_sha256']!=a['scope']['deployment_sha256']
        or r.created_at!=start or bundle.manifest.source_revision_hash!=r.case_revision
        or bundle.manifest.stage!=StageName.REASONING or bundle.ordered_media):
        raise s.Hold('authorization semantic material')
    return a


def job_plan(auth,route,case_operation_identity):
    """Pure deterministic v1.2 plan; never calls generic create_job/bind."""
    r=LLMRequest.model_validate(auth['inspection']['request']);ro._reasoning(r)
    from .contracts import OutboundBundleV1, PrivacyClearanceRecordV1
    bundle=OutboundBundleV1.model_validate(auth['bundle'])
    clearance=PrivacyClearanceRecordV1.model_validate(auth['clearance'])
    if (route.release!=auth['scope']['release'] or route.route_id!=auth['scope']['route_id']
        or route.sha256!=auth['scope']['route_sha256'] or r.generation!=route.for_stage('reasoning').generation):
        raise s.Hold('planned route/generation drift')
    identity=auth['identity_sha256'][7:];job_id='job_'+identity[:32]
    payload=dict(schema='agro.remote_llm.job/v1.2',protocol_version='1.2',job_id=job_id,
        correlation_id='corr_'+m.digest(dict(purpose='successor-correlation',identity=identity))[7:39],
        stage='reasoning',prompt_id=r.prompt_id,prompt_version=r.prompt_version,prompt_hash=r.prompt_hash,
        expected_output_schema=r.expected_output_schema,outbound_bundle=bundle.manifest.model_dump(mode='json',by_alias=True),
        privacy_clearance=clearance.public_proof.model_dump(mode='json',by_alias=True),
        input_artifacts=[i.model_dump(mode='json',by_alias=True) for i in bundle.input_artifacts],ordered_media=[],
        generation=r.generation.model_dump(mode='json'),attempt_number=1,created_at=auth['authorized_at'],expires_at=auth['expires_at'],
        route=route.binding('reasoning').model_dump(mode='json'))
    payload['payload_sha256']=calculate_job_payload_hash(payload)
    payload.update(idempotency_key='idem_'+identity,request_checksum='sha256:'+'0'*64)
    payload=parse_remote_job(payload).model_dump(mode='json',by_alias=True)
    payload['request_checksum']=calculate_job_checksum(payload);job=parse_remote_job(payload)
    media=_build_media_bindings(r,bundle)
    mapping=AJobMappingV1(job_id=job_id,correlation_id=job.correlation_id,local_case_id=r.case_id,
        local_case_revision=r.case_revision,local_request_id=r.request_id,local_input_manifest_hash=r.input_manifest_hash,
        expected_b_input_manifest_hash=auth['scope']['b_input_manifest_hash'],media_bindings=media,
        media_binding_sha256=_media_binding_hash(media),stage=r.stage,expected_output_schema=r.expected_output_schema,
        remote_request_checksum=job.request_checksum,outbound_bundle_sha256=bundle.manifest.bundle_sha256,
        privacy_clearance_id=clearance.clearance_id,idempotency_key=job.idempotency_key,
        created_at=job.created_at,expires_at=job.expires_at)
    return dict(job=job.model_dump(mode='json',by_alias=True),mapping=mapping.model_dump(mode='json'),
                request=r.model_dump(mode='json'),case_operation_identity=case_operation_identity)


def verify_consume(record,*,a_keys,b_keys,now):
    c=opened(record,'consume',a_keys)
    if set(c)!={'kind','schema','signer_key_id','authorization','chain','a_view','b_view','target','plan','at'}:
        raise s.Hold('consume fields')
    state=m.validate_views(c['a_view'],c['b_view'],chain=c['chain'],a_keys=a_keys,b_keys=b_keys)
    root=m.verify_chain(c['chain'],a_keys=a_keys,b_keys=b_keys)
    if m.verify_target(c['target'],root['capability'],a_keys=a_keys)!=state['scope']:
        raise s.Hold('consume deployment mismatch')
    a=validate_authorization(c['authorization'],chain=c['chain'],state=state,a_keys=a_keys,b_keys=b_keys,now=now)
    if ro._time(datetime.fromisoformat(c['at']))<datetime.fromisoformat(a['authorized_at']) or datetime.fromisoformat(c['at'])>now:
        raise s.Hold('consume clock')
    route=ro.ExecutionRoute.model_validate(c['target']['material']['route'])
    if c['plan']!=job_plan(a,route,c['plan']['case_operation_identity']):raise s.Hold('consume job plan mismatch')
    return c,a


class AIssuer:
    def __init__(self,driver,migration_store,*,hook=None):
        if (migration_store.role!='A' or migration_store.root!=s.a_root(driver.case)/'migrations'
            or migration_store.lock!=driver.root/'.lock' or migration_store.a_keys!=driver.a_keys
            or migration_store.b_keys!=driver.b_keys or migration_store.key_id!=driver.key_id
            or migration_store.secret!=driver.secret):raise s.Hold('exact A production lineage/lock required')
        self.driver,self.store,self.hook=driver,migration_store,hook
        self.parent=s.a_root(driver.case);self.root=self.parent/'successor'
        self.consume_path=self.parent/'successor-consume.json'
        self.complete_path=self.parent/'successor-complete.json'

    def _canonical(self,at):
        if self.driver.routes is None or self.driver.routes.route(self.driver.route.route_id)!=self.driver.route:
            raise s.Hold('R06 route body mismatch')
        i=self.driver.inspect(at=at)
        r=LLMRequest.model_validate(i['request']);inputs=ro.hydrate_request(r,self.driver.case)
        artifacts,media=ro.sanitize_provider_inputs(r,inputs)
        candidate=ro.build_outbound_bundle(stage=r.stage,source_revision_hash=r.case_revision,
            artifacts=artifacts,media=media,created_at=r.created_at)
        bundle,clearance=OutboundBundleStore(self.driver.case).resolve_existing(candidate)
        i=dict(i,bundle_sha256=bundle.manifest.bundle_sha256)
        return i,bundle,clearance

    def authorization(self,*,operator,action,now,expires_at,cost_cap_usd):
        # Explicit signing only; never writes or consumes a slot.
        with self.store._locked():
            if os.path.lexists(self.consume_path):raise s.Hold('slot already consumed')
            m.store_a(self.driver,self.store.chain,now=now).verify_state(None)
            # Authorization names the latest fully mirrored local resolution;
            # consume still requires a fresh authenticated joint observation.
            view=self.store.view()
            resolved=[v for k,v in sorted(view.items()) if k.endswith('.resolved.json')]
            if not resolved:raise s.Hold('completed migration required')
            latest=resolved[-1];proposal=latest['material']['commit']['material']['accept']['material']['proposal']
            scope=proposal['material']['scope'];root=m.verify_chain(self.store.chain,a_keys=self.store.a_keys,b_keys=self.store.b_keys)
            i,bundle,clearance=self._canonical(now)
            scope=_scope(self.store.chain,scope,self.store.a_keys,self.store.b_keys)
            identity=_identity(root['chain_sha256'],scope,LLMRequest.model_validate(i['request']),bundle)
            return seal('authorization',dict(operator=operator,action=action,authorized_at=ro._time(now).isoformat(),
                expires_at=ro._time(expires_at).isoformat(),cost_cap_usd=str(cost_cap_usd),scope=scope,
                resolution_sha256=latest['sha256'],chain_sha256=root['chain_sha256'],inspection=i,
                bundle=bundle.model_dump(mode='json',by_alias=True),clearance=clearance.model_dump(mode='json',by_alias=True),
                successor_id='job_'+identity[7:39],identity_sha256=identity),self.store.key_id,self.store.secret)

    def consumed(self):
        """Read-only audit record, not a publication/durability acknowledgement."""
        return s._record(self.consume_path)

    def resume(self,*,now):
        """Explicit recovery only; re-establish durability of the same consume."""
        with self.store._locked():
            record=self.consumed();self._verify(record,now)
            publish(self.consume_path,record,hook=self.hook,label='consume')
            return record

    def consume(self,authorization,*,observation,nonce,now):
        with self.store._locked():
            if os.path.lexists(self.consume_path):
                record=self.consumed();self._verify(record,now)
                if record['material']['authorization']!=authorization:raise s.Hold('slot consumed by another authorization')
                publish(self.consume_path,record,hook=self.hook,label='consume')
                return record
            local=self.store.view();remote=self.store._remote(observation,nonce,now)
            state=m.validate_views(local,remote,chain=self.store.chain,a_keys=self.store.a_keys,b_keys=self.store.b_keys)
            a=validate_authorization(authorization,chain=self.store.chain,state=state,a_keys=self.store.a_keys,b_keys=self.store.b_keys,now=now)
            target=ro._read(self.driver.deployment_manifest);m.store_a(self.driver,self.store.chain,now=now).verify_state(target)
            i,bundle,clearance=self._canonical(datetime.fromisoformat(a['authorized_at']))
            if i!=a['inspection'] or bundle.model_dump(mode='json',by_alias=True)!=a['bundle'] or clearance.model_dump(mode='json',by_alias=True)!=a['clearance']:
                raise s.Hold('canonical authorized material changed')
            caseop=ro._read(self.driver.case/'remote_jobs/case_operation_identity.json')['identity']
            plan=job_plan(a,self.driver.route,caseop)
            record=seal('consume',dict(authorization=authorization,chain=self.store.chain,a_view=local,b_view=remote,
                target=target,plan=plan,at=ro._time(now).isoformat()),self.store.key_id,self.store.secret)
            verify_consume(record,a_keys=self.store.a_keys,b_keys=self.store.b_keys,now=now)
            publish(self.consume_path,record,hook=self.hook,label='consume')
            return record

    def _verify(self,record,now):
        c,a=verify_consume(record,a_keys=self.store.a_keys,b_keys=self.store.b_keys,now=now)
        if c['chain']!=self.store.chain or self.store._view(issuance_records=A_RECORDS)!=c['a_view']:
            raise s.Hold('frozen A lineage mismatch')
        if ro._read(self.driver.deployment_manifest)!=c['target']:raise s.Hold('current deployment drift')
        self.driver._route()
        if self.root.is_symlink():raise s.Hold('successor directory symlink')
        if self.root.exists() and (not self.root.is_dir() or {p.name for p in self.root.iterdir()}-{'authorization.json','binding.json','dispatch-intent.json','transport-launch.json'}):raise s.Hold('unknown successor state')
        i,bundle,clearance=self._canonical(datetime.fromisoformat(a['authorized_at']))
        if i!=a['inspection'] or bundle.model_dump(mode='json',by_alias=True)!=a['bundle'] or clearance.model_dump(mode='json',by_alias=True)!=a['clearance']:
            raise s.Hold('immutable canonical material drift')
        root=m.verify_chain(c['chain'],a_keys=self.store.a_keys,b_keys=self.store.b_keys)
        expected=root['plan']['a_files'];actual=s.snapshot(self.driver.case,exclude=self.parent)
        prefix='remote_jobs/'+a['successor_id']+'/'
        extras={k for k in actual if k not in expected}
        if any(not k.startswith(prefix) and k!='remote_jobs/.locks/'+a['successor_id']+'.lock' for k in extras):
            raise s.Hold('unknown case state')
        if any(actual.get(k)!=v for k,v in expected.items()):raise s.Hold('old audit evidence changed')
        op=Path(root['plan']['a_operator_state'])
        if s.snapshot(op)!=root['plan']['a_operator_files']:raise s.Hold('old launch evidence drift')
        return c,a

    def publish(self,ack,*,now):
        with self.store._locked():
            record=self.consumed();c,a=self._verify(record,now)
            b=opened(ack,'ack',self.store.b_keys)
            if set(b)!={'kind','schema','signer_key_id','consume','at'} or b['consume']!=record:
                raise s.Hold('missing/conflicting B agreement')
            if not datetime.fromisoformat(c['at'])<=datetime.fromisoformat(b['at'])<=now:raise s.Hold('B ack clock')
            if self.root.is_symlink():raise s.Hold('successor state symlink')
            if not self.root.exists():
                self.root.mkdir(mode=0o700)
                fd=os.open(self.parent,os.O_RDONLY);os.fsync(fd);os.close(fd)
            if {p.name for p in self.root.iterdir()}-{'authorization.json','binding.json'}:
                raise s.Hold('unknown or already dispatched issuance state')
            publish(self.root/'authorization.json',c['authorization'],hook=self.hook,label='authorization')
            job=parse_remote_job(c['plan']['job'])
            binding=self.driver.routes.bind(job.job_id,'reasoning',authorized_route=self.driver.route,allowed_routes=(self.driver.route,))
            if binding!=job.route:raise s.Hold('published route differs from plan')
            if self.hook:self.hook('route_binding')
            AJobStore(self.driver.case).publish_successor(c['plan'],ack=ack,a_keys=self.store.a_keys,b_keys=self.store.b_keys,now=now,hook=self.hook)
            binding_record=seal('binding',dict(consume_sha256=record['sha256'],ack_sha256=ack['sha256'],
                authorization_sha256=c['authorization']['sha256'],job_id=job.job_id,request_checksum=job.request_checksum,
                scope=a['scope']),self.store.key_id,self.store.secret)
            publish(self.root/'binding.json',binding_record,hook=self.hook,label='binding')
            complete=seal('complete',dict(consume=record,ack=ack,binding=binding_record),self.store.key_id,self.store.secret)
            publish(self.complete_path,complete,hook=self.hook,label='complete')
            return complete

    def prepared(self,*,now):
        record=self.consumed();c,a=self._verify(record,now)
        done=s._record(self.complete_path);d=opened(done,'complete',self.store.a_keys)
        if set(d)!={'kind','schema','signer_key_id','consume','ack','binding'} or d['consume']!=record:
            raise s.Hold('issuance incomplete')
        ack=opened(d['ack'],'ack',self.store.b_keys)
        if set(ack)!={'kind','schema','signer_key_id','consume','at'} or ack['consume']!=record:raise s.Hold('B agreement differs')
        if not datetime.fromisoformat(c['at'])<=datetime.fromisoformat(ack['at'])<=now:raise s.Hold('B agreement clock')
        expected=seal('binding',dict(consume_sha256=record['sha256'],ack_sha256=d['ack']['sha256'],
            authorization_sha256=c['authorization']['sha256'],job_id=a['successor_id'],request_checksum=c['plan']['job']['request_checksum'],scope=a['scope']),self.store.key_id,self.store.secret)
        if d['binding']!=expected or s._record(self.root/'binding.json')!=expected or s._record(self.root/'authorization.json')!=c['authorization']:
            raise s.Hold('issuance binding mismatch')
        store=AJobStore(self.driver.case);job=store.load_remote_job(a['successor_id'])
        directory=store.job_dir(job.job_id)
        if {p.name for p in directory.iterdir()}!={'mapping.json','local_request.json','remote_job.json','events'}:raise s.Hold('unknown published job state')
        for name,key in [('mapping.json','mapping'),('local_request.json','request'),('remote_job.json','job')]:
            if s._record(directory/name)!=c['plan'][key]:raise s.Hold('noncanonical or changed successor snapshot')
        events=store.events(job.job_id)
        if not events or {p.name for p in (directory/'events').iterdir()}!={f'{e.sequence:04d}_{e.status.value}.json' for e in events}:raise s.Hold('unknown successor journal state')
        created=AJobEventV1(sequence=1,job_id=job.job_id,status=RemoteJobStatus.CREATED,occurred_at=job.created_at)
        if s._record(directory/'events'/'0001_created.json')!=created.model_dump(mode='json'):raise s.Hold('changed successor creation event')
        if job.model_dump(mode='json',by_alias=True)!=c['plan']['job'] or store.load_mapping(job.job_id).model_dump(mode='json')!=c['plan']['mapping'] or store.load_request(job.job_id).model_dump(mode='json')!=c['plan']['request']:
            raise s.Hold('published successor differs from plan')
        if self.driver.routes.binding(job.job_id)!=job.route:raise s.Hold('R06 binding mismatch')
        verify_job_integrity(job)
        return job


class BIssuer:
    def __init__(self,migration_store,*,hook=None):
        if (migration_store.role!='B' or migration_store.root!=s.b_root()/'migrations'
            or migration_store.lock!=s.b_root()/'.lock' or not hasattr(migration_store,'_issuer_b_context')):
            raise s.Hold('exact B production factory/lineage/lock required')
        import copy
        self.context=copy.deepcopy(migration_store._issuer_b_context)
        self.store,self.hook=migration_store,hook
        self.path=self.store.root.parent/'successor-ack.json'

    def reserve(self,consume,*,now):
        with self.store._locked():
            c,a=verify_consume(consume,a_keys=self.store.a_keys,b_keys=self.store.b_keys,now=now)
            if c['chain']!=self.store.chain or self.store._view(issuance_records=B_RECORDS)!=c['b_view']:
                raise s.Hold('B latest deployment/lineage mismatch')
            m.store_b(**self.context).verify_state(c['target'])
            if os.path.lexists(self.path):
                record=s._record(self.path);b=opened(record,'ack',self.store.b_keys)
                if set(b)!={'kind','schema','signer_key_id','consume','at'} or b['consume']!=consume:raise s.Hold('B slot already reserved')
                if not datetime.fromisoformat(c['at'])<=datetime.fromisoformat(b['at'])<=now:raise s.Hold('B reservation clock')
                publish(self.path,record,hook=self.hook,label='b_ack')
                return record
            record=seal('ack',dict(consume=consume,at=ro._time(now).isoformat()),self.store.key_id,self.store.secret)
            publish(self.path,record,hook=self.hook,label='b_ack')
            return record


@contextmanager
def launch(driver,issuer,*,now):
    """Live driver invocation; disk intent is never a reusable launch token."""
    if issuer.driver is not driver:raise s.Hold('driver/issuer mismatch')
    with issuer.store._locked():
        job=issuer.prepared(now=now)
        if AJobStore(driver.case).status(job.job_id)!=RemoteJobStatus.CREATED:raise s.Hold('successor already left CREATED')
        for name in ['dispatch-intent.json','transport-launch.json']:
            if os.path.lexists(issuer.root/name):raise s.Hold('dispatch already consumed; no resend')
        intent=seal('dispatch-intent',dict(complete_sha256=s._record(issuer.complete_path)['sha256'],
            job_id=job.job_id,request_checksum=job.request_checksum,at=ro._time(now).isoformat()),issuer.store.key_id,issuer.store.secret)
        publish(issuer.root/'dispatch-intent.json',intent,hook=issuer.hook,label='dispatch_intent')
    state=dict(issuer=issuer,job=job,intent=intent,claimed=False)
    token=_A_LAUNCH.set(state)
    try:yield job
    finally:_A_LAUNCH.reset(token)


def admit_transport(client,case,job,*,now):
    """Called under the existing A lineage lock, before any transport action."""
    state=_A_LAUNCH.get()
    if state is None or state['claimed'] or state['job']!=job:raise s.Hold('no fresh successor driver launch')
    issuer=state['issuer'];driver=issuer.driver
    if (Path(case).resolve()!=driver.case or client.signing_key_id!=driver.key_id
        or client.signing_secret!=driver.secret or issuer.prepared(now=now)!=job
        or s._record(issuer.root/'dispatch-intent.json')!=state['intent']
        or AJobStore(driver.case).status(job.job_id)!=RemoteJobStatus.CREATED):raise s.Hold('transport launch mismatch')
    if os.path.lexists(issuer.root/'transport-launch.json'):raise s.Hold('transport launch already claimed')
    state['claimed']=True
    record=seal('transport-launch',dict(intent_sha256=state['intent']['sha256'],job_id=job.job_id,
        request_checksum=job.request_checksum,at=ro._time(now).isoformat()),driver.key_id,driver.secret)
    publish(issuer.root/'transport-launch.json',record,hook=issuer.hook,label='transport_launch')


def verify_b_completion(complete,*,a_keys,b_keys,now,source_root=None):
    d=opened(complete,'complete',a_keys)
    if set(d)!={'kind','schema','signer_key_id','consume','ack','binding'}:raise s.Hold('complete fields')
    c,a=verify_consume(d['consume'],a_keys=a_keys,b_keys=b_keys,now=now)
    ack=opened(d['ack'],'ack',b_keys)
    if set(ack)!={'kind','schema','signer_key_id','consume','at'} or ack['consume']!=d['consume']:
        raise s.Hold('B reservation is not complete issuance')
    if not datetime.fromisoformat(c['at'])<=datetime.fromisoformat(ack['at'])<=now:raise s.Hold('B reservation clock')
    root=s.b_root()
    if root.is_symlink() or root.resolve()!=root.absolute() or not root.is_dir():raise s.Hold('missing B lineage')
    if {p.name for p in root.iterdir()}!={'.lock','fence.json','migrations','successor-ack.json'}:
        raise s.Hold('incomplete/unknown B lineage')
    if s._record(root/'fence.json')!=c['chain']['fence'] or s._record(root/'successor-ack.json')!=d['ack']:
        raise s.Hold('B immutable reservation mismatch')
    migration=root/'migrations'
    if migration.is_symlink() or not migration.is_dir():raise s.Hold('B migration state')
    if {p.name:s._record(p) for p in migration.iterdir()}!=c['b_view']:raise s.Hold('B resolved deployment changed')
    cap=m.verify_chain(c['chain'],a_keys=a_keys,b_keys=b_keys)['capability']
    m.verify_target(c['target'],cap,a_keys=a_keys,source_root=source_root)
    binding=opened(d['binding'],'binding',a_keys)
    expected=dict(kind='binding',schema='agro.r08-successor/v1',signer_key_id=d['signer_key_id'],
        consume_sha256=d['consume']['sha256'],ack_sha256=d['ack']['sha256'],authorization_sha256=c['authorization']['sha256'],
        job_id=a['successor_id'],request_checksum=c['plan']['job']['request_checksum'],scope=a['scope'])
    if binding!=expected:raise s.Hold('complete binding mismatch')
    return c,a


@contextmanager
def b_request(job,*,complete=None,a_keys=None,b_keys=None,now=None,source_root=None):
    if complete is None or a_keys is None or b_keys is None or now is None or source_root is None:
        raise s.Hold('authenticated complete B issuance required')
    c,_=verify_b_completion(complete,a_keys=a_keys,b_keys=b_keys,now=now,source_root=source_root)
    if job.model_dump(mode='json',by_alias=True)!=c['plan']['job']:
        raise s.Hold('B request differs from reserved successor')
    if _B_LAUNCH.get() is not None:raise s.Hold('nested B job context')
    token=_B_LAUNCH.set(job)
    try:yield
    finally:_B_LAUNCH.reset(token)


def require_b_context(job=None):
    """Isolated fenced B has no generic execution/reconcile/cancel admission."""
    if 'AGROPIPE_RONLY_FENCE_ROOT' not in os.environ:return
    root=s.b_root()
    if not root.is_dir() or root.is_symlink():raise s.Hold('missing B lineage boundary')
    if not any(p.name!='.lock' for p in root.iterdir()):return
    current=_B_LAUNCH.get()
    if current is None or current.stage!=StageName.REASONING or current.attempt_number!=1 or current.ordered_media:
        raise s.Hold('no exact successor B execution context')
    if job is not None and current!=job:raise s.Hold('B job outside complete successor issuance')
