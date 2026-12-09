"""Offline-only integrity/privacy review; never imports a result or calls an LLM.

An expected hash must come from retained authenticated evidence, not from a new
untrusted copy. A positive review is NOT a production recovery authorization.
"""
import hashlib
from pathlib import Path
import json,re
from llm_execution.contracts import StageName
from llm_execution.stages import validate_structure
from server_boundary.privacy import assert_result_privacy


def review_saved_reasoning(path, *, expected_sha256):
    path=Path(path)
    if not expected_sha256 or not re.fullmatch(r'sha256:[0-9a-f]{64}',expected_sha256):
        raise ValueError('authenticated full-result checksum unavailable')
    if path.is_symlink() or not path.is_file():
        raise ValueError('saved reasoning unavailable; no regeneration permitted')
    raw=path.read_bytes()
    if 'sha256:'+hashlib.sha256(raw).hexdigest()!=expected_sha256:
        raise ValueError('saved reasoning checksum mismatch')
    value=validate_structure(StageName.REASONING,json.loads(raw),'offline saved reasoning')
    assert_result_privacy(StageName.REASONING,value)
    return {'status':'OFFLINE_STRUCTURE_PRIVACY_PASS','sha256':expected_sha256,
            'production_import_authorized':False,'paid_calls':0,
            'remaining':'Verify original signed job/case bindings and input semantics before any approved recovery.'}
