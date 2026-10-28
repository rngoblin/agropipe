"""Production manual-pilot composition, synthetic MAX and SDK only."""
import asyncio, hashlib, json, io, os
from pathlib import Path
from datetime import date,timedelta
from dataclasses import replace
from types import SimpleNamespace
import pytest
from PIL import Image
import bot, intake, owner_workflow, owner_workflow_state, owner_test_e2e, case_state
import dashboard.config
from dashboard.audit import AuditLog
from dashboard.services import CaseCommandService, observe_case
from llm_execution.anthropic_provider import AnthropicProvider
from llm_execution.contracts import GenerationRequirements
from server_boundary.b_routes import BoundRoute, describe_route, profile_examples
from server_boundary.durable_store import SQLiteBJobStore
from server_boundary.first_case_budget import MODEL
from server_boundary.limits import BoundaryLimits
from server_boundary.multi_case_budget import PilotLedger, RoutedPilotBudget
from server_boundary.route_contracts import Compatibility
from server_boundary.routes import RouteStore
from server_boundary.server_b import ServerBService
from server_boundary.transport import SerializedInProcessTransport
from test_anthropic_provider import _FakeClient, _config, _success
from test_multi_case_budget import pricing
from test_owner_test_e2e import _configuration,_trust,OPERATOR,OWNER,RELEASE
from test_server_boundary_network import mtls_material, _start_thread_b


class FakeMAX:
    def __init__(self):self.deliveries=[];self.downloads=0
    async def download(self,url,max_bytes=None):
        self.downloads+=1;b=io.BytesIO();Image.new('RGB',(50,40),tuple(hashlib.sha256(url.encode()).digest()[:3])).save(b,'JPEG');return b.getvalue(),'image/jpeg'
    async def send_text(self,user_id,text,buttons=None):return {'message_id':'notice'}
    async def answer_callback(self,*a,**kw):pass
    async def upload_file(self,path):self.pdf=Path(path);return 'fake-upload'
    async def send_file(self,user_id,token,text=''):
        assert user_id==OWNER
        self.deliveries.append((user_id,token));return {'message':{'body':{'mid':'fake-delivery'}}}


