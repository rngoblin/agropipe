"""Owner-controlled spending window inside the existing closed-pilot authority."""

from dataclasses import replace
import re

from . import budget, closed_e2e, closed_pilot, lifecycle, proxyapi_balance
from .store import canonical

ACTOR = lifecycle.Actor("finance-watchdog", "admin")
WORKER_TTL = 300
MAX_TERM = closed_pilot.DURATION


def state(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='pilot_finance' AND type='table'").fetchone():
        return None
    return db.execute("SELECT * FROM pilot_finance WHERE id=1").fetchone()


def install(store, config):
    """Only the explicitly configured Timeweb worker installs this control."""
    with store.db(write=True) as db:
        require_binding(store, db, config)
        if state(db) is not None:
            return
        if tuple(db.execute("SELECT inference_hold,delivery_hold FROM controls").fetchone()) != (1, 1):
            raise budget.FinancialHold("activation_requires_both_holds")
        db.execute("""CREATE TABLE pilot_finance(
            id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL,
            limit_micro INTEGER, expires INTEGER, active INTEGER NOT NULL, reason TEXT NOT NULL,
            balance_at REAL, balance_used INTEGER, balance_limit INTEGER, balance_remaining INTEGER,
            verified_at REAL, balance_error TEXT, worker_at REAL)""")
        db.execute("INSERT INTO pilot_finance(id, revision, active, reason) VALUES(1,0,0,'terms_required')")
        lifecycle.audit(store, db, ACTOR, "FINANCE_CONTROL_INSTALLED", "both holds")


def require_binding(store, db, config=None):
    original = closed_pilot.current_policy(db)
    if original.database_path != str(store.path) or original.template_sha256 != budget.template_digest():
        raise budget.FinancialHold("finance_authority_binding")
    if config is not None:
        config.require_live_profile()
        if original.config_hash != config.digest:
            raise budget.FinancialHold("finance_authority_binding")
        closed_pilot.require_scope(db, config=config)
    return original


def effective_policy(db, original):
    window = state(db)
    if window is None or window["expires"] is None:
        return original
    return replace(original, expires=window["expires"], evidence_expires=window["expires"])


def _exposure(db, policy):
    rows = db.execute(
        "SELECT c.reserved_micro,s.actual_micro,s.status,c.job_id FROM provider_calls c "
        "LEFT JOIN call_settlements s ON s.job_id=c.job_id WHERE c.scope='closed_pilot'"
    ).fetchall()
    return (policy.opening_exposure_micro + sum(max(r[0], r[1] or 0) for r in rows),
            any(r[2] is None for r in rows), bool(budget.unresolved_calls(db, rows)))


def require_active(db, now):
    window = state(db)
    if window is not None:
        if not window["active"]:
            raise budget.FinancialHold(window["reason"])
        if window["expires"] <= now:
            raise budget.FinancialHold("finance_expired")
        if window["worker_at"] is None or window["worker_at"] <= now - WORKER_TTL:
            raise budget.FinancialHold("finance_worker_unavailable")
    return window


def _stop(store, db, actor, reason, action):
    db.execute("UPDATE controls SET inference_hold=1,delivery_hold=1 WHERE id=1")
    db.execute("UPDATE pilot_finance SET active=0,reason=?,revision=revision+1 WHERE id=1", (reason,))
    lifecycle.audit(store, db, actor, action, reason)


def tick(store, config):
    """Latch an automatic stop. Existing reservations remain in the ledger."""
    now = store.now()
    with store.db() as db:
        window = state(db)
        if window["worker_at"] is not None and window["worker_at"] > now - 5:
            return
    with store.db(write=True) as db:
        window = state(db)
        db.execute("UPDATE pilot_finance SET worker_at=? WHERE id=1", (now,))
        if not window["active"]:
            return
        policy = closed_pilot.current_policy(db)
        exposure, pending, unresolved = _exposure(db, policy)
        reserve = budget.cost(policy, config.max_input_tokens,
                              config.output_reservation_tokens)
        if window["expires"] <= now:
            _stop(store, db, ACTOR, "finance_expired", "FINANCE_AUTO_PAUSED")
        elif unresolved:
            _stop(store, db, ACTOR, "unresolved_exposure", "FINANCE_AUTO_PAUSED")
        elif not pending and exposure + reserve > window["limit_micro"]:
            _stop(store, db, ACTOR, "finance_budget_exhausted", "FINANCE_AUTO_PAUSED")


def cached_balance(store):
    with store.db() as db:
        window = state(db)
        if window is None or window["balance_at"] is None or window["balance_error"]:
            return None
        return {key + "_micro": window["balance_" + key] for key in ("limit", "used", "remaining")}


def _read_balance(config):
    if config is None:
        raise budget.FinancialHold("finance_balance_unconfigured")
    reading = proxyapi_balance.inspect(config.api_key, timeout=3)
    keys = ("limit_micro", "used_micro", "remaining_micro")
    if (reading.get("source") != "authenticated_balance"
            or any(type(reading.get(key)) is not int or reading[key] < 0 for key in keys)):
        raise budget.FinancialHold("finance_balance_unavailable")
    return tuple(reading[key] for key in keys)


def _verify(store, db, config, reading):
    policy = require_binding(store, db, config)
    limit, used, remaining = reading
    if limit != policy.global_micro or remaining != limit - used:
        raise budget.FinancialHold("finance_provider_limit_mismatch")
    _, pending, unresolved = _exposure(db, policy)
    if pending or unresolved:
        raise budget.FinancialHold("unresolved_exposure")
    if used != closed_e2e._billed_micro(db, policy):
        raise budget.FinancialHold("finance_balance_mismatch")
    return policy


def _save_balance(store, db, reading, error=None):
    if reading is not None:
        limit, used, remaining = reading
        db.execute("UPDATE pilot_finance SET balance_at=?, balance_limit=?, balance_used=?, balance_remaining=?, "
                   "verified_at=CASE WHEN ? IS NULL THEN ? ELSE verified_at END, balance_error=? WHERE id=1",
                   (store.now(), limit, used, remaining, error, store.now(), error))
    else:
        db.execute("UPDATE pilot_finance SET balance_error=? WHERE id=1", (error,))


def refresh(store, config):
    reading = None
    with store.db() as db:
        require_binding(store, db, config)
    try:
        reading = _read_balance(config)
        error = None
    except budget.FinancialHold as exc:
        error = str(exc)
    with store.db(write=True) as db:
        if reading is not None:
            try:
                _verify(store, db, config, reading)
            except budget.FinancialHold as exc:
                error = str(exc)
        _save_balance(store, db, reading, error)
    return view(store, config)


def command(store, actor, config, data):
    actor.require("admin")
    action = data.get("action") if isinstance(data, dict) else None
    fields = {"action", "revision", "confirm"}
    if action in ("configure", "extend"):
        fields |= {"rubles", "expires"}
    if (action not in ("configure", "extend", "start", "pause") or set(data) != fields
            or type(data["revision"]) is not int or data["confirm"] is not True):
        raise budget.FinancialHold("finance_confirmation_required")
    if action in ("configure", "extend"):
        amount, expires = data["rubles"], data["expires"]
        if not isinstance(amount, str) or not re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,2})?", amount):
            raise budget.FinancialHold("finance_invalid_terms")
        integer, _, fractional = amount.partition(".")
        limit = int(integer) * 1_000_000 + int(fractional.ljust(2, "0")) * 10_000
        if type(expires) is not int:
            raise budget.FinancialHold("finance_invalid_terms")
    with store.db() as db:
        window = state(db)
        if window is None:
            raise budget.FinancialHold("finance_worker_unavailable")
        if window["revision"] != data["revision"]:
            raise budget.FinancialHold("finance_stale_revision")
        if action != "pause":
            require_binding(store, db, config)
    reading = _read_balance(config) if action != "pause" else None
    with store.db(write=True) as db:
        window = state(db)
        if window["revision"] != data["revision"]:
            raise budget.FinancialHold("finance_stale_revision")
        if action == "pause":
            _stop(store, db, actor, "finance_paused", "FINANCE_PAUSED")
        else:
            policy = _verify(store, db, config, reading)
            now = store.now()
            exposure, _, _ = _exposure(db, policy)
            reserve = budget.cost(policy, config.max_input_tokens, config.output_reservation_tokens)
            if action in ("configure", "extend"):
                if not exposure + reserve <= limit <= policy.global_micro or not now < expires <= now + MAX_TERM:
                    raise budget.FinancialHold("finance_invalid_terms")
                if action == "extend" and (window["expires"] is None or expires <= window["expires"]):
                    raise budget.FinancialHold("finance_extension_required")
                _stop(store, db, actor, "finance_paused", "FINANCE_TERMS_HELD")
                db.execute("UPDATE pilot_finance SET limit_micro=?,expires=? WHERE id=1", (limit, expires))
                lifecycle.audit(store, db, actor, "FINANCE_EXTENDED" if action == "extend" else "FINANCE_CONFIGURED",
                                canonical({"limit_micro": limit, "expires": expires, "verified_used_micro": reading[1]}))
            else:
                if window["worker_at"] is None or window["worker_at"] <= now - WORKER_TTL:
                    raise budget.FinancialHold("finance_worker_unavailable")
                if window["expires"] is None or window["expires"] <= now + config.request_window_seconds + 5:
                    raise budget.FinancialHold("finance_expired")
                if min(window["limit_micro"] - exposure, reading[2]) < reserve:
                    raise budget.FinancialHold("finance_budget_exhausted")
                if tuple(db.execute("SELECT inference_hold,delivery_hold FROM controls").fetchone()) != (1, 1):
                    raise budget.FinancialHold("activation_requires_both_holds")
                db.execute("UPDATE controls SET inference_hold=0,delivery_hold=0 WHERE id=1")
                db.execute("UPDATE pilot_finance SET active=1,reason='',revision=revision+1 WHERE id=1")
                lifecycle.audit(store, db, actor, "FINANCE_STARTED",
                                canonical({"limit_micro": window["limit_micro"], "expires": window["expires"],
                                           "verified_used_micro": reading[1]}))
            _save_balance(store, db, reading)
    return view(store, config)


