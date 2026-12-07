"""Select bounded literature comparisons for a visible diagnostic object."""

from . import knowledge_cards, quality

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
        description = criterion["text"]
        versions.append({
            "label": card["label"], "supports": "", "against": (),
            "limits": "Справочная версия для сравнения. Специфический признак по материалам не установлен.",
            "needed": description,
        })
        for ref in criterion["refs"]:
            source = book["sources"][ref["source"]]
            caption = f'{source["publisher"]} · {source["title"]} · {source["version"]} · {ref["locator"]}'
            sources.append((caption, source["url"]))
    return tuple(versions), tuple(dict.fromkeys(sources))
