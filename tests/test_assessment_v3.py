import copy,json,hashlib
from pathlib import Path
import pytest
from agronomy.standard import assess,validate,AssessmentStop,SCHEMA
from agronomy.render import render_assessment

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

@pytest.mark.parametrize('crop',['winter_wheat','corn','sunflower'])
@pytest.mark.parametrize('scenario',['healthy','nutrition','roots','insufficient','contradictory'])
def test_three_crops_five_scenarios(crop,scenario):
 e,r=fixture(crop,scenario);before=copy.deepcopy((e,r));a=assess(e,r,case_id='new_001')
 assert (e,r)==before and a['schema']==SCHEMA
 assert len(a['nutrition'])==12 and not any(n['application_justified_now'] for n in a['nutrition'])
 assert a['publication']['delivery_authority'] is False
 assert set(a['condition']['dimensions'])=={'vegetative','roots','stand','nutrition'}
 for c in a['chains']:
  assert c['observation_ids']==['obs_01'] and c['photo_ids']==['001.jpg']
  assert all(c[k] for k in ['interpretation','significance','limitations','alternatives','action','outlook'])
 if scenario in {'insufficient','contradictory'}:
  with pytest.raises(AssessmentStop):validate(a,e,r,case_id='new_001',automatic=True)
 else:validate(a,e,r,case_id='new_001',automatic=True)
 if scenario=='nutrition':
  assert a['condition']['dimensions']['nutrition']['category']=='MIXED_REQUIRES_VERIFICATION'
  assert any(n['level']==2 for n in a['nutrition'])
 if scenario=='healthy':
  assert a['condition']['overall']=='FAVORABLE'
  assert all(n['level']==0 for n in a['nutrition'])
 if scenario=='roots':assert a['outlook']['category']=='ELEVATED_DEVELOPMENT_RISK'
 assert len(a['diagnostics'])<=3

@pytest.mark.parametrize('change',['invented','probability','dose','level4','crop','source','outlook','history'])
def test_tampering_never_publishes(change):
 e,r=fixture();a=assess(e,r,case_id='new_001')
 if change=='invented':a['chains'][0]['interpretation']='Дефицит подтверждён'
 if change=='probability':a['outlook']['conditions']='Урожай 90%'
 if change=='dose':a['actions'][0]['what']='Внести 50 кг/га'
 if change=='level4':a['nutrition'][0].update(level=4,application_justified_now=True)
 if change=='crop':a['crop']='sunflower'
 if change=='source':a['chains'][0]['observation_ids']=['missing']
 if change=='outlook':a['outlook']['category']='FAVORABLE_INDICATORS';a['outlook']['limits']='Гарантия урожая'
 if change=='history':a['owner_reported']=[{'value':'Вносили бор','kind':'OWNER_REPORTED'}]
 with pytest.raises(AssessmentStop):validate(a,e,r,case_id='new_001',automatic=True)

def test_negation_and_photo_membership():
 e,r=fixture();e['observations'][0].update(what='зелёные листья не видны',appearance='корни не видны',polarity=None)
 a=assess(e,r,case_id='new_001');assert not a['chains'] and not a['publication']['automatic_allowed']
 e,r=fixture();e['frames'][0]['contains']=[]
 with pytest.raises(AssessmentStop):assess(e,r,case_id='new_001')

def test_duplicate_slot_does_not_choose_one_image():
 e,r=fixture();e['frames'].append({**e['frames'][0],'file':'002.jpg'})
 a=assess(e,r,case_id='new_001');assert a['chains'][0]['photo_ids']==['001.jpg','002.jpg']

def test_signed_input_contract_versions_and_prompts_unchanged():
 from llm_execution.prompts import PROMPT_REGISTRY
 from llm_execution.contracts import StageName
 assert PROMPT_REGISTRY[StageName.EXTRACTION].expected_output_schema=='agro.extraction/v2.0'
 assert PROMPT_REGISTRY[StageName.REASONING].expected_output_schema=='agro.reasoning/v2.0'

