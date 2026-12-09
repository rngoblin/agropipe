import asyncio, json
import pytest
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
import owner_workflow, owner_workflow_state
from test_owner_workflow import OWNER, RELEASE
from test_v63_runtime import bound
@pytest.mark.parametrize('scenario',['success','b_offline','provider_reply_lost','restart','unsafe','privacy','pdf_error','delivery_unknown','delivery_connect','hold','approval_crash','b_database','provider_timeout','revoked_after_admission','delivery_restart','delivery_no_ack','financial_mode_invalid','delivery_budget_exhausted'])
def test_autonomous_signed_e2e(tmp_path, monkeypatch, reasoning_keys, bound, scenario):
    run_signed_e2e(tmp_path, monkeypatch, reasoning_keys, bound, scenario)

def run_signed_e2e(tmp_path, monkeypatch, reasoning_keys, bound, scenario, premium=False, beta_mode=False, openai_mode=False):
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
    if openai_mode:monkeypatch.setattr(owner_test_e2e,'DEFAULT_CONFIG',config)
    _trust(monkeypatch, cases_root)
    monkeypatch.setattr(owner_workflow, 'load_auth_settings',
                        lambda: SimpleNamespace(configured=True, username=OPERATOR))
    monkeypatch.setenv('AGROPIPE_PILOT_ENABLED', '1')
    monkeypatch.setenv('AGROPIPE_V65_AUTONOMOUS','1')
    monkeypatch.setenv('AGROPIPE_COST_ACCOUNTING_MODE','production-v1')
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
    if premium:
        monkeypatch.setenv('AGROPIPE_V66_PREMIUM','1');access.migrate_premium()
    uid=123
    invitation=access.issue(actor=OPERATOR,action_id='synthetic_e2e',target_id=str(uid),quota=2,mode='premium_unlimited' if premium else 'quota',
        activate_before=int(access.now())+7*86400,expires=int(access.now())+30*86400)
    http=_client(ingress)


    root = Path(__file__).resolve().parents[1]
    from test_assessment_v3 import fixture
    crops = ['sunflower']
    outcomes = []
    for crop in crops:
        extraction, reasoning = fixture(crop,'nutrition' if scenario=='unsafe' else 'healthy')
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
    if scenario=='provider_timeout':
        outcomes=[TimeoutError('synthetic Anthropic response timeout')]
    sdk = _FakeClient(*outcomes)
    provider = AnthropicProvider(replace(_config(), model=MODEL), client=sdk)
    if openai_mode:
        from llm_execution.openai_provider import OpenAIProvider,StageGeneration
        from test_openai_provider import _FakeClient as OClient,_success as osuccess,_config as oc
        from server_boundary.openai_financial import MODEL as OM
        converted=[]
        for value in (extraction,reasoning):
            r=osuccess(value);r.model=OM;r.service_tier='default';r.usage.input_tokens_details.cache_write_tokens=0;converted.append(r)
        if scenario=='provider_timeout':converted=[TimeoutError('synthetic OpenAI timeout')]
        sdk=OClient(*converted)
        sdk.responses.input_tokens=SimpleNamespace(count=lambda **kw:SimpleNamespace(object='response.input_tokens',input_tokens=1000))
        provider=OpenAIProvider(oc(model=OM,image_detail='high',timeout_seconds=600,max_output_tokens=48000,stage_generation={'extraction':StageGeneration(max_output_tokens=16000),'reasoning':StageGeneration(max_output_tokens=48000)}),client=sdk)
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
    from server_boundary.cost_accounting import prepare_schema
    from server_boundary.production_policy import migrate
    prepare_schema(ledger.path);migrate(ledger.path,owner_decision_sha256='a'*64,expected_spent_micro=0)
    evidence = private / 'pricing.json'
    evidence.write_text(json.dumps(pricing()))
    evidence.chmod(0o600)
    if beta_mode:
        from server_boundary import beta_budget,test_authorization_budget as auths
        from datetime import datetime,timezone
        import closed_beta
        from test_closed_beta_budget import policy as beta_policy
        beta_scope=beta_policy();now=datetime.now(timezone.utc)
        beta_scope.update(balance_spent_micro=0,excluded_case_ids=['historical_pre_beta'],approved_at=now.isoformat(),expires_at=(now+timedelta(hours=1)).isoformat(),api_balance_verified_at=now.isoformat())
        for k,v in {'AGROPIPE_CLOSED_BETA_ENABLED':'1','AGROPIPE_SHOWCASE_ENABLED':'0','AGROPIPE_BETA_OPERATING_CAP_MICRO':'24000000','AGROPIPE_DEPLOYMENT_FINANCIAL_HOLD':'1','AGROPIPE_DEPLOYMENT_HOLD_REASON':'token_cost_bound_unverified','ANTHROPIC_CUSTOM_HEADERS':'anthropic-workspace-id: '+beta_scope['workspace']}.items():monkeypatch.setenv(k,v)
        if openai_mode:
            from test_openai_financial import policy as op
            import hmac,hashlib
            beta_scope=op();beta_scope.update(release=RELEASE,balance_spent_micro=0,excluded_case_ids=['historical_pre_beta'],owner_sender_sha256=hmac.new(signing.secret,('agro.pilot.sender/v1:'+str(uid)).encode(),hashlib.sha256).hexdigest())
            for k,v in {'AGROPIPE_B_PROVIDER':'openai','AGROPIPE_OPENAI_CANARY_ENABLED':'1','OPENAI_PROJECT_ID':'proj_synthetic','AGROPIPE_BETA_OPERATING_CAP_MICRO':'5000000'}.items():monkeypatch.setenv(k,v)
        auths.prepare_schema(ledger.path);auths.prepare_single_case_schema(ledger.path)
        beta_budget.enroll(ledger.path,authorization_id='beta',owner_decision_sha256='d'*64,scope=beta_scope)
        monkeypatch.setattr(closed_beta,'policy',lambda:{'authorization_id':'beta','scope':beta_scope})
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
    health_calls=[]
    class SimulatedCrash(BaseException):pass
    class FakeTransport:
        def send(self, serialized):
            transport_calls.append('send')
            if scenario=='b_database' and len(transport_calls)==1:
                import sqlite3
                raise sqlite3.OperationalError('database is locked')
            result=delegate.send(serialized)
            if scenario=='restart' and len(transport_calls)==1:raise SimulatedCrash()
            if scenario=='provider_reply_lost' and len(transport_calls)==1:
                raise RuntimeError('synthetic response lost after B commit')
            return result
        def reconcile(self, serialized):
            return service.reconcile(serialized)
        def cancel(self, serialized):
            return service.cancel(serialized)
        def health_status(self, endpoint):
            assert endpoint in {'ready','admission'}
            if beta_mode and endpoint=='ready':
                from server_boundary.errors import CapacityError
                raise CapacityError('ordinary readiness remains HOLD')
            health_calls.append(endpoint)
            if scenario=='b_offline' and len(health_calls)<=(2 if premium else 1):
                import httpx
                from server_boundary.errors import NetworkTransportError
                raise NetworkTransportError('synthetic WireGuard unavailable')
            if scenario=='hold':
                return {'status':'not_ready','deployment':{'financial_hold':'token_cost_bound_unverified'}}
            return {'status': 'not_ready' if beta_mode else 'ready', 'infrastructure_ok':True, 'release': RELEASE,
                    'routes': {route.route_id: route.readiness()},
                    'provider_timeout_seconds': 600.0,
                    'execution_timeout_seconds': 615.0,
                    'pilot_budget': service.pilot_budget.readiness()}
        def admission_status(self):return self.health_status('admission')

    monkeypatch.setattr(owner_test_e2e, '_transport', lambda _: FakeTransport())

    import io, hashlib, math
    from PIL import Image, ImageDraw
    class FakeMAX:
        def __init__(self):self.deliveries=[];self.texts=[];self.delivery_connect_failed=False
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
        async def upload_file(self,path):
            if scenario=='revoked_during_upload':
                access.revoke(access.overview()['entitlements'][0]['id'],actor=OPERATOR,kind='entitlement')
            return 'synthetic-upload'
        async def send_file(self,user_id,token,text=''):
            assert user_id==uid
            if scenario=='delivery_connect' and not self.delivery_connect_failed:
                self.delivery_connect_failed=True
                import httpx
                raise httpx.ConnectError('synthetic MAX offline')
            self.deliveries.append((user_id,token))
            if scenario=='delivery_unknown':
                import httpx
                raise httpx.ReadTimeout('synthetic delivery response lost')
            return {} if scenario=='delivery_no_ack' else {'message':{'body':{'mid':'client-mock-delivery'}}}
    api=FakeMAX()
    # Existing signed allowlist: local synthetic review only; not production consent.
    import hashlib, os, autonomous
    failures=[]
    original_failure=autonomous.on_failure
    def record_failure(case,exc):
        failures.append((type(exc).__name__,str(exc)));return original_failure(case,exc)
    monkeypatch.setattr(autonomous,'on_failure',record_failure)
    allow_scenario='bounded_diagnostic' if beta_mode else 'no_action'
    proof=tmp_path/'allow-proof.json';proof.write_text(json.dumps(dict(crop='sunflower',scenario=allow_scenario,reproducible=True,quality_safety_pass=True)))
    allow=tmp_path/'allow.json';allow.write_text(json.dumps({'schema':'agro.v63-autoapproval/v1','entries':[dict(crop='sunflower',scenario=allow_scenario,approved_by='synthetic-owner',validation_path=str(proof),validation_sha256=hashlib.sha256(proof.read_bytes()).hexdigest())]}))
    monkeypatch.setenv('AGROPIPE_V63_ALLOWLIST',str(allow));monkeypatch.setenv('AGROPIPE_V63_ALLOWLIST_SHA256',hashlib.sha256(allow.read_bytes()).hexdigest())
    def submit(body,duplicate=False):
        for _ in range(3 if duplicate else 1):assert _post(http,body).status_code==200
        while asyncio.run(bot.process_one_ingress_event(ingress,api)):pass
    submit(_message('activation',user_id=uid,text='/activate '+invitation['code']),True)
    description='культура: подсолнечник; регион: Курганская область; хозяйство: синтетический тест; дата съёмки: 13.11.2026; фаза: вегетация; обработки сезона: не проводились; описание: зелёные листья'
    if scenario=='privacy':description+='; описание: api_key=TOPSECRET123456, влажность 18 %'
    submit(_message('materials',user_id=uid,text=description,attachments=[{'type':'image','payload':{'url':f'https://invalid/{i}'}} for i in range(4)]),True)
    callback=_callback('submit');callback['callback'].update(payload=bot.SUBMIT_PAYLOAD,user={'user_id':uid});submit(callback,True)
    assembled=list(cases_root.glob('*/assembly.json'));assert len(assembled)==1
    case=assembled[0].parent
    if scenario=='pdf_error':
        original=owner_test_e2e._run_command
        def fail_pdf(case_dir,event,args):
            if event=='publication_rendered':raise RuntimeError('synthetic PDF failure')
            return original(case_dir,event,args)
        monkeypatch.setattr(owner_test_e2e,'_run_command',fail_pdf)
    if scenario=='financial_mode_invalid':monkeypatch.setenv('AGROPIPE_COST_ACCOUNTING_MODE','pilot')
    if scenario=='hold':
        monkeypatch.setenv('AGROPIPE_DEPLOYMENT_FINANCIAL_HOLD','1')
        monkeypatch.setenv('AGROPIPE_DEPLOYMENT_HOLD_REASON','token_cost_bound_unverified')
    if scenario=='approval_crash':
        original_send=case_state._write_send_request_locked
        broken=[]
        def crash_send(*args,**kwargs):
            if not broken:broken.append(True);raise SimulatedCrash()
            return original_send(*args,**kwargs)
        monkeypatch.setattr(case_state,'_write_send_request_locked',crash_send)
    def tick():return asyncio.run(owner_workflow.run_owner_workflow_once(api,policy=policy,activation=activation,owner_user_id=OWNER,release=RELEASE))
    def due():
        path=owner_workflow_state.path_for(case);v=json.loads(path.read_bytes());v['retry_at']=0;path.write_text(json.dumps(v))
    if scenario=='approval_crash':
        with pytest.raises(SimulatedCrash):tick()
        assert (case/'APPROVED').exists() and not (case/'SEND_REQUESTED').exists()
        tick()
    elif scenario=='restart':
        with pytest.raises(SimulatedCrash):tick()
        assert provider.calls==1 and len(transport_calls)==1
        # Restart B's persistent store as well: result is loaded by signed reconciliation.
        service.state_store=SQLiteBJobStore(tmp_path/'b-jobs.sqlite3')
        assert tick()
    else:
        assert tick(), (policy.state_dir/'workflow_retry.json').read_text() if (policy.state_dir/'workflow_retry.json').exists() else 'not selected'
        if scenario in {'b_offline','provider_reply_lost'}:
            state=owner_workflow_state.load(case)
            assert state['status']=='RETRY_WAIT',state
            assert not tick()
            due();assert tick()
    state=owner_workflow_state.load(case)
    if scenario in {'hold','privacy','unsafe','pdf_error','b_database','provider_timeout','financial_mode_invalid'}:
        assert not (case/'APPROVED').exists(),state
        assert not api.deliveries
        assert state['status'] in {'BLOCKED','MANUAL_REVIEW','PRIVACY_REVIEW_REQUIRED','RETRY_WAIT'},state
        if scenario in {'hold','privacy','financial_mode_invalid'}:assert provider.calls==0
        assert list(case.glob('NOTIFIED_V65_*'))
        if scenario in {'b_database','provider_timeout'}:
            calls=provider.calls
            for _ in range(5):due();tick()
            assert provider.calls==calls and len(transport_calls)==1
            assert not (case/'APPROVED').exists()
        if scenario=='unsafe':
            # Re-running a tick or calling the gate again never converts a
            # reviewed-risk case to automatic approval.
            for _ in range(2):tick()
            assert owner_workflow.review_case_quality(case,policy=policy)['status']=='MANUAL_REVIEW'
        return
    assert state['status']=='AUTO_APPROVED',(state,failures)
    assert (case/'SEND_REQUESTED').is_file()
    assert provider.calls==2 and len(transport_calls)==2
    if scenario=='delivery_budget_exhausted':
        (case/'delivery_attempts.json').write_text(json.dumps({'count':5,'retry_at':0,'last_error':'ConnectError'}))
        asyncio.run(intake._deliver_once(api,lambda *args:print(args)))
        assert not api.deliveries and (case/'STUCK').exists()
        assert json.loads((case/'delivery_attempts.json').read_bytes())['count']==5
        return
    if scenario=='revoked_after_admission':
        access.revoke(access.overview()['entitlements'][0]['id'],actor=OPERATOR,kind='entitlement')
        # V6.4's admission is a durable per-case right. Revocation closes new
        # admissions; the already admitted case must settle without quota loss.
        assert not access.can_start(uid)
    if scenario=='delivery_restart':
        approval=case_state.load_workflow_marker(case/'APPROVED','approved')
        case_state.prepare_delivery_attempt(case,approval,recipient_reference='max_user_id:'+str(uid))
        # Process died with durable SENDING; MAX may already have received it.
        asyncio.run(intake._deliver_once(api,lambda *args:print(args)))
        assert not api.deliveries and (case/'STUCK').exists()
        tick();assert (case/'NOTIFIED_V65_delivery_unknown').exists()
        return
    asyncio.run(intake._deliver_once(api,lambda *args:print(args)))
    if premium and scenario in {'revoked_after_admission','revoked_during_upload'}:
        assert not api.deliveries and not (case/'SENT').exists()
        assert access.overview()['entitlements'][0]['used']==0
        return
    if scenario in {'delivery_unknown','delivery_no_ack'}:
        assert len(api.deliveries)==1 and (case/'STUCK').exists()
        asyncio.run(intake._deliver_once(api,lambda *args:print(args)));assert len(api.deliveries)==1
        assert access.overview()['entitlements'][0]['reserved']==1
        tick();assert (case/'NOTIFIED_V65_delivery_unknown').exists()
        return
    if scenario=='delivery_connect':
        assert not api.deliveries
        attempts=case/'delivery_attempts.json';v=json.loads(attempts.read_bytes());assert v['retry_at']>0
        intake._last_attempt.clear() # restart: durable backoff must still prevent an early send
        asyncio.run(intake._deliver_once(api,lambda *args:print(args)));assert not api.deliveries
        v['retry_at']=0;attempts.write_text(json.dumps(v))
        asyncio.run(intake._deliver_once(api,lambda *args:print(args)))
    assert len(api.deliveries)==1
    tick();tick();asyncio.run(intake._deliver_once(api,lambda *args:print(args)))
    assert len(api.deliveries)==1 and provider.calls==2
    assert access.overview()['entitlements'][0]['used']==1
    notices=[text for text in api.texts if 'Отчёт доставлен.' in text]
    assert len(notices)==(0 if premium else 1)
    for text in notices:assert str(uid) not in text and 'синтетический тест' not in text
    # A replay of our owner notification never creates an owner intake/draft.
    marker_path=next((policy.state_dir/'owner-notifications').glob('NOTIFIED_V65_summary_*')) if premium else case/'NOTIFIED_V65_sent'
    marker=json.loads(marker_path.read_bytes())
    submit(_message(marker['max_message_id'],user_id=OWNER,text=marker['text']))
    assert len(list(cases_root.glob('*/assembly.json')))==1
    assert not intake.draft_dir(OWNER).exists()

    return locals()
