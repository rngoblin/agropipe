"""Separately approved liability bound. Missing authority always closes V6.3."""
import hashlib,json,os
from pathlib import Path
from datetime import datetime,timezone
from .financial_plan import Assumptions

class FinancialHold(ValueError):pass

def authorized_bound():
    path=os.environ.get('AGROPIPE_V63_FINANCIAL_BOUND')
    pin=os.environ.get('AGROPIPE_V63_FINANCIAL_BOUND_SHA256')
    if not path or not pin:raise FinancialHold('missing_approved_liability_bound_and_verified_reconciliation_rates')
    try:
        p=Path(path)
        if not p.is_absolute() or p.is_symlink() or p.stat().st_mode&0o077:raise ValueError()
        raw=p.read_bytes()
        if hashlib.sha256(raw).hexdigest()!=pin:raise ValueError()
        v=json.loads(raw)
        from server_boundary.first_case_budget import MODEL,WORKSPACE_ID,INPUT_MICRO,OUTPUT_MICRO
        if (v['schema']!='agro.v63-financial-bound/v1' or v['provider']!='anthropic'
            or v['model']!=MODEL or v['workspace']!=WORKSPACE_ID
            or v['ceiling_micro']!=300_000_000 or v['case_reservation_micro']!=5_000_000
            or v['liability_bound_approved'] is not True or not v['approved_by']
            or v['reconciled_rates_verified'] is not True
            or v['actual_input_micro']!=INPUT_MICRO or v['actual_output_micro']!=OUTPUT_MICRO):raise ValueError()
        now=datetime.now(timezone.utc)
        if not datetime.fromisoformat(v['approved_at'])<=now<datetime.fromisoformat(v['valid_until']):raise ValueError()
        for key,floor in [('upper_input_micro',INPUT_MICRO),('upper_output_micro',OUTPUT_MICRO)]:
            if type(v[key]) is not int or v[key]<floor:raise ValueError()
        document=Path(v['verified_tariff_document'])
        if not document.is_absolute() or document.is_symlink() or hashlib.sha256(document.read_bytes()).hexdigest()!=v['verified_tariff_sha256']:raise ValueError()
        return Assumptions(v['upper_input_micro'],v['upper_output_micro'],pin,True)
    except (OSError,ValueError,KeyError,TypeError):raise FinancialHold('invalid_or_expired_liability_bound') from None

def status():
    try:
        bound=authorized_bound()
        return {'ready':True,'approval_reference':bound.approval_reference,'planned_case_micro':5_000_000}
    except FinancialHold as exc:return {'ready':False,'reason':str(exc),'planned_case_micro':5_000_000}
