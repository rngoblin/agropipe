"""Private detached canary launch and strictly read-only status. No retry loop."""

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import time


@contextmanager
def termination_signals():
    """Turn TERM into the same durable interruption path as terminal Ctrl+C."""

    def interrupted(signum, frame):
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGTERM, interrupted)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


def status(path):
    path = Path(path)
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        raise ValueError("private_database_required")
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        jobs = []
        for r in db.execute(
            "SELECT j.id,j.case_id,j.stage,j.state,j.deadline,j.attempts,c.created AS dispatched_at FROM jobs j LEFT JOIN dispatch_receipts c ON j.id=c.job_id ORDER BY j.rowid"
        ):
            row = dict(r)
            row["elapsed_since_dispatch_seconds"] = (
                max(0, time.time() - row["dispatched_at"])
                if row["dispatched_at"] is not None
                else None
            )
            row["elapsed_is_provider_latency"] = False
            jobs.append(row)
        events = [
            dict(r)
            for r in db.execute(
                "SELECT c.attempt_id,c.created,s.status,s.category,s.elapsed FROM provider_calls c LEFT JOIN call_settlements s ON c.job_id=s.job_id ORDER BY c.created DESC LIMIT 1"
            )
        ]
        return {
            "cases": [dict(r) for r in db.execute("SELECT id,state FROM cases")],
            "jobs": jobs,
            "last_recorded_provider_event": events[0] if events else None,
            "delivery_hold": bool(
                db.execute("SELECT delivery_hold FROM controls").fetchone()[0]
            ),
            "read_only": True,
        }


def detach(database, authorization, approval_sha256, *, output_tokens=1024):
    """A persistent exclusive launch marker prevents repeated operator launches."""
    if output_tokens not in (1024, 4096):
        raise ValueError("unsupported_output_limit")
    database, authorization = Path(database), Path(authorization)
    if not database.is_absolute() or not authorization.is_absolute():
        raise ValueError("absolute_paths_required")
    if database.parent.stat().st_mode & 0o077 or database.parent.is_symlink():
        raise ValueError("private_directory_required")
    if not os.environ.get("AGROSCAN_V7_QWEN_API_KEY"):
        raise ValueError("credential_required")
    snapshot = status(database)
    if snapshot["last_recorded_provider_event"] or not snapshot["delivery_hold"]:
        raise ValueError("fresh_isolated_case_required")
    marker = database.parent / "detached-launch.json"
    fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    # Marker deliberately remains even after failed launch; never auto-respawn.
    with os.fdopen(fd, "w") as record:
        record.write('{"state":"LAUNCHING"}\n')
        record.flush()
        os.fsync(record.fileno())
        logfd = os.open(
            database.parent / "detached-output.log",
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o600,
        )
        with os.fdopen(logfd, "wb") as output:
            child = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "agroscan_v7.canary",
                    "--database",
                    str(database),
                    "--output-tokens",
                    str(output_tokens),
                    "execute",
                    "--authorization",
                    str(authorization),
                    "--approval-sha256",
                    approval_sha256,
                ],
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=output,
                start_new_session=True,
                cwd=str(Path(__file__).resolve().parent.parent),
                close_fds=True,
            )
        record.seek(0)
        record.truncate()
        json.dump(
            {"state": "STARTED", "pid": child.pid, "created": time.time()}, record
        )
    return {"pid": child.pid, "automatic_restart": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--output-tokens", type=int, choices=(1024, 4096), default=1024)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status")
    launch = sub.add_parser("detach")
    launch.add_argument("--authorization", type=Path, required=True)
    launch.add_argument("--approval-sha256", required=True)
    args = parser.parse_args()
    try:
        result = (
            status(args.database)
            if args.command == "status"
            else detach(
                args.database,
                args.authorization,
                args.approval_sha256,
                output_tokens=args.output_tokens,
            )
        )
    except Exception:
        parser.exit(2, "Operator action refused; no automatic retry.\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
