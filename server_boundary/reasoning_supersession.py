"""Explicit, append-only expired-undispatched abandonment. No successor issuance."""
from contextlib import contextmanager
from datetime import datetime
import os
from pathlib import Path
import sqlite3

from state_atomicity import bounded_file_lock
from .reasoning_only import _open, _seal, _read, _ensure, _time, ReasoningOnlyError
from .reasoning_lifecycle import inspect_prepared
from .security import canonical_json_bytes, sha256_bytes
from llm_execution.storage import canonical_json_bytes as storage_json_bytes
from .store import AJobStore

DOMAIN=b'agro.r08-supersession/v1\x00'
B_FENCE_ROOT='/var/lib/agropipe-server-b-r08/reasoning-lineage'

class Hold(ReasoningOnlyError):
    pass

def a_root(case):
    return Path(case)/'r08_reasoning_only'/'supersession'

def require_unfenced(case):
    if os.path.lexists(a_root(case)):
        raise Hold('RONLY lineage fenced or incomplete; no issuance/prepare/dispatch')

def b_root():
    return Path(os.environ.get('AGROPIPE_RONLY_FENCE_ROOT',B_FENCE_ROOT))

def require_b_unfenced():
    root=b_root()
    if root.is_symlink() or not root.is_dir():
        raise Hold('missing B lineage admission boundary')
    if root.resolve()!=root.absolute():raise Hold('noncanonical B boundary')
    if any(p.name!='.lock' or p.is_symlink() or not p.is_file() for p in root.iterdir()):
        raise Hold('B lineage fenced; successor admission not implemented')

@contextmanager
def b_admission():
    # Same lock is used by the explicit B fence operation. Never reset on restart.
    require_b_unfenced()
    with bounded_file_lock(b_root()/'.lock',timeout_seconds=10):
        require_b_unfenced()
        yield

def snapshot(root, *, exclude=None):
    root=Path(root)
    if root.is_symlink() or not root.is_dir():raise Hold('missing evidence directory')
    result={}
    for p in sorted(root.rglob('*')):
        if exclude is not None and (p==exclude or exclude in p.parents):continue
        if p.is_symlink():raise Hold('symlink evidence')
        if p.is_file():result[str(p.relative_to(root))]=sha256_bytes(p.read_bytes())
        elif not p.is_dir():raise Hold('unknown evidence entry')
    return result

def sealed(kind, material, secret):
    if len(secret)<32:raise Hold('short authentication key')
    return _seal(dict(schema='agro.r08-supersession/v1',kind=kind,**material),secret,domain=DOMAIN)

def opened(record,kind,secret):
    m=_open(record,secret,domain=DOMAIN)
    if m.get('schema')!='agro.r08-supersession/v1' or m.get('kind')!=kind:raise Hold('supersession domain/kind mismatch')
    return m

def _record(path):
    value=_read(path)
    if path.read_bytes()!=storage_json_bytes(value):raise Hold('noncanonical/tampered fence bytes')
    return value

def _plan(record,secret):
    from pydantic import TypeAdapter
    from .route_contracts import RouteBinding, HashValue, Release
    p=opened(record,'plan',secret)
    if (set(p)!={'schema','kind','reason','operator','action_id','operator_at','signer_key_id',
                 'old','successor_scope','a_operator_state','a_operator_files','a_files','b_paths'}
        or p['reason']!='expired_undispatched' or not p['operator'].strip() or not p['action_id'].strip()):
        raise Hold('incomplete/unknown operator plan')
    old=p['old'];route=RouteBinding.model_validate(old['route'])
    if route.stage!='reasoning':raise Hold('only Reasoning abandonment')
    if not _time(datetime.fromisoformat(old['expires_at']))<=_time(datetime.fromisoformat(p['operator_at'])):
        raise Hold('operator action precedes expiry')
    scope=p['successor_scope']
    if set(scope)!={'stage','scope','release','route_id','route_sha256','profile_id','profile_sha256',
                   'deployment_sha256','a_input_manifest_hash','b_input_manifest_hash'}:raise Hold('incomplete successor scope')
    if (scope['stage']!='reasoning' or scope['scope']!='isolated-r08-8445'
        or scope['profile_id']!=route.execution_profile_id or scope['profile_sha256']!=route.execution_profile_sha256
        or scope['a_input_manifest_hash']!=old['a_input_manifest_hash'] or scope['b_input_manifest_hash']!=old['b_input_manifest_hash']
        or scope['release']==route.release or scope['route_id']==route.route_id):raise Hold('successor scope drift')
    TypeAdapter(Release).validate_python(scope['release'])
    for key in ['route_sha256','profile_sha256','deployment_sha256','a_input_manifest_hash','b_input_manifest_hash']:
        TypeAdapter(HashValue).validate_python(scope[key])
    if (not p['a_files'] or set(p['a_operator_files'])!={'operator-scope.json','prepared-evidence.json'}
        or set(p['b_paths'])!={'database','database_tables','ledger','operator_config','operator_files','runtime'}
        or set(p['b_paths']['operator_files'])!={'original.service','job-scope.json','one_job_guard.py'}):
        raise Hold('missing evidence policy')
    return p

