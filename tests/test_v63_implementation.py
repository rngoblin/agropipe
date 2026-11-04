import copy
from dataclasses import replace
import pytest
from PIL import Image
from evals.preparation_fixtures import fixture
from agronomy.standard import assess
from agronomy.photo_selection import select_frames
from agronomy.render import render_assessment
from v6.quality_gate import GateEvidence,evaluate
from v6.financial_plan import Assumptions,plan_case
from v6.decision_trace import project


def inputs(n=4,crop='winter_wheat'):
    e,r=fixture(crop)
    e['frames']=[{**copy.deepcopy(e['frames'][0]),'file':f'{i:03d}.jpg'} for i in range(1,n+1)]
    e['media_meta']['photo_count']=n
    return e,r,assess(e,r,case_id='synthetic')

@pytest.mark.parametrize('n',[4,5,6])
def test_all_frames_preserved_pdf_selection(n,tmp_path):
    e,r,a=inputs(n);before=copy.deepcopy(e)
    photos={}
    for f in e['frames']:
        p=tmp_path/f['file'];Image.new('RGB',(30,30),'green').save(p);photos[f['file']]=p
    html,doc=render_assessment(a,e,r,photos=photos)
    assert len(select_frames(e))==4 and html.count('<img ')==4
    assert e==before and len(e['frames'])==n and len(doc.pages)==1
    assert abs(doc.pages[0].width-793.7)<1 and abs(doc.pages[0].height-1122.5)<1


def evidence(e):
    return GateEvidence('synthetic','synthetic',True,False,True,True,tuple(f['file'] for f in e['frames']),1,True,True,True,True,'NOT_REQUESTED')


def test_quality_pass_is_not_delivery_authorization():
    e,r,a=inputs();v=evaluate(evidence(e),a,e,r)
    assert v['decision']=='QUALITY_PASS' and not v['delivery_authorized']

@pytest.mark.parametrize('change',[{'privacy_pass':False},{'excluded':True},{'eligible_after_cutoff':False},{'signed_stages_complete':False},{'pdf_pages':2},{'accounting_reconciled':False},{'financial_policy_approved':False},{'delivery_state':'SENT'},{'delivery_state':'AMBIGUOUS'},{'expected_case_id':'other'}])
def test_gate_manual_review(change):
    e,r,a=inputs();assert evaluate(replace(evidence(e),**change),a,e,r)['decision']=='MANUAL_REVIEW'


def test_missing_analyzed_frame_fails():
    e,r,a=inputs();v=replace(evidence(e),photo_names=('001.jpg','002.jpg','003.jpg','other.jpg'))
    assert 'all_photos_analyzed' in evaluate(v,a,e,r)['reasons']

@pytest.mark.parametrize('crop',['winter_wheat','corn','sunflower'])
def test_trace_preserves_observation_and_limits(crop):
    e,r,a=inputs(crop=crop);trace=project(a,e,r)
    assert len(trace['conclusions'])==len(a['chains'])
    for original,row in zip(a['chains'],trace['conclusions']):
        assert row['interpretation']==original['interpretation']
        assert row['uncertainty']==original['limitations']
        assert row['alternatives']==original['alternatives']


def test_assumption_approval_is_not_tariff_verification():
    with pytest.raises(ValueError):plan_case(Assumptions(5,25),stages={},spent_micro=5996715,reserved_micro=0)
    v=plan_case(Assumptions(5,25,'synthetic-only',True),stages={'extraction':(10000,2000),'reasoning':(10000,3000)},spent_micro=5996715,reserved_micro=0)
    assert v['estimated_cost_micro']==225000 and v['reconciled_actual_cost_micro'] is None and not v['dispatch_authorized']

@pytest.mark.parametrize('spent,stages',[(300000000,{'extraction':(1,1),'reasoning':(1,1)}),(5996715,{'extraction':(1000000,128000),'reasoning':(1000000,128000)})])
def test_budget_and_case_ceiling(spent,stages):
    with pytest.raises(ValueError):plan_case(Assumptions(5,25,'synthetic',True),stages=stages,spent_micro=spent,reserved_micro=0)

@pytest.mark.parametrize('n',[3,4,5,6,7])
def test_optin_intake_count(n,tmp_path,monkeypatch):
    import intake
    monkeypatch.setenv('AGROPIPE_V63_INTAKE','1')
    calls=[]
    monkeypatch.setattr(intake.media_retention,'validate_media_invariants',lambda *a,**k:calls.append(k) or {})
    if n in (3,7):
        with pytest.raises(intake.CaseCommitBlocked):intake._assert_media_ready_for_commit(tmp_path,n,0)
        assert not calls
    else:intake._assert_media_ready_for_commit(tmp_path,n,0);assert calls