def test_client_pdf_three_crops(tmp_path):
 from intake_case_builder import solid_jpeg
 from pypdf import PdfReader
 for crop in ['winter_wheat','corn','sunflower']:
  e,r=fixture(crop);a=assess(e,r,case_id='new_'+crop)
  image=tmp_path/'001.jpg';image.write_bytes(solid_jpeg((100,80),(30,100,30)))
  h,d=render_assessment(a,e,r,photos={'001.jpg':image})
  pdf=tmp_path/(crop+'.pdf');d.write_pdf(pdf);read=PdfReader(pdf)
  assert len(read.pages)==1 and abs(float(read.pages[0].mediabox.width)-595.276)<1
  text=read.pages[0].extract_text();assert 'Стратегия питания' in text and 'Приоритетные действия' in text and 'Условная перспектива' in text
  assert '%' not in text and 'review' not in text.lower() and 'reasoning' not in text

def test_historical_case_cannot_be_prepared(tmp_path):
 from agronomy.pipeline import prepare
 (tmp_path/'publication.json').write_text('{}')
 before=(tmp_path/'publication.json').read_bytes()
 with pytest.raises(AssessmentStop,match='historical'):prepare(tmp_path)
 assert (tmp_path/'publication.json').read_bytes()==before

def test_missing_bound_artifact_never_falls_back(tmp_path):
 from agronomy.pipeline import read_for_render,FILE
 (tmp_path/'build_input_manifest.json').write_text(json.dumps({'inputs':[{'logical_id':FILE,'exists':True,'sha256':'bad'}]}))
 with pytest.raises(AssessmentStop,match='missing'):read_for_render(tmp_path)

def test_legacy_read_compatibility(tmp_path):
 from agronomy.pipeline import read_for_render
 assert read_for_render(tmp_path) is None

@pytest.mark.parametrize('crop',['winter_wheat','corn','sunflower'])
def test_signed_pipeline_assessment_publication(tmp_path,monkeypatch,crop):
 from intake_case_builder import build_intake_case,solid_jpeg
 from llm_execution import MockLLMProvider
 from server_boundary.server_a import ServerAClient
 from server_boundary.server_b import ServerBService
 from server_boundary.transport import SerializedInProcessTransport
 from test_owner_test_e2e import p1_1_acceptance
 from agronomy.pipeline import prepare,read_for_render
 from build_case import build_and_publish
 from template.render import render_publication
 import case_state
 e,r=fixture(crop)
 # No invented fixture carries a real case identity or owner field history.
 e['field_context']['treatments']=[];e['counts']=[]
 e['evidence_flags']['counts_provided']=False
 r['harvest_readiness']=None;r['yield_potential']=None
 r['nutrition']=[];r['agronomy']=[];r['plant_health']=[]
 r['not_damage']={'found':True,'text':'obs_01: видимая зелёная листовая пластинка, локальное наблюдение.'}
 r['observed']={'left':['obs_01: зелёная листовая пластинка'],'right':['Осмотр ограничен кадром.']}
 r['crop']=[{'param':'Культура','value':e['identification']['crop']['value'],'basis':'Фото синтетической фикстуры','src':'extraction'}]
 r['crop'].append({'param':'Видимый признак','value':'Зелёная листовая пластинка','basis':'Фото синтетического растения','src':'obs_01'})
 r['verdict']={'diagnosis':'Видимые зелёные листья; состояние поля не установлено.','risk':'Нужен осмотр поля','action':'Повторный осмотр','window':'При следующем обследовании'}
 provider=MockLLMProvider();monkeypatch.setattr(provider,'_fixture',lambda request:copy.deepcopy(e if request.stage.value=='extraction' else r))
 case=build_intake_case(tmp_path/'cases','synthetic_'+crop,photos=[('001.jpg',solid_jpeg((64,64),(30,100,30)))],files={'intake.md':'культура: '+e['identification']['crop']['value']+'\nсъёмка: не заявлена\n'},user_id='0')
 client=ServerAClient(signing_key_id='a-current',signing_secret=b'a'*32,b_verification_keys={'b-current':b'b'*32})
 service=ServerBService(a_verification_keys={'a-current':b'a'*32},signing_key_id='b-current',signing_secret=b'b'*32,temporary_root=tmp_path/'b',provider=provider)
 transport=SerializedInProcessTransport(service)
 job=p1_1_acceptance._cleared_job(client,'extraction',case);client.run_remote(job,case,transport)
 p1_1_acceptance._deterministic_publication(case,ROOT)
 job=p1_1_acceptance._cleared_job(client,'reasoning',case);assert client.run_remote(job,case,transport)==case/'reasoning.json'
 artifact=prepare(case);assert artifact['assessment']['schema']==SCHEMA
 path=build_and_publish(case)
 assert read_for_render(case)[0]==artifact['assessment']
 render_publication(str(path),case)
 pub=case_state.load_publication(case,verify_files=True);assert pub
 assert provider.calls==2 and not any((case/n).exists() for n in ['APPROVED','SENT','SEND_REQUESTED'])
 # Existing signed-stage replay is idempotent; no third dispatch.
 client.run_remote(job,case,transport);assert provider.calls==2
 with pytest.raises(AssessmentStop,match='historical'):prepare(case)
 # Tampering with the sidecar is detected before rendering or publication.
 (case/'agronomic_assessment.json').write_text('{}')
 with pytest.raises(AssessmentStop):read_for_render(case)


