"""Evidence-linked working hypotheses, separate from a cleared diagnosis."""

import hashlib
from . import knowledge_cards, phenology, quality
from .contracts import reasoning_v2
from .intake import usable_photo
from .store import canonical

SCHEMA = 'agro.v7.working-differential/v1'
REASONS = frozenset(('insufficient_evidence', 'no_reviewed_rules',
                     'no_supported_hypothesis', 'unresolved_alternatives'))
CONFIDENCE = {'low': 'низкая', 'medium': 'средняя', 'high': 'высокая'}
LIMIT = 'Рабочие версии требуют различения; подтверждённый диагноз не установлен.'


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def _observations(normalized, observation):
    suitable = {i['id'] for i in normalized['images'] if usable_photo(i)}
    return {o['id']: o for o in observation['observations']
            if o['kind'] == 'OBSERVED' and o['source_refs']
            and set(o['source_refs']) <= suitable
            and len(o['text']) <= 600
            and not quality._TREATMENT.search(o['text'])
            and not any(ord(c) < 32 and c not in '\n\t' for c in o['text'])}


def _applicable(normalized, observation, card, refs, available):
    visual = phenology.select(normalized, observation)
    if not visual:
        return False
    photos = {photo for ref in refs for photo in available[ref]['source_refs']}
    return any(knowledge_cards.group_for(visual['crop'], item) == card['group']
               and photos.intersection(item['photos']) for item in visual['findings'])


def candidate_code(hypothesis, cards):
    """Accept a catalog code or an exact code/name pair, never a fuzzy diagnosis."""
    ident, label = hypothesis['id'], hypothesis['label']
    if label in cards:
        return label if ident not in cards or ident == label else None
    if ident in cards and label == cards[ident]['label']:
        return ident
    return None


def build(normalized, observation, reasoning, gate):
    """Preserve only known crop candidates and their accepted visual references."""
    if gate.get('status') not in ('CLARIFY', 'HOLD') or gate.get('reason') not in REASONS:
        return None
    crop = phenology.effective_crop(normalized, observation)
    if crop not in knowledge_cards.FILES or crop != observation['crop']:
        return None
    reasoning = reasoning_v2(reasoning, accepted_observations=observation)
    book, sha = knowledge_cards.catalog(crop)
    known = {card['id']: card for card in book['cards']}
    available = _observations(normalized, observation)
    candidates = []
    seen = set()
    for h in reasoning['hypotheses']:
        code = candidate_code(h, known)
        if (code not in known or code in seen
                or not set(h['supporting_refs']) <= available.keys()
                or not set(h['contradicting_refs']) <= available.keys()):
            continue
        if not _applicable(normalized, observation, known[code], h['supporting_refs'], available):
            continue
        seen.add(code)
        candidates.append({'code': code, 'confidence': h['confidence'],
                           'supporting_refs': list(h['supporting_refs']),
                           'contradicting_refs': list(h['contradicting_refs'])})
    if not candidates:
        return None
    return {'schema': SCHEMA, 'crop': crop, 'observations_sha256': digest(observation),
            'catalog_sha256': sha, 'candidates': candidates}


def view(normalized, result):
    """One bounded projection shared by MAX and PDF; legacy reports stay readable."""
    document = result.get('working_differential')
    if document is None:
        return None
    gate = result.get('quality_gate', {})
    observation = result['observations']
    crop = phenology.effective_crop(normalized, observation)
    if (gate.get('status') not in ('CLARIFY', 'HOLD') or gate.get('reason') not in REASONS
            or set(document) != {'schema', 'crop', 'observations_sha256', 'catalog_sha256', 'candidates'}
            or document['schema'] != SCHEMA or document['crop'] != crop or crop != observation['crop']
            or document['observations_sha256'] != digest(observation)):
        raise ValueError('working_differential_binding')
    book, sha = knowledge_cards.catalog(crop)
    if document['catalog_sha256'] != sha:
        raise ValueError('working_differential_catalog_changed')
    cards = {card['id']: card for card in book['cards']}
    observations = _observations(normalized, observation)
    candidates = document['candidates']
    if not isinstance(candidates, list) or not 1 <= len(candidates) <= 5:
        raise ValueError('working_differential_candidates')
    selected, support_ids, counter_ids = set(), [], []
    rows = []
    for h in candidates:
        if (set(h) != {'code', 'confidence', 'supporting_refs', 'contradicting_refs'}
                or h['code'] not in cards or h['code'] in selected or h['confidence'] not in CONFIDENCE
                or not isinstance(h['supporting_refs'], list) or not h['supporting_refs']
                or not isinstance(h['contradicting_refs'], list)
                or not set(h['supporting_refs']) <= observations.keys()
                or not set(h['contradicting_refs']) <= observations.keys()
                or set(h['supporting_refs']) & set(h['contradicting_refs'])):
            raise ValueError('working_differential_evidence')
        if not _applicable(normalized, observation, cards[h['code']], h['supporting_refs'], observations):
            raise ValueError('working_differential_object')
        selected.add(h['code'])
        support_ids.extend(h['supporting_refs'])
        counter_ids.extend(h['contradicting_refs'])
        rows.append({'label': cards[h['code']]['label'], **h})
    checks, sources = [], []
    for code in sorted(selected):
        card = cards[code]
        for alternative in card['alternatives']:
            if alternative['id'] not in selected:
                continue
            criterion = alternative['distinguish']
            if quality._TREATMENT.search(criterion['text']):
                continue
            checks.append(criterion['text'])
            for ref in criterion['refs']:
                source = book['sources'][ref['source']]
                sources.append((source['publisher'] + ' · ' + source['title'], source['url']))
    # Keep one criterion per compared pair instead of the model's long generic questionnaire.
    checks = tuple(dict.fromkeys(checks))[:2]
    if not checks:
        checks = ('Сопоставить указанные признаки с новым крупным снимком того же объекта и повторным осмотром.',)
    refs = list(dict.fromkeys([*support_ids, *counter_ids]))
    evidence = tuple({'id': ident, 'text': observations[ident]['text'],
                      'photos': tuple(observations[ident]['source_refs'])} for ident in refs)
    return {'rows': tuple(rows), 'evidence': evidence, 'checks': checks,
            'sources': tuple(dict.fromkeys(sources)), 'limit': LIMIT}


def summary(model):
    return 'Рабочие версии: ' + '; '.join(
        row['label'] + ' — уверенность ' + CONFIDENCE[row['confidence']] for row in model['rows']
    ) + '. ' + LIMIT


def message_lines(model):
    return (summary(model), 'Для различения: ' + ' '.join(model['checks']))
