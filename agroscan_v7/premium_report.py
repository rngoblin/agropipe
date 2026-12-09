"""Print layout and evidence projection for client-facing PDFs."""

from html import escape
import hashlib
from pathlib import Path
import re

from . import agronomic_context, client_report, lifecycle_knowledge, morphology, phenology, professional_assessment, quality, texts
from . import v31_adapter, v31_standard
from . import working_differential
from . import agronomic_act
from .intake import REGION, UNKNOWN_VALUES, usable_photo


CSS = Path(__file__).with_name("premium_report.css")
NUTRITION_REFERENCE = "https://blog-crop-news.extension.umn.edu/2023/03/plant-tissue-analysis-what-to-know.html"
FIELD_DISTRIBUTION = frozenset(("очагами", "по краю", "по краю поля", "по всему полю", "по всему участку",
                                "отдельные растения", "группами", "поодиночке", "на нескольких растениях"))
STAGE_NOTES = {
    "expanded_leaves": "Число развёрнутых листьев описывает развитие главного побега.",
    "one_tiller": "Боковой побег показывает начало кущения. Продуктивность побегов по этим кадрам не определяют.",
    "tassel_mid_emerged": "Выход метёлки помогает определить фазу развития верхушки.",
    "silks_visible": "Различимы нити рылец. Результат опыления по ним подтвердить нельзя.",
    "bud_between_leaves": "Молодая корзинка показывает переход к формированию генеративных органов.",
    "ray_flowers_open": "Раскрытие краевых цветков служит ориентиром для оценки фазы.",
    "spike_half_emerged": "Степень выхода колоса из влагалища позволяет оценить фазу колошения.",
    "whole_spike_emerged": "Вышедший колос показывает стадию колошения. Состояние зерна по нему не установлено.",
}


def _list(items):
    return "".join(
        "<p>" + re.sub(r"\bBBCH [0-9]{2}\b", r'<span class="bbch-code">\g<0></span>', escape(item)) + "</p>"
        for item in items
    )


def _visual_details(visual, labels, observation):
    if not visual:
        return {}, (), ()
    captions, morphology = {}, []
    if visual["crop"] != "UNKNOWN":
        markers = phenology.reference()["crops"][visual["crop"]]["crop_markers"]
        refs = {}
        for item in visual["crop_signs"]:
            marker = markers[item["marker"]]
            refs.setdefault(marker, []).append(labels[item["photo"]])
            captions.setdefault(item["photo"], marker)
        morphology = [f"{marker} ({', '.join(dict.fromkeys(names))})." for marker, names in refs.items()]
    finding_captions = {}
    for item in sorted(visual["findings"], key=lambda f: f["pattern"] != "insect"):
        organ = phenology.ORGANS[item["organ"]].capitalize()
        pattern = phenology.PESTS[item["pest"]] if item["pest"] else phenology.PATTERNS[item["pattern"]]
        for photo in item["photos"]:
            finding_captions.setdefault(photo, []).append(f"{organ} · {pattern}")
    captions.update({ref: " · ".join(dict.fromkeys(items)) for ref, items in finding_captions.items()})
    stages, _ = client_report._visual_rows(visual, visual["crop"], labels, observation=observation)
    if visual["stage"]:
        if note := STAGE_NOTES.get(visual["stage"]["marker"]):
            stages += (note,)
    return captions, tuple(morphology), stages


def _photo_strip(images, labels, captions):
    strips = []
    for offset in range(0, len(images), 4):
        batch = images[offset:offset + 4]
        photos = "".join(
            f'<figure><div class="frame"><img src="{escape(i["data_uri"], quote=True)}" alt=""></div>'
            f'<figcaption><strong>{labels[i["id"]]}</strong> · {escape(captions.get(i["id"], "Исходный снимок"))}'
            "</figcaption></figure>" for i in batch
        )
        strips.append(f'<div class="photos photos-{len(batch)}">{photos}</div>')
    return "".join(strips)


