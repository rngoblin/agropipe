"""Bound, case-specific model arguments, separate from diagnostic clearance."""
import json
import re
from .store import canonical

SCHEMA = 'agro.v7.decision-analysis/v1'
VERDICTS = {'FIELD_SURVEY': 'Провести полевой учёт и уточнить причину.',
            'MONITOR': 'Организовать наблюдение за изменением признаков.',
            'SPECIALIST_REVIEW': 'Передать материалы агроному для уточнения причины.'}

NEXT_STEPS = {'REASSESS_CAUSE': 'Уточнить основную версию с учётом нового признака.',
              'REASSESS_INTERVENTION': 'Сопоставить результаты учёта с критерием вмешательства для установленного вредителя и фазы.',
              'SPECIALIST_REVIEW': 'Передать материалы агроному для уточнения.',
              'MONITOR': 'Повторить наблюдение и сравнить свежие признаки.'}


def validate(value, observation):
    from .contracts import InvalidEvidence, _keys, _text, _strings
    from . import quality
    core = {h['id']: h for h in value['hypotheses']}
    if len({h['label'] for h in core.values()}) != len(core):
        raise InvalidEvidence('analysis_duplicate_cause')
    analysis = value['analysis']
    _keys(analysis, ('hypotheses', 'decision'))
    rows = analysis['hypotheses']
    if not isinstance(rows, list) or len(rows) != len(core):
        raise InvalidEvidence('analysis_hypotheses')
    seen = set()
    for row in rows:
        _keys(row, ('hypothesis_id', 'why', 'mechanism', 'risk', 'evidence_refs',
                    'association', 'discriminators'))
        ident = _text(row['hypothesis_id'])
        if ident not in core or ident in seen:
            raise InvalidEvidence('analysis_hypothesis_ref')
        seen.add(ident)
        refs = set(_strings(row['evidence_refs']))
        if not refs <= set(core[ident]['supporting_refs']):
            raise InvalidEvidence('analysis_evidence_refs')
        for key in ('why', 'mechanism', 'risk'):
            if len(_text(row[key])) > 500:
                raise InvalidEvidence('analysis_text_limit')
        _keys(row['association'], ('level', 'basis', 'observation_refs'))
        if row['association']['level'] not in ('uncertain', 'plausible'):
            raise InvalidEvidence('analysis_association')
        _text(row['association']['basis'])
        if not set(_strings(row['association']['observation_refs'])) <= refs:
            raise InvalidEvidence('analysis_association_refs')
        checks = row['discriminators']
        if not isinstance(checks, list) or not 1 <= len(checks) <= 2:
            raise InvalidEvidence('analysis_discriminators')
        for check in checks:
            _keys(check, ('feature', 'how_to_check', 'would_support', 'would_weaken'))
            for text in check.values():
                if len(_text(text)) > 250:
                    raise InvalidEvidence('analysis_text_limit')
    decision = analysis['decision']
    _keys(decision, ('kind', 'reason', 'observation_refs', 'treatment_need', 'changes'))
    if decision['kind'] not in VERDICTS or decision['treatment_need'] != 'not_established':
        raise InvalidEvidence('analysis_decision')
    _text(decision['reason'])
    available = {o['id'] for o in observation['observations']}
    if not set(_strings(decision['observation_refs'], allow_empty=not core)) <= available:
        raise InvalidEvidence('analysis_decision_refs')
    changes = decision['changes']
    if not isinstance(changes, list) or not 1 <= len(changes) <= 3:
        raise InvalidEvidence('analysis_changes')
    for change in changes:
        _keys(change, ('condition', 'next_step'))
        _text(change['condition'])
        if change['next_step'] not in NEXT_STEPS:
            raise InvalidEvidence('analysis_next_step')
    # Model arguments cannot become a second, unchecked chemical recommendation channel.
    raw = canonical(analysis)
    forbidden = re.compile(r'(?i)хлорантранилипрол|индоксакарб|абамектин|циперметрин|дельтаметрин|эмамектин|chlorantraniliprole|indoxacarb|abamectin|cypermethrin|https?://|\d+(?:[.,]\d+)?\s*%')
    if quality._TREATMENT.search(raw) or forbidden.search(raw):
        raise InvalidEvidence('analysis_unverified_treatment')
    return json.loads(canonical(value))


def build(observation, reasoning, working):
    if not working or reasoning.get('schema') != 'agro.v7.reasoning/v3':
        return None
    from .contracts import reasoning_v2
    from .working_differential import digest
    checked = reasoning_v2(reasoning, accepted_observations=observation)
    return {'schema': SCHEMA, 'observations_sha256': digest(observation),
            'working_sha256': digest(working), 'reasoning': checked}


def view(normalized, result):
    document = result.get('decision_analysis')
    if document is None:
        return None
    from .contracts import reasoning_v2
    from . import working_differential
    if (set(document) != {'schema', 'observations_sha256', 'working_sha256', 'reasoning'}
            or document['schema'] != SCHEMA
            or document['observations_sha256'] != working_differential.digest(result['observations'])
            or document['working_sha256'] != working_differential.digest(result.get('working_differential'))):
        raise ValueError('decision_analysis_binding')
    working = working_differential.view(normalized, result)
    if not working:
        raise ValueError('decision_analysis_without_working')
    reasoning = reasoning_v2(document['reasoning'], accepted_observations=result['observations'])
    rebuilt = working_differential.build(normalized, result['observations'], reasoning, result['quality_gate'])
    if rebuilt != result['working_differential']:
        raise ValueError('decision_analysis_candidate_binding')
    selected = {row['code'] for row in working['rows']}
    from . import knowledge_cards
    book, _ = knowledge_cards.catalog(result['working_differential']['crop'])
    cards = {card['id']: card for card in book['cards']}
    # Match the same first accepted candidate as build(), including its exact source references.
    candidates = {row['code']: row for row in working['rows']}
    identities, seen = {}, set()
    for h in reasoning['hypotheses']:
        code = working_differential.candidate_code(h, cards)
        if code not in selected or code in seen:
            continue
        candidate = candidates[code]
        if any(h[key] != candidate[key] for key in ('confidence', 'supporting_refs', 'contradicting_refs')):
            continue
        identities[h['id']] = code
        seen.add(code)
    rows = {identities[row['hypothesis_id']]: row for row in reasoning['analysis']['hypotheses']
            if row['hypothesis_id'] in identities}
    return {'rows': rows, 'decision': reasoning['analysis']['decision']}
