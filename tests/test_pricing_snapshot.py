import hashlib
import json
from datetime import datetime,timedelta,timezone
import pytest
from server_boundary import pricing_snapshot as s, pricing_refresh as p
from test_pricing_refresh import evidence

def approved(tmp_path,**changes):
    now=datetime.now(timezone.utc)
    value=dict(schema=s.SCHEMA,provider='anthropic',model_id=p.MODEL,workspace_id=p.WORKSPACE_ID,
               input_usd_per_mtok=5,output_usd_per_mtok=25,currency='USD',official_source=p.PRICING_SOURCE,
               verified_at_utc=(now-timedelta(minutes=5)).isoformat(),expires_at_utc=(now+timedelta(hours=1)).isoformat(),
               approval_identity='synthetic-owner',verification_reference='synthetic-official-observation')
    value.update(changes);value['evidence_checksum']=s.checksum(value)
    path=tmp_path/'snapshot.json';path.write_text(json.dumps(value));path.chmod(0o600)
    return path,hashlib.sha256(path.read_bytes()).hexdigest(),value

def test_approved_snapshot_refresh_restart_no_freshness_fabrication(evidence,tmp_path):
    path,digest,value=approved(tmp_path)
    for _ in range(2):
        lifecycle=p.PricingLifecycle(evidence,snapshot_path=path,approved_snapshot_sha256=digest)
        assert not lifecycle.admission(evidence.read_bytes())
        assert lifecycle.refresh(key=None,get=lambda *_:pytest.fail('snapshot must not request network'))['status']=='READY'
        assert json.loads(evidence.read_bytes())['verified_at_utc']==value['verified_at_utc']
        assert lifecycle.admission(evidence.read_bytes())

@pytest.mark.parametrize('changes,category',[
    ({'approval_identity':None},'snapshot_unapproved'),
    ({'workspace_id':'wrong'},'workspace_mismatch'),
    ({'input_usd_per_mtok':6},'pricing_changed'),
    ({'provider':'wrong'},'model_contract_changed'),
    ({'expires_at_utc':'2000-01-01T00:00:00+00:00'},'snapshot_expired_or_invalid_time'),
    ({'verified_at_utc':'2100-01-01T00:00:00+00:00'},'snapshot_expired_or_invalid_time'),
    ({'expires_at_utc':'2100-01-01T00:00:00+00:00'},'snapshot_expired_or_invalid_time'),
])
def test_snapshot_rejects_invalid_policy(evidence,tmp_path,changes,category):
    path,digest,_=approved(tmp_path,**changes);old=evidence.read_bytes()
    lifecycle=p.PricingLifecycle(evidence,snapshot_path=path,approved_snapshot_sha256=digest)
    result=lifecycle.refresh(key=None)
    assert result['status']=='FAILED' and result['category']==category
    assert evidence.read_bytes()==old and not lifecycle.admission(old)

def test_checksum_is_not_owner_approval(evidence,tmp_path):
    path,digest,_=approved(tmp_path)
    lifecycle=p.PricingLifecycle(evidence,snapshot_path=path,approved_snapshot_sha256=None)
    assert lifecycle.refresh(key=None)['category']=='snapshot_unapproved'
    path.write_text(path.read_text()+' ')
    lifecycle=p.PricingLifecycle(evidence,snapshot_path=path,approved_snapshot_sha256=digest)
    assert lifecycle.refresh(key=None)['category']=='snapshot_unapproved'

def test_expiry_rechecked_at_dispatch(evidence,tmp_path,monkeypatch):
    path,digest,value=approved(tmp_path)
    lifecycle=p.PricingLifecycle(evidence,snapshot_path=path,approved_snapshot_sha256=digest)
    assert lifecycle.refresh(key=None)['status']=='READY'
    original=s.load
    monkeypatch.setattr(s,'load',lambda *a,**k:original(*a,now=datetime.fromisoformat(value['expires_at_utc'])))
    assert not lifecycle.admission(evidence.read_bytes())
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
