"""Versioned, case-scoped intake. Never sends messages or reserves inference."""

import base64
import hashlib
import json
import re
from io import BytesIO

from PIL import Image, ImageFilter, ImageStat

from . import access, agronomic_context, max_measurements, texts
from .images import InvalidImage, normalize_images
from .store import Conflict, canonical


FIELDS = {
    **agronomic_context.FIELDS,
    "фаза": "growth_stage",
    "погода": "weather",
    "обработки": "management_history",
    "распределение": "field_distribution",
    "регион": "region",
}
REGION = re.compile(r"[A-Z]{2}-[A-Z0-9]{1,3}")
CROPS = {
    "sunflower": "sunflower", "подсолнечник": "sunflower",
    "corn": "corn", "кукуруза": "corn",
    "winter_wheat": "winter_wheat", "озимая пшеница": "winter_wheat",
}
MAX_REVISIONS = 8
MAX_DIALOGUE_REVISIONS = 32
DIALOGUE_IDLE_SECONDS = 7 * 86400
UNKNOWN_VALUES = frozenset(("", "unknown", "неизвестно", "не знаю", "не указано"))
RESUMABLE_STATES = ("QUALITY_CLARIFY", "QUALITY_INPUT_RECEIVED", "QUALITY_PAUSED", "QUALITY_HOLD")
MEASUREMENT_STATES = ("RECEIVED", "NORMALIZING", "OBSERVING", "REASONING", "VALIDATING", "RETRY_WAIT")
DIAGNOSTIC_WORDS = re.compile(
    r"\b(?:пятн\w*|крап\w*|полос\w*|нал[её]т\w*|пустул\w*|ржав\w*|дыр\w*|"
    r"желт\w*|пожелт\w*|сух\w*|лист\w*|корн\w*|стебл\w*|гни\w*|увяда\w*|"
    r"насеком\w*|вредител\w*|личин\w*|гусениц\w*|кра[йя]\w*|бур\w*|бел\w*|т[её]мн\w*|"
    r"жилк\w*|бугорк\w*|выпукл\w*|порош\w*|споронош\w*|вздути\w*|"
    r"дожд\w*|очаг\w*|полив\w*|обработ\w*|признак\w*|симптом\w*)\b", re.I,
)
PEST_DETAILS = {
    "pest_size": re.compile(r"\b(?:\d+(?:[.,]\d+)?\s*(?:мм|см|миллиметр\w*|сантиметр\w*)|"
                            r"(?:около|примерно|с пол)\s+(?:миллиметр\w*|сантиметр\w*))\b", re.I),
    "pest_feeding": re.compile(r"\b(?:пита[ею]тс\w*|едят|грыз[её]т\w*|объеда\w*|выеда\w*|"
                               r"обгрыза\w*|след\w*\s+питани\w*|свеж\w*\s+погрыз\w*)\b", re.I),
}
PEST_SUBJECT = re.compile(r"\b(?:насеком\w*|личин\w*|гусениц\w*|жук\w*|тл[яеию])\b", re.I)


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
    measurements = {}
    for index, line in enumerate(lines):
        key, sep, value = line.partition(":")
        key, value = key.strip().casefold(), value.strip()
        if sep and (key in max_measurements.LABELS or key == "учет уборки"):
            label = max_measurements.ECONOMICS if key == "учет уборки" else key
            kind, row, item = max_measurements.parse_line(label, value)
            measurements = max_measurements.merge(measurements, {kind: {row: item}})
        elif sep and key in {*FIELDS, "культура", "симптомы"}:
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
                            "photos": [], "context": context,
                            **({"measurements": measurements} if measurements else {})}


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


