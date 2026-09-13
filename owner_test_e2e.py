#!/usr/bin/env python3
"""Trusted Server A composition for one real owner-only physical E2E case."""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import stat
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import case_state
from dashboard.auth import load_auth_settings
from dashboard.config import OWNER_USER_ID
from llm_execution.contracts import GenerationRequirements, StageName
from llm_execution.stages import build_request
from mark_analysis_started import mark as mark_analysis_started
from server_boundary.bundle import OutboundBundleStore, verify_clearance
from server_boundary.errors import BoundaryError
from server_boundary.network_client import HTTPSRemoteTransport, NetworkTimeouts
from server_boundary.security import canonical_json_bytes, sha256_bytes
from server_boundary.server_a import ServerAClient
from server_boundary.store import AJobStore
from state_atomicity import atomic_append_text, atomic_write_json, sha256_file


REPOSITORY_ROOT = Path(__file__).resolve().parent
CASES_ROOT = REPOSITORY_ROOT / "cases"
DEFAULT_CONFIG = Path.home() / ".config" / "agropipe-owner-test" / "owner-test.env"
AUTHORIZATION_FILENAME = "owner_test_openai_authorization.json"
TIMELINE_FILENAME = "owner_test_e2e_timeline.jsonl"
AUTH_SCHEMA = "agro.owner-test-openai-authorization/v1.0"
ROUTE_BINDING_SCHEMA = "agro.owner-test-openai-route-binding/v1.0"
PROFILE = "owner-test-openai"
FORBIDDEN_CASE_ID = "2026-09-08_001"
CASE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
SHA_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")


class OwnerTestE2EError(RuntimeError):
    pass


@dataclass(frozen=True)
class RouteConfig:
    hmac_file: Path
    host: str
    port: int
    server_name: str
    ca_certificate: Path
    client_certificate: Path
    client_private_key: Path
    expected_release: str
    execution_profile: str


@dataclass(frozen=True)
class SigningMaterial:
    key_id: str
    secret: bytes
    b_keys: dict[str, bytes]


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _read_env(path: Path) -> dict[str, str]:
    if path.is_symlink() or not path.is_file():
        raise OwnerTestE2EError(f"configuration file is missing or unsafe: {path}")
    metadata = path.stat()
    if stat.S_IMODE(metadata.st_mode) & 0o077:
        raise OwnerTestE2EError(f"configuration file permissions are unsafe: {path}")
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line or line.lstrip().startswith("#"):
            continue
        name, separator, value = line.partition("=")
        if not separator or not name:
            raise OwnerTestE2EError(f"malformed configuration row in {path}")
        values[name] = value
    return values


def _required(values: dict[str, str], name: str) -> str:
    value = values.get(name, "").strip()
    if not value:
        raise OwnerTestE2EError(f"required owner-test configuration is missing: {name}")
    return value


def load_route_config(path: Path | str = DEFAULT_CONFIG) -> RouteConfig:
    values = _read_env(Path(path))
    try:
        port = int(_required(values, "AGROPIPE_OWNER_TEST_B_PORT"))
    except ValueError as exc:
        raise OwnerTestE2EError("owner-test B port is invalid") from exc
    expected_release = _required(values, "AGROPIPE_OWNER_TEST_EXPECTED_RELEASE")
    profile = _required(values, "AGROPIPE_OWNER_TEST_EXECUTION_PROFILE")
    if not 1 <= port <= 65535 or port == 8443:
        raise OwnerTestE2EError("owner-test B port must be isolated from default Mock")
    if not COMMIT_RE.fullmatch(expected_release):
        raise OwnerTestE2EError("owner-test expected release must be an exact Git SHA")
    if profile != PROFILE:
        raise OwnerTestE2EError("owner-test execution profile is not exact")
    return RouteConfig(
        hmac_file=Path(_required(values, "AGROPIPE_OWNER_TEST_HMAC_FILE")),
        host=_required(values, "AGROPIPE_OWNER_TEST_B_HOST"),
        port=port,
        server_name=_required(values, "AGROPIPE_OWNER_TEST_B_SERVER_NAME"),
        ca_certificate=Path(_required(values, "AGROPIPE_OWNER_TEST_B_CA")),
        client_certificate=Path(_required(values, "AGROPIPE_OWNER_TEST_A_CERT")),
        client_private_key=Path(_required(values, "AGROPIPE_OWNER_TEST_A_KEY")),
        expected_release=expected_release,
        execution_profile=profile,
    )


