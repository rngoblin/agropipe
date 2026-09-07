from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import offhost_backup
import offhost_backup_pull
import webhook_ingress
from dashboard.audit import AuditLog
from state_atomicity import atomic_write_json, atomic_write_text, sha256_file


FIXED_NOW = datetime(2026, 9, 7, 6, 0, tzinfo=timezone.utc)


def _generate_key_pair(directory: Path, common_name: str) -> tuple[Path, Path]:
    directory.mkdir(parents=True, exist_ok=True)
    private_key = directory / "private.pem"
    certificate = directory / "public.pem"
    result = subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-keyout",
            str(private_key),
            "-out",
            str(certificate),
            "-days",
            "2",
            "-nodes",
            "-subj",
            f"/CN={common_name}",
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    private_key.chmod(0o600)
    certificate.chmod(0o600)
    return private_key, certificate


@pytest.fixture(scope="session")
def backup_keys(tmp_path_factory) -> tuple[Path, Path]:
    return _generate_key_pair(tmp_path_factory.mktemp("backup-keys"), "Agropipe Test")


@pytest.fixture
def backup_repo(tmp_path, monkeypatch) -> Path:
    repo = tmp_path / "repo"
    case_dir = repo / "cases" / "case_001"
    state_dir = repo / ".state"
    case_dir.mkdir(parents=True)
    state_dir.mkdir()
    atomic_write_text(
        case_dir / "intake.md",
        "культура: кукуруза\nрегион: Самарская область\n",
    )
    atomic_write_text(repo / ".env", "MAX_TOKEN=must-not-leave-server\n", mode=0o600)

    store = webhook_ingress.IngressStore(state_dir / "webhook_ingress.sqlite3")
    store.initialize()
    event = webhook_ingress.normalize_event(
        {
            "update_type": "bot_started",
            "timestamp": 1,
            "user_id": 10,
            "chat_id": 20,
        }
    )
    store.accept(event)

    AuditLog(state_dir / "dashboard_audit.jsonl").append(
        action_id="action_test",
        operator="operator",
        action="fixture",
        result="success",
    )
    monkeypatch.setattr(
        offhost_backup,
        "_git_provenance",
        lambda _root: {
            "commit": "a" * 40,
            "tracked_dirty": False,
            "repository": str(repo),
        },
    )
    return repo


@pytest.fixture
def created_backup(
    backup_repo: Path,
    backup_keys: tuple[Path, Path],
    tmp_path: Path,
) -> tuple[offhost_backup.CreatedBackup, Path, Path]:
    private_key, certificate = backup_keys
    created = offhost_backup.create_encrypted_backup(
        backup_repo,
        tmp_path / "spool",
        certificate,
        now=FIXED_NOW,
    )
    return created, private_key, certificate


def test_create_decrypt_and_verify_full_recovery_set(
    created_backup: tuple[offhost_backup.CreatedBackup, Path, Path],
    tmp_path: Path,
):
    created, private_key, certificate = created_backup
    restore_root = tmp_path / "restore"
    verified = offhost_backup.verify_encrypted_backup(
        created.cipher_path,
        created.receipt_path,
        private_key=private_key,
        recipient_certificate=certificate,
        restore_root=restore_root,
        now=FIXED_NOW + timedelta(seconds=4),
    )

    assert verified["sqlite_quick_check"] == "ok"
    assert verified["audit_chain"] == "valid"
    assert verified["scanner"]["ok"] is True
    assert verified["rpo_seconds"] == 4
    assert isinstance(verified["compressed_size"], int)
    assert verified["compressed_size"] > 0
    assert created.receipt["compressed_size"] == verified["compressed_size"]
    assert (restore_root / "restored/payload/cases/case_001/intake.md").is_file()
    assert (restore_root / "restored/payload/state/webhook_ingress.sqlite3").is_file()
    assert (restore_root / "restored/payload/state/dashboard_audit.jsonl").is_file()
    assert not (restore_root / "restored/payload/.env").exists()
    assert not list((restore_root / "restored").rglob("*private*.pem"))
    assert created.cipher_path.stat().st_mode & 0o777 == 0o600
    assert created.receipt_path.stat().st_mode & 0o777 == 0o600
    assert created.receipt["encryption"] == {
        "format": "CMS",
        "mode": "AES-256-GCM",
        "recipient_fingerprint": offhost_backup._recipient_fingerprint(certificate),
        "private_key_on_server": False,
    }


def test_active_mutation_and_secret_material_fail_closed(
    backup_repo: Path,
    backup_keys: tuple[Path, Path],
    tmp_path: Path,
):
    _private_key, certificate = backup_keys
    case_dir = backup_repo / "cases/case_001"
    atomic_write_json(case_dir / ".CASE_MUTATION.json", {"operation": "test"})
    with pytest.raises(offhost_backup.BackupError, match="active_case_mutation"):
        offhost_backup.create_encrypted_backup(
            backup_repo, tmp_path / "spool-mutation", certificate, now=FIXED_NOW
        )

    (case_dir / ".CASE_MUTATION.json").unlink()
    atomic_write_text(case_dir / ".env", "secret=yes\n", mode=0o600)
    with pytest.raises(offhost_backup.BackupError, match="case_secret_material_detected"):
        offhost_backup.create_encrypted_backup(
            backup_repo, tmp_path / "spool-secret", certificate, now=FIXED_NOW
        )


