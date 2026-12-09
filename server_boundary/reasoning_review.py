"""Explicit A-side derivation from a signed B failure, never a successful job."""
import json
from pathlib import Path
from llm_execution.contracts import StageName
from llm_execution.stages import hydrate_request,validate_structure,validate_semantics,assert_request_fresh
from .security import verify_envelope,canonical_json_bytes,sha256_bytes,verify_result_integrity
from .privacy import assert_result_privacy
from .store import AJobStore
from .contracts import SignedEnvelopeV1
from state_atomicity import atomic_write_json,bounded_file_lock

MARKER='REASONING_MANUAL_REVIEW.json'
class ReviewRequired(ValueError):pass

def validate(case,job,raw,b_keys,*,historical=False):
    from .server_a import ServerAClient
    envelope=SignedEnvelopeV1.model_validate_json(raw)
    verified=verify_envelope(raw,expected_direction='b_to_a',expected_payload_type='reasoning_review',
                             keyring=b_keys,now=envelope.issued_at if historical else None)
    v=verified.payload;store=AJobStore(case);failure=store.accepted_result(job.job_id)
    if failure is None or failure.status.value!='failed' or failure.error_category!='semantic_validation':raise ReviewRequired('signed semantic failure required')
    verify_result_integrity(failure)
    mapping=store.load_mapping(job.job_id);request,_=ServerAClient._verify_result_request_binding(store,mapping,failure)
    if (job.stage!=StageName.REASONING or v['schema']!='agro.protected-reasoning/v1'
        or v['job_id']!=job.job_id or v['request_checksum']!=job.request_checksum
        or v['failure_result_checksum']!=failure.result_checksum or v['release']!=job.route.release
        or v['route_sha256']!=job.route.route_sha256 or v['privacy']!='PASS'):
        raise ReviewRequired('review identity mismatch')
    if v['state']!='REPAIRED':raise ReviewRequired('no provable local repair')
    if v.get('repair_version')!='refs-only-v1' or not v.get('changes'):
        raise ReviewRequired('unsupported derivation certificate')
    candidate=validate_structure(StageName.REASONING,v['candidate'],'signed local repair')
    if sha256_bytes(canonical_json_bytes(candidate))!=v['candidate_sha256']:raise ReviewRequired('candidate hash mismatch')
    import re
    for change in v['changes']:
        match=re.fullmatch(r'plant_health\[(\d+)\]\.refs',change.get('path',''))
        if not match or len(change.get('before',[]))!=1 or len(change.get('after',[]))!=1:
            raise ReviewRequired('not a bounded refs-only repair')
        if candidate['plant_health'][int(match[1])]['refs']!=change['after']:
            raise ReviewRequired('repair certificate mismatch')
    assert_request_fresh(request,case)
    inputs=hydrate_request(request,case)
    assert_result_privacy(StageName.REASONING,candidate)
    authoritative=validate_structure(StageName.REASONING,ServerAClient._authoritative_output(mapping,candidate),'review projection')
    if validate_semantics(StageName.REASONING,authoritative,inputs):raise ReviewRequired('full semantic revalidation failed')
    return authoritative,{'job_id':job.job_id,'output_sha256':v['candidate_sha256'],
                        'authoritative_output_sha256':sha256_bytes(canonical_json_bytes(authoritative)),
                        'request_checksum':job.request_checksum,'original_failed_result_checksum':failure.result_checksum,
                        'derivation':'deterministic-local-ref-repair/v1','review_sha256':sha256_bytes(raw)}

def apply(client,job,case,transport):
    case=Path(case);folder=case/'reasoning_review'
    if folder.is_symlink():raise ReviewRequired('unsafe review directory')
    folder.mkdir(mode=0o700,exist_ok=True)
    if folder.stat().st_mode&0o077:raise ReviewRequired('review permissions')
    proof=folder/(job.job_id+'.json')
    if proof.is_symlink():raise ReviewRequired('unsafe review proof')
    with bounded_file_lock(case/'.reasoning_review.lock'):
        try:
            if proof.exists():raw=proof.read_bytes()
            else:
                raw=transport.reasoning_review(client.serialize_job(job))
                # Persist only a verified signed review, not arbitrary network content.
                verify_envelope(raw,expected_direction='b_to_a',expected_payload_type='reasoning_review',keyring=client.b_verification_keys)
                atomic_write_json(proof,json.loads(raw),expected_sha256=None);proof.chmod(0o600);raw=proof.read_bytes()
            candidate,binding=validate(case,job,raw,client.b_verification_keys,historical=True)
            target=case/'reasoning.json'
            if target.exists():
                if json.loads(target.read_text())!=candidate:raise ReviewRequired('reasoning artifact conflict')
            else:atomic_write_json(target,candidate,expected_sha256=None)
            return target,binding
        except Exception:
            marker=case/MARKER
            if not marker.exists():atomic_write_json(marker,{'schema':'agro.reasoning-manual-review/v1','job_id':job.job_id,'reason':'local_repair_unproven','paid_retry':False},expected_sha256=None)
            raise ReviewRequired('reasoning requires manual review; no paid retry') from None

def accepted_binding(case,job):
    import owner_test_e2e as e,owner_workflow
    case=Path(case);config=e.load_route_config(owner_workflow.load_policy().route_config);keys=e.load_signing_material(config.hmac_file)
    proof=case/'reasoning_review'/(job.job_id+'.json')
    if proof.is_symlink() or not proof.is_file():raise ReviewRequired('missing local repair proof')
    candidate,binding=validate(case,job,proof.read_bytes(),keys.b_keys,historical=True)
    if json.loads((case/'reasoning.json').read_text())!=candidate:raise ReviewRequired('derived artifact modified')
    return binding