def _fresh(at,now):
    delta=(_time(now)-_time(datetime.fromisoformat(at))).total_seconds()
    if not 0<=delta<=60:raise Hold('stale/future non-dispatch observation')

def subject(driver, *, now):
    s=inspect_prepared(driver,now=_time(now))
    if s['classification']!='EXPIRED_UNDISPATCHED_CANDIDATE':raise Hold('requires expired CREATED without intent')
    record=_read(driver.root/'authorization.json');auth=record['material']
    job=AJobStore(driver.case).load_remote_job(s['job_id'])
    return dict(job_id=job.job_id,request_checksum=job.request_checksum,
        authorization_sha256=s['authorization_sha256'],binding_sha256=s['binding_sha256'],
        route=auth['route'],deployment_sha256=auth['deployment_sha256'],
        provenance_sha256=sha256_bytes(canonical_json_bytes(auth['provenance'])),
        a_input_manifest_hash=auth['request']['input_manifest_hash'],
        b_input_manifest_hash=auth['b_input_manifest_hash'],expires_at=s['expires_at'])

def make_plan(driver, *, now, operator, action_id, successor_scope, a_operator_state,
              a_operator_files, a_files, b_paths):
    """Explicit operator API. Seals a bounded plan; creates no state or capability."""
    old=subject(driver,now=now)
    if not operator.strip() or not action_id.strip():raise Hold('explicit operator action required')
    required={'stage','scope','release','route_id','route_sha256','profile_id','profile_sha256',
              'deployment_sha256','a_input_manifest_hash','b_input_manifest_hash'}
    s=successor_scope
    if (set(s)!=required or s['stage']!='reasoning' or s['scope']!='isolated-r08-8445'
        or s['profile_id']!=old['route']['execution_profile_id']
        or s['profile_sha256']!=old['route']['execution_profile_sha256']
        or s['a_input_manifest_hash']!=old['a_input_manifest_hash']
        or s['b_input_manifest_hash']!=old['b_input_manifest_hash']
        or s['release']==old['route']['release'] or s['route_id']==old['route']['route_id']):
        raise Hold('invalid bounded successor scope')
    if set(b_paths)!={'database','database_tables','ledger','operator_config','operator_files','runtime'}:raise Hold('incomplete B evidence policy')
    if set(a_operator_files)!={'operator-scope.json','prepared-evidence.json'}:raise Hold('incomplete A launch evidence')
    if set(b_paths['operator_files'])!={'original.service','job-scope.json','one_job_guard.py'}:raise Hold('incomplete B scope evidence')
    plan=sealed('plan',dict(reason='expired_undispatched',operator=operator,action_id=action_id,
        operator_at=_time(now).isoformat(),signer_key_id=driver.key_id,old=old,successor_scope=s,
        a_operator_state=str(Path(a_operator_state).absolute()),a_operator_files=a_operator_files,
        a_files=a_files,b_paths=b_paths),driver.secret)
    _a_evidence(driver,_plan(plan,driver.secret),now)
    return plan

