import hashlib
import json
from datetime import datetime,timedelta,timezone
import pytest
from server_boundary import pricing_snapshot as s, pricing_refresh as p
from test_pricing_refresh import evidence, get

def approved(tmp_path,**changes):
    now=datetime.now(timezone.utc)
    value=dict(schema=s.SCHEMA,provider='anthropic',model_id=p.MODEL,workspace_id=p.WORKSPACE_ID,
               input_usd_per_mtok=5,output_usd_per_mtok=25,currency='USD',official_source=p.PRICING_SOURCE,
               verified_at_utc=(now-timedelta(minutes=5)).isoformat(),approved_at_utc=now.isoformat(),review_deadline_utc=(now+timedelta(days=30)).isoformat(),review_interval_days=30,
               approval_identity='synthetic-owner',verification_reference='synthetic-official-observation')
    value.update(changes);value['evidence_checksum']=s.checksum(value)
    path=tmp_path/'snapshot.json';path.write_text(json.dumps(value));path.chmod(0o600)
    return path,hashlib.sha256(path.read_bytes()).hexdigest(),value

def test_approved_snapshot_refresh_restart_no_freshness_fabrication(evidence,tmp_path):
    path,digest,value=approved(tmp_path)
    for _ in range(2):
        lifecycle=p.PricingLifecycle(evidence,snapshot_path=path,approved_snapshot_sha256=digest)
        assert not lifecycle.admission(evidence.read_bytes())
        assert lifecycle.refresh(key='synthetic',get=model_only)['status']=='READY'
        assert json.loads(evidence.read_bytes())['verified_at_utc']==value['verified_at_utc']
        assert lifecycle.admission(evidence.read_bytes())

@pytest.mark.parametrize('changes,category',[
    ({'approval_identity':None},'snapshot_unapproved'),
    ({'workspace_id':'wrong'},'workspace_mismatch'),
    ({'input_usd_per_mtok':6},'pricing_changed'),
    ({'provider':'wrong'},'model_contract_changed'),
    ({'model_id':'wrong'},'model_contract_changed'),
    ({'approved_at_utc':None},'snapshot_expired_or_invalid_time'),
    ({'review_deadline_utc':'2000-01-01T00:00:00+00:00'},'snapshot_expired_or_invalid_time'),
    ({'verified_at_utc':'2100-01-01T00:00:00+00:00'},'snapshot_expired_or_invalid_time'),
    ({'review_deadline_utc':'2100-01-01T00:00:00+00:00'},'snapshot_expired_or_invalid_time'),
])
def test_snapshot_rejects_invalid_policy(evidence,tmp_path,changes,category):
    path,digest,_=approved(tmp_path,**changes);old=evidence.read_bytes()
    lifecycle=p.PricingLifecycle(evidence,snapshot_path=path,approved_snapshot_sha256=digest)
    result=lifecycle.refresh(key='synthetic',get=model_only)
    assert result['status']=='FAILED' and result['category']==category
    assert evidence.read_bytes()==old and not lifecycle.admission(old)

def test_checksum_is_not_owner_approval(evidence,tmp_path):
    path,digest,_=approved(tmp_path)
    lifecycle=p.PricingLifecycle(evidence,snapshot_path=path,approved_snapshot_sha256=None)
    assert lifecycle.refresh(key='synthetic',get=model_only)['category']=='snapshot_unapproved'
    path.write_text(path.read_text()+' ')
    lifecycle=p.PricingLifecycle(evidence,snapshot_path=path,approved_snapshot_sha256=digest)
    assert lifecycle.refresh(key='synthetic',get=model_only)['category']=='snapshot_unapproved'

def test_expiry_rechecked_at_dispatch(evidence,tmp_path,monkeypatch):
    path,digest,value=approved(tmp_path)
    lifecycle=p.PricingLifecycle(evidence,snapshot_path=path,approved_snapshot_sha256=digest)
    assert lifecycle.refresh(key='synthetic',get=model_only)['status']=='READY'
    original=s.load
    monkeypatch.setattr(s,'load',lambda *a,**k:original(*a,now=datetime.fromisoformat(value['review_deadline_utc'])))
    assert not lifecycle.admission(evidence.read_bytes())
    assert lifecycle.status()['category']=='snapshot_expired_or_invalid_time'
    with pytest.raises(p.RefreshStop):
        with lifecycle.dispatch_guard():pytest.fail('expired snapshot dispatch')

