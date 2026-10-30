import copy,json
import pytest
from PIL import Image
from pypdf import PdfReader
from agronomy.standard import tags,assess,AssessmentStop
from agronomy.render import presentation,render_assessment
from test_assessment_v3 import fixture

@pytest.mark.parametrize('text',['корни многочисленные','корни многочисленны'])
def test_roots(text):assert 'roots' in tags(dict(what=text,appearance='с прилипшей почвой',locus='корень'))
@pytest.mark.parametrize('text',['корни не многочисленные','возможно корни многочисленные','неизвестный объект'])
def test_uncertain(text):assert 'roots' not in tags(dict(what=text,appearance='',locus='корень'))
@pytest.mark.parametrize('crop',['winter_wheat','corn','sunflower'])
def test_four_photos_a4(tmp_path,crop):
 e,r=fixture(crop);e['frames']=[dict(e['frames'][0],file=f'{i}.jpg') for i in range(4)];photos={}
 for i,f in enumerate(e['frames']):
  p=tmp_path/f['file'];Image.new('RGB',(100,100),(i*40,100,50)).save(p);photos[f['file']]=p
 before=copy.deepcopy((e,r));a=assess(e,r,case_id='synthetic_001');html,doc=render_assessment(a,e,r,photos=photos);pdf=tmp_path/'report.pdf';doc.write_pdf(pdf)
 reader=PdfReader(pdf);assert len(reader.pages)==1 and len(reader.pages[0].images)==4
 assert abs(float(reader.pages[0].mediabox.height)-841.89)<1 and (e,r)==before

def test_exact_duplicates_only():
 e,r=fixture('corn','nutrition');a=assess(e,r,case_id='synthetic_001');a['diagnostics']+=copy.deepcopy(a['diagnostics']);before=copy.deepcopy(a);v=presentation(a)
 assert len(v['diagnostics'])==3 and a==before
 a['diagnostics'][-1]['field_check']+=' дополнительная проверка'
 assert len(presentation(a)['diagnostics'])==4

def test_overflow_manual_review_no_publication(tmp_path,monkeypatch):
 import template.render as renderer
 case=tmp_path/'synthetic_001';case.mkdir();(case/'case.json').write_text('{}')
 monkeypatch.setattr(renderer,'case_slug',lambda _: 'synthetic')
 def fail(*a,**k):raise AssessmentStop('V3 report exceeds one A4; review wording, no font shrink')
 monkeypatch.setattr(renderer,'render_report',fail)
 with pytest.raises(AssessmentStop):renderer.render_publication(str(case/'case.json'),case)
 assert not (case/'publication.json').exists() and not (case/'.CASE_MUTATION.json').exists()
 assert json.loads((case/'RENDER_MANUAL_REVIEW.json').read_text())['reason']=='a4_overflow'
