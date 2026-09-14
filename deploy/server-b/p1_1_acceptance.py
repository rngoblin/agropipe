#!/usr/bin/env python3
"""Future physical P1.1 runner using only generated sanitized Mock fixtures."""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from PIL import Image

import case_state
import media_retention
from resize_photos import resize_one
from llm_execution import build_request
from server_boundary.contracts import RemoteLLMJobV1, RemoteLLMResultV1
from server_boundary.errors import RemoteJobPending, RemoteServiceError
from server_boundary.network_client import HTTPSRemoteTransport
from server_boundary.security import (
    calculate_job_checksum,
    calculate_job_payload_hash,
    sign_payload,
    verify_envelope,
    verify_result_integrity,
)
from server_boundary.server_a import ServerAClient
from server_boundary.tls_preflight import inspect_certificate, validate_key_pair
from state_atomicity import sha256_file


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
        "культура: кукуруза\n"
        "хозяйство: ООО Рассвет\n"
        "поле: Северное\n"
        "отправитель: Иван Петров\n\n"
        "Иван Петров осмотрел поле Северное хозяйства ООО Рассвет. "
        "На растениях заметно подсыхание нижних листьев.\n",
        encoding="utf-8",
    )
    (case / "voice.txt").write_text("Синтетический материал для P1.1.\n", encoding="utf-8")
    for index, filename in enumerate(
        tuple(f"{position:03d}.jpg" for position in range(1, 7)),
        start=1,
    ):
        buffer = io.BytesIO()
        Image.new("RGB", (32, 32), color=(index * 20, index * 15, index * 10)).save(
            buffer, "JPEG"
        )
        content = buffer.getvalue()
        original = media_retention.preserve_original(case, content, "photo")
        (photos / filename).write_bytes(content)
        resize_one(photos / filename)
        media_retention.record_working_derivative(
            case,
            kind="photo",
            position=index,
            original=original,
            working_path=photos / filename,
        )
    (case / "photo_hashes.json").write_text(
        json.dumps([
            item["original_sha256"].removeprefix("sha256:")
            for item in media_retention.load_media_provenance(case)["items"]
        ]),
        encoding="utf-8",
    )
    (case / "voice_hashes.json").write_text("[]", encoding="utf-8")
    media_invariants = media_retention.validate_media_invariants(
        case, expected_photos=6, expected_voice=0
    )
    (case / "assembly.json").write_text(
        json.dumps({
            "schema": "agro.case-assembly/v1.0",
            "assembly_id": "assembly_" + "1" * 64,
            "case_id": case.name,
            "user_id": "0",
            "status": "committed",
            "committed_at": datetime.now(timezone.utc).isoformat(),
            "photos": 6,
            "voice": 0,
            "media_invariants": media_invariants,
        }),
        encoding="utf-8",
    )
    (case / "operator_metadata.json").write_text(
        json.dumps({
            "schema": case_state.OPERATOR_METADATA_SCHEMA,
            "classification": "test",
            "classified_at": datetime.now(timezone.utc).isoformat(),
            "classified_by": "p1.1-synthetic-acceptance",
        }),
        encoding="utf-8",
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


def _run_command(repository_root: Path, *arguments: str) -> None:
    completed = subprocess.run(
        [sys.executable, *arguments],
        cwd=repository_root,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if completed.returncode != 0:
        raise RuntimeError(
            f"pipeline command failed ({' '.join(arguments)}): "
            f"{completed.stderr.strip()[:400]}"
        )


def _deterministic_publication(case: Path, repository_root: Path) -> dict:
    _run_command(repository_root, "geo.py", str(case))
    _run_command(
        repository_root,
        "CROPCALC.py",
        str(case / "extraction.json"),
        str(case / "cropcalc.json"),
        str(case / "weather.json"),
        str(case / "geo.json"),
    )
    _run_command(
        repository_root,
        "reasoning/SCORE.py",
        str(case / "extraction.json"),
        str(case / "score.json"),
    )
    return {
        "score_sha256": "sha256:" + sha256_file(case / "score.json"),
        "cropcalc_sha256": "sha256:" + sha256_file(case / "cropcalc.json"),
        "geo_sha256": "sha256:" + sha256_file(case / "geo.json"),
    }


def _render_publication(case: Path, repository_root: Path) -> dict:
    _run_command(repository_root, "build_case.py", str(case))
    _run_command(repository_root, "template/render.py", str(case / "case.json"))
    publication = case_state.load_publication(case, verify_files=True)
    if publication is None:
        raise RuntimeError("Mock rehearsal did not commit publication.json")
    if not any(item.get("role") == "zakluchenie_pdf" for item in publication["artifacts"]):
        raise RuntimeError("Mock rehearsal publication lacks the conclusion PDF")
    return publication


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
    case = _extraction_case(work_root)
    for stage in ("extraction", "reasoning"):
        if stage == "reasoning":
            evidence["deterministic"] = _deterministic_publication(
                case, repository_root
            )
        job = _cleared_job(client, stage, case)
        serialized = client.serialize_job(job)
        response = transport.send(serialized)
        authoritative = client.accept_result(response, case)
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
            verified = verify_envelope(
                response,
                expected_direction="b_to_a",
                expected_payload_type="remote_result",
                keyring=client.b_verification_keys,
            )
            result = RemoteLLMResultV1.model_validate(verified.payload)
            verify_result_integrity(result)
            if authoritative is None or not authoritative.is_file():
                raise RuntimeError("numeric extraction did not publish on Server A")
            extracted = json.loads(authoritative.read_text(encoding="utf-8"))
            expected_local = [f"{position:03d}.jpg" for position in range(1, 7)]
            if [frame.get("file") for frame in extracted.get("frames", [])] != expected_local:
                raise RuntimeError("canonical extraction names were not translated to A names")
            evidence[stage]["canonical_local_mapping"] = "pass"
            persisted = {
                "job_id": job.job_id,
                "request_checksum": job.request_checksum,
                "result_checksum": result.result_checksum,
                "response_payload_sha256": verified.payload_sha256,
            }

    publication = _render_publication(case, repository_root)
    privacy_rows = tuple(
        row
        for row in (case / "privacy_redactions").glob("redaction_*.json")
        if row.is_file()
    )
    if not privacy_rows or any(
        json.loads(path.read_text(encoding="utf-8")).get("disposition") != "AUTO_CLEAR"
        for path in privacy_rows
    ):
        raise RuntimeError("Mock rehearsal privacy evidence is not AUTO_CLEAR")
    media_report = media_retention.validate_media_invariants(
        case, expected_photos=6, expected_voice=0
    )
    provenance = media_retention.load_media_provenance(case)
    if any(not item.get("outbound_derivatives") for item in provenance["items"]):
        raise RuntimeError("Mock rehearsal lacks original-to-outbound provenance")
    evidence["full_pipeline"] = {
        "case": case.name,
        "media_invariants": media_report,
        "privacy_redactions": len(privacy_rows),
        "privacy_disposition": "AUTO_CLEAR",
        "publication_revision": publication["revision"],
        "publication_sha256": "sha256:" + sha256_file(case / "publication.json"),
        "artifacts": publication["artifacts"],
        "result": "pass",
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
    case_dir = work_root / "synthetic-extraction"
    job = client.resume_job(case_dir, state["job_id"])
    if job.request_checksum != state["request_checksum"]:
        raise RuntimeError("restart request checksum differs from initial evidence")
    serialized = client.serialize_job(job)
    reconciled = transport.reconcile(serialized)
    verified = verify_envelope(
        reconciled,
        expected_direction="b_to_a",
        expected_payload_type="remote_result",
        keyring=client.b_verification_keys,
    )
    remote_result = RemoteLLMResultV1.model_validate(verified.payload)
    verify_result_integrity(remote_result)
    if (
        verified.payload_sha256 != state["response_payload_sha256"]
        or remote_result.result_checksum != state["result_checksum"]
        or remote_result.job_id != state["job_id"]
        or remote_result.request_checksum != state["request_checksum"]
    ):
        raise RuntimeError("restart reconciliation changed immutable result evidence")
    authoritative = client.accept_result(reconciled, case_dir)
    if authoritative is None or not authoritative.is_file():
        raise RuntimeError("fresh reconciliation envelope was not accepted on Server A")
    result = {
        "ok": True,
        "phase": "after-restart",
        "persistence": "pass",
        "fresh_transport_envelope": "pass",
        "immutable_inner_result": "pass",
    }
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
