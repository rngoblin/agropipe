"""Case selection and deterministic MAX dialogue for authorized CRM clients."""

import json
import re
from datetime import datetime, timezone

from . import budget, intake, texts
from .store import Conflict, canonical

EDITABLE = ("INTAKE_CLARIFY", "QUALITY_CLARIFY", "QUALITY_INPUT_RECEIVED")
PROCESSING = ("RECEIVED", "NORMALIZING", "OBSERVING", "REASONING", "VALIDATING", "RENDERING",
              "RETRY_WAIT", "AWAITING_APPROVAL", "DELIVERING")
ACTIVE = EDITABLE + PROCESSING
PAGE = 8
CONTROLS = {
    "/start": "welcome", "начать": "welcome", "привет": "welcome", "здравствуйте": "welcome",
    "/help": "help", "помощь": "help", "как отправить": "help",
    "тариф": "terms", "тарифы": "terms", "лимит": "terms",
    "мои обращения": "cases", "выбрать обращение": "cases", "статус": "status",
    "готово": "status", "отправил": "status", "отправила": "status",
    "новое обращение": "start_new", "дальше": "next", "назад": "previous",
    "спасибо": "thanks", "благодарю": "thanks", "ок": "thanks", "понятно": "thanks",
}
CROP_FORMS = {
    "sunflower": r"подсолнечник(?:е|а|ом|у)?",
    "corn": r"кукуруз(?:а|е|ы|у|ой)",
    "winter_wheat": r"озим(?:ая|ой|ую)\s+пшениц(?:а|е|ы|у|ей)",
}
PHASE = re.compile(r"\b(?:всход\w*|перв\w*\s+лист\w*|кущени\w*|бутонизац\w*|цветени\w*|"
                   r"цвет[её]т|колошени\w*|колос\w*|корзинк\w*|мет[её]лк\w*|созревани\w*|"
                   r"\d{1,2}(?:\s*[-‐‑–—]\s*\d{1,2})?\s+лист\w*)\b", re.I)
SPREAD = re.compile(r"\b(?:очаг\w*|единичн\w*|по\s+всему\s+(?:полю|участку|посеву)|(?:по|на)\s+кра(?:ю|ям)|"
                    r"в\s+низин\w*|равномерно|нескольк\w*\s+растени\w*)\b", re.I)
UNKNOWN = {"", "неизвестно", "не знаю", "unknown", "не указано"}


