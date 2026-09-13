#!/usr/bin/env python3
"""Render deterministic nftables policy without applying it to the host."""
from __future__ import annotations

import argparse
import ipaddress
from pathlib import Path


def render(
    *,
    b_address: str,
    a_source: str,
    admin_source: str,
    wireguard_source: str,
    service_port: int,
    ssh_port: int,
    wireguard_port: int = 51820,
    owner_test_port: int | None = None,
) -> str:
    b_ip = ipaddress.ip_address(b_address)
    a_network = ipaddress.ip_network(a_source, strict=False)
    admin_network = ipaddress.ip_network(admin_source, strict=False)
    wireguard_network = ipaddress.ip_network(wireguard_source, strict=False)
    if b_ip.version != 4 or not b_ip.is_private or b_ip.is_loopback:
        raise RuntimeError("B address must be a non-loopback private IPv4 address")
    if any(
        network.version != 4
        for network in (a_network, admin_network, wireguard_network)
    ):
        raise RuntimeError("firewall sources must be explicit IPv4 networks")
    ports = (service_port, ssh_port, wireguard_port) + (
        (owner_test_port,) if owner_test_port is not None else ()
    )
    if not all(1 <= port <= 65535 for port in ports):
        raise RuntimeError("firewall ports are invalid")
    if owner_test_port is not None and owner_test_port == service_port:
        raise RuntimeError("owner-test and default service ports must differ")
    owner_test_rule = (
        f"\n        ip saddr {a_network.with_prefixlen} ip daddr {b_ip} "
        f"tcp dport {owner_test_port} accept"
        if owner_test_port is not None
        else ""
    )
    return f"""#!/usr/sbin/nft -f
destroy table inet agropipe_server_b

table inet agropipe_server_b {{
    chain input {{
        type filter hook input priority -10; policy drop;
        iifname \"lo\" accept
        ct state established,related accept
        ip saddr {admin_network.with_prefixlen} tcp dport {ssh_port} accept
        ip saddr {wireguard_network.with_prefixlen} udp dport {wireguard_port} accept
        ip saddr {a_network.with_prefixlen} ip daddr {b_ip} tcp dport {service_port} accept{owner_test_rule}
    }}

    chain forward {{
        type filter hook forward priority -10; policy drop;
    }}
}}
"""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render the P1.1 Server B firewall")
    parser.add_argument("--b-address", required=True)
    parser.add_argument("--a-source", required=True)
    parser.add_argument("--admin-source", required=True)
    parser.add_argument("--wireguard-source", required=True)
    parser.add_argument("--service-port", type=int, default=8443)
    parser.add_argument("--owner-test-port", type=int)
    parser.add_argument("--ssh-port", type=int, default=22)
    parser.add_argument("--wireguard-port", type=int, default=51820)
    parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    target = Path(args.output)
    if target.exists():
        raise RuntimeError("firewall output already exists")
    content = render(
        b_address=args.b_address,
        a_source=args.a_source,
        admin_source=args.admin_source,
        wireguard_source=args.wireguard_source,
        service_port=args.service_port,
        ssh_port=args.ssh_port,
        wireguard_port=args.wireguard_port,
        owner_test_port=args.owner_test_port,
    )
    target.write_text(content, encoding="utf-8")
    target.chmod(0o600)
    print(f"Rendered {target}; no firewall rules were applied.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
