"""Install and resume single-recipient financial authority for the closed test."""

import argparse
from dataclasses import replace
import hashlib
import hmac
import json
import os
import re
import time
from pathlib import Path

from . import access, budget
from .private_files import private_read
from .provider import QwenConfig, strict_json
from .store import Conflict, Store, canonical


# Qwen4-Max ProxyAPI rates in microrubles per million tokens.
INPUT_RATE = 300_000_000
CACHED_INPUT_RATE = 15_000_000
OUTPUT_RATE = 900_000_000
STANDARD_AUTHORITY = "agro.v7.closed-e2e-authority/v1"
ITERATIVE_AUTHORITY = "agro.v7.closed-e2e-iterative-authority/v1"



def current_policy(db):
    row = db.execute("SELECT policy FROM closed_e2e_authority WHERE id=1").fetchone()
    if row is None:
        raise budget.FinancialHold("closed_e2e_authority_required")
    policy = budget.BudgetPolicy(**json.loads(row[0]))
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='closed_e2e_renewals'"
    ).fetchone():
        last = db.execute(
            "SELECT expires,template_sha256 FROM closed_e2e_renewals ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if last:
            policy = replace(policy, expires=last[0], evidence_expires=last[0], template_sha256=last[1])
    policy.validate()
    return policy


def _scope(db):
    row = db.execute(
        "SELECT bot,recipient,crm_origin,key_sha256 FROM closed_e2e_authority WHERE id=1"
    ).fetchone()
    if row is None:
        raise budget.FinancialHold("closed_e2e_authority_required")
    return row


def require_scope(db, *, case=None, config=None, recipient=None):
    bound = _scope(db)
    if recipient is not None and recipient != bound["recipient"]:
        raise budget.FinancialHold("closed_e2e_recipient_denied")
    if config is not None and not hmac.compare_digest(
        hashlib.sha256(config.api_key.encode()).hexdigest(), bound["key_sha256"]
    ):
        raise budget.FinancialHold("closed_e2e_key_mismatch")
    if case is not None:
        assigned = db.execute(
            "SELECT a.identity,c.bot FROM commercial_cases c "
            "JOIN admissions a USING(case_id) WHERE c.case_id=?", (case,)
        ).fetchone()
        if (not assigned or tuple(assigned) != (bound["recipient"], bound["bot"])
                or db.execute("SELECT COUNT(*) FROM cases").fetchone()[0] != 1):
            raise budget.FinancialHold("closed_e2e_case_denied")
    return bound


def require_route(store, route, origin, recipient):
    with store.db() as db:
        bound = require_scope(db, recipient=recipient)
    if (route["admission_mode"] != "allowlist" or route["v7_users"] != [bound["recipient"]]
            or route["bot"] != bound["bot"] or origin != bound["crm_origin"]
            or route["legacy_new_events"] or route["legacy_users"]):
        raise budget.FinancialHold("closed_e2e_route_denied")


def limit_new_case(store, db, recipient):
    policy = budget.policy_for(db)
    budget.require_worker_authority(store, db, policy, recipient=recipient)
    if policy.scope == "closed_e2e" and db.execute("SELECT 1 FROM cases LIMIT 1").fetchone():
        raise budget.FinancialHold("closed_e2e_case_limit")
    if policy.scope == "closed_pilot" and db.execute("SELECT count(*) FROM cases").fetchone()[0] >= budget.PILOT_CASES:
        raise budget.FinancialHold("closed_pilot_case_limit")


def _require_balance(config, policy, *, used, reserve=0):
    from .proxyapi_balance import inspect

    for delay in (0, 0.5, 1.0):
        if delay:
            time.sleep(delay)
        reading = inspect(config.api_key, timeout=3)
        debit = reading.get("used_micro")
        remaining = reading.get("remaining_micro")
        if (reading.get("source") != "authenticated_balance"
                or reading.get("limit_micro") != policy.global_micro
                or type(debit) is not int or type(remaining) is not int
                or not 0 <= debit <= used or remaining != policy.global_micro - debit
                or policy.global_micro - used < reserve):
            break
        if debit == used:
            return {"currency": "RUB", "billed_micro": used, "limit_micro": policy.global_micro}
        # A lower debit can be a delayed charge. GET polling never retries inference.
    raise budget.FinancialHold("closed_e2e_provider_budget_unconfirmed")


def priced_usage_micro(inputs, outputs, cached):
    return ((inputs - cached) * INPUT_RATE + cached * CACHED_INPUT_RATE
            + outputs * OUTPUT_RATE + 999_999) // 1_000_000


def _billed_micro(db, policy):
    rows = db.execute(
        "SELECT s.status,s.actual_micro,s.input_tokens,s.output_tokens,s.provider_id,m.document "
        "FROM dispatch_receipts d LEFT JOIN call_settlements s ON s.job_id=d.job_id "
        "LEFT JOIN provider_metadata m ON m.job_id=d.job_id"
    )
    total = 0
    ids = set()
    for status, estimate, input_tokens, output_tokens, provider_id, document in rows:
        if status != "REPORTED":
            raise budget.FinancialHold("unresolved_exposure")
        try:
            metadata = json.loads(document)
            reported = metadata["usage"]
            cached = reported.get("cached_input_tokens", 0)
            if (not provider_id or provider_id in ids or metadata["request_id"] != provider_id
                    or reported["input_tokens"] != input_tokens
                    or reported["output_tokens"] != output_tokens
                    or type(cached) is not int or not 0 <= cached <= input_tokens
                    or estimate != budget.cost(policy, input_tokens, output_tokens)):
                raise ValueError()
        except (ValueError, KeyError, TypeError, AttributeError):
            raise budget.FinancialHold("closed_e2e_usage_unconfirmed") from None
        ids.add(provider_id)
        # The full-rate settlement remains in the immutable local exposure ledger.
        total += priced_usage_micro(input_tokens, output_tokens, cached)
    return total


def verify_billing(store, config, *, before_dispatch=False):
    with store.db() as db:
        policy = budget.policy_for(db)
        if policy.scope not in budget.ISOLATED_SCOPES:
            raise budget.FinancialHold("isolated_authority_required")
        budget.require_worker_authority(store, db, policy, config=config)
        if (before_dispatch and policy.scope == "closed_pilot"
                and policy.expires <= store.now() + config.request_window_seconds + 5):
            raise budget.FinancialHold("pilot_lease_shorter_than_request")
        if (policy.input_rate, policy.output_rate) != (INPUT_RATE, OUTPUT_RATE):
            raise budget.FinancialHold("closed_e2e_tariff_mismatch")
        used = _billed_micro(db, policy)
    reserve = (
        budget.cost(policy, config.max_input_tokens, config.output_reservation_tokens)
        if before_dispatch else 0
    )
    return _require_balance(config, policy, used=used, reserve=reserve)


def _require_fresh_database(store, db):
    if tuple(db.execute("SELECT inference_hold,delivery_hold FROM controls").fetchone()) != (1, 1):
        raise budget.FinancialHold("activation_requires_both_holds")
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if tables.intersection(("public_beta_authority", "closed_e2e_authority", "closed_pilot_authority",
                            "commercial_runtime_scope")):
        raise budget.FinancialHold("closed_e2e_fresh_database_required")
    if any(db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() for table in (
        "budget_authority", "provider_calls", "cases", "max_events", "grants", "max_pilot_config"
    ) if table in tables) or ("completed_handoff_config" in tables and db.execute(
        "SELECT 1 FROM completed_handoff_config WHERE enabled=1"
    ).fetchone()):
        raise budget.FinancialHold("closed_e2e_fresh_database_required")
    if store.path.parent.stat().st_mode & 0o077 or store.path.stat().st_mode & 0o077:
        raise budget.FinancialHold("closed_e2e_private_database_required")


def install(store, path, approval_sha256, config):
    from .commercial import PRODUCTION_ORIGIN

    try:
        raw = private_read(Path(path), 16_000)
        if not hmac.compare_digest(hashlib.sha256(raw).hexdigest(), approval_sha256):
            raise budget.FinancialHold("approval_hash_mismatch")
        doc = strict_json(raw)
        if (set(doc) != {"schema", "policy", "bot", "recipient", "crm_origin", "key_sha256"}
                or doc["schema"] not in (STANDARD_AUTHORITY, ITERATIVE_AUTHORITY)):
            raise ValueError()
        scope = (access.identity(doc["bot"]), access.identity(doc["recipient"]),
                 doc["crm_origin"], doc["key_sha256"])
        if (not re.fullmatch(r"https://[a-z0-9.-]+", scope[2])
                or scope[2].rstrip(".") in (PRODUCTION_ORIGIN, "https://www.agroscan.pro")
                or not re.fullmatch(r"[a-f0-9]{64}", scope[3])):
            raise ValueError()
        policy = budget.BudgetPolicy(**doc["policy"])
    except (OSError, ValueError, TypeError, KeyError):
        raise budget.FinancialHold("closed_e2e_private_authority_required") from None
    config.require_live_profile()
    policy.validate()
    iterative = policy.budget_id == budget.ITERATIVE_E2E_BUDGET_ID
    if iterative != (doc["schema"] == ITERATIVE_AUTHORITY):
        raise budget.FinancialHold("closed_e2e_authority_version_mismatch")
    if (policy.scope != "closed_e2e" or policy.database_path != str(store.path)
            or policy.config_hash != config.digest or policy.template_sha256 != budget.template_digest()
            or (policy.input_rate, policy.output_rate) != (INPUT_RATE, OUTPUT_RATE)
            or not store.now() < policy.expires <= policy.evidence_expires <= store.now() + 3600
            or not hmac.compare_digest(hashlib.sha256(config.api_key.encode()).hexdigest(), scope[3])):
        raise budget.FinancialHold("closed_e2e_authority_mismatch")
    with store.db() as db:
        _require_fresh_database(store, db)
    reserve = budget.cost(policy, config.max_input_tokens, config.output_reservation_tokens)
    if (reserve > policy.request_micro
            or reserve * policy.max_calls > min(policy.daily_micro, policy.case_micro)):
        raise budget.FinancialHold("closed_e2e_reserve_exceeds_limit")
    _require_balance(config, policy, used=0, reserve=reserve * policy.max_calls)
    with store.db(write=True) as db:
        _require_fresh_database(store, db)
        if policy.expires <= store.now():
            raise budget.FinancialHold("expired_authority")
        db.execute(
            "CREATE TABLE closed_e2e_authority(id INTEGER PRIMARY KEY CHECK(id=1), "
            "policy TEXT NOT NULL, bot TEXT NOT NULL, recipient TEXT NOT NULL, "
            "crm_origin TEXT NOT NULL, key_sha256 TEXT NOT NULL)"
        )
        db.execute("INSERT INTO closed_e2e_authority VALUES(1,?,?,?,?,?)", (canonical(doc["policy"]), *scope))
        for verb in ("UPDATE", "DELETE"):
            db.execute(
                f"CREATE TRIGGER closed_e2e_authority_no_{verb.lower()} BEFORE {verb} "
                "ON closed_e2e_authority BEGIN SELECT RAISE(ABORT,'immutable'); END"
            )


def _resume_snapshot(store, db, case, config, previous_template):
    if tuple(db.execute("SELECT inference_hold,delivery_hold FROM controls").fetchone()) != (1, 1):
        raise budget.FinancialHold("activation_requires_both_holds")
    policy = budget.policy_for(db)
    if (policy.scope != "closed_e2e" or policy.database_path != str(store.path)
            or policy.config_hash != config.digest or policy.template_sha256 != previous_template
            or (policy.input_rate, policy.output_rate) != (INPUT_RATE, OUTPUT_RATE)):
        raise budget.FinancialHold("closed_e2e_resume_scope_mismatch")
    if policy.expires > store.now():
        raise budget.FinancialHold("closed_e2e_authority_still_active")
    require_scope(db, case=case, config=config)
    row = db.execute(
        "SELECT c.state,cc.charged FROM cases c JOIN commercial_cases cc ON cc.case_id=c.id WHERE c.id=?",
        (case,),
    ).fetchone()
    if (row[0] not in ("QUALITY_CLARIFY", "QUALITY_PAUSED", "QUALITY_INPUT_RECEIVED") or row[1] != 1
            or db.execute("SELECT 1 FROM reports WHERE case_id=?", (case,)).fetchone()
            or db.execute("SELECT 1 FROM jobs WHERE state='RUNNING'").fetchone()):
        raise budget.FinancialHold("closed_e2e_case_not_resumable")
    if db.execute(
        "SELECT 1 FROM provider_calls c JOIN jobs j ON j.id=c.job_id "
        "LEFT JOIN dispatch_receipts d ON d.job_id=c.job_id "
        "WHERE j.case_id!=? OR d.job_id IS NULL OR c.request_hash!=d.request_hash LIMIT 1", (case,),
    ).fetchone():
        raise budget.FinancialHold("unresolved_exposure")
    used = _billed_micro(db, policy)
    calls = db.execute("SELECT count(*) FROM dispatch_receipts").fetchone()[0]
    remaining = policy.max_calls - calls
    if remaining < 0:
        raise budget.FinancialHold("case_call_limit")
    reserve = budget.round_capacity(db, policy, config, case, remaining, store.now()) if remaining else 0
    return policy, used, calls, remaining * reserve


def resume(store, case, config, *, seconds, previous_template):
    """Append a fresh time limit to the same charged case and reconcile its existing ledger."""
    if type(seconds) is not int or not 1 <= seconds <= 3600:
        raise budget.FinancialHold("invalid_closed_e2e_resume_duration")
    config.require_live_profile()
    with store.db(write=True) as db:
        snapshot = _resume_snapshot(store, db, case, config, previous_template)
    policy, billed, calls, reserve = snapshot
    reading = _require_balance(config, policy, used=billed, reserve=reserve)
    with store.db(write=True) as db:
        if _resume_snapshot(store, db, case, config, previous_template) != snapshot:
            raise budget.FinancialHold("closed_e2e_resume_state_changed")
        now = int(store.now())
        db.execute(
            "CREATE TABLE IF NOT EXISTS closed_e2e_renewals("
            "id INTEGER PRIMARY KEY, case_id TEXT NOT NULL REFERENCES cases(id), "
            "expires INTEGER NOT NULL, template_sha256 TEXT NOT NULL, prior_expires INTEGER NOT NULL UNIQUE, "
            "prior_template_sha256 TEXT NOT NULL, billed_micro INTEGER NOT NULL, calls INTEGER NOT NULL, "
            "created INTEGER NOT NULL)"
        )
        for verb in ("UPDATE", "DELETE"):
            db.execute(
                f"CREATE TRIGGER IF NOT EXISTS closed_e2e_renewals_no_{verb.lower()} BEFORE {verb} "
                "ON closed_e2e_renewals BEGIN SELECT RAISE(ABORT,'immutable'); END"
            )
        db.execute(
            "INSERT INTO closed_e2e_renewals(case_id,expires,template_sha256,prior_expires,"
            "prior_template_sha256,billed_micro,calls,created) VALUES(?,?,?,?,?,?,?,?)",
            (case, now + seconds, budget.template_digest(), policy.expires, previous_template, billed, calls, now),
        )
    return {**reading, "remaining_calls": policy.max_calls - calls, "expires": now + seconds}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--authority")
    mode.add_argument("--resume-case")
    parser.add_argument("--approval-sha256")
    parser.add_argument("--previous-template-sha256")
    parser.add_argument("--seconds", type=int)
    args = parser.parse_args()
    from .service import worker_config

    try:
        if args.resume_case:
            if not args.previous_template_sha256 or args.seconds is None or args.approval_sha256:
                parser.error("Resume requires --previous-template-sha256 and --seconds.")
            receipt = resume(Store(args.db), args.resume_case, worker_config(), seconds=args.seconds,
                             previous_template=args.previous_template_sha256)
            print(canonical(receipt))
        else:
            if not args.approval_sha256 or args.previous_template_sha256 or args.seconds is not None:
                parser.error("Installation requires --approval-sha256.")
            install(Store(args.db), args.authority, args.approval_sha256, worker_config())
            print("Closed E2E authority installed; both HOLD remain enabled.")
    except (Conflict, ValueError):
        parser.exit(2, "Closed E2E authority could not be applied. HOLD remains in effect.\n")


if __name__ == "__main__":
    main()
