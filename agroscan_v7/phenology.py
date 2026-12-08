"""Conservative, photo-bound evidence for the existing two-stage pipeline."""

import json
import re
from pathlib import Path

from . import morphology, report_differential
from .contracts import InvalidEvidence
from .intake import usable_photo

BASE_REFERENCE = Path(__file__).parent / "knowledge" / "bbch-v1.json"
REFERENCE = BASE_REFERENCE.with_name("bbch-v2.json")
ORGANS = {"leaf": "лист", "stem": "стебель", "root": "корень", "head": "корзинка",
          "spike": "колос", "ear": "початок", "tassel": "метёлка", "grain": "зерно",
          "growing_point": "точка роста", "achene": "семянка", "head_back": "тыльная сторона корзинки", "husk": "обёртка початка"}
PATTERNS = {"spot": "пятна", "holes": "отверстия", "necrosis": "отмершие участки",
            "discoloration": "изменение окраски", "deformation": "деформация",
            "pustules": "пустулы", "insect": "видимое насекомое", "tunnel": "видимый ход в ткани",
            "webbing": "тонкие нити между частями растения", "frass_like": "частицы, похожие на экскременты",
            "surface_loss": "участок утраты ткани", "gall_like": "вздутый нарост", "unfilled": "участок без выполненных зёрен или семянок"}
APPEARANCES = {
    "yellow": "пожелтение пластинки", "purple": "фиолетовая окраска",
    "interveinal_yellow": "межжилковый хлороз", "pale_bands": "светлые полосы",
    "dry_tip": "подсохший кончик", "dry_margin": "краевой некроз",
    "wilted": "увядание", "distorted": "деформация",
    "apex_dead": "точка роста отмирает", "root_brown": "побурение корней",
    "raised_pustule": "выпуклые пустулы", "flat_patch": "плоское пятно",
    "long_tapered": "вытянутое пятно с суженными концами",
    "vein_bounded": "прямые границы пятна по жилкам",
    "powdery": "поверхностный мучнистый налёт",
    "pustule_rows": "продольные ряды пустул",
    "pustules_scattered": "разрозненные округлые пустулы",
    "galls_with_normal_kernels": "сохранившиеся обычные зерновки рядом с наростом",
}
APPEARANCE_PATTERNS = {
    "yellow": ("discoloration",), "purple": ("discoloration",),
    "interveinal_yellow": ("discoloration",), "pale_bands": ("discoloration",),
    "dry_tip": ("necrosis",), "dry_margin": ("necrosis",), "wilted": ("deformation",),
    "distorted": ("deformation",), "apex_dead": ("necrosis",),
    "root_brown": ("necrosis", "discoloration"),
    "raised_pustule": ("pustules",), "flat_patch": ("spot", "necrosis"),
    "long_tapered": ("spot", "necrosis"), "vein_bounded": ("spot", "necrosis"),
    "powdery": ("spot",), "pustule_rows": ("pustules",),
    "pustules_scattered": ("pustules",), "galls_with_normal_kernels": ("gall_like",),
}
for name, (_, _, organs, patterns, caption) in report_differential.EVIDENCE.items():
    APPEARANCES.setdefault(name, caption.rstrip("."))
    APPEARANCE_PATTERNS[name] = tuple(patterns.split())

LEAF_TIERS = {"lower": "нижний ярус", "middle": "средний ярус", "upper": "верхний ярус"}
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


def reference(*, extended=True):
    return json.loads((REFERENCE if extended else BASE_REFERENCE).read_bytes())


def _object(value, keys, field):
    if not isinstance(value, dict) or set(value) != set(keys.split()):
        raise InvalidEvidence("invalid_visual_fields", field=field)


def _list(value, limit, field):
    if not isinstance(value, list) or len(value) > limit:
        raise InvalidEvidence("invalid_visual_list", field=field)
    return value


def _enum(value, choices, field):
    if not isinstance(value, str) or value not in choices:
        raise InvalidEvidence("invalid_visual_code", field=field)


