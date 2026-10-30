"""Operator-only recovery of a terminal privacy or signed semantic failure; no retry.

prepare -> owner-reviewed B register -> execute. Existing claims/authorizations
are evidence, never reusable permissions. All SDK traffic uses ServerAClient.
"""
import hashlib
import json
import re
from datetime import datetime, timezone, timedelta
from pathlib import Path
import owner_test_e2e as e
import owner_workflow
import case_state
from llm_execution.contracts import StageName
from server_boundary.store import AJobStore
from server_boundary.server_a import ServerAClient
from server_boundary.security import verify_result_integrity, canonical_json_bytes, sha256_bytes
from server_boundary.pre_dispatch_evidence import verify, sign, digest, utc
from server_boundary.privacy import assert_result_privacy
from state_atomicity import atomic_write_json, bounded_file_lock

SCHEMA='agro.reasoning-only-recovery/v1'
FOLDER='reasoning_only_recovery'
class RecoveryStop(ValueError): pass


def file_sha(path):return sha256_bytes(Path(path).read_bytes())


def context(case_id,operator,config_path):
    if owner_workflow.load_policy().enabled:raise RecoveryStop('workflow must remain PAUSED')
    case=e._case_dir(case_id);e._assert_trusted_case(case,operator)
    config=e.load_route_config(config_path);keys=e.load_signing_material(config.hmac_file)
    if e._release_head()!=config.expected_release or config.route.release!=config.expected_release or not config.route.enabled:
        raise RecoveryStop('incompatible release/route')
    authorization=e._load_json(case/e.AUTHORIZATION_FILENAME)
    e._validate_authorization(case,authorization,keys,execution_profile=authorization['execution_profile'],allow_expired=True)
    if manual_source(case):
        if authorization.get('authorization_mode')!='explicit-per-case' or authorization['authorized_by']!=operator:
            raise RecoveryStop('existing manual owner authorization required')
    else:
        claim=verify(e._load_json(case/'pre_dispatch_execution.json'),{keys.key_id:keys.secret})
        reauth=e._load_json(case/'pre_dispatch_reauthorization.json');verify(reauth,{keys.key_id:keys.secret})
        if claim.get('state')!='CLAIMED' or claim.get('reauthorization_sha256')!=digest(reauth):raise RecoveryStop('original claim binding invalid')
    if any((case/n).exists() for n in ['APPROVED','SEND_REQUESTED','SENDING','SENT','STUCK']):raise RecoveryStop('delivery evidence exists')
    return case,config,keys


def manual_source(case):
    return not any((case/n).exists() for n in ['owner_workflow.json','pre_dispatch_execution.json','pre_dispatch_reauthorization.json'])


def verify_original_failure(case, job_id, raw, keys):
    from server_boundary.security import verify_envelope
    from server_boundary.contracts import parse_remote_result
    envelope=json.loads(raw)
    result=parse_remote_result(verify_envelope(raw,expected_direction='b_to_a',expected_payload_type=envelope['payload_type'],keyring=keys.b_keys,now=utc(envelope['issued_at'])).payload)
    accepted=AJobStore(case).accepted_result(job_id)
    verify_result_integrity(result)
    if accepted is None or result.job_id!=job_id or result.result_checksum!=accepted.result_checksum or result.error_category!='semantic_validation' or result.status.value!='failed':
        raise RecoveryStop('original signed semantic failure mismatch')


