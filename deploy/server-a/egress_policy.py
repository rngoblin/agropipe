#!/usr/bin/env python3
"""Own and refresh the Server A provider-egress nftables table.

This tool deliberately owns one table only.  It never flushes the ruleset and
never edits tables managed by nftables, Docker, WireGuard, UFW or an operator.
DNS is resolved before the atomic nft transaction.  A failed refresh keeps the
last-known-good address set; a cold start without a valid cache fails closed.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable, Sequence

TABLE = "agropipe_a_egress"
OWNER = "agropipe-managed:a-egress/v1"
CACHE_SCHEMA = "agropipe.a-egress-cache/v1"
HOST_RE = re.compile(r"(?=.{1,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}\Z")


@dataclass(frozen=True)
class AddressSet:
    ipv4: tuple[str, ...]
    ipv6: tuple[str, ...]

    def union(self, other: "AddressSet") -> "AddressSet":
        return AddressSet(_sort(self.ipv4 + other.ipv4), _sort(self.ipv6 + other.ipv6))


def _sort(values: Iterable[str]) -> tuple[str, ...]:
    return tuple(str(value) for value in sorted({ipaddress.ip_address(item) for item in values}))


def load_hosts(path: Path) -> tuple[str, ...]:
    hosts: list[str] = []
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        value = raw.split("#", 1)[0].strip().lower().rstrip(".")
        if not value:
            continue
        if not HOST_RE.fullmatch(value):
            raise RuntimeError(f"{path}:{number}: invalid provider hostname")
        if value in hosts:
            raise RuntimeError(f"{path}:{number}: duplicate provider hostname")
        hosts.append(value)
    if not hosts:
        raise RuntimeError("provider hostname list is empty")
    return tuple(hosts)


Resolver = Callable[[str], Sequence[tuple]]


def _system_resolver(host: str) -> Sequence[tuple]:
    return socket.getaddrinfo(host, 443, socket.AF_UNSPEC, socket.SOCK_STREAM)


def resolve_hosts(hosts: Sequence[str], resolver: Resolver = _system_resolver) -> AddressSet:
    ipv4: list[str] = []
    ipv6: list[str] = []
    for host in hosts:
        try:
            answers = resolver(host)
        except OSError as exc:
            raise RuntimeError(f"provider DNS resolution failed for {host}: {exc}") from exc
        found = False
        for answer in answers:
            family, sockaddr = answer[0], answer[4]
            if family not in {socket.AF_INET, socket.AF_INET6}:
                continue
            address = ipaddress.ip_address(sockaddr[0])
            if not address.is_global:
                raise RuntimeError(f"provider DNS returned non-global address for {host}")
            (ipv4 if address.version == 4 else ipv6).append(str(address))
            found = True
        if not found:
            raise RuntimeError(f"provider DNS returned no A/AAAA addresses for {host}")
    return AddressSet(_sort(ipv4), _sort(ipv6))


def _set(name: str, nft_type: str, elements: Sequence[str]) -> str:
    body = f"        type {nft_type}\n        flags interval\n"
    if elements:
        body += "        elements = { " + ", ".join(elements) + " }\n"
    return f"    set {name} {{\n{body}    }}\n"


def render_policy(addresses: AddressSet) -> str:
    """Return a complete atomic batch for this tool's table only."""
    return (
        "destroy table inet " + TABLE + "\n\n"
        "table inet " + TABLE + " {\n"
        f'    comment "{OWNER}"\n'
        + _set("provider_v4", "ipv4_addr", addresses.ipv4)
        + _set("provider_v6", "ipv6_addr", addresses.ipv6)
        + "    chain output {\n"
        + "        type filter hook output priority -20; policy accept;\n"
        + "        ip daddr @provider_v4 tcp dport 443 counter reject with tcp reset\n"
        + "        ip6 daddr @provider_v6 tcp dport 443 counter reject with tcp reset\n"
        + "        ip daddr @provider_v4 udp dport 443 counter reject\n"
        + "        ip6 daddr @provider_v6 udp dport 443 counter reject\n"
        + "    }\n}\n"
    )


def _nft(args: Sequence[str], *, nft: str, input_text: str | None = None,
         check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [nft, *args], input=input_text, text=True, capture_output=True, check=check,
    )


def current_table(*, nft: str) -> str | None:
    result = _nft(["list", "table", "inet", TABLE], nft=nft, check=False)
    if result.returncode == 0:
        return result.stdout
    combined = (result.stdout + result.stderr).lower()
    if "no such file" in combined or "not found" in combined:
        return None
    raise RuntimeError(f"cannot inspect owned nft table: {result.stderr.strip()}")


def _assert_owned(table: str | None) -> None:
    if table is not None and OWNER not in table:
        raise RuntimeError(f"refusing to replace unowned table inet {TABLE}")


def _check_batch(batch: str, *, nft: str) -> None:
    result = _nft(["--check", "--file", "-"], nft=nft, input_text=batch, check=False)
    if result.returncode:
        raise RuntimeError(f"nft dry validation failed: {result.stderr.strip()}")


def _apply_batch(batch: str, *, nft: str) -> None:
    result = _nft(["--file", "-"], nft=nft, input_text=batch, check=False)
    if result.returncode:
        raise RuntimeError(f"nft atomic apply failed: {result.stderr.strip()}")


def _restore_table(previous: str | None, *, nft: str) -> None:
    if previous is None:
        result = _nft(["delete", "table", "inet", TABLE], nft=nft, check=False)
        if result.returncode and "no such file" not in (result.stdout + result.stderr).lower():
            raise RuntimeError(f"rollback could not remove table: {result.stderr.strip()}")
        return
    batch = f"destroy table inet {TABLE}\n\n{previous}"
    _check_batch(batch, nft=nft)
    _apply_batch(batch, nft=nft)


