import copy
import pytest
from test_assessment_v3 import fixture
from agronomy.standard import assess,validate,AssessmentStop
from agronomy.render import presentation,photo_caption

@pytest.mark.parametrize('crop',['winter_wheat','corn','sunflower'])
@pytest.mark.parametrize('scenario',['healthy','nutrition','roots','insufficient','contradictory'])
def test_decisions_across_crops(crop,scenario):
 e,r=fixture(crop,scenario);a=assess(e,r,case_id='v31_'+crop)
 assert a['schema']=='agro.assessment/v3.0' and a['standard_version']=='3.1.0'
 assert all(v['note'] and 'благоприятно в кадре' not in v['note'].lower() for v in a['condition']['dimensions'].values())
 for key in ['support','contradiction','missing','field_check']:
  rows=a['diagnostics'];assert len({d[key] for d in rows})==len(rows)
 assert 'Потенциал условный: важны динамика и условия' not in presentation(a)['outlook']
 assert all(x['why'] and x['when'] and x['decision_change'] and x['evidence_refs'] for x in a['actions']) or not a['chains']
 if scenario in {'insufficient','contradictory'}:
  with pytest.raises(AssessmentStop):validate(a,e,r,case_id=a['case_id'],automatic=True)
 else:validate(a,e,r,case_id=a['case_id'],automatic=True)
 for n in a['nutrition']:
  assert not n['application_justified_now'] and n['level']<=2
  assert 'Сначала' in n['verify'] or 'наблюдение' in n['verify']

def test_local_tip_has_distinct_checks_and_no_automatic_lab():
 e,r=fixture('winter_wheat','nutrition');o=e['observations'][0]
 o.update(what='единичный подсохший кончик нижнего листа',appearance='кончик сухой, остальная пластинка зелёная',location='нижний ярус')
 a=assess(e,r,case_id='local_tip')
 assert 'неразличимы' in a['diagnostics'][0]['contradiction']
 assert len({d['field_check'] for d in a['diagnostics']})==3
 assert all('анализ' not in d['field_check'].lower() for d in a['diagnostics'])
 assert 'если после осмотра' in a['actions'][1]['decision_change']
 assert 'симптом на новых листьях' in a['actions'][0]['decision_change']
 assert 'При осеннем осмотре' in a['actions'][2]['what']
 assert 'Сначала сравнить' in next(n for n in a['nutrition'] if n['nutrient']=='N')['verify']

def test_root_concern_does_not_get_leaf_tip_diagnoses():
 e,r=fixture('corn','roots');a=assess(e,r,case_id='root')
 assert all('нижний' not in d['support'] for d in a['diagnostics'])
 assert 'корней' in a['outlook']['conditions']
 assert 'с комом' in a['actions'][0]['what']

def test_nutrition_varies_with_stage_without_invented_application():
 e,r=fixture('corn');a=assess(e,r,case_id='stage')
 assert 'раннего роста' in presentation(a)['nutrition']
 e['identification']['phase']['value']='silking';b=assess(e,r,case_id='stage')
 assert 'репродуктивной фазе' in presentation(b)['nutrition']
 assert 'раннего роста' not in presentation(b)['nutrition']
 assert not any(n['application_justified_now'] for n in b['nutrition'])

def test_revised_fields_are_still_checked_against_evidence():
 e,r=fixture();a=assess(e,r,case_id='edited')
 a['condition']['dimensions']['roots']['note']='Корни здоровы, поглощение высокое'
 with pytest.raises(AssessmentStop):validate(a,e,r,case_id='edited',automatic=True)

def test_caption_does_not_invent_excavation():
 e,r=fixture('winter_wheat','roots');f=e['frames'][0]
 assert photo_caption(f,e)=='Растения и видимые корни'
 e['observations'][0]['location']='выкопанные растения'
 assert photo_caption(f,e)=='Выкопанные растения и корни'
