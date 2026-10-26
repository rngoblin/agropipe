"""Fail-closed V6 crop profile selection from accepted extraction identity."""
from __future__ import annotations

import re

from .morphology import MorphologyStop


_ALIASES = {
    'озимая пшеница': 'winter_wheat',
    'пшеница озимая': 'winter_wheat',
    'winter wheat': 'winter_wheat',
    'подсолнечник': 'sunflower',
    'подсолнечника': 'sunflower',
    'sunflower': 'sunflower',
    'кукуруза': 'corn',
    'кукурузы': 'corn',
    'corn': 'corn',
    'maize': 'corn',
}


def profile_crop(extraction: dict) -> str:
    """Require one unambiguous crop value; never infer crop from free text."""
    try:
        if extraction['schema'] != 'agro.extraction/v2.0':
            raise KeyError('schema')
        value = extraction['identification']['crop']['value']
    except (KeyError, TypeError) as exc:
        raise MorphologyStop('accepted extraction crop identity missing') from exc
    if not isinstance(value, str):
        raise MorphologyStop('accepted extraction crop identity invalid')
    normalized = re.sub(r'\s+', ' ', value.casefold().replace('ё', 'е')).strip()
    crop = _ALIASES.get(normalized)
    if crop is None:
        raise MorphologyStop('crop is ambiguous or outside the reviewed V6 pilot')
    return crop
