"""Owner-approved two-case window inside the existing workflow and delivery gates."""
from pathlib import Path
from datetime import datetime
import hashlib,hmac,json,os
from state_atomicity import atomic_write_json,sha256_file,case_operation_lock
from server_boundary.multi_case_budget import PilotBudgetStop
from server_boundary.showcase_budget import validate,KIND

FILE='showcase_execution.json'
DECISION='showcase_quality.json'
ACTOR='owner-authorized-showcase-policy'


def policy():
    if os.environ.get('AGROPIPE_SHOWCASE_ENABLED')!='1':return None
    path=Path(os.environ.get('AGROPIPE_SHOWCASE_POLICY',''))
    if (not path.is_absolute() or path.is_symlink() or not path.is_file()
        or path.stat().st_mode & 0o022 or path.stat().st_uid!=0
        or sha256_file(path)!=os.environ.get('AGROPIPE_SHOWCASE_POLICY_SHA256')):
        raise PilotBudgetStop('showcase policy missing or changed')
    value=json.loads(path.read_bytes());validate(value['scope'])
    if set(value)!={'authorization_id','scope'}:raise PilotBudgetStop('invalid showcase policy')
    return value


def eligible(case,p=None):
    import owner_test_e2e as o
    case=Path(case);p=p or policy()
    if not p:return False
    scope=p['scope'];validate(scope)
    trusted=o._assert_real_owner_case(case,o.load_auth_settings().username)
    config=o.load_route_config(o.DEFAULT_CONFIG);signing=o.load_signing_material(config.hmac_file)
    sender=hmac.new(o._client(signing).signing_secret,('agro.pilot.sender/v1:'+str(trusted['owner_id'])).encode(),hashlib.sha256).hexdigest()
    if (sender!=scope['sender_sha256'] or o._release_head()!=scope['release']
        or case.name in scope['excluded_case_ids']
        or (case/'assembly.json').stat().st_mtime_ns<=int(datetime.fromisoformat(scope['approved_at']).timestamp()*1e9)):
        raise PilotBudgetStop('showcase owner/new-case/release mismatch')
    if trusted['assembly'].get('voice',0)!=0 or not 1<=trusted['assembly'].get('photos',0)<=5:
        raise PilotBudgetStop('showcase accepts text and one to five photos, no auxiliary paid calls')
    return True


def record(case):
    case=Path(case)
    if not (case/FILE).exists():return None
    p=policy()
    if not p:return None
    eligible(case,p)
    row=json.loads((case/FILE).read_bytes())
    expected={'case_id':case.name,'authorization_id':p['authorization_id'],'scope_sha256':hashlib.sha256(json.dumps(p['scope'],sort_keys=True).encode()).hexdigest(),'assembly_sha256':sha256_file(case/'assembly.json')}
    if row!=expected:raise PilotBudgetStop('showcase execution binding changed')
    return row


def accept_admission(case_id,status,release):
    import owner_test_e2e as o
    p=policy()
    if not p:return False
    c=o._case_dir(case_id);eligible(c,p)
    s=status.get('pilot_budget',{}).get('showcase_admission',{})
    if (release!=p['scope']['release'] or s.get('ready') is not True
        or s.get('authorization_id')!=p['authorization_id']
        or any(s.get(k)!=v for k,v in p['scope'].items())
        or case_id in s.get('case_ids',[]) or s.get('remaining_slots',0)<1
        or status.get('infrastructure_ok') is not True
        or status['pilot_budget'].get('deployment_financial_hold')!='token_cost_bound_unverified'):
        raise PilotBudgetStop('showcase financial admission unavailable')
    return True


def verify_media(case,bundle):
    p=policy()
    if not p:return
    if not record(case):raise PilotBudgetStop('showcase claim missing')
    hashes=[m.sha256 for m in bundle.ordered_media]
    if not hashes or len(hashes)>5 or len(set(hashes))!=len(hashes) or not set(hashes)<=set(p['scope']['reviewed_media_sha256']):
        raise PilotBudgetStop('new photographs require visual privacy review')


def start(case):
    import owner_test_e2e as o
    p=policy()
    if not p:return False
    c=Path(case);eligible(c,p)
    # Never automatically resume a claimed attempt, including after process restart.
    if (c/FILE).exists():raise PilotBudgetStop('showcase attempt already claimed; operator recovery only')
    config=o.load_route_config(o.DEFAULT_CONFIG)
    s=o._transport(config).admission_status();accept_admission(c.name,s,p['scope']['release'])
    row={'case_id':c.name,'authorization_id':p['authorization_id'],'scope_sha256':hashlib.sha256(json.dumps(p['scope'],sort_keys=True).encode()).hexdigest(),'assembly_sha256':sha256_file(c/'assembly.json')}
    atomic_write_json(c/FILE,row,expected_sha256=None)
    o._event(c,'showcase_case_claimed',authorization_id=p['authorization_id'],policy=KIND)
    return True


