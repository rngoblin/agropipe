"""A seven-day invitation-only authority for a dedicated CRM and ProxyAPI key."""

import argparse
from dataclasses import replace
import hashlib
import hmac
import json
import re

from . import access, budget, closed_e2e
from .commercial import PRODUCTION_ORIGIN, reference
from .private_files import private_read
from .provider import strict_json
from .store import Store, canonical


VERSION = "agro.v7.closed-pilot-authority/v1"
DURATION = 7 * 86400
MAX_COMPANIES = 4


def _authority(db):
    row = db.execute("SELECT * FROM closed_pilot_authority WHERE id=1").fetchone()
    if not row:
        raise budget.FinancialHold("closed_pilot_authority_required")
    return row


def current_policy(db):
    policy = budget.BudgetPolicy(**json.loads(_authority(db)["policy"]))
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='closed_pilot_revisions' AND type='table'").fetchone():
        row = db.execute("SELECT template_sha256 FROM closed_pilot_revisions ORDER BY id DESC LIMIT 1").fetchone()
        if row:
            policy = replace(policy, template_sha256=row[0])
    policy.validate()
    return policy


def _key_digest(config):
    return hashlib.sha256(config.api_key.encode()).hexdigest()


def _validate_members(value):
    if not isinstance(value, dict):
        raise ValueError("invalid_pilot_members")
    members = {access.identity(user): reference(company) for user, company in value.items()}
    if not 1 <= len(members) <= 30 or not 1 <= len(set(members.values())) <= MAX_COMPANIES:
        raise ValueError("pilot_roster_limit")
    return members


def members_for(db, authority=None):
    if authority is None:
        authority = _authority(db)
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='closed_pilot_roster' AND type='table'").fetchone():
        last = db.execute("SELECT members FROM closed_pilot_roster ORDER BY id DESC LIMIT 1").fetchone()
        if last:
            return _validate_members(json.loads(last[0]))
    return _validate_members(json.loads(authority["members"]))


def require_scope(db, *, case=None, config=None, recipient=None):
    authority = _authority(db)
    members = members_for(db, authority)
    if recipient is not None and recipient not in members:
        raise budget.FinancialHold("closed_pilot_recipient_denied")
    if config is not None and not hmac.compare_digest(_key_digest(config), authority["key_sha256"]):
        raise budget.FinancialHold("closed_pilot_key_mismatch")
    if case is not None:
        binding = db.execute("SELECT a.identity,c.company,c.bot FROM commercial_cases c "
                             "JOIN admissions a USING(case_id) WHERE c.case_id=?", (case,)).fetchone()
        if (not binding or binding["bot"] != authority["bot"]
                or binding["company"] != members.get(binding["identity"])
                or (recipient is not None and recipient != binding["identity"])):
            raise budget.FinancialHold("closed_pilot_case_denied")
    return authority


def require_route(store, route, origin):
    with store.db() as db:
        authority = _authority(db)
        members = members_for(db, authority)
    if (route["admission_mode"] != "allowlist" or route["legacy_new_events"] or route["legacy_users"]
            or sorted(route["v7_users"]) != sorted(members)
            or route["bot"] != authority["bot"] or origin != authority["crm_origin"]):
        raise budget.FinancialHold("closed_pilot_route_denied")


def require_member(store, recipient, company):
    with store.db() as db:
        authority = require_scope(db, recipient=recipient)
        if members_for(db, authority)[recipient] != company:
            raise budget.FinancialHold("crm_access_denied")