def _a_evidence(driver,p,now):
    if p['signer_key_id']!=driver.key_id:raise Hold('operator signer mismatch')
    if _time(now)<datetime.fromisoformat(p['operator_at']):raise Hold('future operator action')
    if subject(driver,now=now)!=p['old']:raise Hold('old immutable identity drift')
    if not {q.name for q in driver.root.iterdir()} <= {'authorization.json','prepared.json','.lock','supersession'}:raise Hold('unknown RONLY state')
    from .reasoning_only import ORIGIN_JOB_ID
    jobs=driver.case/'remote_jobs'
    if {q.name for q in jobs.iterdir() if q.name.startswith('job_')}!={ORIGIN_JOB_ID,p['old']['job_id']}:raise Hold('unknown additional job state')
    if (driver.case/'reasoning.json').exists():raise Hold('unexpected Reasoning result')
    if snapshot(driver.case,exclude=a_root(driver.case))!=p['a_files']:raise Hold('A case evidence drift')
    state=Path(p['a_operator_state'])
    if {q.name for q in state.iterdir()}!=set(p['a_operator_files']):raise Hold('unknown A launch state')
    if snapshot(state)!=p['a_operator_files']:raise Hold('A launch/transport evidence changed or incomplete')
    scope=_read(state/'operator-scope.json');prepared=_read(state/'prepared-evidence.json')
    old=p['old']
    if (prepared.get('job_id')!=old['job_id'] or prepared.get('authorization_sha256')!=old['authorization_sha256']
        or prepared.get('request_checksum')!=old['request_checksum'] or prepared.get('route_binding')!=old['route']
        or scope.get('deployment_sha256')!=old['deployment_sha256']
        or scope.get('a_input_manifest')!=old['a_input_manifest_hash']
        or scope.get('b_input_manifest')!=old['b_input_manifest_hash']
        or scope.get('release')!=old['route']['release']):raise Hold('A operator evidence identity mismatch')

def _systemd_evidence(v,policy):
    required={'ActiveState','User','IPAddressAllow','IPAddressDeny','ExecStart','DropInPaths','MainPID','WorkingDirectory'}
    if set(policy)!={'unit','unit_sha256','guard','guard_sha256','release','config_files'} or not policy['config_files']:
        raise Hold('incomplete runtime policy')
    if (set(v)!=required or v['ActiveState'] not in {'active','inactive'} or v['User']!='agropipe-b'
        or v['IPAddressAllow']!='10.77.0.1/32' or v['IPAddressDeny']!='0.0.0.0/0 ::/0'
        or v['DropInPaths'] or policy['guard'] not in v['ExecStart'] or policy['release'] not in v['ExecStart']
        or v['WorkingDirectory']!='/opt/agropipe/server-b/releases/'+policy['release']
        or (int(v['MainPID'])>0)!=(v['ActiveState']=='active')):
        raise Hold('incomplete/full guard systemd evidence mismatch')

def _runtime_evidence(policy):
    import subprocess
    if set(policy)!={'unit','unit_sha256','guard','guard_sha256','release','config_files'}:raise Hold('incomplete guard policy')
    unit=Path(policy['unit']);guard=Path(policy['guard'])
    for path,key in [(unit,'unit_sha256'),(guard,'guard_sha256')]:
        if path.is_symlink() or sha256_bytes(path.read_bytes())!=policy[key]:raise Hold('full guard bytes drift')
    for name,h in policy['config_files'].items():
        path=Path(name)
        if path.is_symlink() or sha256_bytes(path.read_bytes())!=h:raise Hold('runtime config/catalog drift')
    if b'ExecStartPre=' in unit.read_bytes():raise Hold('unexpected pre-start')
    fields=['ActiveState','User','IPAddressAllow','IPAddressDeny','ExecStart','DropInPaths','MainPID','WorkingDirectory']
    args=['systemctl','show','agropipe-server-b-r08.service']
    for field in fields:args.extend(['-p',field])
    raw=subprocess.check_output(args,text=True)
    v=dict(line.split('=',1) for line in raw.splitlines() if '=' in line)
    if 'DropInPaths' not in v:v['DropInPaths']=subprocess.check_output(['systemctl','show','agropipe-server-b-r08.service','-p','DropInPaths','--value'],text=True).strip()
    _systemd_evidence(v,policy)
    if v['ActiveState']=='active':
        argv=Path('/proc/'+str(int(v['MainPID']))+'/cmdline').read_bytes().split(b'\x00')
        if str(guard).encode() not in argv or v['WorkingDirectory'].encode() not in argv:raise Hold('running guard mismatch')
    return dict(policy=policy,full_guard='ON',systemd=v)

