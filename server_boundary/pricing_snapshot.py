"""Explicitly approved local pricing snapshot; never manufactures freshness.

The configured SHA256 is the owner's approval binding, provisioned separately
from the snapshot. A checksum inside the document is integrity, not approval.
"""
import hashlib
import json
import os
from datetime import datetime, timezone, timedelta
from pathlib import Path
from .first_case_budget import MODEL, WORKSPACE_ID, PRICING_SOURCE, INPUT_MICRO, OUTPUT_MICRO

SCHEMA = 'agro.approved-pricing-snapshot/v2'

def checksum(value):
    return hashlib.sha256(json.dumps({k:v for k,v in value.items() if k!='evidence_checksum'},
                                    sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()

def load(path, approved_sha256, *, now=None):
    from .pricing_refresh import RefreshStop, safe_file
    path=Path(path)
    safe_file(path)
    if not path.is_absolute() or path.stat().st_uid!=os.geteuid():
        raise RefreshStop('unsafe_evidence')
    raw=path.read_bytes()
    if len(raw)>8192 or not approved_sha256 or hashlib.sha256(raw).hexdigest()!=approved_sha256:
        raise RefreshStop('snapshot_unapproved')
    value=json.loads(raw)
    if not isinstance(value,dict) or value.get('schema')!=SCHEMA or value.get('evidence_checksum')!=checksum(value):
        raise RefreshStop('snapshot_invalid')
    if value.get('provider')!='anthropic' or value.get('model_id')!=MODEL:
        raise RefreshStop('model_contract_changed')
    if value.get('workspace_id')!=WORKSPACE_ID:
        raise RefreshStop('workspace_mismatch')
    if (type(value.get('input_usd_per_mtok')) not in (int,float)
        or type(value.get('output_usd_per_mtok')) not in (int,float)
        or value['input_usd_per_mtok']!=INPUT_MICRO or value['output_usd_per_mtok']!=OUTPUT_MICRO
        or value.get('currency')!='USD'):
        raise RefreshStop('pricing_changed')
    if (value.get('official_source')!=PRICING_SOURCE
        or not isinstance(value.get('approval_identity'),str) or not value['approval_identity'].strip()
        or not isinstance(value.get('verification_reference'),str) or not value['verification_reference'].strip()):
        raise RefreshStop('snapshot_unapproved')
    try:
        verified=datetime.fromisoformat(value['verified_at_utc'])
        approved=datetime.fromisoformat(value['approved_at_utc'])
        expires=datetime.fromisoformat(value['review_deadline_utc'])
        interval=value['review_interval_days']
        now=now or datetime.now(timezone.utc)
        if (any(t.utcoffset()!=timedelta(0) for t in (verified,approved,expires))
            or type(interval) is not int or not 1<=interval<=365
            or not verified<=approved<=now<expires
            or expires!=approved+timedelta(days=interval)):
            raise ValueError()
    except (ValueError,TypeError,KeyError):
        raise RefreshStop('snapshot_expired_or_invalid_time') from None
    return value,hashlib.sha256(raw).hexdigest()
