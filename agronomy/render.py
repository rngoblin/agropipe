"""One fixed-size A4; overflow fails rather than truncating or shrinking text."""
from pathlib import Path
import re
from jinja2 import Environment,FileSystemLoader,StrictUndefined
from weasyprint import HTML
from .standard import validate,AssessmentStop,CONDITION_RU,DIMS

HERE=Path(__file__).resolve().parent
OUTLOOK={'FAVORABLE_INDICATORS':'Есть благоприятные признаки развития','CONDITIONAL_POTENTIAL':'Потенциал условный: важны динамика и условия','ELEVATED_DEVELOPMENT_RISK':'Повышенный риск дальнейшего развития','INSUFFICIENT_EVIDENCE':'Для оценки перспективы данных недостаточно'}
SHORT={'FAVORABLE':'благоприятно в кадре','GENERALLY_FAVORABLE_WITH_LOCAL_CONCERNS':'есть локальные вопросы','MIXED_REQUIRES_VERIFICATION':'требует проверки','UNFAVORABLE':'есть неблагоприятные признаки','INSUFFICIENT_EVIDENCE':'данных недостаточно'}

def presentation(a):
 chains=a['chains'];positive={c['feature'] for c in chains if c['condition']=='FAVORABLE'}
 concerns=[c for c in chains if 'concern' in c['feature']]
 blocked=bool(a['publication']['blockers'])
 if blocked:
  conclusion='Оценку ограничивают неполные или противоречивые данные; сначала нужен повторный осмотр.'
 elif a['condition']['overall']=='GENERALLY_FAVORABLE_WITH_LOCAL_CONCERNS':
  conclusion='Развитие на снятом участке имеет благоприятные признаки; локальное изменение листа требует проверки динамики, а не немедленной обработки.'
 elif concerns:
  conclusion='Видимые отклонения требуют установить распространение и причину; решение о вмешательстве зависит от сравнения растений.'
 else:
  conclusion='Видимые органы поддерживают положительную оценку развития на снятом участке. Нового основания для вмешательства не выявлено.'
 diagnostics=[dict(d,plausibility_ru='Согласуется с локальностью' if d['plausibility']=='СОГЛАСУЕТСЯ_С_ЛОКАЛЬНОСТЬЮ' else 'Возможная версия') for d in a['diagnostics']]
 # Coalesce only byte-identical visible diagnostic rows; source chains remain intact.
 fields=('name','plausibility_ru','support','contradiction','field_check')
 diagnostics=list({tuple(d[k] for k in fields):d for d in reversed(diagnostics)}.values())[::-1]
 triggered=[n for n in a['nutrition'] if n['level']>0]
 decision=('Сначала наблюдать динамику' if triggered and all(n['level']==1 for n in triggered) else 'Сначала проверить потребность' if triggered else 'Дополнительное внесение не обосновано')
 # Crop-stage physiology is conditional context, not a diagnosis or a dose.
 if a['stage']['value']=='unknown':
  strategy='Уточнить фазу: без неё потребность и срок решения не определяются.'
 elif a['crop']=='winter_wheat' and a['stage']['value'] in {'emergence','tillering'}:
  strategy='Азот поддерживает листья и побеги, фосфор — раннее укоренение, калий — водный режим; потребность зависит от запасов почвы и истории.'
 elif a['crop']=='winter_wheat':
  strategy='При развитии стебля важны листовая поверхность и водный режим. Азот и серу оценивать по состоянию посева, фосфор и калий — по доступности в корневой зоне.'
 elif a['crop']=='corn' and a['stage']['value']=='vegetative':
  strategy='Для развития листьев важны азот и сера, для раннего роста — доступный фосфор, для водного режима — калий. Цинк проверять при почвенном риске и характерном рисунке симптомов.'
 elif a['crop']=='corn':
  strategy='В репродуктивной фазе важны сохранение листовой поверхности и водный режим; прежние схемы ранних подкормок не переносить без оценки фазы и потребности.'
 else:
  strategy='Питание должно поддерживать листья и корни без избыточного азота. Фосфор и калий оценивать по условиям корневой зоны; серу и бор — при признаках или почвенном риске.'
 evidence=('Единичный кончик не доказывает дефицит; при распространении проверить ярусы, влагу и историю.' if any(n['level']==1 for n in triggered) else 'Устойчивый рисунок симптомов после полевого осмотра — основание для целевого анализа.' if triggered else 'Решение пересмотреть при устойчивом симптоме или подтверждённом почвенном риске.')
 return {'conclusion':conclusion,'diagnostics':diagnostics,'concerns':concerns,'nutrition':decision+'. '+strategy,'nutrition_evidence':evidence,'outlook':a['outlook']['conditions']}

def photo_caption(frame,e):
 rows=[o for o in e['observations'] if o['id'] in frame['contains'] and o.get('source')=='photo'
       and not re.search(r'не\s+(?:видн|различим|показан)',o.get('what','')+' '+o.get('appearance',''),re.I)]
 import json
 text=json.dumps(rows,ensure_ascii=False).casefold()
 if frame['slot']=='ВПЛОТНУЮ' and any(o.get('locus')=='корень' for o in rows):return 'Корни вблизи'
 if frame['slot']=='ПОЛЕ':return 'Общий вид посева'
 if frame['slot'] in {'ВПЛОТНУЮ','РЯДОК'}:return 'Листовой покров вблизи' if any(o.get('locus') in {'лист','рядок_массив'} for o in rows) else 'Органы растения вблизи'
 if frame['slot']=='РАСТЕНИЕ' and any(o.get('locus')=='корень' for o in rows):return 'Выкопанные растения и корни' if 'выкоп' in text else 'Растения и видимые корни'
 return frame['slot'].capitalize()

def render_assessment(a,e,r,*,photos,automatic=True,allow_unmapped=False):
 validate(a,e,r,case_id=a['case_id'],automatic=automatic and not allow_unmapped)
 omitted=()
 if allow_unmapped:
  from .standard import validate_publication
  omitted=validate_publication(a,e,r,case_id=a['case_id'],allow_unmapped=True)
 if any(x.startswith('unverified_numeric_claim:') for x in a['publication']['blockers']):raise AssessmentStop('unverified numerical claim cannot be rendered')
 files=[f for f in e['frames'] if f['usable']]
 if set(photos)!={f['file'] for f in files}:raise AssessmentStop('render photo set mismatch')
 # Validate every analyzed usable frame; only PDF display is limited.
 if not files:raise AssessmentStop('no usable photographs')
 for f in files:
  p=Path(photos[f['file']])
  if p.is_symlink() or not p.is_file():raise AssessmentStop('unsafe photo')
  from PIL import Image
  try:
   with Image.open(p) as image:image.verify()
  except (OSError,ValueError):raise AssessmentStop('unreadable photograph; render refused') from None
 from .photo_selection import select_frames
 selected=select_frames(e)
 env=Environment(loader=FileSystemLoader(HERE),autoescape=True,undefined=StrictUndefined)
 html=env.get_template('report_v3.html.j2').render(bounded_diagnostic=allow_unmapped,omitted_observations=omitted,a=a,v=presentation(a),dims=DIMS,short=SHORT,
   photos=[{'id':'F'+str(i),'uri':Path(photos[f['file']]).resolve().as_uri(),'slot':f['slot'],'caption':photo_caption(f,e)} for i,f in selected],analyzed_photo_count=len(files),fonts=(HERE.parent/'template/fonts').as_uri())
 doc=HTML(string=html,base_url=str(HERE)).render()
 if len(doc.pages)!=1:raise AssessmentStop('V3 report exceeds one A4; review wording, no font shrink')
 return html,doc
