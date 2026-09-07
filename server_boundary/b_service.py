"""Executable mTLS Server B process configured only from external state."""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import shutil
import ssl
import stat
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from llm_execution import MockLLMProvider
from safe_errors import sanitize_log_record

from .durable_store import SQLiteBJobStore
from .limits import BoundaryLimits, KIB, MIB
from .network_server import BoundaryApplication, create_mtls_server
from .security import canonical_json_bytes
from .server_b import ServerBService


@dataclass(frozen=True)
class RuntimeConfig:
    limits: BoundaryLimits
    environment_file: Path
    temporary_root: Path
    database_path: Path
    tls_certificate: Path
    tls_private_key: Path
    tls_client_ca: Path
    a_verification_keys: dict[str, bytes]
    signing_key_id: str
    signing_secret: bytes
    provider_name: str
    host: str
    port: int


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
    normalized = Path(os.path.abspath(path))
    if normalized == Path(normalized.anchor):
        raise RuntimeError(f"runtime path cannot be a filesystem root: {name}")
    return normalized


def _private_bind_host() -> str:
    value = os.environ.get("AGROPIPE_B_HOST", "127.0.0.1").strip()
    try:
        address = ipaddress.ip_address(value)
    except ValueError as exc:
        raise RuntimeError("AGROPIPE_B_HOST must be an explicit IP address") from exc
    if address.is_unspecified or address.is_multicast:
        raise RuntimeError("AGROPIPE_B_HOST cannot be a wildcard or multicast address")
    private_networks = (
        ipaddress.ip_network("10.0.0.0/8"),
        ipaddress.ip_network("172.16.0.0/12"),
        ipaddress.ip_network("192.168.0.0/16"),
        ipaddress.ip_network("fc00::/7"),
    )
    if not address.is_loopback and not any(address in network for network in private_networks):
        raise RuntimeError("AGROPIPE_B_HOST must be loopback or a private network address")
    return value


def _provider_name() -> str:
    value = os.environ.get("AGROPIPE_B_PROVIDER", "mock").strip().lower()
    if value != "mock":
        raise RuntimeError("P1.0 permits only the mock provider")
    return value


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


def _runtime_config() -> RuntimeConfig:
    try:
        signing_secret = bytes.fromhex(_required("AGROPIPE_B_SIGNING_SECRET_HEX"))
    except ValueError as exc:
        raise RuntimeError("Server B signing secret is not valid hex") from exc
    if len(signing_secret) < 32:
        raise RuntimeError("Server B signing secret must contain at least 256 bits")
    return RuntimeConfig(
        limits=_limits(),
        environment_file=_absolute_path("AGROPIPE_B_ENV_FILE"),
        temporary_root=_absolute_path("AGROPIPE_B_TEMP"),
        database_path=_absolute_path("AGROPIPE_B_DB"),
        tls_certificate=_absolute_path("AGROPIPE_B_TLS_CERT"),
        tls_private_key=_absolute_path("AGROPIPE_B_TLS_KEY"),
        tls_client_ca=_absolute_path("AGROPIPE_B_TLS_CLIENT_CA"),
        a_verification_keys=_keyring("AGROPIPE_A_HMAC_KEYS"),
        signing_key_id=_required("AGROPIPE_B_SIGNING_KEY_ID"),
        signing_secret=signing_secret,
        provider_name=_provider_name(),
        host=_private_bind_host(),
        port=_positive_int("AGROPIPE_B_PORT", 8443),
    )


def _owned_by_trusted_principal(path: Path, name: str, metadata: os.stat_result) -> None:
    if metadata.st_uid not in {0, os.geteuid()}:
        raise RuntimeError(f"runtime path has an untrusted owner: {name}")


def _regular_file(path: Path, name: str) -> os.stat_result:
    if path.is_symlink():
        raise RuntimeError(f"runtime path must not be a symlink: {name}")
    try:
        metadata = path.stat()
    except OSError as exc:
        raise RuntimeError(f"runtime file is missing or unreadable: {name}") from exc
    if not stat.S_ISREG(metadata.st_mode):
        raise RuntimeError(f"runtime path must be a regular file: {name}")
    return metadata


def _validate_secret_file(path: Path, name: str) -> None:
    metadata = _regular_file(path, name)
    _owned_by_trusted_principal(path, name, metadata)
    mode = stat.S_IMODE(metadata.st_mode)
    if not mode & stat.S_IRUSR:
        raise RuntimeError(f"runtime secret is not owner-readable: {name}")
    if mode & 0o077:
        raise RuntimeError(f"runtime secret must not be accessible by group or others: {name}")


def _validate_public_file(path: Path, name: str) -> None:
    metadata = _regular_file(path, name)
    if stat.S_IMODE(metadata.st_mode) & 0o022:
        raise RuntimeError(f"public TLS material must not be group/world writable: {name}")
    if not os.access(path, os.R_OK):
        raise RuntimeError(f"runtime file is unreadable: {name}")


