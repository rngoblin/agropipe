#!/usr/bin/env python3
"""Encrypted full recovery snapshots for Server A.

The server owns snapshot creation and encrypts with a public X.509 certificate. The
private key is intentionally absent from Server A. A pull-side process copies
the ciphertext to an independent host, decrypts it in a disposable directory
and verifies every artifact before reporting the backup as usable.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Iterator

import case_state
from dashboard.audit import AuditLog
from state_atomicity import (
    atomic_publish_generated,
    atomic_unlink,
    atomic_write_json,
    canonical_json_bytes,
    case_tree_lock,
    is_atomic_temporary,
    recovery_snapshot_lock,
    sha256_bytes,
    sha256_file,
    state_lock,
)


BACKUP_SCHEMA = "agro.offhost-backup/v1.0"
RECOVERY_EPOCH_SCHEMA = "agro.recovery-epoch/v1.0"
RECEIPT_SCHEMA = "agro.offhost-backup-receipt/v1.0"
STATUS_SCHEMA = "agro.offhost-backup-status/v1.0"
TOOL_VERSION = "1.0"
ENCRYPTION_FORMAT = "CMS"
ENCRYPTION_MODE = "AES-256-GCM"
DESTINATION_CLASS = "operator_mac_off_host"
REMOTE_SPOOL_KEEP = 3
MAX_STATUS_BYTES = 64 * 1024
SAFE_BACKUP_ID = re.compile(r"^agropipe_[0-9]{8}T[0-9]{6}Z_[0-9a-f]{8}$")
SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")


class BackupError(RuntimeError):
    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class CreatedBackup:
    cipher_path: Path
    receipt_path: Path
    receipt: dict[str, Any]


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso_utc(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat(timespec="milliseconds")


def parse_timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timestamp must include timezone")
    return parsed.astimezone(timezone.utc)


def _run(
    args: list[str],
    *,
    timeout: int = 120,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
    )


def _openssl_binary() -> str:
    configured = os.environ.get("AGROPIPE_OPENSSL")
    candidates: list[str] = []
    if configured:
        candidates.append(configured)
    if sys.platform == "darwin":
        candidates.extend(
            [
                "/opt/homebrew/bin/openssl",
                "/usr/local/bin/openssl",
            ]
        )
    discovered = shutil.which("openssl")
    if discovered:
        candidates.append(discovered)
    for candidate in dict.fromkeys(candidates):
        candidate_path = Path(candidate)
        if candidate_path.is_file() and os.access(candidate_path, os.X_OK):
            return str(candidate_path)
    raise BackupError("openssl_unavailable")


@contextmanager
def exclusive_job_lock(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        os.fchmod(descriptor, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise BackupError("backup_already_running") from exc
        yield
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def _copy_cases(cases_dir: Path, target: Path) -> None:
    if not cases_dir.is_dir():
        raise BackupError("cases_missing", str(cases_dir))
    with case_tree_lock(cases_dir):
        mutations = sorted(cases_dir.rglob(case_state.MUTATION_FILENAME))
        if mutations:
            raise BackupError("active_case_mutation", mutations[0].parent.name)
        for path in cases_dir.rglob("*"):
            if path.is_symlink():
                raise BackupError("case_symlink_rejected", str(path.relative_to(cases_dir)))
            if path.is_file() and path.name in {
                ".env",
                "dashboard.env",
                "offhost-backup-private.pem",
            }:
                raise BackupError(
                    "case_secret_material_detected",
                    str(path.relative_to(cases_dir)),
                )

        def ignore(_directory: str, names: list[str]) -> set[str]:
            rejected = set()
            for name in names:
                if name.endswith(".casebuild") or is_atomic_temporary(Path(name)):
                    rejected.add(name)
            return rejected

        shutil.copytree(cases_dir, target, copy_function=shutil.copy2, ignore=ignore)


def _sqlite_snapshot(source_path: Path, target_path: Path) -> dict[str, Any]:
    if not source_path.is_file():
        raise BackupError("ingress_database_missing", str(source_path))
    source = sqlite3.connect(
        f"file:{source_path.resolve()}?mode=ro", uri=True, timeout=5
    )
    target = sqlite3.connect(target_path)
    try:
        source.backup(target)
        target.commit()
        quick_check = target.execute("PRAGMA quick_check").fetchone()[0]
        states = {
            row[0]: row[1]
            for row in target.execute(
                "SELECT state, COUNT(*) FROM ingress_events GROUP BY state"
            )
        }
        metrics = {
            row[0]: row[1]
            for row in target.execute("SELECT metric, value FROM ingress_metrics")
        }
        conflicts = target.execute(
            "SELECT COUNT(*) FROM ingress_conflicts"
        ).fetchone()[0]
        columns = {
            row[1] for row in target.execute("PRAGMA table_info(ingress_events)")
        }
        high_water = target.execute(
            "SELECT COALESCE(MAX(rowid), 0) FROM ingress_events"
        ).fetchone()[0]
        required_effects: list[dict[str, str]] = []
        processed_without_effect = 0
        if "effect_required" in columns:
            required_effects = [
                {"event_key": row[0], "payload_hash": row[1]}
                for row in target.execute(
                    """
                    SELECT e.event_key, e.payload_hash
                    FROM ingress_events e
                    JOIN ingress_effects x ON x.event_key = e.event_key
                    WHERE e.state = 'processed' AND e.effect_required = 1
                      AND x.payload_hash = e.payload_hash
                    ORDER BY e.rowid
                    """
                )
            ]
            processed_without_effect = target.execute(
                """
                SELECT COUNT(*) FROM ingress_events e
                WHERE e.state = 'processed' AND e.effect_required = 1
                  AND NOT EXISTS (
                    SELECT 1 FROM ingress_effects x
                    WHERE x.event_key = e.event_key
                      AND x.payload_hash = e.payload_hash
                  )
                """
            ).fetchone()[0]
    finally:
        target.close()
        source.close()
    target_path.chmod(0o600)
    if quick_check != "ok":
        raise BackupError("ingress_snapshot_invalid", str(quick_check))
    return {
        "quick_check": quick_check,
        "states": states,
        "metrics": metrics,
        "conflicts": conflicts,
        "high_water": int(high_water),
        "processed_without_effect": int(processed_without_effect),
        "required_effects": required_effects,
    }


def _audit_snapshot(source_path: Path, target_path: Path) -> dict[str, Any]:
    if not source_path.is_file():
        raise BackupError("dashboard_audit_missing", str(source_path))
    checkpoint = source_path.with_name(source_path.name + ".checkpoint.json")
    with state_lock(source_path):
        shutil.copy2(source_path, target_path)
        if checkpoint.is_file():
            shutil.copy2(
                checkpoint,
                target_path.with_name(target_path.name + ".checkpoint.json"),
            )
    target_path.chmod(0o600)
    rows, error = AuditLog(target_path).recent(500)
    if error is not None:
        raise BackupError("dashboard_audit_invalid", error)
    diagnostics = AuditLog(target_path).diagnostics()
    return {
        "hash_chain": "valid",
        "rows": diagnostics["entry_count"],
        "last_hash": diagnostics["last_hash"],
    }


def _tree_fingerprint(root: Path) -> str:
    rows = []
    for path in sorted(root.rglob("*")):
        if path.is_file():
            rows.append(
                {
                    "path": path.relative_to(root).as_posix(),
                    "size": path.stat().st_size,
                    "sha256": sha256_file(path),
                }
            )
    return sha256_bytes(canonical_json_bytes(rows))


def _verify_effect_evidence(cases_root: Path, ingress: dict[str, Any]) -> None:
    for row in ingress.get("required_effects", []):
        event_key = row["event_key"]
        effect_path = (
            cases_root
            / "_ingress_effects"
            / f"{event_key.removeprefix('max:')}.json"
        )
        try:
            effect = json.loads(effect_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise BackupError("SNAPSHOT_INCONSISTENT", event_key[-12:]) from exc
        if (
            effect.get("schema") != "agro.ingress-business-effect/v1.0"
            or effect.get("event_key") != event_key
            or effect.get("payload_hash") != row["payload_hash"]
        ):
            raise BackupError("SNAPSHOT_INCONSISTENT", event_key[-12:])


def _git_provenance(repo_root: Path) -> dict[str, Any]:
    commit = _run(["git", "-C", str(repo_root), "rev-parse", "HEAD"], timeout=10)
    status = _run(
        ["git", "-C", str(repo_root), "status", "--short", "--untracked-files=no"],
        timeout=10,
    )
    if commit.returncode != 0 or status.returncode != 0:
        raise BackupError("git_provenance_unavailable")
    dirty = bool(status.stdout.strip())
    if dirty:
        raise BackupError("tracked_checkout_dirty")
    return {
        "commit": commit.stdout.strip(),
        "tracked_dirty": False,
        "repository": str(repo_root),
    }


def _file_manifest(payload_root: Path) -> list[dict[str, Any]]:
    rows = []
    for path in sorted(payload_root.rglob("*")):
        if not path.is_file():
            continue
        rows.append(
            {
                "path": path.relative_to(payload_root.parent).as_posix(),
                "size": path.stat().st_size,
                "sha256": sha256_file(path),
            }
        )
    return rows


def _case_revisions(cases_dir: Path) -> list[dict[str, Any]]:
    rows = []
    for case_dir in sorted(cases_dir.iterdir()):
        if not case_dir.is_dir() or case_dir.name.startswith(("_", ".")):
            continue
        publication = case_state.load_publication(case_dir)
        metadata_path = case_dir / case_state.OPERATOR_METADATA_FILENAME
        classification = "unclassified"
        if metadata_path.is_file():
            classification = case_state.load_operator_metadata(metadata_path)["classification"]
        rows.append(
            {
                "case_id": case_dir.name,
                "classification": classification,
                "publication_revision": publication["revision"] if publication else None,
                "publication_case_sha256": publication["case_sha256"] if publication else None,
                "workflow": {
                    name.lower(): (case_dir / name).is_file()
                    for name in ("APPROVED", "SEND_REQUESTED", "SENDING", "SENT", "STUCK")
                },
            }
        )
    return rows


def build_plain_bundle(
    repo_root: Path,
    work_dir: Path,
    *,
    backup_id: str,
    created_at: datetime,
    destination_class: str = DESTINATION_CLASS,
    fault_hook=None,
) -> tuple[Path, dict[str, Any], str]:
    repo_root = repo_root.resolve()
    payload = work_dir / "payload"
    cases_target = payload / "cases"
    state_target = payload / "state"
    release_target = payload / "release"
    state_target.mkdir(parents=True, mode=0o700)
    release_target.mkdir(parents=True, mode=0o700)

    provenance = _git_provenance(repo_root)
    started_at = utc_now()
    with recovery_snapshot_lock(repo_root, exclusive=True):
        _copy_cases(repo_root / "cases", cases_target)
        if fault_hook is not None:
            fault_hook("after_cases_copy", cases_target)
        audit = _audit_snapshot(
            repo_root / ".state" / "dashboard_audit.jsonl",
            state_target / "dashboard_audit.jsonl",
        )
        if fault_hook is not None:
            fault_hook("after_audit_snapshot", state_target)
        ingress = _sqlite_snapshot(
            repo_root / ".state" / "webhook_ingress.sqlite3",
            state_target / "webhook_ingress.sqlite3",
        )
        if fault_hook is not None:
            fault_hook("after_sqlite_snapshot", state_target)
        assembly_state = repo_root / ".state" / "case-assembly"
        if assembly_state.is_dir():
            shutil.copytree(
                assembly_state,
                state_target / "case-assembly",
                copy_function=shutil.copy2,
            )
        if ingress["processed_without_effect"]:
            raise BackupError("SNAPSHOT_INCONSISTENT", "ledger effect evidence missing")
        _verify_effect_evidence(cases_target, ingress)
        recovery_epoch = {
            "schema": RECOVERY_EPOCH_SCHEMA,
            "snapshot_id": backup_id,
            "status": "complete",
            "started_at": iso_utc(started_at),
            "completed_at": iso_utc(utc_now()),
            "ingress": {
                "high_water": ingress["high_water"],
                "states": ingress["states"],
                "processed_without_effect": ingress["processed_without_effect"],
                "required_effect_count": len(ingress["required_effects"]),
            },
            "case_state_fingerprint": _tree_fingerprint(cases_target),
            "audit": {
                "entry_count": audit["rows"],
                "last_hash": audit["last_hash"],
            },
            "source_commit": provenance["commit"],
            "included_datasets": [
                "cases_and_drafts",
                "ingress_ledger_and_effects",
                "approval_and_delivery_history",
                "immutable_delivery_spool",
                "publication_and_build_manifests",
                "remote_job_journals_and_conflict_evidence",
                "operator_metadata",
                "dashboard_audit_and_checkpoint",
            ],
        }
        atomic_write_json(
            state_target / "recovery_epoch.json", recovery_epoch, mode=0o600
        )
        if fault_hook is not None:
            fault_hook("after_recovery_epoch", state_target)
    release_payload = {
        "schema": "agro.server-a-release/v1.0",
        "commit": provenance["commit"],
        "required_external_secrets": [
            "MAX bot environment",
            "dashboard authentication environment",
            "off-host backup public recipient",
        ],
        "secrets_in_backup": False,
    }
    atomic_write_json(release_target / "production.json", release_payload, mode=0o600)

    scanner = case_state.scan_cases(cases_target)
    files = _file_manifest(payload)
    manifest: dict[str, Any] = {
        "schema": BACKUP_SCHEMA,
        "backup_id": backup_id,
        "created_at": iso_utc(created_at),
        "server_commit": provenance["commit"],
        "destination_class": destination_class,
        "tool_version": TOOL_VERSION,
        "included_datasets": [
            "cases",
            "webhook_ingress_sqlite",
            "dashboard_audit",
            "release_provenance",
        ],
        "excluded_secrets": [
            ".env",
            "dashboard.env",
            "private encryption keys",
            "MAX credentials",
        ],
        "encryption_required": {
            "format": ENCRYPTION_FORMAT,
            "mode": ENCRYPTION_MODE,
        },
        "file_count": len(files),
        "total_plaintext_bytes": sum(row["size"] for row in files),
        "files": files,
        "case_revisions": _case_revisions(cases_target),
        "ingress": ingress,
        "dashboard_audit": audit,
        "recovery_epoch": recovery_epoch,
        "case_scanner": scanner,
    }
    manifest_path = work_dir / "manifest.json"
    atomic_write_json(manifest_path, manifest, mode=0o600)
    manifest_sha256 = sha256_bytes(canonical_json_bytes(manifest))
    bundle = work_dir / f"{backup_id}.tar.gz"

    def write_tar(temporary: Path) -> None:
        with tarfile.open(temporary, "w:gz") as archive:
            archive.add(manifest_path, arcname="manifest.json", recursive=False)
            archive.add(payload, arcname="payload")

    def validate_tar(candidate: Path) -> None:
        with tarfile.open(candidate, "r:gz") as archive:
            names = {member.name for member in archive.getmembers()}
            if "manifest.json" not in names or "payload" not in names:
                raise BackupError("bundle_layout_invalid")

    atomic_publish_generated(bundle, write_tar, validator=validate_tar, mode=0o600)
    return bundle, manifest, manifest_sha256


def _recipient_fingerprint(recipient_certificate: Path) -> str:
    result = _run(
        [
            _openssl_binary(),
            "x509",
            "-in",
            str(recipient_certificate),
            "-noout",
            "-fingerprint",
            "-sha256",
        ],
        timeout=30,
    )
    if result.returncode != 0:
        raise BackupError("recipient_certificate_invalid")
    if "=" not in result.stdout:
        raise BackupError("recipient_fingerprint_missing")
    fingerprint = result.stdout.split("=", 1)[1].strip().replace(":", "").lower()
    if len(fingerprint) != 64 or any(char not in "0123456789abcdef" for char in fingerprint):
        raise BackupError("recipient_fingerprint_invalid")
    return fingerprint


def _encrypt_bundle(
    bundle: Path,
    destination: Path,
    recipient_certificate: Path,
) -> None:
    if not recipient_certificate.is_file():
        raise BackupError("recipient_certificate_missing", str(recipient_certificate))

    def writer(temporary: Path) -> None:
        result = _run(
            [
                _openssl_binary(),
                "cms",
                "-encrypt",
                "-binary",
                "-aes-256-gcm",
                "-in",
                str(bundle),
                "-outform",
                "DER",
                "-out",
                str(temporary),
                str(recipient_certificate),
            ],
            timeout=300,
        )
        if result.returncode != 0:
            raise BackupError("encryption_failed", result.stderr.strip()[-500:])

    def validator(candidate: Path) -> None:
        if candidate.stat().st_size <= 0:
            raise BackupError("ciphertext_empty")
        packet = _run(
            [
                _openssl_binary(),
                "cms",
                "-cmsout",
                "-inform",
                "DER",
                "-in",
                str(candidate),
                "-print",
            ],
            timeout=30,
        )
        packet_text = (packet.stdout + packet.stderr).lower()
        if packet.returncode != 0 or "aes-256-gcm" not in packet_text:
            raise BackupError("ciphertext_not_aead")

    atomic_publish_generated(destination, writer, validator=validator, mode=0o600)


def _receipt_path(cipher_path: Path) -> Path:
    return cipher_path.with_name(cipher_path.name.removesuffix(".tar.gz.cms") + ".receipt.json")


def create_encrypted_backup(
    repo_root: Path,
    spool_dir: Path,
    recipient_certificate: Path,
    *,
    now: datetime | None = None,
    destination_class: str = DESTINATION_CLASS,
) -> CreatedBackup:
    now = now or utc_now()
    spool_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    spool_dir.chmod(0o700)
    backup_id = f"agropipe_{now.strftime('%Y%m%dT%H%M%SZ')}_{uuid.uuid4().hex[:8]}"
    fingerprint = _recipient_fingerprint(recipient_certificate)
    with exclusive_job_lock(spool_dir / ".create.lock"):
        with tempfile.TemporaryDirectory(prefix=".build-", dir=spool_dir) as temporary:
            work_dir = Path(temporary)
            bundle, manifest, manifest_sha256 = build_plain_bundle(
                repo_root,
                work_dir,
                backup_id=backup_id,
                created_at=now,
                destination_class=destination_class,
            )
            compressed_size = bundle.stat().st_size
            cipher_path = spool_dir / f"{backup_id}.tar.gz.cms"
            _encrypt_bundle(bundle, cipher_path, recipient_certificate)
            receipt = {
                "schema": RECEIPT_SCHEMA,
                "backup_id": backup_id,
                "created_at": iso_utc(now),
                "server_commit": manifest["server_commit"],
                "destination_class": destination_class,
                "tool_version": TOOL_VERSION,
                "cipher_filename": cipher_path.name,
                "cipher_sha256": sha256_file(cipher_path),
                "compressed_size": compressed_size,
                "encrypted_size": cipher_path.stat().st_size,
                "manifest_sha256": manifest_sha256,
                "file_count": manifest["file_count"],
                "total_plaintext_bytes": manifest["total_plaintext_bytes"],
                "encryption": {
                    "format": ENCRYPTION_FORMAT,
                    "mode": ENCRYPTION_MODE,
                    "recipient_fingerprint": fingerprint,
                    "private_key_on_server": False,
                },
            }
            receipt_path = _receipt_path(cipher_path)
            atomic_write_json(receipt_path, receipt, mode=0o600)
        prune_spool(spool_dir, keep=REMOTE_SPOOL_KEEP)
    return CreatedBackup(cipher_path, receipt_path, receipt)


def load_receipt(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BackupError("receipt_invalid") from exc
    required = {
        "schema",
        "backup_id",
        "created_at",
        "server_commit",
        "destination_class",
        "cipher_filename",
        "cipher_sha256",
        "encrypted_size",
        "manifest_sha256",
        "file_count",
        "encryption",
    }
    if not isinstance(payload, dict) or not required.issubset(payload):
        raise BackupError("receipt_shape_invalid")
    if payload["schema"] != RECEIPT_SCHEMA:
        raise BackupError("receipt_schema_invalid")
    try:
        parse_timestamp(payload["created_at"])
    except (TypeError, ValueError) as exc:
        raise BackupError("receipt_created_at_invalid") from exc
    backup_id = payload["backup_id"]
    if not isinstance(backup_id, str) or not SAFE_BACKUP_ID.fullmatch(backup_id):
        raise BackupError("receipt_backup_id_invalid")
    if payload["cipher_filename"] != f"{backup_id}.tar.gz.cms":
        raise BackupError("receipt_cipher_filename_invalid")
    if (
        not isinstance(payload["encrypted_size"], int)
        or isinstance(payload["encrypted_size"], bool)
        or payload["encrypted_size"] <= 0
    ):
        raise BackupError("receipt_encrypted_size_invalid")
    compressed_size = payload.get("compressed_size")
    if compressed_size is not None and (
        not isinstance(compressed_size, int)
        or isinstance(compressed_size, bool)
        or compressed_size <= 0
    ):
        raise BackupError("receipt_compressed_size_invalid")
    if (
        not isinstance(payload["file_count"], int)
        or isinstance(payload["file_count"], bool)
        or payload["file_count"] < 0
    ):
        raise BackupError("receipt_file_count_invalid")
    for field in ("cipher_sha256", "manifest_sha256"):
        value = payload[field]
        if not isinstance(value, str) or not SHA256_HEX.fullmatch(value):
            raise BackupError(f"receipt_{field}_invalid")
    encryption = payload["encryption"]
    if (
        not isinstance(encryption, dict)
        or encryption.get("format") != ENCRYPTION_FORMAT
        or encryption.get("mode") != ENCRYPTION_MODE
    ):
        raise BackupError("receipt_encryption_invalid")
    fingerprint = encryption.get("recipient_fingerprint")
    if not isinstance(fingerprint, str) or not SHA256_HEX.fullmatch(fingerprint):
        raise BackupError("receipt_recipient_fingerprint_invalid")
    if encryption.get("private_key_on_server") is not False:
        raise BackupError("receipt_key_boundary_invalid")
    return payload


def _safe_extract(bundle: Path, destination: Path) -> None:
    destination_resolved = destination.resolve()
    with tarfile.open(bundle, "r:gz") as archive:
        for member in archive.getmembers():
            pure = PurePosixPath(member.name)
            if pure.is_absolute() or ".." in pure.parts:
                raise BackupError("unsafe_archive_path", member.name)
            if member.issym() or member.islnk() or member.isdev():
                raise BackupError("unsafe_archive_member", member.name)
            target = (destination / member.name).resolve()
            if target != destination_resolved and destination_resolved not in target.parents:
                raise BackupError("unsafe_archive_path", member.name)
        archive.extractall(destination, filter="data")


def verify_restored_tree(root: Path, receipt: dict[str, Any]) -> dict[str, Any]:
    manifest_path = root / "manifest.json"
    payload_root = root / "payload"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BackupError("manifest_invalid") from exc
    if not isinstance(manifest, dict) or manifest.get("schema") != BACKUP_SCHEMA:
        raise BackupError("manifest_schema_invalid")
    manifest_sha256 = sha256_bytes(canonical_json_bytes(manifest))
    if manifest_sha256 != receipt["manifest_sha256"]:
        raise BackupError("manifest_hash_mismatch")
    expected_rows = manifest.get("files")
    if not isinstance(expected_rows, list):
        raise BackupError("manifest_files_invalid")
    expected: dict[str, dict[str, Any]] = {}
    for row in expected_rows:
        if not isinstance(row, dict):
            raise BackupError("manifest_file_row_invalid")
        name = row.get("path")
        size = row.get("size")
        digest = row.get("sha256")
        if (
            not isinstance(name, str)
            or name in expected
            or not name.startswith("payload/")
            or PurePosixPath(name).is_absolute()
            or ".." in PurePosixPath(name).parts
            or not isinstance(size, int)
            or isinstance(size, bool)
            or size < 0
            or not isinstance(digest, str)
            or not SHA256_HEX.fullmatch(digest)
        ):
            raise BackupError("manifest_file_row_invalid")
        expected[name] = row
    actual_rows = _file_manifest(payload_root)
    actual = {row["path"]: row for row in actual_rows}
    if set(expected) != set(actual):
        raise BackupError("restored_file_set_mismatch")
    for name, row in expected.items():
        if row.get("sha256") != actual[name]["sha256"] or row.get("size") != actual[name]["size"]:
            raise BackupError("restored_file_hash_mismatch", name)
    if len(actual) != receipt["file_count"]:
        raise BackupError("restored_file_count_mismatch")

    epoch_path = payload_root / "state" / "recovery_epoch.json"
    try:
        epoch = json.loads(epoch_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BackupError("SNAPSHOT_INCONSISTENT", "recovery epoch missing") from exc
    if (
        not isinstance(epoch, dict)
        or epoch.get("schema") != RECOVERY_EPOCH_SCHEMA
        or epoch.get("status") != "complete"
        or epoch.get("snapshot_id") != manifest.get("backup_id")
        or epoch.get("source_commit") != manifest.get("server_commit")
        or epoch != manifest.get("recovery_epoch")
    ):
        raise BackupError("SNAPSHOT_INCONSISTENT", "recovery epoch mismatch")
    if _tree_fingerprint(payload_root / "cases") != epoch.get("case_state_fingerprint"):
        raise BackupError("SNAPSHOT_INCONSISTENT", "case fingerprint mismatch")

    ingress_path = payload_root / "state" / "webhook_ingress.sqlite3"
    connection = sqlite3.connect(
        f"file:{ingress_path.resolve()}?mode=ro", uri=True, timeout=5
    )
    try:
        quick_check = connection.execute("PRAGMA quick_check").fetchone()[0]
        high_water = connection.execute(
            "SELECT COALESCE(MAX(rowid), 0) FROM ingress_events"
        ).fetchone()[0]
        states = {
            row[0]: row[1]
            for row in connection.execute(
                "SELECT state, COUNT(*) FROM ingress_events GROUP BY state"
            )
        }
        processed_without_effect = connection.execute(
            """
            SELECT COUNT(*) FROM ingress_events e
            WHERE e.state = 'processed' AND e.effect_required = 1
              AND NOT EXISTS (
                SELECT 1 FROM ingress_effects x
                WHERE x.event_key = e.event_key AND x.payload_hash = e.payload_hash
              )
            """
        ).fetchone()[0]
    finally:
        connection.close()
    if quick_check != "ok":
        raise BackupError("restored_ingress_invalid", str(quick_check))
    epoch_ingress = epoch.get("ingress") or {}
    if (
        int(high_water) != epoch_ingress.get("high_water")
        or states != epoch_ingress.get("states")
        or int(processed_without_effect) != 0
        or epoch_ingress.get("processed_without_effect") != 0
    ):
        raise BackupError("SNAPSHOT_INCONSISTENT", "ingress position mismatch")
    _verify_effect_evidence(payload_root / "cases", manifest.get("ingress") or {})

    audit_rows, audit_error = AuditLog(
        payload_root / "state" / "dashboard_audit.jsonl"
    ).recent(500)
    if audit_error is not None:
        raise BackupError("restored_audit_invalid", audit_error)
    audit_diagnostics = AuditLog(
        payload_root / "state" / "dashboard_audit.jsonl"
    ).diagnostics()
    if (
        audit_diagnostics["entry_count"] != epoch.get("audit", {}).get("entry_count")
        or audit_diagnostics["last_hash"] != epoch.get("audit", {}).get("last_hash")
    ):
        raise BackupError("SNAPSHOT_INCONSISTENT", "audit position mismatch")
    scanner = case_state.scan_cases(payload_root / "cases")
    if not scanner.get("ok"):
        raise BackupError("restored_case_scan_failed")
    return {
        "manifest": manifest,
        "file_count": len(actual),
        "total_bytes": sum(row["size"] for row in actual.values()),
        "sqlite_quick_check": quick_check,
        "audit_chain": "valid",
        "audit_rows": len(audit_rows),
        "scanner": scanner,
        "recovery_epoch": epoch,
        "pending_ingress_events": sum(
            int(states.get(name, 0)) for name in ("accepted", "failed_retryable")
        ),
    }


def verify_encrypted_backup(
    cipher_path: Path,
    receipt_path: Path,
    *,
    restore_root: Path | None = None,
    private_key: Path,
    recipient_certificate: Path,
    now: datetime | None = None,
) -> dict[str, Any]:
    started = time.monotonic()
    now = now or utc_now()
    receipt = load_receipt(receipt_path)
    if cipher_path.name != receipt["cipher_filename"]:
        raise BackupError("cipher_filename_mismatch")
    if cipher_path.stat().st_size != receipt["encrypted_size"]:
        raise BackupError("cipher_size_mismatch")
    if sha256_file(cipher_path) != receipt["cipher_sha256"]:
        raise BackupError("cipher_hash_mismatch")
    if not private_key.is_file():
        raise BackupError("private_key_missing")
    if not recipient_certificate.is_file():
        raise BackupError("recipient_certificate_missing")
    configured_fingerprint = _recipient_fingerprint(recipient_certificate)
    if configured_fingerprint != receipt["encryption"]["recipient_fingerprint"]:
        raise BackupError("recipient_fingerprint_mismatch")

    context: tempfile.TemporaryDirectory[str] | None = None
    root: Path | None = None
    bundle: Path | None = None
    extract_root: Path | None = None
    successful = False
    try:
        context = (
            tempfile.TemporaryDirectory(prefix="agropipe-restore-")
            if restore_root is None
            else None
        )
        root = Path(context.name) if context is not None else Path(restore_root)
        if restore_root is not None:
            if root.exists() and (not root.is_dir() or any(root.iterdir())):
                raise BackupError("restore_root_not_empty", str(root))
            root.mkdir(parents=True, exist_ok=True, mode=0o700)
            root.chmod(0o700)
        bundle = root / f"{receipt['backup_id']}.tar.gz"
        result = _run(
            [
                _openssl_binary(),
                "cms",
                "-decrypt",
                "-binary",
                "-inform",
                "DER",
                "-in",
                str(cipher_path),
                "-recip",
                str(recipient_certificate),
                "-inkey",
                str(private_key),
                "-out",
                str(bundle),
            ],
            timeout=300,
        )
        if result.returncode != 0:
            raise BackupError("decrypt_failed", result.stderr.strip()[-500:])
        bundle.chmod(0o600)
        extract_root = root / "restored"
        extract_root.mkdir(mode=0o700)
        _safe_extract(bundle, extract_root)
        verification = verify_restored_tree(extract_root, receipt)
        elapsed = time.monotonic() - started
        result_payload = {
            "schema": "agro.offhost-backup-verification/v1.0",
            "backup_id": receipt["backup_id"],
            "created_at": receipt["created_at"],
            "verified_at": iso_utc(now),
            "destination_class": receipt["destination_class"],
            "server_commit": receipt["server_commit"],
            "cipher_sha256": receipt["cipher_sha256"],
            "compressed_size": receipt.get("compressed_size"),
            "encrypted_size": receipt["encrypted_size"],
            "manifest_sha256": receipt["manifest_sha256"],
            "file_count": verification["file_count"],
            "sqlite_quick_check": verification["sqlite_quick_check"],
            "audit_chain": verification["audit_chain"],
            "scanner": verification["scanner"],
            "rpo_seconds": max(
                0.0,
                (now - parse_timestamp(receipt["created_at"])).total_seconds(),
            ),
            "rto_seconds": round(elapsed, 3),
            "restore_root": str(extract_root) if restore_root is not None else None,
        }
        successful = True
        return result_payload
    finally:
        if bundle is not None:
            try:
                bundle.unlink()
            except OSError:
                pass
        if context is not None:
            context.cleanup()
        elif not successful and root is not None and root.is_dir():
            for child in root.iterdir():
                try:
                    if child.is_dir() and not child.is_symlink():
                        shutil.rmtree(child)
                    else:
                        child.unlink()
                except OSError:
                    pass


def validate_status_payload(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict) or payload.get("schema") != STATUS_SCHEMA:
        raise BackupError("status_schema_invalid")
    parse_timestamp(payload.get("last_attempt_at", ""))
    if payload.get("last_attempt_result") not in {"success", "failure"}:
        raise BackupError("status_result_invalid")
    if payload.get("last_error_code") is not None and not isinstance(payload["last_error_code"], str):
        raise BackupError("status_error_invalid")
    verified = payload.get("last_verified")
    if verified is not None:
        required = {
            "backup_id",
            "created_at",
            "verified_at",
            "destination_class",
            "server_commit",
            "cipher_sha256",
            "encrypted_size",
            "manifest_sha256",
            "file_count",
            "rpo_seconds",
            "rto_seconds",
        }
        if not isinstance(verified, dict) or not required.issubset(verified):
            raise BackupError("status_verified_shape_invalid")
        parse_timestamp(verified["created_at"])
        parse_timestamp(verified["verified_at"])
    return payload


def record_status(repo_root: Path, payload: dict[str, Any]) -> Path:
    validated = validate_status_payload(payload)
    path = repo_root / ".state" / "offhost_backup_status.json"
    atomic_write_json(path, validated, mode=0o600)
    return path


def prune_spool(spool_dir: Path, *, keep: int = REMOTE_SPOOL_KEEP) -> None:
    receipts = []
    for path in spool_dir.glob("agropipe_*.receipt.json"):
        try:
            receipt = load_receipt(path)
            receipts.append((parse_timestamp(receipt["created_at"]), path, receipt))
        except BackupError:
            continue
    receipts.sort(reverse=True)
    for _created, receipt_path, receipt in receipts[max(1, keep):]:
        cipher_path = spool_dir / receipt["cipher_filename"]
        atomic_unlink(cipher_path)
        atomic_unlink(receipt_path)


def _json_output(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)

    create = subparsers.add_parser("create")
    create.add_argument("--repo", type=Path, default=Path(__file__).resolve().parent)
    create.add_argument(
        "--spool",
        type=Path,
        default=Path.home() / ".local" / "state" / "agropipe" / "offhost-spool",
    )
    create.add_argument(
        "--recipient-certificate",
        "--recipient-file",
        dest="recipient_certificate",
        type=Path,
        default=Path.home() / ".config" / "agropipe" / "offhost-backup-public.pem",
    )

    verify = subparsers.add_parser("verify")
    verify.add_argument("--cipher", type=Path, required=True)
    verify.add_argument("--receipt", type=Path, required=True)
    verify.add_argument("--restore-root", type=Path)
    verify.add_argument(
        "--private-key",
        type=Path,
        default=Path.home() / ".config" / "agropipe" / "offhost-backup-private.pem",
    )
    verify.add_argument(
        "--recipient-certificate",
        type=Path,
        default=Path.home() / ".config" / "agropipe" / "offhost-backup-public.pem",
    )

    status = subparsers.add_parser("record-status")
    status.add_argument("--repo", type=Path, default=Path(__file__).resolve().parent)

    prune = subparsers.add_parser("prune")
    prune.add_argument(
        "--spool",
        type=Path,
        default=Path.home() / ".local" / "state" / "agropipe" / "offhost-spool",
    )
    prune.add_argument("--keep", type=int, default=REMOTE_SPOOL_KEEP)

    args = parser.parse_args(argv)
    try:
        if args.command == "create":
            created = create_encrypted_backup(
                args.repo,
                args.spool,
                args.recipient_certificate,
            )
            _json_output(created.receipt)
        elif args.command == "verify":
            _json_output(
                verify_encrypted_backup(
                    args.cipher,
                    args.receipt,
                    restore_root=args.restore_root,
                    private_key=args.private_key,
                    recipient_certificate=args.recipient_certificate,
                )
            )
        elif args.command == "record-status":
            raw = sys.stdin.buffer.read(MAX_STATUS_BYTES + 1)
            if len(raw) > MAX_STATUS_BYTES:
                raise BackupError("status_too_large")
            payload = json.loads(raw.decode("utf-8"))
            path = record_status(args.repo, payload)
            _json_output({"status": "recorded", "path": str(path)})
        elif args.command == "prune":
            prune_spool(args.spool, keep=args.keep)
            _json_output({"status": "pruned", "keep": args.keep})
        return 0
    except (
        BackupError,
        json.JSONDecodeError,
        OSError,
        sqlite3.Error,
        subprocess.SubprocessError,
        ValueError,
    ) as exc:
        code = exc.code if isinstance(exc, BackupError) else "backup_failed"
        _json_output({"status": "error", "code": code})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