def source(case):
    store=AJobStore(case);manual=manual_source(case);replacement=None
    if manual:
        config=e.load_route_config(owner_workflow.load_policy().route_config);keys=e.load_signing_material(config.hmac_file)
        auth=e._load_json(case/e.AUTHORIZATION_FILENAME)
        e._validate_authorization(case,auth,keys,execution_profile=auth['execution_profile'],allow_expired=True)
        replacement=e._load_json(case/FOLDER/'authorization.json')['job_id'] if (case/FOLDER/'authorization.json').is_file() else None
        ids={}
        for directory in store.root.glob('job_*'):
            if not directory.is_dir() or directory.name==replacement:continue
            job=store.load_remote_job(directory.name);stage=job.stage.value
            if stage in ids:raise RecoveryStop('multiple source jobs')
            if not (directory/'owner_test_route_binding.json').is_file():raise RecoveryStop('missing manual job binding')
            e._bind_job(case,auth,job,keys) # Existing file required above: verification only.
            ids[stage]=job.job_id
        state={}
    else:
        state=e._load_json(case/'owner_workflow.json');ids=state.get('provider_jobs',{})
    extraction=ids.get('extraction');failed=ids.get('reasoning')
    if not extraction or not failed or state.get('ambiguity'):raise RecoveryStop('terminal source identities required')
    from server_boundary.store import TERMINAL_A_STATES
    for directory in store.root.glob('job_*'):
        if manual and directory.name==replacement and store.status(directory.name).value=='created':continue
        if directory.is_dir() and store.status(directory.name) not in TERMINAL_A_STATES:raise RecoveryStop('unfinished A operation')
    values={}
    for prefix,jid,stage,status in [('extraction',extraction,'extraction','succeeded'),('failed',failed,'reasoning','failed')]:
        result=store.accepted_result(jid)
        if result is None or result.status.value!=status or store.load_remote_job(jid).stage.value!=stage:raise RecoveryStop('source result not terminal')
        verify_result_integrity(result);mapping=store.load_mapping(jid)
        request,_=ServerAClient._verify_result_request_binding(store,mapping,result)
        if prefix=="failed" and manual:
            from llm_execution.stages import assert_request_fresh
            assert_request_fresh(request,case)
        if mapping.local_case_id!=case.name:raise RecoveryStop('source case mismatch')
        for media in mapping.media_bindings:
            path=case/media.local_relative_path
            if path.is_symlink() or not path.resolve().is_relative_to(case.resolve()) or file_sha(path)!=media.local_sha256:
                raise RecoveryStop('original photograph changed')
        if prefix=='extraction':
            expected=ServerAClient._authoritative_output(mapping,result.validated_structured_output)
            if e._load_json(case/'extraction.json')!=expected:raise RecoveryStop('extraction changed')
            binding=store.authoritative_output_binding(jid)
            if binding is None or binding.authoritative_output_sha256!=sha256_bytes(canonical_json_bytes(expected)):raise RecoveryStop('extraction binding invalid')
        elif result.validated_structured_output is not None or not (result.error_category=='semantic_validation' if manual else (result.error_category or '').startswith('result_privacy_rejected_')):
            raise RecoveryStop('unsupported terminal failure category')
        values[prefix+'_job_id']=jid;values[prefix+'_result_checksum']=result.result_checksum
    preserved={}
    names=['extraction.json','pre_dispatch_execution.json','pre_dispatch_reauthorization.json',e.AUTHORIZATION_FILENAME,'intake.md','assembly.json','geo.json','weather.json','cropcalc.json','score.json']
    paths=[case/n for n in names if (case/n).is_file()]
    paths+=list((case/'photos').rglob('*'))
    for jid in [extraction,failed]:paths+=list(store.job_dir(jid).rglob('*'))
    for p in paths:
        if p.is_symlink():raise RecoveryStop('symlink evidence')
        if p.is_file():preserved[str(p.relative_to(case))]=file_sha(p)
    return {**values,'preserved':preserved,'claim_sha256':None if manual else file_sha(case/'pre_dispatch_execution.json'),'extraction_sha256':file_sha(case/'extraction.json')}


def _unchanged(case,v):
    for name,h in v['preserved'].items():
        p=case/name
        if p.is_symlink() or file_sha(p)!=h:raise RecoveryStop('historical evidence changed')


