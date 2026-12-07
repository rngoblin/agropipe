"""A seven-day invitation-only authority for a dedicated CRM and ProxyAPI key."""

import argparse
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


def _authority(db):
    row = db.execute("SELECT * FROM closed_pilot_authority WHERE id=1").fetchone()
    if not row:
        raise budget.FinancialHold("closed_pilot_authority_required")
    return row


def current_policy(db):
    policy = budget.BudgetPolicy(**json.loads(_authority(db)["policy"]))
    policy.validate()
    return policy


def _key_digest(config):
    return hashlib.sha256(config.api_key.encode()).hexdigest()


def require_scope(db, *, case=None, config=None, recipient=None):
    authority = _authority(db)
    members = json.loads(authority["members"])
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
    if (route["admission_mode"] != "allowlist" or route["legacy_new_events"] or route["legacy_users"]
            or sorted(route["v7_users"]) != sorted(json.loads(authority["members"]))
            or route["bot"] != authority["bot"] or origin != authority["crm_origin"]):
        raise budget.FinancialHold("closed_pilot_route_denied")


def require_member(store, recipient, company):
    with store.db() as db:
        authority = require_scope(db, recipient=recipient)
        if json.loads(authority["members"])[recipient] != company:
            raise budget.FinancialHold("crm_access_denied")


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
        members = {access.identity(user): reference(company) for user, company in doc["members"].items()}
        if not 1 <= len(members) <= 30 or not 1 <= len(set(members.values())) <= 3:
            raise ValueError()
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
    operation.add_argument("--status", action="store_true")
    operation.add_argument("--stop", action="store_true")
    parser.add_argument("--approval-sha256")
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
        parser.error("--approval-sha256 is required with --approval-file")
    install(store, args.approval_file, args.approval_sha256, worker_config())
    print("CLOSED_PILOT_AUTHORITY_INSTALLED_HOLD_HOLD")


if __name__ == "__main__":
    main()
