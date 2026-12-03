"""Checked, separately approved local activation. Never changes MAX/nginx routes."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import pwd
from contextlib import contextmanager
import sqlite3
import subprocess
import time
import urllib.request

from . import budget, completed_handoff
from .store import Store, Conflict
from .proxyapi_balance import inspect

ROOT = Path("/home/nikita/agroscan-v7")
DB = ROOT / "state/pilot.sqlite"
MANIFEST = ROOT / "state/legacy-guard.json"
BASE = Path(
    "/home/nikita/agropipe-r10/releases/12b81869e832fc7e04408f7f6f72b7cae39ab59c"
)
DROP = Path("/etc/systemd/system/agropipe-bot.service.d/90-v7-handoff-guard.conf")
ENVFILES = [
    Path("/etc/agropipe") / p / "A-and-dashboard.env"
    for p in (
        "v63-c164395273bd",
        "hotfix-40e35bf",
        "singlecase-5f47ff8",
        "showcase-0a0a53e",
        "beta-d86a42d",
        "openai-1464c6c",
    )
]


@contextmanager
def service_identity():
    prior = os.geteuid()
    if prior == 0:
        os.seteuid(pwd.getpwnam("nikita").pw_uid)
    try:
        yield
    finally:
        if prior == 0:
            os.seteuid(0)


def check():
    from dotenv import dotenv_values

    s = Store(DB)
    doc = json.loads(MANIFEST.read_text())
    release = Path(doc["release"])
    for rel, digest in doc["files"].items():
        if hashlib.sha256((release / rel).read_bytes()).hexdigest() != digest:
            raise Conflict("guard_release_hash")
    working = subprocess.check_output(
        [
            "systemctl",
            "show",
            "agropipe-bot.service",
            "-p",
            "WorkingDirectory",
            "--value",
        ],
        text=True,
    ).strip()
    if working not in (str(BASE), str(release)):
        raise Conflict("legacy_baseline_changed")
    pid = subprocess.check_output(
        ["systemctl", "show", "agropipe-bot.service", "-p", "MainPID", "--value"],
        text=True,
    ).strip()
    env = set(Path("/proc/" + pid + "/environ").read_bytes().split(b"\0"))
    if not {
        b"AGROSCAN_ACCESS_MODE=open_beta",
        b"AGROPIPE_DEPLOYMENT_FINANCIAL_HOLD=1",
        b"AGROPIPE_CASES_DIR=/home/nikita/agropipe/cases",
        b"AGROPIPE_STATE_DIR=/home/nikita/agropipe/.state",
        b"AGROPIPE_INGRESS_DB=/home/nikita/agropipe/.state/webhook_ingress.sqlite3",
    }.issubset(env):
        raise Conflict("legacy_paths_or_holds_changed")
    with s.db() as db:
        policy = budget.policy_for(db)
        if policy.scope != "public_beta":
            raise Conflict("public_authority_required")
        budget._public_gate(s, db, policy)
        if policy.expires <= s.now() + 120:
            raise Conflict("financial_authority_expired_or_too_short")
        if tuple(
            db.execute("SELECT inference_hold,delivery_hold FROM controls").fetchone()
        ) != (1, 1):
            raise Conflict("preflight_requires_holds")
        if db.execute("SELECT enabled FROM completed_handoff_config").fetchone()[0]:
            raise Conflict("handoff_already_enabled")
    evidence = inspect(
        dotenv_values(ROOT / "secrets/proxyapi.env").get("AGROSCAN_V7_QWEN_API_KEY", "")
    )
    available = budget.summary(s)["additional_headroom_micro"]
    if (
        evidence.get("source") != "authenticated_balance"
        or evidence.get("remaining_micro", 0) < available
        or evidence.get("limit_micro", 0) < available
        or available < policy.case_micro
    ):
        raise Conflict("provider_headroom_insufficient_or_unverified")
    with urllib.request.urlopen("http://127.0.0.1:8077/health", timeout=5) as r:
        health = json.load(r)
    if (
        health["release"] != doc["v7_release"]
        or health["completed_handoff_enabled"]
        or health.get("intake_enabled")
        or not health["financial_hold"]
        or not health.get("inference_executor")
        or not health.get("delivery_executor")
    ):
        raise Conflict("isolated_release_holds_or_executors_mismatch")
    return s, doc, available


def backup(s):
    """Private backups; rollback does NOT restore stale databases over new events."""
    dest = ROOT / "backups" / ("handoff-" + str(time.time_ns()))
    dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    dest.mkdir(mode=0o700)
    account = pwd.getpwnam("nikita")
    os.chown(dest.parent, account.pw_uid, account.pw_gid)
    os.chown(dest, account.pw_uid, account.pw_gid)
    files = ENVFILES + [
        Path("/etc/systemd/system/agropipe-bot.service"),
        ROOT / "state/service.env",
        Path("/home/nikita/.config/systemd/user/agroscan-v7-isolated.service"),
    ]
    if DROP.exists():
        files.append(DROP)
    hashes = {}
    for i, src in enumerate(files):
        raw = src.read_bytes()
        target = dest / f"config-{i}"
        target.write_bytes(raw)
        target.chmod(0o600)
        digest = hashlib.sha256(raw).hexdigest()
        if hashlib.sha256(target.read_bytes()).hexdigest() != digest:
            raise Conflict("backup_hash")
        hashes[str(src)] = {"backup": target.name, "sha256": digest}
    with service_identity():
        s.backup(dest / "v7.sqlite")
        restored = Store(dest / "v7.sqlite").backup(dest / "v7-restore-check.sqlite")
        if budget.summary(restored) != budget.summary(s):
            raise Conflict("backup_ledger_mismatch")
        with (
            sqlite3.connect(
                "file:/home/nikita/agropipe/.state/webhook_ingress.sqlite3?mode=ro",
                uri=True,
            ) as source,
            sqlite3.connect(dest / "v66-ingress.sqlite") as target,
        ):
            source.backup(target)
            if target.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise Conflict("legacy_backup_integrity")
    (dest / "manifest.json").write_text(json.dumps(hashes, indent=2))
    return dest


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--owner-approved", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    with service_identity():
        s, doc, available = check()
    if not args.owner_approved:
        print(
            json.dumps(
                {
                    "preflight": "PASS",
                    "headroom_micro": available,
                    "activation": "NOT_REQUESTED",
                    "root_backup_pending": True,
                    "inference_calls": 0,
                    "message_sends": 0,
                }
            )
        )
        return
    if os.geteuid() != 0:
        raise Conflict("administrative_session_required")
    dest = backup(s)
    previous = DROP.read_bytes() if DROP.exists() else None
    DROP.parent.mkdir(parents=True, exist_ok=True)
    DROP.write_text(
        "[Service]\nWorkingDirectory="
        + doc["release"]
        + "\nEnvironment=AGROPIPE_DEPLOYMENT_FINANCIAL_HOLD=1\n"
    )
    DROP.chmod(0o644)
    activated = False
    activation_invoked = False
    try:
        subprocess.run(["systemctl", "daemon-reload"], check=True)
        subprocess.run(["systemctl", "restart", "agropipe-bot.service"], check=True)
        for _ in range(30):
            if completed_handoff.guard_ready(str(MANIFEST)):
                try:
                    with urllib.request.urlopen(
                        "http://127.0.0.1:8000/health", timeout=2
                    ) as r:
                        if r.status == 200:
                            break
                except OSError:
                    pass
            time.sleep(1)
        else:
            raise Conflict("legacy_guard_health_failed")
        # A command running as nikita avoids root-owned SQLite WAL/SHM files.
        command = [
            "runuser",
            "-u",
            "nikita",
            "--",
            "env",
            "PYTHONPATH=" + doc["v7_path"],
            "/home/nikita/agropipe/.venv/bin/python",
            "-m",
            "agroscan_v7.handoff_operator",
            "activate",
            "--db",
            str(DB),
            "--guard-manifest",
            str(MANIFEST),
            "--owner-approved",
        ]
        activation_invoked = True
        subprocess.run(command, check=True)
        activated = True
        print(
            json.dumps(
                {
                    "activation": "PASS",
                    "backup": str(dest),
                    "webhook": "UNCHANGED",
                    "legacy_financial_hold": True,
                }
            )
        )
    finally:
        if not activated and activation_invoked:
            subprocess.run(
                [
                    "runuser",
                    "-u",
                    "nikita",
                    "--",
                    "env",
                    "PYTHONPATH=" + doc["v7_path"],
                    "/home/nikita/agropipe/.venv/bin/python",
                    "-m",
                    "agroscan_v7.handoff_operator",
                    "rollback",
                    "--db",
                    str(DB),
                ],
                check=True,
            )
            # Keep the installed legacy ownership guard: an acceptance may have
            # committed even when the command's acknowledgement was lost.
        elif not activated:
            # No ownership was transferred before this gate. Keep every DB and
            # source file in place; restore only the service configuration.
            if previous is None:
                DROP.unlink(missing_ok=True)
            else:
                DROP.write_bytes(previous)
            subprocess.run(["systemctl", "daemon-reload"], check=True)
            subprocess.run(["systemctl", "restart", "agropipe-bot.service"], check=True)


if __name__ == "__main__":
    main()