def test_http_403_is_bounded_failure(evidence):
    import urllib.error
    calls=[]
    class Opener:
        def open(self,request,timeout):
            calls.append(request.full_url)
            raise urllib.error.HTTPError(request.full_url,403,'Forbidden',{},None)
    lifecycle=p.PricingLifecycle(evidence)
    result=lifecycle.refresh(key='synthetic',get=lambda url,headers:p.get_once(url,headers,Opener()))
    assert result['category']=='provider_unavailable' and len(calls)==1
    assert not lifecycle.admission(evidence.read_bytes())


def model_only(url,headers):
    assert url==p.MODEL_URL
    assert headers['anthropic-workspace-id']==p.WORKSPACE_ID and headers['x-api-key']=='synthetic'
    return get(url,headers)


def test_old_verified_tariff_remains_approved_without_new_timestamp(evidence,tmp_path):
    path,digest,value=approved(tmp_path,verified_at_utc=(datetime.now(timezone.utc)-timedelta(days=90)).isoformat())
    lifecycle=p.PricingLifecycle(evidence,snapshot_path=path,approved_snapshot_sha256=digest)
    assert lifecycle.refresh(key='synthetic',get=model_only)['status']=='READY'
    assert json.loads(evidence.read_bytes())['verified_at_utc']==value['verified_at_utc']
    assert lifecycle.admission(evidence.read_bytes())


def test_access_unavailable_closes_previously_approved(evidence,tmp_path):
    path,digest,_=approved(tmp_path)
    lifecycle=p.PricingLifecycle(evidence,snapshot_path=path,approved_snapshot_sha256=digest)
    assert lifecycle.refresh(key='synthetic',get=model_only)['status']=='READY'
    def denied(*a):raise p.RefreshStop('provider_unavailable')
    assert lifecycle.refresh(key='synthetic',get=denied)['category']=='provider_unavailable'
    assert not lifecycle.admission(evidence.read_bytes())


def test_confirmed_tariff_hold_cannot_be_cleared_by_snapshot(evidence,tmp_path):
    old=p.PricingLifecycle(evidence)
    def changed(*args):raise p.RefreshStop('pricing_changed')
    old.refresh(key='synthetic',get=changed)
    path,digest,_=approved(tmp_path)
    lifecycle=p.PricingLifecycle(evidence,snapshot_path=path,approved_snapshot_sha256=digest)
    assert lifecycle.refresh(key='synthetic',get=lambda *_:pytest.fail('HOLD must not fetch'))['category']=='pricing_changed'
    assert not lifecycle.admission(evidence.read_bytes())


def test_model_access_ttl_is_independent_of_tariff_deadline(evidence,tmp_path):
    path,digest,_=approved(tmp_path)
    lifecycle=p.PricingLifecycle(evidence,snapshot_path=path,approved_snapshot_sha256=digest)
    lifecycle.refresh(key='synthetic',get=model_only)
    state=json.loads(p.status_path(evidence).read_text())
    state['access_verified_at_utc']=(datetime.now(timezone.utc)-timedelta(hours=25)).isoformat()
    p.atomic_write_json(p.status_path(evidence),state)
    assert not lifecycle.admission(evidence.read_bytes())
    assert lifecycle.refresh(key='synthetic',get=model_only)['status']=='READY'

@pytest.mark.parametrize('metadata',[{'id':'different-model'},{'workspace_id':'different-workspace'}])
def test_models_response_identity_change_latches_hold(evidence,tmp_path,metadata):
    path,digest,_=approved(tmp_path)
    lifecycle=p.PricingLifecycle(evidence,snapshot_path=path,approved_snapshot_sha256=digest)
    def wrong(url,headers):return json.dumps({**json.loads(model_only(url,headers)),**metadata}).encode()
    assert lifecycle.refresh(key='synthetic',get=wrong)['category'] in p.HOLD
    assert lifecycle.refresh(key='synthetic',get=lambda *_:pytest.fail('identity HOLD must persist'))['status']=='FAILED'