def migrate(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS max_dialogues("
        "bot TEXT NOT NULL, recipient TEXT NOT NULL, company TEXT NOT NULL, employee TEXT NOT NULL,"
        "selected TEXT, pending TEXT, choices TEXT NOT NULL, page INTEGER NOT NULL,"
        "start_new INTEGER NOT NULL, asked TEXT, PRIMARY KEY(bot,recipient))"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS max_dialogue_replies("
        "event_key TEXT PRIMARY KEY REFERENCES max_events(event_key), recipient TEXT NOT NULL,"
        "company TEXT, employee TEXT, case_id TEXT REFERENCES cases(id), kind TEXT NOT NULL,"
        "message TEXT NOT NULL, state TEXT NOT NULL, mid TEXT)"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS max_dialogue_replies_case "
        "ON max_dialogue_replies(case_id,kind,state)"
    )


def control(text):
    value = text.strip().casefold().rstrip(".!?")
    if value in CONTROLS:
        return CONTROLS[value]
    choice = re.fullmatch(r"(?:выбрать\s+)?([1-9]\d?)", value)
    if choice:
        return int(choice[1])
    return "unsupported" if value.startswith("/") and value.split()[0] not in ("/case", "/supplement") else None


def freeform(payload, raw, expected=()):
    """Keep verbatim intake facts. Ambiguous mentions never set the crop."""
    pieces = re.split(r"\n|[,;.!?]\s+|\s+(?:фаза|стадия)\s*[-—]\s*", payload["text"])
    raw = raw + "\n" + payload["text"]
    observed = [code for code, pattern in CROP_FORMS.items() if re.search(rf"\b{pattern}\b", raw, re.I)]
    uncertain = re.search(r"\b(?:не|или|возможно|похоже)\s+(?:на\s+)?(?:кукуруз|подсолнеч|озим)", raw, re.I)
    if "crop" in expected and re.fullmatch(r"озимая[.!]?", payload["text"].strip(), re.I):
        payload["crop"] = "winter_wheat"
        pieces = []
    elif "культура:" not in raw.casefold() and len(observed) == 1 and not uncertain:
        payload["crop"] = observed[0]
    description = []
    for piece in map(str.strip, pieces):
        if not piece or piece.casefold() in UNKNOWN:
            continue
        if any(re.fullmatch(r"(?:это\s+)?" + p, piece, re.I) for p in CROP_FORMS.values()):
            continue
        phase = PHASE.search(piece)
        spread = SPREAD.search(piece)
        explicit_phase = "growth_stage" in expected or not phase or not re.match(
            r"(?i)(?:колос|корзинк|мет[её]лк)", phase.group()
        )
        if phase and len(piece) <= 120 and explicit_phase and (
            re.fullmatch(r"(?:сейчас\s+|фаза\s+|стадия\s+|растение\s+){0,2}"
                         + PHASE.pattern.removeprefix(r"\b").removesuffix(r"\b"), piece, re.I)
            or "growth_stage" in expected
        ):
            payload["context"].setdefault("growth_stage", piece)
        elif spread and len(piece) <= 160:
            payload["context"].setdefault("field_distribution", spread.group())
            if not SPREAD.fullmatch(piece):
                description.append(piece)
        else:
            description.append(piece)
    payload["text"] = "\n".join(description)
    return payload


def _session(db, bot, client, entitlement):
    scope = (bot, client, entitlement.company, entitlement.employee)
    db.execute(
        "INSERT INTO max_dialogues VALUES(?,?,?,?,NULL,NULL,'[]',0,0,NULL) "
        "ON CONFLICT(bot,recipient) DO UPDATE SET company=excluded.company,employee=excluded.employee,"
        "selected=NULL,pending=NULL,choices='[]',page=0,start_new=0,asked=NULL "
        "WHERE company!=excluded.company OR employee!=excluded.employee", scope,
    )
    return dict(db.execute("SELECT * FROM max_dialogues WHERE bot=? AND recipient=?", scope[:2]).fetchone())


def _save(db, session):
    db.execute(
        "UPDATE max_dialogues SET selected=:selected,pending=:pending,choices=:choices,page=:page,"
        "start_new=:start_new,asked=:asked WHERE bot=:bot AND recipient=:recipient", session,
    )


def _cases(db, session):
    params = {name: session[name] for name in ("bot", "recipient", "company", "employee")}
    return db.execute(
        "SELECT c.id,c.state,c.created,json_extract(coalesce("
        "(SELECT r.payload FROM intake_revisions r WHERE r.case_id=c.id ORDER BY r.revision DESC LIMIT 1),"
        "c.payload),'$.crop') AS crop FROM cases c JOIN commercial_cases b ON b.case_id=c.id "
        "JOIN admissions a ON a.case_id=c.id WHERE b.bot=:bot AND b.company=:company "
        "AND b.employee=:employee AND a.identity=:recipient ORDER BY c.created DESC,c.rowid DESC", params,
    ).fetchall()


def _label(row):
    date = datetime.fromtimestamp(row["created"], timezone.utc).strftime("%d.%m, %H:%M:%S UTC")
    state = row["state"]
    if state in EDITABLE:
        label = "awaiting_materials"
    elif state in ("AWAITING_APPROVAL", "DELIVERING"):
        label = "waiting_result"
    elif state in PROCESSING:
        label = "in_progress"
    elif state in ("DELIVERY_ACCEPTED", "DELIVERED"):
        label = "complete"
    else:
        label = "closed"
    return texts.text("case_label", crop=texts.CROPS.get(row["crop"], texts.CROPS["UNKNOWN"]),
                      date=date, status=texts.TEXT[label])


def _menu(session, rows, page=0):
    page = max(0, min(page, (len(rows) - 1) // PAGE))
    selected = rows[page * PAGE:(page + 1) * PAGE]
    session.update(choices=canonical([r["id"] for r in selected]), page=page, start_new=0)
    choices = "\n".join(f"{n}. {_label(row)}" for n, row in enumerate(selected, 1))
    more = "\n" + texts.TEXT["menu_more"] if len(rows) > PAGE else ""
    return texts.TEXT["choose"] + "\n" + choices + more


def _result(message, *, case=None, kind="dialogue"):
    return {"case_id": case, "status": kind, "message": message}


def enqueue(db, event_key, client, entitlement, result):
    if result["status"] == "intake_feedback" and result["case_id"]:
        db.execute(
            "UPDATE max_dialogue_replies SET state='SKIPPED' WHERE case_id=? AND kind='intake_feedback' "
            "AND state='READY'", (result["case_id"],),
        )
    db.execute(
        "INSERT OR IGNORE INTO max_dialogue_replies VALUES(?,?,?,?,?,?,?,'READY',NULL)",
        (event_key, client, entitlement.company if entitlement else None,
         entitlement.employee if entitlement else None, result["case_id"], result["status"], result["message"]),
    )


def saved_reply(db, key):
    row = db.execute("SELECT case_id,kind,message FROM max_dialogue_replies WHERE event_key=?", (key,)).fetchone()
    return _result(row["message"], case=row["case_id"], kind=row["kind"]) if row else None


def _feedback(db, session, result):
    if result["status"] == "clarify":
        case = result["case_id"]
        field = result["fields"][0]
        asked = f"{case}:{field}"
        prior = session["asked"]
        session["asked"] = asked
        undelivered = db.execute(
            "SELECT 1 FROM max_dialogue_replies WHERE case_id=? AND kind='intake_feedback' AND state='READY'",
            (result["case_id"],),
        ).fetchone()
        if prior == asked and not undelivered:
            return texts.TEXT["unchanged"] if result.get("unchanged") else texts.TEXT["ack"]
        return texts.TEXT["ack"] + " " + texts.question(result["fields"][:1]) + " " + texts.TEXT["reply_here"]
    session["asked"] = None
    if result.get("unchanged"):
        return texts.TEXT["unchanged"]
    if result["status"] == "review_pending":
        return texts.TEXT["followup"]
    held = db.execute("SELECT inference_hold FROM controls").fetchone()[0]
    return texts.TEXT["paused_processing" if held else "queue"]


def handle(store, db, *, bot, client, entitlement, key, digest, raw, payload, target=None,
           command=None, mixed_media=False):
    session = _session(db, bot, client, entitlement)
    result = _handle(store, db, session, entitlement, key, digest, raw, payload, target, command)
    if mixed_media and result["status"] == "intake_feedback":
        result["message"] += " " + texts.TEXT["mixed_media"]
    _save(db, session)
    enqueue(db, key, client, entitlement, result)
    return result


def _handle(store, db, session, entitlement, key, digest, raw, payload, target, command):
    from . import commercial

    bot, client = session["bot"], session["recipient"]
    rows = _cases(db, session)
    active = {r["id"]: r for r in rows if r["state"] in ACTIVE}
    pending = json.loads(session["pending"]) if session["pending"] else None
    if pending and pending["case"] is not None and pending["case"] not in active:
        session["pending"] = None
        pending = None
    explicit = raw.lstrip().split(maxsplit=1)[:1]
    fresh = command == "start_new" or explicit == ["/case"]
    if command in ("welcome", "help", "thanks", "unsupported"):
        return _result(texts.TEXT[command])
    if command == "terms":
        return _result(texts.text("terms", remaining=entitlement.remaining))
    if command in ("cases", "status", "next", "previous"):
        if command == "status" and len(active) <= 1:
            status = next(iter(active.values()), rows[0] if rows else None)
            if not status:
                return _result(texts.TEXT["no_case"])
            if status["state"] in PROCESSING and status["state"] not in ("AWAITING_APPROVAL", "DELIVERING"):
                held = db.execute("SELECT inference_hold FROM controls").fetchone()[0]
                message = texts.TEXT["paused_processing" if held else "working"]
            else:
                message = _label(status)
            return _result(message, case=status["id"])
        if not active:
            return _result(texts.TEXT["no_case"])
        offset = {"next": 1, "previous": -1}.get(command, 0)
        return _result(_menu(session, list(active.values()), session["page"] + offset))
    if isinstance(command, int):
        ids = json.loads(session["choices"])
        if ids and command > len(ids):
            return _result(texts.TEXT["choose_only"])
        if command > len(ids) or ids[command - 1] not in active:
            return _result(_menu(session, list(active.values())) if active else texts.TEXT["no_case"])
        target = ids[command - 1]
        session.update(selected=target, choices="[]", asked=None)
        if not pending or pending["case"] not in (None, target):
            return _result(texts.TEXT["selected"], case=target)
        payload = pending["payload"]
    elif fresh:
        target = None
        session.update(selected=None, choices="[]", start_new=1, asked=None)
        if command == "start_new" and pending and pending["case"] is None:
            payload = pending["payload"]
        elif command == "start_new" and not (payload and payload["photos"]):
            return _result(texts.TEXT["start_new"])
    elif target is None and not session["start_new"]:
        if session["selected"] in active:
            target = session["selected"]
        elif len(active) == 1 and not json.loads(session["choices"]):
            target = next(iter(active))
    if payload is None or not (explicit == ["/case"] or payload["text"] or payload["photos"]
                               or payload["context"] or payload["crop"] != "UNKNOWN"):
        return _result(texts.TEXT["unsupported"])
    if target:
        try:
            commercial.require_binding(db, target, entitlement, bot, client)
        except Conflict:
            return _result(texts.TEXT["case_unavailable"])
        if target not in active:
            return _result(texts.TEXT["case_unavailable"])
    expected = session["asked"].split(":", 1)[1:] if (
        target and (session["asked"] or "").startswith(target + ":")
    ) else []
    if target and active[target]["state"] == "QUALITY_CLARIFY":
        pending_prompt = intake.pending_request(db, target)
        if pending_prompt:
            expected = pending_prompt["fields"]
            if pending_prompt["request"] == texts.WHEAT_TYPE_QUESTION:
                answer = raw.strip().casefold().rstrip(".!")
                if answer in ("да", "да, озимая"):
                    payload.update(crop="winter_wheat", text="")
                elif answer in ("нет", "яровая", "нет, яровая"):
                    return _result(texts.WHEAT_TYPE_NEGATIVE, case=target)
    if explicit not in (["/case"], ["/supplement"]) and not isinstance(command, int):
        payload = freeform(payload, raw, expected)
    if target and payload["crop"] not in ("UNKNOWN", active[target]["crop"]) and active[target]["crop"] not in (None, "UNKNOWN") and explicit != ["/supplement"]:
        return _result(texts.TEXT["crop_changed"], case=target)
    busy = target is not None and active[target]["state"] not in EDITABLE
    choosing = target is None and active and not session["start_new"]
    if pending and (busy or choosing) and pending["case"] != target and not isinstance(command, int):
        return _result(texts.TEXT["pending_choice" if pending["case"] is None else "pending_saved"])
    if pending and pending["case"] == target and not isinstance(command, int):
        if pending["payload"]["crop"] not in ("UNKNOWN", payload["crop"]) and payload["crop"] != "UNKNOWN":
            return _result(texts.TEXT["crop_changed"], case=target)
        try:
            payload = intake.merge_payload(pending["payload"], payload)
        except Conflict:
            return _result(texts.TEXT["case_limit"], case=target)
        if pending.get("awaiting") and payload == pending["payload"]:
            return _result(texts.TEXT["unchanged"], case=target)
    if busy or choosing:
        session["pending"] = canonical({"case": target, "payload": payload, "key": key, "digest": digest})
        return _result(texts.TEXT["buffered"], case=target) if busy else _result(_menu(session, list(active.values())))
    if target and active[target]["state"] == "QUALITY_CLARIFY":
        try:
            missing = intake.quality_missing(db, target, payload)
        except Conflict:
            return _result(texts.TEXT["case_limit"], case=target)
        if missing:
            session["pending"] = canonical({"case": target, "payload": payload, "key": key,
                                            "digest": digest, "awaiting": True})
            field = f"{target}:{missing[0]}"
            reply = texts.TEXT["partial_followup"]
            if session["asked"] != field:
                # Announce a newly missing part, such as the second photo.
                if missing[0] not in (pending_prompt or {}).get("fields", ()) and missing[0] != "photos":
                    reply += " " + texts.question(missing[:1])
                session["asked"] = field
            return _result(reply, case=target, kind="intake_feedback")
    if not target:
        if not entitlement.remaining:
            return _result(texts.TEXT["quota"])
        if _closed(db):
            from .closed_e2e import limit_new_case

            try:
                limit_new_case(store, db, client)
            except budget.FinancialHold as exc:
                if str(exc) != "closed_e2e_case_limit":
                    raise
                return _result(texts.TEXT["one_case"])
    try:
        result = intake.record(store, db, client, key, digest, payload, target, commercial=True, conversational=True)
    except Conflict as exc:
        if str(exc) not in ("intake_revision_limit", "intake_text_limit", "event_too_large"):
            raise
        return _result(texts.TEXT["case_limit"], case=target)
    case = result["case_id"]
    commercial.bind(db, case, entitlement, bot, client)
    if pending and (pending["case"] == case or pending["case"] is None
                    and (isinstance(command, int) or command == "start_new")):
        session["pending"] = None
    session.update(selected=case if isinstance(command, int) or session["selected"] == case else None,
                   start_new=0, choices="[]")
    return _result(_feedback(db, session, result), case=case, kind="intake_feedback")


def _closed(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE name='closed_e2e_authority' AND type='table'").fetchone()


def has_waiting(store, case, binding):
    with store.db() as db:
        return db.execute(
            "SELECT 1 FROM max_dialogues d JOIN cases c ON c.id=? "
            "WHERE d.bot=? AND d.recipient=? AND json_extract(d.pending,'$.case')=c.id "
            "AND c.state='QUALITY_CLARIFY' AND json_extract(d.pending,'$.awaiting') IS NULL",
            (case, binding["bot"], binding["identity"]),
        ).fetchone() is not None


def apply_waiting(store, db, case, binding, entitlement):
    """Apply data already tied to this case only if diagnostics now requests input."""
    row = db.execute(
        "SELECT d.* FROM max_dialogues d JOIN cases c ON c.id=? AND c.state='QUALITY_CLARIFY' "
        "WHERE d.bot=? AND d.recipient=? AND d.company=? AND d.employee=?",
        (case, binding["bot"], binding["identity"], entitlement.company, entitlement.employee),
    ).fetchone()
    if not row or not row["pending"]:
        return False
    session = dict(row)
    pending = json.loads(session["pending"])
    if pending["case"] != case:
        return False
    try:
        missing = intake.quality_missing(db, case, pending["payload"])
    except Conflict:
        missing = ["photos"]
    if missing:
        pending["awaiting"] = True
        session["pending"] = canonical(pending)
        _save(db, session)
        return False
    result = intake.record(store, db, binding["identity"], pending["key"], pending["digest"],
                           pending["payload"], case, commercial=True, conversational=True)
    session.update(pending=None, asked=None)
    _save(db, session)
    return not result.get("unchanged", False)
