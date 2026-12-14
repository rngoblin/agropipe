"""Currency-bound authority and immutable accounting in the case transaction."""

from dataclasses import dataclass, asdict
import hashlib
import re
import sqlite3
from . import unsubmitted_evidence
from .store import Conflict, canonical

SCHEMA = [
    "CREATE TRIGGER cases_source_immutable BEFORE UPDATE OF id,event_key,payload_hash,payload,created ON cases BEGIN SELECT RAISE(ABORT,'immutable source'); END",
    "ALTER TABLE jobs ADD COLUMN tracked_dispatch INTEGER NOT NULL DEFAULT 0",
    """CREATE TABLE budget_authority(id INTEGER PRIMARY KEY CHECK(id=1),
       scope TEXT NOT NULL CHECK(scope='offline'), policy TEXT NOT NULL, created REAL NOT NULL)""",
    """CREATE TABLE provider_calls(job_id TEXT PRIMARY KEY REFERENCES jobs(id),
       attempt_id TEXT NOT NULL UNIQUE REFERENCES attempts(id), request_hash TEXT NOT NULL,
       model TEXT NOT NULL, pricing_version TEXT NOT NULL, estimated_micro INTEGER NOT NULL,
       reserved_micro INTEGER NOT NULL, input_bound INTEGER NOT NULL, output_bound INTEGER NOT NULL,
       created REAL NOT NULL)""",
    """CREATE TABLE call_settlements(job_id TEXT PRIMARY KEY REFERENCES provider_calls(job_id),
       status TEXT NOT NULL CHECK(status IN ('REPORTED','UNKNOWN','DISCREPANCY')),
       actual_micro INTEGER, input_tokens INTEGER, output_tokens INTEGER,
       provider_id TEXT, elapsed REAL, category TEXT NOT NULL, created REAL NOT NULL)""",
]
for table in ("budget_authority", "provider_calls", "call_settlements"):
    for verb in ("UPDATE", "DELETE"):
        SCHEMA.append(
            f"CREATE TRIGGER {table}_no_{verb.lower()} BEFORE {verb} ON {table} "
            "BEGIN SELECT RAISE(ABORT,'immutable'); END"
        )


# Additive v4 preserves historical USD amounts and existing outcomes.
SCHEMA_V4 = [
    "DROP TRIGGER budget_authority_no_update",
    "DROP TRIGGER budget_authority_no_delete",
    "ALTER TABLE budget_authority RENAME TO budget_authority_v3",
    "CREATE TABLE budget_authority(id INTEGER PRIMARY KEY CHECK(id=1),scope TEXT NOT NULL CHECK(scope IN ('offline','canary')),policy TEXT NOT NULL,created REAL NOT NULL)",
    "INSERT INTO budget_authority SELECT * FROM budget_authority_v3",
    "DROP TABLE budget_authority_v3",
    "CREATE TRIGGER budget_authority_no_update BEFORE UPDATE ON budget_authority BEGIN SELECT RAISE(ABORT,'immutable'); END",
    "CREATE TRIGGER budget_authority_no_delete BEFORE DELETE ON budget_authority BEGIN SELECT RAISE(ABORT,'immutable'); END",
    "ALTER TABLE provider_calls ADD COLUMN currency TEXT NOT NULL DEFAULT 'USD'",
    "ALTER TABLE provider_calls ADD COLUMN provider TEXT NOT NULL DEFAULT 'alibaba'",
    "ALTER TABLE provider_calls ADD COLUMN scope TEXT NOT NULL DEFAULT 'offline'",
    "CREATE TABLE dispatch_receipts(job_id TEXT PRIMARY KEY REFERENCES provider_calls(job_id),request_hash TEXT NOT NULL,created REAL NOT NULL)",
    "CREATE TABLE provider_metadata(job_id TEXT PRIMARY KEY REFERENCES provider_calls(job_id),document TEXT NOT NULL)",
    "CREATE TABLE reconciliation_events(seq INTEGER PRIMARY KEY,job_id TEXT NOT NULL REFERENCES provider_calls(job_id),currency TEXT NOT NULL,billed_micro INTEGER NOT NULL,document TEXT NOT NULL,created REAL NOT NULL)",
]
for table in ("dispatch_receipts", "provider_metadata", "reconciliation_events"):
    for verb in ("UPDATE", "DELETE"):
        SCHEMA_V4.append(
            f"CREATE TRIGGER {table}_no_{verb.lower()} BEFORE {verb} ON {table} BEGIN SELECT RAISE(ABORT,'immutable'); END"
        )


class FinancialHold(Conflict):
    pass


ISOLATED_SCOPES = ("closed_e2e", "closed_pilot")
COMMERCIAL_SCOPES = ("public_beta", *ISOLATED_SCOPES)
LIVE_SCOPES = ("canary", *COMMERCIAL_SCOPES)
CLOSED_E2E_LIMIT_MICRO = 250_000_000
PILOT_LIMIT_MICRO = 6_100_000_000
PILOT_CASES = 30
PILOT_CALLS = 6
ITERATIVE_E2E_CALLS = 6
ITERATIVE_E2E_BUDGET_ID = "closed-e2e-iterative-v2"



