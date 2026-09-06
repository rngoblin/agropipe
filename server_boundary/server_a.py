"""Authoritative Server A client with privacy, correlation and publication."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Mapping, Protocol

from pydantic import ValidationError

from llm_execution.contracts import ExecutionStatus, LLMRequest
from llm_execution.stages import (
    STAGES,
    StaleCaseRevision,
    assert_request_fresh,
    hydrate_request,
    validate_semantics,
    validate_structure,
)

from .contracts import (
    AJobMappingV1,
    RemoteJobStatus,
    RemoteLLMJobV1,
    RemoteLLMResultV1,
)
from .errors import CorrelationError, ProtocolError
from .privacy import assert_result_privacy, sanitize_provider_inputs
from .security import (
    calculate_job_checksum,
    calculate_job_payload_hash,
    canonical_json_bytes,
    sha256_bytes,
    sign_payload,
    verify_and_open_envelope,
    verify_result_integrity,
)
from .store import AJobStore


class ByteTransport(Protocol):
    def send(self, serialized: bytes) -> bytes: ...


class ReconciliationTransport(ByteTransport, Protocol):
    def reconcile(self, serialized: bytes) -> bytes: ...
    def cancel(self, serialized: bytes) -> str: ...


class ServerAClient:
    """The only component allowed to correlate a remote job to a local case."""

    def __init__(
        self,
        *,
        signing_key_id: str,
        signing_secret: bytes,
        b_verification_keys: Mapping[str, bytes],
    ):
        self.signing_key_id = signing_key_id
        self.signing_secret = signing_secret
        self.b_verification_keys = dict(b_verification_keys)

    def create_job(
        self,
        request: LLMRequest,
        case_dir: Path | str,
        *,
        media_privacy_approved: bool = False,
        now: datetime | None = None,
        ttl_seconds: int = 600,
    ) -> RemoteLLMJobV1:
        case_dir = Path(case_dir).resolve()
        if request.case_id != case_dir.name:
            raise CorrelationError("local request case identity does not match its directory")
        assert_request_fresh(request, case_dir)
        inputs = hydrate_request(request, case_dir)
        artifacts, media = sanitize_provider_inputs(
            request,
            inputs,
            media_privacy_approved=media_privacy_approved,
        )
        created_at = now or datetime.now(timezone.utc)
        if ttl_seconds < 1:
            raise ValueError("job TTL must be positive")
        job_id = "job_" + uuid.uuid4().hex
        correlation_id = "corr_" + uuid.uuid4().hex
        payload = {
            "schema": "agro.remote_llm.job/v1.0",
            "protocol_version": "1.0",
            "job_id": job_id,
            "correlation_id": correlation_id,
            "stage": request.stage.value,
            "prompt_id": request.prompt_id,
            "prompt_version": request.prompt_version,
            "prompt_hash": request.prompt_hash,
            "expected_output_schema": request.expected_output_schema,
            "input_artifacts": [item.model_dump(mode="json") for item in artifacts],
            "ordered_media": [item.model_dump(mode="json") for item in media],
            "generation": request.generation.model_dump(mode="json"),
            "attempt_number": request.attempt_number,
            "created_at": created_at.isoformat(),
            "expires_at": (created_at + timedelta(seconds=ttl_seconds)).isoformat(),
        }
        payload["payload_sha256"] = calculate_job_payload_hash(payload)
        idempotency_material = {
            "job_id": job_id,
            "correlation_id": correlation_id,
            "payload_sha256": payload["payload_sha256"],
            "stage": request.stage.value,
            "prompt_hash": request.prompt_hash,
        }
        payload["idempotency_key"] = "idem_" + sha256_bytes(
            canonical_json_bytes(idempotency_material)
        ).split(":", 1)[1]
        payload["request_checksum"] = "sha256:" + "0" * 64
        normalized = RemoteLLMJobV1.model_validate(payload).model_dump(mode="json", by_alias=True)
        normalized["request_checksum"] = calculate_job_checksum(normalized)
        job = RemoteLLMJobV1.model_validate(normalized)
        mapping = AJobMappingV1(
            job_id=job.job_id,
            correlation_id=job.correlation_id,
            local_case_id=request.case_id,
            local_case_revision=request.case_revision,
            local_request_id=request.request_id,
            local_input_manifest_hash=request.input_manifest_hash,
            stage=request.stage,
            expected_output_schema=request.expected_output_schema,
            remote_request_checksum=job.request_checksum,
            idempotency_key=job.idempotency_key,
            created_at=job.created_at,
            expires_at=job.expires_at,
        )
        AJobStore(case_dir).create(mapping, request, job)
        return job

    def resume_job(self, case_dir: Path | str, job_id: str) -> RemoteLLMJobV1:
        """Load the exact remote job after an A process restart."""
        return AJobStore(case_dir).load_remote_job(job_id)

    def serialize_job(self, job: RemoteLLMJobV1, *, now: datetime | None = None) -> bytes:
        return sign_payload(
            job.model_dump(mode="json", by_alias=True),
            direction="a_to_b",
            payload_type="remote_job",
            key_id=self.signing_key_id,
            secret=self.signing_secret,
            now=now,
        )

    def run_remote(
        self,
        job: RemoteLLMJobV1,
        case_dir: Path | str,
        transport: ByteTransport,
        *,
        now: datetime | None = None,
    ) -> Path | None:
        store = AJobStore(case_dir)
        if store.status(job.job_id) == RemoteJobStatus.SUCCEEDED:
            accepted = store.accepted_result(job.job_id)
            if accepted is None:
                raise CorrelationError("succeeded job is missing its accepted result")
            return Path(case_dir).resolve() / STAGES[job.stage].output_filename
        serialized = self.serialize_job(job, now=now)
        store.append_event(job.job_id, RemoteJobStatus.SENT, now=now)
        try:
            response = transport.send(serialized)
        except Exception:
            store.append_event(job.job_id, RemoteJobStatus.UNKNOWN_AMBIGUOUS, now=now)
            raise
        store.append_event(job.job_id, RemoteJobStatus.ACCEPTED_BY_B, now=now)
        store.append_event(job.job_id, RemoteJobStatus.RUNNING, now=now)
        return self.accept_result(response, case_dir, now=now)

    def reconcile_remote(
        self,
        job: RemoteLLMJobV1,
        case_dir: Path | str,
        transport: ReconciliationTransport,
        *,
        now: datetime | None = None,
    ) -> Path | None:
        """Resolve an ambiguous delivery without creating a new logical job."""
        serialized = self.serialize_job(job, now=now)
        response = transport.reconcile(serialized)
        return self.accept_result(response, case_dir, now=now)

    def cancel_remote(
        self,
        job: RemoteLLMJobV1,
        case_dir: Path | str,
        transport: ReconciliationTransport,
        *,
        now: datetime | None = None,
    ) -> str:
        self.cancel_job(case_dir, job.job_id, now=now)
        return transport.cancel(self.serialize_job(job, now=now))

    def accept_result(
        self,
        serialized: bytes,
        case_dir: Path | str,
        *,
        now: datetime | None = None,
    ) -> Path | None:
        payload = verify_and_open_envelope(
            serialized,
            expected_direction="b_to_a",
            expected_payload_type="remote_result",
            keyring=self.b_verification_keys,
            now=now,
        )
        try:
            result = RemoteLLMResultV1.model_validate(payload)
        except ValidationError as exc:
            raise ProtocolError("unsupported or malformed remote result") from exc
        verify_result_integrity(result)
        store = AJobStore(case_dir)
        mapping = store.load_mapping(result.job_id)
        accepted = store.accepted_result(result.job_id)
        if accepted is not None:
            if accepted.result_checksum != result.result_checksum:
                raise CorrelationError("a different result arrived after acceptance")
            target = Path(case_dir).resolve() / STAGES[mapping.stage].output_filename
            if not target.is_file() and accepted.validated_structured_output is not None:
                store.publish_output(
                    result.job_id,
                    STAGES[mapping.stage].output_filename,
                    accepted.validated_structured_output,
                )
            return target if target.is_file() else None

        if result.correlation_id != mapping.correlation_id:
            raise CorrelationError("result correlation identity mismatch")
        if result.request_checksum != mapping.remote_request_checksum:
            raise CorrelationError("result belongs to a different remote request")
        if result.output_schema_id != mapping.expected_output_schema:
            raise CorrelationError("result declares an unexpected output schema")
        current = now or datetime.now(timezone.utc)
        if current > mapping.expires_at:
            store.append_event(result.job_id, RemoteJobStatus.EXPIRED, now=current)
            raise CorrelationError("result arrived after the local job expiry")
        state = store.status(result.job_id)
        if state in {RemoteJobStatus.CANCELLED, RemoteJobStatus.EXPIRED, RemoteJobStatus.REJECTED}:
            raise CorrelationError(f"result arrived after terminal state {state.value}")

        request = store.load_request(result.job_id)
        if request.request_id != mapping.local_request_id:
            raise CorrelationError("local request snapshot identity mismatch")
        if request.case_revision != mapping.local_case_revision:
            raise CorrelationError("local request snapshot revision mismatch")
        if request.input_manifest_hash != mapping.local_input_manifest_hash:
            raise CorrelationError("local request manifest mismatch")
        try:
            assert_request_fresh(request, case_dir)
        except StaleCaseRevision as exc:
            store.append_event(result.job_id, RemoteJobStatus.REJECTED, now=current)
            raise CorrelationError("local case revision changed after remote send") from exc

        if result.status != RemoteJobStatus.SUCCEEDED:
            final_state = (
                RemoteJobStatus.CANCELLED
                if result.attempt_status == ExecutionStatus.CANCELLED
                else RemoteJobStatus.FAILED
            )
            store.append_event(result.job_id, final_state, result_checksum=result.result_checksum)
            return None

        candidate = result.validated_structured_output
        if candidate is None:
            raise ProtocolError("successful remote result has no candidate output")
        assert_result_privacy(mapping.stage, candidate)
        validated = validate_structure(mapping.stage, candidate, f"remote result {result.job_id}")
        exact_inputs = hydrate_request(request, case_dir)
        semantic_problems = validate_semantics(mapping.stage, validated, exact_inputs)
        if semantic_problems:
            raise ProtocolError("remote result failed A-side semantic validation")
        target = Path(case_dir).resolve() / STAGES[mapping.stage].output_filename
        if target.exists():
            raise ProtocolError("authoritative artifact already exists before acceptance")
        store.save_accepted_result(result)
        published = store.publish_output(result.job_id, target.name, validated)
        store.append_event(
            result.job_id,
            RemoteJobStatus.SUCCEEDED,
            result_checksum=result.result_checksum,
            now=current,
        )
        return published

    def cancel_job(
        self,
        case_dir: Path | str,
        job_id: str,
        *,
        now: datetime | None = None,
    ) -> None:
        store = AJobStore(case_dir)
        store.load_mapping(job_id)
        if store.status(job_id) == RemoteJobStatus.SUCCEEDED:
            raise ProtocolError("a succeeded job cannot be cancelled")
        store.append_event(job_id, RemoteJobStatus.CANCELLED, now=now)