def prepare(case_id,operator,*,config_path,owner_decision,original_failure=None):
    case,config,keys=context(case_id,operator,config_path)
    expected=dict(action='reasoning_once',case_id=case_id,release=config.expected_release,route_sha256=config.route.sha256)
    manual=manual_source(case)
    if manual:
        evidence=source(case)
        request=e._request(config,StageName.REASONING,case)
        expected.update(failure_category='semantic_validation',failed_job_id=evidence['failed_job_id'],extraction_job_id=evidence['extraction_job_id'],case_revision=request.case_revision,case_limit_micro=5000000,global_limit_micro=30000000)
        if original_failure is None:raise RecoveryStop('original signed B failure required')
        verify_original_failure(case,evidence['failed_job_id'],original_failure,keys)

    if (not isinstance(owner_decision,dict) or any(owner_decision.get(k)!=v for k,v in expected.items())
            or set(owner_decision)!=set(expected)|{'owner_approval_sha256'}
            or not re.fullmatch(r'sha256:[0-9a-f]{64}',str(owner_decision['owner_approval_sha256']))
            or owner_decision['owner_approval_sha256']=='sha256:'+'0'*64):raise RecoveryStop('explicit scoped owner decision required')
    root=case/FOLDER
    if root.is_symlink():raise RecoveryStop('symlink recovery')
    with bounded_file_lock(case/'.reasoning_only_recovery.lock'):
        record_path=root/'authorization.json'
        if record_path.exists():
            record=e._load_json(record_path);v=verify(record,{keys.key_id:keys.secret});_unchanged(case,v)
            if v['owner_decision']!=owner_decision:raise RecoveryStop('different recovery already prepared')
            return record
        if (case/'reasoning.json').exists() or case_state.load_publication(case,verify_files=True) is not None:raise RecoveryStop('reasoning/publication already exists')
        state=None if manual else e._load_json(case/'owner_workflow.json')
        if not manual and (state['status']!='BLOCKED' or state['last_successful_stage']!='REASONING_RUNNING'):raise RecoveryStop('case is not a reasoning block')
        evidence=source(case);now=datetime.now(timezone.utc)
        request=e._request(config,StageName.REASONING,case,created_at=now)
        if manual and request.case_revision!=owner_decision["case_revision"]:raise RecoveryStop("case revision changed")
        client=e._client(keys);client.route_store=__import__('server_boundary.routes',fromlist=['RouteStore']).RouteStore(config.route_store_path);client.authorized_routes=(config.route,)
        identity=digest(dict(owner_decision=owner_decision,**evidence))
        job=client.create_job(request,case,pilot_case_id=case_id,ttl_seconds=config.job_ttl_seconds,recovery_identity_sha256=identity)
        if job.stage!=StageName.REASONING or job.ordered_media:raise RecoveryStop('only media-free reasoning permitted')
        record=sign(dict(**({'source_kind':'manual-semantic-v1','manual_authorization':e._load_json(case/e.AUTHORIZATION_FILENAME)} if manual else {}),schema=SCHEMA,key_id=keys.key_id,case_id=case_id,operator=operator,workflow='PAUSED',owner_decision=owner_decision,release=config.expected_release,route=config.route.model_dump(mode='json'),route_sha256=config.route.sha256,created_at=now.isoformat(),expires_at=(now+timedelta(hours=1)).isoformat(),job_id=job.job_id,request_checksum=job.request_checksum,sender_commitment=job.pilot_sender_commitment,**evidence),keys.secret)
        root.mkdir(exist_ok=True,mode=0o700)
        if state is not None:atomic_write_json(root/'prior_workflow.json',state,expected_sha256=None)
        atomic_write_json(record_path,record,expected_sha256=None)
        e._bind_job(case,dict(schema=SCHEMA,authorization_id='recovery_'+digest(record)[7:39],authorization_sha256=digest(record)),job,keys)
        return record


def execute(case_id,operator,*,config_path,record,b_receipt):
    case,config,keys=context(case_id,operator,config_path);root=case/FOLDER
    v=verify(record,{keys.key_id:keys.secret});now=datetime.now(timezone.utc)
    if (e._load_json(root/'authorization.json')!=record or v['case_id']!=case_id or v['operator']!=operator
            or v['release']!=config.expected_release or v['route_sha256']!=config.route.sha256
            or now>utc(v['expires_at'])):raise RecoveryStop('recovery scope expired or mismatched')
    _unchanged(case,v)
    with bounded_file_lock(case/'.reasoning_only_recovery.lock'):
        completed=root/'completed.json'
        if completed.exists():
            result=verify(e._load_json(completed),{keys.key_id:keys.secret})
            if result['record_sha256']!=digest(record):raise RecoveryStop('completion binding invalid')
            case_state.load_publication(case,verify_files=True);return result
        if (root/'execution.json').exists():raise RecoveryStop('recovery already claimed; no retry')
        receipt=verify(b_receipt,keys.b_keys)
        if (receipt.get('schema')!='agro.reasoning-recovery-ready/v1' or receipt.get('record_sha256')!=digest(record)
                or receipt.get('state')!='PREPARED' or receipt.get('release')!=config.expected_release
                or receipt.get('route_sha256')!=config.route.sha256
                or not timedelta(0)<=now-utc(receipt['issued_at'])<=timedelta(seconds=60)):
            raise RecoveryStop('fresh B enrollment required')
        store=AJobStore(case);job=store.load_remote_job(v['job_id'])
        from server_boundary.store import TERMINAL_A_STATES
        for directory in store.root.glob('job_*'):
            if directory.is_dir() and directory.name!=job.job_id and store.status(directory.name) not in TERMINAL_A_STATES:raise RecoveryStop('unfinished A operation')
        if job.request_checksum!=v['request_checksum'] or store.status(job.job_id).value!='created':raise RecoveryStop('job already sent or modified')
        transport=e._transport(config);e._verify_readiness(config,transport.health_status('ready'),config.expected_release,case_id=case_id)
        atomic_write_json(root/'execution.json',sign(dict(key_id=keys.key_id,state='CLAIMED',record_sha256=digest(record),at=now.isoformat()),keys.secret),expected_sha256=None)
        e._event(case,'reasoning_recovery_job_created',job_id=job.job_id,request_checksum=job.request_checksum,record_sha256=digest(record))
        client=e._client(keys);client.route_store=__import__('server_boundary.routes',fromlist=['RouteStore']).RouteStore(config.route_store_path);client.authorized_routes=(config.route,)
        # No reconciliation/resend branch. Any exception after claim is HOLD.
        output=client.run_remote(job,case,transport)
        accepted=store.accepted_result(job.job_id)
        if output is None or accepted is None or accepted.status.value!='succeeded':raise RecoveryStop('recovery not accepted; no retry')
        assert_result_privacy(StageName.REASONING,accepted.validated_structured_output)
        e._event(case,'reasoning_recovery_succeeded',job_id=job.job_id,result_checksum=accepted.result_checksum)
        _unchanged(case,v)
        atomic_write_json(root/'accepted.json',sign(dict(key_id=keys.key_id,record_sha256=digest(record),job_id=job.job_id,result_checksum=accepted.result_checksum),keys.secret),expected_sha256=None)
        for event,args in [('agronomic_assessment_built',['agronomy/assess.py',str(case)]),('case_built',['build_case.py',str(case)]),('publication_rendered',['template/render.py',str(case/'case.json')])]:e._run_command(case,event,args)
        publication=case_state.load_publication(case,verify_files=True)
        if publication is None:raise RecoveryStop('publication not committed')
        from pypdf import PdfReader
        pdf=case/next(a['filename'] for a in publication['artifacts'] if a['role']=='report_pdf')
        if len(PdfReader(pdf).pages)!=1:raise RecoveryStop('one-page publication required')
        e._event(case,'publication_committed',revision=publication['revision'],case_sha256=publication['case_sha256'],artifacts=publication['artifacts'],committed_at=publication['committed_at'])
        e._event(case,'workflow_completed',publication_revision=publication['revision'],recovery_job_id=job.job_id)
        result=sign(dict(key_id=keys.key_id,record_sha256=digest(record),job_id=job.job_id,status='APPROVAL_REQUIRED',pdf_sha256=file_sha(pdf)),keys.secret)
        atomic_write_json(completed,result,expected_sha256=None);return verify(result,{keys.key_id:keys.secret})