def load_signing_material(path: Path | str) -> SigningMaterial:
    values = _read_env(Path(path))
    try:
        key_id = _required(values, "AGROPIPE_A_SIGNING_KEY_ID")
        secret = bytes.fromhex(_required(values, "AGROPIPE_A_SIGNING_SECRET_HEX"))
        raw_b_keys = json.loads(_required(values, "AGROPIPE_B_HMAC_KEYS"))
        b_keys = {str(key): bytes.fromhex(str(value)) for key, value in raw_b_keys.items()}
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        raise OwnerTestE2EError("owner-test HMAC file is malformed") from exc
    if (
        not key_id.startswith("a-owner-test-")
        or len(secret) < 32
        or len(b_keys) != 1
        or any(not key.startswith("b-owner-test-") or len(value) < 32 for key, value in b_keys.items())
    ):
        raise OwnerTestE2EError("owner-test HMAC identities are not isolated")
    return SigningMaterial(key_id=key_id, secret=secret, b_keys=b_keys)


def _case_dir(case_id: str) -> Path:
    if case_id == FORBIDDEN_CASE_ID:
        raise OwnerTestE2EError("historical case is forbidden for physical owner-only E2E")
    if not CASE_ID_RE.fullmatch(case_id):
        raise OwnerTestE2EError("case ID is invalid")
    root = CASES_ROOT.resolve()
    candidate = root / case_id
    if candidate.is_symlink():
        raise OwnerTestE2EError("case directory cannot be a symbolic link")
    path = candidate.resolve()
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise OwnerTestE2EError("case path escapes the production cases root") from exc
    if path.is_symlink() or not path.is_dir():
        raise OwnerTestE2EError("case does not exist in the production cases root")
    return path


def _load_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise OwnerTestE2EError(f"required durable state is unreadable: {path.name}") from exc
    if not isinstance(value, dict):
        raise OwnerTestE2EError(f"required durable state is not an object: {path.name}")
    return value


def _read_originating_user(case_dir: Path) -> int | None:
    intake = case_dir / "intake.md"
    if not intake.is_file():
        return None
    for line in intake.read_text(encoding="utf-8").splitlines():
        name, separator, value = line.partition(":")
        if separator and name.strip() == "max_user_id":
            stripped = value.strip()
            return int(stripped) if stripped.isdigit() else None
    return None


def _assert_trusted_case(case_dir: Path, operator: str) -> dict[str, Any]:
    settings = load_auth_settings()
    if not settings.configured or operator != settings.username:
        raise OwnerTestE2EError("operator is not the configured authenticated dashboard admin")
    if OWNER_USER_ID is None:
        raise OwnerTestE2EError("trusted MAX owner is not configured on Server A")
    assembly = _load_json(case_dir / "assembly.json")
    if (
        assembly.get("schema") != "agro.case-assembly/v1.0"
        or assembly.get("status") != "committed"
        or assembly.get("case_id") != case_dir.name
        or str(assembly.get("user_id")) != str(OWNER_USER_ID)
    ):
        raise OwnerTestE2EError("case is not a committed real owner ingress assembly")
    metadata = case_state.load_operator_metadata(case_dir / case_state.OPERATOR_METADATA_FILENAME)
    if metadata.get("classification") != "test":
        raise OwnerTestE2EError("owner-only OpenAI execution requires TEST classification")
    origin = _read_originating_user(case_dir)
    if origin != OWNER_USER_ID:
        raise OwnerTestE2EError("case does not originate from the configured owner MAX chat")
    return {"assembly": assembly, "metadata": metadata, "owner_id": origin}


def _release_head() -> str:
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=REPOSITORY_ROOT,
        text=True,
        capture_output=True,
        check=True,
    ).stdout.strip()
    if not COMMIT_RE.fullmatch(head):
        raise OwnerTestE2EError("Server A checkout has no exact release identity")
    changed = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=no"],
        cwd=REPOSITORY_ROOT,
        text=True,
        capture_output=True,
        check=True,
    ).stdout.splitlines()
    unsafe = [row for row in changed if row[3:] != "geo_cache.json"]
    if unsafe:
        raise OwnerTestE2EError("Server A tracked application source is not release-clean")
    return head


