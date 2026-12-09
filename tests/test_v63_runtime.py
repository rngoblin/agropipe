import json,hashlib,sqlite3
from datetime import datetime,timedelta,timezone
import pytest
import case_state
from state_atomicity import AtomicValidationError,AtomicWriteConflict
from v6 import runtime_gate as g
from v6 import financial_runtime as f
from server_boundary.multi_case_budget import PilotBudgetStop
from server_boundary.cost_accounting import AccountingLedger
from test_production_policy import ledger,reserve,settle,history
from test_multi_case_budget import pricing
from test_test_owner_delivery import _published_case,OWNER_ID
from test_v63_implementation import inputs

@pytest.fixture
def bound(tmp_path,monkeypatch):
    document=tmp_path/'synthetic-tariff';document.write_text('Synthetic test only, not official tariff evidence')
    now=datetime.now(timezone.utc)
    from server_boundary.first_case_budget import MODEL,WORKSPACE_ID
    v=dict(schema='agro.v63-financial-bound/v1',provider='anthropic',model=MODEL,workspace=WORKSPACE_ID,
        ceiling_micro=300_000_000,case_reservation_micro=5_000_000,liability_bound_approved=True,approved_by='synthetic-owner',
        reconciled_rates_verified=True,actual_input_micro=5,actual_output_micro=25,
        upper_input_micro=5,upper_output_micro=25,approved_at=now.isoformat(),valid_until=(now+timedelta(days=1)).isoformat(),
        verified_tariff_document=str(document),verified_tariff_sha256=hashlib.sha256(document.read_bytes()).hexdigest())
    p=tmp_path/'bound.json';p.write_text(json.dumps(v));p.chmod(0o600)
    monkeypatch.setenv('AGROPIPE_V63_FINANCIAL_BOUND',str(p))
    monkeypatch.setenv('AGROPIPE_V63_FINANCIAL_BOUND_SHA256',hashlib.sha256(p.read_bytes()).hexdigest())
    monkeypatch.setenv('AGROPIPE_V63_RUNTIME','1')
    return p

@pytest.mark.parametrize('outcome',['complete','duplicate','ambiguous','unknown','exhausted'])
def test_atomic_financial_runtime(ledger,bound,outcome):
    l=AccountingLedger(ledger.path,production=True)
    old=history(l.path)
    if outcome=='exhausted':
        with sqlite3.connect(l.path) as db:db.execute("INSERT INTO cases VALUES('spent',?,?,0,'COMPLETE')",('b'*64,294_003_285))
        with pytest.raises(PilotBudgetStop):reserve(l)
        return
    r=reserve(l)
    assert l.status(pricing_evidence=pricing())['reserved_micro']==5_000_000
    if outcome=='duplicate':
        with pytest.raises(PilotBudgetStop):reserve(l)
    elif outcome in {'ambiguous','unknown'}:
        l.mark_dispatch(job_id=r['job_id'],payload_sha256=r['payload_sha256'])
        if outcome=='ambiguous':l.ambiguous(job_id=r['job_id'],reason='synthetic_interruption')
        else:l.settle(job_id=r['job_id'],input_tokens=1000,output_tokens=100,accepted=True,usage_unknown=True)
        restarted=AccountingLedger(l.path,production=True)
        assert not restarted.status(pricing_evidence=pricing())['ready']
        assert restarted.status(pricing_evidence=pricing())['reserved_micro']==5_000_000
        with pytest.raises(PilotBudgetStop):reserve(restarted,'next')
    else:
        settle(l,r);settle(l,reserve(l,stage='reasoning'))
        assert l.status(pricing_evidence=pricing())['reserved_micro']==0
    with sqlite3.connect(l.path) as db:
        assert db.execute("SELECT spent_micro FROM cases WHERE case_id='history'").fetchone()[0]==5996715
        assert db.execute('SELECT count(*) FROM production_policy_audit').fetchone()[0]==1


