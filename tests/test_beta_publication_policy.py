"""Synthetic safety tests; never qualification evidence for a real crop."""
import copy
import pytest
from evals.preparation_fixtures import fixture
from agronomy.standard import assess, validate_publication, AssessmentStop
from autonomous import strict_reasons

@pytest.mark.parametrize('crop',['winter_wheat','corn','sunflower'])
@pytest.mark.parametrize('scenario',['healthy','nutrition','roots'])
def test_bounded_diagnostic_uncertainty(crop,scenario):
 e,r=fixture(crop,scenario);a=assess(e,r,case_id='synthetic')
 assert not strict_reasons((a,e,r),bounded_beta=True)
 assert validate_publication(a,e,r,case_id='synthetic',allow_unmapped=True)==()

@pytest.mark.parametrize('scenario',['insufficient','contradictory'])
def test_critical_uncertainty_rejected(scenario):
 e,r=fixture('winter_wheat',scenario);a=assess(e,r,case_id='synthetic')
 assert strict_reasons((a,e,r),bounded_beta=True)


def unmapped():
 e,r=fixture('winter_wheat','healthy')
 o=copy.deepcopy(e['observations'][0]);o.update(id='obs_02',what='Матовая поверхность',appearance='Матовая поверхность без измерения',polarity=None)
 e['observations'].append(o)
 for f in e['frames']:f['contains'].append('obs_02')
 return e,r


def test_omit_only_unused_observation_without_source_mutation():
 e,r=unmapped();before=copy.deepcopy((e,r));a=assess(e,r,case_id='synthetic');saved=copy.deepcopy(a)
 assert validate_publication(a,e,r,case_id='synthetic',allow_unmapped=True)==('obs_02',)
 assert (e,r)==before and a==saved
 assert not any('obs_02' in c['observation_ids'] for c in a['chains'])
 with pytest.raises(AssessmentStop):validate_publication(a,e,r,case_id='synthetic')

@pytest.mark.parametrize('change',['deviation','dose','contradiction'])
def test_omission_cannot_hide_significant_evidence(change):
 e,r=unmapped()
 if change=='deviation':e['observations'][-1]['polarity']={'value':'отклонение','basis':'видимый признак'}
 elif change=='dose':e['observations'][-1]['what']='Внести 50 кг/га'
 else:e['raw_tensions']=['Противоречивые наблюдения']
 try:a=assess(e,r,case_id='synthetic')
 except ValueError:return
 with pytest.raises(AssessmentStop):validate_publication(a,e,r,case_id='synthetic',allow_unmapped=True)


def test_treatment_directive_in_mapped_text_rejected():
 e,r=fixture();e['observations'][0]['what']+='; применить препарат'
 a=assess(e,r,case_id='synthetic')
 assert 'unverified_treatment_in_observation' in strict_reasons((a,e,r),bounded_beta=True)


def test_need_attention_preserves_other_cases(tmp_path):
 import owner_workflow_state as s
 from state_atomicity import atomic_write_json
 c=tmp_path/'one';c.mkdir();other=tmp_path/'two';other.mkdir()
 for p in (c,other):atomic_write_json(s.path_for(p),{'schema':s.SCHEMA,'status':'RUNNING','case_id':p.name})
 before=s.path_for(other).read_bytes()
 s.set_quality_decision(c,{'status':'MANUAL_REVIEW','reasons':['privacy'],'decision_id':'synthetic'})
 assert s.load(c)['current_stage']=='NEEDS_ATTENTION'
 assert s.path_for(other).read_bytes()==before


def test_bounded_pdf_never_copies_raw_recommendations(tmp_path):
 from agronomy.render import render_assessment
 from intake_case_builder import solid_jpeg
 e,r=fixture('winter_wheat','nutrition')
 e['observations'][0]['what']+=' СЕКРЕТНАЯ_СЫРАЯ_РЕКОМЕНДАЦИЯ'
 e['identification']['phase']['value']='кущение СЕКРЕТНАЯ_ФАЗА'
 a=assess(e,r,case_id='synthetic')
 image=tmp_path/'001.jpg';image.write_bytes(solid_jpeg((128,128),(30,100,30)))
 html,doc=render_assessment(a,e,r,photos={'001.jpg':image},allow_unmapped=True)
 assert 'СЕКРЕТНАЯ_СЫРАЯ_РЕКОМЕНДАЦИЯ' not in html and 'СЕКРЕТНАЯ_ФАЗА' not in html
 assert len(doc.pages)==1
