"""Run explicitly with both repository-pinned optional SDKs; never importorskip."""
import dataclasses
import importlib.metadata
import json
from pathlib import Path
import socket
import threading
import time

import pytest
import httpx2 as httpx
from harness import NativeHTTP, KEY, ROOT, fixture, sanitized, COUNTS
from test_openai_provider import _extraction_case, _reasoning_case, _assert_strict_objects
from llm_execution import LLMExecutor, RetryPolicy
from llm_execution.contracts import GenerationRequirements
from llm_execution.stages import build_request, hydrate_request
from llm_execution.evidence import prepare_execution, digest
from llm_execution.openai_provider import OpenAIProvider, OpenAIProviderConfig, StageGeneration, structured_output_schema
from llm_execution.anthropic_provider import AnthropicProvider, AnthropicProviderConfig, AnthropicStageGeneration


def setup(tmp_path,monkeypatch,provider,stage='extraction',**http_options):
    case=(_extraction_case if stage=='extraction' else _reasoning_case)(tmp_path,'PRIVATE_FILENAME_SENTINEL')
    request=build_request(stage,case,generation=GenerationRequirements(max_output_tokens=14000,timeout_seconds=5,temperature=0.0))
    inputs=hydrate_request(request,case)
    config=dict(api_key=KEY,model='openai-test-model' if provider=='openai' else 'claude-test-model',
        timeout_seconds=4,max_output_tokens=16000,sdk_margin_seconds=1)
    if provider=='openai':
        adapter=OpenAIProvider(OpenAIProviderConfig(**config,image_detail='high',stage_generation={
            'extraction':StageGeneration(12000,'low'),'reasoning':StageGeneration(16000,'high')}))
    else:
        adapter=AnthropicProvider(AnthropicProviderConfig(**config,stage_generation={
            'extraction':AnthropicStageGeneration(12000,'low'),'reasoning':AnthropicStageGeneration(16000,'high')}))
    http=NativeHTTP(monkeypatch,provider,**{'body':fixture(provider,stage),**http_options})
    return case,request,inputs,adapter,http


