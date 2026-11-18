"""V6.4 disposable access, concurrency, privacy and ingress contracts."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import re
import sqlite3
import pytest
import client_access as access
import webhook_ingress
from test_dashboard_control_plane import dashboard_env, _login, _csrf
from test_webhook_ingress import _store, _client, _post, _message, FakeAPI, _prepare_business_sandbox


def make_store(tmp_path, now=lambda:1900000000):
    ingress = _store(tmp_path)
    store = access.AccessStore(ingress.path, now=now)
    store.migrate()
    return store


def issue(store, uid='123', quota=2, action='synthetic_action', **kwargs):
    return store.issue(actor='operator', action_id=action, target_id=uid, quota=quota,
                       activate_before=int(store.now())+300, expires=int(store.now())+3600, **kwargs)


def activate(store, invitation, uid='123', event='event'):
    return store.activate(event_key='max:'+hashlib.sha256(event.encode()).hexdigest(), uid=uid,
                          code_hash=hashlib.sha256(invitation['code'].encode()).hexdigest())


def test_invitation_lifecycle_no_plaintext_restart_and_migration(tmp_path):
    s=make_store(tmp_path); inv=issue(s)
    assert len(inv['code'])==32
    assert issue(s)['code'] is None
    assert inv['code'].encode() not in s.path.read_bytes()
    s.migrate()
    assert activate(s,inv,uid='124')=='activation_denied'
    assert activate(s,inv,event='valid')=='activated'
    assert activate(access.AccessStore(s.path,now=s.now),inv,event='valid')=='activated'
    assert activate(s,inv,event='replay')=='activation_denied'
    assert len(s.overview()['entitlements'])==1
    grant=s.overview()['entitlements'][0]
    s.revoke(grant['id'],kind='entitlement',actor='operator')
    assert not s.can_start('123')
    assert len(s.overview()['history'])==5
    with s.db(write=True) as db:
        with pytest.raises(sqlite3.IntegrityError):db.execute('DELETE FROM access_audit')


def test_expiry_rate_limit_and_invite_revocation(tmp_path):
    clock=[1900000000];s=make_store(tmp_path,now=lambda:clock[0]);inv=issue(s)
    for i in range(5):assert activate(s,dict(code='unknown'),event=str(i))=='activation_denied'
    assert activate(s,inv,event='limited')=='activation_denied'
    clock[0]+=901
    assert activate(s,inv,event='expired')=='activation_denied'
    inv2=issue(s,action='synthetic_second')
    s.revoke(inv2['id'],kind='invitation',actor='operator')
    assert activate(s,inv2,event='revoked')=='activation_denied'
    assert not s.can_start('123')


def test_concurrent_activation_quota_refund_unknown_restart_and_revoke(tmp_path):
    s=make_store(tmp_path);inv=issue(s)
    with ThreadPoolExecutor(max_workers=12) as pool:
        results=list(pool.map(lambda n:activate(s,inv,event=str(n)),range(12)))
    assert results.count('activated')==1
    def reserve(n):
        try:s.reserve('case_'+str(n),'123','a'*64);return True
        except access.AccessDenied:return False
    with ThreadPoolExecutor(max_workers=12) as pool:results=list(pool.map(reserve,range(12)))
    assert sum(results)==2
    first,second=s.overview()['admissions']
    cid=first['case_id'];s.reserve(cid,'123','a'*64)
    s.begin_execution(cid,'123','a'*64)
    restarted=access.AccessStore(s.path,now=s.now)
    assert restarted.overview()['entitlements'][0]['reserved']==2
    with pytest.raises(access.AccessDenied):restarted.release(cid,actor='operator')
    with pytest.raises(access.AccessDenied):restarted.reserve(cid,'124','a'*64)
    with pytest.raises(access.AccessDenied):restarted.reserve(cid,'123','b'*64)
    restarted.release(second['case_id'],actor='operator')
    assert restarted.can_start('123')
    restarted.reserve('replacement','123','c'*64)
    grant=restarted.overview()['entitlements'][0]
    restarted.revoke(grant['id'],kind='entitlement',actor='operator')
    assert not restarted.can_start('123')
    restarted.consume(cid,'123','a'*64);restarted.consume(cid,'123','a'*64)
    assert restarted.overview()['entitlements'][0]['used']==1
    assert len(restarted.overview()['admissions'])==3


def test_migration_is_explicit_atomic_and_preserves_ingress(tmp_path,monkeypatch):
    ingress=_store(tmp_path);s=access.AccessStore(ingress.path)
    with pytest.raises(access.AccessDenied):s.overview()
    with sqlite3.connect(ingress.path) as db:
        before=db.execute("SELECT name,sql FROM sqlite_master ORDER BY name").fetchall()
    monkeypatch.setattr(access,'SCHEMA',access.SCHEMA+['INVALID SQL'])
    with pytest.raises(sqlite3.Error):s.migrate()
    with sqlite3.connect(ingress.path) as db:
        assert before==db.execute("SELECT name,sql FROM sqlite_master ORDER BY name").fetchall()
    with sqlite3.connect(ingress.path) as db:
        assert db.execute('SELECT count(*) FROM ingress_events').fetchone()[0]==0


def test_dashboard_permissions_csrf_one_time_code_and_revoke(dashboard_env,monkeypatch):
    env=dashboard_env;client=env['client'];path=env['state']/'ingress.sqlite3'
    webhook_ingress.IngressStore(path).initialize()
    s=access.AccessStore(path,now=env['clock']);s.migrate()
    monkeypatch.setenv('AGROPIPE_CLIENT_ACCESS_ENABLED','1')
    assert client.get('/access',follow_redirects=False).status_code==303
    assert _login(client).status_code==303
    page=client.get('/access');assert page.status_code==200
    values=dict(target_id='123',quota='2',days='30',hours='24',form_time=str(int(env['clock']())),action_id='synthetic_action')
    assert client.post('/access/invitations',data=values).status_code==403
    values['csrf_token']=_csrf(client)
    response=client.post('/access/invitations',data=values)
    assert response.status_code==200,response.text
    code=re.search(r'<code>/activate ([A-Za-z0-9_-]+)</code>',response.text).group(1)
    assert code not in client.get('/access').text
    assert code not in client.post('/access/invitations',data=values).text
    assert len(s.overview()['invitations'])==1
    inv=s.overview()['invitations'][0]
    assert client.post('/access/revoke',data=dict(csrf_token=values['csrf_token'],kind='invitation',id=inv['id'])).status_code==200
    assert s.overview()['invitations'][0]['revoked_at']
    assert response.headers['cache-control']=='no-store'


def test_trusted_webhook_activation_redacted_duplicate_and_foreign_sender(tmp_path,monkeypatch):
    import bot
    cases=_prepare_business_sandbox(monkeypatch,tmp_path)
    ingress=_store(tmp_path);s=access.AccessStore(ingress.path);s.migrate();inv=issue(s)
    monkeypatch.setenv('AGROPIPE_CLIENT_ACCESS_ENABLED','1')
    monkeypatch.setenv('AGROPIPE_INGRESS_DB',str(ingress.path))
    monkeypatch.setenv('AGROPIPE_CASES_DIR',str(cases))
    api=FakeAPI();client=_client(ingress)
    body=_message('activation',user_id=123,text='/activate '+inv['code'])
    assert _post(client,body,secret='forged').status_code==401
    foreign=_message('foreign',user_id=124,text='/activate '+inv['code'])
    assert _post(client,foreign).status_code==200
    asyncio.run(bot.process_one_ingress_event(ingress,api))
    assert not s.can_start('124')
    for _ in range(3):assert _post(client,body).status_code==200
    while asyncio.run(bot.process_one_ingress_event(ingress,api)):pass
    assert s.can_start('123') and len(s.overview()['entitlements'])==1
    assert len(api.sent)==2
    for file in tmp_path.rglob('*'):
        if file.is_file(): assert inv['code'].encode() not in file.read_bytes(),file
    forged=_message('injected',user_id=123,text='hello');forged['_agroscan_access']='a'*64
    assert _post(client,forged).status_code==422
    assert not cases.exists() or not list(cases.glob('*/assembly.json'))


def test_access_expiry_preserves_admitted_case_and_refund_dispatch_race(tmp_path):
    clock=[1900000000];s=make_store(tmp_path,now=lambda:clock[0]);inv=issue(s)
    assert activate(s,inv)=='activated'
    s.reserve('admitted','123','a'*64)
    clock[0]+=3601
    assert not s.can_start('123')
    def execute():
        try:s.begin_execution('admitted','123','a'*64);return 'executing'
        except access.AccessDenied:return 'denied'
    def refund():
        try:s.release('admitted',actor='operator');return 'released'
        except access.AccessDenied:return 'denied'
    with ThreadPoolExecutor(max_workers=2) as pool:
        a=pool.submit(execute);b=pool.submit(refund);results=[a.result(),b.result()]
    assert results in (['executing','denied'],['denied','released'])
    state=s.overview()['admissions'][0]['state']
    if state=='EXECUTING':s.consume('admitted','123','a'*64)
    else:
        with pytest.raises(access.AccessDenied):s.reserve('admitted','123','a'*64)


def test_process_crash_rolls_back_uncommitted_access_transaction(tmp_path):
    import subprocess,sys
    s=make_store(tmp_path)
    result=subprocess.run([sys.executable,'-c',
        "import os,sys;from client_access import AccessStore; "
        "s=AccessStore(sys.argv[1]);c=s.db(write=True);db=c.__enter__();"
        "db.execute(\"INSERT INTO access_audit(actor,event,reference,created_at) VALUES('synthetic','UNCOMMITTED','x',1)\");"
        "os._exit(42)",str(s.path)])
    assert result.returncode==42
    assert not s.overview()['history']
    inv=issue(s)
    script="""import os,sys,hashlib
from client_access import AccessStore
s=AccessStore(sys.argv[1],now=lambda:1900000000)
s.activate(event_key='max:'+'a'*64,uid='123',code_hash=sys.argv[2])
os._exit(43)
"""
    result=subprocess.run([sys.executable,'-c',script,str(s.path),hashlib.sha256(inv['code'].encode()).hexdigest()])
    assert result.returncode==43
    assert access.AccessStore(s.path,now=s.now).can_start('123')
    assert s.activate(event_key='max:'+'a'*64,uid='123',code_hash=hashlib.sha256(inv['code'].encode()).hexdigest())=='activated'
    assert len(s.overview()['entitlements'])==1