def _working_versions(model, labels):
    by_id = {item['id']: item for item in model['evidence']}
    def photos(refs):
        return ', '.join(dict.fromkeys(labels[photo] for ref in refs for photo in by_id[ref]['photos']))
    versions = []
    for row in model['rows']:
        contrary = (' Противоречащие наблюдения: ' + photos(row['contradicting_refs']) + '.') if row['contradicting_refs'] else ''
        versions.append('<tr><th>' + escape(row['label']) + '<small>Уверенность модели — '
                        + escape(working_differential.CONFIDENCE[row['confidence']]) + '</small></th><td>'
                        + escape('Основания: ' + photos(row['supporting_refs']) + '.' + contrary) + '</td></tr>')
    return ('<section><h2>Рабочие диагностические версии</h2><table class="object-versions">'
            + ''.join(versions) + '</table>'
            + '<h2>Что различит версии</h2>' + _list(model['checks']) + '</section>')


def _act_sections(act, labels):
    from .report_language import observation_text
    evidence = {}
    for row in act['interpretations']:
        for item in (*row['observations'], *row['counter_observations']):
            evidence[item['id']] = item
    observed = tuple(observation_text(item['text']).rstrip('.') + ' ('
                     + ', '.join(labels[p] for p in item['source_refs']) + ').' for item in evidence.values())
    interpretations = []
    for row in act['interpretations']:
        model = row['analysis']
        refs = ', '.join(dict.fromkeys(labels[p] for item in row['observations']
                                      if not model or item['id'] in model['evidence_refs'] for p in item['source_refs']))
        arguments = ('<p><strong>Аргументы (' + escape(refs) + ').</strong> ' + escape(model['why']) + '</p>'
                     + '<p><strong>Предполагаемый механизм.</strong> ' + escape(model['mechanism']) + '</p>'
                     + '<p><strong>Риск при подтверждении.</strong> ' + escape(model['risk']) + '</p>'
                     + '<p><strong>Связь с повреждением: '
                     + ('предполагается' if model['association']['level'] == 'plausible' else 'не установлена')
                     + '.</strong> ' + escape(model['association']['basis']) + '</p>'
                     + _list(tuple(x['feature'] + ': ' + x['how_to_check'] + ' Поддерживает: '
                                   + x['would_support'] + ' Ослабляет: ' + x['would_weaken']
                                   for x in model['discriminators']))) if model else (
                         '<p>Опора на снимки: ' + escape(refs) + '. Подробные аргументы модели в этой сохранённой редакции отсутствуют.</p>')
        counter = ('<p><strong>Противоречащие наблюдения: ' + escape(', '.join(dict.fromkeys(labels[p] for item in row['counter_observations'] for p in item['source_refs']))) + '.</strong> '
                   + escape(' '.join(observation_text(item['text']) for item in row['counter_observations'])) + '</p>') if row['counter_observations'] else ''
        interpretations.append('<section class="hypothesis"><h3>' + escape(row['label']) + ' · уверенность '
                               + working_differential.CONFIDENCE[row['confidence']] + '</h3>' + arguments + counter
                               + '<p><strong>Если версия подтвердится.</strong> ' + escape(' '.join(row['reference_facts'])) + '</p>'
                               + '<p><strong>Что ограничивает вывод.</strong> ' + escape(' '.join(row['limitations'])) + '</p></section>')
    treatment = ('<section class="treatment-plan"><h2>Рекомендации по действующим веществам · РФ</h2>'
                 + _list(agronomic_act.ingredient_lines(act))
                 + _list((*act['thresholds'], *act['constraints'])) + '</section>') if act['options'] else (
                     '<section><h2>Действующие вещества</h2><p>' + escape(act['coverage']) + '</p></section>')
    return ('<section><h2>Наблюдения по снимкам</h2>' + _list(observed) + '</section>'
            + '<section><h2>Агрономическое обоснование</h2>' + ''.join(interpretations) + '</section>'
            + treatment + '<section><h2>План обследования и решения</h2>' + _list(act['actions']) + '</section>')