@pytest.mark.parametrize('provider',['openai','anthropic'])
@pytest.mark.parametrize('stage',['extraction','reasoning'])
def test_O1_O9_O12_O20_A1_A6_A15_X1_native_wire(tmp_path,monkeypatch,provider,stage):
    case,request,inputs,adapter,http=setup(tmp_path,monkeypatch,provider,stage)
    try:
        plan=prepare_execution(adapter,request,inputs,RetryPolicy())
        rows=[]
        result=LLMExecutor(adapter,prepared_plan=plan,telemetry_sink=rows.append).execute(request,case)
        assert result.status.value=='success'
        assert rows[-1].structural==rows[-1].semantic=='passed'
        assert len(http.requests)==1
        capture=http.requests[0]; body=capture['body']; p=plan.profile
        assert capture['method']=='POST' and capture['content_type'].startswith('application/json')
        assert capture['path']==('/v1/responses' if provider=='openai' else '/v1/messages')
        assert capture['auth_present']
        assert body['model']==p.configured_model
        cap='max_output_tokens' if provider=='openai' else 'max_tokens'
        assert p.requested_max_output_tokens==14000
        assert p.configured_max_output_tokens==(12000 if stage=='extraction' else 16000)
        assert body[cap]==p.effective_max_output_tokens==min(14000,p.configured_max_output_tokens)
        assert all(t==p.sdk_timeout_seconds==3 for t in capture['timeout'].values())
        assert p.effective_temperature is None and 'temperature' not in body
        assert p.requested_temperature==0.0
        assert p.sdk_installed_version==p.sdk_version==importlib.metadata.version(provider)
        assert p.client_mode=='native' and p.sdk_max_retries==0
        assert rows[-1].execution_profile_sha256==p.sha256
        assert rows[-1].provider_http_request_id=='req_native'
        assert rows[-1].provider_response_id==('resp_native' if provider=='openai' else 'msg_native')
        content=body['input'][0]['content'] if provider=='openai' else body['messages'][0]['content']
        assert body['instructions' if provider=='openai' else 'system']==inputs.prompt_text
        for item,artifact in zip(content,inputs.artifacts):
            assert item['text'].startswith(f'<artifact role="{artifact.role}"')
            assert artifact.content.decode() in item['text']
        labels=[x['text'] for x in content if 'text' in x and x['text'].startswith('<image position=')]
        assert labels==[f'<image position="{m.position}" file="{Path(m.relative_path).name}">' for m in inputs.ordered_media]
        images=[x for x in content if x['type'] in ('input_image','image')]
        assert len(images)==len(inputs.ordered_media)
        assert len(content)==len(inputs.artifacts)+2*len(inputs.ordered_media)
        assert all(x['type'] in ('input_text','input_image','text','image') for x in content)
        assert str(case) not in json.dumps(body) and 'voice.txt' not in json.dumps(body)
        import base64
        for image,media in zip(images,inputs.ordered_media):
            if provider=='openai':
                assert image['detail']==p.image_detail=='high'
                data=image['image_url'].removeprefix('data:image/jpeg;base64,')
            else:
                assert image['source']['media_type']=='image/jpeg' and image['source']['type']=='base64'
                data=image['source']['data']
            assert base64.b64decode(data)==media.content
        assert p.reasoning_effort==('low' if stage=='extraction' else 'high')
        if provider=='openai':
            fmt=body['text']['format']
            assert fmt['type']=='json_schema' and fmt['strict'] is True
            assert fmt['schema']==structured_output_schema(stage)
            _assert_strict_objects(fmt['schema'])
            assert digest(fmt['schema'])==p.output_schema_sha256
            assert body['reasoning']['effort']==p.reasoning_effort
            assert body['store']==p.store is False and body['stream']==p.stream is False
            assert body['truncation']==p.truncation=='disabled'
        else:
            from artifact_contracts import ExtractionV2,ReasoningV2
            assert digest((ExtractionV2 if stage=='extraction' else ReasoningV2).model_json_schema(by_alias=True))==p.output_schema_sha256
            assert body['thinking']=={'type':'adaptive'} and p.reasoning_mode=='adaptive'
            assert body['output_config']['effort']==p.reasoning_effort
            assert capture['version']=='2023-06-01'
            assert body.get('stream',False)==p.stream is False
        serialized=json.dumps([r.model_dump(mode='json') for r in rows])
        for sentinel in (KEY,str(case),'PRIVATE_FILENAME_SENTINEL','HIDDEN_REASONING_SENTINEL'):
            assert sentinel not in serialized
        snap=sanitized(capture)
        # Missing fixtures are native RED evidence, then reviewed/frozen after capture.
        assert snap==json.loads((ROOT/'snapshots'/f'{provider}-{stage}.json').read_text())
    finally: http.close()


@pytest.mark.parametrize('provider',['openai','anthropic'])
@pytest.mark.parametrize('status',[400,401,403,404,429,500,502,503])
def test_O10_O15_O17_A10_A12_errors_single_request(tmp_path,monkeypatch,provider,status):
    _,request,inputs,adapter,http=setup(tmp_path,monkeypatch,provider,body=fixture(provider,str(status)),status=status)
    try:
        response=adapter.execute(request,inputs)
        expected='safe_retryable' if status==429 else 'ambiguous' if status>=500 else 'terminal'
        assert response.execution_disposition.value==expected
        assert len(http.requests)==1
        assert response.sanitized_response['provider_request_id']=='req_native'
        assert 'REJECTED_TEXT_SENTINEL' not in response.model_dump_json()
        assert response.output_text is None
    finally: http.close()


@pytest.mark.parametrize('provider,kind,status',[('openai','refusal','refusal'),('openai','incomplete','truncated'),('anthropic','thinking','success'),('anthropic','max_tokens','truncated')])
def test_O13_O14_A7_A8_native_variants(tmp_path,monkeypatch,provider,kind,status):
    _,request,inputs,adapter,http=setup(tmp_path,monkeypatch,provider,body=fixture(provider,kind))
    try:
        response=adapter.execute(request,inputs)
        assert response.status.value==status
        assert 'HIDDEN_REASONING_SENTINEL' not in response.model_dump_json()
        assert 'REJECTED_TEXT_SENTINEL' not in response.model_dump_json()
        assert response.usage.canonical.output_total_tokens==80
        if kind=='thinking': assert json.loads(response.output_text)==json.loads(fixture(provider,'extraction')['content'][0]['text'])
    finally: http.close()