def upgrade_snapshot(store, db):
    """An OBSERVING checkpoint and its knowledge must finish under the same release."""
    if tuple(db.execute("SELECT inference_hold,delivery_hold FROM controls").fetchone()) != (1, 1):
        raise budget.FinancialHold("activation_requires_both_holds")
    if any(db.execute(query).fetchone() for query in (
        "SELECT 1 FROM jobs WHERE state='RUNNING' OR (state='READY' AND stage IN ('REASONING','VALIDATING')) LIMIT 1",
        "SELECT 1 FROM outbox WHERE state IN ('SENDING','UNKNOWN') LIMIT 1",
        "SELECT 1 FROM max_events WHERE state IN ('RUNNING','ATTACHMENT_NOTICE_UNKNOWN') LIMIT 1",
    )):
        raise budget.FinancialHold("pilot_upgrade_work_in_flight_or_unresolved")
    from .unsubmitted import voided_jobs
    voided = voided_jobs(db)
    if any(row[0] not in voided for row in db.execute(
            "SELECT p.job_id FROM provider_calls p LEFT JOIN call_settlements s ON s.job_id=p.job_id "
            "WHERE s.job_id IS NULL OR s.status!='REPORTED'")):
        raise budget.FinancialHold("pilot_upgrade_work_in_flight_or_unresolved")
    policy = current_policy(db)
    if policy.expires <= store.now() or policy.database_path != str(store.path):
        raise budget.FinancialHold("pilot_upgrade_authority_scope")
    billed = closed_e2e._billed_micro(db, policy)
    calls = db.execute("SELECT count(*) FROM dispatch_receipts").fetchone()[0]
    return policy, billed, calls


def rebind_revision(store, actor, config, *, previous_template, release, rollback=False):
    """Bind the existing pilot to the locally installed code without changing authority terms."""
    from .lifecycle import audit

    actor.require("admin")
    if not re.fullmatch(r"[a-f0-9]{64}", previous_template) or not re.fullmatch(r"[a-f0-9]{40}", release):
        raise budget.FinancialHold("invalid_pilot_revision")
    config.require_live_profile()
    destination = budget.template_digest()
    with store.db(write=True) as db:
        snapshot = upgrade_snapshot(store, db)
        policy, billed, calls = snapshot
        require_scope(db, config=config)
        candidate = destination
        if rollback:
            if policy.template_sha256 != candidate:
                raise budget.FinancialHold("pilot_upgrade_authority_scope")
            row = db.execute("SELECT previous_template FROM closed_pilot_revisions ORDER BY id DESC LIMIT 1").fetchone()
            if not row or row[0] != previous_template:
                raise budget.FinancialHold("pilot_upgrade_authority_scope")
            destination, previous_template = previous_template, candidate
        if policy.config_hash != config.digest or policy.template_sha256 != previous_template:
            raise budget.FinancialHold("pilot_upgrade_authority_scope")
    reading = closed_e2e._require_balance(config, policy, used=billed)
    with store.db(write=True) as db:
        if upgrade_snapshot(store, db) != snapshot:
            raise budget.FinancialHold("pilot_upgrade_state_changed")
        if destination != previous_template:
            db.execute("CREATE TABLE IF NOT EXISTS closed_pilot_revisions("
                       "id INTEGER PRIMARY KEY,release TEXT NOT NULL,previous_template TEXT NOT NULL,"
                       "template_sha256 TEXT NOT NULL,billed_micro INTEGER NOT NULL,calls INTEGER NOT NULL,"
                       "created REAL NOT NULL)")
            for verb in ("UPDATE", "DELETE"):
                db.execute(f"CREATE TRIGGER IF NOT EXISTS closed_pilot_revisions_no_{verb.lower()} "
                           f"BEFORE {verb} ON closed_pilot_revisions BEGIN SELECT RAISE(ABORT,'immutable'); END")
            db.execute("INSERT INTO closed_pilot_revisions(release,previous_template,template_sha256,billed_micro,calls,created) "
                       "VALUES(?,?,?,?,?,?)", (release, previous_template, destination, billed, calls, store.now()))
            audit(store, db, actor, "CLOSED_PILOT_REVISION_REBOUND", release)
    return {**reading, "calls": calls, "expires": policy.expires, "template_sha256": destination}