def _generation(stage: StageName) -> GenerationRequirements:
    return GenerationRequirements(
        temperature=None,
        max_output_tokens=16_000,
        timeout_seconds=120.0 if stage == StageName.EXTRACTION else 180.0,
    )


def _request(stage: StageName, case_dir: Path):
    return build_request(stage, case_dir, generation=_generation(stage))


def _client(signing: SigningMaterial) -> ServerAClient:
    return ServerAClient(
        signing_key_id=signing.key_id,
        signing_secret=signing.secret,
        b_verification_keys=signing.b_keys,
    )


def _transport(config: RouteConfig) -> HTTPSRemoteTransport:
    return HTTPSRemoteTransport(
        host=config.host,
        port=config.port,
        server_name=config.server_name,
        ca_certificate=config.ca_certificate,
        client_certificate=config.client_certificate,
        client_private_key=config.client_private_key,
        timeouts=NetworkTimeouts(connect_seconds=3.0, response_seconds=205.0),
        max_delivery_attempts=1,
    )


def _event(case_dir: Path, event: str, **details: Any) -> dict[str, Any]:
    row = {
        "schema": "agro.owner-test-e2e-event/v1.0",
        "event_id": "otevt_" + uuid.uuid4().hex,
        "event": event,
        "occurred_at": _utc_now().isoformat(),
        "details": details,
    }
    atomic_append_text(
        case_dir / TIMELINE_FILENAME,
        json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n",
    )
    return row


def _hmac_signature(secret: bytes, payload: dict[str, Any]) -> str:
    return "hmac-sha256:" + hmac.new(secret, canonical_json_bytes(payload), hashlib.sha256).hexdigest()


def _authorization_material(
    *,
    case_dir: Path,
    operator: str,
    request,
    bundle_sha256: str,
    clearance_id: str,
    signing: SigningMaterial,
    release: str,
    authorized_at: datetime,
    expires_at: datetime,
) -> dict[str, Any]:
    owner_reference = f"max_user_id:{OWNER_USER_ID}".encode("utf-8")
    return {
        "schema": AUTH_SCHEMA,
        "authorization_id": "otauth_" + uuid.uuid4().hex,
        "purpose": "physical-owner-only-e2e",
        "case_id": case_dir.name,
        "classification": "test",
        "owner_bound": True,
        "owner_reference_sha256": sha256_bytes(owner_reference),
        "authorized_by": operator,
        "authorized_at": authorized_at.isoformat(),
        "expires_at": expires_at.isoformat(),
        "application_release": release,
        "execution_profile": PROFILE,
        "a_signing_key_id": signing.key_id,
        "stage": StageName.EXTRACTION.value,
        "case_revision": request.case_revision,
        "input_manifest_hash": request.input_manifest_hash,
        "prompt_hash": request.prompt_hash,
        "outbound_bundle_sha256": bundle_sha256,
        "privacy_clearance_id": clearance_id,
    }


