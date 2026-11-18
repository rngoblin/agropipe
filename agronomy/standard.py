"""Assessment V3.0: source-bound local reasoning; no provider or delivery authority.

This deliberately bounded vocabulary never fills missing observations. Unknown
features and contradictions require review rather than a guessed conclusion.
The accepted extraction/reasoning and their signed envelopes remain v2/v1.
"""
from __future__ import annotations
import hashlib,json,re
from pathlib import Path
from artifact_contracts import validate_extraction,validate_reasoning
from v6.crop import profile_crop
from v6.morphology import load_profile

SCHEMA='agro.assessment/v3.0'
VERSION='3.1.0'
CONDITIONS=('FAVORABLE','GENERALLY_FAVORABLE_WITH_LOCAL_CONCERNS','MIXED_REQUIRES_VERIFICATION','UNFAVORABLE','INSUFFICIENT_EVIDENCE')
CONDITION_RU=dict(zip(CONDITIONS,('Благоприятное на снятом участке','В целом благоприятное, есть локальный вопрос','Смешанная картина: нужна проверка','Неблагоприятные видимые признаки','Недостаточно данных')))
CROPS={'winter_wheat':'Озимая пшеница','corn':'Кукуруза','sunflower':'Подсолнечник'}
DIMS={'vegetative':'Побеги и листья','roots':'Корни','stand':'Посев','nutrition':'Признаки питания'}
NUTRIENTS={'N':('Азот','Развитие листьев и побегов'), 'P':('Фосфор','Энергетический обмен и раннее развитие'), 'K':('Калий','Осморегуляция и работа устьиц'), 'S':('Сера','Синтез серосодержащих соединений'), 'Mg':('Магний','Функционирование хлорофилла'), 'Ca':('Кальций','Структура тканей и рост'), 'Zn':('Цинк','Ферментные процессы и рост'), 'B':('Бор','Развитие тканей и репродуктивных органов'), 'Mn':('Марганец','Фотосинтетические и ферментные процессы'), 'Cu':('Медь','Ферментные и репродуктивные процессы'), 'Fe':('Железо','Перенос электронов и образование хлорофилла'), 'Mo':('Молибден','Азотный обмен')}
LEVELS={0:'NO_ACTION_INDICATED',1:'MONITOR',2:'VERIFY_NEED',3:'CONDITIONAL_INTERVENTION',4:'ACTION_SUPPORTED'}
NUTRITION_SOURCES={
 'winter_wheat':'https://agsci.psu.edu/aasl/plant-analysis/plant-tissue-total-analysis/interpretive-nutrient-levels-for-plant-analysis/wheat-winter',
 'corn':'https://extension.umn.edu/nutrient-management/fertilizing-corn-minnesota',
 'sunflower':'https://extension.umn.edu/nutrient-management/sunflower-fertilizer-guidelines'}
class AssessmentStop(ValueError):pass

def digest(value):
 return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()

def norm(s):return s.casefold().replace('ё','е')

def affirmed(text,pattern):
 """Do not interpret a negated/uncertain clause as a visible feature."""
 for clause in re.split(r'[.,;!?\n]',norm(text)):
  if re.search(pattern,clause) and not re.search(r'\b(?:не|нет|без|возможно|вероятно|отсутств\w*|неразлич\w*|невидим\w*|гипотез\w*)\b',clause):return True
 return False