def b_evidence(p):
    paths=p['b_paths'];cfg=Path(paths['operator_config']);ledger=Path(paths['ledger'])
    if paths['runtime']['release']!=p['successor_scope']['release']:raise Hold('B runtime release mismatch')
    runtime=_runtime_evidence(paths['runtime'])
    if {q.name for q in cfg.iterdir()}!=set(paths['operator_files']):raise Hold('unknown B scope state')
    if snapshot(cfg)!=paths['operator_files']:raise Hold('B operator scope evidence drift')
    spec=_read(cfg/'job-scope.json');old=p['old']
    for key in ['job_id','request_checksum','authorization_sha256','b_input_manifest_hash','a_input_manifest_hash']:
        if spec.get(key)!=old[key]:raise Hold('B scope identity mismatch')
    if spec.get('route_binding')!=old['route']:raise Hold('B scope route mismatch')
    if snapshot(ledger) or any(ledger.iterdir()):raise Hold('provider/SDK/native ledger or unknown entry exists')
    db=Path(paths['database'])
    if db.is_symlink() or not db.is_file():raise Hold('missing B database evidence')
    with sqlite3.connect(db.as_uri()+'?mode=ro',uri=True) as c:
        c.execute('PRAGMA query_only=ON');c.execute('BEGIN')
        if c.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise Hold('B database corruption')
        if c.execute('PRAGMA user_version').fetchone()[0]!=2:raise Hold('unknown B schema')
        tables={}
        for t in ['jobs','attempts','llm_telemetry','job_tombstones','envelope_nonces']:
            if t!='envelope_nonces' and c.execute('SELECT count(*) FROM '+t+' WHERE job_id=?',(old['job_id'],)).fetchone()[0]:raise Hold('B job/provider history exists')
            rows=c.execute('SELECT * FROM '+t+' ORDER BY rowid').fetchall()
            # Snapshot hash is evidence, never a replacement for the per-job check.
            import json
            tables[t]=sha256_bytes(json.dumps(rows,default=lambda x:x.hex(),sort_keys=True).encode())
    if tables!=paths['database_tables']:raise Hold('unexpected B database drift')
    return dict(paths=paths,runtime=runtime,operator_files=paths['operator_files'],ledger='EXISTING_EMPTY',tables=tables,
                job_id=old['job_id'],provider_entries=0)

def _complete_b_evidence(e,p):
    if (set(e)!={'paths','runtime','operator_files','ledger','tables','job_id','provider_entries'}
        or e['paths']!=p['b_paths'] or e['operator_files']!=p['b_paths']['operator_files']
        or e['ledger']!='EXISTING_EMPTY' or e['job_id']!=p['old']['job_id']
        or type(e['provider_entries']) is not int or e['provider_entries']!=0
        or e['tables']!=p['b_paths']['database_tables']
        or set(e['tables'])!={'jobs','attempts','llm_telemetry','job_tombstones','envelope_nonces'}
        or set(e['runtime'])!={'policy','full_guard','systemd'}
        or e['runtime']['policy']!=p['b_paths']['runtime'] or e['runtime']['full_guard']!='ON'):
        raise Hold('missing/partial B evidence')
    _systemd_evidence(e['runtime']['systemd'],e['runtime']['policy'])
    from .route_contracts import HashValue
    from pydantic import TypeAdapter
    for h in e['tables'].values():TypeAdapter(HashValue).validate_python(h)

def _fence_tree(root, allowed):
    if root.is_symlink():raise Hold('symlink fence root')
    if root.exists():
        if not root.is_dir():raise Hold('unknown fence root')
        for p in root.iterdir():
            if p.name not in allowed or p.is_symlink() or not p.is_file():raise Hold('unknown/partial fence state')

def observe_b(plan, *, a_secret, b_secret, b_key_id, now):
    p=_plan(plan,a_secret)
    require_b_unfenced()
    with bounded_file_lock(b_root()/'.lock',timeout_seconds=10):
        require_b_unfenced()
        evidence=b_evidence(p)
        return sealed('b-observation',dict(plan_sha256=plan['sha256'],at=_time(now).isoformat(),
            signer_key_id=b_key_id,evidence=evidence),b_secret)

def _b_open(record,kind,b_keys):
    key=record['material']['signer_key_id']
    if key not in b_keys:raise Hold('unknown B signer')
    return opened(record,kind,b_keys[key])

def _publish(root,name,record,hook):
    if root.is_symlink():raise Hold('symlink fence')
    created=not root.exists()
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    fd=os.open(root.parent,os.O_RDONLY)
    try:os.fsync(fd)
    finally:os.close(fd)
    if created and hook:hook('fence_directory')
    # _ensure uses exclusive atomic fsynced publication, never overwrite.
    _ensure(root/name,record)
    if hook:hook(name)

