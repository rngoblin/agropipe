"""Conservative, photo-bound evidence for the existing two-stage pipeline."""

import json
import re
from pathlib import Path

from .intake import usable_photo

REFERENCE = Path(__file__).parent / "knowledge" / "bbch-v1.json"
ORGANS = {"leaf": "лист", "stem": "стебель", "root": "корень", "head": "корзинка",
          "spike": "колос", "ear": "початок", "tassel": "метёлка", "grain": "зерно",
          "achene": "семянка", "head_back": "тыльная сторона корзинки", "husk": "обёртка початка"}
PATTERNS = {"spot": "пятна", "holes": "отверстия", "necrosis": "отмершие участки",
            "discoloration": "изменение окраски", "deformation": "деформация",
            "pustules": "пустулы", "insect": "видимое насекомое", "tunnel": "видимый ход в ткани",
            "webbing": "тонкие нити между частями растения", "frass_like": "частицы, похожие на экскременты",
            "surface_loss": "участок утраты ткани", "gall_like": "вздутый нарост", "unfilled": "участок без выполненных зёрен или семянок"}
LOCATIONS = {"edge": "по краю", "between_veins": "между жилками", "veins": "вдоль жилок",
             "tip": "на верхушке", "base": "у основания", "underside": "на нижней стороне",
             "surface": "на поверхности", "central": "в центре", "peripheral": "по периферии", "unknown": ""}
PESTS = {"aphid_like": "насекомое, похожее на тлю", "caterpillar_like": "личинка, похожая на гусеницу",
         "beetle_like": "насекомое, похожее на жука", "unidentified": "насекомое без определённого вида"}
PEST_TRAITS = {"elongated_body": "вытянутое тело", "visible_segments": "различимые сегменты тела",
               "visible_head": "различимая головная капсула", "visible_legs": "различимые ноги",
               "visible_wings": "различимые крылья", "visible_elytra": "различимые надкрылья",
               "colony": "скопление особей"}
VIEWS = ("whole_plant", "leaf_underside", "stem_base", "root_detail", "reproductive", "closeup", "field_view")
TRACE_PATTERNS = frozenset(("holes", "tunnel", "webbing", "frass_like", "surface_loss"))


def reference():
    return json.loads(REFERENCE.read_bytes())


def _object(value, keys):
    if not isinstance(value, dict) or set(value) != set(keys.split()):
        raise ValueError("invalid_visual_fields")


def _list(value, limit):
    if not isinstance(value, list) or len(value) > limit:
        raise ValueError("invalid_visual_list")
    return value


def _enum(value, choices):
    if not isinstance(value, str) or value not in choices:
        raise ValueError("invalid_visual_code")


def _refs(value, photos, *, limit=4):
    _list(value, limit)
    if not value:
        raise ValueError("empty_visual_refs")
    for ref in value:
        _enum(ref, photos)
    if len(set(value)) != len(value):
        raise ValueError("duplicate_visual_refs")


def validate(value, photos):
    _object(value, "crop_signs stage findings extent missing_views")
    crops = reference()["crops"]
    for sign in _list(value["crop_signs"], 8):
        _object(sign, "crop marker photo")
        _enum(sign["crop"], crops)
        _enum(sign["marker"], crops[sign["crop"]]["crop_markers"])
        _enum(sign["photo"], photos)
    if (stage := value["stage"]) is not None:
        _object(stage, "crop marker leaf_count code photos confidence")
        _enum(stage["crop"], crops)
        _enum(stage["confidence"], ("medium", "high"))
        _refs(stage["photos"], photos)
        if not isinstance(stage["code"], str):
            raise ValueError("invalid_bbch_code")
        if stage["marker"] == "expanded_leaves":
            count = stage["leaf_count"]
            if type(count) is not int or not 1 <= count <= 30 or stage["code"] != str(10 + min(count, 9)):
                raise ValueError("bbch_leaf_count_mismatch")
            if stage["crop"] == "sunflower" and count in (1, 3):
                raise ValueError("undefined_sunflower_bbch_code")
        else:
            rule = crops[stage["crop"]]["stages"].get(str(stage["code"]))
            if not rule or rule[0] != stage["marker"] or stage["leaf_count"] is not None:
                raise ValueError("bbch_marker_mismatch")
    for item in _list(value["findings"], 8):
        _object({key: value for key, value in item.items() if key != "pest_traits"} if isinstance(item, dict) else item,
                "organ pattern location pest photos confidence")
        _enum(item["organ"], ORGANS)
        _enum(item["pattern"], PATTERNS)
        _enum(item["location"], LOCATIONS)
        _enum(item["confidence"], ("medium", "high"))
        _refs(item["photos"], photos)
        traits = _list(item.get("pest_traits", []), len(PEST_TRAITS))
        for trait in traits:
            _enum(trait, PEST_TRAITS)
        if item["pattern"] == "insect":
            _enum(item["pest"], PESTS)
        elif item["pest"] is not None or traits:
            raise ValueError("unseen_pest")
    if (extent := value["extent"]) is not None:
        _object(extent, "photo affected visible unit")
        _enum(extent["photo"], photos)
        _enum(extent["unit"], ("leaf", "plant"))
        if not (type(extent["affected"]) is type(extent["visible"]) is int
                and 0 <= extent["affected"] <= extent["visible"] <= 100 and extent["visible"] >= 5):
            raise ValueError("invalid_visible_sample")
    views = _list(value["missing_views"], len(VIEWS))
    for view in views:
        _enum(view, VIEWS)


