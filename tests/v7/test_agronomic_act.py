from datetime import date
import json
from unittest import TestCase
from unittest.mock import patch
from agroscan_v7 import agronomic_act, client_report, premium_report
from test_working_differential import evidence, result_for


class AgronomicActTests(TestCase):
    def test_exact_case_maps_each_ingredient_to_its_target_without_brands_or_rates(self):
        n,o,r,g=evidence(); n['recommendation_jurisdiction']='RU'
        result=result_for(n,o,r,g)
        act=agronomic_act.build(n,result,today=date(2026,12,8))
        self.assertEqual(len(act['options']),2)
        by_cause={x['candidate']:x['ingredients'] for x in act['options']}
        self.assertEqual(by_cause['Подсолнечниковая огнёвка'],('хлорантранилипрол',))
        self.assertEqual(by_cause['Хлопковая совка на подсолнечнике'],('индоксакарб','абамектин'))
        lines=' '.join(agronomic_act.ingredient_lines(act))
        for absent in ('Коллайдер','Стилет','л/га','циперметрин'):
            self.assertNotIn(absent,lines)
        self.assertIn('не как рецепт баковой смеси',lines)

    def test_expired_catalog_or_foreign_unknown_jurisdiction_gives_no_russian_options(self):
        n,o,r,g=evidence(); result=result_for(n,o,r,g)
        self.assertFalse(agronomic_act.build(n,result,today=date(2026,12,8))['options'])
        self.assertFalse(agronomic_act.build(n,result,today=date(2026,12,8),jurisdiction='KZ')['options'])
        self.assertFalse(agronomic_act.build(n,result,today=date(2026,12,15),jurisdiction='RU')['options'])

    def test_raw_findings_and_reference_biology_stay_separate(self):
        n,o,r,g=evidence(); result=result_for(n,o,r,g)
        act=agronomic_act.build(n,result,today=date(2026,12,8),jurisdiction='RU')
        self.assertEqual(act['interpretations'][0]['observations'][0]['text'],'На корзинке видна личинка.')
        self.assertIn('Младшие личинки',act['interpretations'][0]['reference_facts'][0])
        self.assertTrue(all(x['confidence']=='low' for x in act['interpretations']))
        self.assertEqual(result['assessment']['hypotheses'],[])

    def test_published_max_and_pdf_share_the_same_ingredient_options(self):
        n,o,r,g=evidence(); n['recommendation_jurisdiction']='RU'
        result=result_for(n,o,r,g)
        original=agronomic_act.build
        def dated(*args,**kwargs): return original(*args,**kwargs,today=date(2026,12,8))
        with patch.object(agronomic_act,'build',side_effect=dated):
            message=client_report.preliminary(n,result)
            title,html=premium_report.render_body(n,result,'08.12.2026',restricted=True)
        self.assertEqual(title,'Агрономическое заключение')
        for ingredient in ('хлорантранилипрол','индоксакарб','абамектин'):
            self.assertIn(ingredient,message)
            self.assertIn(ingredient,html)
        self.assertIn('Если версия подтвердится',html)
        self.assertNotIn('применить 0,',html)

    def test_flowering_is_not_assumed_safe_from_active_ingredient_name(self):
        n,o,r,g=evidence(); o['visual']['stage']['confidence']='high'
        result=result_for(n,o,r,g)
        act=agronomic_act.build(n,result,today=date(2026,12,8),jurisdiction='RU')
        self.assertTrue(act['flowering'])
        self.assertTrue(any('опылителей' in x for x in act['constraints']))
