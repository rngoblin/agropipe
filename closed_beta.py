"""Read-only A policy binding for the existing client workflow."""
import os,json,hashlib
from pathlib import Path
from datetime import datetime
from server_boundary.beta_budget import validate
from server_boundary.multi_case_budget import PilotBudgetStop


def enabled():return os.environ.get('AGROPIPE_CLOSED_BETA_ENABLED')=='1'


def policy():
    if not enabled():return None
    path=Path(os.environ.get('AGROPIPE_BETA_POLICY',''))
    if (not path.is_absolute() or path.is_symlink() or not path.is_file()
        or path.stat().st_uid!=0 or path.stat().st_mode&0o022
        or hashlib.sha256(path.read_bytes()).hexdigest()!=os.environ.get('AGROPIPE_BETA_POLICY_SHA256')):
        raise PilotBudgetStop('beta financial policy missing or changed')
    row=json.loads(path.read_bytes())
    if set(row)!={'authorization_id','scope'}:raise PilotBudgetStop('invalid beta policy')
    validate(row['scope']);return row


def eligible(case):
    import client_access,owner_test_e2e as o
    p=policy();case=Path(case)
    if not p or not client_access.admitted(case) or not client_access.premium_enabled():raise PilotBudgetStop('beta entitlement required')
    scope=p['scope'];uid,digest=client_access.case_identity(case)
    if scope['provider']=='openai':
        import hmac
        config=o.load_route_config(o.DEFAULT_CONFIG);signing=o.load_signing_material(config.hmac_file)
        sender=hmac.new(o._client(signing).signing_secret,('agro.pilot.sender/v1:'+uid).encode(),hashlib.sha256).hexdigest()
        if sender!=scope['owner_sender_sha256']:raise PilotBudgetStop('OpenAI owner-only canary')
    assembly=json.loads((case/'assembly.json').read_bytes())
    if (case.name in scope['excluded_case_ids'] or o._release_head()!=scope['release']
        or (case/'assembly.json').stat().st_mtime_ns<=int(datetime.fromisoformat(scope['approved_at']).timestamp()*1e9)
        or assembly.get('voice',0)!=0 or not 1<=assembly.get('photos',0)<=5):
        raise PilotBudgetStop('beta input, release or historical binding rejected')
    return p


def accept_admission(case_id,status,release):
    import owner_test_e2e as o
    p=eligible(o._case_dir(case_id));b=status.get('pilot_budget',{});s=b.get('beta_admission',{})
    rows=[r for r in b.get('cases',[]) if r.get('case_id')==case_id]
    continuing=(s.get('enabled') is True and case_id in s.get('case_ids',[]) and len(rows)==1
        and rows[0].get('state')=='EXTRACTION_ACCEPTED' and rows[0].get('cost_complete') is True
        and rows[0].get('reserved_micro',0)>0
        and rows[0].get('spent_micro',0)+rows[0].get('reserved_micro',0)==p['scope']['reserve_micro']
        and b.get('unresolved_stages')==0 and b.get('unknown_cost_jobs')==0 and b.get('pending_cost_jobs')==0
        and s.get('spent_micro',0)+s.get('reserved_micro',0)<=s.get('operating_cap_micro',0))
    if (release!=p['scope']['release'] or not (s.get('ready') is True or continuing)
        or s.get('authorization_id')!=p['authorization_id']
        or any(s.get(k)!=v for k,v in p['scope'].items())
        or status.get('infrastructure_ok') is not True
        or b.get('deployment_financial_hold')!='token_cost_bound_unverified'):
        raise PilotBudgetStop('beta financial admission unavailable; materials retained')
    return True
