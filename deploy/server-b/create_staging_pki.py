#!/usr/bin/env python3
"""Create short-lived, workload-specific staging PKI without logging keys."""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import shutil
import subprocess
from pathlib import Path


def _run(root: Path, *arguments: str) -> None:
    subprocess.run(
        ["openssl", *arguments],
        cwd=root,
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        timeout=30,
    )


def _write(path: Path, content: str, mode: int) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(mode)


def create(root: Path, server_name: str, server_ip: str, days: int) -> dict[str, object]:
    address = ipaddress.ip_address(server_ip)
    if address.version != 4 or address.is_unspecified or address.is_multicast:
        raise RuntimeError("staging server SAN must be a specific IPv4 address")
    if not server_name or any(character.isspace() for character in server_name):
        raise RuntimeError("staging server name is invalid")
    if days < 14 or days > 397:
        raise RuntimeError("staging certificate lifetime must be between 14 and 397 days")
    if root.exists() and any(root.iterdir()):
        raise RuntimeError("PKI output must be a new or empty directory")
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    os.chmod(root, 0o700)
    for directory in ("ca", "server-b", "server-a"):
        (root / directory).mkdir(mode=0o700)

    ca_key = root / "ca/ca.key"
    ca_cert = root / "ca/ca.crt"
    _run(root, "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:3072", "-out", str(ca_key))
    _run(
        root,
        "req",
        "-x509",
        "-new",
        "-sha256",
        "-key",
        str(ca_key),
        "-days",
        str(days),
        "-out",
        str(ca_cert),
        "-subj",
        "/CN=Agropipe P1.1 Staging Workload CA",
        "-addext",
        "basicConstraints=critical,CA:TRUE,pathlen:0",
        "-addext",
        "keyUsage=critical,keyCertSign,cRLSign",
    )

    server_ext = root / "server.ext"
    client_ext = root / "client.ext"
    _write(
        server_ext,
        "basicConstraints=critical,CA:FALSE\n"
        "keyUsage=critical,digitalSignature,keyEncipherment\n"
        "extendedKeyUsage=serverAuth\n"
        f"subjectAltName=DNS:{server_name},IP:{server_ip}\n",
        0o600,
    )
    _write(
        client_ext,
        "basicConstraints=critical,CA:FALSE\n"
        "keyUsage=critical,digitalSignature,keyEncipherment\n"
        "extendedKeyUsage=clientAuth\n",
        0o600,
    )

    def issue(name: str, common_name: str, extension: Path, destination: Path) -> tuple[Path, Path]:
        key = destination / f"{name}.key"
        csr = root / f"{name}.csr"
        cert = destination / f"{name}.crt"
        _run(root, "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:3072", "-out", str(key))
        _run(root, "req", "-new", "-key", str(key), "-out", str(csr), "-subj", f"/CN={common_name}")
        _run(
            root,
            "x509",
            "-req",
            "-in",
            str(csr),
            "-CA",
            str(ca_cert),
            "-CAkey",
            str(ca_key),
            "-CAcreateserial",
            "-out",
            str(cert),
            "-days",
            str(days),
            "-sha256",
            "-extfile",
            str(extension),
        )
        csr.unlink()
        key.chmod(0o600)
        cert.chmod(0o644)
        return cert, key

    issue("server", server_name, server_ext, root / "server-b")
    issue("a-client", "agropipe-server-a-staging", client_ext, root / "server-a")
    issue("preflight-client", "agropipe-local-preflight", client_ext, root / "server-b")
    server_ext.unlink()
    client_ext.unlink()
    serial = root / "ca/ca.srl"
    if serial.exists():
        serial.chmod(0o600)

    for destination, names in (
        (root / "server-b", ("server-ca.crt", "client-ca.crt")),
        (root / "server-a", ("server-ca.crt",)),
    ):
        for name in names:
            shutil.copy2(ca_cert, destination / name)
            (destination / name).chmod(0o644)

    inventory = {
        "ok": True,
        "server_name": server_name,
        "server_ip": server_ip,
        "days": days,
        "operator_ca_private_key_retained": True,
        "secrets_printed": False,
    }
    _write(root / "inventory.json", json.dumps(inventory, indent=2, sort_keys=True) + "\n", 0o600)
    return inventory


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create the P1.1 staging workload PKI")
    parser.add_argument("--output", required=True)
    parser.add_argument("--server-name", required=True)
    parser.add_argument("--server-ip", required=True)
    parser.add_argument("--days", type=int, default=90)
    args = parser.parse_args(argv)
    result = create(Path(args.output), args.server_name, args.server_ip, args.days)
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
