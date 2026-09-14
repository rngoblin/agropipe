#!/usr/bin/env python3
"""Non-mutating physical checks run inside the firewall apply transaction."""
from __future__ import annotations

import argparse
import ipaddress
import json
import socket
import ssl
import subprocess
import time
from pathlib import Path

from egress_policy import TABLE, load_hosts, resolve_hosts

LEGITIMATE_TLS = (
    "platform-api2.max.ru",
    "geocoding-api.open-meteo.com",
    "archive-api.open-meteo.com",
    "historical-forecast-api.open-meteo.com",
)


def _nft_addresses(nft: str, set_name: str) -> set[str]:
    result = subprocess.run(
        [nft, "--json", "list", "set", "inet", TABLE, set_name],
        text=True, capture_output=True, check=True,
    )
    payload = json.loads(result.stdout)
    found: set[str] = set()

    def walk(value) -> None:
        if isinstance(value, str):
            try:
                found.add(str(ipaddress.ip_address(value)))
            except ValueError:
                pass
        elif isinstance(value, list):
            for item in value:
                walk(item)
        elif isinstance(value, dict):
            for item in value.values():
                walk(item)

    walk(payload)
    return found


def _tls_works(host: str, timeout: float) -> None:
    context = ssl.create_default_context()
    with socket.create_connection((host, 443), timeout=timeout) as raw:
        with context.wrap_socket(raw, server_hostname=host) as secured:
            if secured.version() is None:
                raise RuntimeError(f"TLS unavailable for {host}")


def _provider_is_blocked(address: str, timeout: float) -> None:
    try:
        connection = socket.create_connection((address, 443), timeout=timeout)
    except OSError:
        return
    connection.close()
    raise RuntimeError(f"provider TCP egress unexpectedly succeeded for {address}")


def _local_http_ready(port: int, path: str, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            remaining = max(0.1, deadline - time.monotonic())
            with socket.create_connection(
                ("127.0.0.1", port), timeout=remaining
            ) as stream:
                stream.sendall(
                    f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                    "Connection: close\r\n\r\n".encode()
                )
                response = stream.recv(4096)
            if response.startswith((b"HTTP/1.0 200", b"HTTP/1.1 200")):
                return
            last_error = RuntimeError(
                f"local health failed on 127.0.0.1:{port}{path}"
            )
        except OSError as exc:
            last_error = exc
        time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
    raise RuntimeError(
        f"local health did not become ready on 127.0.0.1:{port}{path}"
    ) from last_error


def _local_tcp_ready(port: int, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    last_error: OSError | None = None
    while time.monotonic() < deadline:
        try:
            remaining = max(0.1, deadline - time.monotonic())
            with socket.create_connection(
                ("127.0.0.1", port), timeout=remaining
            ):
                return
        except OSError as exc:
            last_error = exc
        time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
    raise RuntimeError(
        f"local TCP service did not become ready on 127.0.0.1:{port}"
    ) from last_error


def _b_ready(args: argparse.Namespace) -> None:
    context = ssl.create_default_context(cafile=str(args.b_ca))
    context.load_cert_chain(str(args.b_cert), str(args.b_key))
    with socket.create_connection((args.b_address, args.b_port), timeout=args.timeout) as raw:
        with context.wrap_socket(raw, server_hostname=args.b_server_name) as secured:
            secured.sendall(
                (
                    "GET /health/ready HTTP/1.1\r\n"
                    f"Host: {args.b_server_name}\r\nConnection: close\r\n\r\n"
                ).encode()
            )
            chunks: list[bytes] = []
            while sum(map(len, chunks)) < 65536:
                chunk = secured.recv(8192)
                if not chunk:
                    break
                chunks.append(chunk)
    response = b"".join(chunks)
    if not response.startswith((b"HTTP/1.0 200", b"HTTP/1.1 200")):
        raise RuntimeError("Server B readiness did not return HTTP 200")
    body = response.partition(b"\r\n\r\n")[2]
    if json.loads(body).get("status") != "ready":
        raise RuntimeError("Server B readiness body is not ready")


def verify(args: argparse.Namespace) -> dict:
    hosts = load_hosts(args.config)
    current = resolve_hosts(hosts)
    provider_v4 = _nft_addresses(args.nft, "provider_v4")
    provider_v6 = _nft_addresses(args.nft, "provider_v6")
    missing_v4 = set(current.ipv4) - provider_v4
    missing_v6 = set(current.ipv6) - provider_v6
    if missing_v4 or missing_v6:
        raise RuntimeError("a current provider DNS address is absent from the nft sets")
    for address in (*current.ipv4, *current.ipv6):
        _provider_is_blocked(address, args.timeout)
    for host in LEGITIMATE_TLS:
        _tls_works(host, args.timeout)
    _local_http_ready(8000, "/health", args.timeout)
    # Dashboard root intentionally redirects/authenticates; TCP reachability is
    # enough here and the service state is checked by the deployment runbook.
    _local_tcp_ready(8080, args.timeout)
    _b_ready(args)
    ntp = subprocess.run(
        ["timedatectl", "show", "--property=NTPSynchronized", "--value"],
        text=True, capture_output=True, check=True,
    ).stdout.strip().lower()
    if ntp != "yes":
        raise RuntimeError("NTP is not synchronized")
    return {
        "status": "PASS", "provider_hosts": len(hosts),
        "blocked_ipv4": len(current.ipv4), "blocked_ipv6": len(current.ipv6),
        "legitimate_tls_hosts": len(LEGITIMATE_TLS), "server_b": "ready",
        "bot": "healthy", "dashboard": "reachable", "ntp": "synchronized",
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=Path("/etc/agropipe/server-a/openai-provider-hosts.conf"))
    parser.add_argument("--nft", default="/usr/sbin/nft")
    parser.add_argument("--b-address", default="10.77.0.2")
    parser.add_argument("--b-port", type=int, default=8443)
    parser.add_argument("--b-server-name", default="server-b.staging.internal")
    parser.add_argument("--b-ca", type=Path, default=Path("/home/nikita/.config/agropipe-p1-1/tls/server-ca.crt"))
    parser.add_argument("--b-cert", type=Path, default=Path("/home/nikita/.config/agropipe-p1-1/tls/a-client.crt"))
    parser.add_argument("--b-key", type=Path, default=Path("/home/nikita/.config/agropipe-p1-1/tls/a-client.key"))
    parser.add_argument("--timeout", type=float, default=5.0)
    args = parser.parse_args()
    print(json.dumps(verify(args), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
