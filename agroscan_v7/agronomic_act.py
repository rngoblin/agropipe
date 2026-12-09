"""A sourced agronomic interpretation and conditional active-ingredient reference."""

from datetime import date
import json
from pathlib import Path
from zoneinfo import ZoneInfo
from datetime import datetime
from . import knowledge_cards, phenology, working_differential, decision_analysis

CATALOG = Path(__file__).parent / 'knowledge/active-ingredients-ru-v1.json'


def build(normalized, result, *, today=None, jurisdiction=None):
    working = working_differential.view(normalized, result)
    if not working:
        return None
    analysis = decision_analysis.view(normalized, result)
    crop = result['working_differential']['crop']
    book, _ = knowledge_cards.catalog(crop)
    cards = {card['id']: card for card in book['cards']}
    by_id = {obs['id']: obs for obs in result['observations']['observations']}
    interpretations, sources = [], list(working['sources'])
    for row in working['rows']:
        card = cards[row['code']]
        cited = tuple(by_id[ref] for ref in row['supporting_refs'])
        contrary = tuple(by_id[ref] for ref in row['contradicting_refs'])
        # Source facts are explicitly separated from what was observed in this case.
        biology = tuple(claim['text'] for claim in card['symptoms'])
        limitations = tuple(claim['text'] for claim in card['limitations'])
        for claim in (*card['symptoms'], *card['limitations']):
            for ref in claim['refs']:
                source = book['sources'][ref['source']]
                sources.append((source['publisher'] + ' · ' + source['title'], source['url']))
        interpretations.append({'code': row['code'], 'label': row['label'], 'confidence': row['confidence'],
                                'observations': cited, 'counter_observations': contrary,
                                'reference_facts': biology, 'limitations': limitations,
                                'analysis': analysis['rows'].get(row['code']) if analysis else None})
    today = today or datetime.now(ZoneInfo('Asia/Yekaterinburg')).date()
    reference = json.loads(CATALOG.read_bytes())
    if reference.get('schema') != 'agro.v7.active-ingredient-reference/v1':
        raise ValueError('active_ingredient_catalog_schema')
    # A jurisdiction is mandatory: a Russian label is never exported as a universal permission.
    jurisdiction = jurisdiction or normalized.get('recommendation_jurisdiction')
    options, thresholds = [], []
    current = date.fromisoformat(reference['checked_on']) <= today < date.fromisoformat(reference['review_before'])
    if jurisdiction == reference['jurisdiction'] and current:
        selected = {row['code'] for row in working['rows']}
        for entry in reference['entries']:
            if entry['crop'] != crop or entry['candidate'] not in selected:
                continue
            options.append({'candidate': cards[entry['candidate']]['label'],
                            'ingredients': tuple(entry['ingredients']), 'composition': entry['composition'],
                            'purpose': entry['purpose']})
            sources.append(('Регламент действующих веществ · РФ · проверено ' + reference['checked_on'], entry['source']))
        for item in reference.get('thresholds', ()):
            if item['crop'] == crop and item['candidate'] in selected:
                thresholds.append('Справочный ориентир для версии «' + cards[item['candidate']]['label']
                                  + '»: ' + item['value'] + '; фаза — ' + item['phase'] + '.')
                sources.append(('Россельхозцентр · фаза и экономический порог', item['source']))
    visual = phenology.select(normalized, result['observations'])
    stage = visual.get('stage') if visual else None
    flowering = bool(stage and 60 <= int(stage['code']) <= 69)
    if flowering and thresholds:
        thresholds.append('Этот ориентир для налива и созревания не перенесён автоматически на наблюдаемую фазу цветения.')
    decision = (
        'По материалам есть локальные признаки, требующие различения причин. '
        'Фотографии не измеряют число живых личинок и долю заселённых растений по полю. '
        'Решение о сплошной обработке сопоставить с результатом фактического учёта.'
        if options else
        'Для решения о вмешательстве нужны подтверждение причины и оценка её распространённости.'
    )
    actions = (
        'Отдельно учесть число осмотренных и заселённых растений и живых личинок на корзинку в разных частях поля. '
        'Свежие следы, повреждение цветков и семянок учитывать раздельно.',
        *working['checks'],
        'После уточнения причины и численности выбрать действующее вещество под целевого вредителя. '
        'Срок и норму определить по действующему регламенту выбранного препарата с учётом уже выполненных обработок.',
    ) if crop == 'sunflower' and any(r['code'] in ('sunflower-head-moth', 'sunflower-head-bollworm') for r in working['rows']) else working['checks']
    if options and visual and any(f['organ'] == 'leaf' and f['pattern'] in ('spot', 'pustules') for f in visual['findings']):
        actions = (*actions, 'Пятна на листе оценить отдельно от повреждения корзинки: осмотреть обе стороны того же листа '
                   'и сравнить с соседними растениями. Присутствие гусеницы не устанавливает причину пятнистости.')
    constraints = (
        'Показаны варианты действующих веществ по опубликованным регламентам производителей для РФ, '
        'а не назначение конкретного препарата. Торговые названия не используются.',
        'Норма в л/га, срок ожидания и кратность относятся к конкретной концентрации, форме и регистрации; '
        'их нельзя переносить между препаратами с одним действующим веществом.',
    ) if options else ()
    if flowering and options:
        constraints += ('На снимках фаза цветения. До выбора срока применения проверить допустимость для этой фазы '
                        'и ограничения выбранного препарата для опылителей; вечернее время само по себе их не отменяет.',)
    if jurisdiction != 'RU':
        coverage = 'Для подбора действующих веществ требуется страна применения. Российские регламенты не применены автоматически.'
    elif not current:
        coverage = 'Справочник действующих веществ требует обновления; устаревшие варианты не выданы.'
    elif not options:
        coverage = 'Для этих версий в текущем проверенном справочнике нет подходящих вариантов действующих веществ.'
    else:
        coverage = ''
    verdict = decision_analysis.VERDICTS[analysis['decision']['kind']] if analysis else decision_analysis.VERDICTS['FIELD_SURVEY']
    if analysis:
        decision = analysis['decision']['reason']
        actions = (*actions, *(item['condition'] + ' → ' + decision_analysis.NEXT_STEPS[item['next_step']] for item in analysis['decision']['changes']))
    return {'verdict': verdict, 'treatment_need': 'Необходимость сплошной обработки пока не установлена.',
            'working': working, 'interpretations': tuple(interpretations), 'options': tuple(options),
            'decision': decision, 'actions': actions, 'constraints': constraints,
            'coverage': coverage, 'sources': tuple(dict.fromkeys(sources)), 'flowering': flowering,
            'thresholds': tuple(thresholds)}


def ingredient_lines(act):
    return tuple(
        'При подтверждении версии «' + row['candidate'] + '»: ' + ' + '.join(row['ingredients'])
        + (' — в готовой препаративной комбинации, не как рецепт баковой смеси.'
           if row['composition'] == 'registered_combination' else '.')
        for row in act['options']
    )
