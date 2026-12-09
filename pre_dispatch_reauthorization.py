"""Explicit operator-only, append-only reauthorization before the first job.

Preparation grants no dispatch. Execution requires a second owner decision,
new B attestation and an exclusive durable claim. No automatic retry path.
"""
from datetime import datetime, timezone, timedelta
import hashlib
import json
from pathlib import Path
import re
import uuid

import owner_test_e2e as e2e
import owner_workflow
from server_boundary.bundle import OutboundBundleStore, verify_clearance
from server_boundary.route_contracts import ExecutionRoute
from server_boundary.routes import RouteStore
from server_boundary.security import canonical_json_bytes
from server_boundary.pre_dispatch_evidence import (ReauthorizationStop, sign, verify, digest, check_attestation)
from state_atomicity import atomic_write_json, bounded_file_lock

FILENAME='pre_dispatch_reauthorization.json'
CLAIM='pre_dispatch_execution.json'
SCHEMA='agro.pre-dispatch-reauthorization/v1'

def file_hash(path):return 'sha256:'+hashlib.sha256(Path(path).read_bytes()).hexdigest()

def _context(case_id,operator,config_path):
    if owner_workflow.load_policy().enabled:raise ReauthorizationStop('workflow must remain paused')
    case=e2e._case_dir(case_id);e2e._assert_trusted_case(case,operator)
    config=e2e.load_route_config(config_path);signing=e2e.load_signing_material(config.hmac_file)
    if e2e._release_head()!=config.expected_release:raise ReauthorizationStop('A release mismatch')
    old_path=case/e2e.AUTHORIZATION_FILENAME
    if old_path.is_symlink():raise ReauthorizationStop('authorization symlink')
    old=e2e._validate_authorization(case,e2e._load_json(old_path),signing,
        execution_profile=e2e._load_json(old_path)['execution_profile'],allow_expired=True)
    if old['authorized_by']!=operator or old['application_release']==config.expected_release:
        raise ReauthorizationStop('operator or release transition mismatch')
    old_route=ExecutionRoute.model_validate(old['route']);new=config.route
    # Only release identity and route ID may differ, never model/profile/budget.
    if old_route.model_dump(exclude={'release','route_id'})!=new.model_dump(exclude={'release','route_id'}) or new.release!=config.expected_release or not new.enabled:
        raise ReauthorizationStop('route incompatible')
    if RouteStore(config.route_store_path).route(new.route_id)!=new:raise ReauthorizationStop('route projection mismatch')
    state=e2e._load_json(case/'owner_workflow.json')
    if state.get('status')!='BLOCKED' or state.get('last_successful_stage')!='AUTHORIZED' or state.get('ambiguity') or state.get('provider_jobs') or state.get('provider_calls_accepted') or state.get('publication'):
        raise ReauthorizationStop('case not a pre-dispatch block')
    for name in ['APPROVED','SEND_REQUESTED','SENDING','SENT','STUCK','remote_jobs','first_case_continuation.json']:
        if (case/name).exists():raise ReauthorizationStop('existing operation or delivery evidence')
    request=e2e._request(config,e2e.StageName.EXTRACTION,case)
    for key in ['case_revision','input_manifest_hash','prompt_hash']:
        if getattr(request,key)!=old[key]:raise ReauthorizationStop('source material changed')
    bundles=OutboundBundleStore(case);bundle=bundles.load(old['outbound_bundle_sha256']);clearance=bundles.load_clearance(old['outbound_bundle_sha256']);verify_clearance(bundle,clearance)
    if clearance.clearance_id!=old['privacy_clearance_id']:raise ReauthorizationStop('privacy clearance changed')
    return case,config,signing,old,request

def _decision(value,action,case,previous,new_release,route_sha):
    expected=dict(action=action,case_id=case,previous_sha256=previous,new_release=new_release,route_sha256=route_sha)
    if not isinstance(value,dict) or any(value.get(k)!=v for k,v in expected.items()) or set(value)!=set(expected)|{'owner_approval_sha256'} or not re.fullmatch(r'sha256:[0-9a-f]{64}',str(value.get('owner_approval_sha256',''))) or value['owner_approval_sha256']=='sha256:'+'0'*64:
        raise ReauthorizationStop('explicit scoped owner decision required')

def _validate(case,config,signing,old,record):
    material=verify(record,{signing.key_id:signing.secret})
    if material.get('schema')!=SCHEMA or material.get('previous_sha256')!=file_hash(case/e2e.AUTHORIZATION_FILENAME) or material.get('dispatch_authorized') is not False:
        raise ReauthorizationStop('reauthorization binding mismatch')
    new=e2e._validate_authorization(case,material['new_authorization'],signing,execution_profile=config.execution_profile)
    if new['application_release']!=config.expected_release or new['route']!=config.route.model_dump(mode='json') or new['authorized_by']!=old['authorized_by']:
        raise ReauthorizationStop('new authorization incompatible')
    for k in ['case_id','case_revision','input_manifest_hash','prompt_hash','outbound_bundle_sha256','privacy_clearance_id','owner_reference_sha256']:
        if new[k]!=old[k]:raise ReauthorizationStop('original evidence binding changed')
    return material

