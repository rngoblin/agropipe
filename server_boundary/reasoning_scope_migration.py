"""Explicit append-only scope resolution. No authorization, slot or dispatch API."""
from datetime import datetime
from contextlib import contextmanager
import fcntl
import stat
import time
from pathlib import Path
import os
from . import reasoning_supersession as s
from . import reasoning_only as ro
from .security import canonical_json_bytes, sha256_bytes
from .route_contracts import ExecutionRoute
from state_atomicity import bounded_file_lock

DOMAIN=b'agro.r08-scope-migration/v1\x00'
ISSUES_SUCCESSOR=CONSUMES_SLOT=PERMITS_DISPATCH=False


def digest(value):
    return sha256_bytes(canonical_json_bytes(value))


def verify_chain(chain, *, a_keys, b_keys):
    if set(chain)!={'begin','fence','complete','authorization'}:raise s.Hold('incomplete root chain')
    def opened(record,kind,keys):
        key=record['material']['signer_key_id']
        if key not in keys:raise s.Hold('unknown root signer')
        return s.opened(record,kind,keys[key])
    b=opened(chain['begin'],'a-begin',a_keys)
    f=opened(chain['fence'],'b-fence',b_keys)
    c=opened(chain['complete'],'a-complete',a_keys)
    key=b['signer_key_id'];p=s._plan(b['plan'],a_keys[key])
    if c['signer_key_id']!=key or p['signer_key_id']!=key:raise s.Hold('A root signer conflict')
    obs=b['b_observation'];o=opened(obs,'b-observation',b_keys)
    s._complete_b_evidence(o['evidence'],p);s._complete_b_evidence(f['evidence'],p)
    if (o['plan_sha256']!=b['plan']['sha256'] or f['plan_sha256']!=b['plan']['sha256']
        or f['begin_sha256']!=chain['begin']['sha256'] or c['begin_sha256']!=chain['begin']['sha256']
        or c['b_fence']!=chain['fence'] or c['old']!=p['old'] or f['old']!=p['old']
        or c['successor_scope']!=p['successor_scope'] or f['successor_scope']!=p['successor_scope']
        or c['reason']!=p['reason'] or c['reason']!='expired_undispatched'
        or c['action_id']!=p['action_id'] or c['operator']!=p['operator'] or c['successor_issued'] is not False):
        raise s.Hold('conflicting root chain')
    times=[p['old']['expires_at'],p['operator_at'],o['at'],b['at'],f['at'],c['at']]
    times=[ro._time(datetime.fromisoformat(t)) for t in times]
    if times!=sorted(times):raise s.Hold('root chain clock conflict')
    auth=chain['authorization'];am=ro.Authorization.model_validate(ro._open(auth,a_keys[key]))
    old=p['old']
    if (auth['sha256']!=old['authorization_sha256'] or am.signing_key_id!=key
        or am.route.model_dump(mode='json')!=old['route'] or digest(am.provenance)!=old['provenance_sha256']
        or am.request.input_manifest_hash!=old['a_input_manifest_hash'] or am.b_input_manifest_hash!=old['b_input_manifest_hash']
        or am.deployment_sha256!=old['deployment_sha256'] or am.expires_at!=times[0]):
        raise s.Hold('old authorization/semantic identity conflict')
    scope=p['successor_scope']
    cap={k:scope[k] for k in ['stage','scope','profile_id','profile_sha256','a_input_manifest_hash','b_input_manifest_hash']}
    cap.update(case_root=am.case_root,provenance_sha256=old['provenance_sha256'],historical_job_id=am.provenance['job_id'])
    return dict(chain_sha256=digest({k:v['sha256'] for k,v in chain.items()}),capability=cap,scope=scope,plan=p)