def test_missing_bound_never_reserves(ledger,monkeypatch):
    monkeypatch.setenv('AGROPIPE_V63_RUNTIME','1')
    monkeypatch.delenv('AGROPIPE_V63_FINANCIAL_BOUND',raising=False)
    l=AccountingLedger(ledger.path,production=True);before=history(l.path)
    assert not l.status(pricing_evidence=pricing())['financial_admission']['ready']
    with pytest.raises(PilotBudgetStop,match='missing_approved'):reserve(l)
    assert history(l.path)==before

@pytest.fixture
def ready_case(tmp_path,monkeypatch):
    _,case,service=_published_case(tmp_path,monkeypatch,classification='client',name='synthetic')
    (case/'assembly.json').write_text(json.dumps({'case_id':case.name,'status':'committed','user_id':OWNER_ID}))
    e,r,a=inputs()
    financial={'ready':True,'approval_reference':'synthetic','reason':None}
    monkeypatch.setattr(g,'collect',lambda c,fn:(a,e,r,{},case_state.current_case_binding(c),financial,1,True,'no_action'))
    return case,service


def allow(tmp_path,monkeypatch):
    p=tmp_path/'validation.json';p.write_text(json.dumps({'crop':'winter_wheat','scenario':'no_action','reproducible':True,'quality_safety_pass':True}))
    policy=tmp_path/'allow.json';policy.write_text(json.dumps({'schema':'agro.v63-autoapproval/v1','entries':[{'crop':'winter_wheat','scenario':'no_action','validation_path':str(p),'validation_sha256':hashlib.sha256(p.read_bytes()).hexdigest(),'approved_by':'synthetic-test-only'}]}))
    monkeypatch.setenv('AGROPIPE_V63_ALLOWLIST',str(policy));monkeypatch.setenv('AGROPIPE_V63_ALLOWLIST_SHA256',hashlib.sha256(policy.read_bytes()).hexdigest())


def close(case,**kw):return g.close(case,cutoff_ns=kw.get('cutoff',0),excluded=kw.get('excluded',()),financial_check=lambda *_:None)


def test_empty_allowlist_manual(ready_case):
    case,_=ready_case;v=close(case)
    assert v['status']=='MANUAL_REVIEW' and 'crop_scenario_not_allowlisted' in v['reasons']
    assert not (case/'APPROVED').exists()


def test_allowlisted_durable_approval_and_recipient_retry(ready_case,tmp_path,monkeypatch):
    case,_=ready_case;allow(tmp_path,monkeypatch)
    v=close(case);assert v['status']=='AUTO_APPROVED'
    approval=case_state.load_workflow_marker(case/'APPROVED','approved')
    assert approval['approval_method']=='automatic-v63'
    assert (case/'SEND_REQUESTED').exists()
    assert close(case)==v
    assert len(list((case/'quality_gate_history').glob('*.json')))==1
    recipient=f'max_user_id:{OWNER_ID}'
    with pytest.raises((ValueError,AtomicValidationError,AtomicWriteConflict)):case_state.prepare_delivery_attempt(case,approval,recipient_reference='max_user_id:999')
    attempt,_=case_state.prepare_delivery_attempt(case,approval,recipient_reference=recipient)
    with pytest.raises((ValueError,AtomicValidationError,AtomicWriteConflict)):case_state.prepare_delivery_attempt(case,approval,recipient_reference=recipient)
    assert close(case)==v

@pytest.mark.parametrize('failure',['history','excluded','recipient','quality','privacy','financial'])
def test_manual_safety_failures(ready_case,tmp_path,monkeypatch,failure):
    case,_=ready_case;allow(tmp_path,monkeypatch)
    args={}
    if failure=='history':args['cutoff']=2**63-1
    elif failure=='excluded':args['excluded']={case.name}
    elif failure=='recipient':(case/'intake.md').write_text('max_user_id: 10\nmax_user_id: invalid\n')
    else:
        original=g.collect
        def invalid(c,fn):
            if failure=='privacy':raise ValueError('synthetic invalid privacy')
            v=list(original(c,fn))
            if failure=='quality':v[6]=2
            else:v[5]={'ready':False,'reason':'synthetic accounting unknown'}
            return tuple(v)
        monkeypatch.setattr(g,'collect',invalid)
    assert close(case,**args)['status']=='MANUAL_REVIEW'
    assert not (case/'APPROVED').exists()


