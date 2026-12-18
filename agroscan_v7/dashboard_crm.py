"""Administrative commands to the existing CRM and projections of the V7 ledger."""

import json
import re
import sqlite3

from . import access, budget, closed_e2e, closed_pilot, commercial, proxyapi_balance, unsubmitted_evidence
from .closed_e2e import INPUT_RATE, OUTPUT_RATE, priced_usage_micro
from .store import Conflict

READ_FIELDS = {
    "directory": (set(), {"after", "query"}),
    "company": ({"company"}, {"before"}),
    "metrics": (set(), set()),
}
WRITE_FIELDS = {
    "create_company": ({"company_name", "name"}, {"email", "phone", "category"}),
    "update_company": ({"company", "company_name", "name"}, {"email", "phone"}),
    "company_category": ({"company", "category"}, set()),
    "archive_company": ({"company"}, set()),
    "restore_company": ({"company"}, set()),
    "company_access": ({"company", "enabled"}, set()),
    "employee": ({"company", "name"}, {"employee", "email", "phone", "max_user", "technical"}),
    "employee_access": ({"company", "employee", "enabled"}, set()),
    "provision_phone": ({"company", "name", "phone", "kind"}, {"plan", "quota", "expires_at", "reference"}),
    "grant_trial": ({"company", "plan", "quota", "expires_at"}, set()),
    "assign_plan": ({"company", "plan", "reference"}, {"renewal"}),
    "confirm_payment": ({"company", "payment", "received"}, set()),
    "update_allowance": ({"company", "payment", "quota", "expires_at"}, set()),
}


class Management(commercial.CRM):
    path = "/api/agroscan-admin-v1.php"
    schema = "agro.v7.crm-admin/v1"

    def request(self, actor, bot, value):
        actor.require("admin")
        action = value.get("action") if isinstance(value, dict) else None
        if not isinstance(action, str) or action not in READ_FIELDS.keys() | WRITE_FIELDS.keys():
            raise Conflict("invalid_management_action")
        write = action in WRITE_FIELDS
        required, optional = (WRITE_FIELDS if write else READ_FIELDS)[action]
        required = required | {"action"} | ({"request_id"} if write else set())
        if not required <= value.keys() <= required | optional:
            raise Conflict("invalid_management_fields")
        if write and (not isinstance(value["request_id"], str)
                      or not re.fullmatch(r"[a-f0-9]{32}", value["request_id"])):
            raise Conflict("invalid_request_id")
        return self._exchange("POST", "", {**value, "bot": access.identity(bot), "actor": actor.name},
                              reply_limit=512_000)


def member_routes(db, policy, now, company, members, *, pending=None, financial_hold=False, entitlement=None):
    """Show route membership and any obstacle to initial admission."""
    pending = pending or {}
    entitlement = entitlement or {}
    roster = closed_pilot.members_for(db) if policy.scope == "closed_pilot" else None
    result = []
    for member in members:
        identity = member.get("max_user")
        status = "crm_configured"
        if company.get("enabled") not in (True, 1, "1") or member.get("active") not in (True, 1, "1"):
            status = "crm_disabled"
        elif not identity:
            status = "awaiting_phone" if member.get("phone_claimable") in (True, 1, "1") else "no_max"
        else:
            try:
                access.require_active(db, identity)
            except Conflict:
                status = "local_block"
            else:
                if roster is not None:
                    if roster.get(identity) != str(company["id"]):
                        if (entitlement.get("remaining") == 0 and not entitlement.get("unlimited")
                                and member.get("technical") not in (True, 1, "1")):
                            status = "quota_exhausted"
                        else:
                            status = pending.get(identity, "financial_hold" if financial_hold else "not_routed")
                    elif policy.expires <= now:
                        status = "expired"
                    elif financial_hold:
                        status = "financial_hold"
                    else:
                        status = "routed"
        result.append({**member, "v7_route": status})
    return result


def quota_history(db, company, bot, crm):
    """Use authoritative CRM debits where available, without inferring legacy entries."""
    if isinstance(crm.get("quota_debits"), list):
        return {"source": "crm", "entries": crm["quota_debits"],
                "truncated": bool(crm.get("quota_debits_truncated"))}
    has_receipts = db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='commercial_charge_receipts' AND type='table'"
    ).fetchone()
    receipt_join = "LEFT JOIN commercial_charge_receipts r ON r.case_id=c.id" if has_receipts else ""
    receipt_date = "r.confirmed_at" if has_receipts else "NULL"
    entries = [dict(row) for row in db.execute(
        f"SELECT c.id AS v7_case, b.remote_id AS crm_case, c.created AS case_created, "
        f"{receipt_date} AS confirmed_at "
        f"FROM commercial_cases b JOIN cases c ON c.id=b.case_id {receipt_join} "
        "WHERE b.company=? AND b.bot=? AND b.charged=1 AND b.remote_id IS NOT NULL "
        "ORDER BY coalesce(confirmed_at,c.created) DESC LIMIT 101",
        (company, bot),
    )]
    return {"source": "v7_acknowledgements", "entries": entries[:100], "truncated": len(entries) > 100}


def _cost_fields():
    return {"confirmed_micro": 0, "reported_unreconciled_micro": 0, "reserved_micro": 0,
            "unknown_micro": 0, "confirmed_calls": 0, "unreconciled_calls": 0, "voided_calls": 0}