@pytest.mark.parametrize('provider',['openai','anthropic'])
@pytest.mark.parametrize('missing',['none','request','response','details'])
def test_O18_O19_A9_A14_ids_usage(tmp_path,monkeypatch,provider,missing):
    body=fixture(provider,'extraction')
    if missing=='response': body.pop('id')
    if missing=='details':
        for name in ('input_tokens_details','output_tokens_details','cache_read_input_tokens','cache_creation_input_tokens'):
            body['usage'].pop(name,None)
    _,request,inputs,adapter,http=setup(tmp_path,monkeypatch,provider,body=body,headers=missing!='request')
    try:
        response=adapter.execute(request,inputs)
        metadata=response.sanitized_response
        assert metadata.get('provider_request_id')==('req_native' if missing!='request' else None)
        assert metadata.get('provider_response_id')==(body.get('id'))
        usage=response.usage.canonical
        assert usage.output_total_tokens==80
        if provider=='openai':
            assert usage.input_total_tokens==120
            assert usage.input_uncached_tokens==(100 if missing!='details' else None)
            assert usage.output_reasoning_tokens==(30 if missing!='details' else None)
            assert usage.output_visible_tokens==(50 if missing!='details' else None)
        else:
            assert usage.input_uncached_tokens==120
            assert usage.input_total_tokens==(150 if missing!='details' else None)
            assert usage.input_cache_write_tokens==(10 if missing!='details' else None)
        assert usage.input_cache_read_tokens==(20 if missing!='details' else None)
    finally: http.close()


@pytest.mark.parametrize('provider',['openai','anthropic'])
def test_X6_non_loopback_rejected(tmp_path,monkeypatch,provider):
    _,request,inputs,adapter,http=setup(tmp_path,monkeypatch,provider)
    try:
        client=adapter._client_for_request(3)
        # MockTransport cannot contact this host even in the RED/mutation case.
        adapter._client=client.with_options(base_url='https://external.invalid/v1/')
        response=adapter.execute(request,inputs)
        assert response.status.value!='success'
        assert http.requests==[]
        with pytest.raises(RuntimeError,match='non-loopback'):
            socket.getaddrinfo('external.invalid',443)
    finally: http.close()


@pytest.mark.parametrize('provider',['openai','anthropic'])
def test_O21_A16_version_drift_readiness_guard(tmp_path,monkeypatch,provider):
    from types import SimpleNamespace
    from server_boundary import b_service
    _,request,inputs,adapter,http=setup(tmp_path,monkeypatch,provider)
    try:
        pin='3.8.0' if provider=='openai' else '1.6.0'
        check=getattr(b_service,f'_validate_{provider}_config')
        config=SimpleNamespace(provider_config=adapter.config)
        check(config)
        profile=prepare_execution(adapter,request,inputs,RetryPolicy()).profile
        assert profile.sdk_installed_version==pin
        monkeypatch.setattr(importlib.metadata,'version',lambda name:'0.0.0-drift')
        with pytest.raises(RuntimeError,match='version'):
            check(config)
        assert prepare_execution(adapter,request,inputs,RetryPolicy()).profile.sha256!=profile.sha256
        assert http.requests==[] and adapter.calls==0
    finally: http.close()


@pytest.mark.parametrize('provider',['openai','anthropic'])
@pytest.mark.parametrize('kind',['timeout','connection'])
def test_O11_A13_native_transport_exceptions(tmp_path,monkeypatch,provider,kind):
    def error(request):
        raise (httpx.ReadTimeout if kind=='timeout' else httpx.ConnectError)('REJECTED_TEXT_SENTINEL',request=request)
    _,request,inputs,adapter,http=setup(tmp_path,monkeypatch,provider,handler=error)
    try:
        response=adapter.execute(request,inputs)
        assert response.execution_disposition.value=='ambiguous'
        assert response.error_category==('ambiguous_provider_timeout' if kind=='timeout' else 'ambiguous_connection_failure')
        assert response.sanitized_response['exception_type']==('APITimeoutError' if kind=='timeout' else 'APIConnectionError')
        assert len(http.requests)==1
        assert 'REJECTED_TEXT_SENTINEL' not in response.model_dump_json()
    finally: http.close()