def test_root_organ_name_does_not_fabricate_architecture():
 e,r=fixture();e['observations'][0].update(locus='корень',what='корневая система',appearance='корни не видны, ветвление отсутствует',polarity=None)
 a=assess(e,r,case_id='new_001')
 assert not a['chains'] and not a['publication']['automatic_allowed']

def test_same_locus_contradiction_blocks():
 e,r=fixture();o=copy.deepcopy(e['observations'][0]);o.update(id='obs_02',same_locus_as='obs_01',what='пожелтевшие листья',appearance='пожелтевшие листья',polarity={**o['polarity'],'value':'отклонение'})
 e['observations'].append(o);e['frames'][0]['contains'].append('obs_02')
 a=assess(e,r,case_id='new_001')
 assert not a['publication']['automatic_allowed']


def test_owner_reported_risk_is_not_photo_or_application_authority():
 e,r=fixture('sunflower');o=copy.deepcopy(e['observations'][0]);o.update(id='obs_02',source='voice',what='песчаная почва',appearance='песчаная почва',frames=[],polarity=None)
 e['observations'].append(o)
 a=assess(e,r,case_id='new_001');b=next(n for n in a['nutrition'] if n['nutrient']=='B')
 assert b['level']==2 and b['evidence_refs']==['obs_02'] and not b['application_justified_now']
 assert a['observations'][1]['kind']=='OWNER_REPORTED' and not a['observations'][1]['photos']
 assert not any('obs_02' in c['observation_ids'] for c in a['chains'])

def test_reproductive_evidence_does_not_predict_yield():
 e,r=fixture('corn');e['observations'][0].update(locus=None,what='на разломе зерна виден тёмный слой',appearance='видимый слой',polarity=None)
 a=assess(e,r,case_id='new_001')
 assert a['chains'][0]['feature']=='reproductive_structure'
 assert 'урожай' in a['chains'][0]['limitations']
 assert 'Перед следующим решением' in a['actions'][2]['what']


def test_percent_in_accepted_observation_is_not_a_publication_permission(tmp_path):
 from intake_case_builder import solid_jpeg
 e,r=fixture();e['observations'][0]['what']='зелёные листья; урожай 90%'
 a=assess(e,r,case_id='new_001');assert not a['publication']['automatic_allowed']
 p=tmp_path/'001.jpg';p.write_bytes(solid_jpeg((32,32),(20,60,20)))
 with pytest.raises(AssessmentStop):render_assessment(a,e,r,photos={'001.jpg':p},automatic=False)

def test_positive_does_not_hide_broad_concerns():
 e,r=fixture();o=copy.deepcopy(e['observations'][0]);o.update(id='obs_02',what='пожелтевшие листья по всему кадру',appearance='пожелтевшие листья',polarity={**o['polarity'],'value':'отклонение'})
 e['observations'].append(o);e['frames'][0]['contains'].append('obs_02')
 a=assess(e,r,case_id='new_001');assert a['condition']['overall']=='MIXED_REQUIRES_VERIFICATION'

def test_preview_cannot_write_into_source(tmp_path):
 from agronomy.preview import preview
 with pytest.raises(AssessmentStop,match='outside'):preview(tmp_path,tmp_path/'new','synthetic')
