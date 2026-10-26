"""Versioned, qualitative evidence chain for the V6 research/pilot path.

Legacy agro.reasoning/v2.0 and its historical numeric rows are untouched.
This module is deliberately offline: no case, provider or network mutations.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any


PROFILE_DIR = Path(__file__).with_name('profiles')
CROPS = {'winter_wheat', 'sunflower', 'corn'}
LEVELS = {'direct', 'supported_indirect', 'unverified_hypothesis'}
VAL_SCHEMA = 'agro.morphology/v1.0'
_PERCENT = re.compile(r'(?<!\w)\d+(?:[.,]\d+)?\s*%')
_DOSE = re.compile(r'(?<!\w)\d+(?:[.,]\d+)?\s*(?:кг/га|л/га|г/га|мл/л|л/т)\b', re.I)


class MorphologyStop(ValueError):
    """A crop, claim or source is not admissible for autonomous publication."""


@dataclass(frozen=True)
class Relationship:
    id: str
    crop: str
    stages: tuple[str, ...]
    indicator: str
    mechanism: str
    positive: str
    abnormality: str
    alternatives: tuple[str, ...]
    limitations: str
    verification: str
    management: str
    source: str


def _nonempty(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise MorphologyStop(f'{name} missing')
    return value.strip()


def load_profile(crop: str) -> dict[str, Relationship]:
    if crop not in CROPS:
        raise MorphologyStop('unsupported V6 crop')
    path = PROFILE_DIR / f'{crop}.json'
    raw = json.loads(path.read_text(encoding='utf-8'))
    if raw.get('schema') != 'agro.morphology-reference/v1.0' or raw.get('crop') != crop:
        raise MorphologyStop('crop profile identity mismatch')
    rows: dict[str, Relationship] = {}
    for item in raw.get('relationships', []):
        if not isinstance(item, dict) or set(item) != {
            'id', 'crop', 'stages', 'indicator', 'mechanism', 'positive',
            'abnormality', 'alternatives', 'limitations', 'verification',
            'management', 'source',
        }:
            raise MorphologyStop('reference relationship contract mismatch')
        if item['crop'] != crop or not isinstance(item['stages'], list) or not item['stages']:
            raise MorphologyStop('reference crop or stages mismatch')
        if not isinstance(item['alternatives'], list) or not item['alternatives']:
            raise MorphologyStop('reference alternatives missing')
        source = _nonempty(item['source'], 'source')
        if not source.startswith('https://'):
            raise MorphologyStop('reference must be verifiable HTTPS source')
        row = Relationship(
            id=_nonempty(item['id'], 'id'), crop=crop,
            stages=tuple(_nonempty(x, 'stage') for x in item['stages']),
            indicator=_nonempty(item['indicator'], 'indicator'),
            mechanism=_nonempty(item['mechanism'], 'mechanism'),
            positive=_nonempty(item['positive'], 'positive'),
            abnormality=_nonempty(item['abnormality'], 'abnormality'),
            alternatives=tuple(_nonempty(x, 'alternative') for x in item['alternatives']),
            limitations=_nonempty(item['limitations'], 'limitations'),
            verification=_nonempty(item['verification'], 'verification'),
            management=_nonempty(item['management'], 'management'),
            source=source,
        )
        if row.id in rows:
            raise MorphologyStop('duplicate reference relationship')
        rows[row.id] = row
    if not rows:
        raise MorphologyStop('empty crop profile')
    return rows


def validate_assessment(
    value: dict[str, Any], *, case_id: str, crop: str,
    observation_ids: set[str], photo_ids: set[str],
    observation_bindings: dict[str, dict[str, set[str]]] | None = None,
    observation_photo_candidates: dict[str, set[str]] | None = None,
) -> dict[str, Any]:
    """Fail closed on unsupported references and ungrounded autonomous claims.

    This is a structural/evidence-binding gate, not a semantic substitute for
    real agronomist acceptance of a crop profile.
    """
    if not isinstance(value, dict) or set(value) != {
        'schema', 'case_id', 'crop', 'stage', 'findings', 'limitations',
    } or value.get('schema') != VAL_SCHEMA or value.get('case_id') != case_id or value.get('crop') != crop:
        raise MorphologyStop('assessment identity mismatch')
    profile = load_profile(crop)
    stage = _nonempty(value['stage'], 'stage')
    findings = value['findings']
    if not isinstance(findings, list) or not findings:
        raise MorphologyStop('empty findings')
    seen: set[str] = set()
    supported_count = 0
    for finding in findings:
        if not isinstance(finding, dict) or set(finding) != {
            'id', 'relationship_id', 'evidence_level', 'polarity',
            'observation_ids', 'photo_ids', 'interpretation', 'next_action',
        }:
            raise MorphologyStop('finding contract mismatch')
        fid = _nonempty(finding['id'], 'finding id')
        if fid in seen:
            raise MorphologyStop('duplicate finding')
        seen.add(fid)
        ref = profile.get(finding['relationship_id'])
        if ref is None or stage not in ref.stages:
            raise MorphologyStop('crop or stage reference mismatch')
        level = finding['evidence_level']
        if level not in LEVELS or finding['polarity'] not in {'positive', 'negative', 'neutral'}:
            raise MorphologyStop('unsupported evidence category')
        obs = finding['observation_ids']
        photos = finding['photo_ids']
        if (not isinstance(obs, list) or not obs or not set(obs) <= observation_ids
                or not isinstance(photos, list) or not photos or not set(photos) <= photo_ids):
            raise MorphologyStop('finding evidence binding incomplete')
        if observation_photo_candidates is not None:
            candidates = set().union(*(observation_photo_candidates.get(oid, set())
                                       for oid in obs))
            # An observation refers to a slot, which may have multiple original
            # images. Preserve every candidate instead of claiming one image
            # was uniquely identified when the extraction did not say so.
            if not candidates or set(photos) != candidates:
                raise MorphologyStop('finding photograph binding differs from extraction')
        if observation_bindings is not None:
            for oid in obs:
                binding = observation_bindings.get(oid)
                if (not isinstance(binding, dict)
                        or ref.id not in binding.get('relationship_ids', set())
                        or not set(photos) <= binding.get('photo_ids', set())):
                    raise MorphologyStop('finding does not match the accepted observation binding')
        interpretation = _nonempty(finding['interpretation'], 'interpretation')
        action = _nonempty(finding['next_action'], 'next action')
        if _PERCENT.search(interpretation + ' ' + action) or _DOSE.search(action):
            raise MorphologyStop('unsupported probability or treatment dose')
        expected_interpretation = {
            'positive': ref.positive,
            'negative': ref.abnormality,
            'neutral': ref.limitations,
        }[finding['polarity']]
        if interpretation != expected_interpretation or action not in {
            ref.verification, ref.management,
        }:
            raise MorphologyStop('free-form interpretation or action is not reviewed knowledge')
        if level != 'direct' and not (ref.alternatives and ref.verification):
            raise MorphologyStop('indirect claim lacks differential check')
        if level == 'unverified_hypothesis' and not any(
            token in interpretation.casefold() for token in (
                'возможно', 'может', 'гипотез', 'требует проверки',
                ' may ', ' may', 'possible', 'cannot establish', 'warrant',
            )
        ):
            raise MorphologyStop('unverified hypothesis stated as fact')
        supported_count += level != 'unverified_hypothesis'
    if supported_count == 0:
        raise MorphologyStop('assessment contains only unverified hypotheses')
    limitations = _nonempty(value['limitations'], 'limitations')
    if _PERCENT.search(limitations):
        raise MorphologyStop('unreviewed numerical probability in limitations')
    return value
