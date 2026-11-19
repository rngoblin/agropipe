"""Offline authority and immutable call accounting in the same case transaction.

No API can authorize live spending. A synthetic grant never removes live HOLD.
"""

from dataclasses import dataclass, asdict
import hashlib
import re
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


class FinancialHold(Conflict):
    pass


@dataclass(frozen=True)
class OfflinePolicy:
    config_hash: str
    expires: int
    global_micro: int = 1_000_000
    daily_micro: int = 1_000_000
    request_micro: int = 500_000
    max_concurrent: int = 1
    input_rate: int = 1_500_000  # micro-USD per million tokens, synthetic tariff
    output_rate: int = 4_500_000
    pricing_version: str = "synthetic-sg-2026-11-19-v1"

    def validate(self):
        for key in (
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
            <= 10_000_000
            or self.max_concurrent > 4
            or not isinstance(self.config_hash, str)
            or not re.fullmatch(r"[0-9a-f]{64}", self.config_hash)
            or not self.pricing_version
        ):
            raise FinancialHold("invalid_offline_authority")


def authorize_offline(store, policy):
    policy.validate()
    if policy.expires <= store.now():
        raise FinancialHold("expired_authority")
    with store.db(write=True) as db:
        db.execute(
            "INSERT INTO budget_authority VALUES(1,?,?,?)",
            ("offline", canonical(asdict(policy)), store.now()),
        )


def token_cost(input_rate, output_rate, input_tokens, output_tokens):
    """Integer micro-USD; completion tokens already include billed reasoning."""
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
    row = db.execute("SELECT policy FROM budget_authority WHERE id=1").fetchone()
    if row is None:
        raise FinancialHold("financial_hold")
    import json

    policy = OfflinePolicy(**json.loads(row[0]))
    policy.validate()
    return policy


def reserve(store, lease, request, config):
    """Atomic authorization + liability reservation + dispatch intent, before I/O."""
    from .provider import validate_request

    if config.provider != "alibaba":
        raise FinancialHold("provider_currency_accounting_not_enabled")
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
        if policy.expires <= store.now() or policy.config_hash != config.digest:
            raise FinancialHold("authority_scope_mismatch")
        if job["deadline"] - store.now() <= config.timeout_seconds + 5:
            raise FinancialHold("lease_shorter_than_request")
        rows = db.execute(
            "SELECT c.*,s.status,s.actual_micro FROM provider_calls c "
            "LEFT JOIN call_settlements s ON s.job_id=c.job_id"
        ).fetchall()
        if any(r["status"] in ("UNKNOWN", "DISCREPANCY") for r in rows):
            raise FinancialHold("unresolved_exposure")
        if sum(r["status"] is None for r in rows) >= policy.max_concurrent:
            raise FinancialHold("concurrency_limit")
        if any(r["job_id"] == job["id"] for r in rows):
            raise FinancialHold("duplicate_dispatch")
        reserve_micro = cost(
            policy, config.max_input_tokens, config.output_reservation_tokens
        )
        # Diagnostic estimate only; financial admission always uses the upper bound.
        estimate = cost(
            policy, request.estimated_input_tokens, config.max_output_tokens
        )
        used = lambda r: (
            r["actual_micro"] if r["status"] == "REPORTED" else r["reserved_micro"]
        )
        total = sum(used(r) for r in rows)
        daily = sum(
            used(r)
            for r in rows
            if int(r["created"] // 86400) == int(store.now() // 86400)
        )
        if (
            reserve_micro > policy.request_micro
            or total + reserve_micro > policy.global_micro
            or daily + reserve_micro > policy.daily_micro
        ):
            raise FinancialHold("budget_exhausted")
        attempt = db.execute(
            "SELECT id FROM attempts WHERE lease=?", (lease,)
        ).fetchone()[0]
        db.execute(
            "INSERT INTO provider_calls VALUES(?,?,?,?,?,?,?,?,?,?)",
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


def finish(store, lease, response, *, result=None, failure=None):
    """Settle usage and publish checkpoint or failure in ONE fenced transaction."""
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
        return {
            "live_hold": True,
            "scope": "offline",
            "calls": len(rows),
            "estimated_micro": sum(r["estimated_micro"] for r in rows),
            "reported_micro": sum(r["actual_micro"] or 0 for r in rows),
            "reserved_micro": sum(
                r["reserved_micro"] for r in rows if r["status"] is None
            ),
            "unknown_micro": sum(
                max(r["reserved_micro"], r["actual_micro"] or 0)
                for r in rows
                if r["status"] in ("UNKNOWN", "DISCREPANCY")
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
        row = db.execute(
            "SELECT o.result FROM outcomes o JOIN attempts a ON a.id=o.attempt_id "
            "JOIN jobs j ON j.id=a.job_id WHERE j.case_id=? AND j.stage=? "
            "AND o.status='SUCCEEDED'",
            (job["case_id"], stage),
        ).fetchone()
        if row is None:
            raise Conflict("missing_checkpoint")
        return json.loads(row[0])

    if job["stage"] == "OBSERVING":
        observations(
            result["data"], photo_ids=[i["id"] for i in prior("NORMALIZING")["images"]]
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
        "prompt_version": "observations-v1.txt"
        if job["stage"] == "OBSERVING"
        else "reasoning-v2.txt",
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