def response(case, state, issues, *, crop="UNKNOWN", view=None, differential=None, reproductive=None,
             pest_group=None, pest_organ=None, pest_traces=False):
    result = {"case_id": case, "status": state}
    if state == "clarify":
        result["fields"] = list(issues)
        result["request"] = texts.question(issues, quality=True, crop=crop, view=view, differential=differential,
                                           reproductive=reproductive, pest_group=pest_group, pest_organ=pest_organ,
                                           pest_traces=pest_traces)
        result["reply_command"] = "/supplement " + case
        result["message"] = texts.clarification_message(result["request"], reproductive=reproductive,
                                                        pest_group=pest_group, pest_organ=pest_organ)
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
    if row["state"] in ("INTAKE_CLARIFY", "INTAKE_PAUSED"):
        rev = db.execute(
            "SELECT issues FROM intake_revisions WHERE case_id=? ORDER BY revision DESC LIMIT 1",
            (case,),
        ).fetchone()
        return response(case, "clarify", json.loads(rev["issues"]))
    if row["state"] in ("QUALITY_CLARIFY", "QUALITY_PAUSED", "QUALITY_HOLD"):
        result = db.execute(
            "SELECT j.cycle,o.result FROM jobs j JOIN attempts a ON a.job_id=j.id "
            "JOIN outcomes o ON o.attempt_id=a.id WHERE j.case_id=? AND j.stage='VALIDATING' "
            "AND o.status='SUCCEEDED' ORDER BY j.cycle DESC,a.number DESC LIMIT 1",
            (case,),
        ).fetchone()
        validated = json.loads(result["result"]) if result else {}
        gate = validated.get("quality_gate", {})
        from .knowledge_cards import resolve

        chosen = resolve(validated.get("differential_question")) if row["state"] != "QUALITY_HOLD" else None
        differential = (
            {key: chosen.get(key) for key in ("field", "text", "without_photo")} if chosen else None
        )
        fields = gate.get("requested_fields", ["photos"])
        options = {"crop": gate.get("clarification_crop", "UNKNOWN"), "view": gate.get("requested_view"),
                   "differential": differential}
        if (result and row["state"] != "QUALITY_HOLD" and gate.get("status") == "CLARIFY"
                and gate.get("reason") == "insufficient_evidence"):
            fields, options = _photo_questions(db, case, result["cycle"], validated, fields, options)
        return response(case, "clarify", fields, **options) | options
    return None


def _photo_questions(db, case, cycle, validated, fields, options):
    from .phenology import TRACE_PATTERNS, reproductive_context
    from .store import Store

    visual = validated.get("photo_assessment")
    if not visual or "crop" in fields or visual["crop"] != options["crop"] or visual["crop"] == "UNKNOWN":
        return fields, options
    observed = validated["observations"]
    reproductive = reproductive_context(visual, observed)
    if reproductive == "flowering":
        # A two-photo flowering cue changes the interview, never the accepted BBCH or verdict.
        fields = [field for field in fields if field != "growth_stage"]
    options = {**options, "reproductive": reproductive}
    if visual["findings"] and options["view"] == "whole_plant":
        options["view"] = "whole_plant_context"
    insects = [f for f in visual["findings"] if f["pattern"] == "insect" and f["confidence"] == "high"]
    if not insects:
        return fields, options
    normalized = Store._checkpoint(db, case, "NORMALIZING", cycle)
    if normalized is None:
        return fields, options
    groups = {item["pest"] for item in insects}
    group = groups.pop() if len(groups) == 1 else "unidentified"
    insect_refs = {photo for item in insects for photo in item["photos"]}
    measured = any(PEST_DETAILS["pest_size"].search(item["text"]) and PEST_SUBJECT.search(item["text"])
                   for item in observed["observations"] if set(item["source_refs"]) <= insect_refs)
    questions = [key for key, pattern in PEST_DETAILS.items() if not pattern.search(normalized["client_text"])
                 and not (key == "pest_size" and measured)]
    remaining = [field for field in fields if field != "symptoms"]
    if questions:
        remaining = questions + [field for field in remaining if field != "photos"]
    # Keep unrelated evidence requests if no insect-specific question is still open.
    organs = {item["organ"] for item in insects}
    traces = any(f["organ"] in organs and f["pattern"] in TRACE_PATTERNS for f in visual["findings"])
    return remaining, {**options, "pest_group": group, "pest_organ": organs.pop() if len(organs) == 1 else None,
                       "pest_traces": traces,
                       "differential": None if questions else options["differential"]}


