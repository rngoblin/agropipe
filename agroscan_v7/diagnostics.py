"""Owner-only, bounded failure bodies. Never logs content or credentials."""

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import time

MAX_BYTES = 1_000_000
MAX_TOTAL_BYTES = 16_000_000
RETENTION_SECONDS = 7 * 86400


def redact(raw, secret=""):
    text = raw[:MAX_BYTES].decode("utf-8", errors="replace")
    # Normalize valid JSON, including escaped secrets; handle unicode escapes in
    # incomplete JSON too. This is diagnostic text, not a reparsed model result.
    try:
        text = json.dumps(json.loads(text), ensure_ascii=False)
    except (ValueError, RecursionError):
        text = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m[1], 16)), text)
    if secret:
        for variant in (secret, json.dumps(secret)[1:-1]):
            text = text.replace(variant, "[REDACTED]")
    text = re.sub(r'(?i)Bearer\s+[^\s"\\]+', "Bearer [REDACTED]", text)
    text = re.sub(r'data:image/[^\s"\\]+', "[IMAGE REDACTED]", text)
    if "@" in text:
        text = re.sub(
            r"[\w.+-]{1,128}@[\w.-]{1,128}\.[A-Za-z]{2,32}", "[EMAIL REDACTED]", text
        )
    return text.encode("utf-8", errors="replace")[:MAX_BYTES]


def directory(database):
    base = Path(database).parent
    if not base.is_absolute() or any(p.is_symlink() for p in (base, *base.parents)):
        raise ValueError("private_diagnostics_required")
    if base.stat().st_mode & 0o077:
        raise ValueError("private_diagnostics_required")
    root = base / "response-diagnostics"
    root.mkdir(mode=0o700, exist_ok=True)
    if root.is_symlink() or not root.is_dir() or root.stat().st_mode & 0o077:
        raise ValueError("private_diagnostics_required")
    return root


def purge(database, *, now=None):
    now = time.time() if now is None else now
    root = directory(database)
    deleted = 0
    for p in root.glob("*.body"):
        s = p.lstat()
        if stat.S_ISREG(s.st_mode) and s.st_mtime + RETENTION_SECONDS <= now:
            p.unlink()
            deleted += 1
    return deleted


def _save(database, attempt, body, suffix):
    if not re.fullmatch(r"[0-9a-f]{32}", attempt) or not body or len(body) > MAX_BYTES:
        raise ValueError("invalid_diagnostic")
    root = directory(database)
    lockfd = os.open(
        root / ".write-lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600
    )
    with os.fdopen(lockfd, "rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        purge(database)
        target = root / (attempt + suffix)
        if target.exists() or target.is_symlink():
            if (
                target.is_symlink()
                or target.stat().st_mode & 0o077
                or target.stat().st_size > MAX_BYTES
            ):
                raise OSError("unsafe_existing_diagnostic")
            if target.read_bytes() != body:
                raise OSError("immutable_diagnostic_conflict")
        else:
            total = sum(p.lstat().st_size for p in root.iterdir())
            if total + len(body) > MAX_TOTAL_BYTES:
                raise OSError("diagnostic_quota")
            fd = os.open(
                target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
            )
            with os.fdopen(fd, "wb") as out:
                out.write(body)
                out.flush()
                os.fsync(out.fileno())
    return {
        "status": "STORED",
        "file": target.name,
        "bytes": len(body),
        "sha256": hashlib.sha256(body).hexdigest(),
        "expires": int(target.stat().st_mtime) + RETENTION_SECONDS,
        "redacted": True,
    }


def save(database, attempt, body):
    return _save(database, attempt, body, ".body")


def capture_received(store, lease, response):
    """Fsync sanitized usage receipt BEFORE domain JSON/schema validation.

    Never replays a call or auto-settles from this sidecar on restart.
    """
    from dataclasses import asdict
    from .store import canonical

    with store.db() as db:
        job = store._leased(db, lease)
        call = db.execute(
            "SELECT attempt_id,request_hash FROM provider_calls WHERE job_id=?",
            (job["id"],),
        ).fetchone()
        attempt = call["attempt_id"]
        request_hash = call["request_hash"]
    document = asdict(response)
    document.pop("content")
    document.update(
        attempt_id=attempt,
        request_sha256=request_hash,
        validation_outcome="PENDING",
        received_at=store.now(),
    )
    document["diagnostic"] = {"status": "NO_BODY"}
    if response.diagnostic_body:
        try:
            document["diagnostic"] = save(store.path, attempt, response.diagnostic_body)
        except (OSError, ValueError):
            document["diagnostic"] = {"status": "PERSIST_FAILED"}
    try:
        _save(store.path, attempt, canonical(document).encode(), ".receipt.json")
        return "STORED"
    except (OSError, ValueError):
        return "PERSIST_FAILED"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    args = parser.parse_args()
    try:
        print(json.dumps({"deleted": purge(args.database)}))
    except (OSError, ValueError):
        parser.exit(2, "Diagnostic cleanup refused.\n")
