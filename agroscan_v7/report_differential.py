"""Select bounded literature comparisons for a visible diagnostic object."""

from . import knowledge_cards, quality


# The paired discriminators below use the same object and the literature group.
# A missing or unrecognised detail supplies neither support nor counterevidence.
DISCRIMINATORS = {
    "corn-smuts": {
        "galls_with_normal_kernels": (
            "corn-common-smut", "corn-head-smut",
            "На початке видны отдельные вздутия рядом с зерновками обычной формы.",
            "На снятом участке сохраняются обычные зерновки. Полное замещение початка не показано.",
        ),
    },
    "corn-leaf-marks": {
        "long_tapered": (
            "corn-nclb", "corn-gls",
            "На повреждённом листе виден вытянутый участок с суженными концами.",
            "Границы наблюдаемого пятна сужаются. Прямые боковые края между жилками не показаны.",
        ),
        "vein_bounded": (
            "corn-gls", "corn-nclb",
            "Боковые границы пятна идут вдоль жилок.",
            "Границы идут по жилкам. Суженных концов наблюдаемое пятно не показывает.",
        ),
    },
    "wheat-rust-pustules": {
        "pustule_rows": (
            "wheat-stripe-rust", "wheat-leaf-rust",
            "На листе различимы продольные ряды пустул.",
            "Видимые пустулы выстроены в ряды. Рассеянный рисунок на этом участке не показан.",
        ),
        "pustules_scattered": (
            "wheat-leaf-rust", "wheat-stripe-rust",
            "На листе различимы разрозненные округлые пустулы.",
            "На снятом листе виден рассеянный рисунок без различимых продольных рядов.",
        ),
    },
}


def _arguments(group, code, finding):
    trait = finding.get("appearance")
    signal = DISCRIMINATORS.get(group, {}).get(trait)
    if signal is None or finding["organ"] not in ("ear", "grain", "leaf"):
        return "", ()
    support_id, counter_id, support, counter = signal
    return (support if code == support_id else "", (counter,) if code == counter_id else ())


def comparisons(crop, finding):
    group = knowledge_cards.group_for(crop, finding)
    if group is None:
        return (), ()
    book, _ = knowledge_cards.catalog(crop)
    cards = {card["id"]: card for card in book["cards"] if card["group"] == group}
    versions, sources = [], []
    for code, card in sorted(cards.items()):
        # Use one discriminating claim per card. Questions and REASONING free
        # text are never sent to the PDF. No individual evidence is inferred.
        criterion = next((alt["distinguish"] for alt in card["alternatives"] if alt["id"] in cards), None)
        if criterion is None or any(quality._TREATMENT.search(value) for value in (card["label"], criterion["text"])):
            continue
        supports, against = _arguments(group, code, finding)
        versions.append({
            "label": card["label"], "supports": supports, "against": against,
            "limits": "Справочная версия для сравнения. Специфический признак по материалам не установлен.",
            "needed": criterion["text"],
        })
        for ref in criterion["refs"]:
            source = book["sources"][ref["source"]]
            caption = f'{source["publisher"]} · {source["title"]} · {source["version"]} · {ref["locator"]}'
            sources.append((caption, source["url"]))
    return tuple(versions), tuple(dict.fromkeys(sources))
