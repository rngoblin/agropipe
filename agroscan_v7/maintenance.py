"""Local OS-authorized maintenance. No SQL editing, provider calls or delivery."""

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import secrets
from .store import Store, Conflict, SCHEMA_VERSION, canonical
from .lifecycle import Actor, audit
from . import budget
from .provider import strict_json

MIN_FREE_BYTES = 256 * 1024 * 1024


def capacity(store):
    free = shutil.disk_usage(store.path.parent).free
    return {
        "disk_free_bytes": free,
        "minimum_free_bytes": MIN_FREE_BYTES,
        "storage_low": free < MIN_FREE_BYTES,
        "database_bytes": store.path.stat().st_size,
        "wal_bytes": Path(str(store.path) + "-wal").stat().st_size
        if Path(str(store.path) + "-wal").exists()
        else 0,
    }


def health(store):
    result = capacity(store)
    alerts = ["storage_low"] if result["storage_low"] else []
    with store.db() as db:
        result["integrity"] = db.execute("PRAGMA quick_check").fetchone()[0]
        result["foreign_key_errors"] = len(
            db.execute("PRAGMA foreign_key_check").fetchall()
        )
        result["expired_jobs"] = db.execute(
            "SELECT count(*) FROM jobs WHERE state='RUNNING' AND deadline<=?",
            (store.now(),),
        ).fetchone()[0]
        result["unknown_deliveries"] = db.execute(
            "SELECT count(*) FROM outbox WHERE state='UNKNOWN'"
        ).fetchone()[0]
        row = db.execute("SELECT max(last_seen) FROM worker_status").fetchone()
        result["worker_age_seconds"] = (
            max(0, store.now() - row[0]) if row[0] is not None else None
        )
        result["case_count"] = db.execute("SELECT count(*) FROM cases").fetchone()[0]
    result["accounting"] = budget.summary(store)
    if result["integrity"] != "ok" or result["foreign_key_errors"]:
        alerts.append("database_integrity")
    if result["worker_age_seconds"] is None or result["worker_age_seconds"] > 180:
        alerts.append("worker_not_recent")
    if result["expired_jobs"]:
        alerts.append("expired_jobs")
    if result["unknown_deliveries"]:
        alerts.append("delivery_uncertain")
    if result["accounting"]["unknown_micro"]:
        alerts.append("financial_uncertainty")
    result["alerts"] = alerts
    return result


def backup(store, destination, *, restore=False):
    destination = Path(destination)
    # The backup API refuses overwrite and checks private paths/integrity.
    # Require space for DB, WAL and reserve; never prune evidence automatically.
    source_size = capacity(store)
    if (
        shutil.disk_usage(destination.parent).free
        < (source_size["database_bytes"] + source_size["wal_bytes"])
        * (2 if restore else 1)
        + MIN_FREE_BYTES
    ):
        raise Conflict("backup_storage_low")
    if restore:
        # Prepare holds in an unpublished private copy before copying the final
        # destination. A crash cannot expose a complete dispatch-enabled restore.
        staging = destination.with_name(
            "." + destination.name + ".restore-" + secrets.token_hex(8)
        )
        target = store.backup(staging)
        with target.db(write=True) as db:
            db.execute(
                "UPDATE controls SET inference_hold=1,delivery_hold=1 WHERE id=1"
            )
            audit(target, db, Actor("local-restore", "admin"), "RESTORE_HOLD", "all")
        target = target.backup(destination)
        staging.unlink()
    else:
        target = store.backup(destination)
    return {
        "destination": str(target.path),
        "restored_under_hold": restore,
        "integrity": "ok",
    }