@dataclass(frozen=True)
class BudgetPolicy:
    config_hash: str
    expires: int
    global_micro: int = 1_000_000
    daily_micro: int = 1_000_000
    request_micro: int = 500_000
    max_concurrent: int = 1
    input_rate: int = 1_500_000  # micro-USD per million tokens, synthetic tariff
    output_rate: int = 4_500_000
    pricing_version: str = "synthetic-sg-2026-11-19-v1"

    provider: str = "alibaba"
    model: str = "qwen4-max"
    currency: str = "USD"
    scope: str = "offline"
    budget_id: str = "legacy-offline"
    case_micro: int = 10_000_000
    case_id: str = ""
    case_sha256: str = ""
    database_path: str = ""
    approval_reference: str = ""
    permission_reference: str = ""
    exposure_review_reference: str = ""
    maximum_exposure_verified: bool = False  # Legacy verified-exposure authority.
    authorization_basis: str = "verified_exposure"
    provider_key_budget_status: str = "NOT_VERIFIED"
    provider_hard_spend_cap_status: str = "NOT_VERIFIED"
    external_overspend_risk_accepted: bool = False
    risk_acceptance_reference: str = ""
    template_sha256: str = ""
    observation_request_sha256: str = ""
    opening_exposure_micro: int = 0
    max_calls: int = 2
    observing_only: bool = False
    external_headroom_micro: int = 0
    activation_exposure_micro: int = 0
    evidence_expires: int = 0

    def validate(self):
        if type(self.observing_only) is not bool:
            raise FinancialHold("invalid_stage_scope")
        if (
            type(self.opening_exposure_micro) is not int
            or self.opening_exposure_micro < 0
        ):
            raise FinancialHold("invalid_opening_exposure")
        for key in (
            "case_micro",
            "max_calls",
            "expires",
            "global_micro",
            "daily_micro",
            "request_micro",
            "max_concurrent",
            "input_rate",
            "output_rate",
        ):
            if type(getattr(self, key)) is not int or getattr(self, key) <= 0:
                raise FinancialHold("invalid_offline_authority")
        if (
            not self.request_micro
            <= self.daily_micro
            <= self.global_micro
            <= (
                {"closed_pilot": PILOT_LIMIT_MICRO, "public_beta": 3_000_000_000}.get(
                    self.scope, 1_000_000_000 if self.currency == "RUB" else 10_000_000
                )
            )
            or self.max_concurrent > 4
            or not isinstance(self.config_hash, str)
            or not re.fullmatch(r"[0-9a-f]{64}", self.config_hash)
            or not self.pricing_version
        ):
            raise FinancialHold("invalid_offline_authority")
        if (self.provider, self.currency) not in (
            ("alibaba", "USD"),
            ("proxyapi", "RUB"),
        ) or self.scope not in ("offline", *LIVE_SCOPES):
            raise FinancialHold("provider_currency_scope_mismatch")
        for name in (
            "provider",
            "model",
            "currency",
            "scope",
            "budget_id",
            "pricing_version",
            "case_id",
            "case_sha256",
            "database_path",
            "approval_reference",
            "permission_reference",
            "exposure_review_reference",
            "authorization_basis",
            "provider_key_budget_status",
            "provider_hard_spend_cap_status",
            "risk_acceptance_reference",
            "template_sha256",
            "observation_request_sha256",
        ):
            if (
                not isinstance(getattr(self, name), str)
                or len(getattr(self, name)) > 2000
            ):
                raise FinancialHold("invalid_authority_field")
        iterative = self.budget_id == ITERATIVE_E2E_BUDGET_ID
        allowed_calls = {"public_beta": range(2, 33, 2), "closed_e2e": (2, 4),
                         "closed_pilot": (PILOT_CALLS,)}
        if iterative:
            if (self.scope != "closed_e2e" or self.max_calls != ITERATIVE_E2E_CALLS
                    or self.global_micro != CLOSED_E2E_LIMIT_MICRO):
                raise FinancialHold("invalid_iterative_e2e_authority")
        elif not self.budget_id.strip() or self.max_calls not in allowed_calls.get(self.scope, (2,)):
            raise FinancialHold("invalid_case_authority")
        if self.provider == "proxyapi" and (
            self.model != "qwen/qwen4-max"
            or self.input_rate < 300_000_000
            or self.output_rate < 900_000_000
        ):
            raise FinancialHold("invalid_proxyapi_tariff")
        if type(self.maximum_exposure_verified) is not bool:
            raise FinancialHold("invalid_exposure_review")
        if type(self.external_overspend_risk_accepted) is not bool:
            raise FinancialHold("invalid_risk_acceptance")
        if self.authorization_basis not in (
            "verified_exposure",
            "local_limit_with_accepted_external_risk",
        ):
            raise FinancialHold("invalid_authorization_basis")
        if (
            self.provider_key_budget_status not in ("NOT_VERIFIED", "OWNER_REPORTED")
            or self.provider_hard_spend_cap_status != "NOT_VERIFIED"
        ):
            raise FinancialHold("unsupported_provider_verification_claim")
        if (
            self.scope not in ("canary", "public_beta")
            and self.authorization_basis != "verified_exposure"
        ):
            raise FinancialHold("risk_exception_requires_scoped_canary")
        if self.scope == "public_beta":
            if (
                self.provider != "proxyapi"
                or self.currency != "RUB"
                or self.global_micro != 3_000_000_000
                or self.authorization_basis != "local_limit_with_accepted_external_risk"
                or not self.external_overspend_risk_accepted
                or not self.approval_reference
                or not self.risk_acceptance_reference
                or not self.database_path
                or not self.template_sha256
                or self.case_id
                or self.observing_only
                or any(
                    type(v) is not int or v <= 0
                    for v in (
                        self.external_headroom_micro,
                        self.activation_exposure_micro,
                        self.evidence_expires,
                    )
                )
                or self.activation_exposure_micro < 172_947_400
                or self.external_headroom_micro > 3_000_000_000
            ):
                raise FinancialHold("invalid_public_beta_authority")
        if self.scope in ISOLATED_SCOPES and (
            self.provider != "proxyapi"
            or (self.scope == "closed_e2e" and self.global_micro > CLOSED_E2E_LIMIT_MICRO)
            or self.case_micro > self.global_micro
            or self.max_concurrent != 1
            or self.opening_exposure_micro != 0
            or self.activation_exposure_micro != 0
            or self.external_headroom_micro != self.global_micro
            or self.authorization_basis != "verified_exposure"
            or not self.maximum_exposure_verified
            or self.external_overspend_risk_accepted
            or not all((self.approval_reference.strip(), self.permission_reference.strip(),
                        self.exposure_review_reference.strip(), self.database_path))
            or not re.fullmatch(r"[a-f0-9]{64}", self.template_sha256)
            or type(self.evidence_expires) is not int
            or self.expires > self.evidence_expires
            or self.case_id
            or self.observing_only
        ):
            raise FinancialHold(f"invalid_{self.scope}_authority")
        if self.scope == "canary":
            if self.authorization_basis == "verified_exposure":
                if not self.maximum_exposure_verified:
                    raise FinancialHold("maximum_exposure_unverified")
                if self.external_overspend_risk_accepted:
                    raise FinancialHold("ambiguous_authorization_basis")
            elif (
                self.maximum_exposure_verified
                or not self.external_overspend_risk_accepted
                or not self.risk_acceptance_reference.strip()
                or self.provider_key_budget_status != "OWNER_REPORTED"
            ):
                raise FinancialHold("explicit_external_risk_acceptance_required")
            if self.provider != "proxyapi" or not all(
                v.strip()
                for v in (
                    self.case_id,
                    self.database_path,
                    self.approval_reference,
                    self.permission_reference,
                    self.exposure_review_reference,
                )
            ):
                raise FinancialHold("canary_reviews_required")
            if any(
                not re.fullmatch(r"[0-9a-f]{64}", h)
                for h in (
                    self.case_sha256,
                    self.template_sha256,
                    self.observation_request_sha256,
                )
            ):
                raise FinancialHold("canary_hashes_required")