def verify_target(target,capability,*,a_keys,source_root=None):
    key=target['material']['signer_key_id']
    if key not in a_keys:raise s.Hold('unknown deployment signer')
    d=ro.DeploymentAcceptance.model_validate(ro._open(target,a_keys[key],domain=ro.DEPLOYMENT_DOMAIN))
    route=d.route
    if (d.stage!=capability['stage'] or d.scope!=capability['scope'] or not route.enabled
        or d.profile_id!=capability['profile_id'] or d.reasoning_profile_sha256!=capability['profile_sha256']
        or route.execution_profile_id!=d.profile_id or route.for_stage('reasoning').execution_profile_sha256!=d.reasoning_profile_sha256
        or route.release!=d.source_release or route.sha256!=d.route_sha256 or route.compatibility!=d.compatibility
        or d.source_manifest_sha256!=digest(d.source_files) or not ro.DEPLOYMENT_V1_BASE_FILES<=d.source_files.keys()
        or d.driver_sha256!=d.source_files['server_boundary/reasoning_only.py']):raise s.Hold('target deployment/capability mismatch')
    if source_root is not None:
        if not ro.REQUIRED_SOURCE_FILES<=d.source_files.keys():raise s.Hold('current issuer source inventory incomplete')
        root=Path(source_root)
        if root.is_symlink() or root.name!=d.source_release:raise s.Hold('target runtime identity mismatch')
        for name,h in d.source_files.items():
            p=root/name
            if Path(name).is_absolute() or '..' in Path(name).parts or p.is_symlink() or not p.resolve().is_relative_to(root) or sha256_bytes(p.read_bytes())!=h:
                raise s.Hold('target source mismatch')
        names=set()
        for directory,dirs,files in os.walk(root):
            dirs[:]=[n for n in dirs if n not in {'__pycache__','.venv-routes'}]
            names.update(str((Path(directory)/n).relative_to(root)) for n in files if n!='release-manifest.json')
        if names!=set(d.source_files):raise s.Hold('unknown target source inventory')
    scope={k:capability[k] for k in ['stage','scope','profile_id','profile_sha256','a_input_manifest_hash','b_input_manifest_hash']}
    return dict(scope,release=d.source_release,route_id=route.route_id,route_sha256=route.sha256,deployment_sha256=target['sha256'])


def _open(record,kind,keys):
    key=record['material']['signer_key_id']
    if key not in keys:raise s.Hold('unknown migration signer')
    m=ro._open(record,keys[key],domain=DOMAIN)
    if m.get('schema')!='agro.r08-scope-migration/v1' or m.get('kind')!=kind:raise s.Hold('migration domain/version/kind')
    ro._time(datetime.fromisoformat(m['at']))
    return m


def _proposal(record,chain,a_keys,b_keys):
    root=verify_chain(chain,a_keys=a_keys,b_keys=b_keys)
    p=_open(record,'proposal',a_keys)
    if datetime.fromisoformat(p['at'])<datetime.fromisoformat(chain['complete']['material']['at']):
        raise s.Hold('migration precedes root completion')
    if (set(p)!={'schema','kind','signer_key_id','at','operator','action_id','sequence','chain_sha256','previous_scope_sha256','previous_resolution_sha256','capability','target','scope','slot_unconsumed'}
        or not isinstance(p['sequence'],int) or isinstance(p['sequence'],bool) or p['sequence']<1
        or not p['operator'].strip() or not p['action_id'].strip() or p['slot_unconsumed'] is not True
        or p['chain_sha256']!=root['chain_sha256'] or p['capability']!=root['capability']
        or p['scope']!=verify_target(p['target'],root['capability'],a_keys=a_keys)):
        raise s.Hold('invalid migration proposal')
    return p


def _wrap(record,kind,child_name,child,keys):
    m=_open(record,kind,keys)
    if set(m)!={'schema','kind','signer_key_id','at',child_name,'slot_unconsumed'} or m[child_name]!=child or m['slot_unconsumed'] is not True:
        raise s.Hold('migration agreement mismatch')
    if datetime.fromisoformat(m['at'])<datetime.fromisoformat(child['material']['at']):raise s.Hold('migration time reversal')
    return m


def validate_views(a,b,*,chain,a_keys,b_keys,partial=False):
    """Joint resolver: neither host's cached latest record alone is sufficient."""
    root=verify_chain(chain,a_keys=a_keys,b_keys=b_keys)
    scope=root['scope'];previous=root['chain_sha256'];seq=0;actions=set()
    allnames=set(a)|set(b)
    while allnames:
        seq+=1;prefix=f'{seq:06d}.'
        names={prefix+x+'.json' for x in ['proposal','accept','commit','resolved']}
        present=allnames&names
        if not present:raise s.Hold('noncontiguous/unknown lineage state or consumed slot')
        pn,an,cn,rn=[prefix+x+'.json' for x in ['proposal','accept','commit','resolved']]
        if any(n in a for n in [an]) or any(n in b for n in [pn,cn]):raise s.Hold('wrong role transcript')
        if pn not in a:raise s.Hold('missing A proposal')
        proposal=a[pn];p=_proposal(proposal,chain,a_keys,b_keys)
        if (p['sequence']!=seq or p['previous_scope_sha256']!=digest(scope) or p['previous_resolution_sha256']!=previous
            or p['action_id'] in actions or p['scope']==scope):raise s.Hold('branch/previous scope conflict')
        actions.add(p['action_id'])
        accept=b.get(an);commit=a.get(cn);resolved=b.get(rn);mirror=a.get(rn)
        if accept is not None:_wrap(accept,'accept','proposal',proposal,b_keys)
        if commit is not None:
            if accept is None:raise s.Hold('missing B acceptance')
            _wrap(commit,'commit','accept',accept,a_keys)
        if resolved is not None:
            if commit is None:raise s.Hold('missing A commit')
            _wrap(resolved,'resolved','commit',commit,b_keys)
        if mirror is not None and mirror!=resolved:raise s.Hold('missing/conflicting B resolution')
        allnames-=names
        if mirror is None:
            if allnames or not partial:raise s.Hold('partial migration HOLD')
            return dict(sequence=seq,scope=scope,previous=previous,pending=proposal,accept=accept,commit=commit,resolved=resolved)
        scope=p['scope'];previous=resolved['sha256']
    return dict(sequence=seq,scope=scope,previous=previous,pending=None)


