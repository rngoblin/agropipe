"""Six signed A/B pilot identities share one durable, bounded B ledger."""
from dataclasses import replace
from datetime import date, timedelta
import asyncio
import json
from pathlib import Path

import pytest

from intake_case_builder import build_intake_case, solid_jpeg
from llm_execution.stages import build_request
from server_boundary.b_routes import BoundRoute, describe_route, profile_examples
from server_boundary.first_case_budget import MODEL, case_correlation
from server_boundary.multi_case_budget import PilotLedger, RoutedPilotBudget
from server_boundary.route_contracts import Compatibility
from test_anthropic_provider import _success
from test_r06_routes import setup, RELEASE

pytestmark = pytest.mark.fast


@pytest.mark.parametrize('scoped',[False,True,'showcase'])
def test_six_signed_cases_and_two_stages_without_sdk_retry(tmp_path, monkeypatch, reasoning_keys, scoped):
    from test_multi_case_budget import pricing

    store, client, service, routes, _, providers = setup(tmp_path)
    provider = providers[1]
    provider.config = replace(provider.config, model=MODEL)
    root = Path(__file__).resolve().parents[1]
    extraction = json.loads((root / 'fixtures/extraction_kukuruza_zerno.json').read_text())
    extraction['frames'] = [f for f in extraction['frames'] if f['file'] != 'frame.jpg']
    extraction['evidence_flags']['angles_count'] = 5
    extraction['media_meta']['photo_count'] = 5
    reasoning = json.loads((root / 'fixtures/reasoning_kukuruza_zerno.json').read_text())
    count = 2 if scoped=='showcase' else 6
    responses = []
    for _ in range(count):
        for value in (extraction, reasoning):
            response = _success(value)
            response.model = MODEL
            response.usage.cache_read_input_tokens = 0
            responses.append(response)
    provider._client.messages.outcomes = responses

    generations = {s.stage.value: s.generation for s in routes[1].stages}
    route = describe_route(
        'pilot-six', 'pilot-six', provider, profile_examples(generations),
        release=RELEASE, compatibility=Compatibility(job_protocol='1.3'),
    )
    store.install(route)
    bound = BoundRoute(route, provider, True)
    store.switch(route.route_id,
                 readiness=lambda r: bound.verify(release=RELEASE, database_schema=2),
                 release=RELEASE)
    service.routes = {route.route_id: bound}
    ledger_dir = tmp_path / 'private'
    ledger_dir.mkdir(mode=0o700)
    ledger = PilotLedger.initialize(
        ledger_dir / 'pilot.sqlite3', per_case_micro=5_000_000,
        global_micro=30_000_000,
        valid_until=(date.today() + timedelta(days=1)).isoformat(),
        owner_decision_sha256='a' * 64,
    )
    evidence_path = ledger_dir / 'pricing.json'
    evidence_path.write_text(json.dumps(pricing()))
    evidence_path.chmod(0o600)
    if scoped:
        import hmac,hashlib
        from server_boundary.cost_accounting import prepare_schema,AccountingLedger
        from server_boundary.production_policy import migrate
        from server_boundary.test_authorization_budget import prepare_schema as scope_schema,authorize
        prepare_schema(ledger.path)
        migrate(ledger.path,owner_decision_sha256='a'*64,expected_spent_micro=0)
        scope_schema(ledger.path)
        commitment=hmac.new(client.signing_secret,b'agro.pilot.sender/v1:900000001',hashlib.sha256).hexdigest()
        if scoped=='showcase':
            from server_boundary.test_authorization_budget import prepare_single_case_schema
            from server_boundary.showcase_budget import enroll
            from server_boundary.privacy import sanitize_image
            from test_showcase_budget import policy
            prepare_single_case_schema(ledger.path)
            p=policy();p.update(sender_sha256=commitment,release=RELEASE,reviewed_media_sha256=['sha256:'+hashlib.sha256(sanitize_image(solid_jpeg((24,24),(10+i*30,20,30)))).hexdigest() for i in range(5)])
            enroll(ledger.path,authorization_id='showcase_signed',owner_decision_sha256='d'*64,scope=p)
            from server_boundary.first_case_budget import WORKSPACE_ID
            monkeypatch.setenv('ANTHROPIC_CUSTOM_HEADERS','anthropic-workspace-id: '+WORKSPACE_ID)
            monkeypatch.setenv('AGROPIPE_SHOWCASE_ENABLED','1')
            # This test exercises signed B admission; A policy/auto-delivery is tested separately.
            import showcase_runtime
            monkeypatch.setattr(showcase_runtime,'policy',lambda:None)
            monkeypatch.setenv('AGROPIPE_V63_RUNTIME','1')
            monkeypatch.setenv('AGROPIPE_DEPLOYMENT_FINANCIAL_HOLD','1')
            monkeypatch.setenv('AGROPIPE_DEPLOYMENT_HOLD_REASON','token_cost_bound_unverified')
        else:
            authorize(ledger.path,authorization_id='signed_test_10',owner_decision_sha256='d'*64,
                cases={f'auth_test_{i}':commitment for i in range(6)})
        monkeypatch.setenv('AGROPIPE_COST_ACCOUNTING_MODE','production-v1')
        ledger=AccountingLedger(ledger.path,production=True)
    service.pilot_budget = RoutedPilotBudget(ledger.path, evidence_path, 'a' * 64)
    monkeypatch.setenv('AGROPIPE_PILOT_SENDER_IDS', '900000001')
    correlations = set()
    extraction_jobs = set()
    reasoning_jobs = set()
    pdfs = set()
    cases = []
    for index in range(count):
        case_id = f'auth_test_{index}' if scoped is True else f'2026-10-22_{index+1:03}'
        case = build_intake_case(
            tmp_path / 'cases', case_id,
            photos=[(name, solid_jpeg((24, 24), (10+i*30 if scoped=='showcase' else 10, 20, 30))) for i,name in enumerate(
                    ('paper.jpg', 'field.jpg', 'row.jpg', 'split.jpg', 'ruler.jpg'))],
            files={'intake.md': 'max_user_id: 900000001\nкультура: кукуруза\n'},
        )
        cases.append(case)
        from state_atomicity import atomic_write_json
        from case_state import OPERATOR_METADATA_SCHEMA
        atomic_write_json(case / 'operator_metadata.json', {
            'schema': OPERATOR_METADATA_SCHEMA, 'classification': 'test',
            'classified_at': '2026-10-22T00:00:00+00:00',
            'classified_by': 'offline-pilot-operator',
        }, expected_sha256=None)
        request = build_request('extraction', case)
        clearance = client.approve_privacy_clearance(request, case, actor='offline-pilot-test')
        job = client.create_job(request, case, privacy_clearance_id=clearance.clearance_id,
                                pilot_case_id=case_id)
        assert job.correlation_id == case_correlation(case_id)
        assert job.route == route.binding('extraction')
        correlations.add(job.correlation_id)
        extraction_jobs.add(job.job_id)
        raw = service.handle(client.serialize_job(job))
        client.accept_result(raw, case)
        assert service.handle(client.serialize_job(job)) == raw
        for source, target in [('r09/score_kukuruza_zerno.json', 'score.json'),
                               ('cropcalc_kukuruza_zerno.json', 'cropcalc.json')]:
            (case / target).write_bytes((root / 'fixtures' / source).read_bytes())
        reasoning_request = build_request('reasoning', case)
        reasoning_job = client.create_job(reasoning_request, case, pilot_case_id=case_id)
        assert reasoning_job.correlation_id == job.correlation_id
        reasoning_jobs.add(reasoning_job.job_id)
        reasoning_raw = service.handle(client.serialize_job(reasoning_job))
        client.accept_result(reasoning_raw, case)
        assert service.handle(client.serialize_job(reasoning_job)) == reasoning_raw
        from build_case import build_and_publish
        from template.render import render_publication
        from case_state import load_publication
        from pypdf import PdfReader
        built = build_and_publish(case)
        render_publication(str(built), case)
        publication = load_publication(case, verify_files=True)
        reports = [row for row in publication['artifacts'] if row['role'] == 'report_pdf']
        assert len(reports) == 1
        assert not any(row['role'] in {'zakluchenie_pdf', 'list_pdf'}
                       for row in publication['artifacts'])
        report = case / reports[0]['filename']
        assert len(PdfReader(str(report)).pages) == 1
        pdfs.add(report)
        import owner_workflow_state
        from datetime import datetime, timezone
        owner_workflow_state.initialize(case, policy_version='owner-bound-test-auto/v1.0',
                                        release=RELEASE)
        for number, (event, details) in enumerate((
            ('extraction_job_created', {'job_id': job.job_id}),
            ('extraction_succeeded', {'job_id': job.job_id}),
            ('reasoning_job_created', {'job_id': reasoning_job.job_id}),
            ('reasoning_succeeded', {'job_id': reasoning_job.job_id}),
            ('publication_committed', publication),
            ('workflow_completed', {}),
        )):
            owner_workflow_state.record_event(
                case, event_id=f'pilot-{index}-{number}', event=event,
                occurred_at=datetime.now(timezone.utc).isoformat(), details=details,
            )
        service.pilot_budget = RoutedPilotBudget(ledger.path, evidence_path, 'a' * 64)

    status = PilotLedger(ledger.path).status(pricing_evidence=pricing())
    assert len(correlations) == len(extraction_jobs) == len(reasoning_jobs) == count
    assert len(pdfs) == count
    assert len(status['cases']) == count
    assert all(row['state'] == 'COMPLETE' for row in status['cases'])
    if scoped is True:
        with ledger._db() as db:
            rows=list(db.execute('SELECT job_id,authorization_id,request_checksum FROM test_authorization_jobs'))
            assert len(rows)==12 and {r['authorization_id'] for r in rows}=={'signed_test_10'}
        from server_boundary.multi_case_budget import PilotBudgetStop
        unauthorized=build_intake_case(tmp_path/'cases','auth_test_not_enrolled',
            photos=[('field.jpg',solid_jpeg((24,24),(10,20,30)))],
            files={'intake.md':'max_user_id: 900000001\nкультура: кукуруза\n'})
        req=build_request('extraction',unauthorized)
        clear=client.approve_privacy_clearance(req,unauthorized,actor='offline-pilot-test')
        denied_job=client.create_job(req,unauthorized,privacy_clearance_id=clear.clearance_id,
            pilot_case_id=unauthorized.name)
        with pytest.raises(PilotBudgetStop,match='no matching owner authorization'):
            service.handle(client.serialize_job(denied_job))
        assert service.state_store.get(denied_job.job_id) is None
        totals=ledger.status(pricing_evidence=pricing())['test_authorizations'][0]
        assert totals['spent_micro']==status['spent_micro'] and totals['reserved_micro']==0
    assert len(provider._client.messages.calls) == 2*count
    assert status['unresolved_stages'] == 0
    assert status['spent_micro'] == 2*count * (120 * 5 + 80 * 25)

    import intake
    import dashboard.config
    from dashboard.audit import AuditLog
    from dashboard.services import CaseCommandService, observe_case
    monkeypatch.setattr(intake, 'CASES_DIR', tmp_path / 'cases')
    monkeypatch.setattr(intake, 'OWNER_USER_ID', '900000001')
    monkeypatch.setattr(dashboard.config, 'OWNER_USER_ID', 900000001)
    monkeypatch.setattr(intake.backup_cases, 'run_once', lambda: None)
    intake._last_attempt.clear()

    class FakeMAX:
        def __init__(self):
            self.deliveries = []

        async def upload_file(self, path):
            assert Path(path).is_file()
            return 'upload-' + Path(path).parent.name

        async def send_file(self, user_id, token, text=''):
            self.deliveries.append((user_id, token))
            return {'message': {'body': {'mid': f'mid-{len(self.deliveries)}'}}}

    api = FakeMAX()
    asyncio.run(intake._deliver_once(api, lambda *_: None))
    assert not api.deliveries
    dashboard = CaseCommandService(
        tmp_path / 'cases', AuditLog(tmp_path / 'dashboard-audit.jsonl'),
        trusted_admin_operator='offline-pilot-operator',
        trusted_owner_max_user_id=900000001,
    )
    for case in cases:
        before = observe_case(case)
        assert not (case / 'APPROVED').exists()
        dashboard.approve_and_request_test_owner_send(
            operator='offline-pilot-operator', case_id=case.name,
            expected_state_token=before.state_token,
            expected_revision=before.revision or '',
            expected_artifact_sha256=before.artifact_sha256 or '',
        )
    asyncio.run(intake._deliver_once(api, lambda *_: None))
    assert len(api.deliveries) == count
    assert {recipient for recipient, _ in api.deliveries} == {900000001}
    asyncio.run(intake._deliver_once(api, lambda *_: None))
    assert len(api.deliveries) == count