OfflinePolicy = BudgetPolicy  # Compatibility for existing offline callers.


def template_digest():
    from pathlib import Path
    from .knowledge_cards import FILES

    root = Path(__file__).parent
    return hashlib.sha256(
        b"".join(
            (root / name).read_bytes()
            for name in (
                "prompts/observations-v1.txt",
                "prompts/observations-v2.txt",
                "prompts/reasoning-v2.txt",
                "knowledge/context-v2.json",
                "knowledge_cards.py",
                *FILES.values(),
                "contracts.py",
                "pipeline.py",
                "store.py",
                "provider.py",
                "closed_e2e.py",
                "closed_pilot.py",
                "proxyapi_balance.py",
                "reanalysis.py",
                "technical_recovery.py",
                "unsubmitted_evidence.py",
                "privacy.py",
                "intake.py",
                "quality.py",
                "knowledge/diagnostic-rules-v1.json",
                "knowledge/bbch-v1.json",
                "knowledge/bbch-v2.json",
                "knowledge/morphology-v31.json",
                "morphology.py",
                "knowledge/lifecycle-v1.json",
                "lifecycle_knowledge.py",
                "max_measurements.py",
                "measured_calculations.py",
                "report_differential.py",
                "v31_standard.py",
                "v31_decisions.py",
                "v31_adapter.py",
                "agronomic_context.py",
                "phenology.py",
            )
        )
    ).hexdigest()


def authorize_offline(store, policy):
    if policy.scope != "offline":
        raise FinancialHold("offline_cannot_authorize_live")
    _install_authority(store, policy)


def _install_authority(store, policy):
    policy.validate()
    if policy.expires <= store.now():
        raise FinancialHold("expired_authority")
    with store.db(write=True) as db:
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE name IN ('closed_e2e_authority','closed_pilot_authority')"
        ).fetchone():
            raise FinancialHold("closed_e2e_authority_immutable")
        db.execute(
            "INSERT INTO budget_authority VALUES(1,?,?,?)",
            (policy.scope, canonical(asdict(policy)), store.now()),
        )


def token_cost(input_rate, output_rate, input_tokens, output_tokens):
    """Integer micro-units in the bound policy currency; reasoning is in output."""
    if any(
        type(n) is not int or n < 0
        for n in (input_rate, output_rate, input_tokens, output_tokens)
    ):
        raise FinancialHold("invalid_cost_inputs")
    return (
        input_tokens * input_rate + output_tokens * output_rate + 999_999
    ) // 1_000_000


def cost(policy, input_tokens, output_tokens):
    return token_cost(
        policy.input_rate, policy.output_rate, input_tokens, output_tokens
    )


def policy_for(db):
    row = None
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='closed_pilot_authority'"
    ).fetchone():
        from .closed_pilot import current_policy
        from .pilot_finance import effective_policy

        return effective_policy(db, current_policy(db))
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='public_beta_authority'"
    ).fetchone():
        row = db.execute(
            "SELECT policy FROM public_beta_authority ORDER BY id DESC LIMIT 1"
        ).fetchone()
    if row is None and db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='closed_e2e_authority'"
    ).fetchone():
        from .closed_e2e import current_policy

        return current_policy(db)
    if row is None:
        row = db.execute("SELECT policy FROM budget_authority WHERE id=1").fetchone()
    if row is None:
        raise FinancialHold("financial_hold")
    import json

    policy = BudgetPolicy(**json.loads(row[0]))
    policy.validate()
    return policy


