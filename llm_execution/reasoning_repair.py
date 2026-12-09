"""Narrow deterministic ref repair; no diagnosis or recommendation rewriting."""
from copy import deepcopy
from diagnostic_evidence import usable_observations, contradicted_loci, polarity
from plant_components import supports


def repair(original, extraction):
    candidate = deepcopy(original)
    observations = extraction.get('observations', [])
    by_id = {o['id']: o for o in observations}
    usable = {o['id'] for o in usable_observations(extraction)}
    contradicted = set(contradicted_loci(extraction))
    changes = []
    for index, row in enumerate(candidate.get('plant_health', [])):
        wanted = {'NO_DEVIATION_OBSERVED': 'норма', 'DEVIATION_OBSERVED': 'отклонение'}.get(row['status'])
        refs = row.get('refs', [])
        def valid(o):
            return (o['id'] in usable and o['id'] not in contradicted
                    and supports(row['component'], o.get('locus'))
                    and polarity(o).get('value') == wanted)
        if not wanted or all(ref in by_id and valid(by_id[ref]) for ref in refs):
            continue
        # Multiple/conflicting references have no provably unique meaning.
        if len(refs) != 1:
            return None, []
        old = by_id.get(refs[0])
        options = [o for o in observations if valid(o)]
        if old is not None:
            # A real observation cannot be replaced by a different finding.
            keys = ('what', 'appearance', 'frames', 'source', 'polarity')
            options = [o for o in options if all(o.get(k) == old.get(k) for k in keys)]
        if len(options) != 1:
            return None, []
        replacement = options[0]['id']
        changes.append({'path': f'plant_health[{index}].refs', 'before': refs, 'after': [replacement]})
        row['refs'] = [replacement]
    return (candidate, changes) if changes else (None, [])
