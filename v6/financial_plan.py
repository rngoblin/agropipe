"""Offline conservative planning only; no ledger writes or tariff verification."""
from dataclasses import dataclass

@dataclass(frozen=True)
class Assumptions:
    input_micro_per_token: int
    output_micro_per_token: int
    approval_reference: str | None = None
    approved: bool = False


def plan_case(assumptions, *, stages, spent_micro, reserved_micro):
    if assumptions.approved is not True or not assumptions.approval_reference:
        raise ValueError('explicit financial assumptions approval required')
    values=[spent_micro,reserved_micro,assumptions.input_micro_per_token,assumptions.output_micro_per_token]
    if any(type(v) is not int or v<0 for v in values) or min(values[2:])==0:
        raise ValueError('unknown/invalid financial values')
    if set(stages)!={'extraction','reasoning'}:raise ValueError('both stage bounds required')
    estimated=0
    for inputs,outputs in stages.values():
        if any(type(v) is not int or v<0 for v in (inputs,outputs)):raise ValueError('invalid token bound')
        estimated+=inputs*assumptions.input_micro_per_token+outputs*assumptions.output_micro_per_token
    if estimated>5_000_000:raise ValueError('planned case cost exceeds $5')
    if spent_micro+reserved_micro+estimated>300_000_000:raise ValueError('cumulative budget exhausted')
    return {'estimated_cost_micro':estimated,'planned_reservation_micro':estimated,
            'reserved_cost_micro':0,'provider_reported_usage':None,'reconciled_actual_cost_micro':None,
            'tariff_status':'approved_assumption_not_verified_tariff','approval_reference':assumptions.approval_reference,
            'dispatch_authorized':False}
