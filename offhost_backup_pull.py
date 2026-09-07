#!/usr/bin/env python3
"""Pull, verify and retain encrypted Server A recovery backups on macOS."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from offhost_backup import (
    BackupError,
    STATUS_SCHEMA,
    exclusive_job_lock,
    iso_utc,
    load_receipt,
    parse_timestamp,
    utc_now,
    verify_encrypted_backup,
)
from state_atomicity import atomic_publish_generated, atomic_unlink, atomic_write_json


DEFAULT_SSH_ALIAS = "agropipe"
DEFAULT_REMOTE_REPO = "/home/nikita/agropipe"
DEFAULT_REMOTE_SPOOL = "/home/nikita/.local/state/agropipe/offhost-spool"
DEFAULT_DESTINATION = Path.home() / "agropipe_backup" / "server_a_offhost"
DEFAULT_LOCAL_STATUS = Path.home() / ".local" / "state" / "agropipe" / "offhost_backup_status.json"
DEFAULT_LOCK = Path.home() / ".local" / "state" / "agropipe" / "offhost_backup_pull.lock"
DEFAULT_PRIVATE_KEY = Path.home() / ".config" / "agropipe" / "offhost-backup-private.pem"
DEFAULT_RECIPIENT_CERTIFICATE = Path.home() / ".config" / "agropipe" / "offhost-backup-public.pem"
SSH_TIMEOUT_SECONDS = 360
TRANSFER_TIMEOUT_SECONDS = 300
SAFE_BACKUP_NAME = re.compile(r"^agropipe_[0-9]{8}T[0-9]{6}Z_[0-9a-f]{8}$")


def _run(
    args: list[str],
    *,
    timeout: int,
    input_text: str | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout,
        input=input_text,
    )


def _parse_remote_json(result: subprocess.CompletedProcess[str], error_code: str) -> dict[str, Any]:
    if result.returncode != 0:
        raise BackupError(error_code)
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    if not lines:
        raise BackupError(error_code)
    try:
        payload = json.loads(lines[-1])
    except json.JSONDecodeError as exc:
        raise BackupError(error_code) from exc
    if not isinstance(payload, dict) or payload.get("status") == "error":
        raise BackupError(payload.get("code", error_code) if isinstance(payload, dict) else error_code)
    return payload


def _remote_command(ssh_alias: str, remote_repo: str, args: list[str]) -> list[str]:
    safe_repo = remote_repo.replace("'", "'\"'\"'")
    command = "cd '" + safe_repo + "' && .venv/bin/python offhost_backup.py " + " ".join(args)
    return ["ssh", ssh_alias, command]


def _copy_atomic(source: Path, destination: Path) -> None:
    atomic_publish_generated(
        destination,
        lambda temporary: shutil.copy2(source, temporary),
        mode=0o600,
    )


def _local_status(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) and payload.get("schema") == STATUS_SCHEMA else None


def _sync_status(
    status: dict[str, Any],
    *,
    ssh_alias: str,
    remote_repo: str,
) -> None:
    result = _run(
        _remote_command(ssh_alias, remote_repo, ["record-status"]),
        timeout=60,
        input_text=json.dumps(status, ensure_ascii=False, sort_keys=True),
    )
    _parse_remote_json(result, "status_sync_failed")


def _receipt_pairs(destination: Path) -> list[tuple[datetime, Path, Path, dict[str, Any]]]:
    rows = []
    for receipt_path in destination.glob("agropipe_*.receipt.json"):
        try:
            receipt = load_receipt(receipt_path)
        except BackupError:
            continue
        cipher_path = destination / receipt["cipher_filename"]
        if not cipher_path.is_file():
            continue
        rows.append((parse_timestamp(receipt["created_at"]), cipher_path, receipt_path, receipt))
    rows.sort(reverse=True)
    return rows


def apply_retention(destination: Path, *, now: datetime | None = None) -> dict[str, int]:
    """Keep hourly 24 h, daily 14 d, weekly 8 weeks and monthly 12 months."""
    now = now or utc_now()
    kept: set[str] = set()
    deleted = 0
    buckets: set[tuple[Any, ...]] = set()
    rows = _receipt_pairs(destination)
    for index, (created, cipher, receipt_path, receipt) in enumerate(rows):
        age = now - created
        if index == 0 or age <= timedelta(hours=24):
            bucket = ("hourly", receipt["backup_id"])
        elif age <= timedelta(days=14):
            bucket = ("daily", created.date().isoformat())
        elif age <= timedelta(weeks=8):
            iso = created.isocalendar()
            bucket = ("weekly", iso.year, iso.week)
        elif age <= timedelta(days=365):
            bucket = ("monthly", created.year, created.month)
        else:
            bucket = ("expired", receipt["backup_id"])
        should_keep = bucket[0] != "expired" and bucket not in buckets
        if should_keep:
            buckets.add(bucket)
            kept.add(receipt["backup_id"])
            continue
        atomic_unlink(cipher)
        atomic_unlink(receipt_path)
        deleted += 1
    return {"kept": len(kept), "deleted": deleted}


def pull_once(
    *,
    ssh_alias: str = DEFAULT_SSH_ALIAS,
    remote_repo: str = DEFAULT_REMOTE_REPO,
    remote_spool: str = DEFAULT_REMOTE_SPOOL,
    destination: Path = DEFAULT_DESTINATION,
    status_path: Path = DEFAULT_LOCAL_STATUS,
    lock_path: Path = DEFAULT_LOCK,
    private_key: Path = DEFAULT_PRIVATE_KEY,
    recipient_certificate: Path = DEFAULT_RECIPIENT_CERTIFICATE,
    now: datetime | None = None,
) -> dict[str, Any]:
    started = time.monotonic()
    fixed_now = now
    destination.mkdir(parents=True, exist_ok=True, mode=0o700)
    destination.chmod(0o700)
    status_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with exclusive_job_lock(lock_path):
        create_started = time.monotonic()
        remote_result = _run(
            _remote_command(ssh_alias, remote_repo, ["create"]),
            timeout=SSH_TIMEOUT_SECONDS,
        )
        receipt = _parse_remote_json(remote_result, "remote_create_failed")
        create_duration = time.monotonic() - create_started
        backup_id = receipt.get("backup_id", "")
        if not isinstance(backup_id, str) or not SAFE_BACKUP_NAME.fullmatch(backup_id):
            raise BackupError("remote_backup_id_invalid")
        cipher_name = receipt.get("cipher_filename")
        expected_cipher = f"{backup_id}.tar.gz.cms"
        if cipher_name != expected_cipher:
            raise BackupError("remote_cipher_filename_invalid")
        receipt_name = f"{backup_id}.receipt.json"

        with tempfile.TemporaryDirectory(prefix=".offhost-pull-", dir=destination) as temporary:
            temporary_path = Path(temporary)
            transfer_started = time.monotonic()
            for filename in (cipher_name, receipt_name):
                result = _run(
                    [
                        "rsync",
                        "-az",
                        "-c",
                        f"{ssh_alias}:{remote_spool}/{filename}",
                        f"{temporary_path}/",
                    ],
                    timeout=TRANSFER_TIMEOUT_SECONDS,
                )
                if result.returncode != 0:
                    raise BackupError("offhost_transfer_failed")
            transfer_duration = time.monotonic() - transfer_started
            local_cipher = temporary_path / cipher_name
            local_receipt = temporary_path / receipt_name
            copied_receipt = load_receipt(local_receipt)
            if copied_receipt["backup_id"] != backup_id:
                raise BackupError("transferred_receipt_mismatch")
            verification = verify_encrypted_backup(
                local_cipher,
                local_receipt,
                private_key=private_key,
                recipient_certificate=recipient_certificate,
                now=fixed_now or utc_now(),
            )
            final_cipher = destination / cipher_name
            final_receipt = destination / receipt_name
            _copy_atomic(local_cipher, final_cipher)
            _copy_atomic(local_receipt, final_receipt)

        last_verified = {
            key: verification[key]
            for key in (
                "backup_id",
                "created_at",
                "verified_at",
                "destination_class",
                "server_commit",
                "cipher_sha256",
                "compressed_size",
                "encrypted_size",
                "manifest_sha256",
                "file_count",
                "rpo_seconds",
                "rto_seconds",
            )
        }
        last_verified.update(
            {
                "create_duration_seconds": round(create_duration, 3),
                "upload_duration_seconds": round(transfer_duration, 3),
                "destination_path": str(destination),
            }
        )
        status = {
            "schema": STATUS_SCHEMA,
            "last_attempt_at": verification["verified_at"],
            "last_attempt_result": "success",
            "last_error_code": None,
            "last_verified": last_verified,
        }
        atomic_write_json(status_path, status, mode=0o600)
        _sync_status(status, ssh_alias=ssh_alias, remote_repo=remote_repo)
        retention = apply_retention(
            destination,
            now=fixed_now or parse_timestamp(verification["verified_at"]),
        )
        return {
            "status": "success",
            "backup_id": backup_id,
            "compressed_size": verification["compressed_size"],
            "encrypted_size": verification["encrypted_size"],
            "file_count": verification["file_count"],
            "rpo_seconds": verification["rpo_seconds"],
            "rto_seconds": verification["rto_seconds"],
            "create_duration_seconds": round(create_duration, 3),
            "upload_duration_seconds": round(transfer_duration, 3),
            "total_duration_seconds": round(time.monotonic() - started, 3),
            "sqlite_quick_check": verification["sqlite_quick_check"],
            "audit_chain": verification["audit_chain"],
            "scanner_ok": verification["scanner"]["ok"],
            "retention": retention,
        }


def failure_status(
    code: str,
    *,
    status_path: Path,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or utc_now()
    previous = _local_status(status_path) or {}
    status = {
        "schema": STATUS_SCHEMA,
        "last_attempt_at": iso_utc(now),
        "last_attempt_result": "failure",
        "last_error_code": code,
        "last_verified": previous.get("last_verified"),
    }
    atomic_write_json(status_path, status, mode=0o600)
    return status


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ssh-alias", default=DEFAULT_SSH_ALIAS)
    parser.add_argument("--remote-repo", default=DEFAULT_REMOTE_REPO)
    parser.add_argument("--remote-spool", default=DEFAULT_REMOTE_SPOOL)
    parser.add_argument("--destination", type=Path, default=DEFAULT_DESTINATION)
    parser.add_argument("--status", type=Path, default=DEFAULT_LOCAL_STATUS)
    parser.add_argument("--lock", type=Path, default=DEFAULT_LOCK)
    parser.add_argument("--private-key", type=Path, default=DEFAULT_PRIVATE_KEY)
    parser.add_argument(
        "--recipient-certificate",
        type=Path,
        default=DEFAULT_RECIPIENT_CERTIFICATE,
    )
    args = parser.parse_args(argv)
    try:
        result = pull_once(
            ssh_alias=args.ssh_alias,
            remote_repo=args.remote_repo,
            remote_spool=args.remote_spool,
            destination=args.destination,
            status_path=args.status,
            lock_path=args.lock,
            private_key=args.private_key,
            recipient_certificate=args.recipient_certificate,
        )
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 0
    except (BackupError, OSError, subprocess.SubprocessError) as exc:
        if isinstance(exc, BackupError):
            code = exc.code
        elif isinstance(exc, subprocess.TimeoutExpired):
            code = "offhost_backup_timeout"
        else:
            code = "offhost_io_failed"
        status = failure_status(code, status_path=args.status)
        try:
            _sync_status(status, ssh_alias=args.ssh_alias, remote_repo=args.remote_repo)
        except Exception:
            pass
        print(json.dumps({"status": "error", "code": code}, sort_keys=True))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