@pytest.mark.parametrize('scenario',['success_backup_failure_restart','provider_timeout','ambiguous_usage','pre_dispatch_reauthorization','accounting_expired'])
def test_actual_manual_pilot(tmp_path,monkeypatch,scenario,mtls_material,request):
    accounting = scenario == 'accounting_expired'
    if accounting:
        monkeypatch.setenv('AGROPIPE_COST_ACCOUNTING_MODE', 'observe-v1')
        scenario = 'success_backup_failure_restart'
    cases=tmp_path/'cases';cases.mkdir()
    config,hmac_file=_configuration(tmp_path);_trust(monkeypatch,cases)
    monkeypatch.setenv('AGROPIPE_PILOT_ENABLED','1');monkeypatch.delenv('AGROPIPE_R10_CASE_ID',raising=False)
    monkeypatch.setenv('AGROPIPE_PILOT_SENDER_IDS',str(OWNER))
    state=tmp_path/'state';state.mkdir();monkeypatch.setenv('AGROPIPE_STATE_DIR',str(state))
    monkeypatch.setattr(intake,'CASES_DIR',cases);monkeypatch.setattr(intake,'OWNER_USER_ID',str(OWNER))
    monkeypatch.setattr(bot,'LOG',tmp_path/'webhook.log')
    monkeypatch.setattr(dashboard.config,'OWNER_USER_ID',OWNER)
    monkeypatch.setattr(owner_workflow,'load_auth_settings',lambda:SimpleNamespace(configured=True,username=OPERATOR))
    intake._user_locks.clear();intake._last_attempt.clear()
    policy=owner_workflow.OwnerWorkflowPolicy(True,'owner-bound-test-auto/v1.0',config,.01,cases,state)
    history=cases/'historical';history.mkdir();(history/'SENT').write_bytes(b'preserved historical delivery')
    activation=owner_workflow.ensure_activation(policy,release=RELEASE)
    api=FakeMAX()
    text='культура: озимая пшеница; регион: Курганская область; хозяйство: синтетический тест; дата съёмки: '+date.today().strftime('%d.%m.%Y')+'; фаза: кущение; обработки сезона: не проводились; описание: зелёные листья'
    message={'message':{'sender':{'user_id':OWNER,'name':'Synthetic owner'},'body':{'text':text,'attachments':[{'type':'image','payload':{'url':f'https://invalid/{i}'}} for i in range(5)]}}}
    callback={'callback':{'callback_id':'submit-synthetic','payload':bot.SUBMIT_PAYLOAD,'user':{'user_id':OWNER}}}
    asyncio.run(bot.handle_message_created(message,api));asyncio.run(bot.handle_message_callback(callback,api))
    case=next(p for p in cases.iterdir() if (p/'assembly.json').exists())
    assert api.downloads==5 and json.loads((case/'assembly.json').read_text())['status']=='committed'
    root=Path(owner_test_e2e.__file__).parent
    e=json.loads((root/'fixtures/extraction_kukuruza_zerno.json').read_text())
    e['frames']=[f for f in e['frames'] if f['file']!='frame.jpg']
    e['evidence_flags']['angles_count']=5;e['media_meta']['photo_count']=5
    names=sorted(p.name for p in (case/'photos').glob('*.jpg'));assert len(names)==5
    for f,n in zip(e['frames'],names):f['file']='media_'+n
    e['identification']['crop'].update(value='озимая пшеница',latin=None)
    e['identification']['cultivar'].update(value=None,source=None,confidence=0)
    e['identification']['phase'].update(value='кущение',bbch=None)
    e['field_context']['treatments']=[];e['counts']=[];e['evidence_flags']['counts_provided']=False
    o=e['observations'][0];e['observations']=[o]
    o.update(source='photo',locus='лист',what='зелёная листовая пластинка',appearance='зелёная листовая пластинка',polarity={'value':'норма','feature':'зелёная листовая пластинка','comparison_kind':'ожидаемый_вид','comparison':'видимый зелёный цвет'})
    for f in e['frames']:f['contains']=[o['id']] if f['slot'] in o['frames'] else []
    r=json.loads((root/'fixtures/reasoning_kukuruza_zerno.json').read_text())
    r['crop']=[{'param':'Культура','value':'озимая пшеница','basis':'наблюдение','src':'extraction'}, {'param':'Фаза','value':'кущение','basis':'ограниченная оценка','src':'extraction'}, {'param':'Видимый признак','value':o['what'],'basis':o['appearance'],'src':o['id']}]
    r['observed']={'left':[o['what']],'right':['Оценка только видимых растений.']}
    r['objects']=[];r['conflicts']=[];r['harvest_readiness']=None;r['yield_potential']=None
    r['verdict']={'diagnosis':'Видимая зелёная пластинка; оценка ограничена снимком.','risk':'Состояние поля не установлено.','action':'Осмотр репрезентативных растений.','window':'После осмотра.'}
    r['not_damage']={'found':True,'text':'obs_01: зелёная листовая пластинка, видимый нормальный признак.'}
    r['client_note']=['Зелёная пластинка видна на снимке.', 'Состояние поля требует обследования.', 'Нужно сравнить растения в нескольких участках поля.']
    r['donts']=['Не переносить единичное наблюдение на всё поле.']
    r['quality_protocol']=[]
    r['gaps']={'lead':'Нужно обследование нескольких участков поля.','items':['Снимки не показывают всё поле.']}
    r['vegetation']['note']='Не хватает погодных данных и даты сева для расчёта.'
    r['consistency'][-1]['text']='Видимый зелёный цвет листа не доказывает состояние всего поля.'
    responses=[]
    for value in [e,r]:
        x=_success(value);x.model=MODEL;x.usage.cache_read_input_tokens=0;responses.append(x)
    if scenario=='provider_timeout':responses=[TimeoutError('synthetic unknown outcome')]
    if scenario=='ambiguous_usage':responses[0].usage=None
    sdk=_FakeClient(*responses);provider=AnthropicProvider(replace(_config(),model=MODEL),client=sdk)
    generations={s:GenerationRequirements(temperature=None,max_output_tokens=t,timeout_seconds=timeout) for s,t,timeout in [('extraction',16000,120),('reasoning',48000,600)]}
    route=describe_route('manual-pilot','manual-pilot',provider,profile_examples(generations),release=RELEASE,compatibility=Compatibility(job_protocol='1.3'))
    store=RouteStore(tmp_path/'config/routes.sqlite');store.install(route);bound=BoundRoute(route,provider,True)
    store.switch(route.route_id,readiness=lambda _:bound.verify(release=RELEASE,database_schema=2),release=RELEASE)
    private=tmp_path/'private';private.mkdir(mode=0o700)
    ledger=PilotLedger.initialize(private/'pilot.sqlite3',per_case_micro=5_000_000,global_micro=30_000_000,valid_until=(date.today()+timedelta(days=1)).isoformat(),owner_decision_sha256='a'*64)
    evidence=private/'pricing.json';evidence.write_text(json.dumps(pricing()));evidence.chmod(0o600)
    if accounting:
        import sqlite3
        from datetime import datetime, timezone
        from server_boundary.cost_accounting import prepare_schema, AccountingLedger
        prepare_schema(ledger.path)
        with sqlite3.connect(ledger.path) as db:
            db.execute("UPDATE policy SET valid_until='2000-01-01'")
            db.execute("INSERT INTO cases VALUES('cost-history',?,40000000,0,'COMPLETE')", ('b'*64,))
        stale=pricing();stale['verified_at_utc']=(datetime.now(timezone.utc)-timedelta(days=3)).isoformat()
        evidence.write_text(json.dumps(stale));ledger=AccountingLedger(ledger.path)
    signing=owner_test_e2e.load_signing_material(hmac_file);bkey,bsecret=next(iter(signing.b_keys.items()))
    def server():return ServerBService(a_verification_keys={signing.key_id:signing.secret},signing_key_id=bkey,signing_secret=bsecret,temporary_root=tmp_path/'b-tmp',provider=provider,state_store=SQLiteBJobStore(tmp_path/'b-jobs.sqlite3'),routes={route.route_id:bound},release=RELEASE,pilot_budget=RoutedPilotBudget(ledger.path,evidence,'a'*64),limits=BoundaryLimits(max_provider_timeout_seconds=600,execution_timeout_seconds=615,max_concurrent_jobs=1,max_pending_jobs=0))
    service=server()
    def start_network():
        running=_start_thread_b(service,mtls_material,service.limits)
        running.server.application.readiness_check=lambda:{'ok':True,'release':RELEASE,'routes':{route.route_id:route.readiness()},'pilot_budget':service.pilot_budget.readiness()}
        values={'AGROPIPE_OWNER_TEST_B_HOST':'127.0.0.1','AGROPIPE_OWNER_TEST_B_PORT':str(running.server.server_address[1]),'AGROPIPE_OWNER_TEST_B_SERVER_NAME':'localhost','AGROPIPE_OWNER_TEST_B_CA':str(mtls_material.ca),'AGROPIPE_OWNER_TEST_A_CERT':str(mtls_material.client_cert),'AGROPIPE_OWNER_TEST_A_KEY':str(mtls_material.client_key)}
        lines=[]
        for line in config.read_text().splitlines():
            key=line.partition('=')[0];lines.append(key+'='+values[key] if key in values else line)
        config.write_text('\n'.join(lines)+'\n')
        return running
    running=start_network()
    request.addfinalizer(lambda:running.stop())
    def tick():return asyncio.run(owner_workflow.run_owner_workflow_once(api,policy=policy,activation=activation,owner_user_id=OWNER,release=RELEASE))
    if scenario=='pre_dispatch_reauthorization':
        import pre_dispatch_reauthorization as reauth
        from server_boundary.pre_dispatch_evidence import attest
        transport=owner_test_e2e._transport
        def blocked_transport(*args,**kwargs):
            def fail(*args):raise RuntimeError('synthetic pre-dispatch readiness failure')
            return SimpleNamespace(health_status=fail)
        monkeypatch.setattr(owner_test_e2e,'_transport',blocked_transport)
        assert tick() and len(sdk.messages.calls)==0
        original=(case/owner_test_e2e.AUTHORIZATION_FILENAME).read_bytes()
        original_auth=json.loads(original)
        monkeypatch.setattr(owner_test_e2e,'_transport',transport)
        running.stop()
        newrelease='b'*40
        monkeypatch.setattr(__import__('sys').modules[__name__],'RELEASE',newrelease)
        monkeypatch.setattr(owner_test_e2e,'_release_head',lambda:newrelease)
        config.write_text(config.read_text().replace('AGROPIPE_OWNER_TEST_EXPECTED_RELEASE='+original_auth['application_release'],'AGROPIPE_OWNER_TEST_EXPECTED_RELEASE='+newrelease))
        route=route.model_copy(update={'release':newrelease,'route_id':'new-manual-pilot'})
        bound=BoundRoute(route,provider,True);store.install(route)
        store.switch(route.route_id,readiness=lambda _:bound.verify(release=newrelease,database_schema=2),release=newrelease)
        service=server();running=start_network()
        monkeypatch.setattr(owner_workflow,'load_policy',lambda:replace(policy,enabled=False))
        def proof():return attest(jobs_path=tmp_path/'b-jobs.sqlite3',ledger_path=ledger.path,
            case_id=case.name,previous_sha256=reauth.file_hash(case/owner_test_e2e.AUTHORIZATION_FILENAME),
            authorized_at=original_auth['authorized_at'],release=newrelease,route_sha256=route.sha256,key_id=bkey,key=bsecret)
        decision=dict(action='reauthorize_only',case_id=case.name,previous_sha256=reauth.file_hash(case/owner_test_e2e.AUTHORIZATION_FILENAME),new_release=newrelease,route_sha256=route.sha256,owner_approval_sha256='sha256:'+'c'*64)
        record=reauth.prepare(case.name,OPERATOR,config_path=config,owner_decision=decision,b_attestation=proof())
        assert reauth.prepare(case.name,OPERATOR,config_path=config,owner_decision=decision,b_attestation=proof())==record
        assert len(sdk.messages.calls)==0
        reauth.execute(case.name,OPERATOR,config_path=config,owner_decision={**decision,'action':'dispatch_once','previous_sha256':reauth.digest(record)},b_attestation=proof())
        assert owner_workflow_state.load(case)['status']=='APPROVAL_REQUIRED'
        assert len(sdk.messages.calls)==2 and not api.deliveries
        assert (case/owner_test_e2e.AUTHORIZATION_FILENAME).read_bytes()==original
        assert (history/'SENT').read_bytes()==b'preserved historical delivery'
        publication=case_state.load_publication(case,verify_files=True)
        from pypdf import PdfReader
        pdf=case/next(a['filename'] for a in publication['artifacts'] if a['role']=='report_pdf')
        assert len(PdfReader(pdf).pages)==1
        return
    assert tick()
    wf=owner_workflow_state.load(case)
    if scenario!='success_backup_failure_restart':
        assert wf['status']=='BLOCKED',wf
        assert len(sdk.messages.calls)==1,wf
        assert ledger.status()['reserved_micro']>0
        assert not tick() and len(sdk.messages.calls)==1
        assert not api.deliveries
        print('MANUAL_PILOT',scenario,'BLOCKED; one dispatch; uncertain reservation retained')
        return
    assert wf['status']=='APPROVAL_REQUIRED',wf
    assert len(sdk.messages.calls)==2 and not (case/'APPROVED').exists()
    asyncio.run(intake._deliver_once(api,lambda *_:None));assert not api.deliveries
    # Restart B and ledger, then recover A's committed publication with no SDK retry.
    from server_boundary.multi_case_budget import RoutedPilotClient
    create=RoutedPilotClient.create
    def traced(self,**payload):
        try:return create(self,**payload)
        except Exception as exc:
            print('OFFLINE_BOUNDARY_DIAGNOSTIC',type(exc).__name__,str(exc))
            raise
    monkeypatch.setattr(RoutedPilotClient,'create',traced)
    running.stop();service=server();running=start_network()
    assert owner_test_e2e.process_automated(case.name,OPERATOR,policy_version=policy.version,config_path=config)['recovered']
    assert len(sdk.messages.calls)==2
    publication=case_state.load_publication(case,verify_files=True)
    from pypdf import PdfReader
    pdf=case/next(a['filename'] for a in publication['artifacts'] if a['role']=='report_pdf')
    assert len(PdfReader(pdf).pages)==1
    commands=CaseCommandService(cases,AuditLog(tmp_path/'audit.jsonl'),trusted_admin_operator=OPERATOR,trusted_owner_max_user_id=OWNER)
    before=observe_case(case)
    command=commands.approve_and_request_test_owner_send(operator=OPERATOR,case_id=case.name,expected_state_token=before.state_token,expected_revision=before.revision or '',expected_artifact_sha256=before.artifact_sha256 or '')
    assert command.code=='test_owner_approved_and_send_requested'
    def failed_backup():raise OSError('synthetic post-delivery backup failure')
    monkeypatch.setattr(intake.backup_cases,'run_once',failed_backup)
    asyncio.run(intake._deliver_once(api,lambda *_:None));assert len(api.deliveries)==1
    sent=case_state.load_workflow_marker(case/'SENT','sent');assert sent['recipient_reference']==f'max_user_id:{OWNER}'
    intake._last_attempt.clear();asyncio.run(intake._deliver_once(api,lambda *_:None))
    assert len(api.deliveries)==1 and not tick() and len(sdk.messages.calls)==2
    assert (history/'SENT').read_bytes()==b'preserved historical delivery'
    if os.environ.get('SHIP_PDF_EXPORT'):
        import shutil
        shutil.copyfile(pdf,os.environ['SHIP_PDF_EXPORT'])
    print('MANUAL_PILOT winter_wheat SUCCESS; SDK=2; MAX=1; real mTLS; manual approval; restart+backup failure=no resend')