def extend_roster(store, actor, path, approval_sha256, crm_profile):
    """Append approved, CRM-bound participants without granting new money or time."""
    from .commercial import CRM
    from .lifecycle import audit

    actor.require("admin")
    try:
        raw = private_read(path, 16_000)
        if not hmac.compare_digest(hashlib.sha256(raw).hexdigest(), approval_sha256):
            raise budget.FinancialHold("approval_hash_mismatch")
        additions = _validate_members(strict_json(raw))
    except (OSError, ValueError, TypeError):
        raise budget.FinancialHold("invalid_pilot_members") from None

    with store.db() as db:
        authority = _authority(db)
        policy = current_policy(db)
        budget.require_worker_authority(store, db, policy)
    crm = CRM.from_profile(crm_profile, allowed_origin=authority["crm_origin"])
    if any(crm.resolve(authority["bot"], user, store.now()).company != company
           for user, company in additions.items()):
        raise budget.FinancialHold("crm_access_denied")

    with store.db(write=True) as db:
        if tuple(db.execute("SELECT inference_hold,delivery_hold FROM controls").fetchone()) != (1, 1):
            raise budget.FinancialHold("activation_requires_both_holds")
        budget.require_worker_authority(store, db, policy)
        previous = members_for(db)
        if any(user in previous and previous[user] != additions[user] for user in additions):
            raise budget.FinancialHold("closed_pilot_recipient_rebind_denied")
        try:
            approved = _validate_members({**previous, **additions})
        except ValueError:
            raise budget.FinancialHold("pilot_roster_limit") from None
        if approved == previous:
            return approved
        db.execute("CREATE TABLE IF NOT EXISTS closed_pilot_roster(id INTEGER PRIMARY KEY,"
                   "members TEXT NOT NULL,approval_sha256 TEXT NOT NULL,created REAL NOT NULL)")
        for verb in ("UPDATE", "DELETE"):
            db.execute(f"CREATE TRIGGER IF NOT EXISTS closed_pilot_roster_no_{verb.lower()} BEFORE {verb} "
                       "ON closed_pilot_roster BEGIN SELECT RAISE(ABORT,'immutable'); END")
        db.execute("INSERT INTO closed_pilot_roster(members,approval_sha256,created) VALUES(?,?,?)",
                   (canonical(approved), approval_sha256, store.now()))
        audit(store, db, actor, "CLOSED_PILOT_ROSTER_EXTENDED", approval_sha256)
        return approved