def test_cipher_tamper_and_truncation_are_rejected_before_decrypt(
    created_backup: tuple[offhost_backup.CreatedBackup, Path, Path],
):
    created, private_key, certificate = created_backup
    original = created.cipher_path.read_bytes()
    tampered = bytearray(original)
    tampered[len(tampered) // 2] ^= 1
    created.cipher_path.write_bytes(tampered)
    with pytest.raises(offhost_backup.BackupError, match="cipher_hash_mismatch"):
        offhost_backup.verify_encrypted_backup(
            created.cipher_path,
            created.receipt_path,
            private_key=private_key,
            recipient_certificate=certificate,
        )

    created.cipher_path.write_bytes(original[:-32])
    with pytest.raises(offhost_backup.BackupError, match="cipher_size_mismatch"):
        offhost_backup.verify_encrypted_backup(
            created.cipher_path,
            created.receipt_path,
            private_key=private_key,
            recipient_certificate=certificate,
        )


def test_aead_rejects_tamper_even_if_external_receipt_hash_is_rewritten(
    created_backup: tuple[offhost_backup.CreatedBackup, Path, Path],
):
    created, private_key, certificate = created_backup
    tampered = bytearray(created.cipher_path.read_bytes())
    tampered[len(tampered) // 2] ^= 1
    created.cipher_path.write_bytes(tampered)
    receipt = json.loads(created.receipt_path.read_text(encoding="utf-8"))
    receipt["cipher_sha256"] = sha256_file(created.cipher_path)
    atomic_write_json(created.receipt_path, receipt)

    with pytest.raises(offhost_backup.BackupError, match="decrypt_failed"):
        offhost_backup.verify_encrypted_backup(
            created.cipher_path,
            created.receipt_path,
            private_key=private_key,
            recipient_certificate=certificate,
        )


def test_wrong_private_key_and_wrong_certificate_are_rejected(
    created_backup: tuple[offhost_backup.CreatedBackup, Path, Path],
    tmp_path: Path,
):
    created, _private_key, certificate = created_backup
    wrong_private, wrong_certificate = _generate_key_pair(tmp_path / "wrong", "Wrong Key")
    with pytest.raises(offhost_backup.BackupError, match="decrypt_failed"):
        offhost_backup.verify_encrypted_backup(
            created.cipher_path,
            created.receipt_path,
            private_key=wrong_private,
            recipient_certificate=certificate,
        )
    with pytest.raises(offhost_backup.BackupError, match="recipient_fingerprint_mismatch"):
        offhost_backup.verify_encrypted_backup(
            created.cipher_path,
            created.receipt_path,
            private_key=wrong_private,
            recipient_certificate=wrong_certificate,
        )


def test_failure_status_preserves_last_verified(tmp_path: Path):
    status_path = tmp_path / "status.json"
    previous = {
        "schema": offhost_backup.STATUS_SCHEMA,
        "last_attempt_at": offhost_backup.iso_utc(FIXED_NOW),
        "last_attempt_result": "success",
        "last_error_code": None,
        "last_verified": {"backup_id": "kept"},
    }
    atomic_write_json(status_path, previous)
    failed = offhost_backup_pull.failure_status(
        "network_unavailable",
        status_path=status_path,
        now=FIXED_NOW + timedelta(hours=1),
    )
    assert failed["last_attempt_result"] == "failure"
    assert failed["last_error_code"] == "network_unavailable"
    assert failed["last_verified"] == {"backup_id": "kept"}


def _write_retention_pair(destination: Path, created: datetime, suffix: str) -> str:
    backup_id = f"agropipe_{created.strftime('%Y%m%dT%H%M%SZ')}_{suffix}"
    cipher = destination / f"{backup_id}.tar.gz.cms"
    cipher.write_bytes(b"x")
    receipt = {
        "schema": offhost_backup.RECEIPT_SCHEMA,
        "backup_id": backup_id,
        "created_at": offhost_backup.iso_utc(created),
        "server_commit": "a" * 40,
        "destination_class": offhost_backup.DESTINATION_CLASS,
        "cipher_filename": cipher.name,
        "cipher_sha256": sha256_file(cipher),
        "encrypted_size": 1,
        "manifest_sha256": "b" * 64,
        "file_count": 1,
        "encryption": {
            "format": "CMS",
            "mode": "AES-256-GCM",
            "recipient_fingerprint": "c" * 64,
            "private_key_on_server": False,
        },
    }
    atomic_write_json(destination / f"{backup_id}.receipt.json", receipt)
    return backup_id


def test_retention_keeps_recent_and_removes_expired(tmp_path: Path):
    destination = tmp_path / "retention"
    destination.mkdir()
    recent = _write_retention_pair(destination, FIXED_NOW - timedelta(hours=2), "00000001")
    expired = _write_retention_pair(destination, FIXED_NOW - timedelta(days=366), "00000002")
    result = offhost_backup_pull.apply_retention(destination, now=FIXED_NOW)
    assert result == {"kept": 1, "deleted": 1}
    assert (destination / f"{recent}.tar.gz.cms").is_file()
    assert not (destination / f"{expired}.tar.gz.cms").exists()


@pytest.mark.skipif(
    sys.platform != "darwin" or not Path("/opt/homebrew/bin/openssl").is_file(),
    reason="Apple Silicon Homebrew OpenSSL is not installed",
)
def test_macos_prefers_aead_capable_homebrew_openssl(monkeypatch):
    monkeypatch.delenv("AGROPIPE_OPENSSL", raising=False)
    assert offhost_backup._openssl_binary() == "/opt/homebrew/bin/openssl"
