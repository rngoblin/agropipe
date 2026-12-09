"""Refresh the existing frozen pricing evidence; GET-only, no financial writes.

The lifecycle is opt-in at admission (AGROPIPE_PRICING_REFRESH_REQUIRED=1).
A failed/in-progress refresh blocks dispatch even if the previous evidence is fresh.
The existing 24h validator remains authoritative. No new pricing policy is defined.
"""
from __future__ import annotations
import argparse
from datetime import datetime, timezone, timedelta
import fcntl
import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import threading
import uuid
from contextlib import contextmanager
import urllib.request
import urllib.error
from state_atomicity import atomic_write_json, atomic_write_bytes
from .first_case_budget import (MODEL, WORKSPACE_ID, PRICING_SOURCE, INPUT_MICRO,
                               OUTPUT_MICRO, MODEL_MAX_INPUT, _pricing_evidence, BudgetStop)

SCHEMA = 'agro.pricing-refresh/v2'
MODEL_URL = 'https://api.anthropic.com/v1/models/' + MODEL
MAX_BYTES = 2_000_000
HOLD = {'pricing_changed', 'workspace_mismatch', 'model_contract_changed'}

class RefreshStop(Exception):
    pass

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

class Tables(HTMLParser):
    def __init__(self):
        super().__init__(); self.rows=[]; self.row=None; self.cell=None
    def handle_starttag(self, tag, attrs):
        if tag=='tr': self.row=[]
        if tag in ('th','td'): self.cell=[]
    def handle_data(self, data):
        if self.cell is not None: self.cell.append(data)
    def handle_endtag(self, tag):
        if tag in ('th','td') and self.cell is not None:
            if self.row is not None: self.row.append(' '.join(' '.join(self.cell).split()))
            self.cell=None
        if tag=='tr' and self.row is not None:
            self.rows.append(self.row); self.row=None

def official_rates(body):
    """Fail closed on absent/ambiguous table, units, headers or model identity.

    Deliberately narrow HTML table grammar. A provider markup change requires
    parser review, not guesses or a timestamp-only refresh.
    """
    parser=Tables(); parser.feed(body.decode('utf-8'))
    matches=[]; header=None
    for row in parser.rows:
        lowered=[v.casefold() for v in row]
        if lowered and lowered[0] in {'model','model name'}:
            header=lowered; continue
        if not row or row[0] not in {'Opus 5','Claude Opus 5',MODEL}: continue
        if header is None or len(row)!=len(header): raise RefreshStop('source_contract_changed')
        def rate(kind):
            indices=[i for i,h in enumerate(header) if h in {kind,kind+' price',kind+' tokens'}]
            if len(indices)!=1: raise RefreshStop('source_contract_changed')
            value=row[indices[0]]
            m=re.fullmatch(r'\$([0-9]+(?:\.[0-9]+)?)\s*/\s*(?:MTok|million tokens|1M tokens)',value)
            if not m: raise RefreshStop('source_contract_changed')
            from decimal import Decimal
            return Decimal(m[1])
        matches.append((rate('input'),rate('output')))
    if len(matches)!=1: raise RefreshStop('source_contract_changed')
    if matches[0]!=(INPUT_MICRO,OUTPUT_MICRO): raise RefreshStop('pricing_changed')
    return matches[0]

def get_once(url, headers, opener=None):
    request=urllib.request.Request(url,method='GET',headers=headers)
    try:
        with (opener or urllib.request.build_opener(NoRedirect())).open(request,timeout=30) as response:
            if response.status!=200 or response.geturl()!=url: raise RefreshStop('provider_unavailable')
            data=response.read(MAX_BYTES+1)
            if len(data)>MAX_BYTES: raise RefreshStop('source_contract_changed')
            return data
    except urllib.error.HTTPError as exc:
        raise RefreshStop('model_unavailable' if url==MODEL_URL and exc.code==404 else 'provider_unavailable') from None
    except (urllib.error.URLError,TimeoutError,OSError):
        raise RefreshStop('provider_unavailable') from None

