from concurrent.futures import ThreadPoolExecutor
import client_access as access
from test_client_access import make_store,issue,activate


def test_ten_active_users_atomic_and_revoke_frees_slot(tmp_path,monkeypatch):
    monkeypatch.setenv('AGROPIPE_V66_PREMIUM','1')
    clock=[1900000000];s=make_store(tmp_path,now=lambda:clock[0]);s.migrate_premium()
    invites=[issue(s,uid=str(1000+i),action='beta_invite_'+str(i),mode='premium_unlimited') for i in range(11)]
    def claim(i):return activate(s,invites[i],uid=str(1000+i),event='beta_'+str(i))
    with ThreadPoolExecutor(max_workers=11) as pool:results=list(pool.map(claim,range(11)))
    assert results.count('activated')==10
    loser=results.index('activation_denied')
    overview=s.overview();assert len(overview['entitlements'])==10
    assert all(x['mode']=='premium_unlimited' and x['remaining'] is None for x in overview['entitlements'])
    s.revoke(overview['entitlements'][0]['id'],kind='entitlement',actor='owner')
    assert activate(s,invites[loser],uid=str(1000+loser),event='retry_after_revocation')=='activated'
    # No old grant or audit history is removed to make room.
    assert len(s.overview()['entitlements'])==11
    assert sum(x['revoked_at'] is None for x in s.overview()['entitlements'])==10


def test_budget_wait_is_not_error_or_paid_retry(tmp_path,monkeypatch):
    import json,time,autonomous,owner_workflow_state
    case=tmp_path/'case';case.mkdir()
    owner_workflow_state.initialize(case,policy_version='test',release='a'*40)
    monkeypatch.setenv('AGROPIPE_CLOSED_BETA_ENABLED','1')
    monkeypatch.setenv('AGROPIPE_STATE_DIR',str(tmp_path))
    monkeypatch.setattr(autonomous,'jobs',lambda _:[])
    state=autonomous.on_failure(case,ValueError('beta financial admission unavailable'))
    assert state['status']=='WAIT_BUDGET' and not autonomous.due(state)
    path=tmp_path/'workflow_financial_observation.json'
    path.write_text(json.dumps({'paid_ready':False,'observed_at':time.time()}));assert not autonomous.due(state)
    path.write_text(json.dumps({'paid_ready':True,'observed_at':time.time()}));assert autonomous.due(state)
    path.write_text(json.dumps({'paid_ready':True,'observed_at':0}));assert not autonomous.due(state)
    monkeypatch.setattr(autonomous,'jobs',lambda _:[('job_1','unknown_ambiguous')])
    assert autonomous.on_failure(case,ValueError('financial outcome unknown'))['status']!='WAIT_BUDGET'
