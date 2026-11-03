import copy
import pytest
from PIL import Image
from agronomy.render import photo_caption,render_assessment,presentation
from agronomy.standard import assess,AssessmentStop
from evals.preparation_fixtures import fixture

def test_caption_does_not_claim_invisible_roots():
    e,r=fixture('winter_wheat','roots');o=e['observations'][0]
    o.update(what='корни не видны',appearance='не показаны')
    e['frames'][0]['slot']='ВПЛОТНУЮ'
    assert photo_caption(e['frames'][0],e)!='Корни вблизи'

def test_broken_photo_refuses_pdf(tmp_path):
    e,r=fixture();a=assess(e,r,case_id='synthetic');p=tmp_path/'001.jpg';p.write_bytes(b'not an image')
    with pytest.raises(AssessmentStop,match='unreadable'):render_assessment(a,e,r,photos={'001.jpg':p})

def test_distinct_claims_preserved_even_when_same_name():
    e,r=fixture('corn','nutrition');a=assess(e,r,case_id='synthetic')
    another=copy.deepcopy(a['diagnostics'][0]);another['support']+=' дополнительное свидетельство'
    a['diagnostics'].append(another)
    assert len(presentation(a)['diagnostics'])==4

def test_missing_photo_refuses(tmp_path):
    e,r=fixture();a=assess(e,r,case_id='synthetic')
    with pytest.raises(AssessmentStop,match='photo set'):render_assessment(a,e,r,photos={})

def test_no_repeated_no_application_sentence(tmp_path):
    e,r=fixture();a=assess(e,r,case_id='synthetic');p=tmp_path/'001.jpg';Image.new('RGB',(40,40)).save(p)
    html,doc=render_assessment(a,e,r,photos={'001.jpg':p})
    assert html.count('внесение не обосновано')==1