def verify_model_access(key, workspace, *, get=get_once):
    # Same approved GET /models mechanism and workspace header as the previous helper.
    if workspace!=WORKSPACE_ID: raise RefreshStop('workspace_mismatch')
    if not isinstance(key,str) or not key or any(c in key for c in '\r\n'):
        raise RefreshStop('credential_unavailable')
    metadata=json.loads(get(MODEL_URL,{'x-api-key':key,'anthropic-version':'2023-06-01',
                                     'anthropic-workspace-id':WORKSPACE_ID}))
    if metadata.get('workspace_id',WORKSPACE_ID)!=WORKSPACE_ID: raise RefreshStop('workspace_mismatch')
    if metadata.get('id')!=MODEL: raise RefreshStop('model_contract_changed')
    if (metadata.get('type')!='model' or metadata.get('max_input_tokens')!=MODEL_MAX_INPUT
            or metadata.get('max_tokens')!=128000): raise RefreshStop('model_contract_changed')
    return {'model_metadata_sha256':hashlib.sha256(json.dumps(metadata,sort_keys=True).encode()).hexdigest(),
            'access_verified_at_utc':datetime.now(timezone.utc).isoformat()}

def verify_once(key, workspace, *, get=get_once):
    access = verify_model_access(key, workspace, get=get)
    document=get(PRICING_SOURCE,{'Accept':'text/html'})
    official_rates(document)
    return {**access, 'source_sha256':hashlib.sha256(document).hexdigest()}

