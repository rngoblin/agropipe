"""Case selection and deterministic MAX dialogue for authorized CRM clients."""

import json
import re
from datetime import datetime, timedelta, timezone

from . import budget, case_status, intake, navigation, phenology, technical_recovery, texts
from .store import Conflict, Store, canonical

EDITABLE = ("INTAKE_CLARIFY", "INTAKE_PAUSED", *intake.RESUMABLE_STATES)
PROCESSING = ("RECEIVED", "NORMALIZING", "OBSERVING", "REASONING", "VALIDATING", "RENDERING",
              "RETRY_WAIT", "AWAITING_APPROVAL", "DELIVERING")
ACTIVE = EDITABLE + PROCESSING
PAGE = 8
MOSCOW = timezone(timedelta(hours=3), "МСК")
CONTROLS = {
    "/start": "welcome", "начать": "welcome", "привет": "welcome", "здравствуйте": "welcome",
    "/help": "help", "помощь": "help", "как отправить": "help", "как пользоваться": "help",
    "тариф": "terms", "мой доступ": "my_access", "лимит": "terms", "тарифы": "tariffs",
    "главное меню": "menu", "меню": "menu", "связаться с поддержкой": "support",
    "отменить обращение": "cancel", "начать диагностику": "start_new",
    "мои обращения": "cases", "выбрать обращение": "cases", "статус": "status",
    "готово": "status", "отправил": "status", "отправила": "status",
    "новое обращение": "start_new", "дополнить обращение": "amend", "дальше": "next", "назад": "previous",
    "повторить проверку": "retry_technical",
    "какие замеры нужны": "measurement_help",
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
SUNFLOWER_FLOWERS = re.compile(r"\b(?:трубчат\w*\s+цветк\w*|цветк\w*\s+(?:диска|корзинки))\s+"
                               r"(?:раскры\w*|откры\w*|закры\w*|цветут)\b", re.I)
SPREAD = re.compile(r"\b(?:очаг\w*|единичн\w*|по\s+всему\s+(?:полю|участку|посеву)|(?:по|на)\s+кра(?:ю|ям)|"
                    r"в\s+низин\w*|равномерно|поодиночке|группами|нескольк\w*\s+растени\w*)\b", re.I)
UNKNOWN = intake.UNKNOWN_VALUES
NO_PHOTOS = re.compile(r"\b(?:(?:нет|без)\s+(?:новых\s+|дополнительных\s+)?(?:фото\w*|снимк\w*)|"
                       r"(?:фото\w*|снимк\w*)\s+(?:(?:больше|дополнительных)\s+)?нет|"
                       r"не\s+(?:могу|получится)\s+(?:сделать\s+фото|сфотографировать|снять))\b", re.I)
NO_MORE = re.compile(r"^(?:(?:других|новых|больше)\s+(?:данных|сведений|материалов)\s+нет|"
                     r"больше\s+ничего\s+(?:нет|не\s+знаю)|это\s+все|всё|это\s+всё)[ .!?]*$", re.I)
FINISH = re.compile(
    r"\b(?:(?:заверш\w*|законч\w*|подвед\w*)\s+(?:диагностик\w*|анализ\w*|обращен\w*|итог\w*)|"
    r"(?:получить|подготов\w*|сформиру\w*|сдела\w*|пришл\w*|выда\w*|дайте)\s+(?:итоговое\s+)?заключен\w*|"
    r"продолж\w*\s+без\s+(?:новых\s+|дополнительных\s+)?(?:фото\w*|снимк\w*|данных)|"
    r"(?:больше\s+не\s+могу|не\s+могу)\s+(?:предоставить|добавить|прислать)\s+(?:других\s+|дополнительн\w*\s+)?(?:данных|сведений|материалов))\b",
    re.I,
)
FINISH_NEGATION = re.compile(r"\b(?:не|рано)\s+(?:надо\s+|нужно\s+|хочу\s+)?(?:заверш\w*|законч\w*|готов\w*\s+заключен\w*)", re.I)
UNKNOWN_ANSWER = re.compile(r"^(?:нет|не знаю|не могу проверить|не могу уточнить|"
                            r"не получится (?:проверить|уточнить)|не уверен[а]?|неизвестно)[ .!?]*$", re.I)
WEATHER = re.compile(r"\b(?:дожд\w*|осадк\w*|град\w*|замороз\w*|мороз\w*|засух\w*|"
                     r"жар\w*|переувлажн\w*|полив\w*)\b", re.I)
TREATMENT = re.compile(r"\b(?:обработали|обрабатывали|обработка\w*|опрыска\w*|"
                       r"внесли|гербицид\w*|фунгицид\w*|удобрени\w*|подкорм\w*)\b", re.I)
SYMPTOM = re.compile(r"\b(?:пятн\w*|полос\w*|нал[её]т\w*|пустул\w*|ржав\w*|"
                     r"дыр\w*|кра\w*|желте\w*|пожелте\w*|бур\w*|сух\w*|листь\w*|"
                     r"лист\w*|стебл\w*|насеком\w*|корн\w*|увяда\w*|вредител\w*)\b", re.I)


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


def finish_requested(text):
    for sentence in re.split(r"[.!?;\n]+", text):
        if not FINISH_NEGATION.search(sentence) and (FINISH.search(sentence) or NO_MORE.fullmatch(sentence.strip())):
            return True
    return False


def mark_finalization(payload, message):
    if finish_requested(message + "\n" + payload["text"]):
        payload["finalize"] = True
        payload["text"] = "\n".join(
            FINISH.sub("", line).strip(" ,.;!?") for line in payload["text"].splitlines()
            if not NO_MORE.fullmatch(line.strip())
        ).strip()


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
        if len(piece) <= 160 and WEATHER.search(piece):
            payload["context"].setdefault("weather", piece)
        if len(piece) <= 160 and TREATMENT.search(piece):
            payload["context"].setdefault("management_history", piece)
        phase = PHASE.search(piece)
        spread = SPREAD.search(piece)
        explicit_phase = "growth_stage" in expected or not phase or not re.match(
            r"(?i)(?:колос|корзинк|мет[её]лк)", phase.group()
        )
        if "growth_stage" in expected and len(piece) <= 120 and SUNFLOWER_FLOWERS.search(piece):
            payload["context"].setdefault("growth_stage", piece)
        elif phase and len(piece) <= 120 and explicit_phase and (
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


SPOKEN_LEAF_COUNTS = dict(zip(
    ("один", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять", "десять",
     "одиннадцать", "двенадцать", "тринадцать", "четырнадцать", "пятнадцать", "шестнадцать"),
    range(1, 17),
))


def voice_materials(transcript):
    digits = re.compile(r"\b(" + "|".join(SPOKEN_LEAF_COUNTS) + r")(?=\s+лист\w*\b)", re.I)
    reliable = digits.sub(lambda match: str(SPOKEN_LEAF_COUNTS[match[1].casefold()]), transcript.reliable)
    _, _, payload = intake.parse(reliable)
    parsed = freeform(payload, reliable, ("growth_stage",))
    extracted = {**parsed["context"]}
    if parsed["crop"] != "UNKNOWN":
        extracted["crop"] = parsed["crop"]
    if parsed["text"]:
        extracted["description"] = parsed["text"][:1000]
    unclear = None
    if transcript.uncertain:
        candidates = [("crop", pattern) for pattern in CROP_FORMS.values()]
        candidates += [("growth_stage", PHASE), ("field_distribution", SPREAD),
                       ("weather", WEATHER), ("management_history", TREATMENT), ("symptoms", SYMPTOM)]
        unclear = next((name for name, pattern in candidates
                        if re.search(pattern, transcript.uncertain)), "fragment")
    return reliable, parsed, {"text": transcript.text, "fields": extracted, "unclear": unclear}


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


def _cases(store, db, session):
    params = {name: session[name] for name in ("bot", "recipient", "company", "employee")}
    rows = db.execute(
        "SELECT c.id,c.state,c.created,c.updated,b.error,b.failures,"
        f"{case_status.HOLD} AS held,json_extract(coalesce("
        "(SELECT r.payload FROM intake_revisions r WHERE r.case_id=c.id ORDER BY r.revision DESC LIMIT 1),"
        "c.payload),'$.crop') AS crop, "
        "(SELECT event FROM audit WHERE case_id=c.id AND event IN "
        "('CLIENT_CANCELLED_CASE','CLIENT_RESUMED_CASE') ORDER BY seq DESC LIMIT 1)="
        "'CLIENT_CANCELLED_CASE' AS cancelled FROM cases c JOIN commercial_cases b ON b.case_id=c.id "
        "JOIN admissions a ON a.case_id=c.id WHERE b.bot=:bot AND b.company=:company "
        "AND b.employee=:employee AND a.identity=:recipient ORDER BY c.created DESC,c.rowid DESC", params,
    ).fetchall()
    result = []
    for row in rows:
        item = case_status.view(row, store.now())
        if item["crop"] in (None, "UNKNOWN"):
            final = Store._checkpoint(db, row["id"], "VALIDATING", None) or {}
            visual = final.get("photo_assessment") or {}
            if not visual:
                observed = Store._checkpoint(db, row["id"], "OBSERVING", None)
                if observed:
                    normalized = Store._checkpoint(db, row["id"], "NORMALIZING", None)
                    if normalized:
                        visual = phenology.select(normalized, observed["data"]) or {}
            item["crop"] = visual.get("crop", "UNKNOWN")
        result.append(item)
    return result


def _label(row):
    date = datetime.fromtimestamp(row["created"], MOSCOW).strftime("%d.%m, %H:%M МСК")
    state = row.get("status", row["state"])
    if row["cancelled"]:
        label = "cancelled_case"
    elif state in texts.OPERATION_STATUS:
        label = texts.OPERATION_STATUS[state]
    elif state == "BLOCKED":
        label = "technical_retry_status"
    elif state in ("INTAKE_PAUSED", "QUALITY_PAUSED", "QUALITY_HOLD"):
        label = "paused_dialogue"
    elif state in EDITABLE:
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


def _choices(session):
    saved = json.loads(session["choices"])
    return (saved["cases"], True) if isinstance(saved, dict) else (saved, False)


def _menu(session, rows, page=0, *, history=False):
    page = max(0, min(page, (len(rows) - 1) // PAGE))
    selected = rows[page * PAGE:(page + 1) * PAGE]
    ids = [r["id"] for r in selected]
    session.update(choices=canonical({"cases": ids} if history else ids), page=page)
    if not history:
        session["start_new"] = 0
    choices = "\n".join(f"{n}. {_label(row)}" for n, row in enumerate(selected, 1))
    more = "\n" + texts.TEXT["menu_more"] if len(rows) > PAGE else ""
    return texts.TEXT["my_cases" if history else "choose"] + "\n" + choices + more


def _result(message, *, case=None, kind="dialogue"):
    return {"case_id": case, "status": kind, "message": message}


def _access_message(entitlement):
    if entitlement.unlimited:
        label = "terms_technical" if entitlement.plan == "TECHNICAL" else "terms_unlimited"
        message = texts.TEXT[label]
    else:
        names = {"FIRST_FREE": "первое бесплатное обращение", "TEST": "Тестовое внедрение",
                 "MONTH": "Бизнес", "SEASON": "Сезон", "SINGLE": "разовое обращение"}
        message = texts.text("access_plan", plan=names.get(entitlement.plan, entitlement.plan))
        message += "\n" + texts.text("access_balance", remaining=entitlement.remaining)
    if entitlement.expires is not None:
        until = datetime.fromtimestamp(entitlement.expires, MOSCOW).strftime("%d.%m.%Y %H:%M МСК")
        message += "\n" + texts.text("access_until", date=until)
    return message


def _cancel(store, db, session, entitlement, key, active):
    from . import commercial

    pending = json.loads(session["pending"]) if session["pending"] else None
    if session["start_new"]:
        session.update(start_new=0, choices="[]")
        if pending and pending["case"] is None:
            session["pending"] = None
        return _result(texts.TEXT["cancelled_draft"], kind=navigation.MAIN)
    selected = session["selected"]
    if selected and selected not in active:
        return _result(texts.TEXT["case_unavailable"], kind=navigation.MAIN)
    if not selected:
        if len(active) != 1:
            message = _menu(session, list(active.values())) if active else texts.TEXT["no_case"]
            return _result(message, kind=navigation.HISTORY)
        selected = next(iter(active))
    row = active[selected]
    if (row["state"] not in ("INTAKE_CLARIFY", "INTAKE_PAUSED", "QUALITY_CLARIFY", "QUALITY_PAUSED", "QUALITY_HOLD")
            or db.execute("SELECT 1 FROM jobs WHERE case_id=? AND state IN ('READY','RUNNING')",
                          (selected,)).fetchone()
            or db.execute("SELECT 1 FROM clarification_outbox WHERE case_id=? AND state IN ('SENDING','UNKNOWN')",
                          (selected,)).fetchone()):
        return _result(texts.TEXT["cancel_in_progress"], case=selected, kind=navigation.CASE)
    commercial.require_binding(db, selected, entitlement, session["bot"], session["recipient"])
    intake.pause(store, db, selected, "client_cancelled")
    store._audit(db, selected, "CLIENT_CANCELLED_CASE", key)
    phase = db.execute("SELECT state FROM cases WHERE id=?", (selected,)).fetchone()[0]
    revision = db.execute("SELECT max(revision) FROM intake_revisions WHERE case_id=?", (selected,)).fetchone()[0]
    db.execute("INSERT OR IGNORE INTO clarification_outbox VALUES(?,?,?,?,'','SKIPPED',NULL)",
               (selected, revision or 0, phase, session["recipient"]))
    db.execute("UPDATE clarification_outbox SET state='SKIPPED' WHERE case_id=? AND state='READY'", (selected,))
    db.execute("UPDATE max_dialogue_replies SET state='SKIPPED' WHERE case_id=? AND state='READY' "
               "AND kind='intake_feedback'", (selected,))
    session.update(selected=None, choices="[]", asked=None)
    if pending and pending["case"] == selected:
        session["pending"] = None
    return _result(texts.TEXT["cancelled_detail"], case=selected, kind=navigation.MAIN)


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
           command=None, mixed_media=False, recovery_config=None):
    session = _session(db, bot, client, entitlement)
    try:
        result = _handle(store, db, session, entitlement, key, digest, raw, payload, target, command, recovery_config)
    except Conflict as exc:
        if not str(exc).startswith("measurement_"):
            raise
        result = _result(texts.TEXT["measurement_conflict"])
    if (db.execute("SELECT 1 FROM sqlite_master WHERE name='closed_pilot_authority'").fetchone()
            and not db.execute("SELECT 1 FROM max_dialogue_replies WHERE recipient=? AND company=? "
                               "AND state IN ('API_ACK','UNKNOWN')", (client, entitlement.company)).fetchone()):
        if result["status"] == navigation.WELCOME:
            greeting, choice = result["message"].rsplit("\n\n", 1)
            result["message"] = "\n\n".join((greeting, texts.PILOT_NOTICE, choice))
        else:
            result["message"] = texts.PILOT_NOTICE + "\n\n" + result["message"]
    if mixed_media and result["status"] == "intake_feedback":
        result["message"] += " " + texts.TEXT["mixed_media"]
    if payload and result["status"] == "intake_feedback":
        unclear = next((note["unclear"] for note in reversed(payload.get("voice_notes", ()))
                        if note.get("unclear")), None)
        if unclear:
            result["message"] += "\n" + texts.voice_question(unclear)
    _save(db, session)
    enqueue(db, key, client, entitlement, result)
    return result


def _followup_materials(session, case, payload, prompt, *, missing=()):
    asked = session["asked"] or ""
    current = asked.split(":", 1)[1] if case and asked.startswith(case + ":") else None
    current = current or next(iter(missing or prompt["fields"]), None)
    unavailable = set()
    exhausted = continue_without = False
    useful = []
    for line in payload["text"].splitlines():
        if NO_MORE.fullmatch(line):
            exhausted = True
        elif NO_PHOTOS.search(line):
            unavailable.add("photos")
            continue_without |= bool(re.search(r"\bпродолж\w*", line, re.I))
        elif UNKNOWN_ANSWER.fullmatch(line):
            if current == "visual_description" and prompt.get("differential"):
                unavailable.add(intake.alternate_target(prompt))
            elif current:
                unavailable.add("photos" if current == "remaining_photo" else current)
        elif line.strip():
            useful.append(line)
    payload["text"] = "\n".join(useful)
    if unavailable:
        payload["unavailable"] = sorted(unavailable)
    if continue_without:
        payload["continue_without"] = True
    vocabulary = intake.DIAGNOSTIC_WORDS if prompt.get("differential") else SYMPTOM
    if current == "visual_description" and any(vocabulary.search(line) for line in useful):
        payload["alternate"] = intake.alternate_target(prompt)
    return exhausted


def _followup_reply(session, case, prompt, missing):
    # Say what is still missing, but do not send the same question verbatim.
    field = missing[0]
    key = f"{case}:{field}"
    view = prompt.get("view")
    crop = prompt.get("crop", "UNKNOWN")
    if session["asked"] == key:
        labels = [texts.MATERIAL_LABELS.get(name, texts.MATERIAL_LABELS["symptoms"]) for name in missing]
        return texts.text("still_missing", materials=", ".join(dict.fromkeys(labels)))
    session["asked"] = key
    differential = prompt.get("differential")
    if field == "visual_description" and not differential and not prompt.get("reproductive"):
        question = texts.alternative_question(view)
    else:
        issues = [field] if field == "visual_description" else missing
        question = texts.question(issues, quality=True, crop=crop, view=view, numbered=True,
                                  differential=differential, reproductive=prompt.get("reproductive"),
                                  pest_group=prompt.get("pest_group"), pest_organ=prompt.get("pest_organ"),
                                  pest_traces=prompt.get("pest_traces", False))
    return texts.TEXT["partial_followup"] + "\n" + question


def linked_menu(store, db, bot, client, entitlement, command, *, can_start):
    """Present client navigation without promoting any saved materials to a case."""
    if command in navigation.PUBLIC_CONTROLS:
        kind, template = navigation.PUBLIC_CONTROLS[command]
        return _result(texts.TEXT[template], kind=kind)
    if command == "мой доступ":
        return _result(_access_message(entitlement), kind=navigation.MAIN)
    if command == "начать диагностику" and not can_start:
        template = "navigation_paused" if entitlement.can_start else "navigation_no_quota"
        return _result(texts.TEXT[template], kind=navigation.MAIN)
    session = _session(db, bot, client, entitlement)
    if command == "мои обращения":
        rows = _cases(store, db, session)
        if not rows:
            return _result(texts.TEXT["no_history"], kind=navigation.MAIN)
        message = _menu(session, rows, history=True)
        _save(db, session)
        return _result(message, kind=navigation.HISTORY)
    session.update(selected=None, choices="[]", start_new=1, asked=None)
    _save(db, session)
    return _result(texts.TEXT["start_new"], kind=navigation.CASE)


def _handle(store, db, session, entitlement, key, digest, raw, payload, target, command, recovery_config):
    from . import commercial, safe_report

    replies = {
        "welcome": ("welcome", navigation.WELCOME), "menu": ("main_menu", navigation.MAIN),
        "help": ("help", navigation.MAIN), "tariffs": ("tariff_link", navigation.TARIFFS),
        "support": ("support_link", navigation.SUPPORT),
    }
    if command in replies:
        message, kind = replies[command]
        return _result(texts.TEXT[message], kind=kind)
    if command == "my_access":
        return _result(_access_message(entitlement), kind=navigation.MAIN)
    bot, client = session["bot"], session["recipient"]
    rows = _cases(store, db, session)
    cases = {r["id"]: r for r in rows}
    active = {r["id"]: r for r in rows if r["state"] in ACTIVE and not r["cancelled"]}
    choices, history = _choices(session)
    if command == "cancel":
        return _cancel(store, db, session, entitlement, key, active)
    if command == "cases" or history and command in ("next", "previous"):
        if not rows:
            return _result(texts.TEXT["no_history"], kind=navigation.MAIN)
        page = 0 if command == "cases" else session["page"] + (1 if command == "next" else -1)
        return _result(_menu(session, rows, page, history=True), kind=navigation.HISTORY)
    if recovery_config and (command == "retry_technical" or isinstance(command, int)):
        operations = {r["id"] for r in rows if r["status"] == "SERVICE_PAUSED"
                      and commercial.operation_retryable(db, r["id"])}
        retryable = {r["id"]: r for r in rows if r["id"] in operations or (
                     r["state"] == "BLOCKED" and technical_recovery.candidate(db, r["id"]))}
        if command == "retry_technical":
            selected = session["selected"]
            if selected in active and active[selected]["state"] in PROCESSING and selected not in operations:
                return _result(texts.TEXT["technical_retry_waiting"], case=selected)
            if selected not in retryable:
                if not retryable:
                    return _result(texts.TEXT["technical_retry_unavailable"])
                if selected in active or len(retryable) > 1:
                    return _result(_menu(session, list(retryable.values())))
                selected = next(iter(retryable))
            try:
                commercial.require_binding(db, selected, entitlement, bot, client)
                if selected in operations:
                    commercial.retry_operation(store, db, selected, recovery_config, entitlement=entitlement,
                                               bot=bot, recipient=client, actor="client")
                else:
                    technical_recovery.schedule(store, db, selected, recovery_config, recipient=client, actor="client")
            except Conflict:
                return _result(texts.TEXT["technical_retry_unavailable"], case=selected)
            session.update(selected=selected, choices="[]", asked=None, start_new=0)
            return _result(texts.TEXT["technical_retry_queued"], case=selected)
        if command <= len(choices) and choices[command - 1] in retryable:
            selected = choices[command - 1]
            session.update(selected=selected, choices="[]", asked=None, start_new=0)
            return _result(texts.TEXT["technical_retry_offer"], case=selected)
    if command == "retry_technical":
        return _result(texts.TEXT["technical_retry_unavailable"])
    amendments = {r["id"]: r for r in rows if r["state"] == "DELIVERY_ACCEPTED"
                  and safe_report.resumable(db, r["id"])}
    if command == "amend":
        selected = session["selected"]
        available = {**active, **amendments}
        if selected in cases and cases[selected]["cancelled"]:
            commercial.require_binding(db, selected, entitlement, bot, client)
            store._audit(db, selected, "CLIENT_RESUMED_CASE", key)
            available[selected] = cases[selected]
        if not available:
            return _result(texts.TEXT["no_case"])
        if selected in available or len(available) == 1:
            case = selected if selected in available else next(iter(available))
            session.update(selected=case, choices="[]", start_new=0, asked=None)
            return _result(texts.TEXT["selected"], case=case, kind=navigation.CASE)
        return _result(_menu(session, list(available.values())), kind=navigation.HISTORY)
    amend = target if target in amendments else session["selected"]
    if amend in amendments or isinstance(command, int):
        active.update(amendments if isinstance(command, int) else {amend: amendments[amend]})
    pending = json.loads(session["pending"]) if session["pending"] else None
    if pending and pending["case"] is not None and pending["case"] not in active:
        session["pending"] = None
        pending = None
    explicit = raw.lstrip().split(maxsplit=1)[:1]
    fresh = command == "start_new" or explicit == ["/case"]
    if command in ("thanks", "unsupported"):
        return _result(texts.TEXT[command])
    if command == "measurement_help":
        return _result(texts.TEXT["measurement_help"])
    if command == "terms":
        if entitlement.unlimited:
            label = "terms_technical" if entitlement.plan == "TECHNICAL" else "terms_unlimited"
            return _result(texts.TEXT[label])
        return _result(texts.text("terms", remaining=entitlement.remaining))
    if command in ("status", "next", "previous"):
        if command == "status" and len(active) <= 1:
            status = next(iter(active.values()), rows[0] if rows else None)
            if not status:
                return _result(texts.TEXT["no_case"])
            if status["status"] in texts.OPERATION_STATUS:
                if commercial.operation_retryable(db, status["id"]):
                    return _result(texts.TEXT["operation_resume"], case=status["id"],
                                   kind=navigation.RECOVERY)
                return _result(texts.TEXT[texts.OPERATION_STATUS[status["status"]]], case=status["id"])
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
        ids = choices
        if ids and command > len(ids):
            return _result(texts.TEXT["choose_only"])
        if history and command <= len(ids) and ids[command - 1] in cases and ids[command - 1] not in active:
            case = cases[ids[command - 1]]
            session.update(selected=case["id"], choices="[]", start_new=0)
            if case["cancelled"]:
                return _result(texts.TEXT["cancelled_detail"], case=case["id"], kind=navigation.CASE)
            return _result(_label(case), case=case["id"], kind=navigation.MAIN)
        if command > len(ids) or ids[command - 1] not in active:
            return _result(_menu(session, list(active.values())) if active else texts.TEXT["no_case"])
        target = ids[command - 1]
        session.update(selected=target, choices="[]", asked=None)
        if not pending or pending["case"] not in (None, target):
            return _result(texts.TEXT["selected"], case=target, kind=navigation.CASE)
        payload = pending["payload"]
    elif fresh:
        target = None
        session.update(selected=None, choices="[]", start_new=1, asked=None)
        if command == "start_new" and pending and pending["case"] is None:
            payload = pending["payload"]
        elif command == "start_new" and not (payload and payload["photos"]):
            return _result(texts.TEXT["start_new"], kind=navigation.CASE)
    elif target is None and not session["start_new"]:
        if payload and payload.get("finalize") and len(active) > 1:
            pass  # The text button carries no case identifier. Ask which case to finish.
        elif session["selected"] in active:
            target = session["selected"]
        elif len(active) == 1 and (not choices or history):
            target = next(iter(active))
    if payload is None or not (explicit == ["/case"] or payload["text"] or payload["photos"]
                               or payload["context"] or payload.get("voice_notes")
                               or payload.get("finalize") or payload.get("measurements")
                               or payload["crop"] != "UNKNOWN"):
        return _result(texts.TEXT["unsupported"])
    if target:
        try:
            commercial.require_binding(db, target, entitlement, bot, client)
        except Conflict:
            return _result(texts.TEXT["case_unavailable"])
        if target not in active:
            return _result(texts.TEXT["case_unavailable"])
    measurement_only = intake.measurement_only(payload)
    if measurement_only and not target and not active:
        return _result(texts.TEXT["measurement_case_required"])
    if measurement_only and target and active[target]["state"] in (*EDITABLE, *intake.MEASUREMENT_STATES, "DELIVERY_ACCEPTED"):
        try:
            saved = intake.record(store, db, client, key, digest, payload, target,
                                  commercial=True, conversational=True, collecting=True)
        except Conflict as exc:
            if str(exc).startswith("measurement_"):
                return _result(texts.TEXT["measurement_conflict"], case=target)
            if str(exc) != "intake_revision_limit":
                raise
            return _result(texts.TEXT["case_limit"], case=target)
        session.update(selected=target, pending=None)
        return _result(texts.TEXT["unchanged" if saved.get("unchanged") else "measurement_saved"], case=target)
    expected = session["asked"].split(":", 1)[1:] if (
        target and (session["asked"] or "").startswith(target + ":")
    ) else []
    pending_prompt = None
    exhausted = False
    if target and active[target]["state"] in ("QUALITY_CLARIFY", "QUALITY_PAUSED", "QUALITY_HOLD"):
        pending_prompt = intake.pending_request(db, target)
        if pending_prompt:
            expected = pending_prompt["fields"]
            if pending_prompt["request"] == texts.WHEAT_TYPE_QUESTION:
                answer = raw.strip().casefold().rstrip(".!")
                if answer in ("да", "да, озимая"):
                    payload.update(crop="winter_wheat", text="")
                elif answer in ("нет", "яровая", "нет, яровая"):
                    return _result(texts.WHEAT_TYPE_NEGATIVE, case=target)
    if pending_prompt or (explicit != ["/case"] and (not target or active[target]["state"] in EDITABLE)):
        prompt = pending_prompt or {"fields": ["photos"]}
        missing_now = intake.quality_missing(db, target) if prompt.get("differential") or prompt.get("pest_group") else ()
        exhausted = _followup_materials(session, target, payload, prompt, missing=missing_now)
    if not measurement_only and explicit not in (["/case"], ["/supplement"]) and not isinstance(command, int):
        payload = freeform(payload, raw, expected)
    if target and payload["crop"] not in ("UNKNOWN", active[target]["crop"]) and active[target]["crop"] not in (None, "UNKNOWN") and explicit != ["/supplement"]:
        return _result(texts.TEXT["crop_changed"], case=target)
    busy = target is not None and active[target]["state"] not in EDITABLE and target not in amendments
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
    if target in amendments:
        proposed = intake.merge_case_payload(db, target, payload)
        if not intake.new_evidence(intake.analysis_input(db, target), proposed):
            if payload.get("finalize"):
                return _result(texts.TEXT["ready_restricted_pdf"], case=target, kind=navigation.CASE)
            return _result(texts.TEXT["unchanged"], case=target)
        if payload.get("finalize"):
            store._audit(db, target, "CLIENT_REQUESTED_FINALIZATION", key)
        intake.record(store, db, client, key, digest, payload, target, commercial=True, conversational=True)
        session.update(pending=None, selected=target, asked=None)
        return _result(texts.TEXT["finalizing" if payload.get("finalize") else "followup"],
                       case=target, kind="intake_feedback")
    if payload.get("finalize"):
        if not target:
            selected = cases.get(session["selected"])
            if selected and selected["state"] in ("DELIVERY_ACCEPTED", "DELIVERED"):
                return _result(texts.TEXT["ready_pdf"], case=selected["id"], kind=navigation.MAIN)
            return _result(texts.TEXT["no_case"], kind=navigation.MAIN)
        if active[target]["state"] in ("QUALITY_CLARIFY", "QUALITY_PAUSED", "QUALITY_HOLD"):
            state = intake.finalize(store, db, client, key, digest, payload, target)
            session.update(pending=None, selected=target, asked=None)
            from .clarifications import preview

            message = texts.TEXT["finalizing"] if state == "QUALITY_INPUT_RECEIVED" else preview(db, target)
            return _result(message, case=target, kind="intake_feedback")
        if not intake.merge_case_payload(db, target, payload)["photos"]:
            intake.record(store, db, client, key, digest, payload, target, commercial=True, conversational=True)
            intake.pause(store, db, target, "materials_exhausted")
            return _result(texts.TEXT["no_visual_report"], case=target, kind="intake_feedback")
    if target and active[target]["state"] in ("QUALITY_CLARIFY", "QUALITY_PAUSED", "QUALITY_HOLD"):
        from .clarifications import preview

        try:
            prompt = pending_prompt or intake.pending_request(db, target)
            missing = intake.quality_missing(db, target, payload)
            recent = intake.latest_input(db, target)
            combined = intake.merge_case_payload(db, target, payload, prior=recent)
            progress = intake.new_evidence(intake.analysis_input(db, target), combined)
            only_refusal = (bool(payload.get("unavailable")) and not payload.get("continue_without")
                            and not intake.new_evidence(recent, combined))
            paused = exhausted or (not missing and only_refusal)
            if missing or paused or not progress:
                recorded = intake.record(store, db, client, key, digest, payload, target,
                                         commercial=True, conversational=True, collecting=True)
                session.update(pending=None, selected=target)
                if paused:
                    intake.pause(store, db, target, "materials_exhausted")
                    return _result(preview(db, target), case=target, kind="intake_feedback")
                if recorded.get("unchanged"):
                    return _result(texts.TEXT["unchanged"], case=target, kind="intake_feedback")
                if missing:
                    return _result(_followup_reply(session, target, prompt, missing),
                                   case=target, kind="intake_feedback")
                return _result(texts.TEXT["unchanged"], case=target, kind="intake_feedback")
        except Conflict as exc:
            if str(exc) not in ("intake_revision_limit", "intake_text_limit", "event_too_large"):
                raise
            return _result(texts.TEXT["case_limit"], case=target)
    if not target:
        if not entitlement.can_start:
            return _result(texts.TEXT["quota"])
        if _isolated(db):
            from .closed_e2e import limit_new_case

            try:
                limit_new_case(store, db, client)
            except budget.FinancialHold as exc:
                if str(exc) == "closed_pilot_case_limit":
                    return _result(texts.TEXT["pilot_limit"])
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
    if result["status"] == "clarify" and (exhausted or "photos" in payload.get("unavailable", ())):
        from .clarifications import preview

        intake.pause(store, db, case, "materials_exhausted")
        session["selected"] = case
        return _result(preview(db, case), case=case, kind="intake_feedback")
    return _result(_feedback(db, session, result), case=case, kind="intake_feedback")


def _isolated(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                      "AND name IN ('closed_e2e_authority','closed_pilot_authority')").fetchone()


def has_waiting(store, case, binding):
    with store.db() as db:
        return db.execute(
            "SELECT 1 FROM max_dialogues d JOIN cases c ON c.id=? "
            "WHERE d.bot=? AND d.recipient=? AND json_extract(d.pending,'$.case')=c.id "
            "AND c.state IN ('QUALITY_CLARIFY','QUALITY_PAUSED','QUALITY_HOLD') AND json_extract(d.pending,'$.awaiting') IS NULL",
            (case, binding["bot"], binding["identity"]),
        ).fetchone() is not None


def apply_waiting(store, db, case, binding, entitlement):
    """Apply data already tied to this case only if diagnostics now requests input."""
    row = db.execute(
        "SELECT d.* FROM max_dialogues d JOIN cases c ON c.id=? AND c.state IN ('QUALITY_CLARIFY','QUALITY_PAUSED','QUALITY_HOLD') "
        "WHERE d.bot=? AND d.recipient=? AND d.company=? AND d.employee=?",
        (case, binding["bot"], binding["identity"], entitlement.company, entitlement.employee),
    ).fetchone()
    if not row or not row["pending"]:
        return False
    session = dict(row)
    pending = json.loads(session["pending"])
    if pending["case"] != case:
        return False
    from .clarifications import prepare

    payload = pending["payload"]
    if payload.get("finalize"):
        intake.finalize(store, db, binding["identity"], pending["key"], pending["digest"], payload, case)
        session.update(pending=None, asked=None)
        _save(db, session)
        return True
    prompt = intake.pending_request(db, case)
    missing_now = intake.quality_missing(db, case) if prompt and (prompt.get("differential") or prompt.get("pest_group")) else ()
    exhausted = _followup_materials(session, case, payload, prompt, missing=missing_now)
    missing = intake.quality_missing(db, case, payload)
    combined = intake.merge_case_payload(db, case, payload)
    progress = intake.new_evidence(intake.analysis_input(db, case), combined)
    collecting = exhausted or bool(missing or not progress)
    result = intake.record(store, db, binding["identity"], pending["key"], pending["digest"], payload,
                           case, commercial=True, conversational=True, collecting=collecting)
    session.update(pending=None, asked=None)
    _save(db, session)
    if exhausted:
        intake.pause(store, db, case, "materials_exhausted")
    if collecting:
        prepare(store, db, case)
    return not result.get("unchanged", False) or exhausted
