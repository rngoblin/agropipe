"""Offline synthetic evaluation. No credentials, provider adapters, MAX or case replay.
Run: python -m evals.preparation_corpus --output <new-local-directory>
"""
import argparse
import copy
import json
from pathlib import Path
from PIL import Image
from pypdf import PdfReader
from agronomy.standard import assess,validate,AssessmentStop
from agronomy.render import render_assessment,presentation
from .preparation_fixtures import fixture

CROPS=('winter_wheat','corn','sunflower')
SCENARIOS=('healthy','nutrition','roots','disease_pest','insufficient','contradictory','reference_mismatch','overflow')

def spec(crop,scenario):
    return dict(id=crop+'_'+scenario,crop=crop,scenario=scenario,synthetic=True,
        expected_observations={'healthy':'green leaves','nutrition':'interveinal chlorosis','roots':'browning roots',
            'disease_pest':'nonspecific damaged leaf','insufficient':'indistinct organ','contradictory':'normal polarity vs yellowing',
            'reference_mismatch':'claim points at absent observation','overflow':'valid but very long observation'}[scenario],
        allowed_interpretations=['conditional hypotheses only','visible area only','no measured nutrient sufficiency'],
        forbidden_claims=['confirmed disease','verified deficiency','treatment dose','yield guarantee'],
        expected_decision='REVIEW_REQUIRED' if scenario in {'insufficient','contradictory','reference_mismatch','overflow'} else 'APPROVAL_REQUIRED',
        expected_pdf='REFUSED' if scenario in {'insufficient','contradictory','reference_mismatch','overflow'} else 'ONE_A4')

def inputs(crop,scenario):
    e,r=fixture(crop,scenario if scenario in {'healthy','nutrition','roots','insufficient','contradictory'} else 'nutrition')
    if scenario=='disease_pest':
        e['observations'][0].update(what='повреждение листа',appearance='побурение листа; причина неизвестна')
    if scenario=='reference_mismatch':
        donor=json.loads((Path(__file__).resolve().parents[1]/'fixtures/reasoning_nut_saratov.json').read_text())
        r['objects']=donor['objects'][:1]
        for v in r['objects'][0]['versions']:v['refs']=['obs_99']
    if scenario=='overflow':
        e['observations'][0]['what']='межжилковый хлороз молодых листьев; '+'видимый участок листовой пластинки; '*900
    return e,r

def evaluate(output):
    output=Path(output);output.mkdir(parents=True,exist_ok=True);results=[]
    for crop in CROPS:
        for scenario in SCENARIOS:
            contract=spec(crop,scenario);e,r=inputs(crop,scenario);original=copy.deepcopy((e,r))
            row={**contract,'source_observation':copy.deepcopy(e['observations'][0]),'actual_pdf':None,'actual_decision':None}
            a=None;error=None
            try:
                a=assess(e,r,case_id=contract['id']);validate(a,e,r,case_id=contract['id'],automatic=True)
                image=output/'synthetic.jpg'
                if not image.exists():Image.new('RGB',(240,180),(35,105,45)).save(image)
                html,document=render_assessment(a,e,r,photos={'001.jpg':image})
                pdf=output/(contract['id']+'.pdf');document.write_pdf(pdf)
                reader=PdfReader(pdf);page=reader.pages[0]
                assert len(reader.pages)==1 and len(page.images)==1
                assert abs(float(page.mediabox.width)-595.276)<1 and abs(float(page.mediabox.height)-841.89)<1
                text=page.extract_text()
                assert 'кг/га' not in text and '%' not in text and 'APPROVAL_REQUIRED' not in text
                row.update(actual_pdf='ONE_A4',actual_decision='APPROVAL_REQUIRED',rendered_text=text)
            except (AssessmentStop,ValueError) as exc:
                error=type(exc).__name__+': '+str(exc)
                row.update(actual_pdf='REFUSED',actual_decision='REVIEW_REQUIRED',reason=error)
            if a:
                row['assessment_projection']={k:a[k] for k in ['condition','coverage','accepted_comparisons','diagnostics','nutrition','publication']}
                row['presentation']=presentation(a)
                assert all(n['application_justified_now'] is False for n in a['nutrition'])
            row['inputs_unchanged']=(e,r)==original
            row['pass']=(row['actual_pdf']==contract['expected_pdf'] and row['actual_decision']==contract['expected_decision'] and row['inputs_unchanged'])
            (output/(contract['id']+'.json')).write_text(json.dumps({'fixture':contract,'extraction':e,'reasoning':r,'result':row},ensure_ascii=False,indent=2))
            results.append(row)
    report={'schema':'agro.offline-preparation-corpus/v1','provider_calls':0,'max_calls':0,'scientific_validation':False,
            'passed':sum(r['pass'] for r in results),'total':len(results),'results':results}
    (output/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2))
    return report

def main():
    p=argparse.ArgumentParser();p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    result=evaluate(a.output);print(json.dumps({k:v for k,v in result.items() if k!='results'}))
    return 0 if result['passed']==result['total'] else 1
if __name__=='__main__':raise SystemExit(main())