@pytest.mark.parametrize('provider',['openai','anthropic'])
def test_O11_A13_real_loopback_delayed_read_timeout(tmp_path,monkeypatch,provider):
    from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
    from harness import require_local
    accepted=[]
    release=threading.Event()
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']))
            accepted.append(self.path)
            COUNTS[provider]+=1
            release.wait(3)
            self.send_response(200);self.end_headers()
        def log_message(self,*args): pass
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    _,request,inputs,adapter,mock=setup(tmp_path,monkeypatch,provider)
    # Warm the real SDK without dispatch, then replace only its HTTP transport.
    native=adapter._client_for_request(3)
    local=httpx.Client(trust_env=False,event_hooks={'request':[require_local]})
    adapter._client=native.with_options(base_url=f'http://127.0.0.1:{server.server_port}'+('/v1/' if provider=='openai' else '/'),http_client=local)
    adapter.config=dataclasses.replace(adapter.config,timeout_seconds=1,sdk_margin_seconds=0.9)
    try:
        response=adapter.execute(request,inputs)
        assert response.error_category=='ambiguous_provider_timeout'
        assert response.sanitized_response['exception_type']=='APITimeoutError'
        assert len(accepted)==1
    finally:
        release.set();server.shutdown();server.server_close();thread.join(2)
        local.close();mock.close()


@pytest.mark.parametrize('provider',['openai','anthropic'])
def test_O11_X4_native_late_durable_evidence_no_reexecution(tmp_path,monkeypatch,provider):
    from server_boundary.durable_store import SQLiteBJobStore,BJobState
    from server_boundary.server_b import ServerBService
    from test_server_boundary import _components,_create_cleared_job,_extraction_case as bc,A_KEY_ID,A_SECRET,B_KEY_ID,B_SECRET
    release,observed=threading.Event(),threading.Event()
    def delayed(request):
        assert release.wait(3)
        return httpx.Response(200,json=fixture(provider,'extraction'),headers={'x-request-id':'req_native','request-id':'req_native'},request=request)
    _,_,_,adapter,http=setup(tmp_path/'adapter',monkeypatch,provider,handler=delayed)
    adapter._client_for_request(3)
    adapter.config=dataclasses.replace(adapter.config,timeout_seconds=0.1,sdk_margin_seconds=0)
    case=bc(tmp_path);client,_,_=_components(tmp_path)
    job=_create_cleared_job(client,build_request('extraction',case),case)
    db=SQLiteBJobStore(tmp_path/'jobs.sqlite')
    service=ServerBService(a_verification_keys={A_KEY_ID:A_SECRET},signing_key_id=B_KEY_ID,signing_secret=B_SECRET,
        temporary_root=tmp_path/'temporary',state_store=db,provider=adapter)
    original=db.save_telemetry
    def save(row):
        original(row)
        if row.phase=='late': observed.set()
    db.save_telemetry=save
    try:
        raw=service.handle(client.serialize_job(job))
        assert db.get(job.job_id).state==BJobState.AMBIGUOUS
        release.set();assert observed.wait(3)
        late=db.read_telemetry(job.job_id)[0]
        assert late.phase=='late' and late.disposition=='ambiguous'
        assert late.usage.output_total_tokens==80
        assert late.provider_http_request_id=='req_native'
        assert late.provider_response_id in ('resp_native','msg_native')
        assert not list(service.temporary_root.iterdir())
        assert not (case/'extraction.json').exists()
        assert service.handle(client.serialize_job(job))==raw
        assert len(http.requests)==adapter.calls==1
        assert db.get(job.job_id).signed_result==raw
    finally: release.set();http.close()


@pytest.mark.parametrize('provider',['openai','anthropic'])
def test_X1_native_object_boundary_and_X2_A_sdk_free(tmp_path,monkeypatch,provider):
    _,request,inputs,adapter,http=setup(tmp_path,monkeypatch,provider)
    seen=[]
    original=type(adapter)._normalize_response
    def normalize(self,response,image_count):
        seen.append(type(response).__module__)
        assert type(response).__module__.startswith(provider+'.types.')
        return original(self,response,image_count)
    monkeypatch.setattr(type(adapter),'_normalize_response',normalize)
    try:
        response=adapter.execute(request,inputs)
        assert seen
        def check(value):
            assert not type(value).__module__.startswith((provider+'.','httpx2.'))
            if isinstance(value,dict):
                for v in value.values(): check(v)
            elif isinstance(value,(list,tuple)):
                for v in value: check(v)
        check(response.sanitized_response)
        assert type(response.output_text) is str
        assert type(response.usage).__module__=='llm_execution.usage'
        check(response.model_dump(mode='json'))
        import subprocess,sys
        script='import sys; import owner_test_e2e, server_boundary.server_a; assert "openai" not in sys.modules and "anthropic" not in sys.modules'
        subprocess.run([sys.executable,'-B','-c',script],check=True,capture_output=True)
    finally: http.close()