def unresolved_calls(db, rows):
    unsettled = [row for row in rows if row["status"] in ("UNKNOWN", "DISCREPANCY")]
    if not unsettled:
        return []
    try:
        verified = unsubmitted_evidence.voided_jobs(db)
    except (Conflict, OSError, sqlite3.DatabaseError):
        return unsettled
    return [row for row in unsettled if row["job_id"] not in verified]


def round_capacity(db, policy, config, case_id, round_calls, now, *, job_id=None):
    """Check settled and reserved exposure before committing the next round."""
    rows = db.execute(
        "SELECT c.*,j.case_id,s.status,s.actual_micro FROM provider_calls c JOIN jobs j ON j.id=c.job_id "
        "LEFT JOIN call_settlements s ON s.job_id=c.job_id"
    ).fetchall()
    if any(
        r["currency"] != policy.currency or r["provider"] != policy.provider
        for r in rows
    ):
        raise FinancialHold("mixed_currency")
    case_rows = [r for r in rows if r["case_id"] == case_id]
    if len(case_rows) + round_calls > policy.max_calls:
        raise FinancialHold("case_call_limit")
    if unresolved_calls(db, rows):
        raise FinancialHold("unresolved_exposure")
    if sum(r["status"] is None for r in rows) >= policy.max_concurrent:
        raise FinancialHold("concurrency_limit")
    if job_id is not None and any(r["job_id"] == job_id for r in rows):
        raise FinancialHold("duplicate_dispatch")
    reserve_micro = cost(
        policy, config.max_input_tokens, config.output_reservation_tokens
    )
    used = lambda r: (
        (r["actual_micro"] if r["status"] == "REPORTED" else r["reserved_micro"])
        if policy.provider == "alibaba"
        else max(r["actual_micro"] or 0, r["reserved_micro"])
    )
    total = policy.opening_exposure_micro + sum(used(r) for r in rows)
    daily = policy.opening_exposure_micro + sum(
        used(r)
        for r in rows
        if int(r["created"] // 86400) == int(now // 86400)
    )
    remaining = round_calls * reserve_micro
    if policy.scope == "closed_pilot":
        from .pilot_finance import require_active

        window = require_active(db, now)
        if window is not None and total + remaining > window["limit_micro"]:
            raise FinancialHold("finance_budget_exhausted")
    if (
        policy.scope in COMMERCIAL_SCOPES
        and total + remaining
        > policy.activation_exposure_micro + policy.external_headroom_micro
    ):
        raise FinancialHold("external_budget_exhausted")
    case_used = sum(used(r) for r in case_rows)
    if (
        case_used + remaining > policy.case_micro
        or (
            policy.provider == "proxyapi"
            and (
                total + remaining > policy.global_micro
                or daily + remaining > policy.daily_micro
            )
        )
        or reserve_micro > policy.request_micro
        or total + reserve_micro > policy.global_micro
        or daily + reserve_micro > policy.daily_micro
    ):
        raise FinancialHold("budget_exhausted")
    return reserve_micro


def reserve(store, lease, request, config, *, live=False):
    """Atomic authorization + liability reservation + dispatch intent, before I/O."""
    from .provider import validate_request

    validate_request(config, request)
    with store.db(write=True) as db:
        job = store._leased(db, lease)
        if (
            db.execute("PRAGMA user_version").fetchone()[0] >= 3
            and db.execute("SELECT inference_hold FROM controls").fetchone()[0]
        ):
            raise FinancialHold("inference_paused")
        if job["stage"] not in ("OBSERVING", "REASONING"):
            raise FinancialHold("invalid_inference_stage")
        policy = policy_for(db)
        if policy.observing_only and job["stage"] != "OBSERVING":
            raise FinancialHold("observing_only_authority")
        if (
            policy.provider != config.provider
            or policy.model != config.model
            or (live and policy.scope not in LIVE_SCOPES)
            or (not live and policy.scope != "offline")
        ):
            raise FinancialHold("authority_mode_mismatch")
        if policy.scope in COMMERCIAL_SCOPES:
            _require_active_case(db, job["case_id"])
            require_worker_authority(store, db, policy, case=job["case_id"], config=config)
        if policy.scope == "canary":
            if (
                job["stage"] == "OBSERVING"
                and request.digest != policy.observation_request_sha256
            ):
                raise FinancialHold("observation_request_mismatch")
            row = db.execute(
                "SELECT payload_hash FROM cases WHERE id=?", (job["case_id"],)
            ).fetchone()
            if (
                policy.case_id != job["case_id"]
                or policy.case_sha256 != row[0]
                or policy.database_path != str(store.path)
                or policy.template_sha256 != template_digest()
            ):
                raise FinancialHold("canary_binding_mismatch")
        if policy.expires <= store.now() or policy.config_hash != config.digest:
            raise FinancialHold("authority_scope_mismatch")
        if policy.scope == "closed_pilot" and policy.expires <= store.now() + config.request_window_seconds + 5:
            raise FinancialHold("pilot_lease_shorter_than_request")
        if job["deadline"] - store.now() <= config.request_window_seconds + 5:
            raise FinancialHold("lease_shorter_than_request")
        round_calls = 2 if job["stage"] == "OBSERVING" and not policy.observing_only else 1
        if job["cycle"] > 0 and policy.scope not in COMMERCIAL_SCOPES:
            raise FinancialHold("reauthorize_reanalysis")
        reserve_micro = round_capacity(
            db, policy, config, job["case_id"], round_calls, store.now(), job_id=job["id"],
        )
        # Diagnostic estimate only; financial admission always uses the upper bound.
        estimate = cost(policy, request.estimated_input_tokens, config.max_output_tokens)
        attempt = db.execute(
            "SELECT id FROM attempts WHERE lease=?", (lease,)
        ).fetchone()[0]
        db.execute(
            "INSERT INTO provider_calls VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                job["id"],
                attempt,
                request.digest,
                config.model,
                policy.pricing_version,
                estimate,
                reserve_micro,
                config.max_input_tokens,
                config.output_reservation_tokens,
                store.now(),
                policy.currency,
                policy.provider,
                policy.scope,
            ),
        )
        store._audit(db, job["case_id"], "DISPATCH_RESERVED", attempt)


