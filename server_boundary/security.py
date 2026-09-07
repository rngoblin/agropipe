"""Canonical hashing and standard HMAC authentication for wire bytes."""
from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping

from pydantic import ValidationError

from .contracts import RemoteLLMJobV1, RemoteLLMResultV1, SignedEnvelopeV1
from .errors import AuthenticationError, IntegrityError, ProtocolError


@dataclass(frozen=True)
class VerifiedEnvelope:
    payload: dict[str, Any]
    direction: str
    payload_type: str
    key_id: str
    nonce: str
    issued_at: datetime
    expires_at: datetime
    payload_sha256: str
    envelope_sha256: str


def canonical_json_bytes(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def sha256_bytes(content: bytes) -> str:
    return "sha256:" + hashlib.sha256(content).hexdigest()


def _without(value: Mapping[str, Any], *keys: str) -> dict[str, Any]:
    return {key: item for key, item in value.items() if key not in keys}


def calculate_job_payload_hash(value: Mapping[str, Any]) -> str:
    payload = {
        "input_artifacts": value["input_artifacts"],
        "ordered_media": value["ordered_media"],
    }
    return sha256_bytes(canonical_json_bytes(payload))


def calculate_outbound_bundle_hash(
    manifest: Mapping[str, Any],
    artifacts: Any,
    media: Any,
) -> str:
    """Hash the exact immutable material that is eligible for transport."""
    material = {
        "manifest": _without(manifest, "bundle_sha256"),
        "input_artifacts": artifacts,
        "ordered_media": media,
    }
    return sha256_bytes(canonical_json_bytes(material))


def calculate_clearance_hash(value: Mapping[str, Any]) -> str:
    """Hash the public clearance proof carried inside the signed request."""
    return sha256_bytes(canonical_json_bytes(_without(value, "clearance_sha256")))


def calculate_job_checksum(value: Mapping[str, Any]) -> str:
    return sha256_bytes(canonical_json_bytes(_without(value, "request_checksum")))


def calculate_result_checksum(value: Mapping[str, Any]) -> str:
    return sha256_bytes(canonical_json_bytes(_without(value, "result_checksum")))


def verify_job_integrity(job: RemoteLLMJobV1) -> None:
    payload = job.model_dump(mode="json", by_alias=True)
    if calculate_job_payload_hash(payload) != job.payload_sha256:
        raise IntegrityError("remote job payload hash mismatch")
    if calculate_job_checksum(payload) != job.request_checksum:
        raise IntegrityError("remote job checksum mismatch")
    manifest = job.outbound_bundle.model_dump(mode="json", by_alias=True)
    expected_bundle = calculate_outbound_bundle_hash(
        manifest,
        payload["input_artifacts"],
        payload["ordered_media"],
    )
    if expected_bundle != job.outbound_bundle.bundle_sha256:
        raise IntegrityError("outbound bundle hash mismatch")
    proof = job.privacy_clearance.model_dump(mode="json", by_alias=True)
    if calculate_clearance_hash(proof) != job.privacy_clearance.clearance_sha256:
        raise IntegrityError("privacy clearance proof hash mismatch")


def verify_result_integrity(result: RemoteLLMResultV1) -> None:
    payload = result.model_dump(mode="json", by_alias=True)
    if calculate_result_checksum(payload) != result.result_checksum:
        raise IntegrityError("remote result checksum mismatch")
    if result.validated_structured_output is not None:
        output_hash = sha256_bytes(canonical_json_bytes(result.validated_structured_output))
        if output_hash != result.output_sha256:
            raise IntegrityError("remote result output hash mismatch")


def _signature_value(value: Mapping[str, Any], secret: bytes) -> str:
    unsigned = canonical_json_bytes(_without(value, "signature"))
    return "hmac-sha256:" + hmac.new(secret, unsigned, hashlib.sha256).hexdigest()


def sign_payload(
    payload: Mapping[str, Any],
    *,
    direction: str,
    payload_type: str,
    key_id: str,
    secret: bytes,
    now: datetime | None = None,
    lifetime_seconds: int = 300,
    nonce: str | None = None,
) -> bytes:
    if len(secret) < 32:
        raise ValueError("HMAC secret must contain at least 32 bytes")
    now = now or datetime.now(timezone.utc)
    unsigned = {
        "schema": "agro.remote_llm.signed_envelope/v1.0",
        "protocol_version": "1.0",
        "direction": direction,
        "payload_type": payload_type,
        "key_id": key_id,
        "nonce": nonce or "nonce_" + uuid.uuid4().hex,
        "issued_at": now.isoformat(),
        "expires_at": (now + timedelta(seconds=lifetime_seconds)).isoformat(),
        "payload_sha256": sha256_bytes(canonical_json_bytes(payload)),
        "payload": dict(payload),
    }
    signed = dict(unsigned)
    signed["signature"] = "hmac-sha256:" + "0" * 64
    normalized = SignedEnvelopeV1.model_validate(signed).model_dump(mode="json", by_alias=True)
    normalized["signature"] = _signature_value(normalized, secret)
    envelope = SignedEnvelopeV1.model_validate(normalized)
    return canonical_json_bytes(envelope.model_dump(mode="json", by_alias=True))


def _strict_json_loads(serialized: bytes) -> dict[str, Any]:
    def no_duplicates(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ProtocolError(f"duplicate JSON key: {key}")
            result[key] = value
        return result

    try:
        value = json.loads(serialized.decode("utf-8"), object_pairs_hook=no_duplicates)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProtocolError("wire payload is not valid UTF-8 JSON") from exc
    if not isinstance(value, dict):
        raise ProtocolError("wire envelope must be a JSON object")
    return value


def verify_envelope(
    serialized: bytes,
    *,
    expected_direction: str,
    expected_payload_type: str,
    keyring: Mapping[str, bytes],
    now: datetime | None = None,
) -> VerifiedEnvelope:
    if not isinstance(serialized, bytes):
        raise ProtocolError("transport accepts bytes only")
    raw = _strict_json_loads(serialized)
    try:
        envelope = SignedEnvelopeV1.model_validate(raw)
    except ValidationError as exc:
        raise ProtocolError("unsupported or malformed signed envelope") from exc
    if envelope.direction != expected_direction or envelope.payload_type != expected_payload_type:
        raise AuthenticationError("signed envelope direction or payload type mismatch")
    secret = keyring.get(envelope.key_id)
    if secret is None or len(secret) < 32:
        raise AuthenticationError("unknown signing key")
    expected_signature = _signature_value(raw, secret)
    if not hmac.compare_digest(expected_signature, envelope.signature):
        raise AuthenticationError("HMAC signature mismatch")
    payload = envelope.payload
    if sha256_bytes(canonical_json_bytes(payload)) != envelope.payload_sha256:
        raise IntegrityError("signed envelope payload hash mismatch")
    current = now or datetime.now(timezone.utc)
    if envelope.issued_at > current + timedelta(seconds=60):
        raise AuthenticationError("signed envelope was issued too far in the future")
    if current > envelope.expires_at:
        raise AuthenticationError("signed envelope expired")
    return VerifiedEnvelope(
        payload=dict(payload),
        direction=envelope.direction,
        payload_type=envelope.payload_type,
        key_id=envelope.key_id,
        nonce=envelope.nonce,
        issued_at=envelope.issued_at,
        expires_at=envelope.expires_at,
        payload_sha256=envelope.payload_sha256,
        envelope_sha256=sha256_bytes(serialized),
    )


def verify_and_open_envelope(
    serialized: bytes,
    *,
    expected_direction: str,
    expected_payload_type: str,
    keyring: Mapping[str, bytes],
    now: datetime | None = None,
) -> dict[str, Any]:
    return verify_envelope(
        serialized,
        expected_direction=expected_direction,
        expected_payload_type=expected_payload_type,
        keyring=keyring,
        now=now,
    ).payload