def status_path(path): return path.with_name(path.name+'.refresh.json')
def digest(raw): return hashlib.sha256(raw).hexdigest()
def safe_file(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077:
        raise RefreshStop('unsafe_evidence')

class PricingLifecycle:
    """Process-owned admission gate. Durable READY alone never authorizes dispatch.

    The same instance performs refresh and protects the final SDK boundary. A
    new process/session starts closed, including when persistence is unavailable.
    The scheduler uses this instance inside B, never an out-of-process cron writer.
    """
    def __init__(self, path, *, snapshot_path=None, approved_snapshot_sha256=None):
        self.path = Path(path)
        self.snapshot_path = snapshot_path
        self.approved_snapshot_sha256 = approved_snapshot_sha256
        self.pid = os.getpid()
        self.session = uuid.uuid4().hex
        self._lock = threading.RLock()
        self._state = 'FAILED'
        self._category = 'refresh_required'
        self._stop = threading.Event()
        self._thread = None

    def _admitted(self, raw):
        if self.pid != os.getpid() or self._state != 'READY':
            return False
        try:
            safe_file(self.path)
            side = status_path(self.path)
            safe_file(side)
            state = json.loads(side.read_bytes())
            evidence = json.loads(raw)
            _pricing_evidence(evidence, allow_expired=bool(self.snapshot_path))
            if self.snapshot_path:
                from .pricing_snapshot import load
                snapshot, snapshot_hash = load(self.snapshot_path, self.approved_snapshot_sha256)
                access = datetime.fromisoformat(state['access_verified_at_utc'])
                if not timedelta(0)<=datetime.now(timezone.utc)-access<=timedelta(hours=24):
                    return False
                if (state.get('snapshot_sha256') != snapshot_hash
                        or evidence['verified_at_utc'] != snapshot['verified_at_utc']):
                    return False
            return (state['schema'] == SCHEMA and state['status'] == 'READY'
                    and state['session'] == self.session
                    and state['evidence_sha256'] == digest(raw)
                    and self.path.read_bytes() == raw)
        except (OSError, ValueError, KeyError, TypeError, RefreshStop, BudgetStop):
            return False

    def admission(self, raw):
        if not self._lock.acquire(blocking=False):
            return False
        try:
            return self._admitted(raw)
        finally:
            self._lock.release()

    @contextmanager
    def dispatch_guard(self):
        # Do not wait for network verification in the dispatch/health path.
        if not self._lock.acquire(blocking=False):
            raise RefreshStop('pricing_refresh_in_progress')
        fd = None
        try:
            try:
                fd = os.open(self.path.with_name(self.path.name+'.refresh.lock'), os.O_RDONLY | os.O_NOFOLLOW)
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                raw = self.path.read_bytes()
            except OSError:
                raise RefreshStop('pricing_not_ready') from None
            if not self._admitted(raw):
                raise RefreshStop('pricing_not_ready')
            # Held through reserve, mark_dispatch and the one SDK invocation.
            yield json.loads(raw)
        finally:
            if fd is not None:
                os.close(fd)
            self._lock.release()

    def approved_evidence(self, evidence):
        try:
            raw = self.path.read_bytes()
            return bool(self.snapshot_path) and json.loads(raw)==evidence and self.admission(raw)
        except (OSError, ValueError):
            return False

    def status(self):
        if self._state == 'READY':
            try:
                if self.snapshot_path:
                    from .pricing_snapshot import load
                    load(self.snapshot_path, self.approved_snapshot_sha256)
                if not self.admission(self.path.read_bytes()):
                    return {'schema': SCHEMA, 'status': 'FAILED', 'category': 'admission_recheck_required'}
            except (OSError, ValueError, RefreshStop) as exc:
                category = str(exc) if isinstance(exc, RefreshStop) else 'admission_recheck_required'
                return {'schema': SCHEMA, 'status': 'FAILED', 'category': category}
        return {'schema': SCHEMA, 'status': self._state, 'category': self._category}

    def refresh(self, *, key, workspace=WORKSPACE_ID, get=get_once, fault=None,
                recover_interrupted=False):
        if self.pid != os.getpid():
            raise RefreshStop('process_changed')
        if not self._lock.acquire(blocking=False):
            return {'schema': SCHEMA, 'status': 'FAILED', 'category': 'refresh_busy'}
        fd = None
        locked = False
        state = {'schema': SCHEMA, 'session': self.session, 'status': 'REFRESHING',
                 'category': 'refresh_in_progress',
                 'started_at': datetime.now(timezone.utc).isoformat()}
        # Revoke in memory BEFORE any filesystem operation, including open/lock.
        self._state, self._category = 'REFRESHING', 'refresh_in_progress'
        path, side = self.path, status_path(self.path)
        try:
            if not path.is_absolute():
                raise RefreshStop('unsafe_evidence')
            safe_file(path)
            metadata = path.stat()
            if (metadata.st_uid, metadata.st_gid) != (os.geteuid(), os.getegid()):
                raise RefreshStop('evidence_owner_mismatch')
            fd = os.open(path.with_name(path.name+'.refresh.lock'),
                         os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = True
            if side.exists():
                safe_file(side)
                previous = json.loads(side.read_bytes())
                if previous.get('category') in HOLD:
                    raise RefreshStop(previous['category'])
                if ((previous.get('status') == 'REFRESHING'
                     or previous.get('category') == 'interrupted_refresh')
                        and not recover_interrupted):
                    raise RefreshStop('interrupted_refresh')
            atomic_write_json(side, state)
            if fault: fault('refreshing')
            original = path.read_bytes()
            evidence = json.loads(original)
            _pricing_evidence(evidence, allow_expired=True)
            if self.snapshot_path:
                from .pricing_snapshot import load
                snapshot, snapshot_hash = load(self.snapshot_path, self.approved_snapshot_sha256)
                access = verify_model_access(key, workspace, get=get)
                proof = {**access, 'snapshot_sha256': snapshot_hash, 'mechanism': 'owner-approved-snapshot'}
                state['access_verified_at_utc'] = access['access_verified_at_utc']
                verified_at = snapshot['verified_at_utc']
                state['snapshot_sha256'] = snapshot_hash
            else:
                proof = verify_once(key, workspace, get=get)
                verified_at = datetime.now(timezone.utc).isoformat()
            if fault: fault('verified')
            evidence['verified_at_utc'] = verified_at
            _pricing_evidence(evidence, allow_expired=bool(self.snapshot_path))
            archive = path.with_name(path.name+'.history')
            archive.mkdir(mode=0o700, exist_ok=True)
            if archive.is_symlink():
                raise RefreshStop('unsafe_evidence')
            old = archive/(digest(original)+'.json')
            if not old.exists():
                atomic_write_bytes(old, original, expected_sha256=None)
            elif old.read_bytes() != original:
                raise RefreshStop('history_conflict')
            record = {'schema': SCHEMA, 'session': self.session,
                      'previous_sha256': digest(original), **proof,
                      'verified_at_utc': evidence['verified_at_utc']}
            receipt = archive/(digest(json.dumps(record, sort_keys=True).encode())+'.receipt.json')
            atomic_write_json(receipt, record, expected_sha256=None)
            if fault: fault('archived')
            atomic_write_json(path, evidence, expected_sha256=digest(original), mode=0o600)
            if fault: fault('replaced')
            state.update(status='READY', category=None,
                         evidence_sha256=digest(path.read_bytes()),
                         completed_at=datetime.now(timezone.utc).isoformat())
            atomic_write_json(side, state)
            if fault: fault('ready_persisted')
            self._state, self._category = 'READY', None
            return state
        except Exception as exc:
            allowed = HOLD | {'interrupted_refresh', 'unsafe_evidence', 'evidence_owner_mismatch',
                              'provider_unavailable', 'model_unavailable', 'credential_unavailable',
                              'source_contract_changed', 'history_conflict', 'snapshot_unapproved',
                              'snapshot_invalid', 'snapshot_expired_or_invalid_time'}
            category = str(exc) if isinstance(exc, RefreshStop) and str(exc) in allowed else 'refresh_failed'
            self._state, self._category = 'FAILED', category
            state.update(status='FAILED', category=category,
                         completed_at=datetime.now(timezone.utc).isoformat())
            # Diagnostic persistence is best-effort; admission stays closed even
            # if this write fails as well. Never fall back to an old READY file.
            try:
                if locked:
                    atomic_write_json(side, state)
            except Exception:
                pass
            return state
        finally:
            if self._state == 'REFRESHING':  # BaseException/process interruption
                self._state, self._category = 'FAILED', 'interrupted_refresh'
            if fd is not None:
                os.close(fd)
            self._lock.release()

    def start(self, *, key, interval_seconds=21600, get=get_once):
        """One worker in the existing B process; disabled unless admission opts in."""
        if self.pid != os.getpid() or self._thread is not None:
            raise RefreshStop('worker_already_started_or_process_changed')
        if not 60 <= interval_seconds <= 43200:
            raise ValueError('refresh interval outside bounded range')
        def work():
            while not self._stop.is_set():
                self.refresh(key=key, get=get)
                if self._stop.wait(interval_seconds):
                    break
        self._thread = threading.Thread(target=work, name='pricing-refresh', daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1)


# CLI/test helper instances are process-local. B owns its explicit lifecycle;
# a successful standalone command cannot open B's in-memory admission gate.
_LOCAL = {}
def lifecycle_for(path):
    key = (os.getpid(), str(Path(path).absolute()))
    if key not in _LOCAL:
        _LOCAL[key] = PricingLifecycle(path)
    return _LOCAL[key]

def admission(path, raw):
    return lifecycle_for(path).admission(raw)

def refresh(path, *, key, workspace=WORKSPACE_ID, get=get_once, fault=None,
            recover_interrupted=False):
    return lifecycle_for(path).refresh(key=key, workspace=workspace, get=get,
                                       fault=fault, recover_interrupted=recover_interrupted)

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--evidence',type=Path,required=True)
    parser.add_argument('--recover-interrupted', action='store_true',
                        help='Explicit reviewed recovery; never clears tariff/identity HOLD')
    args=parser.parse_args()
    try: result=refresh(args.evidence,key=os.environ.get('ANTHROPIC_API_KEY'),
                        recover_interrupted=args.recover_interrupted)
    except Exception: result={'schema':SCHEMA,'status':'FAILED','category':'refresh_failed'}
    print(json.dumps(result))
    return 0 if result['status']=='READY' else 1

if __name__=='__main__': raise SystemExit(main())
