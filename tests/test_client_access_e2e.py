import asyncio, json
import pytest
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
import owner_workflow, owner_workflow_state
from test_owner_workflow import OWNER, RELEASE
@pytest.mark.parametrize('scenario',['success','assembly_crash','assembly_crash_full_quota','provider_reply_lost','delivery_unknown','financial_hold'])
def test_client_full_signed_mock_e2e(tmp_path, monkeypatch, reasoning_keys, scenario, beta=False):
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
    import client_access, bot, webhook_ingress
    from test_webhook_ingress import _client, _post, _message, _callback
    from test_client_access import issue
    monkeypatch.setenv('AGROPIPE_CLIENT_ACCESS_ENABLED','1')
    monkeypatch.setenv('AGROPIPE_CASES_DIR',str(cases_root))
    ingress=webhook_ingress.IngressStore(state_dir/'ingress.sqlite3');ingress.initialize()
    monkeypatch.setenv('AGROPIPE_INGRESS_DB',str(ingress.path))
    monkeypatch.setattr(dashboard.config,'INGRESS_DB_PATH',ingress.path)
    monkeypatch.setattr(bot,'LOG',tmp_path/'webhook.log')
    access=client_access.AccessStore(ingress.path);access.migrate()
    uid=123
    invitation=access.issue(actor=OPERATOR,action_id='synthetic_e2e',target_id=str(uid),quota=2,
        activate_before=int(access.now())+7*86400,expires=int(access.now())+30*86400)
    http=_client(ingress)


    root = Path(__file__).resolve().parents[1]
    from test_assessment_v3 import fixture
    crops = ['sunflower']
    outcomes = []
    for crop in crops:
        extraction, reasoning = fixture(crop)
        extraction['frames'] = [{**extraction['frames'][0], 'file':f'media_{i:03}.jpg'} for i in range(1,5)]
        extraction['field_context']['treatments'] = []
        extraction['counts'] = []
        extraction['evidence_flags']['counts_provided'] = False
        reasoning['harvest_readiness'] = reasoning['yield_potential'] = None
        reasoning['nutrition'] = []; reasoning['agronomy'] = []; reasoning['plant_health'] = []
        reasoning['not_damage'] = {'found': True, 'text': 'obs_01: зелёная листовая пластинка.'}
        reasoning['observed'] = {'left':['obs_01: зелёная листовая пластинка'], 'right':['Осмотр ограничен кадром.']}
        reasoning['crop'] = [{'param':'Культура', 'value':extraction['identification']['crop']['value'], 'basis':'Синтетический снимок', 'src':'extraction'}]
        reasoning['crop'].append({'param':'Видимый признак','value':'Зелёная листовая пластинка','basis':'Фото синтетического растения','src':'obs_01'})
        reasoning['verdict'] = {'diagnosis':'Видимые зелёные листья', 'risk':'Нужен осмотр поля', 'action':'Осмотр', 'window':'Следующее обследование'}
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

    transport_calls=[]
    class FakeTransport:
        def send(self, serialized):
            transport_calls.append('send')
            result=delegate.send(serialized)
            if scenario=='provider_reply_lost' and len(transport_calls)==1:
                raise RuntimeError('synthetic response lost after B commit')
            return result
        def reconcile(self, serialized):
            return service.reconcile(serialized)
        def cancel(self, serialized):
            return service.cancel(serialized)
        def health_status(self, endpoint):
            assert endpoint == 'ready'
            if scenario=='financial_hold':
                return {'status':'not_ready','deployment':{'financial_hold':'token_cost_bound_unverified'}}
            return {'status': 'ready', 'release': RELEASE,
                    'routes': {route.route_id: route.readiness()},
                    'provider_timeout_seconds': 600.0,
                    'execution_timeout_seconds': 615.0,
                    'pilot_budget': service.pilot_budget.readiness()}

    monkeypatch.setattr(owner_test_e2e, '_transport', lambda _: FakeTransport())

    import io, hashlib, math
    from PIL import Image, ImageDraw
    class FakeMAX:
        def __init__(self):self.deliveries=[];self.texts=[]
        async def send_text(self,user_id,text,buttons=None):
            self.texts.append(text);return {'message_id':'notice-'+str(len(self.texts))}
        async def answer_callback(self,*args):return {'ok':True}
        async def download(self,url,max_bytes=None):
            n=int(url.rsplit('/',1)[1]);img=Image.new('RGB',(400,300),(215+n*6,230,220))
            d=ImageDraw.Draw(img);x,y=150+n*20,100+n*8
            d.line((x,y,x-20,300),fill=(30,100,40),width=10)
            d.ellipse((x-80,y+70,x-10,y+100),fill=(40,130,30))
            for a in range(12):
                px=x+45*math.cos(a*math.pi/6);py=y+45*math.sin(a*math.pi/6)
                d.ellipse((px-20,py-20,px+20,py+20),fill=(235,190+n*7,20))
            d.ellipse((x-30,y-30,x+30,y+30),fill=(80+n*10,55,20))
            b=io.BytesIO();img.save(b,'JPEG');return b.getvalue(),'image/jpeg'
        async def upload_file(self,path):return 'synthetic-upload'
        async def send_file(self,user_id,token,text=''):
            assert user_id==uid
            self.deliveries.append((user_id,token))
            if scenario=='delivery_unknown':
                import httpx
                raise httpx.ReadTimeout('synthetic delivery response lost')
            return {'message':{'body':{'mid':'client-mock-delivery'}}}
    api=FakeMAX()
    def submit(body,duplicate=False):
        for _ in range(3 if duplicate else 1):assert _post(http,body).status_code==200
        while asyncio.run(bot.process_one_ingress_event(ingress,api)):pass
    if beta:
        monkeypatch.setenv('AGROSCAN_ACCESS_MODE', 'open_beta')
        submit(_message('open-start', user_id=uid, text='/start'), True)
        assert 'открытая бета' in api.texts[-1]
    else:
        submit(_message('unauthorized',user_id=uid,text='hello'))
        assert '/activate' in api.texts[-1]
        submit(_message('activation',user_id=uid,text='/activate '+invitation['code']),True)
    assert access.can_start(uid)
    def material(n):
        new=_callback('new-'+str(n));new['callback'].update(payload=bot.NEW_CASE_PAYLOAD,user={'user_id':uid})
        submit(new)
        submit(_message('materials-'+str(n),user_id=uid,text=(
            'культура: подсолнечник; регион: Курганская область; хозяйство: синтетический тест; '
            'дата съёмки: 13.11.2026; фаза: цветение; обработки сезона: не проводились; описание: зелёные листья'),
            attachments=[{'type':'image','payload':{'url':f'https://invalid/{i}'}} for i in range(4)]),True)
        body=_callback('submit-'+str(n));body['callback'].update(payload=bot.SUBMIT_PAYLOAD,user={'user_id':uid})
        submit(body,True)
    if scenario in {'assembly_crash','assembly_crash_full_quota'}:
        original_assemble=intake.assemble_case
        crashed=[]
        async def crash_after_reservation(*args,**kwargs):
            def fault(stage,path):
                if stage=='after_mapping' and not crashed:
                    crashed.append(stage)
                    raise RuntimeError('synthetic crash after durable reservation')
            return await original_assemble(*args,**kwargs,fault_hook=fault)
        if scenario=='assembly_crash':monkeypatch.setattr(intake,'assemble_case',crash_after_reservation)
    material(1)
    if scenario=='assembly_crash':
        assert crashed==['after_mapping']
        assert len(access.overview()['admissions'])==1
        monkeypatch.setattr(intake,'assemble_case',original_assemble)
        retry=_callback('restart-submit');retry['callback'].update(payload=bot.SUBMIT_PAYLOAD,user={'user_id':uid})
        submit(retry,True)
    cases=list(cases_root.glob('*/assembly.json'))
    assert len(cases)==1,api.texts
    case=cases[0].parent
    assert len(access.overview()['admissions'])==1
    assert access.overview()['entitlements'][0]['reserved']==1
    photos=list((case/'photos').glob('*.jpg'))
    assert len(photos)==4
    assert len({hashlib.sha256(Image.open(p).tobytes()).hexdigest() for p in photos})==4
    # Client is not on legacy owner allowlist; admission is the only new permission.
    assert str(uid) not in __import__('os').environ['AGROPIPE_PILOT_SENDER_IDS']
    def tick():
        return asyncio.run(owner_workflow.run_owner_workflow_once(api,policy=policy,
            activation=activation,owner_user_id=OWNER,release=RELEASE))
    assert tick()
    assert provider.calls==0
    assert owner_workflow_state.load(case)['blocker']['category']=='ClientPrivacyRequired'
    # Existing human privacy clearance, bound to exact extraction bundle.
    config_obj=owner_test_e2e.load_route_config(config)
    request=owner_test_e2e._request(config_obj,owner_test_e2e.StageName.EXTRACTION,case)
    preview=owner_test_e2e._client(signing).prepare_privacy_preview(request,case)
    from dashboard.privacy import PrivacyBundleService
    privacy = PrivacyBundleService(cases_root, AuditLog(tmp_path/'privacy-audit.jsonl'))
    bundle_id = preview['bundle_sha256'].split(':')[1]
    view = privacy.inspect(case.name,bundle_id)
    privacy.approve(operator=OPERATOR, case_id=case.name, bundle_id=bundle_id,
        expected_bundle_sha256=view.bundle_sha256, expected_policy_version=view.policy_version,
        expected_state_token=view.state_token)
    assert tick()
    if scenario=='financial_hold':
        assert provider.calls==0 and not transport_calls
        assert access.overview()['admissions'][0]['state']=='RESERVED'
        assert owner_workflow_state.load(case)['status']=='BLOCKED'
        return
    if scenario=='provider_reply_lost':
        assert provider.calls==1 and len(transport_calls)==1
        assert access.overview()['admissions'][0]['state']=='EXECUTING'
        assert not tick()  # ambiguous work is never automatically resent
        with pytest.raises(client_access.AccessDenied):access.release(case.name,actor=OPERATOR)
        # Explicit existing operator resume verifies signed B receipt, without re-dispatch.
        owner_test_e2e.run(case.name,OPERATOR,config)
        assert len(transport_calls)==2
    assert provider.calls==2,owner_workflow_state.load(case)
    assert owner_workflow_state.load(case)['status']=='APPROVAL_REQUIRED'
    publication=case_state.load_publication(case,verify_files=True)
    assert publication
    with pytest.raises(owner_test_e2e.OwnerTestE2EError):
        owner_test_e2e._assert_real_owner_case(case,OPERATOR)
    with pytest.raises(owner_test_e2e.OwnerTestE2EError):
        owner_test_e2e._assert_trusted_case(case,'client')
    from server_boundary.errors import PrivacyError
    with pytest.raises(PrivacyError):
        owner_test_e2e._client(signing).approve_owner_test_automated_clearance(request,case,actor=OPERATOR)
    assert not (case/'APPROVED').exists()
    from v6.runtime_gate import close
    with pytest.raises(ValueError,match='manual owner'):
        close(case,cutoff_ns=0,excluded=(),financial_check=lambda *_:True)
    with monkeypatch.context() as disabled:
        disabled.setenv('AGROPIPE_CLIENT_ACCESS_ENABLED','0')
        with pytest.raises(ValueError,match='manual owner'):
            close(case,cutoff_ns=0,excluded=(),financial_check=lambda *_:True)
    asyncio.run(intake._deliver_once(api,lambda *_:None));assert not api.deliveries
    from pypdf import PdfReader
    pdf=case/next(a['filename'] for a in publication['artifacts'] if a['role']=='report_pdf');reader=PdfReader(pdf)
    assert len(reader.pages)==1
    assert len(reader.pages[0].images)==4
    assert len({hashlib.sha256(Image.open(io.BytesIO(image.data)).tobytes()).hexdigest() for image in reader.pages[0].images})==4
    text=reader.pages[0].extract_text()
    for forbidden in ('obs_01','max_user_id','case_revision','input_manifest','authorization_id','sha256:'):
        assert forbidden not in text
    # No fallback to legacy PDF for a client, even via direct rendering.
    import agronomy.pipeline, template.render
    with monkeypatch.context() as scoped:
        scoped.setattr(agronomy.pipeline,'read_for_render',lambda _,**kwargs:None)
        with pytest.raises(template.render.ReportDataError,match='verified V3'):
            template.render.render_report(str(case/'case.json'),str(tmp_path/'forbidden.pdf'))
    assert not (tmp_path/'forbidden.pdf').exists()
    commands=CaseCommandService(cases_root,AuditLog(tmp_path/'dashboard-audit.jsonl'),
        trusted_admin_operator=OPERATOR,trusted_owner_max_user_id=OWNER)
    def args():
        before=observe_case(case)
        return dict(operator=OPERATOR,case_id=case.name,expected_state_token=before.state_token,
            expected_revision=before.revision or '',expected_artifact_sha256=before.artifact_sha256 or '')
    commands.approve(**args());commands.request_send(**args())
    asyncio.run(intake._deliver_once(api,lambda *_:None))
    assert len(api.deliveries)==1
    if scenario=='delivery_unknown':
        assert (case/'STUCK').is_file() and not (case/'SENT').exists()
        asyncio.run(intake._deliver_once(api,lambda *_:None))
        assert len(api.deliveries)==1
        assert access.overview()['entitlements'][0]['reserved']==1
        assert access.overview()['entitlements'][0]['used']==0
        with pytest.raises(client_access.AccessDenied):access.release(case.name,actor=OPERATOR)
        return
    # Restart between durable SENT and quota settlement; next scan repairs exactly once.
    asyncio.run(intake._deliver_once(api,lambda *_:None))
    assert len(api.deliveries)==1 and access.overview()['entitlements'][0]['used']==1
    if scenario=='assembly_crash_full_quota':monkeypatch.setattr(intake,'assemble_case',crash_after_reservation)
    material(2)
    if scenario=='assembly_crash_full_quota':
        assert crashed==['after_mapping'] and not access.can_start(uid)
        monkeypatch.setattr(intake,'assemble_case',original_assemble)
        retry=_callback('restart-full-quota');retry['callback'].update(payload=bot.SUBMIT_PAYLOAD,user={'user_id':uid})
        submit(retry,True)
        assert not intake.draft_dir(uid).exists()
    assert len(list(cases_root.glob('*/assembly.json')))==2
    assert access.overview()['entitlements'][0]['reserved']==1
    material(3)
    if beta:
        assert len(list(cases_root.glob('*/assembly.json'))) == 3
        assert len(access.overview()['admissions']) == 3
        assert access.can_start(uid)
        assert provider.calls == 2
        return
    assert len(list(cases_root.glob('*/assembly.json')))==2
    grant=access.overview()['entitlements'][0]
    access.revoke(grant['id'],kind='entitlement',actor=OPERATOR)
    submit(_message('revoked',user_id=uid,text='новое обращение'))
    assert not access.can_start(uid)
    assert len(access.overview()['admissions'])==2
    assert len(list(cases_root.glob('*/assembly.json')))==2
    assert provider.calls==2
    # Optional synthetic deliverables outside checkout; never export keys or activation code.
    import os, shutil
    if output:=os.environ.get('AGROPIPE_V64_E2E_OUTPUT'):
        out=Path(output);out.mkdir(parents=True,exist_ok=True)
        shutil.copy2(pdf,out/'synthetic-sunflower-report.pdf')
        (out/'e2e-facts.json').write_text(json.dumps(dict(provider_calls=provider.calls,
            real_provider_calls=0,real_max_deliveries=0,mock_deliveries=len(api.deliveries),
            photo_count=len(photos),unique_photo_pixels=4,pdf_pages=1,
            admissions=[r['state'] for r in access.overview()['admissions']]),indent=2))
