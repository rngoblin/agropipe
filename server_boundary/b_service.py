"""Executable mTLS Server B process configured only from external state."""
from __future__ import annotations

import json
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

from .durable_store import SQLiteBJobStore
from .limits import BoundaryLimits, KIB, MIB
from .network_server import BoundaryApplication, create_mtls_server
from .security import canonical_json_bytes
from .server_b import ServerBService


def _required(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"required environment value is missing: {name}")
    return value


def _positive_int(name: str, default: int) -> int:
    value = int(os.environ.get(name, str(default)))
    if value <= 0:
        raise RuntimeError(f"environment value must be positive: {name}")
    return value


def _nonnegative_int(name: str, default: int) -> int:
    value = int(os.environ.get(name, str(default)))
    if value < 0:
        raise RuntimeError(f"environment value cannot be negative: {name}")
    return value


def _keyring(name: str) -> dict[str, bytes]:
    try:
        raw = json.loads(_required(name))
        keys = {str(key): bytes.fromhex(str(value)) for key, value in raw.items()}
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"environment keyring is not valid: {name}") from exc
    if not keys or any(len(secret) < 32 for secret in keys.values()):
        raise RuntimeError(f"environment keyring has no valid 256-bit key: {name}")
    return keys


def _absolute_path(name: str) -> Path:
    path = Path(_required(name))
    if not path.is_absolute():
        raise RuntimeError(f"runtime path must be absolute: {name}")
    resolved = path.resolve()
    if resolved == Path(resolved.anchor):
        raise RuntimeError(f"runtime path cannot be a filesystem root: {name}")
    return resolved


def _limits() -> BoundaryLimits:
    return BoundaryLimits(
        max_request_bytes=_positive_int("AGROPIPE_B_MAX_REQUEST_MIB", 12) * MIB,
        max_response_bytes=_positive_int("AGROPIPE_B_MAX_RESPONSE_MIB", 4) * MIB,
        max_images=_positive_int("AGROPIPE_B_MAX_IMAGES", 12),
        max_single_image_bytes=_positive_int("AGROPIPE_B_MAX_IMAGE_KIB", 512) * KIB,
        max_text_artifact_bytes=_positive_int("AGROPIPE_B_MAX_TEXT_KIB", 256) * KIB,
        max_provider_timeout_seconds=float(os.environ.get("AGROPIPE_B_PROVIDER_TIMEOUT", "120")),
        execution_timeout_seconds=float(os.environ.get("AGROPIPE_B_EXECUTION_TIMEOUT", "135")),
        max_concurrent_jobs=_positive_int("AGROPIPE_B_MAX_CONCURRENT", 2),
        max_pending_jobs=_nonnegative_int("AGROPIPE_B_MAX_PENDING", 4),
    )


def _metadata_log(row: dict) -> None:
    payload = {"event": "server_b_state", **row}
    sys.stderr.buffer.write(canonical_json_bytes(payload) + b"\n")
    sys.stderr.buffer.flush()


def _cleanup_stale_temporary(root: Path) -> int:
    root.mkdir(parents=True, exist_ok=True)
    removed = 0
    for path in root.iterdir():
        if not path.name.startswith("remote_job_"):
            continue
        if path.is_symlink() or path.is_file():
            path.unlink()
        elif path.is_dir():
            shutil.rmtree(path)
        else:
            continue
        removed += 1
    return removed


def main() -> int:
    limits = _limits()
    temporary_root = _absolute_path("AGROPIPE_B_TEMP")
    database_path = _absolute_path("AGROPIPE_B_DB")
    tls_certificate = _absolute_path("AGROPIPE_B_TLS_CERT")
    tls_private_key = _absolute_path("AGROPIPE_B_TLS_KEY")
    tls_client_ca = _absolute_path("AGROPIPE_B_TLS_CLIENT_CA")
    a_verification_keys = _keyring("AGROPIPE_A_HMAC_KEYS")
    signing_key_id = _required("AGROPIPE_B_SIGNING_KEY_ID")
    signing_secret = bytes.fromhex(_required("AGROPIPE_B_SIGNING_SECRET_HEX"))
    if len(signing_secret) < 32:
        raise RuntimeError("Server B signing secret must contain at least 256 bits")
    removed = _cleanup_stale_temporary(temporary_root)
    if removed:
        _metadata_log({"status": "stale_temporary_removed", "entries": removed})
    state_store = SQLiteBJobStore(database_path)
    state_store.initialize()
    recovered = state_store.recover_running(datetime.now(timezone.utc))
    if recovered:
        _metadata_log({"status": "recovered_ambiguous", "jobs": recovered})
    service = ServerBService(
        a_verification_keys=a_verification_keys,
        signing_key_id=signing_key_id,
        signing_secret=signing_secret,
        temporary_root=temporary_root,
        state_store=state_store,
        limits=limits,
        log_sink=_metadata_log,
    )
    application = BoundaryApplication(service, limits)
    server = create_mtls_server(
        host=os.environ.get("AGROPIPE_B_HOST", "127.0.0.1"),
        port=_positive_int("AGROPIPE_B_PORT", 8443),
        application=application,
        server_certificate=tls_certificate,
        server_private_key=tls_private_key,
        client_ca_certificate=tls_client_ca,
    )
    try:
        server.serve_forever(poll_interval=0.1)
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