def test_changed_recipient_and_revoked_allowlist_block_spool(ready_case,tmp_path,monkeypatch):
    case,_=ready_case;allow(tmp_path,monkeypatch);close(case)
    approval=case_state.load_workflow_marker(case/'APPROVED','approved')
    old=(case/'intake.md').read_bytes();(case/'intake.md').write_text('max_user_id: 999\n')
    with pytest.raises((ValueError,AtomicValidationError)):case_state.validate_delivery_policy(case,approval)
    (case/'intake.md').write_bytes(old)
    monkeypatch.delenv('AGROPIPE_V63_ALLOWLIST_SHA256')
    with pytest.raises((ValueError,AtomicValidationError)):case_state.validate_delivery_policy(case,approval)


def test_approval_interruption_recovers_without_second_approval(ready_case,tmp_path,monkeypatch):
    case,_=ready_case;allow(tmp_path,monkeypatch)
    original=case_state._write_send_request_locked
    monkeypatch.setattr(case_state,'_write_send_request_locked',lambda *a,**k:(_ for _ in ()).throw(OSError('synthetic interruption')))
    with pytest.raises(OSError):close(case)
    first=(case/'APPROVED').read_bytes()
    monkeypatch.setattr(case_state,'_write_send_request_locked',original)
    close(case);assert (case/'APPROVED').read_bytes()==first and (case/'SEND_REQUESTED').exists()

@pytest.mark.parametrize('classification',['client','test'])
def test_automatic_spool_delivers_once(ready_case,tmp_path,monkeypatch,classification):
    import asyncio,intake
    from test_test_owner_delivery import SuccessAPI
    case,_=ready_case
    p=case/case_state.OPERATOR_METADATA_FILENAME
    metadata=json.loads(p.read_bytes());metadata['classification']=classification;p.write_text(json.dumps(metadata))
    allow(tmp_path,monkeypatch);assert close(case)['status']=='AUTO_APPROVED'
    api=SuccessAPI()
    asyncio.run(intake._deliver_once(api,lambda *_:None))
    assert api.sends==1 and (case/'SENT').exists()
    intake._last_attempt.clear()
    asyncio.run(intake._deliver_once(api,lambda *_:None))
    assert api.sends==1
    assert close(case)['status']=='AUTO_APPROVED'


def test_safety_change_after_approval_blocks(ready_case,tmp_path,monkeypatch):
    case,_=ready_case;allow(tmp_path,monkeypatch);close(case)
    approval=case_state.load_workflow_marker(case/'APPROVED','approved')
    original=g.collect
    def changed(c,fn):
        v=list(original(c,fn));v[2]=dict(v[2],new_critical_contradiction=True);return tuple(v)
    monkeypatch.setattr(g,'collect',changed)
    with pytest.raises(ValueError,match='evidence_changed'):case_state.validate_delivery_policy(case,approval)


def test_dashboard_checkpoint_retry(ready_case,monkeypatch):
    import owner_workflow
    from dashboard.services import observe_case,CommandError
    case,service=ready_case
    monkeypatch.setattr(owner_workflow,'review_case_quality',lambda c:close(c))
    before=observe_case(case)
    result=service.retry_quality(operator='operator',case_id=case.name,expected_state_token=before.state_token)
    assert result.code=='MANUAL_REVIEW'
    assert g.read(case)['status']=='MANUAL_REVIEW'
    with pytest.raises(CommandError):service.retry_quality(operator='operator',case_id=case.name,expected_state_token=before.state_token)


