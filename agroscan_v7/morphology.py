"""V3.1 interpretation of typed, photo-bound V7 observations."""

from functools import lru_cache
import json
from pathlib import Path


REFERENCE = Path(__file__).parent / "knowledge" / "morphology-v31.json"
STAGE_FEATURES = {
    "expanded_leaves": "architecture",
    "one_tiller": "shoots",
    "tassel_mid_emerged": "reproductive_structure",
    "silks_visible": "reproductive_structure",
    "bud_between_leaves": "reproductive_structure",
    "ray_flowers_open": "reproductive_structure",
}

# Literal frame descriptions when crop identity remains open. These are not
# substituted crop profiles and carry no inferred agronomic condition.
FRAME_LIMITS = {
    "green": "По цвету листа нельзя установить обеспеченность питанием",
    "shoots": "По снимку нельзя определить продуктивность побегов",
    "architecture": "Видимая форма не устанавливает фазу для всего посева",
    "cover": "Снимок не заменяет учёт густоты по полю",
    "roots": "В кадре видна только часть корней: глубина и состояние корневой системы не определены",
    "adhesion": "Почва скрывает часть поверхности корней",
    "reproductive_structure": "Наличие репродуктивных органов не устанавливает степень созревания",
}


@lru_cache(maxsize=1)
def reference():
    return json.loads(REFERENCE.read_text(encoding="utf-8"))


def retain(data, crop, eligible_photos, stage):
    """Deduplicate evidence without attributing another crop's photo to this one."""
    rules = reference()["crops"].get(crop, FRAME_LIMITS)
    if "morphology" not in data or not rules:
        return ()
    evidence = {}
    for item in data.get("morphology", ()):
        if item["feature"] in rules and set(item["photos"]) <= eligible_photos:
            evidence.setdefault(item["feature"], set()).update(item["photos"])
    if stage:
        feature = STAGE_FEATURES.get(stage["marker"])
        if feature is None and stage["code"][0] in "45678":
            feature = "reproductive_structure"
    else:
        feature = None
    if feature in rules:
        if set(stage["photos"]) <= eligible_photos:
            evidence.setdefault(feature, set()).update(stage["photos"])
    return tuple({"feature": key, "photos": sorted(refs)} for key, refs in sorted(evidence.items()))


def project(visual):
    """No client/model prose and no diagnoses, treatment or publication authority."""
    if not visual:
        return ()
    book = reference()
    rules = book["crops"].get(visual["crop"], {})
    rows = []
    for item in visual.get("morphology", ()):
        feature = item["feature"]
        rule = rules.get(feature)
        observed = {"label": book["features"][feature], "photos": item["photos"]}
        if rule is not None:
            rows.append({**rule, **observed, "positive": feature in ("green", "shoots", "architecture", "cover", "roots", "reproductive_structure")})
        elif visual["crop"] == "UNKNOWN" and feature in FRAME_LIMITS:
            rows.append({**observed, "limitations": FRAME_LIMITS[feature], "positive": False})
    return tuple(rows)