def tags(o):
 # what carries the object; appearance carries independently observed features.
 text=o['what']+';'+o['appearance'];locus=o.get('locus');p=o.get('polarity') or {};result=[]
 green=affirmed(text,r'зелен\w*|развернут\w*.*лист|лист\w*.*развернут')
 if green and locus in {'лист','растение_целиком','рядок_массив'}:result.append('green')
 if locus in {'растение_целиком','стебель','лист'} and affirmed(text,r'раскуст|несколько побегов|боков\w* побег|кущени'):result.append('shoots')
 if locus in {'растение_целиком','стебель'} and affirmed(text,r'прямостояч\w* стеб|развит\w* стеб|видим\w* воротнич|развернут\w* лист'):result.append('architecture')
 if locus=='корень' and affirmed(text,r'корн\w* ос|мочка|узлов\w* корн|стержнев\w* кор|боков\w* кор|ветвлен|видим\w* корн|корни видны|корни многочисленны(?:е)?'):result.append('roots')
 if locus=='корень' and affirmed(text,r'(?:налипш|прилипш)\w* почв|почв\w*.*налипа|почв\w*.*корн'):result.append('adhesion')
 if locus=='рядок_массив' and affirmed(text,r'сомкнут|сплошной зелен|равномерн\w* покров'):result.append('cover')
 if affirmed(text,r'(?:разломе зерна|початк|корзинк|метелк|рыльц|бутон).*вид(?:ен|ны|на)|вид(?:ен|ны|на).*(?:початк|корзинк|метелк|рыльц|бутон)'):result.append('reproductive_structure')
 concern=affirmed(text,r'фиолет|усыхан|желто-бур|подсох|пожелт|хлороз|увядан|побур|деформац|полег|проплеш|пустот|отмиран|некроз')
 if concern and p.get('value')!='норма':result.append('root_concern' if locus=='корень' else 'concern')
 # A declared deviation is never erased by a positive phrase.
 if p.get('value')=='отклонение' and not any('concern' in x for x in result):result.append('unclassified_concern')
 return result

def stage_of(e,crop):
 phase=e['identification']['phase'];s=norm(phase.get('value') or '')
 if s in {stage for ref in load_profile(crop).values() for stage in ref.stages}:return {'value':s,'label':phase['value'],'kind':'OWNER_REPORTED' if phase.get('source') in {'text','voice'} else 'INFERRED','source':'extraction.identification.phase'}
 aliases={'winter_wheat':[(r'кущени','tillering'),(r'всход','emergence'),(r'трубк','stem_extension')], 'corn':[(r'вегетатив|листь|листов','vegetative'),(r'метел','tasseling'),(r'рыл|цветени','silking'),(r'налив','grain_fill')], 'sunflower':[(r'вегетатив|листь|листов','vegetative'),(r'бутон','bud'),(r'цветени','flowering'),(r'налив','seed_fill')]}
 for pattern,code in aliases[crop]:
  if re.search(pattern,s):return {'value':code,'label':phase['value'],'kind':'OWNER_REPORTED' if phase.get('source') in {'text','voice'} else 'INFERRED','source':'extraction.identification.phase'}
 return {'value':'unknown','label':'Фаза требует уточнения','kind':'UNKNOWN','source':'extraction.identification.phase'}

def knowledge(crop,tag):
 leaf={'winter_wheat':'wheat_leaf_stress','corn':'corn_leaf_nutrition','sunflower':'sunflower_leaf_water'}[crop]
 roots={'winter_wheat':'wheat_roots','corn':'corn_nodal_roots','sunflower':'sunflower_root_collar'}[crop]
 growth={'winter_wheat':'wheat_tillering','corn':'corn_v_stage','sunflower':'sunflower_stage'}[crop]
 if tag=='reproductive_structure':return ('corn_reproduction' if crop=='corn' else 'sunflower_stage' if crop=='sunflower' else growth),'vegetative','Видимые репродуктивные структуры показывают развитие растения','Помогают уточнить локальную фазу','Не определяют спелость всего поля, урожай или качество продукции','Проверить фазу на представительных растениях; перед уборкой выполнить полевые измерения'
 if tag=='green':return leaf,'vegetative','Зелёная листовая поверхность сохраняется','Поддерживает ассимиляцию и дальнейшее развитие','Цвет не устанавливает обеспеченность питанием','Сравнить новые листья и динамику окраски при следующем осмотре'
 if tag in {'shoots','architecture'}:return growth,'vegetative',('Боковые побеги формируют потенциальный стеблестой' if crop=='winter_wheat' else 'Видимая архитектура помогает оценить развитие растения'),'Положительный локальный признак развития','Не определяет продуктивность и сохранность всего посева','Уточнить фазу и сравнить развитие растений на учётных площадках'
 if tag=='cover':return growth,'stand','На кадре сформирован непрерывный покров','Поддерживает локальную оценку развития посева','Не заменяет измерение густоты и осмотр всего поля','Сравнить края, понижения и центр; учесть растения и побеги'
 if tag=='roots':return roots,'roots','Видимые корневые структуры — признак укоренения','Структурный признак укоренения, не измерение функции','Полная длина, масса, функция и здоровье не установлены','Выкопать с комом, отмыть корни; сравнить симптомные и внешне здоровые растения'
 if tag=='adhesion':return ('wheat_soil_adhesion' if crop=='winter_wheat' else roots),'roots','Налипание совместимо с корне-почвенным контактом','Повод сопоставить условия корневой зоны','Влажность, связность и выкопка влияют на налипание; волоски и здоровье не доказаны','Сравнить при одинаковой технике выкопки и отмыть корни'
 return roots if tag=='root_concern' else leaf,'roots' if tag=='root_concern' else 'nutrition','Видимый признак требует сравнения, причина не установлена','Динамика и распространение определяют срочность осмотра','Симптом неспецифичен: возможны стресс, травма или болезнь','Сравнить поражённые и внешне здоровые растения, осмотреть скрытые поверхности'

