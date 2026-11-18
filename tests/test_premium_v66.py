"""V6.6 premium contracts; real local pixel engines, fake external services."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import pytest
import client_access as access
from test_client_access import make_store, issue, activate
from test_dashboard_control_plane import dashboard_env
from test_autonomous_e2e import run_signed_e2e
from test_v63_runtime import bound

@pytest.mark.parametrize('scenario',['success','restart','b_offline','provider_timeout','pdf_error','privacy','delivery_unknown','delivery_connect','revoked_after_admission','revoked_during_upload'])
def test_premium_signed_pipeline(tmp_path,monkeypatch,reasoning_keys,bound,scenario):
    run_signed_e2e(tmp_path,monkeypatch,reasoning_keys,bound,scenario,premium=True)


def test_premium_migration_unlimited_revoke_and_retained_history(tmp_path,monkeypatch):
    monkeypatch.setenv('AGROPIPE_V66_PREMIUM','1')
    clock=[1900000000];s=make_store(tmp_path,now=lambda:clock[0])
    legacy=issue(s);assert activate(s,legacy)=='activated'
    s.reserve('legacy','123','b'*64)
    before=s.overview();s.migrate_premium();s.migrate_premium();s.migrate()
    after=s.overview()
    assert before['history']==after['history'] and before['admissions']==after['admissions']
    inv=issue(s,uid='124',action='premium_issue',mode='premium_unlimited')
    assert activate(s,inv,uid='123',event='foreign')=='activation_denied'
    assert activate(s,inv,uid='124',event='premium')=='activated'
    def reserve(n):s.reserve('premium_'+str(n),'124','a'*64)
    with ThreadPoolExecutor(max_workers=8) as pool:list(pool.map(reserve,range(100)))
    grant=next(g for g in s.overview()['entitlements'] if g['mode']=='premium_unlimited')
    assert grant['reserved']==100 and grant['remaining'] is None
    assert s.check_case('premium_0','124','a'*64)
    s.begin_execution('premium_0','124','a'*64)
    s.revoke(grant['id'],kind='entitlement',actor='operator')
    assert not s.check_case('premium_0','124','a'*64) and not s.can_start('124')
    with pytest.raises(access.AccessDenied):s.begin_execution('premium_1','124','a'*64)
    # An already acknowledged external delivery must still be accounted for.
    s.consume('premium_0','124','a'*64);s.consume('premium_0','124','a'*64)
    assert len(s.overview()['admissions'])==101
    assert next(g for g in s.overview()['entitlements'] if g['id']==grant['id'])['used']==1
    assert s.check_case('legacy','123','b'*64)


def test_premium_expiry_and_feature_disable_fail_closed(tmp_path,monkeypatch):
    clock=[1900000000];s=make_store(tmp_path,now=lambda:clock[0]);s.migrate_premium()
    with pytest.raises(access.AccessDenied):issue(s,mode='premium_unlimited')
    monkeypatch.setenv('AGROPIPE_V66_PREMIUM','1')
    inv=issue(s,mode='premium_unlimited');assert activate(s,inv)=='activated'
    s.reserve('premium','123','a'*64)
    monkeypatch.setenv('AGROPIPE_V66_PREMIUM','0')
    assert not s.can_start('123') and not s.check_case('premium','123','a'*64)
    monkeypatch.setenv('AGROPIPE_V66_PREMIUM','1');clock[0]+=3601
    assert not s.can_start('123') and not s.check_case('premium','123','a'*64)
    assert len(s.overview()['admissions'])==1


def test_two_users_and_repeat_premium_submission(tmp_path,monkeypatch,reasoning_keys,bound):
    import intake,bot,owner_workflow
    from test_webhook_ingress import _message,_callback
    h=run_signed_e2e(tmp_path,monkeypatch,reasoning_keys,bound,'success',premium=True)
    s=h['access'];api=h['api'];submit=h['submit']
    inv=issue(s,uid='124',action='second_premium',mode='premium_unlimited')
    submit(_message('activate-second',user_id=124,text='/activate '+inv['code']))
    original_send=api.send_file
    async def send_file(uid,token,text=''):
        if uid==123:return await original_send(uid,token,text)
        assert uid==124;api.deliveries.append((uid,token));return {'message':{'body':{'mid':'second-client-receipt'}}}
    monkeypatch.setattr(api,'send_file',send_file)
    h['sdk'].messages.outcomes.extend(h['outcomes']*2)
    for uid in (123,124):
        submit(_message('materials-'+str(uid),user_id=uid,text=h['description'],attachments=[{'type':'image','payload':{'url':f'https://invalid/{i}'}} for i in range(4)]),True)
        callback=_callback('submit-'+str(uid));callback['callback'].update(payload=bot.SUBMIT_PAYLOAD,user={'user_id':uid});submit(callback,True)
    assert len(list(h['cases_root'].glob('*/assembly.json')))==3
    async def concurrent_workers():
        args=dict(policy=h['policy'],activation=h['activation'],owner_user_id=h['OWNER'] if 'OWNER' in h else 900000099,release=h['RELEASE'] if 'RELEASE' in h else 'a'*40)
        from test_owner_workflow import OWNER,RELEASE
        args.update(owner_user_id=OWNER,release=RELEASE)
        return await asyncio.gather(*(owner_workflow.run_owner_workflow_once(api,**args) for _ in range(2)))
    asyncio.run(concurrent_workers());h['tick']()
    asyncio.run(intake._deliver_once(api,lambda *a:None));h['tick']()
    assert len(api.deliveries)==3 and h['provider'].calls==6
    grants=s.overview()['entitlements']
    assert sorted(g['used'] for g in grants)==[1,2]
    assert all(g['remaining'] is None for g in grants)


def test_service_alerts_are_durable_and_sla_is_observed(tmp_path,monkeypatch):
    import json,autonomous,owner_test_e2e
    from types import SimpleNamespace
    from datetime import datetime,timezone
    from test_autonomous_faults import API
    from test_webhook_ingress import _client,_post,_message
    monkeypatch.setenv('AGROPIPE_V66_PREMIUM','1')
    monkeypatch.setenv('AGROPIPE_CLIENT_ACCESS_ENABLED','1')
    state=tmp_path/'state';state.mkdir();s=make_store(state)
    monkeypatch.setenv('AGROPIPE_INGRESS_DB',str(s.path));monkeypatch.setenv('AGROPIPE_STATE_DIR',str(state))
    import webhook_ingress
    ingress=webhook_ingress.IngressStore(s.path)
    assert _post(_client(ingress),_message('pending')).status_code==200
    with s.db(write=True) as db:db.execute('UPDATE ingress_events SET durable_accepted_at=?',(datetime.fromtimestamp(1,timezone.utc).isoformat(),))
    monkeypatch.setattr(owner_test_e2e,'load_route_config',lambda p:None)
    health={'hold':True}
    class Transport:
        def health_status(self,endpoint):
            if not health['hold']:return {'status':'ready'}
            return {'status':'not_ready','deployment':{'financial_hold':'token_cost_bound_unverified'},'pilot_budget':{'spent_micro':5996715,'reserved_micro':0}}
    monkeypatch.setattr(owner_test_e2e,'_transport',lambda c:Transport())
    policy=SimpleNamespace(route_config=tmp_path/'route',state_dir=state,cases_root=tmp_path/'cases')
    api=API()
    asyncio.run(autonomous.maintain(api,policy,900000099))
    assert len(api.calls)==3 # financial stop, SLA, daily summary
    observation=state/'workflow_financial_observation.json'
    row=json.loads(observation.read_bytes());row['observed_at']=0;observation.write_text(json.dumps(row))
    asyncio.run(autonomous.maintain(api,policy,900000099));assert len(api.calls)==3
    assert any('5996715' in text and 'not_ready' in text for _,text in api.calls)
    for hold in (False,True):
        health['hold']=hold;observation.write_text(json.dumps(dict(observed_at=0)))
        asyncio.run(autonomous.maintain(api,policy,900000099))
    assert len(api.calls)==4 # same incident deduped; a new outage alerts again


def test_premium_dashboard_issue_without_numeric_quota(dashboard_env,monkeypatch):
    import re,webhook_ingress
    from test_dashboard_control_plane import _login,_csrf
    env=dashboard_env;client=env['client'];path=env['state']/'ingress.sqlite3'
    webhook_ingress.IngressStore(path).initialize();s=access.AccessStore(path,now=env['clock']);s.migrate_premium()
    monkeypatch.setenv('AGROPIPE_CLIENT_ACCESS_ENABLED','1');monkeypatch.setenv('AGROPIPE_V66_PREMIUM','1')
    assert _login(client).status_code==303
    values=dict(target_id='123',quota='',mode='premium_unlimited',days='30',hours='24',form_time=str(int(env['clock']())),action_id='premium_dashboard')
    assert client.post('/access/invitations',data=values).status_code==403
    values['csrf_token']=_csrf(client)
    response=client.post('/access/invitations',data=values);assert response.status_code==200,response.text
    code=re.search(r'<code>/activate ([A-Za-z0-9_-]+)</code>',response.text).group(1)
    assert code not in client.get('/access').text
    assert s.overview()['invitations'][0]['mode']=='premium_unlimited'


def test_premium_migration_failure_rolls_back(tmp_path):
    import sqlite3
    s=make_store(tmp_path)
    with s.db(write=True) as db:db.execute("ALTER TABLE access_entitlements ADD COLUMN mode TEXT DEFAULT 'quota'")
    with pytest.raises(sqlite3.OperationalError):s.migrate_premium()
    with s.db() as db:
        assert db.execute('SELECT version FROM access_schema').fetchone()[0]==1
        assert 'mode' not in [r[1] for r in db.execute('PRAGMA table_info(access_invites)')]


def test_delivery_rechecks_access_after_attachment_wait(monkeypatch):
    import intake,httpx
    calls=[];checks=[]
    class API:
        async def send_file(self,*a,**k):
            calls.append(1)
            raise httpx.HTTPStatusError('pending',request=httpx.Request('POST','https://invalid'),response=httpx.Response(400))
    monkeypatch.setattr(intake,'_is_attachment_not_ready',lambda e:True)
    monkeypatch.setattr(intake,'ATTACHMENT_READY_RETRY_DELAYS',[0])
    def guard():
        checks.append(1)
        if len(checks)==2:raise access.AccessDenied('revoked')
    with pytest.raises(access.AccessDenied):asyncio.run(intake._send_file_when_ready(API(),123,'fake','test',lambda *a:None,before_send=guard))
    assert len(calls)==1 and len(checks)==2