@contextmanager
def existing_lineage_lock(path):
    # This is an existing monotonic lineage, never bootstrap/recreate a lock.
    if path.is_symlink() or not path.is_file() or path.resolve()!=path.absolute():
        raise s.Hold('missing/noncanonical lineage lock')
    fd=os.open(path,os.O_RDWR|os.O_NOFOLLOW)
    try:
        identity=os.fstat(fd)
        if not stat.S_ISREG(identity.st_mode) or stat.S_IMODE(identity.st_mode)!=0o600:
            raise s.Hold('invalid lineage lock evidence')
        deadline=time.monotonic()+10
        while True:
            try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB);break
            except BlockingIOError:
                if time.monotonic()>=deadline:raise s.Hold('lineage lock busy')
                time.sleep(0.025)
        current=path.lstat()
        if (current.st_dev,current.st_ino)!=(identity.st_dev,identity.st_ino) or not stat.S_ISREG(current.st_mode):
            raise s.Hold('lineage lock changed during acquisition')
        yield
    finally:
        fcntl.flock(fd,fcntl.LOCK_UN);os.close(fd)


class Store:
    """Operator-only disk transcript. State verifier runs under the lineage lock.

    A/B views must be acquired through fresh authenticated observation. There is
    no successor API; a future slot consumer must share these locks and boundary.
    """
    def __init__(self,*,role,root,lock,chain,a_keys,b_keys,key_id,secret,verify_state):
        if role not in {'A','B'}:raise s.Hold('unknown role')
        self.role,self.root,self.lock=role,Path(root),Path(lock)
        self.chain,self.a_keys,self.b_keys=chain,a_keys,b_keys
        self.key_id,self.secret,self.verify_state=key_id,secret,verify_state
        keys=a_keys if role=='A' else b_keys
        if keys.get(key_id)!=secret or len(secret)<32:raise s.Hold('role signer mismatch')
        verify_chain(chain,a_keys=a_keys,b_keys=b_keys)

    @contextmanager
    def _locked(self):
        with existing_lineage_lock(self.lock):
            yield

    def _seal(self,kind,now,**fields):
        return ro._seal(dict(schema='agro.r08-scope-migration/v1',kind=kind,signer_key_id=self.key_id,at=ro._time(now).isoformat(),**fields),self.secret,domain=DOMAIN)

    def view(self):
        return self._view()

    def _view(self, *, issuance_records=frozenset()):
        # Parent inventories are explicit: any future consumed-slot marker or
        # unknown state fails closed before reading or writing a migration.
        parent=self.root.parent
        allowed={'begin.json','complete.json','migrations'} if self.role=='A' else {'.lock','fence.json','migrations'}
        mandatory=allowed-{'migrations'}
        allowed |= issuance_records
        if parent.is_symlink() or not parent.is_dir() or parent.resolve()!=parent.absolute():raise s.Hold('missing/noncanonical lineage boundary')
        actual={p.name for p in parent.iterdir()}
        if not mandatory<=actual or actual-allowed:raise s.Hold('unknown/consumed lineage state')
        originals={'begin.json':'begin','complete.json':'complete'} if self.role=='A' else {'fence.json':'fence'}
        for n,k in originals.items():
            if s._record(parent/n)!=self.chain[k]:raise s.Hold('root chain disk drift')
        if self.root.is_symlink():raise s.Hold('invalid migration symlink')
        if not self.root.exists():return {}
        if not self.root.is_dir():raise s.Hold('invalid migration directory')
        if not any(self.root.iterdir()):raise s.Hold('partial empty migration directory')
        out={}
        for p in self.root.iterdir():
            if p.is_symlink() or not p.is_file():raise s.Hold('unknown migration state')
            out[p.name]=s._record(p)
        return out

    def _times(self,view,now):
        if ro._time(now)<datetime.fromisoformat(self.chain['complete']['material']['at']):
            raise s.Hold('clock precedes immutable root completion')
        for record in view.values():
            if ro._time(datetime.fromisoformat(record['material']['at']))>ro._time(now):
                raise s.Hold('future migration record')

    def observe(self,*,nonce,now,target=None):
        if not isinstance(nonce,str) or len(nonce)<32:raise s.Hold('fresh challenge required')
        with self._locked():
            view=self.view();self._times(view,now);self.verify_state(target)
            return self._seal('observation',now,nonce=nonce,role=self.role,chain_sha256=verify_chain(self.chain,a_keys=self.a_keys,b_keys=self.b_keys)['chain_sha256'],view=view,slot_unconsumed=True)

    def _remote(self,observation,nonce,now):
        role='B' if self.role=='A' else 'A';keys=self.b_keys if role=='B' else self.a_keys
        o=_open(observation,'observation',keys);s._fresh(o['at'],now)
        if (set(o)!={'schema','kind','signer_key_id','at','nonce','role','chain_sha256','view','slot_unconsumed'}
            or o['nonce']!=nonce or len(nonce)<32 or o['role']!=role or o['slot_unconsumed'] is not True
            or o['chain_sha256']!=verify_chain(self.chain,a_keys=self.a_keys,b_keys=self.b_keys)['chain_sha256']):raise s.Hold('incomplete remote unconsumed proof')
        self._times(o['view'],datetime.fromisoformat(o['at']))
        return o['view']

    def advance(self,*,observation,nonce,now,action=None,target=None,operator=None,hook=None):
        with self._locked():
            local=self.view();self._times(local,now);remote=self._remote(observation,nonce,now)
            a,b=(local,remote) if self.role=='A' else (remote,local)
            state=validate_views(a,b,chain=self.chain,a_keys=self.a_keys,b_keys=self.b_keys,partial=True)
            pending=state['pending']
            if pending is None:
                if self.role!='A':raise s.Hold('A explicit proposal required')
                if not action or not operator or target is None:raise s.Hold('explicit migration operator action required')
                # A duplicate successful action is read-only; changed arguments HOLD.
                for n,r in a.items():
                    if n.endswith('.proposal.json') and r['material']['action_id']==action:
                        if r['material']['target']!=target or r['material']['operator']!=operator:raise s.Hold('duplicate action conflict')
                        self.verify_state(target);return a[n.replace('.proposal.','.resolved.')]
                root=verify_chain(self.chain,a_keys=self.a_keys,b_keys=self.b_keys)
                scope=verify_target(target,root['capability'],a_keys=self.a_keys)
                if scope==state['scope']:raise s.Hold('no deployment change')
                self.verify_state(target)
                record=self._seal('proposal',now,operator=operator,action_id=action,sequence=state['sequence']+1,chain_sha256=root['chain_sha256'],previous_scope_sha256=digest(state['scope']),previous_resolution_sha256=state['previous'],capability=root['capability'],target=target,scope=scope,slot_unconsumed=True)
                name=f"{state['sequence']+1:06d}.proposal.json"
            else:
                p=pending['material'];self.verify_state(p['target'])
                if self.role=='A' and (action!=p['action_id'] or target!=p['target'] or operator!=p['operator']):raise s.Hold('pending operator action conflict')
                prefix=f"{state['sequence']:06d}."
                if self.role=='B':
                    if state['accept'] is None:
                        record=self._seal('accept',now,proposal=pending,slot_unconsumed=True);name=prefix+'accept.json'
                    elif state['commit'] is None:return state['accept']
                    elif state['resolved'] is None:
                        record=self._seal('resolved',now,commit=state['commit'],slot_unconsumed=True);name=prefix+'resolved.json'
                    else:return state['resolved']
                else:
                    if state['accept'] is None:raise s.Hold('waiting for B acceptance')
                    if state['commit'] is None:
                        record=self._seal('commit',now,accept=state['accept'],slot_unconsumed=True);name=prefix+'commit.json'
                    elif state['resolved'] is None:return state['commit']
                    else:record=state['resolved'];name=prefix+'resolved.json'
            # Validate prospective transcript before publishing any byte.
            candidate=dict(local);candidate[name]=record
            va,vb=(candidate,remote) if self.role=='A' else (remote,candidate)
            validate_views(va,vb,chain=self.chain,a_keys=self.a_keys,b_keys=self.b_keys,partial=True)
            s._publish(self.root,name,record,hook)
            return record

    def resolve(self,*,observation,nonce,now):
        with self._locked():
            local=self.view();self._times(local,now);remote=self._remote(observation,nonce,now)
            a,b=(local,remote) if self.role=='A' else (remote,local)
            state=validate_views(a,b,chain=self.chain,a_keys=self.a_keys,b_keys=self.b_keys)
            target=None
            if state['sequence']:target=a[f"{state['sequence']:06d}.proposal.json"]['material']['target']
            self.verify_state(target)
            return state