def owned_case(db, case, client, *, commercial=False, measurements_only=False):
    from .commercial import is_bound

    row = db.execute(
        "SELECT c.state FROM cases c JOIN admissions a ON a.case_id=c.id "
        "WHERE c.id=? AND a.identity=?", (case, client)
    ).fetchone()
    states = ("INTAKE_CLARIFY", "INTAKE_PAUSED", *RESUMABLE_STATES) if commercial else (
        "INTAKE_CLARIFY", "QUALITY_CLARIFY", "QUALITY_INPUT_RECEIVED",
    )
    if commercial and measurements_only:
        states = (*states, *MEASUREMENT_STATES)
    if not row or is_bound(db, case) != commercial:
        raise Conflict("intake_case_unavailable")
    if row["state"] not in states:
        from .safe_report import resumable

        if not (commercial and row["state"] == "DELIVERY_ACCEPTED" and resumable(db, case)):
            raise Conflict("intake_case_unavailable")
    return row["state"]


def measurement_only(payload):
    return bool(payload.get("measurements")) and not (
        payload["photos"] or payload["text"] or payload["context"] or payload.get("finalize")
        or payload.get("voice_notes") or payload["crop"] != "UNKNOWN"
    )


def merge_payload(prior, payload):
    notes = prior["text"].split("\n\n") if prior["text"] else []
    if payload["text"] and payload["text"] not in notes:
        notes.append(payload["text"])
    text = "\n\n".join(notes)
    if len(text) > 8000:
        raise Conflict("intake_text_limit")
    merged = {
        "crop": payload["crop"] if payload["crop"] != "UNKNOWN" else prior["crop"],
        "text": text,
        "context": {**prior["context"], **payload["context"]},
        "photos": merge_photos(prior["photos"], payload["photos"]),
    }
    unavailable = set(prior.get("unavailable", ())) | set(payload.get("unavailable", ()))
    if payload["crop"] != "UNKNOWN":
        unavailable.discard("crop")
    unavailable.difference_update(payload["context"])
    if {item["base64"] for item in merged["photos"]} - {item["base64"] for item in prior["photos"]}:
        unavailable.discard("photos")
    if unavailable:
        merged["unavailable"] = sorted(unavailable)
    notes_by_event = {note["id"]: note for note in (*prior.get("voice_notes", ()), *payload.get("voice_notes", ()))}
    if notes_by_event:
        if len(notes_by_event) > MAX_DIALOGUE_REVISIONS:
            raise Conflict("intake_revision_limit")
        merged["voice_notes"] = list(notes_by_event.values())
    try:
        measurements = max_measurements.merge(prior.get("measurements", {}), payload.get("measurements", {}))
    except ValueError as exc:
        raise Conflict(str(exc)) from exc
    if measurements:
        merged["measurements"] = measurements
    if alternate := payload.get("alternate", prior.get("alternate")):
        merged["alternate"] = alternate
    if payload.get("finalize"):
        merged["finalize"] = True
    return merged


def _photo_digest(item):
    try:
        return normalize_images([{**item, "id": "photo-1"}])[0]["sha256"]
    except InvalidImage:
        return None


def archived_photos(db, case):
    """Recover every frame from case-scoped immutable revisions in arrival order."""
    rows = db.execute(
        "SELECT payload FROM (SELECT 0 AS revision, payload FROM cases WHERE id=? "
        "UNION ALL SELECT revision,payload FROM intake_revisions WHERE case_id=?) ORDER BY revision",
        (case, case),
    )
    # Each revision includes a window, so keep the first byte-identical copy.
    frames = {}
    for row in rows:
        for photo in json.loads(row[0]).get("photos", ()):
            frames.setdefault(photo["base64"], photo)
    return tuple(frames.values())