def expire_call(store, db, job):
    if db.execute("PRAGMA user_version").fetchone()[0] < 2:
        return True
    row = db.execute(
        "SELECT 1 FROM provider_calls WHERE job_id=?", (job["id"],)
    ).fetchone()
    if (
        row
        and not db.execute(
            "SELECT 1 FROM call_settlements WHERE job_id=?", (job["id"],)
        ).fetchone()
    ):
        db.execute(
            "INSERT INTO call_settlements VALUES(?,?,?,?,?,?,?,?,?)",
            (
                job["id"],
                "UNKNOWN",
                None,
                None,
                None,
                None,
                None,
                "worker_interrupted",
                store.now(),
            ),
        )
    return bool(row) or not job["tracked_dispatch"]


EVIDENCE_VALIDATION_CODES = frozenset("""
invalid_json missing_evidence_not_explained action_evidence_required bbch_leaf_count_mismatch
bbch_marker_mismatch contradictory_reference duplicate_hypothesis duplicate_observation duplicate_reference
duplicate_visual_refs empty_visual_refs hypothesis_kind hypothesis_limit invalid_actions invalid_bbch_code
invalid_confidence invalid_evidence_refs invalid_list invalid_observations invalid_text invalid_visible_sample
appearance_context_mismatch leaf_tier_without_leaf invalid_visual_code invalid_visual_fields invalid_visual_list invented_action_evidence invented_observation
missing_fact_as_hypothesis observation_kind photo_limit schema_version unapproved_action
undefined_sunflower_bbch_code unexpected_fields unknown_source unseen_pest unsupported_certainty
unsupported_observed_crop visual_support_required
""".split())


def finish(store, lease, response, *, result=None, failure=None, validation_code=None, validation_field=None):
    """Settle usage and publish checkpoint or failure in ONE fenced transaction."""
    diagnostic = ({"validation_code": validation_code} if failure == "invalid_evidence"
                  and validation_code in EVIDENCE_VALIDATION_CODES else {})
    if diagnostic and isinstance(validation_field, str) and len(validation_field) <= 100 and re.fullmatch(
            r"\$(?:\.[a-z_]+|\[[0-9]{1,3}\])*", validation_field):
        diagnostic["validation_field"] = validation_field
    with store.db(write=True) as db:
        job = store._leased(db, lease)
        call = db.execute(
            "SELECT * FROM provider_calls WHERE job_id=?", (job["id"],)
        ).fetchone()
        attempt = db.execute(
            "SELECT id FROM attempts WHERE lease=?", (lease,)
        ).fetchone()[0]
        if call is None or call["attempt_id"] != attempt:
            raise FinancialHold("missing_reservation")
        if db.execute("PRAGMA user_version").fetchone()[0] >= 4:
            from dataclasses import asdict

            metadata = asdict(response)
            metadata.pop("content")
            metadata.update(diagnostic)
            metadata["validation_outcome"] = failure or (
                "validated" if result is not None else "not_validated"
            )
            metadata["diagnostic"] = {"status": "NOT_REQUIRED"}
            if failure or response.category != "success":
                metadata["diagnostic"] = {"status": "NO_BODY"}
                if response.diagnostic_body:
                    from . import diagnostics

                    try:
                        metadata["diagnostic"] = diagnostics.save(
                            store.path, attempt, response.diagnostic_body
                        )
                    except (OSError, ValueError):
                        metadata["diagnostic"] = {"status": "PERSIST_FAILED"}
            metadata["content_sha256"] = response.content_hash
            db.execute(
                "INSERT INTO provider_metadata VALUES(?,?)",
                (job["id"], canonical(metadata)),
            )
        usage = response.usage
        actual = (
            cost(policy_for(db), usage.input_tokens, usage.output_tokens)
            if usage
            else None
        )
        status = "REPORTED" if usage else "UNKNOWN"
        if usage and (
            usage.input_tokens > call["input_bound"]
            or usage.output_tokens > call["output_bound"]
            or actual > call["reserved_micro"]
        ):
            status = "DISCREPANCY"
        db.execute(
            "INSERT INTO call_settlements VALUES(?,?,?,?,?,?,?,?,?)",
            (
                job["id"],
                status,
                actual,
                usage.input_tokens if usage else None,
                usage.output_tokens if usage else None,
                response.request_id,
                response.elapsed,
                failure or response.category,
                store.now(),
            ),
        )
        if status != "REPORTED":
            store._outcome(
                db,
                job,
                "UNKNOWN",
                canonical(
                    {
                        "schema": "agro.v7.provider-failure/v1",
                        "category": failure or response.category,
                        "billing": status,
                        **diagnostic,
                    }
                ),
            )
            db.execute(
                "UPDATE jobs SET state='UNKNOWN',lease=NULL,deadline=NULL WHERE id=?",
                (job["id"],),
            )
            db.execute(
                "UPDATE cases SET state='UNKNOWN_PROVIDER_OUTCOME',updated=? WHERE id=?",
                (store.now(), job["case_id"]),
            )
        elif failure or response.category != "success":
            store._block(
                db,
                job,
                failure or response.category,
                {
                    "schema": "agro.v7.provider-failure/v1",
                    "request_id": response.request_id,
                    "response_hash": response.content_hash,
                    **diagnostic,
                },
            )
        else:
            validate_checkpoint(store, db, job, call, response, result)
            store._complete(db, job, canonical(result))