def _bind_observations(normalized, observation, labels, captions, visible):
    vocabulary = set(quality.load_catalog()["signs"].values())
    suitable = {photo["id"] for photo in normalized["images"] if usable_photo(photo)}
    by_sign = {}
    for item in observation["observations"]:
        refs = set(item["source_refs"])
        sign = item["text"]
        if sign not in vocabulary or item["kind"] != "OBSERVED" or not refs or not refs <= suitable:
            continue
        by_sign.setdefault(sign, set()).update(refs)
        for ref in refs:
            captions.setdefault(ref, sign.rstrip("."))
    return tuple(
        f"{sign.rstrip('.')} ({', '.join(labels[ref] for ref in labels if ref in by_sign[sign])})."
        if sign in by_sign else sign for sign in visible
    )


def _alternatives(normalized, result):
    gate = result["quality_gate"]
    catalog = quality.load_catalog()
    crop = phenology.effective_crop(normalized, result["observations"])
    rules = quality.approved_rules(catalog, crop)
    vocabulary = catalog["signs"]
    evidence = gate["rule_evidence"]
    primary = gate["conclusion"]["rule_id"]
    entries = []
    for code in (primary, *gate["rejected_alternatives"]):
        rule, proof = rules[code], evidence[code]

        def signs(key):
            return ", ".join(vocabulary[ref].rstrip(".") for ref in proof[key])

        support = signs("supporting_signs")
        contrary = signs("excluding_signs")
        missing = signs("missing_signs")
        lines = []
        if support:
            lines.append(f"<strong>За.</strong> {escape(support)}.")
        if contrary:
            lines.append(f"<strong>Против.</strong> {escape(contrary)}.")
        if missing:
            lines.append(f"<strong>Проверить.</strong> Найти или исключить следующие признаки: {escape(missing)}.")
        elif support:
            lines.append("<strong>Проверить.</strong> Сопоставить указанные признаки на других растениях.")
        entries.append(f"<tr><th scope='row'>{escape(rule['label'])}</th><td>{'<br>'.join(lines)}</td></tr>")
    return (
        f'<section><h2>{texts.TEXT["report_alternatives"]}</h2>'
        f'<table aria-label="Сравнение версий"><tbody>{"".join(entries)}</tbody></table></section>'
    )


def _object_tables(objects, labels):
    if not objects:
        return ""
    blocks = ['<section><h2>Диагностические объекты</h2>'
              '<p>Версии ниже помогают выбрать полевую проверку. Статус вывода указан в резюме.</p></section>']
    for item in objects:
        photos = ", ".join(labels[photo] for photo in item["photos"])
        location = f' · {item["location"]}' if item["location"] else ""
        rows = []
        for version in item["versions"]:
            evidence = [("За", version["supports"]), ("Против", " ".join(version["against"])),
                        ("Ограничение", version["limits"]), ("Недостающие доказательства", version["needed"])]
            cells = "".join(f'<p><strong>{label}.</strong> {escape(value)}</p>' for label, value in evidence if value)
            rows.append(f'<tr><th scope="row">{escape(version["label"])}</th><td>{cells}</td></tr>')
        confidence = texts.CONFIDENCE[item["confidence"]]
        morphology = "Видимые особенности насекомого — " + ", ".join(item["traits"]) + "." if item["traits"] else ""
        scope = ("Сравнение приведено для указанной культуры. Её определение по этому набору снимков пока ограничено."
                 if item["conditional_crop"] else "")
        blocks.append(f'<section class="diagnostic-object"><h3>{escape(item["title"])}</h3>'
                      f'<p class="evidence-note">{escape(photos + location)}. Уверенность в наблюдении — {confidence}.</p>'
                      f'{_list(tuple(filter(None, (morphology, scope))))}'
                      f'<table aria-label="Различение причин"><tbody>{"".join(rows)}</tbody></table></section>')
    return "".join(blocks)


def _field_methodology(objects):
    if not objects:
        return ""
    methods = tuple(dict.fromkeys(item["method"] for item in objects))
    sampling = ("На одном маршруте отдельно учитывать растения с признаком и число осмотренных растений. "
                "Сравнить участки с изменениями и соседние участки той же фазы. "
                "Сохранить привязку образцов и кадров к точкам осмотра.")
    return '<section><h2>Методика полевого обследования</h2>' + _list((sampling, *methods)) + '</section>'