def _cache_addresses(data: dict, hosts: Sequence[str]) -> tuple[AddressSet, AddressSet]:
    if data.get("schema") != CACHE_SCHEMA or data.get("hosts") != list(hosts):
        raise RuntimeError("last-known provider cache does not match configured hosts")
    current = AddressSet(_sort(data.get("current_ipv4", [])), _sort(data.get("current_ipv6", [])))
    applied = AddressSet(_sort(data.get("applied_ipv4", [])), _sort(data.get("applied_ipv6", [])))
    if not current.ipv4 and not current.ipv6:
        raise RuntimeError("last-known provider cache is empty")
    return current, applied


def load_cache(path: Path, hosts: Sequence[str]) -> tuple[AddressSet, AddressSet] | None:
    if not path.is_file():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            raise ValueError("not an object")
        return _cache_addresses(value, hosts)
    except (OSError, ValueError, TypeError, ipaddress.AddressValueError) as exc:
        raise RuntimeError(f"invalid last-known provider cache: {exc}") from exc


def _atomic_write(path: Path, data: bytes, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def _save_backup(directory: Path, previous: str | None, batch: str) -> None:
    directory.mkdir(parents=True, mode=0o700)
    if previous is None:
        _atomic_write(directory / "before.absent", b"\n")
    else:
        _atomic_write(directory / "before-owned-table.nft", previous.encode())
    _atomic_write(directory / "candidate.nft", batch.encode())


def refresh(*, config: Path, state_dir: Path, nft: str, dry_run: bool,
            resolver: Resolver = _system_resolver,
            post_check: Sequence[str] = ()) -> dict:
    hosts = load_hosts(config)
    cache_path = state_dir / "last-known.json"
    cached = load_cache(cache_path, hosts)
    try:
        resolved = resolve_hosts(hosts, resolver)
        applied = resolved.union(cached[0]) if cached else resolved
        source = "dns"
    except RuntimeError:
        if cached is None:
            raise
        resolved, applied = cached
        source = "last-known-cache"
    batch = render_policy(applied)
    digest = hashlib.sha256(batch.encode()).hexdigest()
    if dry_run:
        _check_batch(batch, nft=nft)
        return {"status": "DRY_RUN", "source": source, "hosts": len(hosts),
                "ipv4": len(applied.ipv4), "ipv6": len(applied.ipv6),
                "policy_sha256": digest, "mutated": False}

    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock_path = state_dir / "refresh.lock"
    with lock_path.open("a+") as lock:
        os.chmod(lock_path, 0o600)
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        previous = current_table(nft=nft)
        _assert_owned(previous)
        _check_batch(batch, nft=nft)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup = state_dir / "backups" / f"{stamp}-{os.getpid()}"
        _save_backup(backup, previous, batch)
        previous_cache = cache_path.read_bytes() if cache_path.is_file() else None
        try:
            _apply_batch(batch, nft=nft)
            installed = current_table(nft=nft)
            if installed is None or OWNER not in installed:
                raise RuntimeError("owned nft table is absent after apply")
            if post_check:
                checked = subprocess.run(list(post_check), text=True, capture_output=True)
                if checked.returncode:
                    raise RuntimeError(
                        "post-apply verification failed: "
                        + (checked.stderr or checked.stdout).strip()[:1000]
                    )
            cache = {
                "schema": CACHE_SCHEMA, "hosts": list(hosts),
                "current_ipv4": list(resolved.ipv4), "current_ipv6": list(resolved.ipv6),
                "applied_ipv4": list(applied.ipv4), "applied_ipv6": list(applied.ipv6),
                "resolved_at": datetime.now(timezone.utc).isoformat(),
                "policy_sha256": digest,
            }
            _atomic_write(cache_path, (json.dumps(cache, sort_keys=True) + "\n").encode())
            _atomic_write(backup / "success", b"\n")
        except BaseException:
            _restore_table(previous, nft=nft)
            if previous_cache is None:
                cache_path.unlink(missing_ok=True)
            else:
                _atomic_write(cache_path, previous_cache)
            _atomic_write(backup / "rolled-back", b"\n")
            raise
    return {"status": "APPLIED", "source": source, "hosts": len(hosts),
            "ipv4": len(applied.ipv4), "ipv6": len(applied.ipv6),
            "policy_sha256": digest, "backup": str(backup)}


def remove_owned_table(*, nft: str) -> None:
    table = current_table(nft=nft)
    _assert_owned(table)
    if table is not None:
        _restore_table(None, nft=nft)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    refresh_parser = sub.add_parser("refresh")
    refresh_parser.add_argument("--config", type=Path, required=True)
    refresh_parser.add_argument("--state-dir", type=Path, required=True)
    refresh_parser.add_argument("--nft", default="/usr/sbin/nft")
    refresh_parser.add_argument("--dry-run", action="store_true")
    refresh_parser.add_argument("--post-check", nargs=argparse.REMAINDER, default=[])
    remove_parser = sub.add_parser("remove")
    remove_parser.add_argument("--nft", default="/usr/sbin/nft")
    args = parser.parse_args(argv)
    if args.command == "remove":
        remove_owned_table(nft=args.nft)
        return 0
    result = refresh(config=args.config, state_dir=args.state_dir, nft=args.nft,
                     dry_run=args.dry_run, post_check=args.post_check)
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