def test_bound_expiry_between_reserve_and_dispatch(ledger,bound):
    l=AccountingLedger(ledger.path,production=True);r=reserve(l)
    bound.write_text('{}')
    with pytest.raises(PilotBudgetStop):l.mark_dispatch(job_id=r['job_id'],payload_sha256=r['payload_sha256'])
    assert l.status(pricing_evidence=pricing())['reserved_micro']==5_000_000


def test_financial_interrupted_write_rolls_back(ledger,bound):
    l=AccountingLedger(ledger.path,production=True)
    with sqlite3.connect(l.path) as db:
        db.execute("CREATE TRIGGER synthetic_failure BEFORE INSERT ON audit WHEN NEW.event='V63_FINANCIAL_BOUND' BEGIN SELECT RAISE(ABORT,'synthetic interrupted write'); END")
    before=history(l.path)
    with pytest.raises(sqlite3.IntegrityError):reserve(l)
    assert history(l.path)==before
    with sqlite3.connect(l.path) as db:db.execute('DROP TRIGGER synthetic_failure')
    reserve(AccountingLedger(l.path,production=True))
    assert l.status(pricing_evidence=pricing())['reserved_micro']==5_000_000


def test_v63_concurrent_admission(ledger,bound):
    from concurrent.futures import ThreadPoolExecutor
    def attempt(n):
        try:reserve(AccountingLedger(ledger.path,production=True),'case'+str(n));return True
        except PilotBudgetStop:return False
    with ThreadPoolExecutor(2) as pool:assert sum(pool.map(attempt,range(2)))==1


def test_legacy_paid_recovery_cannot_bypass_v63(monkeypatch):
    from server_boundary.reasoning_recovery_budget import RecoveryLedger
    monkeypatch.setenv('AGROPIPE_V63_RUNTIME','1')
    l=object.__new__(RecoveryLedger)
    with pytest.raises(PilotBudgetStop,match='separately approved'):
        l.reserve(case_id='x',identity_sha256='',stage='reasoning',job_id='x',payload={},pricing_evidence={})
    with pytest.raises(PilotBudgetStop,match='separately approved'):
        l.mark_dispatch(job_id='x',payload_sha256='')


from test_dashboard_control_plane import dashboard_env

def test_dashboard_quality_http(dashboard_env,monkeypatch):
    from test_dashboard_control_plane import _published_case,_login,_csrf
    from dashboard.services import observe_case
    import owner_workflow
    case=_published_case(dashboard_env['cases'],'quality-http')
    value={'schema':'agro.v63-runtime-gate/v1','case_id':case.name,'status':'MANUAL_REVIEW','reasons':['crop_scenario_not_allowlisted'],'financial':{'ready':False,'reason':'financial_reconciliation_required'}}
    (case/g.FILE).write_text(json.dumps(value))
    client=dashboard_env['client'];url=f'/cases/{case.name}/retry-quality'
    assert client.post(url,follow_redirects=False).status_code in (302,303,401,403)
    _login(client)
    page=client.get(f'/cases/{case.name}')
    assert page.status_code==200 and 'financial_reconciliation_required' in page.text and url in page.text
    values={'confirm':'retry_quality','expected_state_token':observe_case(case).state_token}
    assert client.post(url,data=values,follow_redirects=False).status_code==403
    called=[]
    monkeypatch.setattr(owner_workflow,'review_case_quality',lambda c:called.append(c) or value)
    values['csrf_token']=_csrf(client)
    assert client.post(url,data=values,follow_redirects=False).status_code==303
    assert called==[case]


@pytest.mark.parametrize('raw',['[]','null','{"schema":"unexpected"}'])
def test_corrupt_quality_record_is_manual_review(tmp_path,raw):
    (tmp_path/g.FILE).write_text(raw)
    assert g.read(tmp_path)=={'status':'MANUAL_REVIEW','reasons':['quality_record_invalid']}
