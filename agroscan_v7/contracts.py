"""Small v1 evidence contracts; JSON shape is not agronomic approval."""
from .store import canonical


class InvalidEvidence(ValueError):
    pass


def _text(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 2000:
        raise InvalidEvidence('invalid_text')
    return value


def _keys(value, expected):
    if not isinstance(value, dict) or set(value) != set(expected):
        raise InvalidEvidence('unexpected_fields')


def _strings(value, *, allow_empty=False):
    if not isinstance(value, list) or len(value) > 100 or (not value and not allow_empty):
        raise InvalidEvidence('invalid_list')
    for item in value: _text(item)
    if len(set(value)) != len(value): raise InvalidEvidence('duplicate_reference')
    return value


def observations(value, *, photo_ids):
    _keys(value, ('schema','crop','uncertainty','observations','missing_evidence'))
    if value['schema'] != 'agro.v7.observations/v1': raise InvalidEvidence('schema_version')
    photos = _strings(photo_ids)
    if len(photos) > 4: raise InvalidEvidence('photo_limit')
    _text(value['crop']); _text(value['uncertainty'])
    _strings(value['missing_evidence'],allow_empty=True)
    items=value['observations']
    if not isinstance(items,list) or len(items)>100: raise InvalidEvidence('invalid_observations')
    seen=set()
    for item in items:
        _keys(item,('id','kind','text','source_refs'))
        ident=_text(item['id'])
        if ident in seen: raise InvalidEvidence('duplicate_observation')
        seen.add(ident)
        if item['kind'] != 'OBSERVED': raise InvalidEvidence('observation_kind')
        _text(item['text'])
        refs=_strings(item['source_refs'])
        if not set(refs) <= set(photos)|{'client_text'}: raise InvalidEvidence('unknown_source')
    # A detached copy prevents a caller mutating validated evidence by alias.
    import json
    return json.loads(canonical(value))


def reasoning(value, *, accepted_observations):
    _keys(value,('schema','hypotheses','next_steps','uncertainty'))
    if value['schema'] != 'agro.v7.reasoning/v1': raise InvalidEvidence('schema_version')
    _text(value['uncertainty'])
    _strings(value['next_steps'])
    items=value['hypotheses']
    if not isinstance(items,list) or len(items)>5: raise InvalidEvidence('hypothesis_limit')
    ids={item['id'] for item in accepted_observations['observations']}
    for item in items:
        _keys(item,('label','kind','supporting_refs','contradicting_refs','confidence'))
        _text(item['label'])
        if item['kind'] != 'HYPOTHESIS': raise InvalidEvidence('hypothesis_kind')
        support=set(_strings(item['supporting_refs']))
        contradict=set(_strings(item['contradicting_refs'],allow_empty=True))
        if not (support | contradict) <= ids: raise InvalidEvidence('invented_observation')
        if support & contradict: raise InvalidEvidence('contradictory_reference')
        if item['confidence'] not in ('low','medium','high'): raise InvalidEvidence('invalid_confidence')
    # Chemical-label verification and expert quality review remain separate gates.
    import json
    return json.loads(canonical(value))
