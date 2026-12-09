"""Reproducible synthetic evidence-loss trace; no agronomic rule changes."""
import argparse,json,copy
from pathlib import Path
from .preparation_fixtures import fixture
from agronomy.standard import assess
from agronomy.render import presentation,photo_caption

def trace():
    e,r=fixture('corn','nutrition')
    donor=json.loads((Path(__file__).resolve().parents[1]/'fixtures/reasoning_nut_saratov.json').read_text())
    r['objects']=copy.deepcopy(donor['objects'][:1])
    for i,v in enumerate(r['objects'][0]['versions']):
        v.update(name=f'Синтетическая альтернативная версия {i}',pro='Синтетический различающий признак',contra='Сравнительных данных нет',distinguish='Проверить наблюдение',refs=['obs_01'])
    a=assess(e,r,case_id='synthetic_loss');v=presentation(a)
    assert a['accepted_comparisons'] and 'Синтетическая альтернативная версия' not in json.dumps(v,ensure_ascii=False)
    rows=[dict(id='accepted_comparisons',original=r['objects'],expected='Keep admitted distinctions traceable in client diagnostic view; not a request to assert a diagnosis.',actual=v['diagnostics'],loss_point='assessment diagnostics projection, before rendering',module='agronomy/standard.py:assess + agronomy/decisions.py:improve',correction='Define a reviewed semantic diagnostic view; preserve refs and contradictory evidence.',difficulty=3),
          dict(id='nutrition_detail',original=a['nutrition'],expected='Show selected nutrient-specific evidence/checks where scientifically admitted.',actual={'nutrition':v['nutrition'],'evidence':v['nutrition_evidence']},loss_point='presentation collapses per-nutrient detail',module='agronomy/render.py:presentation',correction='Design concise evidence-aware selection with agronomist; no new rules in this sprint.',difficulty=3)]
    for crop in ['winter_wheat','corn','sunflower']:
        for scenario in ['healthy','roots','contradictory']:
            ex,re=fixture(crop,scenario);asmt=assess(ex,re,case_id='synthetic_loss')
            rows.append(dict(id=crop+'_'+scenario,original=ex['observations'],expected='Preserve positive/negative evidence; contradicting polarity must block unattended publication.',actual={'coverage':asmt['coverage'],'chains':asmt['chains'],'publication':asmt['publication'],'view':presentation(asmt)},loss_point='No silent loss demonstrated for these known vocabulary examples; detail summarized',module='agronomy/standard.py:tags/assess',correction='Retain fixtures; expand only with reviewed new morphology corpus.',difficulty=2))
    return dict(schema='agro.evidence-loss-trace/v1',synthetic=True,scientific_review=False,rows=rows)

def main():
    p=argparse.ArgumentParser();p.add_argument('--output',type=Path,required=True);a=p.parse_args();a.output.write_text(json.dumps(trace(),ensure_ascii=False,indent=2)+'\n')
if __name__=='__main__':main()