def summary(store):
    with store.db() as db:
        rows = db.execute(
            "SELECT c.*,s.status,s.actual_micro FROM provider_calls c "
            "LEFT JOIN call_settlements s ON s.job_id=c.job_id"
        ).fetchall()
        unresolved = unresolved_calls(db, rows)
        try:
            policy = policy_for(db)
        except FinancialHold:
            policy = None
        currencies = {r["currency"] for r in rows}
        if len(currencies) > 1 or (
            policy and currencies and currencies != {policy.currency}
        ):
            raise FinancialHold("mixed_currency")
        retained = (policy.opening_exposure_micro if policy else 0) + sum(
            max(r["reserved_micro"], r["actual_micro"] or 0) for r in rows
        )
        from .pilot_finance import state, WORKER_TTL

        window = state(db) if policy is not None and policy.scope == "closed_pilot" else None
        local_limit = window["limit_micro"] if window is not None else policy.global_micro if policy else 0
        local_headroom = max(0, (local_limit or 0) - retained)
        public = policy is not None and policy.scope == "public_beta"
        worker = policy is not None and policy.scope in COMMERCIAL_SCOPES
        return {
            "public_authority_installed": public,
            "cumulative_limit_micro": policy.global_micro if policy else 0,
            "authority_expires": policy.expires if policy else None,
            "external_evidence_expires": policy.evidence_expires if worker else None,
            "additional_headroom_micro": max(
                0,
                min(
                    local_headroom,
                    policy.activation_exposure_micro
                    + policy.external_headroom_micro
                    - retained,
                ),
            )
            if worker
            else 0,
            "currency": policy.currency if policy else next(iter(currencies), "USD"),
            "opening_exposure_micro": policy.opening_exposure_micro if policy else 0,
            "retained_exposure_micro": (policy.opening_exposure_micro if policy else 0)
            + sum(max(r["reserved_micro"], r["actual_micro"] or 0) for r in rows),
            "live_hold": not (
                worker
                and (window is None or window["active"] and window["worker_at"] is not None
                     and window["worker_at"] > store.now() - WORKER_TTL)
                and policy.expires > store.now()
                and policy.evidence_expires > store.now()
                and not db.execute("SELECT inference_hold FROM controls").fetchone()[0]
                and not unresolved
                and min(
                    local_headroom,
                    policy.activation_exposure_micro
                    + policy.external_headroom_micro
                    - retained,
                )
                >= policy.request_micro
            ),
            "scope": policy.scope if policy else "offline",
            "local_authorization_limit_micro": policy.case_micro if policy else 0,
            "authorization_basis": policy.authorization_basis if policy else None,
            "provider_key_budget_status": policy.provider_key_budget_status
            if policy
            else "NOT_VERIFIED",
            "provider_hard_spend_cap_status": "NOT_VERIFIED",
            "external_overspend_risk_accepted": policy.external_overspend_risk_accepted
            if policy
            else False,
            "calls": len(rows),
            "estimated_micro": sum(r["estimated_micro"] for r in rows),
            "reported_micro": sum(r["actual_micro"] or 0 for r in rows),
            "reserved_micro": sum(
                r["reserved_micro"] for r in rows if r["status"] is None
            ),
            "unknown_micro": sum(
                max(r["reserved_micro"], r["actual_micro"] or 0)
                for r in unresolved
            ),
            "reconciled_micro": None,
        }