def _ensure_private_directory(path: Path, name: str) -> None:
    if path.is_symlink():
        raise RuntimeError(f"runtime directory must not be a symlink: {name}")
    if not path.exists():
        path.mkdir(parents=True, mode=0o700)
    metadata = path.stat()
    if not stat.S_ISDIR(metadata.st_mode):
        raise RuntimeError(f"runtime path must be a directory: {name}")
    _owned_by_trusted_principal(path, name, metadata)
    mode = stat.S_IMODE(metadata.st_mode)
    if mode & 0o077 or mode & 0o700 != 0o700:
        raise RuntimeError(f"runtime directory must be private mode 0700: {name}")
    if not os.access(path, os.R_OK | os.W_OK | os.X_OK):
        raise RuntimeError(f"runtime directory is not writable: {name}")


def _validate_database_path(path: Path) -> None:
    if path.is_symlink():
        raise RuntimeError("AGROPIPE_B_DB must not be a symlink")
    if not path.exists():
        return
    metadata = _regular_file(path, "AGROPIPE_B_DB")
    _owned_by_trusted_principal(path, "AGROPIPE_B_DB", metadata)
    mode = stat.S_IMODE(metadata.st_mode)
    if mode & 0o077 or mode & 0o600 != 0o600:
        raise RuntimeError("AGROPIPE_B_DB must be private mode 0600")
    if not os.access(path, os.R_OK | os.W_OK):
        raise RuntimeError("AGROPIPE_B_DB is not readable and writable")


def _validate_runtime_paths(config: RuntimeConfig) -> None:
    _validate_secret_file(config.environment_file, "AGROPIPE_B_ENV_FILE")
    _validate_secret_file(config.tls_private_key, "AGROPIPE_B_TLS_KEY")
    _validate_public_file(config.tls_certificate, "AGROPIPE_B_TLS_CERT")
    _validate_public_file(config.tls_client_ca, "AGROPIPE_B_TLS_CLIENT_CA")

    _ensure_private_directory(config.temporary_root, "AGROPIPE_B_TEMP")
    _ensure_private_directory(config.database_path.parent, "AGROPIPE_B_DB parent")
    _validate_database_path(config.database_path)

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    try:
        context.load_cert_chain(
            str(config.tls_certificate),
            str(config.tls_private_key),
        )
        context.load_verify_locations(cafile=str(config.tls_client_ca))
    except ssl.SSLError as exc:
        raise RuntimeError("Server B TLS material is not usable") from exc


def _safe_config_status(config: RuntimeConfig) -> dict:
    return {
        "ok": True,
        "provider": config.provider_name,
        "host": config.host,
        "port": config.port,
        "tls": "validated",
        "environment_file": "validated",
        "a_verification_keys": len(config.a_verification_keys),
        "limits": {
            "max_request_bytes": config.limits.max_request_bytes,
            "max_response_bytes": config.limits.max_response_bytes,
            "max_images": config.limits.max_images,
            "max_concurrent_jobs": config.limits.max_concurrent_jobs,
            "max_pending_jobs": config.limits.max_pending_jobs,
        },
    }


def _metadata_log(row: dict) -> None:
    payload = sanitize_log_record({"event": "server_b_state", **row})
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run or validate the Server B service")
    parser.add_argument("action", nargs="?", choices=("serve", "check-config"), default="serve")
    args = parser.parse_args(argv)

    config = _runtime_config()
    _validate_runtime_paths(config)
    if args.action == "check-config":
        sys.stdout.buffer.write(canonical_json_bytes(_safe_config_status(config)) + b"\n")
        return 0

    removed = _cleanup_stale_temporary(config.temporary_root)
    if removed:
        _metadata_log({"status": "stale_temporary_removed", "entries": removed})
    state_store = SQLiteBJobStore(config.database_path)
    state_store.initialize()
    recovered = state_store.recover_running(datetime.now(timezone.utc))
    if recovered:
        _metadata_log({"status": "recovered_ambiguous", "jobs": recovered})
    provider = MockLLMProvider()
    _metadata_log({
        "status": "starting",
        "provider": provider.provider_name,
        "model": provider.model_name,
    })
    service = ServerBService(
        a_verification_keys=config.a_verification_keys,
        signing_key_id=config.signing_key_id,
        signing_secret=config.signing_secret,
        temporary_root=config.temporary_root,
        provider=provider,
        state_store=state_store,
        limits=config.limits,
        log_sink=_metadata_log,
        terminal_retention_days=_positive_int("AGROPIPE_B_TERMINAL_RETENTION_DAYS", 30),
        tombstone_retention_days=_positive_int("AGROPIPE_B_TOMBSTONE_RETENTION_DAYS", 90),
    )
    maintenance = service.maintenance()
    if any(maintenance.values()):
        _metadata_log({"status": "maintenance", **maintenance})
    application = BoundaryApplication(service, config.limits)
    server = create_mtls_server(
        host=config.host,
        port=config.port,
        application=application,
        server_certificate=config.tls_certificate,
        server_private_key=config.tls_private_key,
        client_ca_certificate=config.tls_client_ca,
    )
    try:
        server.serve_forever(poll_interval=0.1)
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