def merge_case_payload(db, case, payload, *, prior=None):
    if prior is None:
        prior = latest_input(db, case)
    if not payload.get("photos"):
        return merge_payload(prior, payload)
    archive = archived_photos(db, case)
    current_frames = {photo["base64"] for photo in prior["photos"]}
    old_frames = {photo["base64"]: photo for photo in archive if photo["base64"] not in current_frames}
    incoming = [photo for photo in payload["photos"] if photo["base64"] not in old_frames]
    if old_frames and incoming:
        known = {digest for item in old_frames.values() if (digest := _photo_digest(item))}
        incoming = [item for item in incoming if _photo_digest(item) not in known]
    return merge_payload(prior, {**payload, "photos": incoming})


def latest_input(db, case):
    row = db.execute(
        "SELECT coalesce((SELECT payload FROM intake_revisions WHERE case_id=c.id "
        "ORDER BY revision DESC LIMIT 1),c.payload) FROM cases c WHERE c.id=?", (case,),
    ).fetchone()
    return json.loads(row[0]) if row else None


def analysis_input(db, case):
    row = db.execute(
        "SELECT coalesce((SELECT r.payload FROM analysis_retries a JOIN intake_revisions r "
        "ON r.case_id=a.case_id AND r.revision=a.revision WHERE a.case_id=c.id "
        "ORDER BY a.cycle DESC LIMIT 1),(SELECT payload FROM intake_revisions WHERE case_id=c.id "
        "AND state='accepted' ORDER BY revision DESC LIMIT 1),c.payload) FROM cases c WHERE c.id=?", (case,),
    ).fetchone()
    return json.loads(row[0]) if row else None


def new_evidence(baseline, combined):
    """Dialogue metadata, repeated notes and repeated images never fund another round."""
    if not baseline:
        return False
    def phrases(text):
        return {" ".join(piece.casefold().split()).strip(" .!?;,") for piece in text.splitlines()
                if piece.strip()}
    added = phrases(combined["text"]) - phrases(baseline["text"])
    if any(DIAGNOSTIC_WORDS.search(piece) for piece in added):
        return True
    if any(pattern.search(piece) for piece in added for pattern in PEST_DETAILS.values()):
        return True
    if combined["crop"] != baseline["crop"] and combined["crop"] != "UNKNOWN":
        return True
    if any(value.strip().casefold() not in UNKNOWN_VALUES
           and value.strip().casefold() != baseline["context"].get(key, "").strip().casefold()
           for key, value in combined["context"].items()):
        return True
    return bool({item["base64"] for item in combined["photos"]} - {item["base64"] for item in baseline["photos"]})


def pause(store, db, case, reason):
    db.execute(
        "UPDATE cases SET state=CASE WHEN state IN ('INTAKE_CLARIFY','INTAKE_PAUSED') "
        "THEN 'INTAKE_PAUSED' ELSE 'QUALITY_PAUSED' END,updated=? WHERE id=?", (store.now(), case),
    )
    store._audit(db, case, "DIAGNOSTIC_PAUSED", reason)


def finalize(store, db, client, key, digest, payload, case):
    """Close intake at the client's request, preserving any new evidence for analysis."""
    state = owned_case(db, case, client, commercial=True)
    if state not in ("QUALITY_CLARIFY", "QUALITY_PAUSED", "QUALITY_HOLD"):
        raise Conflict("case_finalization_unavailable")
    if replay(db, key, digest):
        return state
    payload = {**payload, "finalize": True}
    current = latest_input(db, case)
    updated = merge_case_payload(db, case, payload, prior=current)
    progress = new_evidence(analysis_input(db, case), updated)
    record(store, db, client, key, digest, payload, case, commercial=True,
           conversational=True, collecting=not progress)
    if not progress and state != "QUALITY_HOLD":
        pause(store, db, case, "materials_exhausted")
    db.execute("UPDATE clarification_outbox SET state='SKIPPED' WHERE case_id=? "
               "AND phase='QUALITY_CLARIFY' AND state='READY'", (case,))
    store._audit(db, case, "CLIENT_REQUESTED_FINALIZATION", key)
    return db.execute("SELECT state FROM cases WHERE id=?", (case,)).fetchone()[0]