@pytest.mark.parametrize('provider',['openai','anthropic'])
def test_O19_A9_usage_bearing_native_http_error(tmp_path,monkeypatch,provider):
    body=fixture(provider,'429');body['usage']=fixture(provider,'extraction')['usage']
    _,request,inputs,adapter,http=setup(tmp_path,monkeypatch,provider,body=body,status=429)
    try:
        response=adapter.execute(request,inputs)
        assert response.execution_disposition.value=='ambiguous'
        assert response.usage.canonical.output_total_tokens==80
        assert len(http.requests)==1
    finally: http.close()


def test_sanitized_snapshots_remove_private_sentinels():
    from harness import sanitized
    for provider in ('openai','anthropic'):
        for stage in ('extraction','reasoning'):
            snapshot=json.loads((ROOT/'snapshots'/f'{provider}-{stage}.json').read_text())
            data=json.dumps(snapshot)
            for sentinel in (KEY,'Authorization','Bearer ','PRIVATE_FILENAME_SENTINEL','HIDDEN_REASONING_SENTINEL','REJECTED_TEXT_SENTINEL','voice.txt','raw_audio','55.7558','/Users/'):
                assert sentinel not in data
            content=snapshot['body'].get('input',snapshot['body'].get('messages'))[0]['content']
            text=next(x for x in content if 'text' in x)
            text['text']='<artifact role="intake" media_type="text/plain">PRIVATE_FILENAME_SENTINEL 55.7558 REJECTED_TEXT_SENTINEL</artifact>'
            assert '55.7558' not in json.dumps(sanitized(snapshot))


def test_X5_native_R06_roundtrip_signed_binding(tmp_path,monkeypatch):
    from server_boundary.first_case_budget import BudgetStop
    from server_boundary.routes import RouteStore
    from server_boundary.b_routes import BoundRoute,describe_route,profile_examples
    from server_boundary.server_a import ServerAClient
    from server_boundary.server_b import ServerBService
    from server_boundary.store import AJobStore
    from server_boundary.durable_store import SQLiteBJobStore
    from test_server_boundary import _extraction_case as bc,_create_cleared_job,A_KEY_ID,A_SECRET,B_KEY_ID,B_SECRET
    adapters=[];transports=[]
    for provider in ('openai','anthropic'):
        _,_,_,adapter,http=setup(tmp_path/provider,monkeypatch,provider)
        adapters.append(adapter);transports.append(http)
    release='a'*40
    examples=profile_examples({'extraction':GenerationRequirements(),'reasoning':GenerationRequirements()})
    routes=[describe_route(f'route-{i}',f'profile-{i}',a,examples,release=release) for i,a in enumerate(adapters)]
    bindings={r.route_id:BoundRoute(r,a,True) for r,a in zip(routes,adapters)}
    store=RouteStore(tmp_path/'routes.sqlite')
    for route in routes: store.install(route)
    ready=lambda r:bindings[r.route_id].verify(release=release,database_schema=2)
    client=ServerAClient(signing_key_id=A_KEY_ID,signing_secret=A_SECRET,b_verification_keys={B_KEY_ID:B_SECRET},route_store=store,authorized_routes=routes)
    service=ServerBService(a_verification_keys={A_KEY_ID:A_SECRET},signing_key_id=B_KEY_ID,signing_secret=B_SECRET,
        temporary_root=tmp_path/'temporary',state_store=SQLiteBJobStore(tmp_path/'jobs.sqlite'),routes=bindings,release=release)
    try:
        saved=[]
        for sequence,i in enumerate((0,1,0)):
            store.switch(routes[i].route_id,readiness=ready,release=release)
            case=bc(tmp_path,f'case_{sequence}')
            job=_create_cleared_job(client,build_request('extraction',case),case)
            if i == 1:
                # This legacy R06 fixture has no pilot ledger/authorization.
                # Current Anthropic admission must reject it before any SDK call.
                with pytest.raises(BudgetStop, match='no authorized budget identity'):
                    service.handle(client.serialize_job(job))
                assert len(transports[1].requests) == 0
                assert service.state_store.get(job.job_id) is None
                continue
            raw=service.handle(client.serialize_job(job));client.accept_result(raw,case)
            assert AJobStore(case).accepted_result(job.job_id).route==job.route==routes[i].binding('extraction')
            row=service.state_store.read_telemetry(job.job_id)[0]
            assert row.profile.client_mode=='native'
            assert row.profile.sdk_installed_version==importlib.metadata.version(adapters[i].provider_name)
            assert row.execution_profile_sha256==job.route.execution_profile_sha256
            saved.append((job,raw))
        for job,raw in saved:
            assert service.handle(client.serialize_job(job))==raw
        assert [len(h.requests) for h in transports]==[2,0]
    finally:
        for h in transports: h.close()


