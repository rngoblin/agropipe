#!/usr/bin/env python3
"""Future physical P1.1 runner using only generated sanitized Mock fixtures."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

from PIL import Image

from llm_execution import build_request
from server_boundary.contracts import RemoteLLMJobV1
from server_boundary.errors import RemoteJobPending, RemoteServiceError
from server_boundary.network_client import HTTPSRemoteTransport
from server_boundary.security import (
    calculate_job_checksum,
    calculate_job_payload_hash,
    sign_payload,
)
from server_boundary.server_a import ServerAClient
from server_boundary.tls_preflight import inspect_certificate, validate_key_pair


COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")


def _environment_file(path: Path) -> dict[str, str]:
    if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o037:
        raise RuntimeError("Server A HMAC file is missing or has unsafe permissions")
    result: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line or line.lstrip().startswith("#"):
            continue
        name, separator, value = line.partition("=")
        if not separator:
            raise RuntimeError("Server A HMAC file contains a malformed line")
        result[name] = value
    return result


def _a_client(path: Path) -> ServerAClient:
    values = _environment_file(path)
    try:
        b_keys = {
            str(key_id): bytes.fromhex(str(secret))
            for key_id, secret in json.loads(values["AGROPIPE_B_HMAC_KEYS"]).items()
        }
        signing_secret = bytes.fromhex(values["AGROPIPE_A_SIGNING_SECRET_HEX"])
        signing_key_id = values["AGROPIPE_A_SIGNING_KEY_ID"]
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise RuntimeError("Server A HMAC file is incomplete") from exc
    return ServerAClient(
        signing_key_id=signing_key_id,
        signing_secret=signing_secret,
        b_verification_keys=b_keys,
    )


def _prepare_work_root(path: Path, repository_root: Path) -> Path:
    resolved = path.resolve()
    cases = (repository_root / "cases").resolve()
    if resolved == cases or cases in resolved.parents:
        raise RuntimeError("P1.1 harness refuses every path under production cases")
    if resolved.exists() and any(resolved.iterdir()):
        raise RuntimeError("P1.1 harness work root must be new or empty")
    resolved.mkdir(parents=True, mode=0o700, exist_ok=True)
    resolved.chmod(0o700)
    return resolved


def _extraction_case(root: Path) -> Path:
    case = root / "synthetic-extraction"
    photos = case / "photos"
    photos.mkdir(parents=True)
    (case / "intake.md").write_text(
        "съёмка: 10.09.2026\n"
        "обращение: 10.09.2026\n"
        "тип: оценка_состояния\n"
        "культура: кукуруза\n",
        encoding="utf-8",
    )
    (case / "voice.txt").write_text("Синтетический материал для P1.1.\n", encoding="utf-8")
    for index, filename in enumerate(
        ("paper.jpg", "field.jpg", "row.jpg", "split.jpg", "ruler.jpg", "frame.jpg"),
        start=1,
    ):
        Image.new("RGB", (32, 32), color=(index * 20, index * 15, index * 10)).save(
            photos / filename,
            "JPEG",
        )
    return case


def _reasoning_case(root: Path, repository_root: Path) -> Path:
    case = root / "synthetic-reasoning"
    case.mkdir()
    fixtures = repository_root / "fixtures"
    for source, target in (
        ("extraction_kukuruza_zerno.json", "extraction.json"),
        ("score_kukuruza_zerno.json", "score.json"),
        ("cropcalc_kukuruza_zerno.json", "cropcalc.json"),
    ):
        shutil.copy2(fixtures / source, case / target)
    return case


def _cleared_job(client: ServerAClient, stage: str, case: Path):
    request = build_request(stage, case)
    clearance_id = None
    if request.ordered_media:
        clearance = client.approve_privacy_clearance(
            request,
            case,
            actor="p1.1-synthetic-acceptance",
        )
        clearance_id = clearance.clearance_id
    return client.create_job(request, case, privacy_clearance_id=clearance_id)


def _conflicting_replay(job, client: ServerAClient, serialized: bytes) -> bytes:
    original = json.loads(serialized)
    payload = job.model_dump(mode="json", by_alias=True)
    payload["attempt_number"] += 1
    payload["payload_sha256"] = calculate_job_payload_hash(payload)
    payload["request_checksum"] = calculate_job_checksum(payload)
    return sign_payload(
        payload,
        direction="a_to_b",
        payload_type="remote_job",
        key_id=client.signing_key_id,
        secret=client.signing_secret,
        nonce=original["nonce"],
    )


def _expired_job(job, client: ServerAClient) -> bytes:
    now = datetime.now(timezone.utc)
    payload = job.model_dump(mode="json", by_alias=True)
    payload["created_at"] = (now - timedelta(minutes=2)).isoformat()
    payload["expires_at"] = (now - timedelta(minutes=1)).isoformat()
    payload["job_id"] = "job_" + os.urandom(16).hex()
    payload["correlation_id"] = "corr_" + os.urandom(16).hex()
    payload["idempotency_key"] = "idem_" + os.urandom(32).hex()
    payload["payload_sha256"] = calculate_job_payload_hash(payload)
    payload = RemoteLLMJobV1.model_validate(payload).model_dump(mode="json", by_alias=True)
    payload["request_checksum"] = calculate_job_checksum(payload)
    return sign_payload(
        payload,
        direction="a_to_b",
        payload_type="remote_job",
        key_id=client.signing_key_id,
        secret=client.signing_secret,
    )


def run_initial(args, repository_root: Path) -> dict[str, object]:
    work_root = _prepare_work_root(Path(args.work_root), repository_root)
    jurisdiction = json.loads(Path(args.jurisdiction_record).read_text(encoding="utf-8"))
    if jurisdiction.get("acknowledged") is not True or not jurisdiction.get("provider"):
        raise RuntimeError("jurisdiction record is incomplete or not acknowledged")
    client = _a_client(Path(args.hmac_file))
    inspect_certificate(
        args.client_certificate,
        ca_certificate=args.client_ca,
        purpose="client",
    )
    validate_key_pair(args.client_certificate, args.client_private_key)
    transport = HTTPSRemoteTransport(
        host=args.host,
        port=args.port,
        server_name=args.server_name,
        ca_certificate=args.server_ca,
        client_certificate=args.client_certificate,
        client_private_key=args.client_private_key,
    )
    readiness = transport.health_status("ready")
    if readiness.get("provider") != "mock":
        raise RuntimeError("P1.1 harness refuses a non-Mock Server B")
    if readiness.get("release") != args.expected_release:
        raise RuntimeError("Server B release does not match acceptance input")

    evidence: dict[str, object] = {"health": readiness, "provider_calls_external": 0}
    persisted: dict[str, object] = {}
    for stage, case in (
        ("extraction", _extraction_case(work_root)),
        ("reasoning", _reasoning_case(work_root, repository_root)),
    ):
        job = _cleared_job(client, stage, case)
        serialized = client.serialize_job(job)
        response = transport.send(serialized)
        client.accept_result(response, case)
        duplicate = transport.send(serialized)
        if duplicate != response:
            raise RuntimeError("duplicate delivery returned different bytes")
        try:
            transport.send(_conflicting_replay(job, client, serialized))
        except RemoteServiceError as exc:
            if exc.status_code != 409:
                raise
        else:
            raise RuntimeError("conflicting replay was accepted")
        evidence[stage] = {"result": "pass", "duplicate": "pass", "replay": "rejected"}
        if stage == "extraction":
            persisted = {
                "serialized": base64.b64encode(serialized).decode("ascii"),
                "response_sha256": hashlib.sha256(response).hexdigest(),
            }

    cancel_case = _extraction_case(work_root / "cancel-root")
    cancel_job = _cleared_job(client, "extraction", cancel_case)
    cancel_serialized = client.serialize_job(cancel_job)
    if transport.cancel(cancel_serialized) != "cancelled":
        raise RuntimeError("preemptive cancellation did not become durable")
    try:
        transport.send(cancel_serialized)
    except RemoteJobPending as exc:
        if exc.state != "cancelled":
            raise
    else:
        raise RuntimeError("cancelled job executed")
    evidence["cancellation"] = "pass"

    expiry_case = _extraction_case(work_root / "expiry-root")
    expiry_job = _cleared_job(client, "extraction", expiry_case)
    try:
        transport.send(_expired_job(expiry_job, client))
    except RemoteJobPending as exc:
        if exc.state != "expired":
            raise
    else:
        raise RuntimeError("expired job executed")
    evidence["expiry"] = "pass"

    state_path = work_root / "restart-evidence.json"
    state_path.write_text(json.dumps(persisted, sort_keys=True) + "\n", encoding="utf-8")
    state_path.chmod(0o600)
    evidence_path = work_root / "initial-evidence.json"
    evidence_path.write_text(json.dumps(evidence, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    evidence_path.chmod(0o600)
    return {"ok": True, "phase": "initial", "next": "restart Server B, then run after-restart"}


def run_after_restart(args, repository_root: Path) -> dict[str, object]:
    work_root = Path(args.work_root).resolve()
    cases = (repository_root / "cases").resolve()
    if work_root == cases or cases in work_root.parents:
        raise RuntimeError("P1.1 harness refuses every path under production cases")
    state = json.loads((work_root / "restart-evidence.json").read_text(encoding="utf-8"))
    client = _a_client(Path(args.hmac_file))
    transport = HTTPSRemoteTransport(
        host=args.host,
        port=args.port,
        server_name=args.server_name,
        ca_certificate=args.server_ca,
        client_certificate=args.client_certificate,
        client_private_key=args.client_private_key,
    )
    readiness = transport.health_status("ready")
    if readiness.get("provider") != "mock" or readiness.get("release") != args.expected_release:
        raise RuntimeError("Server B identity changed across restart")
    serialized = base64.b64decode(state["serialized"], validate=True)
    reconciled = transport.reconcile(serialized)
    if hashlib.sha256(reconciled).hexdigest() != state["response_sha256"]:
        raise RuntimeError("restart reconciliation returned different result bytes")
    result = {"ok": True, "phase": "after-restart", "persistence": "pass"}
    target = work_root / "after-restart-evidence.json"
    target.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    target.chmod(0o600)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run physical P1.1 Mock acceptance")
    parser.add_argument("phase", choices=("initial", "after-restart"))
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, default=8443)
    parser.add_argument("--server-name", required=True)
    parser.add_argument("--server-ca", required=True)
    parser.add_argument("--client-ca", required=True)
    parser.add_argument("--client-certificate", required=True)
    parser.add_argument("--client-private-key", required=True)
    parser.add_argument("--hmac-file", required=True)
    parser.add_argument("--expected-release", required=True)
    parser.add_argument("--work-root", required=True)
    parser.add_argument("--jurisdiction-record", required=True)
    args = parser.parse_args(argv)
    if not COMMIT_RE.fullmatch(args.expected_release):
        parser.error("expected release must be a full lowercase commit SHA")
    repository_root = Path(__file__).resolve().parents[2]
    result = (
        run_initial(args, repository_root)
        if args.phase == "initial"
        else run_after_restart(args, repository_root)
    )
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
