"""Deterministic offline quality decision. No provider, approval or send authority.

Inputs are expected from existing verified durable boundaries, not client/LLM
claims. A PASS alone must never be used as a delivery authorization.
"""
from dataclasses import dataclass
from agronomy.standard import validate, AssessmentStop

@dataclass(frozen=True)
class GateEvidence:
    case_id: str
    expected_case_id: str
    eligible_after_cutoff: bool
    excluded: bool
    privacy_pass: bool
    signed_stages_complete: bool
    photo_names: tuple[str,...]
    pdf_pages: int
    pdf_a4: bool
    pdf_binding_valid: bool
    accounting_reconciled: bool
    financial_policy_approved: bool
    delivery_state: str


def evaluate(evidence, assessment, extraction, reasoning, *, bounded_beta=False):
    reasons=[]
    def require(condition, reason):
        if condition is not True:reasons.append(reason)
    require(bool(evidence.case_id) and evidence.case_id==evidence.expected_case_id,'case_identity')
    require(evidence.eligible_after_cutoff is True and evidence.excluded is False,'historical_exclusion')
    require(evidence.privacy_pass,'privacy')
    require(evidence.signed_stages_complete,'signed_processing')
    require((1<=len(evidence.photo_names)<=5 if bounded_beta else 4<=len(evidence.photo_names)<=6) and len(set(evidence.photo_names))==len(evidence.photo_names),'photo_count')
    try:
        from agronomy.standard import validate_publication
        validate_publication(assessment,extraction,reasoning,case_id=evidence.case_id,allow_unmapped=bounded_beta)
        names=[f['file'] for f in extraction['frames']]
        require(set(names)==set(evidence.photo_names) and len(names)==len(evidence.photo_names),'all_photos_analyzed')
        require(bool(assessment['actions']) and all(a.get('decision_change') for a in assessment['actions']),'decision_conditions')
        require(all(c.get('observation_ids') and c.get('interpretation') and c.get('limitations') and c.get('action') for c in assessment['chains']),'evidence_chain')
    except (ValueError,KeyError,TypeError,AssessmentStop):reasons.append('assessment_invalid_or_unsafe')
    require(type(evidence.pdf_pages) is int and evidence.pdf_pages==1 and evidence.pdf_a4 is True and evidence.pdf_binding_valid is True,'pdf')
    require(evidence.accounting_reconciled is True and evidence.financial_policy_approved is True,'financial_review')
    require(evidence.delivery_state=='NOT_REQUESTED','delivery_idempotency')
    return {'schema':'agro.v63-quality-gate/v1','case_id':evidence.case_id,
            'decision':'MANUAL_REVIEW' if reasons else 'QUALITY_PASS',
            'reasons':sorted(set(reasons)), 'delivery_authorized':False}
