from copy import deepcopy
from unittest import TestCase
from agroscan_v7 import working_differential as working
from agroscan_v7 import decision_analysis,agronomic_act,premium_report,report_language
from test_decision_analysis import v3
from test_working_differential import evidence,result_for


def named_response():
    n,o,r,g=v3()
    labels={'sunflower-head-moth':'Подсолнечниковая огнёвка',
            'sunflower-head-bollworm':'Хлопковая совка на подсолнечнике'}
    mapping={h['id']:h['label'] for h in r['hypotheses']}
    for h in r['hypotheses']:
        h['id']=h['label'];h['label']=labels[h['id']]
    for row in r['analysis']['hypotheses']:row['hypothesis_id']=mapping[row['hypothesis_id']]
    return n,o,r,g


class CandidateIdentityTests(TestCase):
    def test_exact_live_id_name_pairs_preserve_both_hypotheses(self):
        n,o,r,g=named_response()
        original=deepcopy(r)
        projection=working.build(n,o,r,g)
        self.assertEqual([h['code'] for h in projection['candidates']],
                         ['sunflower-head-moth','sunflower-head-bollworm'])
        self.assertEqual(r,original)
        self.assertTrue(all(h['confidence']=='low' for h in projection['candidates']))

    def test_unknown_mismatched_names_and_conflicting_codes_do_not_gain_authority(self):
        n,o,r,g=evidence()
        for ident,label in (('sunflower-head-moth','Совершенно другая причина'),
                            ('unknown','Подсолнечниковая огнёвка'),
                            ('sunflower-head-bollworm','sunflower-head-moth'),
                            ('sunflower-head-moth','Хлопковая совка на подсолнечнике')):
            h=deepcopy(r['hypotheses'][0]);h.update(id=ident,label=label)
            self.assertIsNone(working.build(n,o,{**r,'hypotheses':[h]},g))

    def test_model_arguments_and_ingredient_targets_use_the_same_resolved_identity(self):
        n,o,r,g=named_response();n['recommendation_jurisdiction']='RU'
        core={k:v for k,v in r.items() if k!='analysis'};core['schema']='agro.v7.reasoning/v2'
        result=result_for(n,o,core,g)
        result['decision_analysis']=decision_analysis.build(o,r,result['working_differential'])
        model=decision_analysis.view(n,result)
        self.assertEqual(set(model['rows']),{'sunflower-head-moth','sunflower-head-bollworm'})
        act=agronomic_act.build(n,result)
        self.assertTrue(all(x['analysis'] for x in act['interpretations']))
        _,html=premium_report.render_body(n,result,'08.12.2026',restricted=True)
        for text in ('Предполагаемый механизм','Что делать сейчас','хлорантранилипрол','индоксакарб'):
            self.assertTrue(text in html,text)
        self.assertFalse('Случайное присутствие или заселение после повреждения' in html)

    def test_treatment_hold_still_blocks_even_an_exact_known_pair(self):
        n,o,r,g=named_response()
        self.assertIsNone(working.build(n,o,r,{**g,'status':'HOLD','reason':'unverified_treatment_text'}))

    def test_closeup_caption_describes_foreground_not_background(self):
        obs={'observations':[{'text':'Личинка на пальце руки.','source_refs':['photo-3']},
                             {'text':'Личинка лежит на ладони.','source_refs':['photo-4']}]}
        captions=report_language.captions(obs,{'photo-3':'Широкий сердцевидный лист',
                                             'photo-4':'Широкий сердцевидный лист'})
        self.assertEqual(captions,{'photo-3':'Личинка: крупный план','photo-4':'Личинка на ладони'})
