"""Generate and validate directional HMAC material without printing secrets."""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import stat
from datetime import datetime, timezone
from pathlib import Path


KEY_ID_PATTERN = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
NAMESPACE_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,20}$")


def _write_private(path: Path, content: str, force: bool) -> None:
    if path.exists() and not force:
        raise RuntimeError("HMAC output already exists; use rotation instead of overwriting")
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    if not force:
        flags |= os.O_EXCL
    descriptor = os.open(path, flags, 0o600)
    try:
        os.write(descriptor, content.encode("utf-8"))
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    path.chmod(0o600)


def generate_pair(
    server_a_output: Path | str,
    server_b_output: Path | str,
    *,
    force: bool = False,
    namespace: str | None = None,
) -> dict[str, str]:
    a_path = Path(server_a_output)
    b_path = Path(server_b_output)
    if a_path.resolve() == b_path.resolve():
        raise RuntimeError("Server A and Server B HMAC files must be separate")
    if not force and (a_path.exists() or b_path.exists()):
        raise RuntimeError("HMAC output already exists; use rotation instead of overwriting")
    if namespace is not None and not NAMESPACE_PATTERN.fullmatch(namespace):
        raise RuntimeError("HMAC key namespace is invalid")
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    label = f"{namespace}-" if namespace else ""
    a_key_id = f"a-{label}{timestamp}-{secrets.token_hex(4)}"
    b_key_id = f"b-{label}{timestamp}-{secrets.token_hex(4)}"
    a_secret = secrets.token_hex(32)
    b_secret = secrets.token_hex(32)
    a_content = (
        f"AGROPIPE_A_SIGNING_KEY_ID={a_key_id}\n"
        f"AGROPIPE_A_SIGNING_SECRET_HEX={a_secret}\n"
        f"AGROPIPE_B_HMAC_KEYS={json.dumps({b_key_id: b_secret}, separators=(',', ':'))}\n"
    )
    b_content = (
        f"AGROPIPE_A_HMAC_KEYS={json.dumps({a_key_id: a_secret}, separators=(',', ':'))}\n"
        f"AGROPIPE_B_SIGNING_KEY_ID={b_key_id}\n"
        f"AGROPIPE_B_SIGNING_SECRET_HEX={b_secret}\n"
    )
    _write_private(a_path, a_content, force)
    try:
        _write_private(b_path, b_content, force)
    except Exception:
        if not force:
            a_path.unlink(missing_ok=True)
        raise
    return {"a_key_id": a_key_id, "b_key_id": b_key_id}


def _parse_environment(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line or line.lstrip().startswith("#"):
            continue
        name, separator, value = line.partition("=")
        if not separator or not name:
            raise RuntimeError("HMAC file contains a malformed line")
        values[name] = value
    return values


def validate_environment(path: Path | str) -> dict[str, object]:
    source = Path(path)
    if source.is_symlink() or not source.is_file():
        raise RuntimeError("HMAC file must be a regular non-symlink file")
    if stat.S_IMODE(source.stat().st_mode) & 0o037:
        raise RuntimeError("HMAC file permissions are unsafe")
    values = _parse_environment(source)
    try:
        a_keys = json.loads(values["AGROPIPE_A_HMAC_KEYS"])
        b_key_id = values["AGROPIPE_B_SIGNING_KEY_ID"]
        b_secret = bytes.fromhex(values["AGROPIPE_B_SIGNING_SECRET_HEX"])
    except (KeyError, ValueError, json.JSONDecodeError) as exc:
        raise RuntimeError("HMAC file is incomplete or malformed") from exc
    if not isinstance(a_keys, dict) or not a_keys:
        raise RuntimeError("A to B HMAC keyring is empty")
    if not KEY_ID_PATTERN.fullmatch(b_key_id):
        raise RuntimeError("B to A HMAC key ID is invalid")
    for key_id, secret_hex in a_keys.items():
        if not isinstance(key_id, str) or not KEY_ID_PATTERN.fullmatch(key_id):
            raise RuntimeError("A to B HMAC key ID is invalid")
        try:
            secret = bytes.fromhex(secret_hex)
        except (TypeError, ValueError) as exc:
            raise RuntimeError("A to B HMAC secret is invalid") from exc
        if len(secret) < 32:
            raise RuntimeError("A to B HMAC secret is shorter than 256 bits")
    if len(b_secret) < 32:
        raise RuntimeError("B to A HMAC secret is shorter than 256 bits")
    if values["AGROPIPE_B_SIGNING_SECRET_HEX"] in set(a_keys.values()):
        raise RuntimeError("directional HMAC secrets must be different")
    return {
        "ok": True,
        "a_to_b_key_ids": sorted(a_keys),
        "b_to_a_key_id": b_key_id,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Provision Server B directional HMAC keys")
    subparsers = parser.add_subparsers(dest="action", required=True)
    generate = subparsers.add_parser("generate")
    generate.add_argument("--server-a-output", required=True)
    generate.add_argument("--server-b-output", required=True)
    generate.add_argument("--force", action="store_true")
    generate.add_argument("--namespace")
    validate = subparsers.add_parser("validate")
    validate.add_argument("--input", required=True)
    args = parser.parse_args(argv)
    if args.action == "generate":
        identifiers = generate_pair(
            args.server_a_output,
            args.server_b_output,
            force=args.force,
            namespace=args.namespace,
        )
        print(json.dumps({"ok": True, "written": 2, **identifiers}, sort_keys=True))
    else:
        print(json.dumps(validate_environment(args.input), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