def select(normalized, accepted):
    """Keep only usable photo corroboration. The raw checkpoint remains available."""
    data = accepted.get("visual")
    if not normalized.get("visual_first") or data is None:
        return None
    valid = {item["id"] for item in normalized["images"] if usable_photo(item)}
    signs = [s for s in data["crop_signs"] if s["photo"] in valid]
    crop = accepted["crop"]
    # A model confidence label alone cannot settle the crop or an exact stage.
    if (any(s["crop"] != crop for s in signs) or len({s["photo"] for s in signs}) < 2
            or len({s["marker"] for s in signs}) < 2
            or (crop == "winter_wheat" and normalized["crop"] == "UNKNOWN")):
        crop = "UNKNOWN"
    findings = [f for f in data["findings"] if set(f["photos"]) <= valid]
    if crop != "UNKNOWN":
        allowed = reference()["crops"][crop]["organ"]
        findings = [f for f in findings if f["organ"] in allowed]
    stage = data["stage"]
    if stage and (stage["crop"] != crop or stage["confidence"] != "high"
                  or len(stage["photos"]) < 2 or not set(stage["photos"]) <= valid):
        stage = None
    extent = data["extent"]
    if extent and not (extent["photo"] in valid and any(
        f["confidence"] == "high" and f["pattern"] != "insect" and extent["photo"] in f["photos"]
        and (extent["unit"] == "plant" or f["organ"] == "leaf") for f in findings
    )):
        extent = None
    return {"reference": reference()["revision"], "crop": crop, "crop_signs": signs,
            "stage": stage, "findings": findings, "extent": extent,
            "missing_views": list(dict.fromkeys(data["missing_views"]))}


def effective_crop(normalized, accepted):
    source = normalized["crop"]
    visual = select(normalized, accepted)
    if source == "UNKNOWN" and visual is not None:
        return visual["crop"]
    return source


def sunflower_reproductive_context(visual, observed):
    """Use a visible head or broad flowering phase without accepting an exact BBCH code."""
    if not visual or visual["crop"] != "sunflower":
        return None
    head_photos = {s["photo"] for s in visual["crop_signs"] if s["marker"] == "sunflower_head"}
    stage = (observed.get("visual") or {}).get("stage")
    if (stage and stage["crop"] == "sunflower" and stage["marker"] == "ray_flowers_open"
            and len(stage["photos"]) >= 2 and set(stage["photos"]) <= head_photos):
        return "flowering"
    if head_photos or any(f["organ"] == "head" for f in visual["findings"]):
        return "head_visible"
    return None


def reproductive_context(visual, observed):
    if not visual or visual["crop"] == "UNKNOWN":
        return None
    if visual["crop"] == "sunflower":
        return sunflower_reproductive_context(visual, observed)
    organs = {item["marker"] for item in visual["crop_signs"]} | {item["organ"] for item in visual["findings"]}
    stage = (observed.get("visual") or {}).get("stage")
    spike_photos = {item["photo"] for item in visual["crop_signs"] if item["marker"] == "wheat_spike"}
    if visual["crop"] == "winter_wheat" and organs.intersection({"wheat_spike", "spike"}):
        if (stage and stage["crop"] == "winter_wheat" and stage["marker"] == "whole_spike_emerged"
                and len(stage["photos"]) >= 2 and set(stage["photos"]) <= spike_photos):
            return "spike_emerged"
        return "spike_visible"
    if visual["crop"] == "corn":
        if "ear" in organs:
            return "ear_visible"
        if "tassel" in organs:
            return "tassel_visible"
    return None


def same_crop_objects(visual):
    """Deduplicate findings without assuming separate photos show the same plant."""
    selected = {}
    for finding in visual.get("findings", ()) if visual else ():
        refs = tuple(sorted(set(finding["photos"])))
        traits = tuple(sorted(set(finding.get("pest_traits", ()))))
        key = (finding["organ"], finding["pattern"], finding["location"], finding["pest"], refs, traits)
        previous = selected.setdefault(key, {**finding, "photos": refs, "pest_traits": traits})
        if previous["confidence"] != finding["confidence"]:
            previous["confidence"] = "medium"
    return tuple(selected.values())


def conflicts_with_reported_stage(normalized, visual):
    stage = visual["stage"]
    if stage is None or stage["leaf_count"] is None:
        return False
    reported = re.fullmatch(r"(?:фаза\s+)?(\d{1,2})\s+лист(?:а|ов|ьев)?[.!]?",
                            normalized["context"]["growth_stage"].strip(), re.I)
    return bool(reported and int(reported[1]) != stage["leaf_count"])