def validate_checkpoint(store, db, job, call, response, result):
    """The atomic commit boundary revalidates domains, not just caller assurances."""
    import json
    from .contracts import observations, reasoning_v2
    from .provider import strict_json
    from . import __version__

    if (
        not isinstance(result, dict)
        or set(result) != {"schema", "data", "provenance"}
        or result["schema"] != "agro.v7.inference-checkpoint/v1"
    ):
        raise Conflict("invalid_checkpoint")
    provenance = result["provenance"]
    fields = {
        "model",
        "application_version",
        "config_sha256",
        "prompt_version",
        "prompt_sha256",
        "knowledge_sha256",
        "request_sha256",
        "response_sha256",
        "provider_request_id",
        "attempt_id",
        "input_tokens",
        "output_tokens",
        "elapsed_seconds",
        "observations_sha256",
    }
    if not isinstance(provenance, dict) or set(provenance) != fields:
        raise Conflict("invalid_provenance")
    if result["data"] != strict_json(response.content):
        raise Conflict("response_checkpoint_mismatch")
    for key in (
        "config_sha256",
        "prompt_sha256",
        "knowledge_sha256",
        "request_sha256",
        "response_sha256",
    ):
        if not isinstance(provenance[key], str) or not re.fullmatch(
            r"[0-9a-f]{64}", provenance[key]
        ):
            raise Conflict("invalid_provenance_hash")

    def prior(stage):
        from .store import Store

        checkpoint = Store._checkpoint(db, job["case_id"], stage, job["cycle"])
        if checkpoint is None:
            raise Conflict("missing_checkpoint")
        return checkpoint

    prompt_version = "reasoning-v2.txt"
    if job["stage"] == "OBSERVING":
        normalized = prior("NORMALIZING")
        prompt_version = "observations-v2.txt" if normalized.get("visual_first") else "observations-v1.txt"
        observations(
            result["data"], photo_ids=[i["id"] for i in normalized["images"]],
            has_client_text=bool(normalized["client_text"].strip()),
        )
    else:
        previous = prior("OBSERVING")["data"]
        reasoning_v2(result["data"], accepted_observations=previous)
        if (
            result["provenance"].get("observations_sha256")
            != hashlib.sha256(canonical(previous).encode()).hexdigest()
        ):
            raise Conflict("observation_binding_mismatch")
    provenance = result["provenance"]
    expected = {
        "model": call["model"],
        "application_version": __version__,
        "elapsed_seconds": response.elapsed,
        "prompt_version": prompt_version,
        "request_sha256": call["request_hash"],
        "attempt_id": call["attempt_id"],
        "provider_request_id": response.request_id,
        "input_tokens": response.usage.input_tokens,
        "output_tokens": response.usage.output_tokens,
        "response_sha256": response.content_hash,
        "config_sha256": policy_for(db).config_hash,
    }
    if any(provenance.get(k) != v for k, v in expected.items()):
        raise Conflict("checkpoint_binding_mismatch")


def authorize_canary(store, path, approval_sha256):
    """Import exact owner-reviewed private JSON. No command mints approval."""
    from pathlib import Path
    from .provider import strict_json

    path = Path(path)
    if (
        not path.is_absolute()
        or path.is_symlink()
        or not path.is_file()
        or path.stat().st_mode & 0o077
        or any(p.is_symlink() for p in path.parents)
        or path.stat().st_size > 16000
    ):
        raise FinancialHold("private_authorization_required")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != approval_sha256:
        raise FinancialHold("approval_hash_mismatch")
    doc = strict_json(raw)
    if (
        not isinstance(doc, dict)
        or set(doc) != {"schema", "policy"}
        or doc["schema"]
        not in ("agro.v7.case-authority/v1", "agro.v7.case-authority/v2")
    ):
        raise FinancialHold("case_authority_schema")
    policy = BudgetPolicy(**doc["policy"])
    if doc["schema"].endswith("/v1"):
        if (
            policy.authorization_basis != "verified_exposure"
            or policy.external_overspend_risk_accepted
        ):
            raise FinancialHold("risk_acceptance_requires_v2_authority")
    elif (
        not {
            "authorization_basis",
            "provider_key_budget_status",
            "provider_hard_spend_cap_status",
            "external_overspend_risk_accepted",
            "risk_acceptance_reference",
            "maximum_exposure_verified",
        }
        <= set(doc["policy"])
        or policy.authorization_basis != "local_limit_with_accepted_external_risk"
    ):
        raise FinancialHold("explicit_v2_financial_terms_required")
    if policy.scope != "canary" or policy.database_path != str(store.path):
        raise FinancialHold("canary_scope_required")
    policy.validate()
    if not store.now() < policy.expires <= store.now() + 86400:
        raise FinancialHold("canary_expiration_required")
    with store.db() as db:
        prior = db.execute("SELECT policy FROM budget_authority WHERE id=1").fetchone()
        if prior:
            if prior[0] != canonical(asdict(policy)):
                raise FinancialHold("authority_already_installed")
            return
    _install_authority(store, policy)


def _require_active_case(db, case_id):
    if db.execute(
        "SELECT 1 FROM admissions a JOIN grants g ON g.identity=a.identity "
        "WHERE a.case_id=? AND g.revoked=1 LIMIT 1",
        (case_id,),
    ).fetchone():
        raise FinancialHold("client_blocked")


def dispatch(store, lease, request, config, *, live):
    """Consume a reservation once immediately before I/O; fenced and durable."""
    with store.db(write=True) as db:
        job = store._leased(db, lease)
        policy = policy_for(db)
        if job["deadline"] - store.now() <= config.request_window_seconds + 5:
            raise FinancialHold("lease_shorter_than_request")
        if (
            policy.expires <= store.now()
            or policy.config_hash != config.digest
            or (policy.scope in LIVE_SCOPES) != live
        ):
            raise FinancialHold("dispatch_authority_mismatch")
        if db.execute("SELECT inference_hold FROM controls").fetchone()[0]:
            raise FinancialHold("inference_paused")
        if policy.scope in COMMERCIAL_SCOPES:
            _require_active_case(db, job["case_id"])
            require_worker_authority(store, db, policy, case=job["case_id"], config=config)
        if job["cycle"] > 0 and policy.scope not in COMMERCIAL_SCOPES:
            raise FinancialHold("reauthorize_reanalysis")
        call = db.execute(
            "SELECT * FROM provider_calls WHERE job_id=?", (job["id"],)
        ).fetchone()
        attempt = db.execute(
            "SELECT id FROM attempts WHERE lease=?", (lease,)
        ).fetchone()[0]
        if (
            not call
            or call["attempt_id"] != attempt
            or call["request_hash"] != request.digest
        ):
            raise FinancialHold("dispatch_reservation_mismatch")
        if policy.scope == "canary" and (
            policy.database_path != str(store.path)
            or policy.case_id != job["case_id"]
            or policy.template_sha256 != template_digest()
        ):
            raise FinancialHold("canary_binding_mismatch")
        if policy.scope == "closed_pilot":
            from .pilot_finance import require_active

            require_active(db, store.now())
            if policy.expires <= store.now() + config.request_window_seconds + 5:
                raise FinancialHold("pilot_lease_shorter_than_request")
        if db.execute(
            "SELECT 1 FROM dispatch_receipts WHERE job_id=?", (job["id"],)
        ).fetchone():
            raise FinancialHold("duplicate_dispatch")
        db.execute(
            "INSERT INTO dispatch_receipts VALUES(?,?,?)",
            (job["id"], request.digest, store.now()),
        )