def read(case):
    p=Path(case)/DECISION
    return json.loads(p.read_bytes()) if p.is_file() else None


def recipient_binding(case):
    from v6.runtime_gate import recipient_binding as native
    return native(case)


def collect(case):
    import case_state
    from agronomy.pipeline import read_for_render,signed_inputs
    from server_boundary.bundle import OutboundBundleStore,verify_clearance
    from server_boundary.store import AJobStore
    from pypdf import PdfReader
    c=Path(case)
    if not record(c):raise PilotBudgetStop('no showcase claim')
    if any((c/n).exists() for n in ['NEEDS_REVIEW','PRIVACY_REVIEW_REQUIRED','REASONING_MANUAL_REVIEW.json','RENDER_MANUAL_REVIEW.json','CASE_COMMIT_BLOCKED']):raise PilotBudgetStop('critical review unresolved')
    issues=case_state.validate_case_state(c,_quality_evidence=False)
    if any(i.severity in {'HIGH','CRITICAL'} for i in issues):raise PilotBudgetStop('case integrity')
    a,e,r,photos=read_for_render(c,allow_unmapped=True);proof=signed_inputs(c)
    mapping=AJobStore(c).load_mapping(proof['extraction']['job_id'])
    bundles=OutboundBundleStore(c);bundle=bundles.load(mapping.outbound_bundle_sha256);clearance=bundles.load_clearance(mapping.outbound_bundle_sha256);verify_clearance(bundle,clearance)
    if clearance.clearance_id!=mapping.privacy_clearance_id:raise PilotBudgetStop('privacy binding')
    binding=case_state.current_case_binding(c);pdf=PdfReader(c/binding['artifact'])
    if len(pdf.pages)!=1 or abs(float(pdf.pages[0].mediabox.width)-595.28)>2 or abs(float(pdf.pages[0].mediabox.height)-841.89)>2:raise PilotBudgetStop('one A4 required')
    material={'binding':binding,'recipient_binding':recipient_binding(c),'proof':proof,'assessment_sha256':sha256_file(c/'agronomic_assessment.json'),'execution':record(c)}
    return material


def validate_delivery_evidence(case,decision):
    if decision.get('material')!=collect(case):raise PilotBudgetStop('showcase delivery evidence changed')
    if decision.get('status')!='AUTO_APPROVED' or decision.get('reasons'):raise PilotBudgetStop('showcase not approved')


def close(case):
    import owner_test_e2e as o
    import case_state
    c=Path(case)
    with case_operation_lock(c):
        material=collect(c);p=policy()
        config=o.load_route_config(o.DEFAULT_CONFIG);b=o._transport(config).admission_status()['pilot_budget']
        scope=b.get('showcase_admission',{})
        rows=[x for x in b.get('cases',[]) if x['case_id']==c.name]
        jobs={x['job_id'] for x in material['proof'].values()}
        costs=[x for x in b.get('cost_observations',[]) if x['job_id'] in jobs]
        if (scope.get('authorization_id')!=p['authorization_id'] or c.name not in scope.get('case_ids',[])
            or len(rows)!=1 or rows[0]['reserved_micro']!=0 or not rows[0].get('cost_complete')
            or not 0<=rows[0]['spent_micro']<=12_000_000 or len(costs)!=2
            or any(x.get('cost_status')!='known' or x.get('case_id')!=c.name for x in costs)
            or b.get('unresolved_stages')!=0 or b.get('global_micro')!=300_000_000):raise PilotBudgetStop('showcase financial reconciliation required')
        decision_id=hashlib.sha256(json.dumps(material,sort_keys=True).encode()).hexdigest()
        decision={'schema':'agro.showcase-quality/v1','case_id':c.name,'decision_id':decision_id,'status':'AUTO_APPROVED','reasons':[],
            'material':material,'binding':material['binding'],'recipient_binding':material['recipient_binding'],'authorization_id':p['authorization_id'],
            'cost_micro':rows[0]['spent_micro'],'approval_origin':ACTOR}
        prior=read(c)
        if prior and prior!=decision:raise PilotBudgetStop('showcase decision immutable')
        if not prior:atomic_write_json(c/DECISION,decision,expected_sha256=None)
        case_state._write_v63_approval_and_send_locked(c,decision,showcase=True)
        o._event(c,'showcase_auto_approved',authorization_id=p['authorization_id'],decision_id=decision_id)
        return decision
