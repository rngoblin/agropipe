"""Read-only engagement projections of the authenticated MAX and V7 ledgers."""

from collections import defaultdict
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import sqlite3

from . import access, max_start
from .store import Conflict, Store, canonical

PERIODS = {"hour": 3600, "day": 86400, "week": 7 * 86400, "month": 30 * 86400}
CATEGORIES = {"test", "commercial", "internal", "archived", "unlinked"}
EVENT_TYPES = {"message_created", "message_callback", "bot_started"}


def initialize(db, now):
    db.execute("CREATE TABLE IF NOT EXISTS max_client_activity("
               "event_key TEXT PRIMARY KEY,identity TEXT NOT NULL,kind TEXT NOT NULL,"
               "occurred REAL NOT NULL,launch INTEGER NOT NULL,source TEXT NOT NULL)")
    db.execute("CREATE INDEX IF NOT EXISTS max_activity_time ON max_client_activity(occurred)")
    db.execute("CREATE INDEX IF NOT EXISTS max_activity_identity ON max_client_activity(identity,occurred)")
    db.execute("CREATE TABLE IF NOT EXISTS max_activity_coverage(id INTEGER PRIMARY KEY CHECK(id=1),started REAL NOT NULL)")
    db.execute("INSERT OR IGNORE INTO max_activity_coverage VALUES(1,?)", (now,))


def timestamp(value, received):
    if type(value) not in (int, float):
        return None
    if value > 10**11:
        value /= 1000
    return value if 1577836800 <= value <= received + 60 else None


def event_projection(event, body, bot, received, *, historical=False):
    """Only a verified human interaction; retain no text, phone, callback or media payload."""
    kind = event.event_type
    try:
        if kind == "message_created":
            message = body["message"]
            actor = message["sender"]
            recipient = message["recipient"]
            if recipient.get("chat_type") != "dialog" or str(recipient.get("user_id")) != bot:
                return None
            launch = str(message["body"].get("text", "")).strip().casefold() == "/start"
        elif kind == "message_callback":
            actor = body["callback"]["user"]
            launch = False
        elif kind == "bot_started":
            actor = body["user"]
            launch = True
        else:
            return None
        identity = access.identity(str(actor["user_id"]))
        if actor.get("is_bot") is not False or identity == bot or identity != event.serialization_key:
            return None
        occurred = timestamp(body.get("timestamp"), received)
        if occurred is None and historical:
            return None
        return event.event_key, identity, kind, occurred if occurred is not None else received, int(launch)
    except (KeyError, TypeError, AttributeError, ValueError, Conflict):
        return None


def record(store, event, body, bot):
    now = store.now()
    row = event_projection(event, body, bot, now)
    if row is None:
        return False
    with store.db(write=True) as db:
        initialize(db, now)
        return bool(db.execute("INSERT OR IGNORE INTO max_client_activity VALUES(?,?,?,?,?,'live')", row).rowcount)


def backfill(route_store, legacy_path, case_store, bot):
    """Import only attributable retained inbound payloads, with the same webhook key."""
    from webhook_ingress import normalize_event, PayloadValidationError

    now = route_store.now()
    counts = {"legacy": 0, "v7": 0, "unavailable": 0, "excluded": 0}
    candidates = []
    with sqlite3.connect(Path(legacy_path).as_uri() + "?mode=ro", uri=True) as legacy:
        for key, raw, received in legacy.execute("SELECT event_key,payload_json,received_at FROM ingress_events"):
            if raw is None:
                counts["unavailable"] += 1
                continue
            try:
                body = json.loads(raw)
                event = normalize_event(body)
                occurred = datetime.fromisoformat(received).timestamp()
                if event.event_key != key:
                    raise ValueError()
                row = event_projection(event, body, bot, occurred, historical=True)
            except (ValueError, TypeError, PayloadValidationError):
                row = None
            if row is not None:
                candidates.append((*row, "legacy"))
            else:
                counts["excluded"] += 1
    with case_store.db() as db:
        for key, raw in db.execute("SELECT event_key,raw FROM max_events WHERE route='v7'"):
            if raw is None:
                counts["unavailable"] += 1
                continue
            try:
                body = json.loads(raw)
                event = normalize_event(body)
                mid = max_start.identify(body)[1] if event.event_type == "bot_started" else event.source_event_id
                expected = hashlib.sha256(canonical([bot, mid]).encode()).hexdigest()
                if key != expected:
                    raise ValueError()
                row = event_projection(event, body, bot, now, historical=True)
            except (ValueError, TypeError, KeyError, PayloadValidationError):
                row = None
            if row is not None:
                candidates.append((*row, "v7"))
            else:
                counts["excluded"] += 1
    with route_store.db(write=True) as db:
        initialize(db, now)
        for row in candidates:
            counts[row[-1]] += db.execute("INSERT OR IGNORE INTO max_client_activity VALUES(?,?,?,?,?,?)", row).rowcount
    return counts


