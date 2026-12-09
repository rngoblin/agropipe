"""Read-only knowledge inventory; scientific verification is never inferred from a URL."""
import argparse,json,hashlib
from pathlib import Path
import yaml
ROOT=Path(__file__).resolve().parents[1]
CROPS=['winter_wheat','corn','sunflower']

def inventory():
    rows=[]
    def add(crop,topic,path,coverage,provenance,runtime,limitations,status='UNVERIFIED',locator=None):
        p=ROOT/path
        rows.append(dict(crop=crop,topic=topic,file_path=str(p),relative_path=path,locator=locator,coverage=coverage,
                         verification_status=status,verification_scope='scientific content',provenance=provenance,
                         runtime_usage=runtime,known_limitations=limitations,
                         sha256=hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None))
    for crop in CROPS:
        path=f'v6/profiles/{crop}.json';data=json.loads((ROOT/path).read_text())
        for rel in data['relationships']:
            add(crop,'morphology / '+rel['id'],path,rel.get('indicator'),rel.get('source'),
                'v6.morphology.load_profile -> agronomy.standard.assess',
                'Qualitative relationship. HTTPS source is not evidence of reviewed scientific correctness.',locator=rel['id'])
        path=f'refbook/{crop}.yaml'
        if (ROOT/path).exists():
            data=yaml.safe_load((ROOT/path).read_text())
            def walk(value,trail):
                if isinstance(value,dict):
                    if 'item_id' in value:
                        add(crop,trail.split('.')[0],path,list(value),{'src':value.get('src'),'item_id':value['item_id']},
                            'CROPCALC loads context; CHECK_REASONING admits only reviewed named refs',
                            'Registry/review currently empty; memory values are not verified.',locator=trail)
                    for k,v in value.items():walk(v,trail+'.'+k if trail else k)
                elif isinstance(value,list):
                    for i,v in enumerate(value):walk(v,f'{trail}[{i}]')
            walk(data,'')
            add(crop,'growth-stage / base temperature',path,data.get('base_temp_c'),'refbook author memory',
                'CROPCALC.calc_vegetation','Schema validation is not scientific admission; unify knowledge_review before numeric recommendations.')
        else:add(crop,'crop-specific refbook',path,None,None,'not available','No winter wheat refbook in release.',status='MISSING')
        for topic,path,runtime,coverage in [
          ('nutrition','agronomy/standard.py','assess','patterns, nutrient levels0–2, application false'),
          ('diagnostic alternatives','agronomy/decisions.py','improve','deterministic alternatives and field checks'),
          ('recommendations / outlook','agronomy/decisions.py','improve','conditional, generic next actions'),
          ('evidence binding','v6/evidence.py','agronomy.pipeline.prepare','photo provenance and input hashes'),
          ('diagnostic safety policy','diagnostic_policy.py','CHECK_REASONING','unsupported claims/precision restrictions')]:
            add(crop,topic,path,coverage,'Versioned source code; tests are behavioral evidence only',runtime,
                'No independent agronomist review established by this sprint.')
        for topic in ['disease-specific diagnosis','pest-specific diagnosis','intervention thresholds','treatment constraints']:
            add(crop,topic,f'refbook/{crop}.yaml','Generic alternatives exist, verified dedicated coverage absent',None,
                'No verified crop/topic dataset admitted','Requires source locators and independent review; do not infer absence of symptoms from missing knowledge.',status='MISSING')
    gaps=[dict(priority='P0',topic='Unified scientific admission',action='Align numeric CROPCALC context with knowledge_review.item_state; retain existing schemas until reviewed.',crops=CROPS),
          dict(priority='P1',topic='Source registry and item review',action='Review smallest sunflower diagnostic/nutrition slice with agronomist; record source locator/digest/use.',crops=['sunflower']),
          dict(priority='P1',topic='Corn and winter wheat coverage',action='Review corn memory rows; define winter wheat reference scope before populating.',crops=['corn','winter_wheat']),
          dict(priority='P1',topic='Differential disease/pest and interventions',action='Define limits, confounders and evidence needs; no prescriptions from unverified memory.',crops=CROPS)]
    return dict(schema='agro.knowledge-inventory/v1',scientific_review_performed=False,status_vocabulary=['VERIFIED','UNVERIFIED','MISSING','OBSOLETE','NOT CONNECTED'],
                status_note='No scientific row marked VERIFIED; no unsupported OBSOLETE classification. NOT CONNECTED only when demonstrated, not synonymous with UNVERIFIED.',
                sources_registry=yaml.safe_load((ROOT/'refbook/sources.yaml').read_text()),
                review_registry={c:yaml.safe_load((ROOT/f'refbook/review/{c}.yaml').read_text()) for c in ['corn','sunflower']},
                rows=rows,prioritized_gaps=gaps)

def main():
    p=argparse.ArgumentParser();p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    a.output.write_text(json.dumps(inventory(),ensure_ascii=False,indent=2)+'\n')
if __name__=='__main__':main()