def begin_abandonment(driver,plan,observation,*,now,b_keys,hook=None):
    p=_plan(plan,driver.secret)
    with bounded_file_lock(driver.root/'.lock',timeout_seconds=10):
        root=a_root(driver.case)
        _fence_tree(root,{'begin.json','complete.json'})
        if (root/'complete.json').exists():opened(_record(root/'complete.json'),'a-complete',driver.secret)
        if (root/'begin.json').exists():
            existing=_record(root/'begin.json');m=opened(existing,'a-begin',driver.secret)
            if m['plan']!=plan:raise Hold('different supersession action')
            _a_evidence(driver,p,now)
            return existing
        if root.exists():raise Hold('partial/corrupt A fence without begin')
        obs=_b_open(observation,'b-observation',b_keys);_fresh(obs['at'],now)
        if obs['plan_sha256']!=plan['sha256']:raise Hold('B evidence plan mismatch')
        _complete_b_evidence(obs['evidence'],p)
        _a_evidence(driver,p,now)
        record=sealed('a-begin',dict(plan=plan,b_observation=observation,at=_time(now).isoformat(),
            signer_key_id=driver.key_id),driver.secret)
        _publish(root,'begin.json',record,hook)
        return record

def fence_b(begin,*,a_secret,b_secret,b_key_id,now,hook=None):
    m=opened(begin,'a-begin',a_secret);plan=m['plan'];p=_plan(plan,a_secret)
    root=b_root()
    if not datetime.fromisoformat(p['old']['expires_at'])<=datetime.fromisoformat(m['at'])<=_time(now):raise Hold('B fence expiry/time mismatch')
    obs=opened(m['b_observation'],'b-observation',b_secret)
    if obs['plan_sha256']!=plan['sha256']:raise Hold('B observation plan mismatch')
    _complete_b_evidence(obs['evidence'],p)
    if root.is_symlink() or not root.is_dir():raise Hold('B fence boundary missing')
    with bounded_file_lock(root/'.lock',timeout_seconds=10):
        _fence_tree(root,{'.lock','fence.json'})
        path=root/'fence.json'
        if path.exists():
            record=_record(path);old=opened(record,'b-fence',b_secret)
            if old['begin_sha256']!=begin['sha256']:raise Hold('different B lineage action')
            b_evidence(p)
            return record
        if any(q.name!='.lock' for q in root.iterdir()):raise Hold('unknown B fence state')
        evidence=b_evidence(p)
        record=sealed('b-fence',dict(begin_sha256=begin['sha256'],plan_sha256=plan['sha256'],
            old=p['old'],successor_scope=p['successor_scope'],evidence=evidence,
            signer_key_id=b_key_id,at=_time(now).isoformat()),b_secret)
        _publish(root,'fence.json',record,hook)
        return record

def complete_abandonment(driver,plan,receipt,*,b_keys,now,hook=None):
    p=_plan(plan,driver.secret)
    with bounded_file_lock(driver.root/'.lock',timeout_seconds=10):
        root=a_root(driver.case);_fence_tree(root,{'begin.json','complete.json'})
        begin=_record(root/'begin.json');bm=opened(begin,'a-begin',driver.secret)
        if bm['plan']!=plan:raise Hold('A plan conflict')
        r=_b_open(receipt,'b-fence',b_keys)
        if (r['begin_sha256']!=begin['sha256'] or r['plan_sha256']!=plan['sha256']
            or r['old']!=p['old'] or r['successor_scope']!=p['successor_scope']):raise Hold('B fence binding mismatch')
        _complete_b_evidence(r['evidence'],p)
        if not datetime.fromisoformat(bm['at'])<=datetime.fromisoformat(r['at'])<=_time(now):raise Hold('fence clock mismatch')
        _a_evidence(driver,p,now)
        path=root/'complete.json'
        if path.exists():
            existing=_record(path);m=opened(existing,'a-complete',driver.secret)
            if m['begin_sha256']!=begin['sha256'] or m['b_fence']!=receipt:raise Hold('complete conflict')
            return existing
        record=sealed('a-complete',dict(begin_sha256=begin['sha256'],b_fence=receipt,
            operator=p['operator'],action_id=p['action_id'],reason='expired_undispatched',
            old=p['old'],successor_scope=p['successor_scope'],signer_key_id=driver.key_id,
            at=_time(now).isoformat(),successor_issued=False),driver.secret)
        _publish(root,'complete.json',record,hook)
        return record

def successor_admission(*args,**kwargs):
    raise Hold('supersession certificate is not successor authorization; issuance disabled')