def assess(extraction,reasoning,*,case_id):
 e=validate_extraction(extraction);r=validate_reasoning(reasoning)
 try:crop=profile_crop(e)
 except ValueError as exc:raise AssessmentStop('unsupported or ambiguous crop') from exc
 profile=load_profile(crop);stage=stage_of(e,crop)
 frames={f['file']:f for f in e['frames']};obs={o['id']:o for o in e['observations']}
 if len(obs)!=len(e['observations']) or len(frames)!=len(e['frames']):raise AssessmentStop('duplicate evidence identity')
 blockers=[];chains=[];coverage={};observations=[]
 if e.get('raw_tensions'):blockers.append('contradictory_source_observations')
 for o in obs.values():
  other=obs.get(o.get('same_locus_as'))
  if other and {(o.get('polarity') or {}).get('value'),(other.get('polarity') or {}).get('value')}=={'норма','отклонение'}:
   blockers.append('contradictory_same_locus:'+o['id'])
 for oid,o in obs.items():
  kind='OBSERVED' if o['source']=='photo' else 'OWNER_REPORTED'
  if re.search(r'\d+(?:[.,]\d+)?\s*(?:%|кг/га|л/га|т/га)',o['what']+' '+o['appearance']):blockers.append('unverified_numeric_claim:'+oid)
  photos=sorted(f['file'] for f in e['frames'] if f['usable'] and f['slot'] in o['frames']) if kind=='OBSERVED' else []
  if kind=='OBSERVED' and (not photos or any(oid not in frames[p]['contains'] for p in photos)):raise AssessmentStop('observation/photo membership mismatch')
  if any(Path(p).name!=p for p in photos):raise AssessmentStop('noncanonical photograph')
  observations.append({'id':oid,'kind':kind,'what':o['what'],'appearance':o['appearance'],'photos':photos})
  ts=tags(o) if kind=='OBSERVED' else []
  # Support every significant observation, or explicitly block unattended publication.
  coverage[oid]=ts
  if not ts and kind=='OBSERVED':blockers.append('unmapped_observation:'+oid)
  if 'unclassified_concern' in ts:blockers.append('unmapped_concern:'+oid)
  polarity=(o.get('polarity') or {}).get('value')
  if polarity=='норма' and affirmed(o['what']+';'+o['appearance'],r'увядан|пожелт|некроз|побур|проплеш'):blockers.append('contradiction:'+oid)
  for tag in ts:
   rid,dim,interpretation,significance,limits,action=knowledge(crop,tag)
   if (tag=='shoots' and crop!='winter_wheat') or (tag=='reproductive_structure' and crop=='winter_wheat'):
    blockers.append('crop_feature_mismatch:'+oid);continue
   if rid not in profile:raise AssessmentStop('reference missing')
   positive=tag in {'green','shoots','architecture','cover','roots','reproductive_structure'} and polarity!='отклонение'
   chains.append({'id':oid+':'+tag,'observation_ids':[oid],'photo_ids':photos,'kind':'INFERRED','crop':crop,'relationship_id':rid,'reference':profile[rid].source,'feature':tag,'dimension':dim,'condition':'FAVORABLE' if positive else ('UNFAVORABLE' if 'concern' in tag else 'MIXED_REQUIRES_VERIFICATION'),'interpretation':interpretation,'significance':significance,'limitations':limits,'alternatives':list(profile[rid].alternatives),'action':action,'outlook':'Поддерживает локальное развитие при сохранении условий' if positive else 'Потенциал зависит от выяснения причины и динамики'})
 conditions={}
 for dim in DIMS:
  rows=[c for c in chains if c['dimension']==dim];pos=any(c['condition']=='FAVORABLE' for c in rows);neg=any(c['condition']=='UNFAVORABLE' for c in rows)
  status=('GENERALLY_FAVORABLE_WITH_LOCAL_CONCERNS' if pos and neg else 'UNFAVORABLE' if neg else 'FAVORABLE' if pos else 'MIXED_REQUIRES_VERIFICATION' if rows else 'INSUFFICIENT_EVIDENCE')
  if dim=='roots' and any(c['feature']=='adhesion' for c in rows):status='MIXED_REQUIRES_VERIFICATION'
  if dim=='nutrition' and neg:status='MIXED_REQUIRES_VERIFICATION'
  if dim=='nutrition' and not rows and any(c['feature']=='green' for c in chains):status='INSUFFICIENT_EVIDENCE'
  conditions[dim]={'category':status,'evidence_refs':[c['id'] for c in rows], 'scope':'только видимые органы/участки','note':'Видимая морфология отдельно от здоровья корней' if dim=='roots' else 'Обеспеченность элементами не установлена' if dim=='nutrition' else 'Не экстраполировать на всё поле'}
 positive=[c for c in chains if c['condition']=='FAVORABLE'];concerns=[c for c in chains if 'concern' in c['feature']]
 local_concerns=bool(concerns) and all(
  c['feature']=='concern' and re.search(r'единичн|один|одного',norm(obs[c['observation_ids'][0]]['what']+' '+(obs[c['observation_ids'][0]].get('count') or {}).get('note','')))
  for c in concerns)
 overall=('GENERALLY_FAVORABLE_WITH_LOCAL_CONCERNS' if local_concerns else 'MIXED_REQUIRES_VERIFICATION') if positive and concerns else 'FAVORABLE' if positive else 'UNFAVORABLE' if concerns else 'INSUFFICIENT_EVIDENCE'
 if blockers:overall='MIXED_REQUIRES_VERIFICATION' if chains else 'INSUFFICIENT_EVIDENCE'
 # Full accepted comparisons retained in the audit model, never numeric ranking.
 accepted=[]
 for obj in r.get('objects',[]):
  for v in obj['versions']:
   if not set(v.get('refs',[]))<=obs.keys():raise AssessmentStop('reasoning references unknown observation')
  accepted.append({'concern':obj['label'],'versions':[{k:v.get(k,[] if k=='refs' else '') for k in ('name','pro','contra','distinguish','refs')} for v in obj['versions']]})
 diagnostics=[]
 for c in concerns:
  oid=c['observation_ids'][0];o=obs[oid];txt=norm(o['what']+' '+o['appearance']+' '+o.get('location',''));local='кончик' in txt and 'нижн' in txt
  contra=[p['observation_ids'][0] for p in positive if p['feature'] in {'green','cover'}]
  labels=('Возраст листа / локальная травма','Питание или водный стресс','Инфекция / повреждение корней') if local else ('Среда / механическое повреждение','Нарушение питания или корневой зоны','Болезнь или вредитель')
  for i,label in enumerate(labels):
   diagnostics.append({'concern_id':c['id'],'name':label,'support_refs':[oid],'contradicting_refs':contra if i else [],'support':'Локальный сухой нижний кончик' if local and i==0 else 'Неспецифичный видимый стресс; причина не подтверждена','contradiction':'Зелёный фон не подтверждает системное поражение' if contra and i else 'Нет динамики и подтверждения причины','missing':'Динамика, распространение и осмотр скрытых поверхностей','plausibility':'СОГЛАСУЕТСЯ_С_ЛОКАЛЬНОСТЬЮ' if local and i==0 else 'ВОЗМОЖНО_ТРЕБУЕТ_ПРОВЕРКИ','field_check':('Осмотреть тот же ярус на невыкопанных растениях' if i==0 else 'Сопоставить зоны поля, влагу, историю и анализы' if i==1 else 'Осмотреть изнанку листа, отмытые корни и срез основания')})
 nutrition=[]
 for symbol,(name,role) in NUTRIENTS.items():
  triggers=[]
  for c in concerns:
   o=obs[c['observation_ids'][0]];s=norm(o['what']+' '+o['appearance']+' '+o.get('location',''))
   patterns={'N':r'нижн.*(?:пожелт|кончик)|пожелт.*нижн','P':r'фиолет','K':r'краев.*(?:хлороз|некроз)|кра[йя].*подсох','S':r'молод.*пожелт|пожелт.*молод','Mg':r'межжилк.*хлороз.*нижн|нижн.*межжилк','Ca':r'молод.*деформац','Zn':r'полос.*(?:светл|бел)|(?:светл|бел).*полос','B':r'точк.*рост.*(?:деформац|отмира)|верхуш.*отмира','Mn':r'межжилк.*хлороз','Cu':r'молод.*увядан','Fe':r'молод.*межжилк|межжилк.*молод','Mo':r'азотн.*обмен'}
   if re.search(patterns[symbol],s):triggers+=c['observation_ids']
  # Farmer-reported risk is a reason to verify, never an observed deficiency.
  reported_risks=[]
  for oid,o in obs.items():
   if o['source'] not in {'voice','text'}:continue
   risk_text=o['what']+';'+o['appearance']
   pattern=(r'песчан\w* почв|низк\w* органическ' if symbol=='S' else r'кисл\w* почв' if symbol=='Mg' else r'щелочн\w* почв|высок\w* ph' if symbol=='Zn' and crop=='corn' else r'засух|песчан\w* почв' if symbol=='B' and crop=='sunflower' else None)
   if pattern and affirmed(risk_text,pattern):reported_risks.append(oid)
  triggers+=reported_risks
  local_only=bool(triggers) and all('кончик' in norm(obs[x]['what']+' '+obs[x]['appearance']) for x in triggers)
  level=1 if local_only else 2 if triggers else 0
  if symbol=='Zn' and crop!='corn' and triggers:level=2
  nutrition.append({'nutrient':symbol,'name':name,'level':level,'level_name':LEVELS[level],'objective':role,'evidence_refs':sorted(set(triggers)),'stage':stage,'physiological_role':role,'verify':'Фаза, распределение симптомов, история питания; анализ почвы/ткани по местной методике','limitations':'Фото не подтверждает дефицит; нормы и региональные пороги не переносить из справочника','application_justified_now':False,'reference':NUTRITION_SOURCES[crop],'crop_relevance':('Особое внимание при подтверждённом риске; культура сама не является показанием' if (symbol,crop) in {('B','sunflower'),('Zn','corn')} else 'Рассматривать только при признаках, рисках или анализах')})
 outlook='ELEVATED_DEVELOPMENT_RISK' if concerns and not positive else 'CONDITIONAL_POTENTIAL' if positive and concerns else 'FAVORABLE_INDICATORS' if positive else 'INSUFFICIENT_EVIDENCE'
 if blockers or stage['value']=='unknown':outlook='INSUFFICIENT_EVIDENCE'
 next_action={'winter_wheat':'Весной повторить учёт живых растений и побегов; осмотреть новые корни и узел кущения','corn':'В следующей фазе сравнить листья, устойчивость и корни; уточнить фазу до решения о питании','sunflower':'В следующей фазе проверить листья, верхушку, корзинку и основание стебля'}[crop]
 if any(c['feature']=='reproductive_structure' for c in chains):next_action='Перед следующим решением проверить фазу на разных участках; готовность к уборке — по полевым измерениям, не фото'
 refs=[c['id'] for c in chains]
 actions=[{'priority':1,'what':'Сравнить симптомные и внешне здоровые растения' if concerns else 'Зафиксировать точки осмотра и повторить наблюдение за развитием','why':'Проверить распространение и динамику видимого признака' if concerns else 'Установить, сохраняются ли благоприятные признаки','when':'При ближайшем осмотре; при нарастании очагов — приоритетно','decision_change':'Рост очага или увядание — повод для приоритетного осмотра' if concerns else 'Новое отклонение переводит наблюдение в диагностику','evidence_refs':refs},
 {'priority':2,'what':'Отмыть корни и осмотреть основание; учесть растения, побеги и влагу' if any(c['dimension']=='roots' for c in chains) else 'Осмотреть скрытые органы; уточнить фазу, влагу и историю поля','why':'Отделить видимую форму от здоровья и почвенных ограничений','when':'До любого вмешательства в питание или защиту','decision_change':'Решение меняют подтверждённая причина и анализы, не цвет листа','evidence_refs':refs},
 {'priority':3,'what':next_action,'why':'Оценить сохранность и дальнейшее развитие','when':'При наступлении указанной фазы, не по календарному предположению','decision_change':'Сохранность, новые органы, влага и анализы определяют следующий шаг','evidence_refs':refs}]
 owner=[]
 for name,v in e.get('field_context',{}).items():
  if isinstance(v,dict) and v.get('source') in {'voice','text'} and v.get('value') is not None:owner.append({'kind':'OWNER_REPORTED','source':'extraction.field_context.'+name,'value':v['value']})
 if e.get('field_context',{}).get('treatments'):owner.append({'kind':'OWNER_REPORTED','source':'extraction.field_context.treatments','value':e['field_context']['treatments']})
 if not chains:blockers.append('insufficient_evidence')
 result={'schema':SCHEMA,'standard_version':VERSION,'case_id':case_id,'crop':crop,'crop_label':CROPS[crop],'crop_identity_kind':'OWNER_REPORTED' if e['identification']['crop'].get('source') in {'voice','text'} else 'INFERRED','stage':stage,'scope':'Изображённые растения и участки, не всё поле','sources':{'extraction':digest(e),'reasoning':digest(r),'profile':digest([vars(v) for v in profile.values()])},'observations':observations,'owner_reported':owner,'coverage':coverage,'chains':chains,'condition':{'overall':overall,'dimensions':conditions},'diagnostics':diagnostics,'accepted_comparisons':accepted,'nutrition':nutrition,'outlook':{'category':outlook,'evidence_refs':refs,'conditions':'Сохранение развития при подходящих условиях; подтвердить фазу и историю поля','limits':('Урожай и зимняя сохранность не прогнозируются' if crop=='winter_wheat' else 'Конечный урожай не прогнозируется' if crop=='corn' else 'Урожай семян и масличность не прогнозируются'),'seasonal_context':e['timing']['date_survey']},'actions':actions,'unknown':['Полнота обследования поля','Физиологическая активность корней','Обеспеченность элементами без анализов','Урожай и зимняя сохранность','Масса корней и отношение корней к побегам'],'publication':{'automatic_allowed':not blockers,'blockers':sorted(set(blockers)),'delivery_authority':False}}

 from .decisions import improve
 return improve(result)

