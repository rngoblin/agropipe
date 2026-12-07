"""Print layout and evidence projection for client-facing PDFs."""

from html import escape
from pathlib import Path
import re

from . import client_report, phenology, quality, texts
from .intake import usable_photo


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
        stages += (STAGE_NOTES[visual["stage"]["marker"]],)
    return captions, tuple(morphology), stages


def _photo_strip(images, labels, captions):
    photos = "".join(
        f'<figure><div class="frame"><img src="{escape(i["data_uri"], quote=True)}" alt=""></div>'
        f'<figcaption><strong>{labels[i["id"]]}</strong> · {escape(captions.get(i["id"], "Исходный снимок"))}'
        "</figcaption></figure>"
        for i in images
    )
    return f'<div class="photos photos-{len(images)}">{photos}</div>'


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


def render_body(normalized, result, date, *, restricted):
    images = normalized["images"]
    labels = {i["id"]: f"F{n}" for n, i in enumerate(images, start=1)}
    gate = result["quality_gate"]
    confirmed = gate["status"] == "PASS"
    if restricted:
        if confirmed or gate["status"] not in ("HOLD", "CLARIFY"):
            raise ValueError("restricted_report_requires_non_pass")
        title_key, rows = client_report.restricted_sections(normalized, result, photo_labels=labels)
    else:
        title_key, rows = "report_title", client_report.sections(normalized, result, photo_labels=labels)
    title = texts.TEXT[title_key]
    sections = dict(rows)
    visual = phenology.select(normalized, result["observations"])
    captions, morphology, stage = _visual_details(visual, labels, result["observations"])
    visible = _bind_observations(normalized, result["observations"], labels, captions, sections["report_signs"])
    has_damage = visible != (texts.TEXT["report_findings_unknown"],)
    nutrition = bool(visual and any(
        finding["organ"] == "leaf" and finding["pattern"] == "discoloration" for finding in visual["findings"]
    ))
    conclusions = sections.get("report_hypothesis", ())
    summary = (
        f"{texts.TEXT['report_hypothesis']} — {conclusions[0]}. {texts.TEXT['remote_limit']}"
        if conclusions else
        f"{visible[0]} {texts.TEXT['preliminary_limit']}" if has_damage else
        f"{texts.TEXT['report_findings_unknown']} {texts.TEXT['preliminary_limit']}"
    )
    inputs = tuple(row for row in sections["report_inputs"] if row not in stage)
    distribution = normalized["context"]["field_distribution"].casefold().strip().rstrip(".")
    if distribution in FIELD_DISTRIBUTION:
        inputs += (f"Распределение со слов клиента — {distribution}.",)
    analyses = (
        f'<div class="analysis"><section><h2>{texts.TEXT["report_inputs"]}</h2>' + _list(inputs)
        + ("<h2>Морфология</h2>" + _list(morphology) if morphology else "")
        + ("<h2>Признаки развития</h2>" + _list(stage) if stage else "")
        + f'</section><section><h2>{texts.TEXT["report_signs"]}</h2>' + _list(visible) + "</section></div>"
    )
    nutrition_section = (
        "<section><h2>Питание и состояние растений</h2><p>Окраска листа сама по себе "
        "не устанавливает дефицит. Если изменение устойчиво, сравните один и тот же ярус у растений "
        "с изменённой и обычной окраской. Для оценки питания можно сопоставить анализ тканей и почвы "
        "из этих зон.</p></section>" if nutrition else ""
    )
    perspective = (
        "<section><h2>Условная перспектива</h2><p>Если похожие изменения появятся на новых органах "
        "или соседних растениях, зафиксируйте их распространение и повторите осмотр.</p></section>"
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
    citation = (
        f'<p><a href="{NUTRITION_REFERENCE}">University of Minnesota Extension · сравнительный отбор образцов, 2023</a></p>'
        if nutrition else ""
    )
    actions = sections["report_actions"]
    reproductive = phenology.reproductive_context(visual, result["observations"])
    view = gate.get("requested_view")
    if restricted and view == "reproductive" and reproductive:
        actions = (texts.REPRODUCTIVE_DETAIL[reproductive], *actions)
    elif restricted and view in texts.ALTERNATIVE_QUESTIONS and not client_report.visual_actions(visual):
        actions = (texts.ALTERNATIVE_QUESTIONS[view], *actions)
    return title, (
        f'<header class="masthead"><span class="brand">AGROSCAN</span><span class="detail">Диагностика растений<br>{escape(date)}</span></header>'
        f'<h1>{escape(title)}</h1><p class="deck">Оценка по материалам обращения</p>'
        f'<div class="summary">{escape(summary)}</div>'
        + _photo_strip(images, labels, captions)
        + analyses
        + (_alternatives(normalized, result) if confirmed else "")
        + nutrition_section
        + perspective
        + _priorities(actions, has_damage, bool(stage))
        + f'<footer><strong>{texts.TEXT["report_confidence"]}.</strong>{_list((*limits, *sources))}{citation}</footer>'
    )
