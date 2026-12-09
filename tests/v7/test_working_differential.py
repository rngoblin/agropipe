import copy
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx
from pypdf import PdfReader
from agroscan_v7 import budget, client_report, phenology, premium_report, quality, report
from agroscan_v7 import working_differential as working
from agroscan_v7.contracts import observations
from agroscan_v7.fixtures import envelope, synthetic_case
from agroscan_v7.pipeline import Pipeline
from agroscan_v7.provider import QwenConfig, QwenProvider
from agroscan_v7.store import Store
from test_intelligent_diagnostics import control_input
from test_phenology import pilot_sunflower_observation


def evidence():
    normalized = {**control_input(), 'visual_first': True}
    obs, reason = pilot_sunflower_observation()
    obs['visual']['findings'].append({'organ': 'head', 'pattern': 'webbing', 'location': 'surface',
                                    'pest': None, 'photos': ['photo-1'], 'confidence': 'medium'})
    obs['observations'].append({'id': 'obs-3', 'kind': 'OBSERVED', 'text': 'Между цветками видны нити.',
                                'source_refs': ['photo-1']})
    reason['hypotheses'] = [
        {'id': 'h1', 'label': 'sunflower-head-moth', 'kind': 'HYPOTHESIS', 'confidence': 'low',
         'supporting_refs': ['obs-1', 'obs-3'], 'contradicting_refs': []},
        {'id': 'h2', 'label': 'sunflower-head-bollworm', 'kind': 'HYPOTHESIS', 'confidence': 'low',
         'supporting_refs': ['obs-2'], 'contradicting_refs': []},
    ]
    obs = observations(obs, photo_ids=[i['id'] for i in normalized['images']])
    gate = quality.evaluate(normalized, obs, reason)
    assert gate['status'] == 'CLARIFY', gate
    return normalized, obs, reason, gate


def result_for(normalized, obs, reason, gate):
    projected = {**reason, 'hypotheses': [], 'missing_information': [], 'uncertainty': quality.NEUTRAL_UNCERTAINTY}
    return {'schema': 'agro.v7.validated-assessment/v1', 'observations': obs, 'assessment': projected,
            'quality_gate': gate, 'working_differential': working.build(normalized, obs, reason, gate),
            'photo_assessment': phenology.select(normalized, obs),
            'photos': [{k: i[k] for k in ('id', 'sha256', 'source_sha256')} for i in normalized['images']]}


class WorkingDifferentialTests(unittest.TestCase):
    def test_exact_failure_keeps_both_low_confidence_versions_in_max_and_pdf(self):
        n, obs, reason, gate = evidence()
        result = result_for(n, obs, reason, gate)
        original_gate = copy.deepcopy(gate)
        message = client_report.preliminary(n, result)
        _, html = premium_report.render_body(n, result, '08.12.2026', restricted=True)
        for label in ('Подсолнечниковая огнёвка', 'Хлопковая совка'):
            self.assertIn(label, message)
            self.assertIn(label, html)
        self.assertIn('уверенность низкая', message)
        self.assertNotIn('причину повреждения установить не удалось', message)
        self.assertEqual(gate, original_gate)
        self.assertEqual(result['assessment']['hypotheses'], [])
        self.assertEqual(html.count('Агрономическое обоснование'), 1)
        self.assertNotIn('Случайное присутствие или заселение после повреждения', html)

    def test_unknown_labels_or_unrelated_objects_cannot_be_published(self):
        n, obs, reason, gate = evidence()
        for label in ('Уверенно огнёвка: немедленно обработать', 'sunflower-wireworm'):
            reason['hypotheses'][0]['label'] = label
            reason['hypotheses'] = reason['hypotheses'][:1]
            self.assertIsNone(working.build(n, obs, reason, gate))

    def test_contrary_photo_evidence_is_preserved(self):
        n, obs, reason, gate = evidence()
        reason['hypotheses'][0]['contradicting_refs'] = ['obs-2']
        result = result_for(n, obs, reason, gate)
        model = working.view(n, result)
        self.assertEqual(model['rows'][0]['contradicting_refs'], ['obs-2'])
        _, html = premium_report.render_body(n, result, '08.12.2026', restricted=True)
        self.assertIn('Противоречащие наблюдения: F2', html)

    def test_changed_evidence_or_crop_cannot_reuse_projection(self):
        n, obs, reason, gate = evidence()
        result = result_for(n, obs, reason, gate)
        result['observations']['observations'][0]['text'] += ' Изменено.'
        with self.assertRaisesRegex(ValueError, 'binding'):
            working.view(n, result)

    def test_chemical_hold_and_crop_conflict_still_block_working_versions(self):
        n, obs, reason, gate = evidence()
        for why in ('unverified_treatment_text', 'crop_conflict', 'photo_stage_conflict'):
            self.assertIsNone(working.build(n, obs, reason, {**gate, 'reason': why}))
        self.assertIsNone(working.build(n, obs, reason, {**gate, 'status': 'PASS'}))

    def test_old_checkpoints_have_unchanged_fallback(self):
        n, obs, reason, gate = evidence()
        result = result_for(n, obs, reason, gate)
        del result['working_differential']
        self.assertIsNone(working.view(n, result))
        self.assertIn('причину повреждения установить не удалось', client_report.preliminary(n, result))

    def test_rendered_pdf_is_compact_and_retains_all_four_photo_bindings(self):
        n, obs, reason, gate = evidence()
        result = result_for(n, obs, reason, gate)
        pdf = report.render('offline-layout-check', 1, n, result, restricted=True)
        reader = PdfReader(BytesIO(pdf))
        self.assertLessEqual(len(reader.pages), 2)
        text = '\n'.join(page.extract_text() for page in reader.pages)
        self.assertIn('Подсолнечниковая огнёвка', text)
        self.assertIn('Хлопковая совка', text)
        self.assertIn('низкая', text)

    def test_pipeline_preserves_private_reasoning_and_keeps_diagnostic_gate(self):
        n, obs, reason, gate = evidence()
        config = QwenConfig()
        responses = iter([envelope(obs), envelope(reason, 'request-2')])
        transport = httpx.MockTransport(lambda request: httpx.Response(200, json=next(responses)))
        with tempfile.TemporaryDirectory() as tmp:
            store = Store.create(Path(tmp).resolve() / 'data.sqlite', now=lambda: 1000)
            budget.authorize_offline(store, budget.OfflinePolicy(config.digest, 2000))
            case = store.accept(source='test', message_id='synthetic-case', payload=synthetic_case())
            runner = Pipeline(store, QwenProvider(config, transport=transport))
            with patch('agroscan_v7.quality.evaluate', return_value=gate), patch('agroscan_v7.pipeline.normalize', return_value=n):
                for _ in range(4):
                    self.assertTrue(runner.run_once())
            validated = store.checkpoint(case, 'VALIDATING')
            self.assertEqual(validated['quality_gate']['status'], 'CLARIFY')
            self.assertEqual(validated['assessment']['hypotheses'], [])
            self.assertEqual([x['code'] for x in validated['working_differential']['candidates']],
                             ['sunflower-head-moth', 'sunflower-head-bollworm'])
            self.assertEqual(store.checkpoint(case, 'REASONING')['data']['hypotheses'], reason['hypotheses'])


if __name__ == '__main__':
    unittest.main()
