"""Versioned, case-scoped intake. Never sends messages or reserves inference."""

import base64
import hashlib
import json
import re
from io import BytesIO

from PIL import Image, ImageFilter, ImageStat

from . import access, texts
from .images import InvalidImage, normalize_images
from .store import Conflict, canonical


FIELDS = {
    "фаза": "growth_stage",
    "погода": "weather",
    "обработки": "management_history",
    "распределение": "field_distribution",
}
CROPS = {
    "sunflower": "sunflower", "подсолнечник": "sunflower",
    "corn": "corn", "кукуруза": "corn",
    "winter_wheat": "winter_wheat", "озимая пшеница": "winter_wheat",
}
MAX_REVISIONS = 8


def migrate(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS intake_revisions("
        "case_id TEXT NOT NULL REFERENCES cases(id), revision INTEGER NOT NULL,"
        "event_key TEXT NOT NULL UNIQUE, event_digest TEXT NOT NULL,"
        "payload TEXT NOT NULL, state TEXT NOT NULL, issues TEXT NOT NULL,"
        "PRIMARY KEY(case_id,revision))"
    )
    for action in ("UPDATE", "DELETE"):
        db.execute(
            f"CREATE TRIGGER IF NOT EXISTS intake_no_{action.lower()} BEFORE {action} "
            "ON intake_revisions BEGIN SELECT RAISE(ABORT,'immutable'); END"
        )


def parse(text):
    lines = text.splitlines()
    command = lines[0].strip().split() if lines else []
    target = None
    guided = bool(command and command[0] in ("/case", "/supplement"))
    if guided:
        lines = lines[1:]
        if command[0] == "/supplement":
            if len(command) != 2 or not re.fullmatch(r"[a-f0-9]{32}", command[1]):
                raise ValueError("intake_case_reference")
            target = command[1]
        elif len(command) != 1:
            raise ValueError("intake_command")
    crop, context, description = "UNKNOWN", {}, []
    seen = set()
    for index, line in enumerate(lines):
        key, sep, value = line.partition(":")
        key, value = key.strip().casefold(), value.strip()
        if sep and key in {*FIELDS, "культура", "симптомы"}:
            guided = True
            if key in seen or len(value) > 1000:
                raise ValueError("intake_field")
            seen.add(key)
            if key == "культура":
                crop = CROPS.get(value.casefold(), "UNKNOWN")
            elif key == "симптомы":
                description.append(value)
            else:
                context[FIELDS[key]] = value
        elif index == 0 and line.strip().casefold() in CROPS:
            crop = CROPS[line.strip().casefold()]
        else:
            description.append(line)
    return guided, target, {"crop": crop, "text": "\n".join(description).strip(),
                            "photos": [], "context": context}


def usable_photo(photo):
    """Conservative triage for resolution, clipping and near-featureless images."""
    data = base64.b64decode(photo["data_uri"].split(",", 1)[1])
    with Image.open(BytesIO(data)) as image:
        if min(image.size) < 160:
            return False
        grey = image.convert("L")
        grey.thumbnail((320, 320))
        histogram = grey.histogram()
        total = grey.width * grey.height
        if max(sum(histogram[:12]), sum(histogram[244:])) > total * 0.9:
            return False
        edges = grey.filter(ImageFilter.FIND_EDGES)
        interior = edges.crop((1, 1, edges.width - 1, edges.height - 1))
        return ImageStat.Stat(interior).stddev[0] >= 5


def merge_photos(previous, incoming):
    selected = {}
    for item in (*previous, *incoming):
        named = {**item, "id": "photo-1"}
        try:
            normalized = normalize_images([named])[0]
            if usable_photo(normalized):
                selected.setdefault(normalized["sha256"], named)
        except InvalidImage:
            continue
    return [
        {**item, "id": f"photo-{index}"}
        for index, item in enumerate(list(selected.values())[-4:], 1)
    ]


def ascertain(payload, *, visual_first=False):
    if visual_first:
        return ["photos"] if len(payload["photos"]) < 2 else []
    if payload["crop"] == "UNKNOWN":
        return ["crop"]
    issues = []
    if not payload["text"].strip():
        issues.append("symptoms")
    for key in ("growth_stage", "field_distribution"):
        if payload["context"].get(key, "").strip().casefold() in ("", "unknown", "неизвестно", "не знаю", "не указано"):
            issues.append(key)
    if len(payload["photos"]) < 2:
        issues.append("photos")
    return issues


def response(case, state, issues, *, crop="UNKNOWN", view=None):
    result = {"case_id": case, "status": state}
    if state == "clarify":
        result["fields"] = list(issues)
        result["request"] = texts.question(issues, quality=True, crop=crop, view=view)
        result["reply_command"] = "/supplement " + case
        result["message"] = texts.text("clarify", questions=result["request"]) + " " + texts.TEXT["reply_here"]
    elif state == "review_pending":
        result["message"] = texts.TEXT["followup"]
    else:
        result["message"] = texts.TEXT["queue"]
    return result


def replay(db, key, digest):
    row = db.execute("SELECT * FROM intake_revisions WHERE event_key=?", (key,)).fetchone()
    if not row:
        return None
    if row["event_digest"] != digest:
        raise Conflict("event_content_conflict")
    return response(row["case_id"], row["state"], json.loads(row["issues"]))


def pending_request(db, case):
    row = db.execute("SELECT state FROM cases WHERE id=?", (case,)).fetchone()
    if not row:
        return None
    if row["state"] == "INTAKE_CLARIFY":
        rev = db.execute(
            "SELECT issues FROM intake_revisions WHERE case_id=? ORDER BY revision DESC LIMIT 1",
            (case,),
        ).fetchone()
        return response(case, "clarify", json.loads(rev["issues"]))
    if row["state"] == "QUALITY_CLARIFY":
        result = db.execute(
            "SELECT o.result FROM jobs j JOIN attempts a ON a.job_id=j.id "
            "JOIN outcomes o ON o.attempt_id=a.id WHERE j.case_id=? AND j.stage='VALIDATING' "
            "AND o.status='SUCCEEDED' ORDER BY j.cycle DESC,a.number DESC LIMIT 1",
            (case,),
        ).fetchone()
        validated = json.loads(result["result"]) if result else {}
        gate = validated.get("quality_gate", {})
        return response(
            case, "clarify", gate.get("requested_fields", ["photos"]),
            crop=gate.get("clarification_crop", "UNKNOWN"), view=gate.get("requested_view"),
        )
    return None


def owned_case(db, case, client, *, commercial=False):
    from .commercial import is_bound

    row = db.execute(
        "SELECT c.state FROM cases c JOIN admissions a ON a.case_id=c.id "
        "WHERE c.id=? AND a.identity=?", (case, client)
    ).fetchone()
    if not row or is_bound(db, case) != commercial or row["state"] not in (
        "INTAKE_CLARIFY", "QUALITY_CLARIFY", "QUALITY_INPUT_RECEIVED",
    ):
        raise Conflict("intake_case_unavailable")
    return row["state"]


def merge_payload(prior, payload):
    notes = prior["text"].split("\n\n") if prior["text"] else []
    if payload["text"] and payload["text"] not in notes:
        notes.append(payload["text"])
    text = "\n\n".join(notes)
    if len(text) > 8000:
        raise Conflict("intake_text_limit")
    return {
        "crop": payload["crop"] if payload["crop"] != "UNKNOWN" else prior["crop"],
        "text": text,
        "context": {**prior["context"], **payload["context"]},
        "photos": merge_photos(prior["photos"], payload["photos"]),
    }


def quality_missing(db, case, addition):
    """Keep collecting answers before using the single paid repeat."""
    request = pending_request(db, case)
    if not request:
        return []
    row = db.execute(
        "SELECT payload FROM intake_revisions WHERE case_id=? AND state='accepted' "
        "ORDER BY revision DESC LIMIT 1", (case,),
    ).fetchone()
    if not row:
        return request["fields"] or ["photos"]
    from .store import Store

    baseline = json.loads(row["payload"])
    combined = merge_payload(baseline, addition)
    original = Store._checkpoint(db, case, "NORMALIZING", 0) or {}
    fields = request["fields"] or ["photos"]
    prior = {item["base64"] for item in baseline["photos"]}
    added = {item["base64"] for item in combined["photos"]} - prior
    missing = []
    if "crop" in fields and addition["crop"] == "UNKNOWN":
        missing.append("crop")
    if original.get("visual_first"):
        if "symptoms" in fields and not addition["text"].strip():
            missing.append("symptoms")
        for field in ("growth_stage", "field_distribution"):
            if field == "growth_stage" and len(added) >= 2:
                # The next visual assessment may resolve the phase.
                continue
            if field in fields and addition["context"].get(field, "").strip().casefold() in (
                "", "unknown", "неизвестно", "не знаю", "не указано",
            ):
                missing.append(field)
    if "photos" in fields:
        if len(added) < 2:
            missing.append("photos" if not added else "remaining_photo")
    return list(dict.fromkeys([*missing, *ascertain(combined, visual_first=original.get("visual_first", False))]))


def record(store, db, client, key, digest, payload, target, *, commercial=False, conversational=False):
    from .commercial import is_bound

    access.require_active(db, client)
    old_event = replay(db, key, digest)
    if old_event:
        if is_bound(db, old_event["case_id"]) != commercial:
            raise Conflict("intake_case_unavailable")
        return old_event
    if db.execute("SELECT 1 FROM ingress WHERE event_id=?", (key,)).fetchone():
        raise Conflict("event_content_conflict")
    revision = 1
    case_state = None
    if target:
        case_state = owned_case(db, target, client, commercial=commercial)
        previous = db.execute(
            "SELECT revision,payload FROM intake_revisions WHERE case_id=? ORDER BY revision DESC LIMIT 1",
            (target,),
        ).fetchone()
        if previous:
            prior = json.loads(previous["payload"])
            revision = previous["revision"] + 1
        else:
            prior = json.loads(db.execute("SELECT payload FROM cases WHERE id=?", (target,)).fetchone()[0])
        payload = merge_payload(prior, payload)
        if conversational and prior == payload:
            issues = ascertain(prior, visual_first=True)
            state = "clarify" if case_state == "INTAKE_CLARIFY" else "review_pending"
            return {**response(target, state, issues), "unchanged": True}
        if revision > MAX_REVISIONS:
            raise Conflict("intake_revision_limit")
    else:
        payload = {**payload, "photos": merge_photos((), payload["photos"])}
    issues = ascertain(payload, visual_first=conversational)
    state = "review_pending" if case_state in ("QUALITY_CLARIFY", "QUALITY_INPUT_RECEIVED") else (
        "clarify" if issues else "accepted"
    )
    raw = canonical(payload)
    if len(raw.encode()) > 12_000_000:
        raise Conflict("event_too_large")
    if target:
        case = target
    else:
        grant = access.grant_for(store, db, client)
        case = store._accept(db, key, hashlib.sha256(raw.encode()).hexdigest(), raw)
        db.execute("INSERT INTO admissions VALUES(?,?,?)", (case, grant, client))
        store._audit(db, case, "ACCESS_RESERVED", grant)
    db.execute(
        "INSERT INTO intake_revisions VALUES(?,?,?,?,?,?,?)",
        (case, revision, key, digest, raw, state, canonical(issues)),
    )
    if state == "review_pending":
        db.execute(
            "UPDATE cases SET state='QUALITY_INPUT_RECEIVED',updated=? WHERE id=?",
            (store.now(), case),
        )
    else:
        db.execute(
            "UPDATE jobs SET state=? WHERE case_id=? AND stage='NORMALIZING'",
            ("WAITING_INPUT" if issues else "READY", case),
        )
        db.execute(
            "UPDATE cases SET state=?,updated=? WHERE id=?",
            ("INTAKE_CLARIFY" if issues else "RECEIVED", store.now(), case),
        )
    store._audit(db, case, "INTAKE_" + state.upper(), str(revision))
    if state == "clarify" and not conversational:
        from .clarifications import prepare

        prepare(db, case)
    return response(case, state, issues)