@pytest.mark.parametrize('tier,expected', [
    ('default', '.002048'), ('priority', '.004096'), ('fast', '.004096'),
    (None, None), ('auto', None), ('flex', None),
])
def test_COST_P17_P18_native_tier_to_pricing(tmp_path, monkeypatch, tier, expected):
    from decimal import Decimal
    from llm_execution.providers import ProviderResponse
    from llm_execution.evidence import parse_telemetry
    from llm_execution.usage import Pricing, estimate
    body = fixture('openai', 'extraction')
    if tier is not None:
        body['service_tier'] = tier
    body['usage']['input_tokens_details']['cache_write_tokens'] = 40
    case, request, inputs, adapter, http = setup(tmp_path, monkeypatch, 'openai', body=body)
    try:
        rows = []
        result = LLMExecutor(adapter, telemetry_sink=rows.append).execute(request, case)
        assert result.status.value == 'success'
        response = ProviderResponse.model_validate_json(
            next((case/'llm_attempts').rglob('provider_response.json')).read_bytes())
        telemetry = parse_telemetry(rows[-1].model_dump_json())
        assert response.actual_service_tier == telemetry.actual_service_tier == tier
        assert response.requested_service_tier is None and telemetry.requested_service_tier is None
        assert len(http.requests) == 1 and 'service_tier' not in http.requests[0]['body']
        # Synthetic fixture model, with the reviewed rate card applied explicitly.
        path = ROOT.parents[1]/'config/pricing/openai-gpt-5.6-sol-20261007.json'
        pricing = Pricing.model_validate_json(path.read_bytes()).model_copy(
            update={'model': adapter.model_name})
        cost = estimate(telemetry.usage, pricing, provider='openai', model=adapter.model_name,
                        requested_service_tier=telemetry.requested_service_tier,
                        actual_service_tier=telemetry.actual_service_tier,
                        regional_processing=False)
        assert cost.amount == (Decimal(expected) if expected else None)
        assert cost.completeness == ('COMPLETE' if expected else 'PARTIAL')
        assert telemetry.usage.input_cache_write_tokens == 40
        assert telemetry.usage.output_reasoning_tokens == 30
    finally:
        http.close()


# Reuse the existing production ledger fixture; never touch a live database.
from test_openai_financial import live, ledger

def test_openai_financial_native_count_and_settlement(live,tmp_path,monkeypatch):
    from test_openai_financial import claim,payload
    from server_boundary.openai_financial import OpenAIPilotClient,MODEL
    from harness import NativeHTTP,KEY
    from openai import OpenAI
    seen=[]
    def handler(request):
        seen.append(request.url.path)
        if request.url.path.endswith('/input_tokens'):
            return httpx.Response(200,json={'object':'response.input_tokens','input_tokens':120},request=request)
        value=fixture('openai','extraction');value['model']=MODEL;value['service_tier']='default'
        value['usage']['input_tokens_details']['cache_write_tokens']=0
        return httpx.Response(200,json=value,request=request)
    wire=NativeHTTP(monkeypatch,'openai',handler=handler)
    import openai
    sdk=openai.OpenAI(api_key=KEY,max_retries=0)
    j=claim(live);gate=OpenAIPilotClient(sdk,live,j)
    try:
        gate.create(**payload());gate.finish(True)
        assert seen==['/v1/responses/input_tokens','/v1/responses']
        assert wire.requests[1]['body']['service_tier']=='default'
        assert live.status()['reserved_micro']>0
        with pytest.raises(ValueError):gate.create(**payload())
        assert len(seen)==2
    finally:wire.close()
