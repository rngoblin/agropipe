"""Operator-only read-only B absence attestation; never invokes a provider."""
from datetime import datetime, timezone, timedelta
import hashlib
import hmac
import re
import sqlite3
from pathlib import Path
from .security import canonical_json_bytes

SCHEMA = 'agro.pre-dispatch-absence/v1'
class ReauthorizationStop(ValueError): pass

def digest(value):
    return 'sha256:' + hashlib.sha256(canonical_json_bytes(value)).hexdigest()

def sign(value, key):
    if not isinstance(key, bytes) or len(key)<32: raise ReauthorizationStop('signing key unavailable')
    return {**value, 'signature':'hmac-sha256:'+hmac.new(key,canonical_json_bytes(value),hashlib.sha256).hexdigest()}

def verify(value, keys):
    if not isinstance(value,dict):raise ReauthorizationStop('signed object required')
    material={k:v for k,v in value.items() if k!='signature'}
    key=keys.get(material.get('key_id'))
    if key is None or not hmac.compare_digest(str(value.get('signature')),sign(material,key)['signature']):
        raise ReauthorizationStop('signature invalid')
    return material

def utc(value):
    d=datetime.fromisoformat(value)
    if d.tzinfo is None or d.utcoffset()!=timedelta(0):raise ReauthorizationStop('UTC timestamp required')
    return d

def attest(*, jobs_path, ledger_path, case_id, previous_sha256, authorized_at,
           release, route_sha256, key_id, key):
    """Conservatively refuse ANY B activity since the original authorization.

    No case index exists in jobs. Searching only a dashboard count or substring
    is insufficient; a global quiet window plus no ledger case proves absence.
    Concurrent/out-of-window activity must be reconciled, never guessed away.
    """
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}_\d{3}',case_id):raise ReauthorizationStop('case id invalid')
    start=utc(authorized_at);now=datetime.now(timezone.utc)
    if start>now:raise ReauthorizationStop('future authorization')
    hashes={}
    for name,path in [('jobs',jobs_path),('ledger',ledger_path)]:
        path=Path(path)
        if not path.is_absolute() or path.is_symlink() or not path.is_file():raise ReauthorizationStop('database unavailable')
        with sqlite3.connect(path.as_uri()+'?mode=ro',uri=True) as db:
            db.execute('BEGIN')
            if db.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise ReauthorizationStop('database integrity')
            if name=='jobs':
                if db.execute('PRAGMA user_version').fetchone()[0]!=2:raise ReauthorizationStop('jobs schema')
                for table,cols in [('jobs',('created_at','updated_at')),('attempts',('started_at','finished_at')),('job_tombstones',('removed_at',))]:
                    for row in db.execute('SELECT '+','.join(cols)+' FROM '+table):
                        if any(v is not None and utc(v)>=start for v in row):raise ReauthorizationStop('B activity since authorization')
                if db.execute("SELECT 1 FROM jobs WHERE state NOT IN ('succeeded','failed')").fetchone() or db.execute('SELECT 1 FROM attempts WHERE finished_at IS NULL').fetchone():raise ReauthorizationStop('unfinished B operation')
            else:
                if db.execute('PRAGMA user_version').fetchone()[0]!=1:raise ReauthorizationStop('ledger schema')
                if db.execute('SELECT 1 FROM cases WHERE case_id=? OR reserved_micro!=0',(case_id,)).fetchone():raise ReauthorizationStop('case admitted or reservation exists')
                if db.execute("SELECT 1 FROM stages WHERE case_id=? OR state IN ('RESERVED','DISPATCHING','AMBIGUOUS')",(case_id,)).fetchone():raise ReauthorizationStop('stage or ambiguity exists')
            hashes[name]=digest(list(db.iterdump()))
    return sign(dict(schema=SCHEMA,case_id=case_id,previous_sha256=previous_sha256,
        authorized_at=authorized_at,release=release,route_sha256=route_sha256,
        issued_at=now.isoformat(),database_hashes=hashes,no_jobs_or_attempts=True,
        no_reservations=True,key_id=key_id),key)

def check_attestation(value, keys, *, case_id, previous_sha256, authorized_at, release, route_sha256):
    v=verify(value,keys)
    expected=dict(schema=SCHEMA,case_id=case_id,previous_sha256=previous_sha256,
        authorized_at=authorized_at,release=release,route_sha256=route_sha256,
        no_jobs_or_attempts=True,no_reservations=True)
    if any(v.get(k)!=x for k,x in expected.items()) or not timedelta(0)<=datetime.now(timezone.utc)-utc(v['issued_at'])<=timedelta(seconds=60):
        raise ReauthorizationStop('absence evidence stale or mismatched')
    return v


def configured_attestation(*, case_id, previous_sha256, authorized_at, route_id):
    """Use the existing service environment and keyring; no state initialization."""
    import os
    from .b_service import _runtime_config, _absolute_path
    from .release import load_release_identity
    from .b_routes import load_catalog
    config = _runtime_config()
    if config.port != 8444 or config.limits.max_concurrent_jobs != 1 or config.limits.max_pending_jobs != 0:
        raise ReauthorizationStop('isolated sequential B required')
    load_release_identity(config.release_manifest, config.expected_release_sha)
    routes = load_catalog(_absolute_path('AGROPIPE_B_ROUTE_CATALOG'), release=config.expected_release_sha)
    route = routes[route_id]
    route.verify(release=config.expected_release_sha, database_schema=2)
    return attest(jobs_path=config.database_path,
        ledger_path=_absolute_path('AGROPIPE_PILOT_BUDGET_DB'), case_id=case_id,
        previous_sha256=previous_sha256, authorized_at=authorized_at,
        release=config.expected_release_sha, route_sha256=route.route.sha256,
        key_id=config.signing_key_id, key=config.signing_secret)


def main(argv=None):
    import argparse
    import json
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--case', required=True)
    p.add_argument('--previous-sha256', required=True)
    p.add_argument('--authorized-at', required=True)
    p.add_argument('--route-id', required=True)
    args = p.parse_args(argv)
    try:
        result = configured_attestation(case_id=args.case,
            previous_sha256=args.previous_sha256, authorized_at=args.authorized_at,
            route_id=args.route_id)
    except Exception:
        print(json.dumps({'status': 'STOP', 'reason': 'absence_attestation_rejected'}))
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
