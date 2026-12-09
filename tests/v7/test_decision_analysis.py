from copy import deepcopy
from pathlib import Path
import tempfile
from io import BytesIO
from unittest import TestCase
from unittest.mock import patch
import httpx
from pypdf import PdfReader
from agroscan_v7 import budget, decision_analysis, agronomic_act, premium_report, client_report, report
from agroscan_v7.contracts import reasoning_v2, InvalidEvidence
from agroscan_v7.store import Store
from agroscan_v7.pipeline import Pipeline, inference_request
from agroscan_v7.provider import QwenConfig, QwenProvider
from agroscan_v7.fixtures import synthetic_case, envelope
from test_working_differential import evidence, result_for


def v3():
    n,o,r,g=evidence()
    r['schema']='agro.v7.reasoning/v3'
    r['analysis']={'hypotheses': [], 'decision': {
        'kind':'FIELD_SURVEY', 'reason':'Видимая личинка и повреждение требуют полевого учёта; распространённость не измерена.',
        'observation_refs':['obs-1'], 'treatment_need':'not_established',
        'changes':[{'condition':'При обнаружении свежих следов и живых личинок',
                    'next_step':'REASSESS_INTERVENTION'}]}}
    for h in r['hypotheses']:
        r['analysis']['hypotheses'].append({
            'hypothesis_id':h['id'], 'why':'Личинка на корзинке совместима с версией; общие признаки не исключают альтернативу.',
            'mechanism':'Если версия подтвердится, питание может объяснять повреждение тканей корзинки.',
            'risk':'При распространённом заселении возможно повреждение формирующихся семянок.',
            'evidence_refs':h['supporting_refs'], 'association': {
                'level':'uncertain', 'basis':'Совместное присутствие ещё не подтверждает непосредственное питание.',
                'observation_refs':h['supporting_refs']}, 'discriminators':[{
                    'feature':'Характер расположения следов и личинки', 'how_to_check':'Осмотреть ту же корзинку крупным планом.',
                    'would_support':'Совпадение свежих следов с местом активности личинки.',
                    'would_weaken':'Наличие независимой причины повреждения.'}]})
    return n,o,r,g


class DecisionAnalysisTests(TestCase):
    def test_v2_stays_readable_and_v3_validates_references(self):
        n,o,r,g=v3(); self.assertEqual(reasoning_v2(r,accepted_observations=o),r)
        n,o,legacy,g=evidence(); self.assertEqual(reasoning_v2(legacy,accepted_observations=o),legacy)
        for mutate in (
            lambda r:r['analysis']['hypotheses'][0].update(hypothesis_id='invented'),
            lambda r:r['analysis']['hypotheses'][0].update(evidence_refs=['obs-2']),
            lambda r:r['analysis']['decision'].update(treatment_need='required'),
            lambda r:r['analysis']['hypotheses'][0].update(risk='Потери 40%'),
            lambda r:r['analysis']['hypotheses'][0].update(why='Хлорантранилипрол'),
            lambda r:r['analysis']['hypotheses'][0].update(discriminators=[])):
            n,o,r,g=v3(); mutate(r)
            with self.assertRaises(InvalidEvidence): reasoning_v2(r,accepted_observations=o)

    def test_bound_arguments_cannot_move_to_different_evidence_or_candidates(self):
        n,o,r,g=v3(); legacy={k:v for k,v in r.items() if k!='analysis'}; legacy['schema']='agro.v7.reasoning/v2'
        result=result_for(n,o,legacy,g)
        result['decision_analysis']=decision_analysis.build(o,r,result['working_differential'])
        self.assertIn('sunflower-head-moth',decision_analysis.view(n,result)['rows'])
        changed=deepcopy(result); changed['decision_analysis']['reasoning']['hypotheses'][0]['label']='sunflower-head-bollworm'
        with self.assertRaisesRegex(ValueError,'binding|analysis_duplicate_cause'): decision_analysis.view(n,changed)
        changed=deepcopy(result); changed['observations']['observations'][0]['text']+=' изменено'
        with self.assertRaisesRegex(ValueError,'binding'): decision_analysis.view(n,changed)

    def test_pipeline_preserves_v3_privately_and_exports_bound_arguments(self):
        n,o,r,g=v3(); config=QwenConfig()
        replies=iter([envelope(o),envelope(r,'request-2')]); calls=[]
        def response(request):
            calls.append(request); return httpx.Response(200,json=next(replies))
        with tempfile.TemporaryDirectory() as tmp:
            store=Store.create(Path(tmp).resolve()/'data.sqlite',now=lambda:1000)
            budget.authorize_offline(store,budget.OfflinePolicy(config.digest,2000))
            case=store.accept(source='test',message_id='v3-case',payload=synthetic_case())
            runner=Pipeline(store,QwenProvider(config,transport=httpx.MockTransport(response)))
            with patch('agroscan_v7.quality.evaluate',return_value=g),patch('agroscan_v7.pipeline.normalize',return_value=n):
                for _ in range(4): self.assertTrue(runner.run_once())
            result=store.checkpoint(case,'VALIDATING')
            self.assertEqual(len(calls),2)
            self.assertEqual(store.checkpoint(case,'REASONING')['data'],r)
            self.assertEqual(result['assessment']['schema'],'agro.v7.reasoning/v2')
            self.assertEqual(result['assessment']['hypotheses'],[])
            reasoning_v2(result['assessment'],accepted_observations=o)
            self.assertIsNotNone(decision_analysis.view(n,result))
            _,html=premium_report.render_body(n,result,'08.12.2026',restricted=True)
            self.assertTrue('Предполагаемый механизм' in html)
            self.assertTrue('Связь с повреждением: не установлена' in html)
            self.assertEqual(html.count('На корзинке видна личинка'),1)
            message=client_report.preliminary(n,result)
            self.assertIn(decision_analysis.VERDICTS['FIELD_SURVEY'],message)
            pdf=report.render(case,1,n,result,restricted=True)
            pages=PdfReader(BytesIO(pdf)).pages
            self.assertLessEqual(len(pages),3)
            self.assertIn('редакция 1',' '.join(p.extract_text() for p in pages))
            self.assertNotIn(case,' '.join(p.extract_text() for p in pages))

    def test_finger_caption_changes_display_only(self):
        from agroscan_v7 import report_language
        text='На пальце показана личинка; масштаб задаётся пальцем.'
        obs={'observations':[{'text':text,'source_refs':['photo-3']}]}
        self.assertEqual(report_language.captions(obs,{}),{'photo-3':'Личинка: крупный план'})
        self.assertNotIn('масштаб задаётся',report_language.observation_text(text))
        self.assertEqual(obs['observations'][0]['text'],text)

    def test_no_analysis_is_fabricated_for_an_old_case(self):
        n,o,r,g=evidence(); result=result_for(n,o,r,g)
        self.assertIsNone(decision_analysis.build(o,r,result['working_differential']))
        self.assertIsNone(agronomic_act.build(n,result)['interpretations'][0]['analysis'])
