"""Display-only corrections; accepted observation checkpoints remain immutable."""
import re


def observation_text(text):
    return re.sub(r'(?i)[;,.]?\s*масштаб задаётся пальцем[.]?',
                  '; точный размер по некалиброванному снимку не установлен.', text)


def captions(observation, current):
    result = dict(current)
    for item in observation['observations']:
        text = item['text'].casefold()
        if 'личинк' not in text and 'гусениц' not in text:
            continue
        label = 'Личинка на ладони' if 'ладон' in text else 'Личинка: крупный план' if 'пальц' in text else None
        if label:
            for ref in item['source_refs']:
                result[ref] = label
    return result