def _field_context(normalized):
    context = normalized["context"]
    rows = []
    if REGION.fullmatch(context.get("region", "")):
        rows.append(f'Регион по данным обращения — {context["region"]}.')
    distribution = context["field_distribution"].casefold().strip().rstrip(".")
    if distribution in FIELD_DISTRIBUTION:
        rows.append(f"Распределение со слов клиента — {distribution}.")
    for key, label in (("weather", "О погоде"), ("management_history", "О полевых операциях")):
        if context[key].strip().casefold() not in UNKNOWN_VALUES:
            rows.append(f"{label} есть сведения со слов клиента. Связь с видимыми изменениями требует проверки.")
    for key, fact in sorted(agronomic_context.structured(context).items()):
        rows.append(f'{agronomic_context.LABELS[key]} со слов клиента — {fact["value"]}.')
    return tuple(rows)


def _source_links(sources):
    return "".join(f'<p><a href="{escape(url, quote=True)}">{escape(label)}</a></p>' for label, url in sources)


def _priorities(actions, has_damage, has_stage):
    items = [("Сейчас", actions[0] if actions else texts.ACTION_TEXT["capture_whole_plant"])]
    if len(actions) > 1:
        items.append(("При осмотре", " ".join(actions[1:])))
    if has_damage:
        items.append(("До вмешательства", "Уточнить распространённость изменений и подтвердить их причину."))
        if has_stage:
            items.append(("На следующей фазе", "Повторить съёмку тех же растений и проверить новые органы."))
    return (
        f'<section><h2>{texts.TEXT["report_actions"]}</h2><ol class="priorities">'
        + "".join(f"<li><strong>{escape(label)}.</strong> {escape(action)}</li>" for label, action in items)
        + "</ol></section>"
    )


def _standard_sections(assessment, labels):
    refs = {row["id"]: row["photo_ids"] for row in assessment["chains"]}
    observations = {row["id"]: row["photos"] for row in assessment["observations"]}

    def sources(mapping, ids):
        photos = sorted({photo for key in ids for photo in mapping.get(key, ()) if photo in labels})
        return f' ({", ".join(labels[photo] for photo in photos)})' if photos else ""

    dimensions = []
    for key in ("vegetative", "roots", "stand"):
        detail = assessment["condition"]["dimensions"][key]
        if detail["evidence_refs"]:
            dimensions.append(f'{v31_standard.DIMS[key]}{sources(refs, detail["evidence_refs"])}. {detail["note"]}.')
    nutrition, references = [], []
    for row in assessment["nutrition"]:
        if row["level"]:
            label = row["name"] + sources(observations, row["evidence_refs"])
            nutrition.append(f'{label}. {row["objective"].rstrip(".")}. {row["verify"].rstrip(".")}. {row["limitations"]}.')
            references.append(("Основания сравнительной проверки питания", row["reference"]))
    outlook = assessment["outlook"]
    perspective = (outlook["conditions"].rstrip(".") + ".", outlook["limits"].rstrip(".") + ".")
    return dimensions, nutrition, perspective, tuple(dict.fromkeys(references))


def _standard_priorities(standard):
    blocks = []
    for action in standard["actions"]:
        if action["evidence_refs"]:
            label = {1: "При ближайшем осмотре", 2: "До вмешательства", 3: "На следующей фазе"}[action["priority"]]
            text = f'{action["what"]}. {action["decision_change"]}.'
            blocks.append(f"<li><strong>{label}.</strong> {escape(text)}</li>")
    return (
        f'<section><h2>{texts.TEXT["report_actions"]}</h2><ol class="priorities">{"".join(blocks)}</ol></section>'
    )


