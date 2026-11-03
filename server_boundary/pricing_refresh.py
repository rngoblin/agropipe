"""Refresh the existing frozen pricing evidence; GET-only, no financial writes.

The lifecycle is opt-in at admission (AGROPIPE_PRICING_REFRESH_REQUIRED=1).
A failed/in-progress refresh blocks dispatch even if the previous evidence is fresh.
The existing 24h validator remains authoritative. No new pricing policy is defined.
"""
from __future__ import annotations
import argparse
from datetime import datetime, timezone
import fcntl
import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import urllib.request
import urllib.error
from state_atomicity import atomic_write_json, atomic_write_bytes
from .first_case_budget import (MODEL, WORKSPACE_ID, PRICING_SOURCE, INPUT_MICRO,
                               OUTPUT_MICRO, MODEL_MAX_INPUT, _pricing_evidence)

SCHEMA = 'agro.pricing-refresh/v1'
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

def verify_once(key, workspace, *, get=get_once):
    # Same approved GET /models mechanism and workspace header as the previous helper.
    if workspace!=WORKSPACE_ID: raise RefreshStop('workspace_mismatch')
    if not isinstance(key,str) or not key or any(c in key for c in '\r\n'):
        raise RefreshStop('credential_unavailable')
    metadata=json.loads(get(MODEL_URL,{'x-api-key':key,'anthropic-version':'2023-06-01',
                                     'anthropic-workspace-id':WORKSPACE_ID}))
    if metadata.get('workspace_id',WORKSPACE_ID)!=WORKSPACE_ID: raise RefreshStop('workspace_mismatch')
    if metadata.get('id')!=MODEL: raise RefreshStop('model_unavailable')
    if (metadata.get('type')!='model' or metadata.get('max_input_tokens')!=MODEL_MAX_INPUT
            or metadata.get('max_tokens')!=128000): raise RefreshStop('model_contract_changed')
    document=get(PRICING_SOURCE,{'Accept':'text/html'})
    official_rates(document)
    return {'source_sha256':hashlib.sha256(document).hexdigest(),
            'model_metadata_sha256':hashlib.sha256(json.dumps(metadata,sort_keys=True).encode()).hexdigest()}

def status_path(path): return path.with_name(path.name+'.refresh.json')
def digest(raw): return hashlib.sha256(raw).hexdigest()
def safe_file(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077:
        raise RefreshStop('unsafe_evidence')

def admission(path, raw):
    """No exception/raw error leakage into readiness; caller retains price validator."""
    try:
        side=status_path(Path(path));safe_file(side)
        state=json.loads(side.read_bytes())
        return (state['schema']==SCHEMA and state['status']=='READY'
                and state['evidence_sha256']==digest(raw))
    except (OSError,ValueError,KeyError,TypeError,RefreshStop): return False

def refresh(path, *, key, workspace=WORKSPACE_ID, get=get_once, fault=None):
    path=Path(path)
    if not path.is_absolute(): raise RefreshStop('unsafe_evidence')
    safe_file(path)
    metadata=path.stat()
    if (metadata.st_uid,metadata.st_gid)!=(os.geteuid(),os.getegid()):
        raise RefreshStop('evidence_owner_mismatch')
    lock=path.with_name(path.name+'.refresh.lock')
    fd=os.open(lock,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    try:
        try: fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError: return {'schema':SCHEMA,'status':'BLOCKED','category':'refresh_busy'}
        side=status_path(path)
        if side.exists():
            safe_file(side);previous=json.loads(side.read_bytes())
            if previous.get('category') in HOLD: return previous
        state={'schema':SCHEMA,'status':'REFRESHING','category':'refresh_in_progress',
               'started_at':datetime.now(timezone.utc).isoformat()}
        atomic_write_json(side,state)
        try:
            original=path.read_bytes(); evidence=json.loads(original)
            _pricing_evidence(evidence,allow_expired=True)
            proof=verify_once(key,workspace,get=get)
            if fault: fault('verified')
            evidence['verified_at_utc']=datetime.now(timezone.utc).isoformat()
            _pricing_evidence(evidence)
            # Preserve exact previous evidence, including its timestamp, content addressed.
            archive=path.with_name(path.name+'.history');archive.mkdir(mode=0o700,exist_ok=True)
            if archive.is_symlink(): raise RefreshStop('unsafe_evidence')
            old=archive/(digest(original)+'.json')
            if not old.exists(): atomic_write_bytes(old,original,expected_sha256=None)
            record={'schema':SCHEMA,'previous_sha256':digest(original),**proof,
                    'verified_at_utc':evidence['verified_at_utc']}
            receipt=archive/(digest(json.dumps(record,sort_keys=True).encode())+'.receipt.json')
            atomic_write_json(receipt,record,expected_sha256=None)
            if fault: fault('archived')
            atomic_write_json(path,evidence,expected_sha256=digest(original),mode=0o600)
            if fault: fault('replaced')
            state.update(status='READY',category=None,evidence_sha256=digest(path.read_bytes()),
                         completed_at=datetime.now(timezone.utc).isoformat())
        except Exception as exc:
            # Only fixed local categories. Never persist provider bodies/exception strings.
            category=str(exc) if isinstance(exc,RefreshStop) else 'refresh_failed'
            state.update(status='BLOCKED',category=category,
                         completed_at=datetime.now(timezone.utc).isoformat())
        atomic_write_json(side,state)
        return state
    finally: os.close(fd)

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--evidence',type=Path,required=True)
    args=parser.parse_args()
    try: result=refresh(args.evidence,key=os.environ.get('ANTHROPIC_API_KEY'))
    except Exception: result={'schema':SCHEMA,'status':'BLOCKED','category':'refresh_failed'}
    print(json.dumps(result))
    return 0 if result['status']=='READY' else 1

if __name__=='__main__': raise SystemExit(main())