def view(store, config=None):
    with store.db() as db:
        window = state(db)
        if window is None:
            return {"enabled": False, "reasons": ["finance_worker_unavailable"]}
        policy = closed_pilot.current_policy(db)
        exposure, pending, unresolved = _exposure(db, policy)
        result = {key: window[key] for key in ("revision", "limit_micro", "expires", "balance_at",
                  "verified_at", "balance_limit", "balance_used", "balance_remaining", "balance_error")}
        now = store.now()
        headroom = None if window["limit_micro"] is None else max(0, window["limit_micro"] - exposure)
        reasons = []
        if config is None:
            reasons.append("finance_balance_unconfigured")
        if window["expires"] is None:
            reasons.append("terms_required")
        elif window["expires"] <= now:
            reasons.append("finance_expired")
        if headroom is not None and config is not None and not pending and headroom < budget.cost(
                policy, config.max_input_tokens, config.output_reservation_tokens):
            reasons.append("finance_budget_exhausted")
        if unresolved:
            reasons.append("unresolved_exposure")
        if window["worker_at"] is None or window["worker_at"] <= now - WORKER_TTL:
            reasons.append("finance_worker_unavailable")
        if any(db.execute("SELECT inference_hold,delivery_hold FROM controls").fetchone()):
            reasons.append(window["reason"] or "finance_paused")
        return {**result, "enabled": True, "active": bool(window["active"] and not reasons),
                "reasons": list(dict.fromkeys(reasons)), "ceiling_micro": policy.global_micro,
                "retained_micro": exposure, "headroom_micro": headroom}