def store_a(driver,chain,*,now):
    """Production A operator boundary; no authorization/prepare/transport call."""
    verified=verify_chain(chain,a_keys=driver.a_keys,b_keys=driver.b_keys)
    cap=verified['capability'];plan=verified['plan']
    if str(driver.case)!=cap['case_root']:raise s.Hold('wrong case identity')
    def check(target):
        if {p.name for p in driver.root.iterdir()}!={'authorization.json','prepared.json','.lock','supersession'}:
            raise s.Hold('A slot consumed or unknown issuance/dispatch state')
        jobs=driver.case/'remote_jobs'
        if {p.name for p in jobs.iterdir() if p.name.startswith('job_')}!={cap['historical_job_id'],plan['old']['job_id']} or (driver.case/'reasoning.json').exists():
            raise s.Hold('unknown additional job/result state')
        if s.snapshot(driver.case,exclude=s.a_root(driver.case))!=plan['a_files']:raise s.Hold('immutable case/slot evidence drift')
        op=Path(plan['a_operator_state'])
        if {p.name for p in op.iterdir()}!=set(plan['a_operator_files']) or s.snapshot(op)!=plan['a_operator_files']:
            raise s.Hold('A launch evidence drift')
        current=ro._read(driver.deployment_manifest)
        if target is not None and current!=target:raise s.Hold('current deployment does not match proposal')
        verify_target(current,cap,a_keys=driver.a_keys,source_root=ro._source_root())
        inspection=driver.inspect(at=now)
        if (digest(inspection['provenance'])!=cap['provenance_sha256'] or inspection['provenance']['job_id']!=cap['historical_job_id']
            or inspection['request']['stage']!='reasoning' or inspection['request']['input_manifest_hash']!=cap['a_input_manifest_hash']
            or inspection['b_input_manifest_hash']!=cap['b_input_manifest_hash']):raise s.Hold('semantic capability drift')
    return Store(role='A',root=s.a_root(driver.case)/'migrations',lock=driver.root/'.lock',chain=chain,a_keys=driver.a_keys,b_keys=driver.b_keys,key_id=driver.key_id,secret=driver.secret,verify_state=check)


