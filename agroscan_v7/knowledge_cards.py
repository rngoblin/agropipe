"""Versioned, unreviewed research cards and bounded clarification prompts."""

import hashlib
import re
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from .contracts import ACTION_TEXT, InvalidEvidence
from .provider import strict_json


FILES = {
    "corn": "knowledge/cards-maize-v1.json",
    "sunflower": "knowledge/cards-sunflower-v1.json",
    "winter_wheat": "knowledge/cards-winter-wheat-v1.json",
}
SCHEMA = "agro.v7.knowledge-cards/v1"
STATUS = "scientific_validation_required"
FIELDS = {"photos", "field_distribution", "weather", "growth_stage", "management_history", "symptoms"}
SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


# One organ-pattern pair opens a comparison group. It supplies no evidence for
# an individual cause and never participates in PASS or delivery authorization.
GROUPS = {
    "corn": {
        "corn-smuts": (("ear", "grain", "husk"), ("gall_like",)),
        "corn-ear-molds": (("ear", "grain"), ("spot", "necrosis", "discoloration")),
        "corn-ear-and-stem-insects": (("ear", "stem", "husk", "grain"), ("insect", "tunnel", "frass_like", "surface_loss")),
        "corn-early-root-insects": (("root",), ("insect", "tunnel")),
        "corn-silks-and-tassel-insects": (("tassel",), ("insect",)),
        "corn-lodging": (("root", "stem"), ("deformation", "surface_loss")),
        "corn-leaf-marks": (("leaf",), ("spot", "pustules")),
    },
    "sunflower": {
        "sunflower-head-insects": (("head", "head_back", "achene"), ("insect", "webbing", "frass_like")),
        "sunflower-head-rot": (("head", "head_back"), ("spot", "necrosis")),
        "sunflower-stem-borers": (("stem",), ("insect", "tunnel", "frass_like")),
        "sunflower-stem-lesions": (("stem",), ("spot", "necrosis")),
        "sunflower-emergence-insects": (("root", "stem"), ("insect", "tunnel")),
        "sunflower-leaf-lesions": (("leaf",), ("spot", "pustules")),
        "sunflower-leaf-loss": (("leaf",), ("holes", "surface_loss", "insect")),
    },
    "winter_wheat": {
        "wheat-rust-pustules": (("leaf", "stem", "spike"), ("pustules",)),
        "wheat-leaf-marks": (("leaf",), ("spot", "surface_loss")),
        "wheat-bleached-heads": (("spike",), ("discoloration",)),
        "wheat-spike-insects": (("spike",), ("insect",)),
        "wheat-stem-insects": (("stem",), ("insect", "tunnel", "frass_like")),
        "wheat-grain-insect-feeding": (("grain",), ("insect", "surface_loss", "spot")),
    },
}


def group_for(crop, finding):
    from .report_differential import EVIDENCE, appearance_context

    trait = finding.get("appearance")
    if crop in FILES and (signal := EVIDENCE.get(trait)) and appearance_context(trait, finding["organ"], finding["pattern"]):
        book, _ = catalog(crop)
        if book and (group := next((c["group"] for c in book["cards"] if c["id"] == signal[0]), None)):
            return group
    return next((name for name, (organs, patterns) in GROUPS.get(crop, {}).items()
                 if finding["organ"] in organs and finding["pattern"] in patterns), None)


def _require(condition):
    if not condition:
        raise InvalidEvidence("candidate_card_catalog")


def _text(value, *, maximum=700):
    return isinstance(value, str) and 0 < len(value) <= maximum and value == value.strip()


def _refs(refs, sources):
    _require(isinstance(refs, list) and bool(refs))
    for ref in refs:
        _require(set(ref) == {"source", "locator"} and ref["source"] in sources and _text(ref["locator"]))


def _claim(claim, sources):
    _require(set(claim) == {"text", "refs"} and _text(claim["text"]))
    _refs(claim["refs"], sources)