def accepted_selection(case):
    """Narrow assessment integration: select exactly the signed replacement pair."""
    root=Path(case)/FOLDER
    if not root.exists():return None
    if root.is_symlink():raise RecoveryStop('symlink recovery selection')
    config=e.load_route_config(owner_workflow.load_policy().route_config)
    keys=e.load_signing_material(config.hmac_file)
    record=e._load_json(root/'authorization.json');v=verify(record,{keys.key_id:keys.secret})
    claim=verify(e._load_json(root/'execution.json'),{keys.key_id:keys.secret})
    accepted=verify(e._load_json(root/'accepted.json'),{keys.key_id:keys.secret})
    if (v['case_id']!=Path(case).name or claim.get('state')!='CLAIMED'
            or claim.get('record_sha256')!=digest(record) or accepted.get('record_sha256')!=digest(record)
            or accepted.get('job_id')!=v['job_id']):raise RecoveryStop('recovery publication binding invalid')
    _unchanged(case,v);evidence=source(case)
    if any(evidence[k]!=v[k] for k in ['extraction_job_id','extraction_result_checksum','failed_job_id','failed_result_checksum','claim_sha256']):raise RecoveryStop('recovery history changed')
    store=AJobStore(case);job=store.load_remote_job(v['job_id']);result=store.accepted_result(v['job_id'])
    if (job.route.release!=v['release'] or job.route.route_sha256!=v['route_sha256']
            or job.request_checksum!=v['request_checksum'] or result is None
            or result.result_checksum!=accepted['result_checksum'] or result.status.value!='succeeded'):
        raise RecoveryStop('recovery result incompatible')
    actual={p.name for p in store.root.glob('job_*') if p.is_dir()}
    if actual!={v['extraction_job_id'],v['failed_job_id'],v['job_id']}:raise RecoveryStop('unexpected recovery job')
    return {v['extraction_job_id'],v['job_id']}


def main(argv=None):
    import argparse
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('action',choices=['prepare','execute'])
    p.add_argument('--case',required=True);p.add_argument('--operator',required=True)
    p.add_argument('--config',type=Path,default=e.DEFAULT_CONFIG)
    p.add_argument('--original-failure',type=Path)
    p.add_argument('--owner-decision',type=Path);p.add_argument('--b-receipt',type=Path)
    a=p.parse_args(argv)
    try:
        if a.action=='prepare':
            result=prepare(a.case,a.operator,config_path=a.config,owner_decision=e._load_json(a.owner_decision),original_failure=a.original_failure.read_bytes() if a.original_failure else None)
        else:
            result=execute(a.case,a.operator,config_path=a.config,record=e._load_json(e._case_dir(a.case)/FOLDER/'authorization.json'),b_receipt=e._load_json(a.b_receipt))
        print(json.dumps({'status':'PREPARED' if a.action=='prepare' else result['status'],'record_sha256':digest(result)}));return 0
    except Exception:
        print(json.dumps({'status':'HOLD','reason':'reasoning_recovery_rejected','automatic_retry':False}));return 1

if __name__=='__main__':raise SystemExit(main())
