from datetime import datetime,timezone,timedelta
import sqlite3
import pytest
from server_boundary.multi_case_budget import PilotLedger,PilotBudgetStop,PilotSDKGate
from server_boundary.cost_accounting import AccountingLedger,prepare_schema
from test_multi_case_budget import payload,pricing,FakeSDK

def ledger(p):
 p.chmod(0o700)
 base=PilotLedger.initialize(p/'ledger',per_case_micro=5000000,global_micro=30000000,valid_until=datetime.now(timezone.utc).date().isoformat(),owner_decision_sha256='a'*64)
 prepare_schema(base.path)
 return AccountingLedger(base.path)

def reserve(l,case='new',stage='extraction',price=None):
 return l.reserve(case_id=case,identity_sha256='b'*64,stage=stage,job_id='job_'+case+'_'+stage,payload=payload(stage),pricing_evidence=pricing() if price is None else price)

@pytest.mark.parametrize('failure',['expired_price','expired_policy','global','case','unknown_price'])
def test_fail_closed_before_dispatch(tmp_path,failure):
 l=ledger(tmp_path);p=pricing()
 with sqlite3.connect(l.path) as db:
  if failure=='expired_policy':db.execute("UPDATE policy SET valid_until='2000-01-01'")
  if failure=='global':db.execute("INSERT INTO cases VALUES('history',?,29000000,0,'COMPLETE')",('b'*64,))
  if failure=='case':db.execute('UPDATE policy SET per_case_micro=1')
 if failure=='expired_price':p['verified_at_utc']=(datetime.now(timezone.utc)-timedelta(days=2)).isoformat()
 if failure=='unknown_price':p={}
 with sqlite3.connect(l.path) as db:before=list(db.iterdump())
 with pytest.raises(PilotBudgetStop):reserve(l,price=p)
 with sqlite3.connect(l.path) as db:assert list(db.iterdump())==before

def test_reservation_settlement_and_once(tmp_path):
 l=ledger(tmp_path);r=reserve(l);assert r['reserve_micro']>0
 sdk=FakeSDK();g=PilotSDKGate(sdk,l,r,'extraction');response=g.create(**payload('extraction'));l.settle_response(job_id=r['job_id'],response=response,accepted=True)
 with pytest.raises(PilotBudgetStop):g.create(**payload('extraction'))
 assert sdk.calls==1
 r=reserve(l,stage='reasoning');l.mark_dispatch(job_id=r['job_id'],payload_sha256=r['payload_sha256']);l.settle(job_id=r['job_id'],input_tokens=1000,output_tokens=100,accepted=True)
 s=l.status(pricing_evidence=pricing());assert s['reserved_micro']==0 and s['spent_micro']==15000
