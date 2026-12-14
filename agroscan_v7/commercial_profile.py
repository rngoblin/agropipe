"""Private, database-bound scope for the exclusive commercial executor."""

import hmac
import re
import sqlite3

from . import access
from .ingress_bridge import read_route_profile
from .private_files import private_read
from .provider import strict_json
from .store import APP_ID, Conflict, Store, canonical


class CommercialProfile:
    @classmethod
    def load(cls, path, store, *, release, bot, secret, closed_recipient=None, closed_pilot=False):
        from .commercial import CRM

        try:
            config = strict_json(private_read(path, 8192))
            if (set(config) != {"schema", "database_path", "release", "bot", "route_profile",
                                "crm_profile", "crm_origin"}
                    or config["schema"] != "agro.v7.commercial-runtime/v1"
                    or config["database_path"] != str(store.path) or config["bot"] != access.identity(bot)
                    or not re.fullmatch(r"[a-f0-9]{40}", release) or config["release"] != release):
                raise ValueError()
            route, token = read_route_profile(config["route_profile"])
            if (not route["exclusive_v7"] or not route["accept_new_v7"] or route["bot"] != bot
                    or not hmac.compare_digest(token, secret)):
                raise ValueError()
            if route["admission_mode"] == "crm" and access.mode() != "open_beta":
                raise Conflict("commercial_crm_grant_mode_required")
            if closed_recipient is not None:
                from .closed_e2e import require_route

                require_route(store, route, config["crm_origin"], closed_recipient)
            dashboard_admission = route.get("dashboard_admission", False)
            if dashboard_admission and not closed_pilot:
                raise Conflict("dashboard_admission_scope_required")
            ledger = Store(route["route_db"])
            if ledger.path == store.path or ledger.path.samefile(store.path):
                raise ValueError()
            if closed_pilot:
                from .closed_pilot import members_for, require_route

                if dashboard_admission:
                    with store.db() as db:
                        members = members_for(db)
                    static = set(route["v7_users"])
                    from .dashboard_routes import contains

                    with ledger.db() as db:
                        if not static <= members.keys() or any(
                            not contains(db, user, company)
                            for user, company in members.items() if user not in static
                        ):
                            raise Conflict("dashboard_route_seed_mismatch")
                    require_route(store, {**route, "v7_users": list(members)}, config["crm_origin"])
                else:
                    require_route(store, route, config["crm_origin"])
            crm = CRM.from_profile(config["crm_profile"], allowed_origin=config["crm_origin"])
            result = cls(store, bot, ledger, tuple(route["v7_users"]), crm, config["crm_origin"],
                         crm_admission=route["admission_mode"] == "crm",
                         closed_recipient=closed_recipient, closed_pilot=closed_pilot,
                         dashboard_admission=dashboard_admission)
            result._route_query("SELECT 1 FROM bridge_routes LIMIT 1")
            return result
        except Conflict:
            raise
        except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
            raise Conflict("commercial_profile_invalid") from None

    def __init__(self, store, bot, ledger, users, crm, origin, *,
                 crm_admission=False, closed_recipient=None, closed_pilot=False, dashboard_admission=False):
        self.store_path, self.bot, self.ledger, self.crm = store.path, bot, ledger, crm
        self.origin = origin
        self.users = frozenset(users)
        self.crm_admission = crm_admission
        self.dashboard_admission = dashboard_admission
        self.closed_recipient = closed_recipient
        self.budget_scope = "closed_pilot" if closed_pilot else "closed_e2e" if closed_recipient else "public_beta"
        self.isolated = closed_pilot or closed_recipient is not None
        scope = [bot, str(ledger.path), origin]
        if crm_admission:
            scope.append("crm")
        if closed_recipient is not None:
            scope.extend(("closed_e2e", closed_recipient))
        if closed_pilot:
            scope.append("closed_pilot")
        self.scope = canonical(scope)

    def bind(self, store):
        with store.db(write=True) as db:
            db.execute("CREATE TABLE IF NOT EXISTS commercial_runtime_scope("
                       "id INTEGER PRIMARY KEY CHECK(id=1), scope TEXT NOT NULL)")
            db.execute(
                "CREATE TABLE IF NOT EXISTS commercial_event_membership("
                "event_key TEXT PRIMARY KEY REFERENCES max_events(event_key),"
                "company TEXT NOT NULL, employee TEXT NOT NULL)"
            )
            for verb in ("UPDATE", "DELETE"):
                db.execute(
                    f"CREATE TRIGGER IF NOT EXISTS commercial_event_membership_no_{verb.lower()} "
                    f"BEFORE {verb} ON commercial_event_membership "
                    "BEGIN SELECT RAISE(ABORT,'immutable membership'); END"
                )
            old = db.execute("SELECT scope FROM commercial_runtime_scope WHERE id=1").fetchone()
            if old:
                if old["scope"] != self.scope:
                    raise Conflict("commercial_runtime_scope_changed")
                return
            if (db.execute("SELECT 1 FROM cases LIMIT 1").fetchone()
                    or db.execute("SELECT 1 FROM max_events LIMIT 1").fetchone()
                    or db.execute("SELECT 1 FROM completed_handoff_config WHERE enabled=1").fetchone()):
                raise Conflict("commercial_database_must_be_dedicated")
            db.execute("INSERT INTO commercial_runtime_scope VALUES(1,?)", (self.scope,))

    @staticmethod
    def is_bound(store):
        with store.db() as db:
            return bool(db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='commercial_runtime_scope'"
            ).fetchone())

    def _route_query(self, query, parameters=()):
        path = self.ledger.path
        if (path.is_symlink() or any(parent.is_symlink() for parent in path.parents)
                or not path.is_file() or path.parent.stat().st_mode & 0o077
                or path.stat().st_mode & 0o077):
            raise Conflict("private_route_ledger_required")
        db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)
        try:
            if db.execute("PRAGMA application_id").fetchone()[0] != APP_ID:
                raise Conflict("invalid_route_ledger")
            return db.execute(query, parameters).fetchone()
        finally:
            db.close()

    def require_runtime(self, store, *, crm=None, provider=None, onboarding_only=False,
                        finance_bootstrap=False):
        if (store.path != self.store_path or (crm is not None and crm is not self.crm)
                or (provider is not None and not provider.live)):
            raise Conflict("commercial_runtime_scope_mismatch")
        if provider is not None:
            provider.config.require_live_profile()
        with store.db() as db:
            row = db.execute("SELECT scope FROM commercial_runtime_scope WHERE id=1").fetchone()
            if not row or row["scope"] != self.scope:
                raise Conflict("commercial_runtime_scope_mismatch")
            if onboarding_only:
                if (not self.dashboard_admission or provider is not None
                        or tuple(db.execute("SELECT inference_hold,delivery_hold FROM controls").fetchone()) != (1, 1)):
                    raise Conflict("onboarding_requires_both_holds")
                return
            if self.isolated:
                from .budget import FinancialHold, policy_for, require_worker_authority

                policy = policy_for(db)
                if policy.scope != self.budget_scope:
                    raise FinancialHold("isolated_authority_mismatch")
                config = provider.config if provider else None
                if finance_bootstrap:
                    from . import pilot_finance

                    if policy.scope != "closed_pilot" or not self.dashboard_admission or pilot_finance.state(db) is None:
                        raise Conflict("finance_closed_pilot_required")
                    pilot_finance.require_binding(store, db, config)
                else:
                    require_worker_authority(store, db, policy, recipient=self.closed_recipient, config=config)
                if policy.scope == "closed_pilot" and not self.dashboard_admission:
                    from .closed_pilot import members_for

                    if self.users != members_for(db).keys():
                        raise FinancialHold("closed_pilot_route_stale")

    def require_company(self, store, user, entitlement):
        if self.budget_scope == "closed_pilot":
            from .closed_pilot import require_member

            require_member(store, user, entitlement.company)

    def allows_recipient(self, db, user):
        if self.dashboard_admission:
            from .closed_pilot import members_for

            return user in members_for(db)
        return self.crm_admission or user in self.users

    @property
    def phone_onboarding(self):
        return self.dashboard_admission or self.crm_admission

    def require_event(self, user, key, digest):
        with Store(self.store_path).db() as db:
            if not self.allows_recipient(db, user):
                raise Conflict("commercial_route_required")
        self.require_routed_event(key, digest)

    def require_routed_event(self, key, digest):
        try:
            route = self._route_query(
                "SELECT route,digest FROM bridge_routes WHERE event_id=?", (key,)
            )
        except (OSError, sqlite3.Error):
            raise Conflict("commercial_route_unavailable") from None
        if route != ("v7", digest):
            raise Conflict("commercial_route_required")

    def remember_membership(self, db, key, entitlement):
        db.execute(
            "INSERT INTO commercial_event_membership(event_key, company, employee) VALUES(?,?,?)",
            (key, entitlement.company, entitlement.employee),
        )

    def require_membership(self, db, key, entitlement):
        row = db.execute(
            "SELECT company, employee FROM commercial_event_membership WHERE event_key=?",
            (key,),
        ).fetchone()
        if not row or tuple(row) != (entitlement.company, entitlement.employee):
            raise Conflict("intake_case_unavailable")
