"""Offline auto-approval uses the native spool, never a real MAX client."""
import json,copy
from types import SimpleNamespace as NS
import pytest
import case_state
import showcase_runtime as runtime
from server_boundary.multi_case_budget import PilotBudgetStop
from state_atomicity import AtomicValidationError,AtomicWriteConflict
from test_test_owner_delivery import _published_case,OWNER_ID

@pytest.fixture
def ready(tmp_path,monkeypatch):
    _,case,service=_published_case(tmp_path,monkeypatch,classification='test',name='new_1')
    (case/'assembly.json').write_text(json.dumps({'case_id':case.name,'status':'committed','user_id':OWNER_ID}))
    material={'binding':case_state.current_case_binding(case),'recipient_binding':runtime.recipient_binding(case),'proof':{'extraction':{'job_id':'e'},'reasoning':{'job_id':'r'}},'assessment_sha256':'a'*64,'execution':{'case_id':case.name}}
    budget={'showcase_admission':{'authorization_id':'show','case_ids':[case.name]},'cases':[{'case_id':case.name,'reserved_micro':0,'spent_micro':900000,'cost_complete':True}],
        'cost_observations':[{'job_id':j,'case_id':case.name,'cost_status':'known','actual_micro':450000} for j in ['e','r']],
        'unresolved_stages':0,'global_micro':300000000}
    monkeypatch.setattr(runtime,'collect',lambda c:copy.deepcopy(material))
    monkeypatch.setattr(runtime,'policy',lambda:{'authorization_id':'show'})
    import owner_test_e2e as o
    monkeypatch.setattr(o,'load_route_config',lambda _:None)
    monkeypatch.setattr(o,'_transport',lambda _:NS(admission_status=lambda:{'pilot_budget':budget}))
    monkeypatch.setattr(o,'_event',lambda *a,**k:None)
    return case,material,budget


def test_durable_automatic_approval_native_recipient_spool(ready):
    c,material,budget=ready
    d=runtime.close(c);assert d['status']=='AUTO_APPROVED'
    approval=case_state.load_workflow_marker(c/'APPROVED','approved')
    assert approval['approval_method']=='automatic-showcase' and approval['approved_by']==runtime.ACTOR
    assert (c/'SEND_REQUESTED').exists()
    assert runtime.close(c)==d
    with pytest.raises((ValueError,AtomicValidationError,AtomicWriteConflict)):
        case_state.prepare_delivery_attempt(c,approval,recipient_reference='max_user_id:999')
    attempt,_=case_state.prepare_delivery_attempt(c,approval,recipient_reference=f'max_user_id:{OWNER_ID}')
    with pytest.raises((ValueError,AtomicValidationError,AtomicWriteConflict)):
        case_state.prepare_delivery_attempt(c,approval,recipient_reference=f'max_user_id:{OWNER_ID}')

@pytest.mark.parametrize('change',['unknown','reserved','missing_usage','wrong_case','over_cap','pending'])
def test_financial_uncertainty_never_autoapproves(ready,change):
    c,material,b=ready
    if change=='unknown':b['cost_observations'][0]['cost_status']='unknown'
    if change=='reserved':b['cases'][0]['reserved_micro']=1
    if change=='missing_usage':b['cost_observations'].pop()
    if change=='wrong_case':b['showcase_admission']['case_ids']=[]
    if change=='over_cap':b['cases'][0]['spent_micro']=12000001
    if change=='pending':b['unresolved_stages']=1
    with pytest.raises(PilotBudgetStop):runtime.close(c)
    assert not (c/'APPROVED').exists() and not (c/'SEND_REQUESTED').exists()


def test_evidence_tampering_blocks_delivery(ready):
    c,m,b=ready;runtime.close(c)
    approval=case_state.load_workflow_marker(c/'APPROVED','approved')
    m['assessment_sha256']='f'*64
    with pytest.raises(PilotBudgetStop):case_state.validate_delivery_policy(c,approval,recipient_reference=f'max_user_id:{OWNER_ID}')


def test_unknown_photo_is_not_automatic_privacy_pass(tmp_path,monkeypatch):
    monkeypatch.setattr(runtime,'policy',lambda:{'scope':{'reviewed_media_sha256':['sha256:'+'a'*64]}})
    monkeypatch.setattr(runtime,'record',lambda c:{'case_id':'new'})
    with pytest.raises(PilotBudgetStop,match='visual privacy'):
        runtime.verify_media(tmp_path,NS(ordered_media=[NS(sha256='sha256:'+'b'*64)]))
    runtime.verify_media(tmp_path,NS(ordered_media=[NS(sha256='sha256:'+'a'*64)]))


def test_disabled_policy_does_not_enable_showcase(monkeypatch,tmp_path):
    monkeypatch.delenv('AGROPIPE_SHOWCASE_ENABLED',raising=False)
    assert runtime.policy() is None and runtime.start(tmp_path) is False


def test_native_auto_delivery_sent_once(ready):
    import asyncio,intake
    c,m,b=ready;intake._last_attempt.clear()
    runtime.close(c)
    class FakeMAX:
        def __init__(self):self.calls=[]
        async def upload_file(self,path):return 'offline-upload'
        async def send_file(self,user_id,token,text=''):
            self.calls.append(user_id);return {'message':{'body':{'mid':'offline-showcase-mid'}}}
    api=FakeMAX()
    asyncio.run(intake._deliver_once(api,lambda *_:None))
    assert api.calls==[OWNER_ID] and (c/'SENT').is_file()
    assert case_state.load_workflow_marker(c/'SENT','sent')['mid']=='offline-showcase-mid'
    asyncio.run(intake._deliver_once(api,lambda *_:None));assert len(api.calls)==1


def test_expired_showcase_does_not_break_ordinary_pdf(tmp_path,monkeypatch):
    def expired():raise PilotBudgetStop('expired')
    monkeypatch.setattr(runtime,'policy',expired)
    assert runtime.record(tmp_path) is None
