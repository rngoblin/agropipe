"""Semantic certificate checks and an exact local mutual TLS handshake."""
from __future__ import annotations

import argparse
import ipaddress
import json
import socket
import ssl
import subprocess
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from queue import Queue


SERVER_AUTH_OIDS = ("TLS Web Server Authentication", "1.3.6.1.5.5.7.3.1")
CLIENT_AUTH_OIDS = ("TLS Web Client Authentication", "1.3.6.1.5.5.7.3.2")


@dataclass(frozen=True)
class CertificateStatus:
    subject: str
    sans: tuple[str, ...]
    not_before: str
    not_after: str
    days_remaining: int
    expiry_state: str
    purpose: str

    def as_dict(self) -> dict[str, object]:
        return {
            "subject": self.subject,
            "sans": list(self.sans),
            "not_before": self.not_before,
            "not_after": self.not_after,
            "days_remaining": self.days_remaining,
            "expiry_state": self.expiry_state,
            "purpose": self.purpose,
        }


def _openssl(*arguments: str) -> str:
    try:
        completed = subprocess.run(
            ["openssl", *arguments],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError("OpenSSL certificate validation failed") from exc
    return completed.stdout


def _decoded_certificate(path: Path) -> dict:
    try:
        return ssl._ssl._test_decode_cert(str(path))  # type: ignore[attr-defined]
    except (OSError, ssl.SSLError, ValueError) as exc:
        raise RuntimeError("certificate cannot be parsed") from exc


def _name_matches(decoded: dict, expected_identity: str) -> bool:
    sans = decoded.get("subjectAltName", ())
    try:
        expected_ip = ipaddress.ip_address(expected_identity)
    except ValueError:
        expected_ip = None
    if expected_ip is not None:
        return any(
            kind == "IP Address" and ipaddress.ip_address(value) == expected_ip
            for kind, value in sans
        )
    expected = expected_identity.rstrip(".").casefold()
    for kind, value in sans:
        if kind != "DNS":
            continue
        candidate = value.rstrip(".").casefold()
        if candidate == expected:
            return True
        if candidate.startswith("*.") and expected.count(".") == candidate.count("."):
            if expected.endswith(candidate[1:]):
                return True
    return False


def inspect_certificate(
    certificate: Path | str,
    *,
    ca_certificate: Path | str,
    purpose: str,
    expected_identity: str | None = None,
    warning_days: int = 30,
    critical_days: int = 7,
    now: datetime | None = None,
) -> CertificateStatus:
    """Validate chain, validity, mandatory EKU and optional SAN identity."""
    if purpose not in {"server", "client"}:
        raise ValueError("certificate purpose must be server or client")
    cert = Path(certificate)
    ca = Path(ca_certificate)
    decoded = _decoded_certificate(cert)
    if expected_identity is not None and not _name_matches(decoded, expected_identity):
        raise RuntimeError("server certificate SAN does not contain configured identity")

    extension = _openssl("x509", "-in", str(cert), "-noout", "-ext", "extendedKeyUsage")
    required = SERVER_AUTH_OIDS if purpose == "server" else CLIENT_AUTH_OIDS
    if not any(marker in extension for marker in required):
        raise RuntimeError(f"certificate is missing required {purpose}Auth EKU")
    _openssl(
        "verify",
        "-purpose",
        "sslserver" if purpose == "server" else "sslclient",
        "-CAfile",
        str(ca),
        str(cert),
    )

    try:
        not_before_ts = ssl.cert_time_to_seconds(decoded["notBefore"])
        not_after_ts = ssl.cert_time_to_seconds(decoded["notAfter"])
    except (KeyError, ValueError) as exc:
        raise RuntimeError("certificate validity window is unavailable") from exc
    current_ts = (now or datetime.now(timezone.utc)).timestamp()
    if current_ts < not_before_ts:
        raise RuntimeError("certificate is not yet valid")
    if current_ts >= not_after_ts:
        raise RuntimeError("certificate is expired")
    days_remaining = int((not_after_ts - current_ts) // 86400)
    if days_remaining < critical_days:
        expiry_state = "critical"
    elif days_remaining < warning_days:
        expiry_state = "warning"
    else:
        expiry_state = "ok"
    if expiry_state == "critical":
        raise RuntimeError("certificate expires inside the critical threshold")

    subject = ",".join(
        f"{key}={value}"
        for group in decoded.get("subject", ())
        for key, value in group
    )
    sans = tuple(f"{kind}:{value}" for kind, value in decoded.get("subjectAltName", ()))
    return CertificateStatus(
        subject=subject,
        sans=sans,
        not_before=datetime.fromtimestamp(not_before_ts, timezone.utc).isoformat(),
        not_after=datetime.fromtimestamp(not_after_ts, timezone.utc).isoformat(),
        days_remaining=days_remaining,
        expiry_state=expiry_state,
        purpose=purpose,
    )


def validate_key_pair(certificate: Path | str, private_key: Path | str) -> None:
    certificate_public = _openssl("x509", "-in", str(certificate), "-pubkey", "-noout")
    key_public = _openssl("pkey", "-in", str(private_key), "-pubout")
    if certificate_public.strip() != key_public.strip():
        raise RuntimeError("certificate and private key do not match")


def local_mtls_handshake(
    *,
    server_certificate: Path | str,
    server_private_key: Path | str,
    server_ca_certificate: Path | str,
    client_ca_certificate: Path | str,
    client_certificate: Path | str,
    client_private_key: Path | str,
    server_name: str,
) -> None:
    """Exchange bytes through a temporary listener using production TLS semantics."""
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.minimum_version = ssl.TLSVersion.TLSv1_2
    server_context.verify_mode = ssl.CERT_REQUIRED
    server_context.load_cert_chain(str(server_certificate), str(server_private_key))
    server_context.load_verify_locations(cafile=str(client_ca_certificate))

    client_context = ssl.create_default_context(
        ssl.Purpose.SERVER_AUTH,
        cafile=str(server_ca_certificate),
    )
    client_context.minimum_version = ssl.TLSVersion.TLSv1_2
    client_context.load_cert_chain(str(client_certificate), str(client_private_key))

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.settimeout(5)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    failures: Queue[BaseException] = Queue()

    def serve_once() -> None:
        try:
            connection, _ = listener.accept()
            with connection, server_context.wrap_socket(connection, server_side=True) as secured:
                if secured.recv(4) != b"ping":
                    raise RuntimeError("local mTLS preflight received unexpected bytes")
                secured.sendall(b"pong")
        except BaseException as exc:
            failures.put(exc)

    worker = threading.Thread(target=serve_once, name="agro-mtls-preflight", daemon=True)
    worker.start()
    try:
        with socket.create_connection(listener.getsockname(), timeout=5) as connection:
            with client_context.wrap_socket(connection, server_hostname=server_name) as secured:
                secured.sendall(b"ping")
                if secured.recv(4) != b"pong":
                    raise RuntimeError("local mTLS preflight did not receive acknowledgement")
    except (OSError, ssl.SSLError) as exc:
        raise RuntimeError("local mutual TLS handshake failed") from exc
    finally:
        worker.join(timeout=5)
        listener.close()
    if worker.is_alive():
        raise RuntimeError("local mutual TLS handshake did not stop")
    if not failures.empty():
        raise RuntimeError("local mutual TLS server rejected the client") from failures.get()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate Server B workload TLS")
    parser.add_argument("action", choices=("server", "client", "handshake"))
    parser.add_argument("--certificate", required=True)
    parser.add_argument("--private-key")
    parser.add_argument("--ca", required=True)
    parser.add_argument("--server-name")
    parser.add_argument("--client-certificate")
    parser.add_argument("--client-private-key")
    parser.add_argument("--client-ca")
    parser.add_argument("--warning-days", type=int, default=30)
    parser.add_argument("--critical-days", type=int, default=7)
    args = parser.parse_args(argv)

    status = inspect_certificate(
        args.certificate,
        ca_certificate=args.ca,
        purpose="client" if args.action == "client" else "server",
        expected_identity=args.server_name if args.action != "client" else None,
        warning_days=args.warning_days,
        critical_days=args.critical_days,
    )
    if args.private_key:
        validate_key_pair(args.certificate, args.private_key)
    if args.action == "handshake":
        required = {
            "private key": args.private_key,
            "server name": args.server_name,
            "client certificate": args.client_certificate,
            "client private key": args.client_private_key,
            "client CA": args.client_ca,
        }
        missing = [name for name, value in required.items() if not value]
        if missing:
            parser.error("handshake is missing: " + ", ".join(missing))
        inspect_certificate(
            args.client_certificate,
            ca_certificate=args.client_ca,
            purpose="client",
            warning_days=args.warning_days,
            critical_days=args.critical_days,
        )
        validate_key_pair(args.client_certificate, args.client_private_key)
        local_mtls_handshake(
            server_certificate=args.certificate,
            server_private_key=args.private_key,
            server_ca_certificate=args.ca,
            client_ca_certificate=args.client_ca,
            client_certificate=args.client_certificate,
            client_private_key=args.client_private_key,
            server_name=args.server_name,
        )
    print(json.dumps({"ok": True, "certificate": status.as_dict()}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