def record_reconciliation(store, evidence, *, actor):
    """Append evidence; never silently release or alter immutable call outcomes."""
    actor.require("admin")
    from .maintenance import reconciliation_report

    report = reconciliation_report(store, evidence)
    with store.db(write=True) as db:
        for item, review in zip(evidence["entries"], report["entries"]):
            document = {
                "actor": actor.name,
                "attested_by": evidence["attested_by"],
                "evidence": item,
                "review": review,
                "externally_verified": False,
                "release_micro": 0,
            }
            db.execute(
                "INSERT INTO reconciliation_events(job_id,currency,billed_micro,document,created) VALUES(?,?,?,?,?)",
                (
                    item["job_id"],
                    review["currency"],
                    item["billed_micro"],
                    canonical(document),
                    store.now(),
                ),
            )
    return report


def _public_gate(store, db, policy):
    if (
        policy.database_path != str(store.path)
        or policy.template_sha256 != template_digest()
        or store.now() >= policy.evidence_expires
    ):
        raise FinancialHold("public_budget_evidence_expired_or_mismatched")


def require_worker_authority(store, db, policy, *, case=None, config=None, recipient=None):
    if policy.scope not in COMMERCIAL_SCOPES:
        raise FinancialHold("worker_authority_required")
    _public_gate(store, db, policy)
    if policy.scope in ISOLATED_SCOPES:
        from . import closed_e2e, closed_pilot

        authority = closed_e2e if policy.scope == "closed_e2e" else closed_pilot
        authority.require_scope(db, case=case, config=config, recipient=recipient)


def authorize_public_beta(
    store, policy, *, expected_exposure_micro, expected_previous_template_sha256=None,
):
    """Append a bounded public authority; never overwrite the historic canary ledger.

    External headroom is an expiring conservative snapshot, not a provider guarantee.
    Holds are deliberately not changed by this operation.
    """
    policy.validate()
    if policy.scope != "public_beta" or policy.database_path != str(store.path):
        raise FinancialHold("public_scope_required")
    if not store.now() < policy.evidence_expires <= store.now() + 3600:
        raise FinancialHold("fresh_external_budget_required")
    if policy.expires <= store.now() or policy.expires > policy.evidence_expires:
        raise FinancialHold("authority_expiry")
    with store.db(write=True) as db:
        holds = db.execute(
            "SELECT inference_hold,delivery_hold FROM controls"
        ).fetchone()
        if tuple(holds) != (1, 1):
            raise FinancialHold("activation_requires_both_holds")
        if db.execute(
            "SELECT 1 FROM provider_calls c LEFT JOIN call_settlements s ON s.job_id=c.job_id WHERE s.job_id IS NULL"
        ).fetchone():
            raise FinancialHold("activation_requires_settled_attempts")
        previous = policy_for(db)
        if previous.scope in ISOLATED_SCOPES:
            raise FinancialHold("closed_e2e_authority_immutable")
        if previous.scope == "public_beta" and any(
            getattr(previous, key) != getattr(policy, key)
            for key in (
                "config_hash",
                "input_rate",
                "output_rate",
                "pricing_version",
            )
        ):
            raise FinancialHold("public_renewal_contract_changed")
        if (previous.scope == "public_beta" and previous.template_sha256 != policy.template_sha256
                and (expected_previous_template_sha256 != previous.template_sha256
                     or policy.template_sha256 != template_digest())):
            raise FinancialHold("public_renewal_template_mismatch")
        rows = db.execute(
            "SELECT c.*,s.actual_micro FROM provider_calls c LEFT JOIN call_settlements s ON s.job_id=c.job_id"
        ).fetchall()
        retained = previous.opening_exposure_micro + sum(
            max(r["reserved_micro"], r["actual_micro"] or 0) for r in rows
        )
        if (
            retained != expected_exposure_micro
            or retained != policy.activation_exposure_micro
            or policy.opening_exposure_micro != previous.opening_exposure_micro
            or previous.currency != "RUB"
            or any(r["currency"] != "RUB" for r in rows)
        ):
            raise FinancialHold("historical_exposure_mismatch")
        db.execute(
            "CREATE TABLE IF NOT EXISTS public_beta_authority(id INTEGER PRIMARY KEY,policy TEXT NOT NULL,created REAL NOT NULL)"
        )
        db.execute(
            "INSERT INTO public_beta_authority(policy,created) VALUES(?,?)",
            (canonical(asdict(policy)), store.now()),
        )
        for verb in ("UPDATE", "DELETE"):
            db.execute(
                f"CREATE TRIGGER IF NOT EXISTS public_beta_authority_no_{verb.lower()} BEFORE {verb} ON public_beta_authority BEGIN SELECT RAISE(ABORT,'immutable'); END"
            )
