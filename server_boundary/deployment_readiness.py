"""Restricted installation health; never an inference authorization."""
import os

STATE = 'DEPLOYABLE_WITH_FINANCIAL_HOLD'
REASONS = frozenset({'pricing_applicability_unverified', 'token_cost_bound_unverified', 'owner_financial_hold'})


def hold_reason():
    flag = os.environ.get('AGROPIPE_DEPLOYMENT_FINANCIAL_HOLD', '0')
    if flag == '0':
        return None
    reason = os.environ.get('AGROPIPE_DEPLOYMENT_HOLD_REASON')
    return reason if flag == '1' and reason in REASONS else 'invalid_deployment_hold_configuration'


def reject_paid_dispatch():
    if hold_reason() is not None:
        from .multi_case_budget import PilotBudgetStop
        raise PilotBudgetStop('deployment_financial_hold')


def describe(*, infrastructure_ok, budget, ledger, state_store):
    """Read-only checks; unknown evidence is never deployment permission."""
    result = {'state': 'NOT_DEPLOYABLE', 'financial_hold': hold_reason(),
              'paid_dispatch_disabled': hold_reason() is not None}
    if (budget.get('single_case_admission', {}).get('ready') is True
            or budget.get('showcase_admission', {}).get('ready') is True
            or budget.get('beta_admission', {}).get('ready') is True):
        result['paid_dispatch_disabled'] = False
        return result
    if (hold_reason() not in REASONS or not infrastructure_ok
            or os.environ.get('AGROPIPE_V63_RUNTIME') != '1'
            or ledger is None or not ledger.production or not ledger.v63
            or budget.get('ready') is not False
            or budget.get('accounting_mode') != 'production-v1'
            or budget.get('policy_valid') is not True
            or budget.get('global_micro') != 300_000_000
            or any(budget.get(k) != 0 for k in ('unresolved_stages', 'unknown_cost_jobs', 'pending_cost_jobs', 'reserved_micro'))):
        return result
    try:
        from .test_authorization_budget import require_schema
        with ledger._db() as db:
            require_schema(db)
            if db.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                return result
        with state_store._connect() as db:
            if db.execute("SELECT count(*) FROM jobs WHERE state IN ('accepted','running','ambiguous')").fetchone()[0]:
                return result
            if db.execute("SELECT count(*) FROM attempts WHERE finished_at IS NULL").fetchone()[0]:
                return result
    except Exception:
        # Deployment denial only; no secrets/exception payload exposed.
        return result
    result.update(state=STATE, migration_ready=True, quiescent=True)
    return result


def verify(config, response, release):
    """Reuse every ordinary route/timeout check without changing inference READY."""
    from owner_test_e2e import _verify_route_infrastructure
    value = response.get('deployment', {})
    if (response.get('status') != STATE or value.get('state') != STATE
            or value.get('financial_hold') not in REASONS
            or value.get('paid_dispatch_disabled') is not True
            or value.get('migration_ready') is not True or value.get('quiescent') is not True
            or response.get('pilot_budget', {}).get('ready') is not False):
        raise ValueError('restricted deployment evidence rejected')
    _verify_route_infrastructure(config, response, release, expected_status=STATE)
    return value