@lru_cache(maxsize=6)
def _load(raw, crop):
    book = strict_json(raw)
    _require(
        book["schema"] == SCHEMA and book["status"] == STATUS and book["crop"] == crop
        and _text(book["revision"], maximum=60)
    )
    sources = book["sources"]
    for source in sources.values():
        _require(all(_text(source[k]) for k in ("publisher", "title", "version", "url")))
        link = urlsplit(source["url"])
        _require(link.scheme == "https" and link.hostname and not link.username and not link.password)
    cards = {card["id"]: card for card in book["cards"]}
    _require(0 < len(cards) <= 30 and len(cards) == len(book["cards"]))
    for code, card in cards.items():
        _require(SLUG.fullmatch(code) and SLUG.fullmatch(card["group"]) and _text(card["label"]))
        _require(card["kind"] in {"disease", "pest", "abiotic"})
        for field in ("symptoms", "organs", "bbch", "conditions", "limitations"):
            claims = card[field]
            _require(isinstance(claims, list) and bool(claims or field in {"bbch", "conditions"}))
            for claim in claims:
                _claim(claim, sources)
        _require(bool(card["allowed_actions"]) and set(card["allowed_actions"]) <= ACTION_TEXT.keys())
        alternatives = set()
        for entry in card["alternatives"]:
            other = entry["id"]
            _require(other in cards and other != code and cards[other]["group"] == card["group"])
            _require(other not in alternatives)
            alternatives.add(other)
            _claim(entry["distinguish"], sources)
        seen = set()
        for question in card["questions"]:
            pair = (question["against"], question["field"])
            _require(pair[0] in alternatives and pair[1] in FIELDS and pair not in seen)
            _require(_text(question["text"], maximum=350))
            if pair[1] == "photos":
                _require(_text(question["without_photo"], maximum=350))
            seen.add(pair)
            _refs(question["refs"], sources)
        _require(bool(seen))
    return book


def documents():
    root = Path(__file__).parent
    return {crop: (root / path).read_bytes() for crop, path in FILES.items()}


def catalog(crop, *, raw=None):
    if raw is None:
        raw = (Path(__file__).parent / FILES[crop]).read_bytes()
    return _load(raw, crop), hashlib.sha256(raw).hexdigest()


def research_projection(book):
    # Sources and client-facing questions stay in the application. This is context, never evidence.
    return {
        "status": STATUS,
        "revision": book["revision"],
        "rules": [{
            "id": card["id"],
            "label": card["label"],
            "group": card["group"],
            "organs": [claim["text"] for claim in card["organs"]],
            "signs": [claim["text"] for claim in card["symptoms"]],
            "bbch_context": [claim["text"] for claim in card["bbch"]],
            "conditions": [claim["text"] for claim in card["conditions"]],
            "alternatives": [{"id": alt["id"], "distinguish": alt["distinguish"]["text"]}
                             for alt in card["alternatives"]],
            "insufficient_if": [claim["text"] for claim in card["limitations"]],
        } for card in book["cards"]],
    }


def _pair(code, question):
    return ":".join((*sorted((code, question["against"])), question["field"]))


def _prompt_id(text):
    return hashlib.sha256(" ".join(text.casefold().split()).encode()).hexdigest()


def select(crop, obs, reason, gate, suitable, previous=(), *, visual=None):
    """Choose one authored question only within an existing request for evidence."""
    fields = gate.get("requested_fields", ())
    if (gate["status"] != "CLARIFY" or not fields or "crop" in fields
            or gate.get("reason") in {"insufficient_crop_evidence", "photo_stage_conflict"}
            or crop not in FILES or obs["crop"] != crop):
        return None
    valid_refs = {
        item["id"] for item in obs["observations"]
        if item["source_refs"] and set(item["source_refs"]) <= suitable
    }
    remaining = {
        item["label"] for item in reason["hypotheses"]
        if not item["contradicting_refs"] and valid_refs.intersection(item["supporting_refs"])
    }
    book, sha = catalog(crop)
    # Apply the initial fallback only when no model version has been proposed.
    # An explicit narrowing or a previous question must never reopen that group.
    if not reason["hypotheses"] and not previous and visual and visual["crop"] == crop:
        groups = {group_for(crop, finding) for finding in visual["findings"]
                  if finding["photos"] and set(finding["photos"]) <= suitable}
        groups.discard(None)
        if len(groups) == 1:
            group = groups.pop()
            remaining = {card["id"] for card in book["cards"] if card["group"] == group}
    if len(remaining) < 2:
        return None
    previous = set(previous)
    for field in fields:
        if field == "photos" and gate.get("requested_view") not in (None, "closeup"):
            continue
        for card in sorted(book["cards"], key=lambda item: item["id"]):
            if card["id"] not in remaining:
                continue
            for question in card["questions"]:
                if question["field"] == field and question["against"] in remaining:
                    pair = _pair(card["id"], question)
                    prompts = [_prompt_id(question["text"])]
                    if question.get("without_photo"):
                        prompts.append(_prompt_id(question["without_photo"]))
                    if not previous.intersection([pair, *prompts]):
                        return {"crop": crop, "sha256": sha, "card": card["id"],
                                "against": question["against"], "field": field, "pair": pair,
                                "prompts": prompts}
    return None


def resolve(pointer):
    """Resolve immutable checkpoint metadata back to local text, never to LLM text."""
    if not pointer or pointer.get("crop") not in FILES:
        return None
    book, sha = catalog(pointer["crop"])
    if sha != pointer.get("sha256"):
        return None
    for card in book["cards"]:
        if card["id"] == pointer.get("card"):
            for question in card["questions"]:
                if (question["against"] == pointer.get("against")
                        and question["field"] == pointer.get("field")):
                    return question
    return None