def prepare(case_id,operator,*,config_path,owner_decision,b_attestation):
    case,config,signing,old,request=_context(case_id,operator,config_path)
    previous=file_hash(case/e2e.AUTHORIZATION_FILENAME)
    _decision(owner_decision,'reauthorize_only',case_id,previous,config.expected_release,config.route.sha256)
    with bounded_file_lock(case/'.pre_dispatch_reauthorization.lock'):
        path=case/FILENAME
        if path.is_symlink():raise ReauthorizationStop('sidecar symlink')
        check_attestation(b_attestation,signing.b_keys,case_id=case_id,previous_sha256=previous,
            authorized_at=old['authorized_at'],release=config.expected_release,route_sha256=config.route.sha256)
        if path.exists():
            record=e2e._load_json(path);v=_validate(case,config,signing,old,record)
            if v['owner_decision']!=owner_decision:raise ReauthorizationStop('different decision already applied')
            return record
        now=datetime.now(timezone.utc)
        auth=e2e._authorization_material(case_dir=case,operator=operator,request=request,
            bundle_sha256=old['outbound_bundle_sha256'],clearance_id=old['privacy_clearance_id'],
            signing=signing,release=config.expected_release,authorized_at=now,expires_at=now+timedelta(hours=24),
            authorization_mode='explicit-per-case',policy_version='pre-dispatch-reauthorization/v1',
            execution_profile=config.execution_profile,route=config.route,authorized_routes=(config.route,))
        auth={**auth,'authorization_sha256':digest(auth)}
        auth['signature']=e2e._hmac_signature(signing.secret,auth)
        record=sign(dict(schema=SCHEMA,key_id=signing.key_id,previous_sha256=previous,
            new_authorization=auth,owner_decision=owner_decision,b_attestation=b_attestation,
            dispatch_authorized=False,audit={'event':'PRE_DISPATCH_REAUTHORIZED','event_id':'reauth_'+uuid.uuid4().hex,'at':now.isoformat(),'case_id':case_id}),signing.secret)
        _validate(case,config,signing,old,record)
        atomic_write_json(path,record,expected_sha256=None)
        if file_hash(case/e2e.AUTHORIZATION_FILENAME)!=previous:raise ReauthorizationStop('old authorization changed')
        return record

def validate_execution(case,config,signing,record):
    # Called inside existing signed run path, not by automatic workflow.
    stored=e2e._load_json(case/FILENAME)
    if stored!=record:raise ReauthorizationStop('uncommitted reauthorization')
    old=e2e._validate_authorization(case,e2e._load_json(case/e2e.AUTHORIZATION_FILENAME),signing,execution_profile=record['new_authorization']['execution_profile'],allow_expired=True)
    _validate(case,config,signing,old,record)
    claim=verify(e2e._load_json(case/CLAIM),{signing.key_id:signing.secret})
    if claim.get('reauthorization_sha256')!=digest(record) or claim.get('state')!='CLAIMED':raise ReauthorizationStop('explicit dispatch claim required')
    _decision(claim.get('owner_decision'),'dispatch_once',case.name,digest(record),config.expected_release,config.route.sha256)
    return record['new_authorization']

def execute(case_id,operator,*,config_path,owner_decision,b_attestation):
    case,config,signing,old,_=_context(case_id,operator,config_path)
    record=e2e._load_json(case/FILENAME);_validate(case,config,signing,old,record)
    _decision(owner_decision,'dispatch_once',case_id,digest(record),config.expected_release,config.route.sha256)
    check_attestation(b_attestation,signing.b_keys,case_id=case_id,previous_sha256=file_hash(case/e2e.AUTHORIZATION_FILENAME),authorized_at=old['authorized_at'],release=config.expected_release,route_sha256=config.route.sha256)
    claim=sign(dict(key_id=signing.key_id,state='CLAIMED',reauthorization_sha256=digest(record),owner_decision=owner_decision,b_attestation=b_attestation,at=datetime.now(timezone.utc).isoformat()),signing.secret)
    # Exclusive durable claim before dispatch; any error needs reconciliation.
    with bounded_file_lock(case/'.pre_dispatch_execution.lock'):
        if (case/CLAIM).exists() or (case/CLAIM).is_symlink():
            raise ReauthorizationStop('dispatch already claimed; reconciliation required')
        atomic_write_json(case/CLAIM,claim,expected_sha256=None)
    return e2e.run(case_id,operator,config_path,pre_dispatch_reauthorization=record)


def main(argv=None):
    import argparse
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('action',choices=['prepare','execute'])
    p.add_argument('--case',required=True)
    p.add_argument('--operator',required=True)
    p.add_argument('--config',type=Path,required=True)
    p.add_argument('--owner-decision',type=Path,required=True)
    p.add_argument('--b-attestation',type=Path,required=True)
    args=p.parse_args(argv)
    try:
        for path in [args.owner_decision,args.b_attestation]:
            if path.is_symlink() or path.stat().st_size>65536:raise ReauthorizationStop('bounded regular inputs required')
        value=(prepare if args.action=='prepare' else execute)(args.case,args.operator,
            config_path=args.config,owner_decision=json.loads(args.owner_decision.read_text()),
            b_attestation=json.loads(args.b_attestation.read_text()))
        print(json.dumps({'status':'prepared' if args.action=='prepare' else 'completed',
            'case_id':args.case,'record_sha256':digest(value)}))
        return 0
    except Exception:
        print(json.dumps({'status':'STOP','reason':'pre_dispatch_reauthorization_rejected'}))
        return 1

if __name__=='__main__':raise SystemExit(main())