def directory(management, actor, bot):
    """Join to current CRM memberships. Never persist a second client directory."""
    companies = []
    cursor = None
    seen = set()
    cursors = set()
    while True:
        page = management.request(actor, bot, {"action": "directory", **({"after": cursor} if cursor else {})})
        for company in page["companies"]:
            ident = str(company["id"])
            if ident in seen:
                raise Conflict("crm_unavailable")
            seen.add(ident)
            detail = management.request(actor, bot, {"action": "company", "company": ident})
            record = detail["company"]
            companies.append({"id": ident, "name": record.get("company") or record["name"],
                              "category": record["v7_category"], "members": [
                                  {"id": str(member["id"]), "name": member.get("contact_name") or "Сотрудник CRM",
                                   "identity": str(member["max_user"]) if member.get("max_user") else None}
                                  for member in detail["members"]]})
        cursor = page.get("next")
        if not cursor:
            return companies
        if str(cursor) not in seen or str(cursor) in cursors:
            raise Conflict("crm_unavailable")
        cursors.add(str(cursor))


def rate(numerator, denominator):
    return round(100 * numerator / denominator, 1) if denominator else None


def snapshot(store, bot, companies, *, period="day", company="", employee="", category=""):
    if (period not in PERIODS or category not in CATEGORIES | {""} or
            not re.fullmatch(r"(?:[1-9][0-9]{0,19}|unlinked)?", company) or
            not re.fullmatch(r"(?:[1-9][0-9]{0,19}|max:[1-9][0-9]{0,19})?", employee)):
        raise ValueError("invalid_activity_filter")
    now = store.now()
    since = now - PERIODS[period]
    with store.db() as db:
        scope = db.execute("SELECT scope FROM commercial_runtime_scope WHERE id=1").fetchone()
        if scope is None:
            raise Conflict("activity_unavailable")
        scope = json.loads(scope[0])
        if scope[0] != bot:
            raise Conflict("activity_unavailable")
        cases = [dict(row) for row in db.execute(
            "SELECT c.id,c.created,b.company,b.employee,a.identity,"
            "(SELECT MIN(x.occurred) FROM audit x WHERE x.case_id=c.id AND "
            "x.event IN ('DELIVERY_API_ACCEPTED','DELIVERY_ACCEPTED') AND EXISTS("
            "SELECT 1 FROM reports r JOIN outbox o ON o.report_id=r.id "
            "WHERE r.case_id=c.id AND o.state='API_ACCEPTED' AND o.receipt IS NOT NULL)) AS completed "
            "FROM cases c JOIN commercial_cases b ON b.case_id=c.id "
            "JOIN admissions a ON a.case_id=c.id WHERE b.bot=? AND c.created<=?", (bot, now))]
    route = Store(scope[1])
    with route.db() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='max_client_activity'").fetchone():
            raise Conflict("activity_unavailable")
        coverage = db.execute("SELECT started FROM max_activity_coverage WHERE id=1").fetchone()[0]
        history = [dict(row) for row in db.execute(
            "SELECT identity,MIN(occurred) AS first,MAX(occurred) AS last FROM max_client_activity "
            "WHERE occurred<=? GROUP BY identity", (now,))]
        events = [dict(row) for row in db.execute(
            "SELECT identity,occurred,launch FROM max_client_activity WHERE occurred>=? AND occurred<=?",
            (min(since, now - PERIODS["month"]), now))]
    first = {row["identity"]: row["first"] for row in history}
    last = {row["identity"]: row["last"] for row in history}
    by_identity = {}
    for group in companies:
        for member in group["members"]:
            ident = member["identity"]
            if ident:
                if ident in by_identity:
                    raise Conflict("crm_unavailable")
                by_identity[ident] = (group["id"], member["id"])
    unknown = sorted(set(first) - by_identity.keys())
    if unknown:
        companies = [*companies, {"id": "unlinked", "name": "Без привязки к CRM", "category": "unlinked",
                                  "members": [{"id": "max:" + ident, "name": "MAX " + ident, "identity": ident}
                                              for ident in unknown]}]
    selected_groups = [group for group in companies if (not company or group["id"] == company)
                       and (not category or group["category"] == category)]
    members = {(group["id"], member["id"]): member for group in selected_groups for member in group["members"]
               if not employee or employee == member["id"]}
    selected = {member["identity"] for member in members.values() if member["identity"]}
    periods = [set(), set(), set()]
    active = set()
    launches = {}
    interactions = defaultdict(int)
    buckets = defaultdict(lambda: [set(), 0, 0, 0])
    for event in events:
        ident, occurred = event["identity"], event["occurred"]
        if ident not in selected:
            continue
        for users, length in zip(periods, (PERIODS["day"], PERIODS["week"], PERIODS["month"])):
            if occurred >= now - length:
                users.add(ident)
        if occurred >= since:
            active.add(ident)
            interactions[ident] += 1
            point = buckets[int(occurred // 60) * 60]
            point[0].add(ident)
            point[1] += 1
            if event["launch"]:
                launches[ident] = min(launches.get(ident, occurred), occurred)
    started = defaultdict(int)
    completed = defaultdict(int)
    converted = set()
    cohort_done = 0
    case_users = set()
    for case in cases:
        pair = (case["company"], case["employee"])
        if pair not in members:
            continue
        ident = case["identity"]
        done = case["completed"]
        if case["created"] >= since:
            started[pair] += 1
            case_users.add(ident)
            buckets[int(case["created"] // 60) * 60][2] += 1
            if done is not None and done <= now:
                cohort_done += 1
        if done is not None and since <= done <= now:
            completed[pair] += 1
            buckets[int(done // 60) * 60][3] += 1
            if ident in launches and done >= launches[ident]:
                converted.add(ident)
    groups = []
    for group in selected_groups:
        rows = []
        for member in group["members"]:
            pair = group["id"], member["id"]
            if pair not in members:
                continue
            ident = member["identity"]
            rows.append({**member, "active": ident in active, "interactions": interactions[ident],
                         "started": started[pair], "completed": completed[pair], "last": last.get(ident)})
        if employee and not rows:
            continue
        groups.append({"id": group["id"], "name": group["name"], "category": group["category"],
                       "members": rows, "active": sum(row["active"] for row in rows),
                       "started": sum(row["started"] for row in rows), "completed": sum(row["completed"] for row in rows),
                       "last": max((row["last"] for row in rows if row["last"] is not None), default=None)})
    new = sum(first[ident] >= since for ident in active)
    started_total = sum(started.values())
    return {"since": since, "until": now, "coverage_since": coverage, "first_known": min(first.values(), default=None),
            "options": companies, "companies": groups,
            "series": [[minute, len(values[0]), *values[1:]] for minute, values in sorted(buckets.items())],
            "metrics": {"daily": len(periods[0]), "weekly": len(periods[1]), "monthly": len(periods[2]),
                        "active": len(active), "interactions": sum(interactions.values()), "new": new,
                        "returning": len(active) - new, "started": started_total, "completed": sum(completed.values()),
                        "average": round(started_total / len(active | case_users), 2) if active or case_users else None,
                        "conversion": rate(len(converted), len(launches)), "launch_users": len(launches),
                        "completion": rate(cohort_done, started_total)}}