def install(store, path, approval_sha256, config):
    """Install exactly the approved roster and budget while both holds are set."""
    try:
        raw = private_read(path, 16_000)
        if not hmac.compare_digest(hashlib.sha256(raw).hexdigest(), approval_sha256):
            raise budget.FinancialHold("approval_hash_mismatch")
        doc = strict_json(raw)
        if (set(doc) != {"schema", "policy", "bot", "members", "crm_origin", "key_sha256"}
                or doc["schema"] != VERSION or not isinstance(doc["members"], dict)):
            raise ValueError()
        members = _validate_members(doc["members"])
        bot, origin, key = access.identity(doc["bot"]), doc["crm_origin"], doc["key_sha256"]
        if (not re.fullmatch(r"https://[a-z0-9.-]+", origin)
                or origin.rstrip(".") in (PRODUCTION_ORIGIN, "https://www.agroscan.pro")
                or not re.fullmatch(r"[a-f0-9]{64}", key)):
            raise ValueError()
        policy = budget.BudgetPolicy(**doc["policy"])
    except (OSError, ValueError, TypeError, KeyError):
        raise budget.FinancialHold("closed_pilot_private_authority_required") from None

    config.require_live_profile()
    policy.validate()
    if (policy.scope != "closed_pilot" or policy.database_path != str(store.path)
            or policy.config_hash != config.digest or policy.template_sha256 != budget.template_digest()
            or (policy.input_rate, policy.output_rate) != (closed_e2e.INPUT_RATE, closed_e2e.OUTPUT_RATE)
            or not store.now() < policy.expires == policy.evidence_expires <= store.now() + DURATION
            or not hmac.compare_digest(_key_digest(config), key)):
        raise budget.FinancialHold("closed_pilot_authority_mismatch")

    with store.db() as db:
        closed_e2e._require_fresh_database(store, db)
    reserve = budget.cost(policy, config.max_input_tokens, config.output_reservation_tokens)
    if (reserve > policy.request_micro
            or reserve * policy.max_calls > min(policy.daily_micro, policy.case_micro)
            or reserve * policy.max_calls * budget.PILOT_CASES > policy.global_micro):
        raise budget.FinancialHold("closed_pilot_reserve_exceeds_limit")
    closed_e2e._require_balance(config, policy, used=0, reserve=reserve * policy.max_calls * budget.PILOT_CASES)
    with store.db(write=True) as db:
        closed_e2e._require_fresh_database(store, db)
        if policy.expires <= store.now():
            raise budget.FinancialHold("expired_authority")
        db.execute("CREATE TABLE closed_pilot_authority(id INTEGER PRIMARY KEY CHECK(id=1),"
                   "policy TEXT NOT NULL,bot TEXT NOT NULL,members TEXT NOT NULL,"
                   "crm_origin TEXT NOT NULL,key_sha256 TEXT NOT NULL)")
        db.execute("INSERT INTO closed_pilot_authority VALUES(1,?,?,?,?,?)",
                   (canonical(doc["policy"]), bot, canonical(members), origin, key))
        for verb in ("UPDATE", "DELETE"):
            db.execute(f"CREATE TRIGGER closed_pilot_authority_no_{verb.lower()} BEFORE {verb} "
                       "ON closed_pilot_authority BEGIN SELECT RAISE(ABORT,'immutable'); END")


def main():
    from .service import worker_config
    from .lifecycle import Actor, audit

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True)
    operation = parser.add_mutually_exclusive_group(required=True)
    operation.add_argument("--approval-file")
    operation.add_argument("--add-members")
    operation.add_argument("--status", action="store_true")
    operation.add_argument("--stop", action="store_true")
    parser.add_argument("--approval-sha256")
    parser.add_argument("--crm-profile")
    args = parser.parse_args()
    store = Store(args.db)
    if args.stop:
        with store.db(write=True) as db:
            _authority(db)
            db.execute("UPDATE controls SET inference_hold=1,delivery_hold=1 WHERE id=1")
            audit(store, db, Actor("pilot-operator", "admin"), "PILOT_STOP", "both holds")
        print("CLOSED_PILOT_HOLD_HOLD")
        return
    if args.status:
        with store.db() as db:
            policy = current_policy(db)
            try:
                billed = closed_e2e._billed_micro(db, policy)
            except budget.FinancialHold:
                billed = None
            counts = dict(db.execute("SELECT state,count(*) FROM cases GROUP BY state"))
            charged = db.execute("SELECT count(*) FROM commercial_cases WHERE charged=1").fetchone()[0]
            controls = dict(db.execute("SELECT inference_hold,delivery_hold FROM controls").fetchone())
        print(canonical(dict(budget.summary(store), case_states=counts, charged_cases=charged,
                             ledger_billed_micro=billed, controls=controls)))
        return
    if args.approval_sha256 is None:
        parser.error("--approval-sha256 is required for approval files")
    if args.add_members:
        if args.crm_profile is None:
            parser.error("--crm-profile is required to add members")
        roster = extend_roster(store, Actor("pilot-operator", "admin"), args.add_members,
                               args.approval_sha256, args.crm_profile)
        print("CLOSED_PILOT_ROSTER_HOLD_HOLD", len(roster), len(set(roster.values())))
        return
    install(store, args.approval_file, args.approval_sha256, worker_config())
    print("CLOSED_PILOT_AUTHORITY_INSTALLED_HOLD_HOLD")


if __name__ == "__main__":
    main()