def _validate_authorization(
    case_dir: Path,
    record: dict[str, Any],
    signing: SigningMaterial,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    required = {
        "schema", "authorization_id", "purpose", "case_id", "classification",
        "owner_bound", "owner_reference_sha256", "authorized_by", "authorized_at",
        "expires_at", "application_release", "execution_profile", "a_signing_key_id",
        "stage", "case_revision", "input_manifest_hash", "prompt_hash",
        "outbound_bundle_sha256", "privacy_clearance_id", "authorization_sha256",
        "signature",
    }
    if set(record) != required or record.get("schema") != AUTH_SCHEMA:
        raise OwnerTestE2EError("owner-test authorization schema is invalid")
    material = {key: value for key, value in record.items() if key not in {"authorization_sha256", "signature"}}
    expected_hash = sha256_bytes(canonical_json_bytes(material))
    if record["authorization_sha256"] != expected_hash:
        raise OwnerTestE2EError("owner-test authorization hash is invalid")
    expected_signature = _hmac_signature(signing.secret, {**material, "authorization_sha256": expected_hash})
    if not hmac.compare_digest(record["signature"], expected_signature):
        raise OwnerTestE2EError("owner-test authorization signature is invalid")
    current = now or _utc_now()
    try:
        expires = datetime.fromisoformat(record["expires_at"])
    except (TypeError, ValueError) as exc:
        raise OwnerTestE2EError("owner-test authorization expiry is invalid") from exc
    if expires.tzinfo is None or current >= expires:
        raise OwnerTestE2EError("owner-test authorization has expired")
    if (
        record["case_id"] != case_dir.name
        or record["purpose"] != "physical-owner-only-e2e"
        or record["classification"] != "test"
        or record["owner_bound"] is not True
        or record["execution_profile"] != PROFILE
        or record["a_signing_key_id"] != signing.key_id
        or record["stage"] != StageName.EXTRACTION.value
        or record["owner_reference_sha256"]
        != sha256_bytes(f"max_user_id:{OWNER_USER_ID}".encode("utf-8"))
        or not COMMIT_RE.fullmatch(record["application_release"])
        or not all(
            SHA_RE.fullmatch(record[name])
            for name in (
                "case_revision",
                "input_manifest_hash",
                "prompt_hash",
                "outbound_bundle_sha256",
                "authorization_sha256",
            )
        )
    ):
        raise OwnerTestE2EError("owner-test authorization context does not match")
    return record


def prepare(case_id: str, operator: str, config_path: Path | str = DEFAULT_CONFIG) -> dict[str, Any]:
    case_dir = _case_dir(case_id)
    _assert_trusted_case(case_dir, operator)
    config = load_route_config(config_path)
    signing = load_signing_material(config.hmac_file)
    release = _release_head()
    if release != config.expected_release:
        raise OwnerTestE2EError("Server A release does not match owner-test configuration")
    request = _request(StageName.EXTRACTION, case_dir)
    preview = _client(signing).prepare_privacy_preview(request, case_dir)
    store = OutboundBundleStore(case_dir)
    clearance = None
    try:
        clearance = store.load_clearance(preview["bundle_sha256"])
    except BoundaryError:
        pass
    result = {
        "case_id": case_id,
        "case_revision": request.case_revision,
        "input_manifest_hash": request.input_manifest_hash,
        "prompt_hash": request.prompt_hash,
        "bundle_sha256": preview["bundle_sha256"],
        "privacy_policy": preview["policy_version"],
        "media_count": len(preview["media"]),
        "clearance_state": (
            clearance.review_type if clearance is not None else "human-review-required"
        ),
        "release": release,
        "execution_profile": PROFILE,
    }
    _event(case_dir, "privacy_bundle_prepared", **result)
    return result


def authorize(
    case_id: str,
    operator: str,
    *,
    expected_case_revision: str,
    expected_bundle_sha256: str,
    config_path: Path | str = DEFAULT_CONFIG,
    validity_hours: int = 24,
) -> dict[str, Any]:
    case_dir = _case_dir(case_id)
    _assert_trusted_case(case_dir, operator)
    config = load_route_config(config_path)
    signing = load_signing_material(config.hmac_file)
    release = _release_head()
    if release != config.expected_release:
        raise OwnerTestE2EError("Server A release does not match owner-test configuration")
    request = _request(StageName.EXTRACTION, case_dir)
    if request.case_revision != expected_case_revision or not SHA_RE.fullmatch(expected_case_revision):
        raise OwnerTestE2EError("explicit authorization case revision is stale or malformed")
    client = _client(signing)
    preview = client.prepare_privacy_preview(request, case_dir)
    if preview["bundle_sha256"] != expected_bundle_sha256 or not SHA_RE.fullmatch(expected_bundle_sha256):
        raise OwnerTestE2EError("explicit authorization bundle hash is stale or malformed")
    bundle_store = OutboundBundleStore(case_dir)
    bundle = bundle_store.load(expected_bundle_sha256)
    clearance = bundle_store.load_clearance(expected_bundle_sha256)
    verify_clearance(bundle, clearance)
    if clearance.review_type != "human-reviewed":
        raise OwnerTestE2EError("extraction bundle lacks human-reviewed privacy clearance")
    if validity_hours < 1 or validity_hours > 24:
        raise OwnerTestE2EError("authorization validity must be between one and 24 hours")
    now = _utc_now()
    material = _authorization_material(
        case_dir=case_dir,
        operator=operator,
        request=request,
        bundle_sha256=expected_bundle_sha256,
        clearance_id=clearance.clearance_id,
        signing=signing,
        release=release,
        authorized_at=now,
        expires_at=now + timedelta(hours=validity_hours),
    )
    authorization_hash = sha256_bytes(canonical_json_bytes(material))
    record = {
        **material,
        "authorization_sha256": authorization_hash,
        "signature": _hmac_signature(
            signing.secret,
            {**material, "authorization_sha256": authorization_hash},
        ),
    }
    atomic_write_json(
        case_dir / AUTHORIZATION_FILENAME,
        record,
        expected_sha256=None,
    )
    _validate_authorization(case_dir, record, signing)
    _event(
        case_dir,
        "openai_test_authorized",
        authorization_id=record["authorization_id"],
        authorization_sha256=authorization_hash,
        case_revision=request.case_revision,
        bundle_sha256=expected_bundle_sha256,
        clearance_id=clearance.clearance_id,
        operator=operator,
    )
    return {
        "case_id": case_id,
        "authorization_id": record["authorization_id"],
        "authorization_sha256": authorization_hash,
        "expires_at": record["expires_at"],
        "case_revision": request.case_revision,
        "bundle_sha256": expected_bundle_sha256,
        "clearance_id": clearance.clearance_id,
    }


def _load_authorization(case_dir: Path, signing: SigningMaterial) -> dict[str, Any]:
    return _validate_authorization(
        case_dir,
        _load_json(case_dir / AUTHORIZATION_FILENAME),
        signing,
    )


def _bind_job(case_dir: Path, authorization: dict[str, Any], job, signing: SigningMaterial) -> dict[str, Any]:
    material = {
        "schema": ROUTE_BINDING_SCHEMA,
        "authorization_id": authorization["authorization_id"],
        "authorization_sha256": authorization["authorization_sha256"],
        "job_id": job.job_id,
        "stage": job.stage.value,
        "case_revision": job.outbound_bundle.source_revision_hash,
        "request_checksum": job.request_checksum,
        "bundle_sha256": job.outbound_bundle.bundle_sha256,
        "a_signing_key_id": signing.key_id,
        "bound_at": _utc_now().isoformat(),
    }
    binding_hash = sha256_bytes(canonical_json_bytes(material))
    record = {
        **material,
        "binding_sha256": binding_hash,
        "signature": _hmac_signature(
            signing.secret,
            {**material, "binding_sha256": binding_hash},
        ),
    }
    atomic_write_json(
        AJobStore(case_dir).job_dir(job.job_id) / "owner_test_route_binding.json",
        record,
        expected_sha256=None,
    )
    return record


def _run_command(case_dir: Path, event: str, arguments: list[str]) -> None:
    started = time.monotonic()
    completed = subprocess.run(
        [sys.executable, *arguments],
        cwd=REPOSITORY_ROOT,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    duration_ms = round((time.monotonic() - started) * 1000, 3)
    if completed.returncode != 0:
        raise OwnerTestE2EError(
            f"{event} failed with exit code {completed.returncode}"
        )
    _event(case_dir, event, duration_ms=duration_ms)


def _remote_stage(
    *,
    case_dir: Path,
    stage: StageName,
    authorization: dict[str, Any],
    client: ServerAClient,
    signing: SigningMaterial,
    transport: HTTPSRemoteTransport,
    privacy_clearance_id: str | None,
) -> dict[str, Any]:
    request = _request(stage, case_dir)
    job = client.create_job(
        request,
        case_dir,
        privacy_clearance_id=privacy_clearance_id,
        ttl_seconds=900,
    )
    binding = _bind_job(case_dir, authorization, job, signing)
    _event(
        case_dir,
        f"{stage.value}_job_created",
        job_id=job.job_id,
        request_checksum=job.request_checksum,
        case_revision=request.case_revision,
        bundle_sha256=job.outbound_bundle.bundle_sha256,
        clearance_id=job.privacy_clearance.clearance_id,
        route_binding_sha256=binding["binding_sha256"],
    )
    started = time.monotonic()
    output = client.run_remote(job, case_dir, transport)
    duration_ms = round((time.monotonic() - started) * 1000, 3)
    accepted = AJobStore(case_dir).accepted_result(job.job_id)
    if output is None or accepted is None or accepted.status.value != "succeeded":
        category = accepted.error_category if accepted is not None else "no_accepted_result"
        raise OwnerTestE2EError(f"{stage.value} remote execution failed: {category}")
    usage = accepted.provenance.usage.model_dump(mode="json") if accepted.provenance.usage else None
    details = {
        "job_id": job.job_id,
        "request_checksum": job.request_checksum,
        "result_checksum": accepted.result_checksum,
        "provider": accepted.provenance.provider,
        "model": accepted.provenance.model,
        "provider_request_id": accepted.provenance.provider_request_id,
        "prompt_hash": accepted.provenance.prompt_hash,
        "b_input_manifest_hash": accepted.provenance.b_input_manifest_hash,
        "usage": usage,
        "duration_ms": duration_ms,
        "output": output.name,
        "output_sha256": accepted.output_sha256,
        "attempt_number": accepted.provenance.attempt_number,
        "validation": accepted.validation.model_dump(mode="json"),
    }
    _event(case_dir, f"{stage.value}_succeeded", **details)
    return details


def run(case_id: str, operator: str, config_path: Path | str = DEFAULT_CONFIG) -> dict[str, Any]:
    case_dir = _case_dir(case_id)
    _assert_trusted_case(case_dir, operator)
    config = load_route_config(config_path)
    signing = load_signing_material(config.hmac_file)
    release = _release_head()
    if release != config.expected_release:
        raise OwnerTestE2EError("Server A release does not match owner-test configuration")
    authorization = _load_authorization(case_dir, signing)
    if authorization["authorized_by"] != operator or authorization["application_release"] != release:
        raise OwnerTestE2EError("authorization operator or application release changed")
    extraction_request = _request(StageName.EXTRACTION, case_dir)
    if (
        extraction_request.case_revision != authorization["case_revision"]
        or extraction_request.input_manifest_hash != authorization["input_manifest_hash"]
        or extraction_request.prompt_hash != authorization["prompt_hash"]
    ):
        raise OwnerTestE2EError("case changed after explicit OpenAI TEST authorization")
    bundle_store = OutboundBundleStore(case_dir)
    bundle = bundle_store.load(authorization["outbound_bundle_sha256"])
    clearance = bundle_store.load_clearance(authorization["outbound_bundle_sha256"])
    verify_clearance(bundle, clearance)
    if clearance.clearance_id != authorization["privacy_clearance_id"]:
        raise OwnerTestE2EError("privacy clearance changed after authorization")
    for forbidden in (
        "extraction.json", "score.json", "cropcalc.json", "reasoning.json",
        "case.json", case_state.PUBLICATION_FILENAME, "APPROVED", "SEND_REQUESTED",
        "SENDING", "SENT",
    ):
        if (case_dir / forbidden).exists():
            raise OwnerTestE2EError(f"one-shot owner-test workflow refuses pre-existing {forbidden}")

    transport = _transport(config)
    readiness = transport.health_status("ready")
    expected = {
        "status": "ready",
        "provider": "openai",
        "model": "gpt-5.6-sol",
        "reasoning_effort": "medium",
        "execution_profile": PROFILE,
        "release": release,
        "store": False,
    }
    if any(readiness.get(key) != value for key, value in expected.items()):
        raise OwnerTestE2EError("scoped Server B readiness does not match the authorized profile")

    _event(
        case_dir,
        "workflow_started",
        release=release,
        authorization_id=authorization["authorization_id"],
        authorization_sha256=authorization["authorization_sha256"],
        operator=operator,
    )
    _event(case_dir, "server_b_ready", **expected)
    if mark_analysis_started(case_dir):
        _event(case_dir, "analysis_started")

    client = _client(signing)
    try:
        extraction = _remote_stage(
            case_dir=case_dir,
            stage=StageName.EXTRACTION,
            authorization=authorization,
            client=client,
            signing=signing,
            transport=transport,
            privacy_clearance_id=clearance.clearance_id,
        )
        _run_command(case_dir, "geo_completed", ["geo.py", str(case_dir)])

        from weather import _auto_params

        if _auto_params(case_dir) is None:
            _event(case_dir, "weather_not_applicable", reason="coordinates_or_dates_unavailable")
        else:
            _run_command(case_dir, "weather_completed", ["weather.py", str(case_dir)])
        _run_command(
            case_dir,
            "cropcalc_completed",
            [
                "CROPCALC.py",
                str(case_dir / "extraction.json"),
                str(case_dir / "cropcalc.json"),
                str(case_dir / "weather.json"),
                str(case_dir / "geo.json"),
            ],
        )
        _run_command(
            case_dir,
            "score_completed",
            [
                "reasoning/SCORE.py",
                str(case_dir / "extraction.json"),
                str(case_dir / "score.json"),
            ],
        )
        reasoning = _remote_stage(
            case_dir=case_dir,
            stage=StageName.REASONING,
            authorization=authorization,
            client=client,
            signing=signing,
            transport=transport,
            privacy_clearance_id=None,
        )
        _run_command(case_dir, "case_built", ["build_case.py", str(case_dir)])
        _run_command(
            case_dir,
            "publication_rendered",
            ["template/render.py", str(case_dir / "case.json")],
        )
        publication = case_state.load_publication(case_dir, verify_files=True)
        if publication is None:
            raise OwnerTestE2EError("publication manifest was not committed")
        _event(
            case_dir,
            "publication_committed",
            revision=publication["revision"],
            case_sha256=publication["case_sha256"],
            artifacts=publication["artifacts"],
            committed_at=publication["committed_at"],
        )
        _event(case_dir, "workflow_completed", publication_revision=publication["revision"])
        return {
            "case_id": case_id,
            "release": release,
            "authorization_id": authorization["authorization_id"],
            "extraction": extraction,
            "reasoning": reasoning,
            "publication": publication,
            "next_state": "manual-dashboard-review",
        }
    except Exception as exc:
        _event(
            case_dir,
            "workflow_failed",
            failure_type=type(exc).__name__,
            failure_category=str(exc)[:240],
        )
        raise


def status(case_id: str) -> dict[str, Any]:
    case_dir = _case_dir(case_id)
    rows = []
    timeline = case_dir / TIMELINE_FILENAME
    if timeline.is_file():
        for line in timeline.read_text(encoding="utf-8").splitlines():
            value = json.loads(line)
            if not isinstance(value, dict):
                raise OwnerTestE2EError("owner-test timeline is corrupt")
            rows.append(value)
    publication = case_state.load_publication(case_dir, verify_files=True)
    return {
        "case_id": case_id,
        "events": rows,
        "publication": publication,
        "approval": (case_dir / "APPROVED").is_file(),
        "send_requested": (case_dir / "SEND_REQUESTED").is_file(),
        "sending": (case_dir / "SENDING").is_file(),
        "sent": (case_dir / "SENT").is_file(),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run one trusted physical owner-only E2E case")
    parser.add_argument("action", choices=("prepare", "authorize", "run", "status"))
    parser.add_argument("case_id")
    parser.add_argument("--operator")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG))
    parser.add_argument("--expected-case-revision")
    parser.add_argument("--expected-bundle-sha")
    args = parser.parse_args(argv)
    try:
        if args.action == "status":
            result = status(args.case_id)
        elif not args.operator:
            raise OwnerTestE2EError("trusted operator is required")
        elif args.action == "prepare":
            result = prepare(args.case_id, args.operator, args.config)
        elif args.action == "authorize":
            if not args.expected_case_revision or not args.expected_bundle_sha:
                raise OwnerTestE2EError("authorize requires exact revision and bundle hash")
            result = authorize(
                args.case_id,
                args.operator,
                expected_case_revision=args.expected_case_revision,
                expected_bundle_sha256=args.expected_bundle_sha,
                config_path=args.config,
            )
        else:
            result = run(args.case_id, args.operator, args.config)
    except Exception as exc:
        print(f"owner-test E2E blocked: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
