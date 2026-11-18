"""Durable quality closure using existing publication/approval/send boundaries."""
import hashlib,json,os
from pathlib import Path
from datetime import datetime,timezone
from state_atomicity import atomic_write_json,case_operation_lock,sha256_file
from .quality_gate import GateEvidence,evaluate
FILE='QUALITY_GATE.json'
ACTOR='agroscan-quality-gate-v1'

def read(case):
    p=Path(case)/FILE
    if not p.exists():return None
    try:
        if p.is_symlink():raise ValueError()
        v=json.loads(p.read_bytes())
        if v['schema']!='agro.v63-runtime-gate/v1' or v['case_id']!=Path(case).name:raise ValueError()
        return v
    except (ValueError,KeyError,TypeError,OSError):return {'status':'MANUAL_REVIEW','reasons':['quality_record_invalid']}

def recipient_binding(case):
    import case_state
    case=Path(case);origin=case_state.originating_recipient_reference(case)
    keys=[line.partition(':')[2].strip() for line in (case/'intake.md').read_text().splitlines() if line.partition(':')[0].strip()=='max_user_id']
    if len(keys)!=1 or not keys[0].isdigit():raise ValueError('recipient_binding_ambiguous')
    assembly=json.loads((case/'assembly.json').read_bytes())
    if (not origin or assembly.get('case_id')!=case.name or assembly.get('status')!='committed'
        or origin!='max_user_id:'+str(assembly.get('user_id'))
        or (case/'assembly.json').is_symlink()):raise ValueError('recipient_binding_invalid')
    return {'recipient':origin,'assembly_sha256':sha256_file(case/'assembly.json'),'intake_sha256':sha256_file(case/'intake.md')}

def allowlisted(crop,scenario):
    p=Path(os.environ.get('AGROPIPE_V63_ALLOWLIST',Path(__file__).resolve().parents[1]/'config/v63_autoapproval.json'))
    raw=p.read_bytes();policy=json.loads(raw)
    if policy.get('schema')!='agro.v63-autoapproval/v1':return False
    if not policy.get('entries'):return False
    if p.is_symlink() or hashlib.sha256(raw).hexdigest()!=os.environ.get('AGROPIPE_V63_ALLOWLIST_SHA256'):return False
    for row in policy['entries']:
        if (row.get('crop'),row.get('scenario'))!=(crop,scenario):continue
        proof=Path(row['validation_path'])
        if not proof.is_absolute() or proof.is_symlink() or sha256_file(proof)!=row['validation_sha256']:return False
        v=json.loads(proof.read_bytes())
        return (bool(row.get('approved_by')) and v.get('crop')==crop and v.get('scenario')==scenario
                and v.get('reproducible') is True and v.get('quality_safety_pass') is True)
    return False

def bounded_beta(case):
    import closed_beta,client_access
    return closed_beta.enabled() and client_access.is_client_case(case)