def alternate_target(request):
    specific = (request.get("differential") or {}).get("without_photo")
    if specific:
        return "question:" + hashlib.sha256(specific.encode()).hexdigest()
    return request.get("view") or "closeup"


def quality_missing(db, case, addition=None):
    """Collect only still-missing evidence relative to the most recent analysis."""
    request = pending_request(db, case)
    if not request:
        return []
    if addition is None:
        addition = {"crop": "UNKNOWN", "photos": [], "text": "", "context": {}}
    baseline = analysis_input(db, case)
    combined = merge_case_payload(db, case, addition)
    from .store import Store

    original = Store._checkpoint(db, case, "NORMALIZING", None) or {}
    fields = request["fields"]
    prior = {item["base64"] for item in baseline["photos"]}
    added = {item["base64"] for item in combined["photos"]} - prior
    unavailable = set(combined.get("unavailable", ()))
    missing = []
    if "crop" in fields and combined["crop"] == "UNKNOWN" and "crop" not in unavailable:
        missing.append("crop")
    if original.get("visual_first"):
        if "symptoms" in fields and not combined["text"].strip() and "symptoms" not in unavailable:
            missing.append("symptoms")
        for field, pattern in PEST_DETAILS.items():
            if field in fields and field not in unavailable and not added and not pattern.search(combined["text"]):
                missing.append(field)
        for field in ("growth_stage", "field_distribution"):
            if field == "growth_stage" and len(added) >= 2:
                continue
            if (field in fields and field not in unavailable
                    and combined["context"].get(field, "").strip().casefold() in UNKNOWN_VALUES):
                missing.append(field)
    new_views = 1 if request.get("view") == "whole_plant_context" else 2
    if "photos" in fields and len(added) < new_views:
        if "photos" not in unavailable:
            missing.append("photos" if not added else "remaining_photo")
        elif (not unavailable.intersection({"visual_description", alternate_target(request)})
              and combined.get("alternate") != alternate_target(request)
              and not addition.get("continue_without")):
            missing.append("visual_description")
    return list(dict.fromkeys([*missing, *ascertain(combined, visual_first=original.get("visual_first", False))]))



def record(store, db, client, key, digest, payload, target, *, commercial=False, conversational=False,
           collecting=False):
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
        case_state = owned_case(db, target, client, commercial=commercial,
                                measurements_only=collecting and measurement_only(payload))
        previous = db.execute(
            "SELECT revision,payload FROM intake_revisions WHERE case_id=? ORDER BY revision DESC LIMIT 1",
            (target,),
        ).fetchone()
        if previous:
            prior = json.loads(previous["payload"])
            revision = previous["revision"] + 1
        else:
            prior = json.loads(db.execute("SELECT payload FROM cases WHERE id=?", (target,)).fetchone()[0])
        payload = merge_case_payload(db, target, payload, prior=prior)
        if conversational and prior == payload:
            issues = ascertain(prior, visual_first=True)
            state = "clarify" if case_state == "INTAKE_CLARIFY" else "review_pending"
            return {**response(target, state, issues), "unchanged": True}
        limit = MAX_DIALOGUE_REVISIONS if conversational else MAX_REVISIONS
        if revision > limit:
            raise Conflict("intake_revision_limit")
    else:
        payload = {**payload, "photos": merge_photos((), payload["photos"])}
        payload.pop("continue_without", None)
    issues = ascertain(payload, visual_first=conversational)
    state = ("collecting" if collecting else "review_pending") if (collecting and target) or case_state in (
        *RESUMABLE_STATES, "DELIVERY_ACCEPTED",
    ) else (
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
    if state == "collecting":
        db.execute("UPDATE cases SET updated=? WHERE id=?", (store.now(), case))
    elif state == "review_pending":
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

        prepare(store, db, case)
    return response(case, state, issues)
