"""Pilot admission selects one authorized assembled case at a time."""
import asyncio
from dataclasses import replace
from datetime import date, timedelta
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import owner_workflow
import owner_workflow_state
from test_owner_workflow import _policy, _assembled, OWNER, RELEASE

pytestmark = pytest.mark.fast


def test_six_owner_cases_sequential_failed_case_does_not_block_next(tmp_path, monkeypatch):
    policy = _policy(tmp_path)
    policy.state_dir.mkdir()
    monkeypatch.setenv('AGROPIPE_STATE_DIR', str(policy.state_dir))
    monkeypatch.setenv('AGROPIPE_PILOT_ENABLED', '1')
    monkeypatch.delenv('AGROPIPE_R10_CASE_ID', raising=False)
    cases = [_assembled(policy.cases_root, f'2026-10-22_{n:03}')
             for n in range(1, 7)]
    _assembled(policy.cases_root, 'foreign_case', owner=OWNER + 1)
    _assembled(policy.cases_root, '2026-10-16_tuymazy_wheat_001')
    activation = {'cutoff_mtime_ns': 0}
    assert owner_workflow.eligible_cases(
        policy, activation, owner_user_id=OWNER) == cases

    called = []
    def fake_process(case_dir, *, policy, release):
        called.append(case_dir.name)
        owner_workflow_state.initialize(
            case_dir, policy_version=policy.version, release=release,
        )
        if case_dir == cases[0]:
            raise RuntimeError('synthetic terminal case failure')
        owner_workflow_state.record_event(
            case_dir, event_id='synthetic-complete', event='workflow_completed',
            occurred_at='2026-10-22T00:00:00+00:00', details={},
        )
        owner_workflow_state.set_notification(case_dir, {'state': 'SENT'})

    class FakeMAX:
        async def send_text(self, *_args, **_kwargs):
            return {'message_id': 'synthetic-note'}

    monkeypatch.setattr(owner_workflow, 'process_case', fake_process)
    async def quiet(*_args, **_kwargs):
        return {'state': 'SENT'}
    monkeypatch.setattr(owner_workflow, 'send_ready_notification', quiet)
    monkeypatch.setattr(owner_workflow, 'send_failure_notification', quiet)
    for _ in cases:
        assert asyncio.run(owner_workflow.run_owner_workflow_once(
            FakeMAX(), policy=policy, activation=activation,
            owner_user_id=OWNER, release=RELEASE,
        ))
    assert called == [case.name for case in cases]
    assert owner_workflow_state.load(cases[0])['status'] == 'BLOCKED'


