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
from test_v63_runtime import bound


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


@pytest.mark.parametrize('scenario',['success_v63_auto','success_v63_runtime','success_backup_failure_restart','success_corn','success_sunflower','provider_timeout','ambiguous_usage','pre_dispatch_reauthorization','accounting_expired','reasoning_recovery','reasoning_recovery_timeout','reasoning_recovery_privacy','manual_semantic_success','manual_semantic_repeat','manual_semantic_timeout','semantic_repair','semantic_manual','semantic_privacy','semantic_conflict','semantic_diagnosis'])
def test_actual_manual_pilot(tmp_path,monkeypatch,scenario,mtls_material,request,reasoning_keys):
    v63 = scenario.startswith('success_v63_')
    auto = scenario=='success_v63_auto'
    if auto:
        from test_v63_runtime import allow
        allow(tmp_path,monkeypatch)
    if v63:
        request.getfixturevalue('bound')
        monkeypatch.setenv('AGROPIPE_COST_ACCOUNTING_MODE','production-v1')
    crop_name,phase_name=({'success_corn':('кукуруза','вегетативная фаза'),'success_sunflower':('подсолнечник','вегетативная фаза')}.get(scenario,('озимая пшеница','кущение')))
    manual = scenario.startswith('manual_semantic_')
    semantic = scenario.startswith('semantic_')
    recovery_variant = scenario
    recovery = scenario.startswith('reasoning_recovery')
    accounting = scenario == 'accounting_expired' or recovery or manual or semantic
    if accounting:
        monkeypatch.setenv('AGROPIPE_COST_ACCOUNTING_MODE', 'observe-v1')
        if not manual and not semantic:scenario = 'pre_dispatch_reauthorization' if recovery else 'success_backup_failure_restart'

    cases=tmp_path/'cases';cases.mkdir()
    config,hmac_file=_configuration(tmp_path);_trust(monkeypatch,cases)
    monkeypatch.setenv('OWNER_USER_ID',str(OWNER))
    monkeypatch.setenv('AGROPIPE_OWNER_WORKFLOW_ROUTE_CONFIG',str(config))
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
    e['identification']['crop'].update(value=crop_name,latin=None)
    e['identification']['cultivar'].update(value=None,source=None,confidence=0)
    e['identification']['phase'].update(value=phase_name,bbch=None)
    e['field_context']['treatments']=[];e['counts']=[];e['evidence_flags']['counts_provided']=False
    o=e['observations'][0];e['observations']=[o]
    o.update(source='photo',locus='лист',what='зелёная листовая пластинка',appearance='зелёная листовая пластинка',polarity={'value':'норма','feature':'зелёная листовая пластинка','comparison_kind':'ожидаемый_вид','comparison':'видимый зелёный цвет'})
    for f in e['frames']:f['contains']=[o['id']] if f['slot'] in o['frames'] else []
    r=json.loads((root/'fixtures/reasoning_kukuruza_zerno.json').read_text())
    r['crop']=[{'param':'Культура','value':crop_name,'basis':'наблюдение','src':'extraction'}, {'param':'Фаза','value':phase_name,'basis':'ограниченная оценка','src':'extraction'}, {'param':'Видимый признак','value':o['what'],'basis':o['appearance'],'src':o['id']}]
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
    if semantic:
        r['plant_health']=[{'component':'лист','status':'NO_DEVIATION_OBSERVED','refs':['obs_99'],
                            'uncertainty':'Только видимая пластинка; состояние поля не установлено.','missing':''}]
        if scenario=='semantic_manual':r['plant_health'][0].update(component='корневая_система',refs=['obs_01'])
        if scenario=='semantic_privacy':r['gaps']['items']=['Адрес: ул. Ленина, дом 12.']
        if scenario=='semantic_conflict':r['plant_health'][0]['refs']=['obs_99','obs_01']
        if scenario=='semantic_diagnosis':r['verdict']['diagnosis']='Диагноз подтверждён: фузариоз.'
    if semantic:
        r['gaps']['lead']='Оценка ограничена синтетическими снимками шифротест321.'
        # Observe writes while B is running, not merely after TemporaryDirectory cleanup.
        import llm_execution.storage as execution_storage
        write_original=execution_storage.write_json_exclusive
        def guarded_write(path,payload):
            if any(part.startswith('remote_job_') for part in Path(path).parts):
                from llm_execution.contracts import model_payload
                value=model_payload(payload) if hasattr(payload,'model_dump') else payload
                assert 'шифротест321' not in json.dumps(value,ensure_ascii=False)
            return write_original(path,payload)
        monkeypatch.setattr(execution_storage,'write_json_exclusive',guarded_write)
    responses=[]
    import copy
    rejected=copy.deepcopy(r);rejected['gaps']['items']=['Адрес: ул. Ленина, дом 12.']
    if manual:rejected['gaps']['items']=r['gaps']['items'];rejected['plant_health']=[{'component':'лист','status':'NO_DEVIATION_OBSERVED','refs':['obs_99'],'uncertainty':'Только видимый лист','missing':''}]
    if recovery:r['gaps']['items'].append('Не указан район выращивания.')
    for value in ([e,rejected,r] if recovery or manual else [e,r]):
        x=_success(value);x.model=MODEL;x.usage.cache_read_input_tokens=0;responses.append(x)
    if scenario=='provider_timeout':responses=[TimeoutError('synthetic unknown outcome')]
    if scenario=='ambiguous_usage':responses[0].usage=None
    if recovery_variant=='reasoning_recovery_timeout':responses[-1]=TimeoutError('synthetic ambiguous recovery')
    if recovery_variant=='reasoning_recovery_privacy':responses[-1]=_success(rejected);responses[-1].model=MODEL;responses[-1].usage.cache_read_input_tokens=0
    if manual and scenario.endswith('repeat'):responses[-1]=_success(rejected);responses[-1].model=MODEL;responses[-1].usage.cache_read_input_tokens=0
    if manual and scenario.endswith('timeout'):responses[-1]=TimeoutError('synthetic unknown recovery outcome')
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
        if recovery_variant=='accounting_expired':
            with sqlite3.connect(ledger.path) as db:
                db.execute("UPDATE policy SET valid_until='2000-01-01'")
                db.execute("INSERT INTO cases VALUES('cost-history',?,40000000,0,'COMPLETE')", ('b'*64,))
            stale=pricing();stale['verified_at_utc']=(datetime.now(timezone.utc)-timedelta(days=3)).isoformat()
            evidence.write_text(json.dumps(stale))
        ledger=AccountingLedger(ledger.path)
    if v63:
        import sqlite3
        from server_boundary.cost_accounting import prepare_schema
        from server_boundary.production_policy import migrate
        prepare_schema(ledger.path)
        with sqlite3.connect(ledger.path) as db:
            db.execute("INSERT INTO cases VALUES('history',?,5996715,0,'COMPLETE')",('b'*64,))
        migrate(ledger.path,owner_decision_sha256='a'*64)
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
    if recovery_variant=='accounting_expired':
        assert tick()
        assert len(sdk.messages.calls)==0
        assert not tick()
        assert (case/'owner_workflow.json').exists()
        return
    if manual:
        import sqlite3,copy
        import reasoning_only_recovery as rr
        from server_boundary.reasoning_recovery_budget import prepare_schema as recovery_schema,register
        monkeypatch.setattr(owner_workflow,'load_policy',lambda:replace(policy,enabled=False))
        import server_boundary.reasoning_review as review
        def legacy_failure(*args):raise owner_test_e2e.OwnerTestE2EError('legacy terminal semantic failure')
        monkeypatch.setattr(review,'apply',legacy_failure)
        with pytest.raises(owner_test_e2e.OwnerTestE2EError):owner_test_e2e.process(case.name,OPERATOR,config_path=config,authorize_live_openai=True)
        assert len(sdk.messages.calls)==2
        assert not (case/'owner_workflow.json').exists() and not (case/'pre_dispatch_execution.json').exists()
        newrelease='c'*40
        monkeypatch.setattr(__import__('sys').modules[__name__],'RELEASE',newrelease)
        monkeypatch.setattr(owner_test_e2e,'_release_head',lambda:newrelease)
        config.write_text(config.read_text().replace('AGROPIPE_OWNER_TEST_EXPECTED_RELEASE='+route.release,'AGROPIPE_OWNER_TEST_EXPECTED_RELEASE='+newrelease))
        route=route.model_copy(update={'release':newrelease,'route_id':'manual-semantic-new'})
        bound=BoundRoute(route,provider,True);store.install(route)
        store.switch(route.route_id,readiness=lambda _:bound.verify(release=newrelease,database_schema=2),release=newrelease)
        running.stop();service=server();running=start_network()
        source_evidence=rr.source(case);request_r=owner_test_e2e._request(owner_test_e2e.load_route_config(config),__import__('llm_execution.contracts',fromlist=['StageName']).StageName.REASONING,case)
        with sqlite3.connect(tmp_path/'b-jobs.sqlite3') as db:
            failure=bytes(db.execute('SELECT signed_result FROM jobs WHERE job_id=?',(source_evidence['failed_job_id'],)).fetchone()[0])
        decision=dict(action='reasoning_once',case_id=case.name,release=RELEASE,route_sha256=route.sha256,owner_approval_sha256='sha256:'+'d'*64,failure_category='semantic_validation',failed_job_id=source_evidence['failed_job_id'],extraction_job_id=source_evidence['extraction_job_id'],case_revision=request_r.case_revision,case_limit_micro=5000000,global_limit_micro=30000000)
        preserved={n:(case/n).read_bytes() for n in source_evidence['preserved']}
        tampered=json.loads(failure);tampered['signature']='invalid'
        with pytest.raises(Exception):rr.prepare(case.name,OPERATOR,config_path=config,owner_decision=decision,original_failure=json.dumps(tampered).encode())
        with pytest.raises(rr.RecoveryStop):rr.prepare(case.name,OPERATOR,config_path=config,owner_decision={**decision,'case_id':'wrong'},original_failure=failure)
        with pytest.raises(rr.RecoveryStop):rr.prepare(case.name,OPERATOR,config_path=config,owner_decision={**decision,'case_revision':'sha256:'+'f'*64},original_failure=failure)
        extraction=(case/'extraction.json').read_bytes();(case/'extraction.json').write_text('{}')
        with pytest.raises(Exception):rr.prepare(case.name,OPERATOR,config_path=config,owner_decision=decision,original_failure=failure)
        (case/'extraction.json').write_bytes(extraction)
        record=rr.prepare(case.name,OPERATOR,config_path=config,owner_decision=decision,original_failure=failure)
        assert rr.prepare(case.name,OPERATOR,config_path=config,owner_decision=decision,original_failure=failure)==record
        with pytest.raises(rr.RecoveryStop):rr.prepare(case.name,OPERATOR,config_path=config,owner_decision={**decision,'owner_approval_sha256':'sha256:'+'e'*64},original_failure=failure)
        recovery_schema(ledger.path)
        with sqlite3.connect(ledger.path) as db:old={t:list(db.execute('SELECT * FROM '+t+' ORDER BY rowid')) for t in ['cases','stages','policy','audit']}
        enrollment=dict(ledger_path=ledger.path,jobs_path=tmp_path/'b-jobs.sqlite3',a_keys={signing.key_id:signing.secret},release=RELEASE,route=route,b_key_id=bkey,b_key=bsecret)
        receipt=register(record,**enrollment)
        assert register(record,**enrollment)['record_sha256']==receipt['record_sha256']
        running.stop();service=server();running=start_network() # Restart before execution; no repeated initial reasoning.
        if scenario.endswith('success'):
            done=rr.execute(case.name,OPERATOR,config_path=config,record=record,b_receipt=receipt)
            assert done['status']=='APPROVAL_REQUIRED'
            from dashboard.data import case_summary
            assert case_summary(case).technical_stage=='APPROVAL_REQUIRED'
            assert rr.execute(case.name,OPERATOR,config_path=config,record=record,b_receipt=receipt)==done
            from pypdf import PdfReader
            pub=case_state.load_publication(case,verify_files=True)
            assert len(PdfReader(case/next(x['filename'] for x in pub['artifacts'] if x['role']=='report_pdf')).pages)==1
        else:
            with pytest.raises(Exception):rr.execute(case.name,OPERATOR,config_path=config,record=record,b_receipt=receipt)
            with pytest.raises(rr.RecoveryStop):rr.execute(case.name,OPERATOR,config_path=config,record=record,b_receipt=receipt)
            assert case_state.load_publication(case,verify_files=True) is None
        assert len(sdk.messages.calls)==3 and not api.deliveries
        assert not (case/'owner_workflow.json').exists() and not (case/'pre_dispatch_execution.json').exists()
        assert all((case/n).read_bytes()==value for n,value in preserved.items())
        with sqlite3.connect(tmp_path/'b-jobs.sqlite3') as db:assert bytes(db.execute('SELECT signed_result FROM jobs WHERE job_id=?',(source_evidence['failed_job_id'],)).fetchone()[0])==failure
        with sqlite3.connect(ledger.path) as db:
            assert all(list(db.execute('SELECT * FROM '+t+' ORDER BY rowid'))==old[t] for t in ['cases','stages','policy'])
            assert list(db.execute('SELECT * FROM audit ORDER BY rowid'))[:len(old['audit'])]==old['audit']
            assert db.execute('SELECT state FROM reasoning_recoveries').fetchone()[0]==('ACCEPTED' if scenario.endswith('success') else 'AMBIGUOUS' if scenario.endswith('timeout') else 'FAILED')
        status=ledger.status(pricing_evidence=pricing())
        assert (status['reserved_micro']>0)==scenario.endswith('timeout')
        return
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
        if recovery:
            with pytest.raises(owner_test_e2e.OwnerTestE2EError):
                reauth.execute(case.name,OPERATOR,config_path=config,owner_decision={**decision,'action':'dispatch_once','previous_sha256':reauth.digest(record)},b_attestation=proof())
            import reasoning_only_recovery as rr
            from server_boundary.reasoning_recovery_budget import prepare_schema as recovery_schema, register
            recovery_schema(ledger.path)
            preserved={n:(case/n).read_bytes() for n in ['extraction.json','pre_dispatch_execution.json',owner_test_e2e.AUTHORIZATION_FILENAME,'pre_dispatch_reauthorization.json']}
            old_jobs=sorted(p.name for p in (case/'remote_jobs').iterdir() if p.name.startswith('job_'))
            with sqlite3.connect(ledger.path) as db:old_stages=list(db.execute('SELECT * FROM stages ORDER BY rowid'));old_cases=list(db.execute('SELECT * FROM cases ORDER BY rowid'));old_audit=list(db.execute('SELECT * FROM audit ORDER BY rowid'))
            scoped=dict(action='reasoning_once',case_id=case.name,release=newrelease,route_sha256=route.sha256,owner_approval_sha256='sha256:'+'d'*64)
            with pytest.raises(rr.RecoveryStop):rr.prepare(case.name,OPERATOR,config_path=config,owner_decision={**scoped,'release':'f'*40})
            extraction_bytes=(case/'extraction.json').read_bytes();(case/'extraction.json').write_text('{}')
            with pytest.raises(rr.RecoveryStop):rr.prepare(case.name,OPERATOR,config_path=config,owner_decision=scoped)
            (case/'extraction.json').write_bytes(extraction_bytes)
            claim_path=case/'pre_dispatch_execution.json';claim_bytes=claim_path.read_bytes()
            tampered=json.loads(claim_bytes);tampered['state']='RESET';claim_path.write_text(json.dumps(tampered))
            with pytest.raises(ValueError):rr.prepare(case.name,OPERATOR,config_path=config,owner_decision=scoped)
            claim_path.write_bytes(claim_bytes)
            with monkeypatch.context() as paused_guard:
                paused_guard.setattr(owner_workflow,'load_policy',lambda:policy)
                with pytest.raises(rr.RecoveryStop,match='PAUSED'):rr.prepare(case.name,OPERATOR,config_path=config,owner_decision=scoped)
            recovery_record=rr.prepare(case.name,OPERATOR,config_path=config,owner_decision=scoped)
            assert rr.prepare(case.name,OPERATOR,config_path=config,owner_decision=scoped)==recovery_record
            enroll=dict(ledger_path=ledger.path,jobs_path=tmp_path/'b-jobs.sqlite3',a_keys={signing.key_id:signing.secret},release=newrelease,route=route,b_key_id=bkey,b_key=bsecret)
            from server_boundary.multi_case_budget import PilotBudgetStop
            with pytest.raises(PilotBudgetStop):register(recovery_record,**{**enroll,'release':'f'*40})
            with sqlite3.connect(tmp_path/'b-jobs.sqlite3') as db:db.execute("UPDATE jobs SET state='running' WHERE job_id=?",(recovery_record['extraction_job_id'],))
            with pytest.raises(PilotBudgetStop):register(recovery_record,**enroll)
            with sqlite3.connect(tmp_path/'b-jobs.sqlite3') as db:db.execute("UPDATE jobs SET state='succeeded' WHERE job_id=?",(recovery_record['extraction_job_id'],))
            receipt=register(recovery_record,ledger_path=ledger.path,jobs_path=tmp_path/'b-jobs.sqlite3',a_keys={signing.key_id:signing.secret},release=newrelease,route=route,b_key_id=bkey,b_key=bsecret)
            assert register(recovery_record,ledger_path=ledger.path,jobs_path=tmp_path/'b-jobs.sqlite3',a_keys={signing.key_id:signing.secret},release=newrelease,route=route,b_key_id=bkey,b_key=bsecret)['record_sha256']==receipt['record_sha256']
            if recovery_variant!='reasoning_recovery':
                with pytest.raises(Exception):rr.execute(case.name,OPERATOR,config_path=config,record=recovery_record,b_receipt=receipt)
                with pytest.raises(rr.RecoveryStop,match='already claimed'):rr.execute(case.name,OPERATOR,config_path=config,record=recovery_record,b_receipt=receipt)
                assert len(sdk.messages.calls)==3 and not api.deliveries and not (case/'publication.json').exists()
                assert all((case/n).read_bytes()==b for n,b in preserved.items())
                with sqlite3.connect(ledger.path) as db:
                    assert list(db.execute('SELECT * FROM stages ORDER BY rowid'))==old_stages
                    assert db.execute('SELECT state FROM reasoning_recoveries').fetchone()[0]==('AMBIGUOUS' if recovery_variant.endswith('timeout') else 'FAILED')
                return
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(2) as pool:
                results=list(pool.map(lambda _:rr.execute(case.name,OPERATOR,config_path=config,record=recovery_record,b_receipt=receipt),range(2)))
            assert results[0]==results[1]
            done=results[0]
            assert done['status']=='APPROVAL_REQUIRED'
            assert rr.execute(case.name,OPERATOR,config_path=config,record=recovery_record,b_receipt=receipt)==done
            assert len(sdk.messages.calls)==3 and not api.deliveries
            assert all((case/n).read_bytes()==b for n,b in preserved.items())
            assert len(list((case/'remote_jobs').glob('job_*')))==len(old_jobs)+1
            with sqlite3.connect(ledger.path) as db:
                assert list(db.execute('SELECT * FROM stages ORDER BY rowid'))==old_stages
                assert list(db.execute('SELECT * FROM cases ORDER BY rowid'))==old_cases
                assert list(db.execute('SELECT * FROM audit ORDER BY rowid'))[:len(old_audit)]==old_audit
                assert db.execute('SELECT state FROM reasoning_recoveries').fetchone()[0]=='ACCEPTED'
                actual=db.execute('SELECT actual_micro FROM reasoning_recoveries').fetchone()[0];assert actual>0
                assert db.execute('SELECT actual_micro FROM cost_observations WHERE job_id=?',(recovery_record['job_id'],)).fetchone()[0]==actual
            assert service.pilot_budget.readiness()['spent_micro']==sum(row[2] for row in old_cases)+actual
            assert owner_workflow_state.load(case)['status']=='APPROVAL_REQUIRED'
            from pypdf import PdfReader
            publication=case_state.load_publication(case,verify_files=True)
            pdf=case/next(a['filename'] for a in publication['artifacts'] if a['role']=='report_pdf')
            assert len(PdfReader(pdf).pages)==1 and not (case/'APPROVED').exists()
            return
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
    if semantic:
        import sqlite3
        from server_boundary.store import AJobStore
        ast=AJobStore(case);jobs=[ast.load_remote_job(p.name) for p in ast.root.glob('job_*') if p.is_dir()]
        j=next(j for j in jobs if j.stage.value=='reasoning');failure=ast.accepted_result(j.job_id)
        assert failure.status.value=='failed' and failure.validated_structured_output is None
        with sqlite3.connect(tmp_path/'b-jobs.sqlite3') as db:
            original=bytes(db.execute('SELECT signed_result FROM jobs WHERE job_id=?',(j.job_id,)).fetchone()[0])
            assert db.execute('SELECT state FROM jobs WHERE job_id=?',(j.job_id,)).fetchone()[0]=='failed'
            assert db.execute('SELECT count(*) FROM attempts WHERE job_id=?',(j.job_id,)).fetchone()[0]==1
        assert len(sdk.messages.calls)==2 and not api.deliveries
        with sqlite3.connect(ledger.path) as db:
            assert db.execute('SELECT count(*) FROM cost_observations').fetchone()[0]==2
            assert db.execute('SELECT count(*) FROM cost_observations WHERE actual_micro IS NULL').fetchone()[0]==0
        if scenario=='semantic_repair':
            assert wf['status']=='APPROVAL_REQUIRED',wf
            from server_boundary.reasoning_review import apply
            client=owner_test_e2e._client(signing)
            transport=owner_test_e2e._transport(owner_test_e2e.load_route_config(config))
            apply(client,j,case,transport);apply(client,j,case,transport)
            from server_boundary.reasoning_review import validate,ReviewRequired
            from server_boundary.security import sign_payload
            proof_raw=(case/'reasoning_review'/(j.job_id+'.json')).read_bytes()
            envelope=json.loads(proof_raw)
            envelope['signature']='0'*64
            with pytest.raises(Exception):validate(case,j,json.dumps(envelope).encode(),client.b_verification_keys)
            for field,value in [('release','f'*40),('request_checksum','sha256:'+'0'*64),('candidate_sha256','sha256:'+'0'*64)]:
                payload=copy.deepcopy(json.loads(proof_raw)['payload']);payload[field]=value
                bad=sign_payload(payload,direction='b_to_a',payload_type='reasoning_review',key_id=bkey,secret=bsecret)
                with pytest.raises(ReviewRequired):validate(case,j,bad,client.b_verification_keys)
            assert len(sdk.messages.calls)==2
            publication=case_state.load_publication(case,verify_files=True)
            from pypdf import PdfReader
            assert len(PdfReader(case/next(a['filename'] for a in publication['artifacts'] if a['role']=='report_pdf')).pages)==1
            running.stop();service=server();running=start_network()
            assert owner_test_e2e.process_automated(case.name,OPERATOR,policy_version=policy.version,config_path=config)['recovered']
            assert len(sdk.messages.calls)==2
            commands=CaseCommandService(cases,AuditLog(tmp_path/'review-audit.jsonl'),trusted_admin_operator=OPERATOR,trusted_owner_max_user_id=OWNER)
            before=observe_case(case)
            commands.approve_and_request_test_owner_send(operator=OPERATOR,case_id=case.name,expected_state_token=before.state_token,expected_revision=before.revision or '',expected_artifact_sha256=before.artifact_sha256 or '')
            asyncio.run(intake._deliver_once(api,lambda *_:None));intake._last_attempt.clear()
            asyncio.run(intake._deliver_once(api,lambda *_:None));assert len(api.deliveries)==1

        else:
            assert wf['status'] in ({'BLOCKED','PRIVACY_REVIEW_REQUIRED'} if scenario=='semantic_privacy' else {'MANUAL_REVIEW'}),wf
            assert case_state.load_publication(case,verify_files=True) is None
            assert not tick()
        from server_boundary.protected_reasoning import ProtectedReasoning
        vault=ProtectedReasoning(tmp_path/'protected-reasoning')
        if scenario=='semantic_privacy':
            with pytest.raises(ValueError):vault.load(j)
        else:
            record=vault.load(j);assert record['privacy']=='PASS'
            stored=(vault.root/'evidence.sqlite3').read_bytes()
            assert record['raw_output'].encode() not in stored and record['original']['verdict']['diagnosis'].encode() not in stored
            # Restart/read retrieval cannot execute or change the failed signed job.
            assert ProtectedReasoning(tmp_path/'protected-reasoning').load(j)==record
        with sqlite3.connect(tmp_path/'b-jobs.sqlite3') as db:
            assert bytes(db.execute('SELECT signed_result FROM jobs WHERE job_id=?',(j.job_id,)).fetchone()[0])==original
        assert (history/'SENT').read_bytes()==b'preserved historical delivery'
        return
    if not scenario.startswith('success_'):
        assert wf['status']=='BLOCKED',wf
        assert len(sdk.messages.calls)==1,wf
        assert ledger.status()['reserved_micro']>0
        assert not tick() and len(sdk.messages.calls)==1
        assert not api.deliveries
        print('MANUAL_PILOT',scenario,'BLOCKED; one dispatch; uncertain reservation retained')
        return
    if auto:
        from v6.runtime_gate import read
        assert wf['status']=='AUTO_APPROVED',read(case)
        assert len(sdk.messages.calls)==2 and not api.deliveries
        asyncio.run(intake._deliver_once(api,lambda *_:None))
        assert len(api.deliveries)==1
        intake._last_attempt.clear()
        asyncio.run(intake._deliver_once(api,lambda *_:None))
        assert len(api.deliveries)==1 and not tick() and len(sdk.messages.calls)==2
        assert (history/'SENT').read_bytes()==b'preserved historical delivery'
        return
    assert wf['status']==('MANUAL_REVIEW' if v63 else 'APPROVAL_REQUIRED'),wf
    if v63:
        from v6.runtime_gate import read
        assert read(case)['financial']['ready'] is True,read(case)
        assert read(case)['reasons']==['crop_scenario_not_allowlisted'],read(case)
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
    # Exercise actual V6.3 source/privacy/PDF collection before existing manual delivery.
    from v6 import runtime_gate
    collected=runtime_gate.collect(case,lambda *_:{'ready':True,'reason':None,'approval_reference':'synthetic-only'})
    assert collected[6:8]==(1,True)
    decision=runtime_gate.close(case,cutoff_ns=0,excluded=(),financial_check=lambda *_:collected[5])
    assert decision['status']=='MANUAL_REVIEW'
    assert 'crop_scenario_not_allowlisted' in decision['reasons']
    assert 'durable_safety_evidence_invalid' not in decision['reasons']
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
