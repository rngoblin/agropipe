#!/usr/bin/env python3
"""Read-only retention inventory and explicit operational cleanup."""
from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import webhook_ingress
from server_boundary.durable_store import SQLiteBJobStore
from server_boundary.replay import SQLiteReplayStore
from state_atomicity import canonical_json_bytes, recovery_snapshot_lock


INVENTORY_SCHEMA = "agro.retention-inventory/v1.0"


def _path_metrics(paths: list[Path]) -> dict[str, Any]:
    files: list[Path] = []
    for root in paths:
        if root.is_file():
            files.append(root)
        elif root.is_dir():
            files.extend(path for path in root.rglob("*") if path.is_file())
    unique = sorted(set(files))
    return {
        "count": len(unique),
        "size_bytes": sum(path.stat().st_size for path in unique),
        "oldest": (
            datetime.fromtimestamp(
                min(path.stat().st_mtime for path in unique), timezone.utc
            ).isoformat()
            if unique
            else None
        ),
    }


def _row(
    name: str,
    paths: list[Path],
    *,
    authoritative: bool,
    pii: bool,
    retention: str,
    cleanup: str,
    recovery_dependency: str,
) -> dict[str, Any]:
    return {
        "store": name,
        "authoritative": authoritative,
        "contains_pii": pii,
        "retention": retention,
        "cleanup": cleanup,
        "recovery_dependency": recovery_dependency,
        **_path_metrics(paths),
    }


def _b_diagnostics_readonly(database: Path) -> dict[str, Any]:
    if not database.is_file():
        return {"jobs": 0, "tombstones": 0, "oldest_updated_at": None}
    connection = sqlite3.connect(
        f"file:{database.resolve()}?mode=ro", uri=True, timeout=2
    )
    try:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        jobs, oldest = (0, None)
        if "jobs" in tables:
            jobs, oldest = connection.execute(
                "SELECT COUNT(*), MIN(updated_at) FROM jobs"
            ).fetchone()
        tombstones = (
            connection.execute("SELECT COUNT(*) FROM job_tombstones").fetchone()[0]
            if "job_tombstones" in tables
            else 0
        )
        return {
            "jobs": int(jobs),
            "tombstones": int(tombstones),
            "oldest_updated_at": oldest,
        }
    finally:
        connection.close()