def _measurements(result):
    measured = result.get("measured_results", {})
    rows = []
    if "measured_yield_kg_ha" in measured:
        rows.append(f'Ориентир по полевым замерам — {measured["measured_yield_kg_ha"]:g} кг/га.')
    if "gdd_c_days" in measured:
        base = f' при базовой температуре {measured["gdd_base_c"]:g} °C' if "gdd_base_c" in measured else ""
        rows.append(f'Накоплено {measured["gdd_c_days"]:g} градусо-дней{base} по полному периоду замеров.')
    if "maturity_days" in measured:
        low, high = measured["maturity_days"]
        rows.append(f'Сценарий достижения температурного ориентира спелости — {low}–{high} дней при сохранении условий последней декады.')
    if "gross_margin_rub_ha" in measured:
        rows.append(f'Выручка за вычетом учтённых прямых затрат — {measured["gross_margin_rub_ha"]:g} ₽/га.')
    if not rows:
        return ""
    provenance = ""
    if measured.get("origin") == "authenticated_client":
        if measured.get("weather_scope") == "district":
            rows.append("Температурный ряд относится к районной метеостанции.")
        if samples := measured.get("yield_samples"):
            rows.append(f"Число отдельных учётных площадок — {samples}.")
        provenance = _list(("Числа рассчитаны по записям, переданным хозяйством. Проверены единицы, "
                            "даты и полнота ряда. Истинность исходных замеров по снимкам не установлена.",))
    return '<section><h2>Расчёты по полевым данным</h2>' + _list(rows) + provenance + '</section>'


