"""Provision MAX routing from authenticated Dashboard changes to the existing CRM."""

import hashlib
import sqlite3

from . import access, budget, closed_pilot, lifecycle
from .store import Conflict, canonical


ACCESS_WRITES = frozenset(("company_access", "employee", "employee_access",
                          "grant_trial", "confirm_payment", "update_allowance", "provision_phone"))


def contains(db, user, company=None):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='dashboard_routes'").fetchone():
        return False
    row = db.execute("SELECT company FROM dashboard_routes WHERE identity=?", (user,)).fetchone()
    return row is not None and (company is None or row["company"] == company)


def publish(ledger, user, company):
    with ledger.db(write=True) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS dashboard_routes(identity TEXT PRIMARY KEY,company TEXT NOT NULL)"
        )
        for verb in ("UPDATE", "DELETE"):
            db.execute(f"CREATE TRIGGER IF NOT EXISTS dashboard_routes_no_{verb.lower()} "
                       f"BEFORE {verb} ON dashboard_routes BEGIN SELECT RAISE(ABORT,'immutable'); END")
        db.execute("INSERT OR IGNORE INTO dashboard_routes VALUES(?,?)", (user, company))
        if tuple(db.execute("SELECT company FROM dashboard_routes WHERE identity=?", (user,)).fetchone()) != (company,):
            raise Conflict("closed_pilot_recipient_rebind_denied")


def _enroll(store, profile, actor, company, user, reference):
    with store.db() as db:
        access.require_active(db, user)
        previous = closed_pilot.members_for(db)
        if user in previous:
            return "routed" if previous[user] == company else "binding_conflict"
    try:
        entitlement = profile.crm.resolve(profile.bot, user, store.now())
    except Conflict as exc:
        if str(exc) == "crm_access_denied":
            return "awaiting_entitlement"
        raise
    if entitlement.company != company:
        return "binding_conflict"
    if not entitlement.can_start:
        return "quota_exhausted"

    # Check before publishing any route. The runtime rechecks rights and budget on every event.
    if budget.summary(store)["live_hold"]:
        return "financial_hold"
    with store.db(write=True) as db:
        access.require_active(db, user)
        policy = closed_pilot.current_policy(db)
        budget.require_worker_authority(store, db, policy)
        if policy.expires <= store.now() or any(
            db.execute("SELECT inference_hold,delivery_hold FROM controls").fetchone()
        ):
            return "financial_hold"
        if entitlement.expires is not None and entitlement.expires <= store.now():
            return "awaiting_entitlement"
        previous = closed_pilot.members_for(db)
        if user in previous:
            return "routed" if previous[user] == company else "binding_conflict"
        try:
            members = closed_pilot._validate_members({**previous, user: company})
        except ValueError:
            return "capacity_reached"

        # Publish while holding the runtime write lock. If the second commit fails, MAX
        # ownership stays with V7, which rejects processing until the audited retry succeeds.
        publish(profile.ledger, user, company)
        db.execute("CREATE TABLE IF NOT EXISTS closed_pilot_roster(id INTEGER PRIMARY KEY,"
                   "members TEXT NOT NULL,approval_sha256 TEXT NOT NULL,created REAL NOT NULL)")
        for verb in ("UPDATE", "DELETE"):
            db.execute(f"CREATE TRIGGER IF NOT EXISTS closed_pilot_roster_no_{verb.lower()} BEFORE {verb} "
                       "ON closed_pilot_roster BEGIN SELECT RAISE(ABORT,'immutable'); END")
        proof = hashlib.sha256(canonical([actor.name, reference, company, user]).encode()).hexdigest()
        db.execute("INSERT INTO closed_pilot_roster(members,approval_sha256,created) VALUES(?,?,?)",
                   (canonical(members), proof, store.now()))
        lifecycle.audit(store, db, actor, "DASHBOARD_MAX_ACCESS_GRANTED", proof)
    return "routed"


def reconcile(store, profile, actor, directory, reference):
    actor.require("admin")
    if not profile.dashboard_admission or profile.store_path != store.path:
        raise Conflict("dashboard_admission_scope_required")
    company = directory["company"]
    results = {}
    if company.get("enabled") not in (True, 1, "1"):
        return results
    for member in directory["members"]:
        user = member.get("max_user")
        if not user or member.get("active") not in (True, 1, "1"):
            continue
        try:
            results[user] = _enroll(store, profile, actor, str(company["id"]), user, reference)
        except budget.FinancialHold:
            results[user] = "financial_hold"
        except (OSError, sqlite3.Error):
            results[user] = "route_unavailable"
        except Conflict as exc:
            results[user] = {
                "client_blocked": "local_block",
                "closed_pilot_recipient_rebind_denied": "binding_conflict",
            }.get(str(exc), "route_unavailable")
    return results


def phone_route_company(store, profile, user):
    with store.db() as db:
        roster_company = closed_pilot.members_for(db).get(user)
    with profile.ledger.db() as db:
        if not contains(db, user):
            return roster_company
        company = db.execute("SELECT company FROM dashboard_routes WHERE identity=?", (user,)).fetchone()[0]
    if roster_company not in (None, company):
        raise Conflict("closed_pilot_recipient_rebind_denied")
    return company


def admit_phone_route(store, profile, user, company, event_key):
    # Hold the V7 route even if admission is deferred. Subsequent MAX messages
    # must not create parallel legacy cases while tariff or budget is unavailable.
    publish(profile.ledger, user, company)
    try:
        return _enroll(store, profile, lifecycle.Actor("max_phone", "admin"), company, user, event_key)
    except budget.FinancialHold:
        return "financial_hold"
