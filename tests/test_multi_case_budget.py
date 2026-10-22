"""Six-case pilot admission without external API calls or historical ledger access."""
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
import sqlite3

import pytest

from server_boundary.first_case_budget import (
    MODEL, MODEL_MAX_INPUT, OUTPUTS, EFFORTS, INPUT_MICRO, OUTPUT_MICRO,
    PRICE_ID, CALCULATION_ID, WORKSPACE_ID, PRICING_SOURCE, CaseBudget, BudgetStop,
)
from server_boundary.multi_case_budget import PilotLedger, PilotBudgetStop, PilotSDKGate

pytestmark = pytest.mark.fast


def pricing():
    return {
        'model_id': MODEL, 'max_input_tokens': MODEL_MAX_INPUT,
        'max_output_tokens': 128_000, 'input_usd_per_mtok': INPUT_MICRO,
        'output_usd_per_mtok': OUTPUT_MICRO, 'price_id': PRICE_ID,
        'calculation_id': CALCULATION_ID, 'workspace_id': WORKSPACE_ID,
        'models_api_verified': True, 'pricing_source': PRICING_SOURCE,
        'verified_at_utc': datetime.now(timezone.utc).isoformat(),
    }


def payload(stage):
    content = [{'type': 'text', 'text': 'synthetic cleared evidence'}]
    if stage == 'extraction':
        content.append({'type': 'image', 'source': {
            'type': 'base64', 'media_type': 'image/jpeg', 'data': 'dGVzdA==',
        }})
    return {'model': MODEL, 'system': 'offline reviewed prompt',
            'messages': [{'role': 'user', 'content': content}],
            'max_tokens': OUTPUTS[stage], 'thinking': {'type': 'adaptive'},
            'output_config': {'effort': EFFORTS[stage]}}


class FakeSDK:
    def __init__(self):
        self.messages = self
        self.calls = 0

    def with_options(self, **options):
        assert options['max_retries'] == 0
        return self

    def create(self, **payload):
        self.calls += 1
        return SimpleNamespace(usage=SimpleNamespace(
            input_tokens=1000, output_tokens=100,
            cache_read_input_tokens=0, cache_creation_input_tokens=0,
        ))


def test_six_independent_cases_with_restart_and_failed_case_isolation(tmp_path):
    ledger = PilotLedger.initialize(
        tmp_path / 'pilot.sqlite3', per_case_micro=5_000_000,
        global_micro=30_000_000,
        valid_until=(date.today() + timedelta(days=1)).isoformat(),
        owner_decision_sha256='a' * 64,
    )
    sdk = FakeSDK()
    for n in range(6):
        case_id = f'2026-10-22_{n+1:03}'
        for stage in ('extraction', 'reasoning'):
            if n == 2 and stage == 'reasoning':
                break  # terminal failed extraction must not block case four
            job_id = f'job_{n+1:02}_{stage}'
            request = payload(stage)
            reservation = ledger.reserve(
                case_id=case_id, identity_sha256='b' * 64, stage=stage,
                job_id=job_id, payload=request, pricing_evidence=pricing(),
            )
            response = PilotSDKGate(sdk, ledger, reservation, stage).create(**request)
            ledger.settle_response(job_id=job_id, response=response,
                                   accepted=not (n == 2 and stage == 'extraction'))
            with pytest.raises(PilotBudgetStop):
                PilotSDKGate(sdk, ledger, reservation, stage).create(**request)
        ledger = PilotLedger(ledger.path)  # restart between cases
    status = ledger.status(pricing_evidence=pricing())
    assert len(status['cases']) == 6
    assert len({row['case_id'] for row in status['cases']}) == 6
    assert [row['state'] for row in status['cases']].count('COMPLETE') == 5
    assert [row['state'] for row in status['cases']].count('STOPPED') == 1
    assert status['spent_micro'] == sdk.calls * 7500
    assert sdk.calls == 11  # six extraction, five reasoning, no duplicate calls
    assert status['unresolved_stages'] == 0


def test_expired_historical_ledger_is_visible_but_cannot_admit_dispatch(tmp_path):
    historical = CaseBudget.initialize(
        tmp_path / 'historical.sqlite3', '2026-10-16_tuymazy_wheat_001',
        valid_until=date.today().isoformat(),
    )
    with sqlite3.connect(historical.path) as db:
        db.execute('UPDATE allowance SET valid_until=? WHERE id=1',
                   ((date.today() - timedelta(days=1)).isoformat(),))
    with pytest.raises(BudgetStop, match='expired'):
        CaseBudget(historical.path)
    visible = CaseBudget(historical.path, allow_expired_readonly=True)
    assert visible.readiness()['ready'] is False
    with pytest.raises(BudgetStop, match='expired'):
        visible.claim(SimpleNamespace(
            stage=SimpleNamespace(value='extraction'),
            correlation_id=visible.correlation, job_id='job_' + 'a' * 32,
            attempt_number=1,
        ), payload('extraction'))