def collect(case,financial_check):
    import case_state
    from agronomy.pipeline import read_for_render,signed_inputs
    from server_boundary.bundle import OutboundBundleStore,verify_clearance
    from server_boundary.store import AJobStore
    from pypdf import PdfReader
    if any((case/name).exists() for name in ('NEEDS_REVIEW','PRIVACY_REVIEW_REQUIRED','REASONING_MANUAL_REVIEW.json','RENDER_MANUAL_REVIEW.json','CASE_COMMIT_BLOCKED')):
        raise ValueError('unresolved_safety_review')
    if any(i.severity in {'HIGH','CRITICAL'} for i in case_state.validate_case_state(case, _quality_evidence=False)):
        raise ValueError('case_integrity_review_required')
    value=read_for_render(case,allow_unmapped=True) if bounded_beta(case) else read_for_render(case)
    if value is None:raise ValueError('assessment_missing')
    a,e,r,photos=value;proof=signed_inputs(case)
    import media_retention
    provenance=media_retention.load_media_provenance(case)
    accepted=[Path(i['working_path']).name for i in provenance['items'] if i['kind']=='photo']
    if len(accepted)!=len(e['frames']) or set(accepted)!={f['file'] for f in e['frames']}:
        raise ValueError('accepted_photo_coverage_mismatch')
    store=AJobStore(case);mapping=store.load_mapping(proof['extraction']['job_id'])
    bundles=OutboundBundleStore(case);bundle=bundles.load(mapping.outbound_bundle_sha256)
    clearance=bundles.load_clearance(mapping.outbound_bundle_sha256);verify_clearance(bundle,clearance)
    if clearance.clearance_id!=mapping.privacy_clearance_id:raise ValueError('privacy_binding')
    publication=case_state.load_publication(case,verify_files=True)
    if not publication:raise ValueError('publication_missing')
    binding=case_state.current_case_binding(case);pdf=PdfReader(case/binding['artifact'])
    a4=len(pdf.pages)==1 and abs(float(pdf.pages[0].mediabox.width)-595.28)<2 and abs(float(pdf.pages[0].mediabox.height)-841.89)<2
    import client_access
    if client_access.premium_enabled() and client_access.is_client_case(case):
        from server_boundary.pixel_privacy import require_delivery
        require_delivery(case,bundle,case/binding['artifact'])
    financial=financial_check(case,proof)
    scenario='bounded_diagnostic' if bounded_beta(case) else 'no_action' if all(n['level']==0 for n in a['nutrition']) else 'preliminary'
    return a,e,r,proof,binding,financial,len(pdf.pages),a4,scenario

def safety_digest(collected):
    # Bind approval to the exact validated source, signatures and publication.
    a,e,r,proof,binding,_,pages,a4,scenario=collected
    return hashlib.sha256(json.dumps([a,e,r,proof,binding,pages,a4,scenario],sort_keys=True).encode()).hexdigest()

def validate_delivery_evidence(case,decision):
    current=collect(Path(case),lambda *_:decision['financial'])
    import autonomous
    if decision.get('automation_policy')==autonomous.POLICY:
        if not autonomous.permitted(case,decision) or autonomous.strict_reasons(current,bounded_beta=bounded_beta(case)):
            raise ValueError('automatic client safety policy no longer satisfied')
    if safety_digest(current)!=decision.get('safety_sha256'):
        raise ValueError('automatic_safety_evidence_changed')

def financial_check_from_status(status,case,proof):
    budget=status.get('pilot_budget',{})
    admission=budget.get('financial_admission',{})
    rows=[c for c in budget.get('cases',[]) if c.get('case_id')==case.name]
    jobs={v['job_id'] for v in proof.values()}
    costs=[r for r in budget.get('cost_observations',[]) if r.get('job_id') in jobs]
    import closed_beta,client_access
    if closed_beta.enabled() and client_access.is_client_case(case):
        policy=closed_beta.eligible(case);scope=budget.get('beta_admission',{})
        ok=(scope.get('authorization_id')==policy['authorization_id']
            and all(scope.get(k)==v for k,v in policy['scope'].items())
            and case.name in scope.get('case_ids',[]) and budget.get('accounting_mode')=='production-v1'
            and budget.get('global_micro')==300000000 and len(rows)==1 and rows[0].get('cost_complete') is True
            and rows[0].get('reserved_micro')==0 and type(rows[0].get('spent_micro')) is int
            and 0<=rows[0]['spent_micro']<=12000000 and len(costs)==2 and {r['job_id'] for r in costs}==jobs
            and all(r.get('case_id')==case.name and r.get('cost_status')=='known' and type(r.get('actual_micro')) is int for r in costs))
        return {'ready':ok,'reason':None if ok else 'financial_reconciliation_required','approval_reference':policy['authorization_id']}
    ok=(admission.get('ready') is True and budget.get('accounting_mode')=='production-v1'
        and budget.get('global_micro')==300_000_000 and len(rows)==1
        and rows[0].get('cost_complete') is True and rows[0].get('reserved_micro')==0
        and type(rows[0].get('spent_micro')) is int and 0<=rows[0]['spent_micro']<=5_000_000
        and len(costs)==2 and {r['job_id'] for r in costs}==jobs
        and all(r.get('case_id')==case.name and r.get('cost_status')=='known' and type(r.get('actual_micro')) is int for r in costs))
    return {'ready':ok,'reason':None if ok else 'financial_reconciliation_required','approval_reference':admission.get('approval_reference')}