def reconciliation_report(store, evidence):
    """Compare an operator-supplied charge statement; never release liability.

    The local file is NOT independently authenticated provider billing evidence.
    """
    if (
        not isinstance(evidence, dict)
        or set(evidence) != {"schema", "attested_by", "entries"}
        or evidence["schema"]
        not in ("agro.v7.billing-evidence/v1", "agro.v7.billing-evidence/v2")
    ):
        raise Conflict("billing_evidence_schema")
    if (
        not isinstance(evidence["attested_by"], str)
        or not evidence["attested_by"].strip()
    ):
        raise Conflict("billing_attestation_required")
    if (
        not isinstance(evidence["entries"], list)
        or not 1 <= len(evidence["entries"]) <= 1000
    ):
        raise Conflict("billing_entries_required")
    results, seen = [], set()
    with store.db() as db:
        for entry in evidence["entries"]:
            fields = {
                "job_id",
                "provider_id",
                "billed_micro",
                "evidence_sha256",
            }
            if evidence["schema"].endswith("/v2"):
                fields.add("currency")
            if not isinstance(entry, dict) or set(entry) != fields:
                raise Conflict("billing_entry_schema")
            if any(
                not isinstance(entry[k], str)
                for k in ("job_id", "provider_id", "evidence_sha256")
            ):
                raise Conflict("billing_identity")
            if (
                entry["job_id"] in seen
                or type(entry["billed_micro"]) is not int
                or entry["billed_micro"] < 0
            ):
                raise Conflict("billing_duplicate_or_amount")
            import re

            if not re.fullmatch(r"[0-9a-f]{64}", entry["evidence_sha256"]):
                raise Conflict("billing_evidence_digest")
            seen.add(entry["job_id"])
            row = db.execute(
                "SELECT c.*,s.status,s.actual_micro,s.provider_id FROM provider_calls c LEFT JOIN call_settlements s ON s.job_id=c.job_id WHERE c.job_id=?",
                (entry["job_id"],),
            ).fetchone()
            if row is None:
                raise Conflict("billing_call_missing")
            if entry.get("currency", "USD") != row["currency"]:
                raise Conflict("billing_currency_mismatch")
            identity_matches = (
                bool(row["provider_id"]) and row["provider_id"] == entry["provider_id"]
            )
            results.append(
                {
                    "currency": row["currency"],
                    "job_id": entry["job_id"],
                    "ledger_state": row["status"] or "RESERVED",
                    "reserved_micro": row["reserved_micro"],
                    "usage_calculated_micro": row["actual_micro"],
                    "submitted_charge_micro": entry["billed_micro"],
                    "identity_matches": identity_matches,
                    "amount_matches": row["actual_micro"] == entry["billed_micro"],
                    "conservative_exposure_micro": max(
                        row["reserved_micro"],
                        row["actual_micro"] or 0,
                        entry["billed_micro"],
                    ),
                    "requires_review": not identity_matches
                    or row["status"] != "REPORTED"
                    or row["actual_micro"] != entry["billed_micro"],
                }
            )
    return {
        "schema": "agro.v7.billing-review/v1",
        "evidence_manifest_sha256": hashlib.sha256(
            canonical(evidence).encode()
        ).hexdigest(),
        "externally_verified": False,
        "ledger_changed": False,
        "live_hold": True,
        "entries": results,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("health")
    sub.add_parser("migrate")
    for name in ("backup", "restore"):
        p = sub.add_parser(name)
        p.add_argument("--destination", type=Path, required=True)
    p = sub.add_parser("reconcile")
    p.add_argument("--evidence", type=Path, required=True)
    p = sub.add_parser("record-reconciliation")
    p.add_argument("--evidence", type=Path, required=True)
    p.add_argument("--actor", required=True)
    args = parser.parse_args()
    store = Store(args.database)
    try:
        if args.command == "migrate":
            store.migrate()
            result = {"schema_version": SCHEMA_VERSION, "network_calls": 0}
        elif args.command == "health":
            result = health(store)
        elif args.command in ("reconcile", "record-reconciliation"):
            if args.evidence.stat().st_size > 1_000_000:
                raise Conflict("billing_evidence_size")
            evidence = strict_json(args.evidence.read_bytes())
            result = (
                budget.record_reconciliation(
                    store, evidence, actor=Actor(args.actor, "admin")
                )
                if args.command == "record-reconciliation"
                else reconciliation_report(store, evidence)
            )
        else:
            result = backup(store, args.destination, restore=args.command == "restore")
    except (ValueError, OSError, sqlite3.Error):
        parser.exit(
            2,
            "Maintenance refused; verify private paths, capacity and input contract. No retry of external operations.\n",
        )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.command == "health" and result["alerts"]:
        raise SystemExit(2)


if __name__ == "__main__":
    main()


def provider_budget_review(evidence, *, new_reserve_micro, aggregate_micro):
    """Conservative preflight evidence gate; does not authorize or release funds."""
    if any(type(v) is not int or v < 0 for v in (new_reserve_micro, aggregate_micro)):
        raise Conflict("invalid_budget_review_amount")
    if evidence is None:
        return {"decision": "NO_GO", "reason": "provider_budget_unavailable"}
    if evidence.get("provider") != "proxyapi" or evidence.get("currency") != "RUB":
        raise Conflict("provider_currency_scope_mismatch")
    if evidence.get("source") != "authenticated_balance":
        return {"decision": "NO_GO", "reason": "provider_budget_not_authenticated"}
    values = [evidence.get("limit_micro"), evidence.get("remaining_micro")]
    if any(type(v) is not int or v < 0 for v in values):
        return {"decision": "NO_GO", "reason": "provider_budget_values_unavailable"}
    if values[1] > values[0]:
        return {"decision": "NO_GO", "reason": "provider_budget_inconsistent"}
    # Historical local reserves are not provider spending or key utilization.
    # The local aggregate ceiling remains independently enforced by reservations.
    if values[1] < new_reserve_micro:
        return {"decision": "NO_GO", "reason": "provider_budget_insufficient"}
    return {
        "decision": "PASS",
        "reason": "budget_evidence_covers_proposal",
        "provider_hard_cap_verified": False,
    }