def _provider_cost(row):
    """Price a matched receipt using the existing ProxyAPI billing contract."""
    try:
        if row["pricing_version"] != "proxyapi-qwen4-max-rub":
            return None
        metadata = json.loads(row["document"])
        usage = metadata["usage"]
        inputs, outputs = usage["input_tokens"], usage["output_tokens"]
        cached = usage.get("cached_input_tokens", 0)
        if (any(type(n) is not int or n < 0 for n in (inputs, outputs, cached)) or cached > inputs
                or (inputs, outputs) != (row["input_tokens"], row["output_tokens"])
                or not row["provider_id"] or metadata["request_id"] != row["provider_id"]
                or metadata["reported_model"] != "qwen/qwen4-max"
                or row["actual_micro"] != budget.token_cost(INPUT_RATE, OUTPUT_RATE, inputs, outputs)):
            return None
        return priced_usage_micro(inputs, outputs, cached)
    except (ValueError, KeyError, TypeError):
        return None


def financial_view(store, *, balance=None, company=None, case=None):
    """Case ownership comes from the immutable CRM binding, never from a browser ID."""
    with store.db() as db:
        policy = budget.policy_for(db)
        rows = [dict(row) for row in db.execute(
            "SELECT j.id AS job_id,j.case_id,b.company,c.scope,c.pricing_version,c.reserved_micro,s.status,s.actual_micro,"
            "s.provider_id,s.input_tokens,s.output_tokens,m.document,d.job_id AS dispatched "
            "FROM provider_calls c JOIN jobs j ON j.id=c.job_id "
            "LEFT JOIN commercial_cases b ON b.case_id=j.case_id "
            "LEFT JOIN call_settlements s ON s.job_id=j.id LEFT JOIN dispatch_receipts d ON d.job_id=j.id "
            "LEFT JOIN provider_metadata m ON m.job_id=j.id "
            "WHERE c.provider='proxyapi' AND c.model='qwen/qwen4-max' AND c.currency='RUB'"
        )]
        finished = {r[0] for r in db.execute("SELECT id FROM cases WHERE state IN ('DELIVERY_ACCEPTED','SENT')")}
        try:
            voided = unsubmitted_evidence.voided_jobs(db)
            proof_error = False
        except (Conflict, OSError, sqlite3.DatabaseError):
            voided = set()
            proof_error = True
    prices = [_provider_cost(row) if row["dispatched"] and row["status"] == "REPORTED" else None for row in rows]
    verified = (
        balance is not None and policy.scope in budget.ISOLATED_SCOPES
        and all(row["scope"] == policy.scope for row in rows)
        and all(price is not None for row, price in zip(rows, prices) if row["dispatched"])
        and len({row["provider_id"] for row in rows if row["dispatched"]}) == sum(bool(row["dispatched"]) for row in rows)
        and balance.get("limit_micro") == policy.global_micro
        and balance.get("used_micro") == sum(price or 0 for price in prices)
    )
    totals, companies, cases = _cost_fields(), {}, {}
    for row, price in zip(rows, prices):
        if (company is not None and company != row["company"]) or (case is not None and case != row["case_id"]):
            continue
        if row["status"] == "REPORTED" and verified and price is not None:
            change = {"confirmed_micro": price, "confirmed_calls": 1}
        elif row["status"] == "REPORTED":
            change = {"reported_unreconciled_micro": price if price is not None else row["actual_micro"] or 0,
                      "unreconciled_calls": 1}
        elif row["status"] == "UNKNOWN" and row["job_id"] in voided and not row["dispatched"]:
            change = {"voided_calls": 1}
        elif row["status"] is None:
            change = {"reserved_micro": row["reserved_micro"]}
        else:
            change = {"unknown_micro": max(row["reserved_micro"], row["actual_micro"] or 0)}
        for target in (totals, companies.setdefault(row["company"] or "unbound", _cost_fields()),
                       cases.setdefault(row["case_id"], _cost_fields())):
            for field, amount in change.items():
                target[field] += amount
    delivered = finished & cases.keys()
    exact = bool(verified and not proof_error and not any(totals[key] for key in
                 ("unreconciled_calls", "reserved_micro", "unknown_micro")) and not (
                     company is None and "unbound" in companies
                 ))
    average = sum(cases[k]["confirmed_micro"] for k in delivered) // len(delivered) if delivered and exact else None
    return {"currency": "RUB", "totals": totals, "by_company": companies, "by_case": cases,
            "confirmed_average_micro": average, "fully_reconciled": exact,
            "proof_verification_failed": proof_error,
            "provider_remaining_micro": balance.get("remaining_micro") if balance else None}


def balance_view(store, config, policy):
    if config is None or policy.scope not in budget.COMMERCIAL_SCOPES:
        return None
    if config.digest != policy.config_hash:
        return None
    if policy.scope in budget.ISOLATED_SCOPES:
        try:
            authority = closed_pilot if policy.scope == "closed_pilot" else closed_e2e
            with store.db() as db:
                authority.require_scope(db, config=config)
        except Conflict:
            return None
    reading = proxyapi_balance.inspect(config.api_key, timeout=3)
    if (reading.get("source") != "authenticated_balance" or type(reading.get("remaining_micro")) is not int
            or reading["remaining_micro"] < 0):
        return None
    if policy.scope in budget.ISOLATED_SCOPES and (
        reading.get("limit_micro") != policy.global_micro or type(reading.get("used_micro")) is not int
        or reading["remaining_micro"] != policy.global_micro - reading["used_micro"]
    ):
        return None
    return {key: reading.get(key) for key in ("limit_micro", "used_micro", "remaining_micro")}
