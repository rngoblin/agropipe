"""Synthetic behavioral fixtures, not agronomic ground truth."""
import json
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]

def fixture(crop='corn',scenario='healthy'):
 e=json.loads((ROOT/'fixtures/extraction_kukuruza_silos.json').read_text())
 r=json.loads((ROOT/'fixtures/reasoning_kukuruza_silos.json').read_text())
 e['identification']['crop'].update(value={'corn':'кукуруза','winter_wheat':'озимая пшеница','sunflower':'подсолнечник'}[crop])
 e['identification']['phase'].update(value='кущение' if crop=='winter_wheat' else 'вегетативная фаза')
 e['observations']=e['observations'][:1];o=e['observations'][0]
 o.update(id='obs_01',morphotype='иное',what='зелёная листовая пластинка',appearance='зелёные развёрнутые листья',source='photo',frames=['РАСТЕНИЕ'],locus='лист',same_locus_as=None,polarity={'value':'норма','feature':'зелёные листья','comparison_kind':'ожидаемый_вид','comparison':'соседние листья зелёные'})
 e['frames']=[dict(slot='РАСТЕНИЕ',file='001.jpg',usable=True,quality_note='synthetic',scale_reference=None,persons_in_frame=False,contains=['obs_01'])]
 e['raw_tensions']=[]
 r['objects']=[];r['conflicts']=[];r.pop('morphology',None)
 if scenario=='nutrition':o.update(what='межжилковый хлороз молодых листьев',appearance='светлые полосы на молодых листьях',location='молодой лист',polarity={**o['polarity'],'value':'отклонение'})
 if scenario=='roots':o.update(what='корневая система',appearance='побурение и деформация корней',locus='корень',polarity={**o['polarity'],'value':'отклонение'})
 if scenario=='insufficient':o.update(what='неразличимый орган',appearance='изображение размыто',polarity=None)
 if scenario=='contradictory':o.update(appearance='пожелтевшие листья; увядание',polarity={**o['polarity'],'value':'норма'})
 return e,r