def render_body(normalized, result, date, *, restricted, archived_assessment=None, case_id=None, revision=None):
    images = normalized["images"]
    labels = {i["id"]: f"F{n}" for n, i in enumerate(images, start=1)}
    gate = result["quality_gate"]
    confirmed = gate["status"] == "PASS"
    working = working_differential.view(normalized, result)
    act = agronomic_act.build(normalized, result) if working else None
    if restricted:
        if confirmed or gate["status"] not in ("HOLD", "CLARIFY"):
            raise ValueError("restricted_report_requires_non_pass")
        title_key, rows = client_report.restricted_sections(normalized, result, photo_labels=labels)
    else:
        title_key, rows = "report_title", client_report.sections(normalized, result, photo_labels=labels)
    title = texts.TEXT[title_key]
    sections = dict(rows)
    visual = phenology.select(normalized, result["observations"])
    captions, markers, stage = _visual_details(visual, labels, result["observations"])
    from . import report_language
    captions = report_language.captions(result["observations"], captions)
    relationships = morphology.project(visual)
    for row in relationships:
        for photo in row["photos"]:
            captions.setdefault(photo, row["label"])
    morphology_rows = tuple(
        " ".join((f'{row["label"]} ({", ".join(labels[photo] for photo in row["photos"])}).',
                  *(row[key] + "." for key in ("interpretation", "limitations") if key in row)))
        for row in relationships
    )
    positive = tuple(row["significance"] + "." for row in relationships if row["positive"])
    morphology_sources = tuple(dict.fromkeys(
        (f'Основание оценки · {row["label"]}', row["source"]) for row in relationships if "source" in row
    ))
    visible = _bind_observations(normalized, result["observations"], labels, captions, sections["report_signs"])
    standard = archived_assessment or v31_adapter.assess(normalized, result["observations"], visual)
    dimensions, specific_nutrition, specific_outlook, standard_sources = (
        _standard_sections(standard, labels) if standard else ((), (), (), ())
    )
    objects, object_sources = professional_assessment.build(
        visual, declared_crop=normalized["crop"], observed_crop=result["observations"]["crop"],
    )
    has_damage = visible != (texts.TEXT["report_findings_unknown"],)
    nutrition = bool(visual and any(
        finding["organ"] == "leaf" and finding["pattern"] == "discoloration" for finding in visual["findings"]
    ))
    conclusions = sections.get("report_hypothesis", ())
    summary = (
        f"{texts.TEXT['report_hypothesis']} — {conclusions[0]}. {texts.TEXT['remote_limit']}"
        if conclusions else
        f"{visible[0]} {texts.TEXT['preliminary_limit']}" if has_damage else
        f"{morphology_rows[0]} {texts.TEXT['preliminary_limit']}" if relationships else
        f"{texts.TEXT['report_findings_unknown']} {texts.TEXT['preliminary_limit']}"
    )
    if restricted:
        summary += " " + texts.TEXT["report_restricted_use"]
    if working:
        summary = working_differential.summary(working)
        title = 'Агрономическое заключение'
    phase_source = visual["stage"] if visual else None
    if phase_source:
        lifecycle = lifecycle_knowledge.phase_note(visual["crop"], phase_source["code"])
    else:
        phase_crop = normalized["crop"]
        phase_code = phenology.reported_stage(normalized, phase_crop)
        if phase_code:
            stage = (*stage, f"Фаза со слов клиента — BBCH {phase_code}.")
        lifecycle = lifecycle_knowledge.phase_note(phase_crop, phase_code)
    if lifecycle and not (visual and visual["crop"] not in ("UNKNOWN", normalized["crop"])
                          and normalized["crop"] != "UNKNOWN"):
        qualifier = "Для наблюдаемой фазы. " if phase_source else "Для фазы, указанной хозяйством. "
        dimensions = (*dimensions, qualifier + lifecycle["physiology"])
        specific_nutrition = (*specific_nutrition, lifecycle["nutrition"])
        standard_sources = (*standard_sources, tuple(lifecycle["source"]))
    inputs = (*tuple(row for row in sections["report_inputs"] if row not in stage), *_field_context(normalized))
    compact = bool(working) or len(objects) <= 1 and len(relationships) <= 5
    observed_block = f'<h2>{texts.TEXT["report_signs"]}</h2>' + _list(visible)
    morphology_block = (
        ("<h2>Морфология</h2>" + _list((*markers, *morphology_rows)) if markers or morphology_rows else "")
        + ("<h2>Положительные признаки</h2>" + _list(tuple(dict.fromkeys(positive))) if positive else "")
    )
    condition_block = ("<h2>Физиология и состояние посева</h2>" + _list(dimensions) if dimensions else "")
    inputs_block = (f'<h2>{texts.TEXT["report_inputs"]}</h2>' + _list(inputs)
                    + ("<h2>Признаки развития</h2>" + _list(stage) if stage else ""))
    analyses = (
        f'<div class="analysis"><section>{inputs_block}{observed_block}{condition_block}</section>'
        f'<section>{morphology_block}</section></div>' if compact and morphology_block else
        f'<div class="analysis"><section>{inputs_block}{morphology_block}</section>'
        f'<section>{observed_block}{condition_block}</section></div>'
    )
    nutrition_section = (
        "<section><h2>Питание и состояние растений</h2><p>Окраска листа сама по себе "
        "не устанавливает дефицит. Если изменение устойчиво, сравните один и тот же ярус у растений "
        "с изменённой и обычной окраской. Для оценки питания можно сопоставить анализ тканей и почвы "
        "из этих зон.</p></section>" if nutrition else ""
    )
    perspective = (
        "<section><h2>Условная перспектива и риск бездействия</h2><p>Без повторного осмотра можно пропустить "
        "появление признаков на новых органах и соседних растениях. Сравнение одних и тех же точек покажет, "
        "остаётся ли изменение локальным. Масштаб для поля требует отдельного учёта.</p></section>"
        if has_damage else ""
    )
    limits = sections["report_confidence"]
    if confirmed:
        sources = (texts.TEXT["report_source_photos"], limits[-1])
        if stage:
            sources += (texts.TEXT["report_source_bbch"],)
        limits = limits[:-1]
    else:
        sources = sections["report_sources"]
        # The same diagnostic scope is already in the lead.
        limits = tuple(item for item in limits[:-1] if item != texts.TEXT["preliminary_limit"])
    if working:
        object_sources = working['sources']
    if act:
        object_sources = act['sources']
    citation = (
        f'<p><a href="{NUTRITION_REFERENCE}">University of Minnesota Extension · сравнительный отбор образцов, 2023</a></p>'
        if nutrition else ""
    )
    checks = tuple(dict.fromkeys(row["field_check"] + "." for row in relationships if "field_check" in row))
    actions = (
        ("Сравнить распространение признака по методике обследования.", *checks[:2]) if objects else
        checks[:3] if checks else sections["report_actions"]
    )
    if compact and objects:
        # Keep the object-specific field method in the priority list.
        actions = (objects[0]["method"], *checks[:1])
    qualification = "Динамика после съёмки не проверена."
    limits = (*limits, qualification)
    reason = gate.get("reason")
    if reason in ("contradictory_evidence", "crop_conflict", "unresolved_alternatives"):
        limits = (*limits, texts.hold_message("QUALITY_HOLD", reason))
    if compact:
        protection = ("<p class='protection-note'><strong>До обработки.</strong> Подтвердить причину "
                      "и проверить действующий регламент.</p>")
    else:
        protection = ("<section><h2>Чего делать не следует</h2><p>Не выбирать обработку только по сходству с фотографией. "
                      "Схему защиты составляют после подтверждения причины и проверки действующего регламента. "
                      "Для решения о вмешательстве также требуется оценка распространённости.</p></section>")
    if compact and has_damage:
        perspective = ("<section><h2>Условная перспектива</h2><p>Сравнить те же точки при следующем осмотре. "
                       "Появление признаков на новых органах или растениях меняет приоритет обследования.</p></section>")
    if compact and nutrition:
        nutrition_section = ("<section><h2>Питание</h2><p>Сравнить один ярус. При устойчивом различии сопоставить "
                             "анализ тканей и почвы из двух зон. Дефицит по фото не установлен.</p></section>")
    if specific_nutrition:
        nutrition_section = '<section><h2>Питание и состояние растений</h2>' + _list(specific_nutrition) + '</section>'
    if specific_outlook and (dimensions or specific_nutrition):
        perspective = '<section><h2>Условная перспектива</h2>' + _list(specific_outlook) + '</section>'
    priorities = (
        _standard_priorities(standard) if standard and any(row["evidence_refs"] for row in standard["actions"])
        else _priorities(actions, has_damage, bool(stage))
    )
    if working:
        priorities = ('<section><h2>Приоритетные действия</h2>' + _list((
            'Сейчас. Проверить различительные признаки, указанные выше; сохранить привязку личинки и следов к тому же органу.',
            'До решения о вмешательстве. Учесть число затронутых и осмотренных растений на нескольких участках.',
            'При следующем осмотре. Отметить появление свежих следов и изменение числа затронутых растений.',
        )) + '</section>')
    follow_up = (
        '<div class="analysis lower-analysis"><section>' + nutrition_section + perspective
        + '</section><section>' + priorities + '</section></div>' + protection
        if compact and (nutrition_section or perspective) else
        nutrition_section + perspective + _field_methodology(objects) + protection + priorities
    )
    footer = (_list((*limits, *sources)) + _source_links((*morphology_sources, *object_sources, *standard_sources)) + citation)
    if working:
        links = tuple(dict.fromkeys((*morphology_sources, *object_sources, *standard_sources)))
        footer = ('<p>' + escape(' '.join((*limits, *sources))) + '</p><p>'
                  + ' · '.join(f'<a href="{escape(url, quote=True)}">{escape(label)}</a>' for label, url in links)
                  + '</p>' + citation)
    return title, (
        f'<main class="{"compact" if compact else "expanded"}">'
        f'<header class="masthead"><span class="brand">AGROSCAN</span><span class="detail">Диагностика растений<br>{escape(date)}</span></header>'
        f'<h1>{escape(title)}</h1>'
        + (f'<p>Обращение {'AS-' + hashlib.sha256(str(case_id).encode()).hexdigest()[:12].upper()} · редакция {escape(str(revision))}</p>' if case_id is not None else '')
        + f'<div class="summary">{escape(summary)}</div>'
        + ('<section><h2>Что делать сейчас</h2><p><strong>' + escape(act['verdict']) + '</strong> '
           + escape(act['treatment_need']) + '</p><p>' + escape(act['decision']) + '</p></section>' if act else '')
        + _photo_strip(images, labels, captions)
        + analyses
        + (_alternatives(normalized, result) if confirmed else "")
        + ('' if act else _working_versions(working, labels) if working else _object_tables(objects, labels))
        + (_act_sections(act, labels) if act else follow_up)
        + _measurements(result)
        + f'<footer><strong>{texts.TEXT["report_confidence"]}.</strong>' + footer + '</footer></main>'
    )