def _refs(value, photos, field):
    _list(value, 4, field)
    if not value:
        raise InvalidEvidence("empty_visual_refs", field=field)
    for index, ref in enumerate(value):
        _enum(ref, photos, f"{field}[{index}]")
    if len(set(value)) != len(value):
        raise InvalidEvidence("duplicate_visual_refs", field=field)


def validate(value, photos):
    base = {key: item for key, item in value.items() if key != "morphology"} if isinstance(value, dict) else value
    _object(base, "crop_signs stage findings extent missing_views", "$.visual")
    path = "$.visual.morphology"
    features = morphology.reference()["features"]
    for index, item in enumerate(_list(value.get("morphology", []), len(features), path)):
        item_path = f"{path}[{index}]"
        _object(item, "feature photos", item_path)
        _enum(item["feature"], features, item_path + ".feature")
        _refs(item["photos"], photos, item_path + ".photos")
    crops = reference()["crops"]
    signs = "$.visual.crop_signs"
    for index, sign in enumerate(_list(value["crop_signs"], 8, signs)):
        path = f"{signs}[{index}]"
        _object(sign, "crop marker photo", path)
        _enum(sign["crop"], crops, path + ".crop")
        _enum(sign["marker"], crops[sign["crop"]]["crop_markers"], path + ".marker")
        _enum(sign["photo"], photos, path + ".photo")
    if (stage := value["stage"]) is not None:
        path = "$.visual.stage"
        _object(stage, "crop marker leaf_count code photos confidence", path)
        _enum(stage["crop"], crops, path + ".crop")
        _enum(stage["confidence"], ("medium", "high"), path + ".confidence")
        _refs(stage["photos"], photos, path + ".photos")
        if not isinstance(stage["code"], str):
            raise InvalidEvidence("invalid_bbch_code", field=path + ".code")
        if stage["marker"] == "expanded_leaves":
            count = stage["leaf_count"]
            if type(count) is not int or not 1 <= count <= 30:
                raise InvalidEvidence("bbch_leaf_count_mismatch", field=path + ".leaf_count")
            if stage["code"] != str(10 + min(count, 9)):
                raise InvalidEvidence("bbch_leaf_count_mismatch", field=path + ".code")
            if stage["crop"] == "sunflower" and count in (1, 3):
                raise InvalidEvidence("undefined_sunflower_bbch_code", field=path + ".code")
        else:
            rule = crops[stage["crop"]]["stages"].get(stage["code"])
            if not rule or rule[0] != stage["marker"]:
                raise InvalidEvidence("bbch_marker_mismatch", field=path + ".code")
            if stage["leaf_count"] is not None:
                raise InvalidEvidence("bbch_marker_mismatch", field=path + ".leaf_count")
    findings = "$.visual.findings"
    for index, item in enumerate(_list(value["findings"], 8, findings)):
        path = f"{findings}[{index}]"
        required = ({key: raw for key, raw in item.items() if key not in ("pest_traits", "leaf_tier", "appearance")}
                    if isinstance(item, dict) else item)
        _object(required, "organ pattern location pest photos confidence", path)
        _enum(item["organ"], ORGANS, path + ".organ")
        _enum(item["pattern"], PATTERNS, path + ".pattern")
        _enum(item["location"], LOCATIONS, path + ".location")
        if "leaf_tier" in item:
            if item["organ"] != "leaf":
                raise InvalidEvidence("leaf_tier_without_leaf", field=path + ".leaf_tier")
            _enum(item["leaf_tier"], LEAF_TIERS, path + ".leaf_tier")
        if "appearance" in item:
            trait = item["appearance"]
            _enum(trait, APPEARANCES, path + ".appearance")
            if (item["pattern"] not in APPEARANCE_PATTERNS[trait]
                    or not report_differential.appearance_context(trait, item["organ"], item["pattern"])
                    or (trait == "galls_with_normal_kernels" and item["organ"] not in ("ear", "grain"))
                    or (trait == "root_brown" and item["organ"] != "root")
                    or (trait == "apex_dead" and item["organ"] not in ("stem", "growing_point"))
                    or (trait == "dry_tip" and item["location"] != "tip")
                    or (trait == "dry_margin" and item["location"] != "edge")):
                raise InvalidEvidence("appearance_context_mismatch", field=path + ".appearance")
        _enum(item["confidence"], ("medium", "high"), path + ".confidence")
        _refs(item["photos"], photos, path + ".photos")
        traits = _list(item.get("pest_traits", []), len(PEST_TRAITS), path + ".pest_traits")
        for position, trait in enumerate(traits):
            _enum(trait, PEST_TRAITS, f"{path}.pest_traits[{position}]")
        if item["pattern"] == "insect":
            _enum(item["pest"], PESTS, path + ".pest")
        elif item["pest"] is not None or traits:
            raise InvalidEvidence("unseen_pest", field=path + (".pest" if item["pest"] is not None else ".pest_traits"))
    if (extent := value["extent"]) is not None:
        path = "$.visual.extent"
        _object(extent, "photo affected visible unit", path)
        _enum(extent["photo"], photos, path + ".photo")
        _enum(extent["unit"], ("leaf", "plant"), path + ".unit")
        if type(extent["visible"]) is not int or not 5 <= extent["visible"] <= 100:
            raise InvalidEvidence("invalid_visible_sample", field=path + ".visible")
        if type(extent["affected"]) is not int or not 0 <= extent["affected"] <= extent["visible"]:
            raise InvalidEvidence("invalid_visible_sample", field=path + ".affected")
    views = "$.visual.missing_views"
    for index, view in enumerate(_list(value["missing_views"], len(VIEWS), views)):
        _enum(view, VIEWS, f"{views}[{index}]")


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
    # For crop-specific relationships require a crop cue on every cited frame.
    # An unlabelled field photo does not establish that it depicts the same crop.
    feature_photos = valid if crop == "UNKNOWN" else {s["photo"] for s in signs if s["crop"] == crop}
    features = morphology.retain(data, crop, feature_photos, stage)
    return {"reference": reference()["revision"], "crop": crop, "crop_signs": signs,
            "stage": stage, "findings": findings, "extent": extent,
            "missing_views": list(dict.fromkeys(data["missing_views"])),
            **({"morphology": list(features)} if features else {})}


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
        key = (finding["organ"], finding["pattern"], finding["location"], finding["pest"], refs, traits, finding.get("leaf_tier"), finding.get("appearance"))
        previous = selected.setdefault(key, {**finding, "photos": refs, "pest_traits": traits})
        if previous["confidence"] != finding["confidence"]:
            previous["confidence"] = "medium"
    return tuple(selected.values())


def reported_stage(normalized, crop):
    value = normalized["context"].get("growth_stage", "").strip()
    match = re.fullmatch(r"BBCH\s*([0-9]{2})", value, re.I)
    if not match or crop not in reference()["crops"]:
        return None
    code = match.group(1)
    book = reference()
    declared_codes = book["crops"][crop]["stages"]
    measured_codes = book["inspection_only"].get(crop, {})
    leaf = code in ("11", "12", "13", "14", "15", "16", "17", "18", "19")
    if crop == "sunflower" and code in ("11", "13"):
        leaf = False
    return code if leaf or code in declared_codes or code in measured_codes else None


def conflicts_with_reported_stage(normalized, visual):
    stage = visual["stage"]
    if stage is None:
        return False
    reported_code = reported_stage(normalized, stage["crop"])
    if reported_code is not None:
        return reported_code != stage["code"]
    if stage["leaf_count"] is None:
        return False
    reported = re.fullmatch(r"(?:фаза\s+)?(\d{1,2})\s+лист(?:а|ов|ьев)?[.!]?",
                            normalized["context"]["growth_stage"].strip(), re.I)
    return bool(reported and int(reported[1]) != stage["leaf_count"])