def validate(value,extraction,reasoning,*,case_id,automatic=False):
 expected=assess(extraction,reasoning,case_id=case_id)
 if value!=expected:raise AssessmentStop('assessment differs from source-bound V3 projection')
 if automatic and not value['publication']['automatic_allowed']:raise AssessmentStop('manual review: '+','.join(value['publication']['blockers']))
 return value


def validate_publication(value, extraction, reasoning, *, case_id, allow_unmapped=False):
 """Validate immutable sources before permitting only unused observation omission.

 No assessment/reasoning rewrite. Contradictions, numeric claims, unclassified
 concerns and insufficient evidence always retain their original stop condition.
 """
 validate(value, extraction, reasoning, case_id=case_id)
 blockers=value['publication']['blockers']
 if not allow_unmapped:
  if blockers:raise AssessmentStop('critical assessment review required')
  return ()
 omitted=[]
 for reason in blockers:
  if not reason.startswith('unmapped_observation:'):
   raise AssessmentStop('critical assessment review required')
  oid=reason.split(':',1)[1]
  rows=[o for o in extraction['observations'] if o['id']==oid]
  if (len(rows)!=1 or (rows[0].get('polarity') or {}).get('value')=='отклонение'
      or any(oid in c['observation_ids'] for c in value['chains'])):
   raise AssessmentStop('cannot omit significant evidence')
  omitted.append(oid)
 return tuple(sorted(omitted))