def test_six_cases_through_existing_owner_workflow_and_signed_fake_b(tmp_path, monkeypatch, reasoning_keys):
    """No direct stage commands, paid network calls or delivery before approval."""
    import case_state
    import dashboard.config
    import intake
    import owner_test_e2e
    from dashboard.audit import AuditLog
    from dashboard.services import CaseCommandService, observe_case
    from intake_case_builder import build_intake_case, solid_jpeg
    from llm_execution.anthropic_provider import AnthropicProvider
    from llm_execution.stages import build_request
    from server_boundary.b_routes import BoundRoute, describe_route, profile_examples
    from server_boundary.durable_store import SQLiteBJobStore
    from server_boundary.first_case_budget import MODEL, case_correlation
    from server_boundary.limits import BoundaryLimits
    from server_boundary.multi_case_budget import PilotLedger, RoutedPilotBudget
    from server_boundary.route_contracts import Compatibility
    from server_boundary.routes import RouteStore
    from server_boundary.server_b import ServerBService
    from server_boundary.transport import SerializedInProcessTransport
    from test_anthropic_provider import _FakeClient, _config, _success
    from test_multi_case_budget import pricing
    from test_owner_test_e2e import _configuration, _trust, OPERATOR

    cases_root = tmp_path / 'cases'
    config, hmac_file = _configuration(tmp_path)
    _trust(monkeypatch, cases_root)
    monkeypatch.setattr(owner_workflow, 'load_auth_settings',
                        lambda: SimpleNamespace(configured=True, username=OPERATOR))
    monkeypatch.setenv('AGROPIPE_PILOT_ENABLED', '1')
    monkeypatch.delenv('AGROPIPE_R10_CASE_ID', raising=False)
    monkeypatch.setenv('AGROPIPE_PILOT_SENDER_IDS', str(OWNER))
    state_dir = tmp_path / 'state'
    state_dir.mkdir()
    monkeypatch.setenv('AGROPIPE_STATE_DIR', str(state_dir))
    monkeypatch.setattr(dashboard.config, 'OWNER_USER_ID', OWNER)
    monkeypatch.setattr(intake, 'CASES_DIR', cases_root)
    monkeypatch.setattr(intake, 'OWNER_USER_ID', str(OWNER))
    monkeypatch.setattr(intake.backup_cases, 'run_once', lambda: None)
    intake._last_attempt.clear()
    policy = owner_workflow.OwnerWorkflowPolicy(
        enabled=True, version='owner-bound-test-auto/v1.0',
        route_config=config, poll_seconds=0.01,
        cases_root=cases_root, state_dir=state_dir,
    )
    activation = owner_workflow.ensure_activation(policy, release=RELEASE)

    root = Path(__file__).resolve().parents[1]
    extraction = json.loads((root / 'fixtures/extraction_kukuruza_zerno.json').read_text())
    extraction['frames'] = [f for f in extraction['frames'] if f['file'] != 'frame.jpg']
    extraction['evidence_flags']['angles_count'] = 5
    extraction['media_meta']['photo_count'] = 5
    reasoning = json.loads((root / 'fixtures/reasoning_kukuruza_zerno.json').read_text())
    outcomes = []
    for _ in range(6):
        for value in (extraction, reasoning):
            response = _success(value)
            response.model = MODEL
            response.usage.cache_read_input_tokens = 0
            outcomes.append(response)
    sdk = _FakeClient(*outcomes)
    provider = AnthropicProvider(replace(_config(), model=MODEL), client=sdk)
    from llm_execution.contracts import GenerationRequirements
    generations = {
        'extraction': GenerationRequirements(temperature=None, max_output_tokens=16000,
                                             timeout_seconds=120),
        'reasoning': GenerationRequirements(temperature=None, max_output_tokens=48000,
                                            timeout_seconds=600),
    }
    route = describe_route(
        'pilot-six', 'pilot-six', provider, profile_examples(generations),
        release=RELEASE, compatibility=Compatibility(job_protocol='1.3'),
    )
    route_store = RouteStore(tmp_path / 'config/routes.sqlite')
    route_store.install(route)
    bound = BoundRoute(route, provider, True)
    route_store.switch(route.route_id,
                       readiness=lambda r: bound.verify(release=RELEASE, database_schema=2),
                       release=RELEASE)
    signing = owner_test_e2e.load_signing_material(hmac_file)
    b_key_id, b_secret = next(iter(signing.b_keys.items()))
    private = tmp_path / 'private'
    private.mkdir(mode=0o700)
    ledger = PilotLedger.initialize(
        private / 'pilot.sqlite3', per_case_micro=5_000_000,
        global_micro=30_000_000,
        valid_until=(date.today() + timedelta(days=1)).isoformat(),
        owner_decision_sha256='a' * 64,
    )
    evidence = private / 'pricing.json'
    evidence.write_text(json.dumps(pricing()))
    evidence.chmod(0o600)
    service = ServerBService(
        a_verification_keys={signing.key_id: signing.secret},
        signing_key_id=b_key_id, signing_secret=b_secret,
        temporary_root=tmp_path / 'server-b',
        provider=provider, state_store=SQLiteBJobStore(tmp_path / 'b-jobs.sqlite3'),
        routes={route.route_id: bound}, release=RELEASE,
        pilot_budget=RoutedPilotBudget(ledger.path, evidence, 'a' * 64),
        limits=BoundaryLimits(max_provider_timeout_seconds=600,
                              execution_timeout_seconds=615,
                              max_concurrent_jobs=1, max_pending_jobs=0),
    )
    delegate = SerializedInProcessTransport(service)

    class FakeTransport:
        def send(self, serialized):
            return delegate.send(serialized)
        def reconcile(self, serialized):
            return delegate.reconcile(serialized)
        def cancel(self, serialized):
            return delegate.cancel(serialized)
        def health_status(self, endpoint):
            assert endpoint == 'ready'
            return {'status': 'ready', 'release': RELEASE,
                    'routes': {route.route_id: route.readiness()},
                    'provider_timeout_seconds': 600.0,
                    'execution_timeout_seconds': 615.0,
                    'pilot_budget': service.pilot_budget.readiness()}

    monkeypatch.setattr(owner_test_e2e, '_transport', lambda _: FakeTransport())
    cases = []
    for n in range(6):
        case = build_intake_case(
            cases_root, f'2026-10-22_{n+1:03}', user_id=str(OWNER),
            photos=[(name, solid_jpeg((32, 32), (20, 80, 40))) for name in
                    ('paper.jpg', 'field.jpg', 'row.jpg', 'split.jpg', 'ruler.jpg')],
            files={'intake.md': f'max_user_id: {OWNER}\nкультура: кукуруза\n'
                                'дата съёмки: 2026-10-22\nхозяйство: синтетический тест\n'},
        )
        cases.append(case)

    class FakeMAX:
        def __init__(self):
            self.deliveries = []
        async def send_text(self, user_id, text, buttons=None):
            return {'message_id': 'notice-' + str(user_id)}
        async def upload_file(self, path):
            return 'upload-' + Path(path).parent.name
        async def send_file(self, user_id, token, text=''):
            self.deliveries.append((user_id, token))
            return {'message': {'body': {'mid': f'mid-{len(self.deliveries)}'}}}

    api = FakeMAX()
    for _ in range(6):
        assert asyncio.run(owner_workflow.run_owner_workflow_once(
            api, policy=policy, activation=activation,
            owner_user_id=OWNER, release=RELEASE,
        ))
    assert provider.calls == 12, [owner_workflow_state.load(case) for case in cases]
    assert len({case_correlation(case.name) for case in cases}) == 6
    for case in cases:
        assert owner_workflow_state.load(case)['status'] == 'APPROVAL_REQUIRED'
        publication = case_state.load_publication(case, verify_files=True)
        assert publication is not None
        assert len([r for r in publication['artifacts'] if r['role'] == 'report_pdf']) == 1
        assert not (case / 'APPROVED').exists()
    asyncio.run(intake._deliver_once(api, lambda *_: None))
    assert api.deliveries == []
    commands = CaseCommandService(
        cases_root, AuditLog(tmp_path / 'dashboard-audit.jsonl'),
        trusted_admin_operator=OPERATOR, trusted_owner_max_user_id=OWNER,
    )
    for case in cases:
        before = observe_case(case)
        commands.approve_and_request_test_owner_send(
            operator=OPERATOR, case_id=case.name,
            expected_state_token=before.state_token,
            expected_revision=before.revision or '',
            expected_artifact_sha256=before.artifact_sha256 or '',
        )
    asyncio.run(intake._deliver_once(api, lambda *_: None))
    assert len(api.deliveries) == 6
    asyncio.run(intake._deliver_once(api, lambda *_: None))
    assert len(api.deliveries) == 6
    assert PilotLedger(ledger.path).status(pricing_evidence=pricing())['spent_micro'] > 0

    # Timing observes existing work; it cannot create a provider or delivery action.
    from pipeline_timing import report
    timings = []
    for case in cases:
        timing = report(case)
        timing['synthetic'] = True
        timings.append(timing)
        assert timing['provider_jobs'] == 2 and timing['provider_attempts_observed'] == 2
        assert timing['time_to_pdf_ready_seconds'] is not None
        assert timing['time_to_approval_required_seconds'] >= timing['time_to_pdf_ready_seconds']
        for stage in ('max_intake', 'assembly', 'privacy', 'assessment', 'pdf_render', 'publication', 'approval', 'max_delivery'):
            assert any(row['stage'] == stage and row['status'] == 'SUCCEEDED'
                       and row['duration_seconds'] is not None for row in timing['stages']), stage

    import os
    if output := os.environ.get('AGROPIPE_OFFLINE_TIMING_OUTPUT'):
        Path(output).write_text(json.dumps({'synthetic': True, 'real_provider_calls': 0, 'cases': timings}, indent=2))
