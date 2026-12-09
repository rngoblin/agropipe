"""Export provider-independent V3.1 relationships for the V7 runtime bundle."""

import json
from pathlib import Path

from agronomy.standard import CROPS, VERSION, knowledge
from v6.morphology import load_profile

FEATURE_LABELS = {
    "green": "Зелёная листовая поверхность",
    "shoots": "Видимые боковые побеги от основания одного растения",
    "architecture": "Видны главный побег и развёрнутые листья",
    "cover": "Сомкнутый покров на снятом участке",
    "roots": "Видны корни и их разветвления",
    "adhesion": "Почва остаётся на поверхности корней",
    "reproductive_structure": "Видны репродуктивные органы",
}
EXCLUDED = {
    "winter_wheat": frozenset(("reproductive_structure",)),
    "corn": frozenset(("shoots", "adhesion")),
    "sunflower": frozenset(("shoots", "adhesion")),
}


def build():
    crops, profiles = {}, {}
    for crop in CROPS:
        profile = load_profile(crop)
        profiles[crop] = [vars(value) for value in profile.values()]
        rows = {}
        for feature in FEATURE_LABELS.keys() - EXCLUDED[crop]:
            ident, dimension, interpretation, significance, limits, action = knowledge(crop, feature)
            rows[feature] = {
                "relationship": ident,
                "dimension": dimension,
                "interpretation": interpretation,
                "significance": significance,
                "limitations": limits,
                "field_check": action,
                "source": profile[ident].source,
            }
        crops[crop] = rows
    return {"standard": VERSION, "features": FEATURE_LABELS, "crops": crops, "profiles": profiles}


if __name__ == "__main__":
    target = Path(__file__).resolve().parents[1] / "agroscan_v7/knowledge/morphology-v31.json"
    target.write_text(json.dumps(build(), ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
