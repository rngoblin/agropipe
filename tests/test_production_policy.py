import json,shutil,sqlite3
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import pytest
from server_boundary.production_policy import migrate,CEILING
from server_boundary.cost_accounting import AccountingLedger
from server_boundary.multi_case_budget import PilotBudgetStop,RoutedPilotBudget
from test_multi_case_budget import pricing,payload
from test_v33_budget import ledger as old_ledger

DECISION='c'*64

def history(path):
 with sqlite3.connect(path) as db:
  return {t:[tuple(r) for r in db.execute('SELECT * FROM "'+t+'" ORDER BY rowid')] for (t,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'production_policy%' ORDER BY name")}

@pytest.fixture
def ledger(tmp_path):
 l=old_ledger(tmp_path)
 with sqlite3.connect(l.path) as db:
  db.execute("INSERT INTO cases VALUES('history',?,5996715,0,'COMPLETE')",('b'*64,))
  db.execute("UPDATE policy SET valid_until='2000-01-01'")
 migrate(l.path,owner_decision_sha256=DECISION)
 return AccountingLedger(l.path,production=True)

def reserve(l,case='new',stage='extraction'):
 return l.reserve(case_id=case,identity_sha256='b'*64,stage=stage,job_id='job_'+case+'_'+stage,payload=payload(stage),pricing_evidence=pricing())

def settle(l,r,accepted=True):
 l.mark_dispatch(job_id=r['job_id'],payload_sha256=r['payload_sha256'])
 l.settle(job_id=r['job_id'],input_tokens=1000,output_tokens=100,accepted=accepted)

def test_actual_snapshot_migration(tmp_path):
 src=Path(__file__).resolve().parents[3]/'v33-production-policy/ledger-snapshot.sqlite3'
 if not src.exists():pytest.skip('operator snapshot supplied only for offline migration acceptance')
 tmp_path.chmod(0o700);p=tmp_path/'ledger';shutil.copy2(src,p);before=history(p);inode=p.stat().st_ino
 migrate(p,owner_decision_sha256=DECISION);migrate(p,owner_decision_sha256=DECISION)
 assert history(p)==before and p.stat().st_ino==inode
 l=AccountingLedger(p,production=True);s=l.status(pricing_evidence=pricing())
 assert s['spent_micro']==5996715 and s['global_micro']==CEILING and s['valid_until'] is None and s['ready']
 with sqlite3.connect(p) as db:assert db.execute('select count(*) from production_policy_audit').fetchone()[0]==1

def test_migration_conflict_and_no_replay(ledger):
 before=history(ledger.path)
 with pytest.raises(PilotBudgetStop):migrate(ledger.path,owner_decision_sha256='d'*64)
 with pytest.raises(PilotBudgetStop):reserve(ledger,'history')
 assert history(ledger.path)==before

def test_restart_and_terminal_isolation(ledger):
 r=reserve(ledger);settle(ledger,r,False)
 l=AccountingLedger(ledger.path,production=True)
 with pytest.raises(PilotBudgetStop):reserve(l)
 assert l.status(pricing_evidence=pricing())['ready']
 settle(l,reserve(l,'next'));settle(l,reserve(l,'next','reasoning'))
 assert l.status(pricing_evidence=pricing())['reserved_micro']==0

def test_ambiguous_no_replay(ledger):
 r=reserve(ledger);ledger.mark_dispatch(job_id=r['job_id'],payload_sha256=r['payload_sha256']);ledger.ambiguous(job_id=r['job_id'],reason='unknown')
 l=AccountingLedger(ledger.path,production=True)
 assert l.status(pricing_evidence=pricing())['reserved_micro']>0
 with pytest.raises(PilotBudgetStop):reserve(l)
 with pytest.raises(PilotBudgetStop):l.mark_dispatch(job_id=r['job_id'],payload_sha256=r['payload_sha256'])
 with pytest.raises(PilotBudgetStop):reserve(l,'other')

def test_concurrency_one(ledger):
 def attempt(n):
  try:reserve(AccountingLedger(ledger.path,production=True),'new'+str(n));return True
  except PilotBudgetStop:return False
 with ThreadPoolExecutor(2) as pool:assert sum(pool.map(attempt,[1,2]))==1

@pytest.mark.parametrize('total',[200_000_000,270_000_000,300_000_000])
def test_ceiling_warnings(ledger,total):
 with sqlite3.connect(ledger.path) as db:db.execute("INSERT INTO cases VALUES('new_spend',?,?,0,'COMPLETE')",('b'*64,total-5996715))
 s=ledger.status(pricing_evidence=pricing());assert 'cumulative_spend_200_usd' in s['warnings']
 assert ('cumulative_spend_270_usd' in s['warnings'])==(total>=270_000_000)
 if total==CEILING:
  before=history(ledger.path)
  with pytest.raises(PilotBudgetStop):reserve(ledger)
  assert history(ledger.path)==before

def test_reservation_cannot_cross_ceiling(ledger):
 with sqlite3.connect(ledger.path) as db:db.execute("INSERT INTO cases VALUES('new_spend',?,?,0,'COMPLETE')",('b'*64,CEILING-5996715-1))
 with pytest.raises(PilotBudgetStop):reserve(ledger)

def test_no_pilot_caps_and_expiry(ledger):
 with sqlite3.connect(ledger.path) as db:
  db.execute("INSERT INTO cases VALUES('new',?,6000000,0,'EXTRACTION_ACCEPTED')",('b'*64,))
  db.execute("INSERT INTO cases VALUES('more',?,40000000,0,'COMPLETE')",('b'*64,))
 assert ledger.status(pricing_evidence=pricing())['ready']
 reserve(ledger,stage='reasoning')
 with pytest.raises(PilotBudgetStop):reserve(AccountingLedger(ledger.path),'legacy')

def test_pricing_and_routed_mode(ledger,tmp_path,monkeypatch):
 price=tmp_path/'pricing';price.write_text(json.dumps(pricing()));price.chmod(0o600)
 monkeypatch.setenv('AGROPIPE_COST_ACCOUNTING_MODE','production-v1')
 gate=RoutedPilotBudget(ledger.path,price,DECISION);assert gate.readiness()['accounting_mode']=='production-v1'
 stale=pricing();stale['verified_at_utc']='2000-01-01T00:00:00+00:00'
 with pytest.raises(PilotBudgetStop):ledger.reserve(case_id='new',identity_sha256='b'*64,stage='extraction',job_id='job_new',payload=payload('extraction'),pricing_evidence=stale)
 assert not ledger.status(pricing_evidence=stale)['ready']

def test_migration_refuses_unresolved(tmp_path):
 l=old_ledger(tmp_path);reserve(l)
 with pytest.raises(PilotBudgetStop):migrate(l.path,owner_decision_sha256=DECISION,expected_spent_micro=0)
 with sqlite3.connect(l.path) as db:assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='production_policy'").fetchone()

@pytest.mark.parametrize('ambiguous',[False,True])
def test_existing_routed_sdk_single_dispatch(ledger,ambiguous):
 from types import SimpleNamespace
 from server_boundary.multi_case_budget import RoutedPilotClient
 from test_multi_case_budget import FakeSDK
 class SDK(FakeSDK):
  def create(self,**kw):
   if ambiguous:
    self.calls+=1;raise TimeoutError('synthetic ambiguous outcome')
   return super().create(**kw)
 sdk=SDK();job=SimpleNamespace(pilot_case_id='new',pilot_sender_commitment='sha256:'+'b'*64,stage=SimpleNamespace(value='extraction'),job_id='job_new')
 gate=RoutedPilotClient(sdk,ledger,job,pricing())
 if ambiguous:
  with pytest.raises(TimeoutError):gate.create(**payload('extraction'))
 else:gate.create(**payload('extraction'));gate.finish(accepted=False)
 with pytest.raises(PilotBudgetStop):gate.with_options(max_retries=0).create(**payload('extraction'))
 assert sdk.calls==1
 if ambiguous:assert ledger.status(pricing_evidence=pricing())['reserved_micro']>0
 else:assert ledger.status(pricing_evidence=pricing())['ready']


def test_lifecycle_at_real_production_admission_boundary(ledger,tmp_path,monkeypatch):
 from types import SimpleNamespace as NS
 from server_boundary import pricing_refresh as refresh
 from test_pricing_refresh import get
 from test_multi_case_budget import FakeSDK
 price=tmp_path/'pricing.json';price.write_text(json.dumps(pricing()));price.chmod(0o600)
 monkeypatch.setenv('AGROPIPE_COST_ACCOUNTING_MODE','production-v1')
 monkeypatch.setenv('AGROPIPE_PRICING_REFRESH_REQUIRED','1')
 budget=RoutedPilotBudget(ledger.path,price,DECISION)
 from llm_execution.anthropic_provider import AnthropicProvider,AnthropicProviderConfig
 from server_boundary.first_case_budget import MODEL,case_correlation
 sdk=FakeSDK();provider=AnthropicProvider(AnthropicProviderConfig(api_key=None,model=MODEL,timeout_seconds=30,max_output_tokens=100),client=sdk)
 plan=NS(provider=provider,profile=NS(retry_max_attempts=1,sdk_max_retries=0,sdk_timeout_seconds=30))
 job=NS(pilot_case_id='new',pilot_sender_commitment='sha256:'+'b'*64,stage=NS(value='extraction'),job_id='job_lifecycle',attempt_number=1,correlation_id=case_correlation('new'),route=NS(compatibility=NS(job_protocol='1.3')))
 before=history(ledger.path)
 bound=budget.bind(plan,job)
 with pytest.raises(refresh.RefreshStop):bound.create(**payload('extraction'))
 assert sdk.calls==0 and history(ledger.path)==before
 assert not budget.readiness()['ready']
 assert budget.pricing_lifecycle.refresh(key='synthetic',get=get)['status']=='READY'
 assert budget.readiness()['ready']
 bound.create(**payload('extraction'));bound.finish(accepted=False)
 assert sdk.calls==1
 state=ledger.status(pricing_evidence=pricing())
 assert state['global_micro']==300_000_000 and state['spent_micro']>=5996715 and state['reserved_micro']==0
 restarted=RoutedPilotBudget(ledger.path,price,DECISION)
 assert not restarted.readiness()['ready']
 with sqlite3.connect(ledger.path) as db:assert db.execute('SELECT count(*) FROM production_policy_audit').fetchone()[0]==1

@pytest.mark.parametrize('outcome',['settled','ambiguous','exhausted'])
def test_approved_old_tariff_financial_admission(ledger,tmp_path,monkeypatch,outcome):
 from types import SimpleNamespace as NS
 from datetime import datetime,timedelta,timezone
 from test_pricing_snapshot import approved,model_only
 from test_multi_case_budget import FakeSDK
 from server_boundary.multi_case_budget import RoutedPilotClient
 path,sha,value=approved(tmp_path,verified_at_utc=(datetime.now(timezone.utc)-timedelta(days=90)).isoformat())
 evidence=tmp_path/'evidence.json';evidence.write_text(json.dumps(pricing()));evidence.chmod(0o600)
 monkeypatch.setenv('AGROPIPE_COST_ACCOUNTING_MODE','production-v1')
 monkeypatch.setenv('AGROPIPE_PRICING_REFRESH_REQUIRED','1')
 monkeypatch.setenv('AGROPIPE_PRICING_SNAPSHOT',str(path))
 monkeypatch.setenv('AGROPIPE_PRICING_SNAPSHOT_APPROVED_SHA256',sha)
 budget=RoutedPilotBudget(ledger.path,evidence,DECISION)
 before=history(ledger.path)
 assert budget.pricing_lifecycle.refresh(key='synthetic',get=model_only)['status']=='READY'
 assert history(ledger.path)==before
 assert budget.readiness()['pricing_status']=='approved_snapshot'
 assert budget.readiness()['ready']
 if outcome=='exhausted':
  with sqlite3.connect(ledger.path) as db:db.execute("INSERT INTO cases VALUES('spent',?,?,0,'COMPLETE')",('b'*64,CEILING-5996715))
 class SDK(FakeSDK):
  def create(self,**kwargs):
   if outcome=='ambiguous':self.calls+=1;raise TimeoutError('synthetic')
   return super().create(**kwargs)
 sdk=SDK();job=NS(pilot_case_id='new',pilot_sender_commitment='sha256:'+'b'*64,stage=NS(value='extraction'),job_id='approved_old')
 client=RoutedPilotClient(sdk,budget.ledger,job,{},pricing_loader=budget._pricing_evidence,pricing_guard=budget.pricing_lifecycle.dispatch_guard)
 if outcome=='exhausted':
  with pytest.raises(PilotBudgetStop):client.create(**payload('extraction'))
  assert sdk.calls==0
 else:
  if outcome=='ambiguous':
   with pytest.raises(TimeoutError):client.create(**payload('extraction'))
  else:client.create(**payload('extraction'));client.finish(accepted=False)
  with pytest.raises(PilotBudgetStop):client.create(**payload('extraction'))
  assert sdk.calls==1
 restarted=RoutedPilotBudget(ledger.path,evidence,DECISION)
 assert not restarted.readiness()['ready']
 assert restarted.pricing_lifecycle.refresh(key='synthetic',get=model_only)['status']=='READY'
 if outcome in {'exhausted','ambiguous'}:assert not restarted.readiness()['ready']
 with sqlite3.connect(ledger.path) as db:
  assert db.execute("SELECT spent_micro FROM cases WHERE case_id='history'").fetchone()[0]==5996715
  assert db.execute('SELECT count(*) FROM production_policy_audit').fetchone()[0]==1