def store_b(chain,*,a_keys,b_keys,key_id,secret,current_manifest,source_root,catalog_path,runtime_policy):
    """Production B boundary: exact guarded runtime, empty slot and offline profile."""
    import copy,json
    verified=verify_chain(chain,a_keys=a_keys,b_keys=b_keys);cap=verified['capability']
    def check(target):
        if target is not None and target!=current_manifest:raise s.Hold('B accepted deployment mismatch')
        scope=verify_target(current_manifest,cap,a_keys=a_keys,source_root=source_root)
        if runtime_policy['release']!=scope['release']:raise s.Hold('B runtime release mismatch')
        catalog=Path(catalog_path)
        if runtime_policy['config_files'].get(str(catalog))!=sha256_bytes(catalog.read_bytes()):raise s.Hold('unpinned B catalog')
        p=copy.deepcopy(verified['plan']);p['b_paths']['runtime']=runtime_policy;p['successor_scope']=scope
        s.b_evidence(p)  # Existing positive empty-ledger/database evidence, full guard.
        from .b_routes import verify_offline_catalog
        actual=verify_offline_catalog(catalog,release=scope['release'])
        if actual.model_dump(mode='json')!=current_manifest['material']['route']:
            raise s.Hold('B catalog route/profile mismatch')
    store=Store(role='B',root=s.b_root()/'migrations',lock=s.b_root()/'.lock',chain=chain,a_keys=a_keys,b_keys=b_keys,key_id=key_id,secret=secret,verify_state=check)
    # Issuer re-runs the committed production verifier, never an operator callback.
    store._issuer_b_context=dict(chain=chain,a_keys=a_keys,b_keys=b_keys,key_id=key_id,secret=secret,
        current_manifest=current_manifest,source_root=source_root,catalog_path=catalog_path,runtime_policy=runtime_policy)
    return store