def close(case,*,cutoff_ns,excluded,financial_check):
    import client_access
    import autonomous
    if client_access.is_client_case(case) and not autonomous.client(case):
        raise ValueError('client requires manual owner approval')
    import case_state
    case=Path(case)
    if case.is_symlink():raise ValueError('unsafe case')
    with case_operation_lock(case):
        previous=read(case)
        if any((case/n).exists() for n in ('SENT','SENDING','STUCK')):
            return previous or {'status':'MANUAL_REVIEW','reasons':['delivery_already_attempted']}
        existing=None
        if (case/'APPROVED').exists():
            existing=case_state.load_workflow_marker(case/'APPROVED','approved')
            if existing.get('approval_method')!='automatic-v63':return {'status':'MANUAL_APPROVED','reasons':[]}
        reasons=[];quality=None;binding=None;recipient=None;financial={'ready':False,'reason':'not_checked'};scenario=None;crop=None;safety=None
        try:
            recipient=recipient_binding(case)
            collected=collect(case,financial_check)
            safety=safety_digest(collected)
            a,e,r,proof,binding,financial,pages,a4,scenario=collected
            crop=a['crop']
            eligible=type(cutoff_ns) is int and (case/'assembly.json').stat().st_mtime_ns>cutoff_ns
            evidence=GateEvidence(case.name,json.loads((case/'assembly.json').read_bytes())['case_id'],eligible,case.name in excluded,
                True,True,tuple(f['file'] for f in e['frames']),pages,a4,True,financial.get('ready') is True,
                financial.get('ready') is True,'NOT_REQUESTED')
            quality=evaluate(evidence,a,e,r,bounded_beta=True) if bounded_beta(case) else evaluate(evidence,a,e,r);reasons.extend(quality['reasons'])
            if autonomous.client(case):reasons.extend(autonomous.strict_reasons(collected,bounded_beta=bounded_beta(case)))
            if not allowlisted(a['crop'],scenario):reasons.append('crop_scenario_not_allowlisted')
        except Exception:
            reasons.append('durable_safety_evidence_invalid')
        material={'safety_sha256':safety,'case_id':case.name,'binding':binding,'recipient_binding':recipient,'financial':financial,'scenario':scenario,'crop':crop,'reasons':sorted(set(reasons))}
        if autonomous.client(case):material['automation_policy']=autonomous.POLICY
        decision_id=hashlib.sha256(json.dumps(material,sort_keys=True).encode()).hexdigest()
        value={'schema':'agro.v63-runtime-gate/v1',**material,'decision_id':decision_id,'quality_gate':quality,
               'status':'MANUAL_REVIEW' if reasons else 'AUTO_APPROVED','evaluated_at':datetime.now(timezone.utc).isoformat()}
        if existing and (existing.get('quality_decision_id')!=decision_id or reasons):
            raise ValueError('automatic_approval_revalidation_failed')
        if previous and previous.get('decision_id')==decision_id:value=previous
        else:
            history=case/'quality_gate_history'
            if history.is_symlink():raise ValueError('unsafe history')
            history.mkdir(exist_ok=True)
            record=history/(decision_id+'.json')
            if record.exists():value=json.loads(record.read_bytes())
            else:atomic_write_json(record,value,expected_sha256=None)
            path=case/FILE;atomic_write_json(path,value,expected_sha256=sha256_file(path) if path.exists() else None)
        if not reasons:
            case_state._write_v63_approval_and_send_locked(case,value)
        return value