def retention_inventory(
    repo_root: Path,
    *,
    b_database: Path | None = None,
) -> dict[str, Any]:
    root = Path(repo_root).resolve()
    cases = root / "cases"
    state = root / ".state"
    case_dirs = [
        path
        for path in cases.iterdir()
        if path.is_dir() and not path.name.startswith(("_", "."))
    ] if cases.is_dir() else []
    rows = [
        _row(
            "server_a.ingress_sqlite",
            [state / "webhook_ingress.sqlite3"],
            authoritative=True,
            pii=True,
            retention="payload 30 days; identity tombstone retained",
            cleanup="automatic payload redaction in ingress worker",
            recovery_dependency="pending payloads and event identity are required",
        ),
        _row(
            "server_a.client_cases",
            case_dirs,
            authoritative=True,
            pii=True,
            retention="unbounded pending product and legal policy",
            cleanup="warning and measurement only; no automatic deletion",
            recovery_dependency="full authoritative client record",
        ),
        _row(
            "server_a.drafts",
            [cases / "_draft", cases / "_draft_abandoned"],
            authoritative=True,
            pii=True,
            retention="stale drafts archived by configured intake policy",
            cleanup="no automatic destructive deletion",
            recovery_dependency="required until assembled or explicitly reconciled",
        ),
        _row(
            "server_a.remote_jobs",
            [path / "remote_jobs" for path in case_dirs],
            authoritative=True,
            pii=False,
            retention="bound to parent case lifecycle",
            cleanup="no independent cleanup while case exists",
            recovery_dependency="correlation, transition and conflict evidence",
        ),
        _row(
            "server_a.audit",
            [state / "dashboard_audit.jsonl", state / "dashboard_audit.jsonl.checkpoint.json"],
            authoritative=True,
            pii=True,
            retention="append-only; size warning; archival policy required",
            cleanup="no automatic deletion of audit evidence",
            recovery_dependency="operator action proof and reconciliation",
        ),
        _row(
            "server_a.delivery_and_approval_history",
            [
                path / "approval_history" for path in case_dirs
            ] + [path / "delivery_history" for path in case_dirs],
            authoritative=True,
            pii=True,
            retention="bound to parent case lifecycle",
            cleanup="no independent cleanup",
            recovery_dependency="prevents blind resend and approval drift",
        ),
        _row(
            "server_a.immutable_spools_and_manifests",
            case_dirs,
            authoritative=True,
            pii=True,
            retention="bound to parent case lifecycle",
            cleanup="no independent cleanup",
            recovery_dependency="exact delivered bytes and build provenance",
        ),
        _row(
            "server_a.cache_and_thumbnails",
            [root / ".cache", state / "thumbnails"],
            authoritative=False,
            pii=True,
            retention="regenerable and safe to remove after operator review",
            cleanup="explicit cache cleanup",
            recovery_dependency="none",
        ),
        _row(
            "server_a.backups",
            [root / "backups", state / "offhost-backups"],
            authoritative=True,
            pii=True,
            retention="generation policy managed by backup subsystem",
            cleanup="verified-generation retention only",
            recovery_dependency="disaster recovery source",
        ),
    ]
    if b_database is not None:
        database = Path(b_database).resolve()
        diagnostics = _b_diagnostics_readonly(database)
        rows.append({
            "store": "server_b.jobs_attempts_results_tombstones",
            "authoritative": True,
            "contains_pii": False,
            "retention": "terminal 30 days; tombstone 90 days; ambiguous retained",
            "cleanup": "ServerBService maintenance hook",
            "recovery_dependency": "idempotency and result reconciliation",
            "count": int(diagnostics["jobs"]) + int(diagnostics["tombstones"]),
            "size_bytes": database.stat().st_size if database.is_file() else 0,
            "oldest": diagnostics["oldest_updated_at"],
        })
        rows.append({
            "store": "server_b.replay_nonce",
            "authoritative": True,
            "contains_pii": False,
            "retention": "signed envelope expiry plus clock skew",
            "cleanup": "ServerBService maintenance hook",
            "recovery_dependency": "replay rejection window",
            **_path_metrics([database]),
        })
    return {
        "schema": INVENTORY_SCHEMA,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "stores": rows,
    }


def cleanup_operational(
    repo_root: Path,
    *,
    b_database: Path | None,
    now: datetime,
) -> dict[str, int]:
    root = Path(repo_root).resolve()
    result = {"ingress_payloads_redacted": 0, "b_jobs_expired": 0,
              "b_jobs_removed": 0, "b_tombstones_removed": 0,
              "b_replay_removed": 0}
    with recovery_snapshot_lock(root, exclusive=False):
        ingress_path = root / ".state" / "webhook_ingress.sqlite3"
        if ingress_path.is_file():
            result["ingress_payloads_redacted"] = webhook_ingress.IngressStore(
                ingress_path
            ).redact_processed_payloads(30)
        if b_database is not None and Path(b_database).is_file():
            store = SQLiteBJobStore(b_database)
            result["b_jobs_expired"] = store.expire_due_jobs(now)
            removed = store.cleanup_terminal(
                now, terminal_retention_days=30, tombstone_retention_days=90
            )
            result["b_jobs_removed"] = removed["jobs_removed"]
            result["b_tombstones_removed"] = removed["tombstones_removed"]
            result["b_replay_removed"] = SQLiteReplayStore(b_database).cleanup(now)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("report", "cleanup-operational"))
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).parent)
    parser.add_argument("--b-database", type=Path)
    args = parser.parse_args(argv)
    if args.action == "report":
        payload = retention_inventory(args.repo_root, b_database=args.b_database)
    else:
        payload = cleanup_operational(
            args.repo_root,
            b_database=args.b_database,
            now=datetime.now(timezone.utc),
        )
    print(canonical_json_bytes(payload).decode("utf-8"), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
