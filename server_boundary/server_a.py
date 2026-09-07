"""Authoritative Server A client with privacy, correlation and publication."""
from __future__ import annotations

import json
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
    OutboundBundleV1,
    PrivacyClearanceRecordV1,
    RemoteJobStatus,
    RemoteLLMJobV1,
    RemoteLLMResultV1,
)
from .errors import CorrelationError, PrivacyError, ProtocolError, ReplayAmbiguous
from .bundle import OutboundBundleStore, build_outbound_bundle, verify_clearance
from .replay import ReplayDisposition, SQLiteReplayStore
from .privacy import (
    DEFAULT_IMAGE_LIMITS,
    ImageSafetyLimits,
    assert_result_privacy,
    sanitize_provider_inputs,
)
from .security import (
    calculate_job_checksum,
    calculate_job_payload_hash,
    canonical_json_bytes,
    sha256_bytes,
    sign_payload,
    verify_envelope,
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
        image_limits: ImageSafetyLimits = DEFAULT_IMAGE_LIMITS,
    ):
        self.signing_key_id = signing_key_id
        self.signing_secret = signing_secret
        self.b_verification_keys = dict(b_verification_keys)
        self.image_limits = image_limits

    def _bundle_for_request(
        self,
        request: LLMRequest,
        case_dir: Path | str,
    ) -> tuple[Path, OutboundBundleV1]:
        case_dir = Path(case_dir).resolve()
        if request.case_id != case_dir.name:
            raise CorrelationError("local request case identity does not match its directory")
        assert_request_fresh(request, case_dir)
        inputs = hydrate_request(request, case_dir)
        artifacts, media = sanitize_provider_inputs(
            request, inputs, image_limits=self.image_limits
        )
        bundle = build_outbound_bundle(
            stage=request.stage,
            source_revision_hash=request.case_revision,
            artifacts=artifacts,
            media=media,
            created_at=request.created_at,
        )
        return case_dir, bundle

    def prepare_privacy_preview(
        self,
        request: LLMRequest,
        case_dir: Path | str,
    ) -> dict:
        """Materialize and return the minimal operator review payload."""
        resolved, bundle = self._bundle_for_request(request, case_dir)
        persisted = OutboundBundleStore(resolved).materialize(bundle)
        return OutboundBundleStore(resolved).preview(persisted)

    def approve_privacy_clearance(
        self,
        request: LLMRequest,
        case_dir: Path | str,
        *,
        actor: str,
        note: str | None = None,
        now: datetime | None = None,
    ) -> PrivacyClearanceRecordV1:
        """Human clearance for the exact bytes shown in a privacy preview."""
        resolved, bundle = self._bundle_for_request(request, case_dir)
        store = OutboundBundleStore(resolved)
        persisted = store.materialize(bundle)
        return store.approve(
            persisted,
            actor=actor,
            review_type="human-reviewed",
            note=note,
            now=now,
        )

    def create_job(
        self,
        request: LLMRequest,
        case_dir: Path | str,
        *,
        media_privacy_approved: bool = False,
        privacy_clearance_id: str | None = None,
        privacy_actor: str | None = None,
        now: datetime | None = None,
        ttl_seconds: int = 600,
    ) -> RemoteLLMJobV1:
        case_dir, bundle = self._bundle_for_request(request, case_dir)
        artifacts = bundle.input_artifacts
        media = bundle.ordered_media
        if media and not media_privacy_approved and privacy_clearance_id is None:
            raise PrivacyError("media requires explicit A-side privacy approval")
        bundle_store = OutboundBundleStore(case_dir)
        bundle = bundle_store.materialize(bundle)
        if privacy_clearance_id is not None:
            clearance = bundle_store.load_clearance(bundle.manifest.bundle_sha256)
            if clearance.clearance_id != privacy_clearance_id:
                raise PrivacyError("privacy clearance does not identify the current bundle")
        elif media:
            metadata_path = case_dir / "operator_metadata.json"
            if metadata_path.is_file():
                try:
                    classification = json.loads(
                        metadata_path.read_text(encoding="utf-8")
                    ).get("classification")
                except (OSError, json.JSONDecodeError, AttributeError) as exc:
                    raise PrivacyError("case classification is unavailable for clearance") from exc
                if classification == "client":
                    raise PrivacyError(
                        "CLIENT media requires a pre-existing exact human clearance"
                    )
            clearance = bundle_store.approve(
                bundle,
                actor=privacy_actor or "explicit-a-side-operator",
                review_type="human-reviewed",
                now=now,
                note="compatibility approval converted to exact bundle clearance",
            )
        else:
            clearance = bundle_store.approve(
                bundle,
                actor="automated-privacy-gate",
                review_type="automated-only",
                now=now,
            )
        verify_clearance(bundle, clearance)
        store = AJobStore(case_dir)
        case_operation_identity = store.case_operation_identity()
        created_at = now or datetime.now(timezone.utc)
        if ttl_seconds < 1:
            raise ValueError("job TTL must be positive")
        logical_material = {
            "stage": request.stage.value,
            "opaque_case_operation_identity": case_operation_identity,
            "case_revision": request.case_revision,
            "outbound_bundle_sha256": bundle.manifest.bundle_sha256,
            "prompt_id": request.prompt_id,
            "prompt_version": request.prompt_version,
            "prompt_hash": request.prompt_hash,
            "sanitized_artifacts": [
                {
                    "role": item.role,
                    "media_type": item.media_type,
                    "sha256": item.sha256,
                    "sanitizer_version": item.sanitizer_version,
                }
                for item in artifacts
            ],
            "sanitized_media": [
                {
                    "position": item.position,
                    "slot": item.slot.value,
                    "sha256": item.sha256,
                    "sanitizer_version": item.sanitizer_version,
                }
                for item in media
            ],
            "expected_output_schema": request.expected_output_schema,
            "generation": request.generation.model_dump(mode="json"),
            "attempt_number": request.attempt_number,
        }
        logical_digest = sha256_bytes(canonical_json_bytes(logical_material)).split(":", 1)[1]
        idempotency_key = "idem_" + logical_digest
        job_id = "job_" + logical_digest[:32]
        correlation_digest = sha256_bytes(
            canonical_json_bytes({"purpose": "correlation", "logical": idempotency_key})
        ).split(":", 1)[1]
        correlation_id = "corr_" + correlation_digest[:32]
        payload = {
            "schema": "agro.remote_llm.job/v1.1",
            "protocol_version": "1.1",
            "job_id": job_id,
            "correlation_id": correlation_id,
            "stage": request.stage.value,
            "prompt_id": request.prompt_id,
            "prompt_version": request.prompt_version,
            "prompt_hash": request.prompt_hash,
            "expected_output_schema": request.expected_output_schema,
            "outbound_bundle": bundle.manifest.model_dump(mode="json", by_alias=True),
            "privacy_clearance": clearance.public_proof.model_dump(
                mode="json", by_alias=True
            ),
            "input_artifacts": [item.model_dump(mode="json") for item in artifacts],
            "ordered_media": [item.model_dump(mode="json") for item in media],
            "generation": request.generation.model_dump(mode="json"),
            "attempt_number": request.attempt_number,
            "created_at": created_at.isoformat(),
            "expires_at": (created_at + timedelta(seconds=ttl_seconds)).isoformat(),
        }
        payload["payload_sha256"] = calculate_job_payload_hash(payload)
        payload["idempotency_key"] = idempotency_key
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
            outbound_bundle_sha256=bundle.manifest.bundle_sha256,
            privacy_clearance_id=clearance.clearance_id,
            idempotency_key=job.idempotency_key,
            created_at=job.created_at,
            expires_at=job.expires_at,
        )
        persisted, _ = store.create_or_load(mapping, request, job)
        return persisted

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

    def _recover_accepted_output(
        self,
        store: AJobStore,
        mapping: AJobMappingV1,
        accepted: RemoteLLMResultV1,
        case_dir: Path | str,
    ) -> Path | None:
        if accepted.status != RemoteJobStatus.SUCCEEDED:
            return None
        if (
            accepted.job_id != mapping.job_id
            or accepted.correlation_id != mapping.correlation_id
            or accepted.request_checksum != mapping.remote_request_checksum
            or accepted.output_schema_id != mapping.expected_output_schema
        ):
            raise CorrelationError("accepted result no longer matches its A-side mapping")
        request = store.load_request(mapping.job_id)
        if (
            request.request_id != mapping.local_request_id
            or request.case_revision != mapping.local_case_revision
            or request.input_manifest_hash != mapping.local_input_manifest_hash
        ):
            raise CorrelationError("accepted result local request binding is inconsistent")
        try:
            assert_request_fresh(request, case_dir)
        except StaleCaseRevision as exc:
            raise CorrelationError(
                "local case revision changed before accepted result recovery"
            ) from exc
        candidate = accepted.validated_structured_output
        if candidate is None or accepted.output_sha256 is None:
            raise ProtocolError("accepted successful result has no output evidence")
        validated_candidate = validate_structure(
            mapping.stage, candidate, f"accepted result {accepted.job_id}"
        )
        if sha256_bytes(canonical_json_bytes(validated_candidate)) != accepted.output_sha256:
            raise CorrelationError("accepted output no longer matches its durable hash")
        exact_inputs = hydrate_request(request, case_dir)
        if validate_semantics(mapping.stage, validated_candidate, exact_inputs):
            raise ProtocolError("accepted output failed recovery semantic validation")
        target = Path(case_dir).resolve() / STAGES[mapping.stage].output_filename

        def verify_existing() -> None:
            try:
                loaded = json.loads(target.read_text(encoding="utf-8"))
                if not isinstance(loaded, dict):
                    raise ValueError("target is not a JSON object")
                validated_target = validate_structure(
                    mapping.stage, loaded, f"existing target {target}"
                )
                actual = sha256_bytes(canonical_json_bytes(validated_target))
                if actual != accepted.output_sha256:
                    raise ValueError("target canonical hash differs from accepted output")
                if validate_semantics(mapping.stage, validated_target, exact_inputs):
                    raise ValueError("target semantic validation failed")
            except Exception as exc:
                store.save_publication_conflict(
                    mapping.job_id,
                    target,
                    expected_output_sha256=accepted.output_sha256,
                    reason=type(exc).__name__,
                )
                raise CorrelationError(
                    "existing authoritative target conflicts with accepted remote result"
                ) from exc

        if target.is_file():
            verify_existing()
            return target
        try:
            store.publish_output(
                mapping.job_id,
                target.name,
                validated_candidate,
            )
        except ProtocolError:
            if not target.is_file():
                raise
        verify_existing()
        return target

    def run_remote(
        self,
        job: RemoteLLMJobV1,
        case_dir: Path | str,
        transport: ByteTransport,
        *,
        now: datetime | None = None,
    ) -> Path | None:
        store = AJobStore(case_dir)
        mapping = store.load_mapping(job.job_id)
        request = store.load_request(job.job_id)
        if (
            mapping.outbound_bundle_sha256 != job.outbound_bundle.bundle_sha256
            or mapping.privacy_clearance_id != job.privacy_clearance.clearance_id
        ):
            raise CorrelationError("durable bundle clearance binding differs from the job")
        try:
            assert_request_fresh(request, case_dir)
        except StaleCaseRevision as exc:
            raise CorrelationError("local case changed after bundle clearance") from exc
        bundle_store = OutboundBundleStore(case_dir)
        bundle = bundle_store.load(mapping.outbound_bundle_sha256)
        clearance = bundle_store.load_clearance(mapping.outbound_bundle_sha256)
        verify_clearance(bundle, clearance)
        if (
            bundle.manifest != job.outbound_bundle
            or clearance.public_proof != job.privacy_clearance
        ):
            raise CorrelationError("job does not match its immutable bundle clearance")
        if store.status(job.job_id) == RemoteJobStatus.SUCCEEDED:
            accepted = store.accepted_result(job.job_id)
            if accepted is None:
                raise CorrelationError("succeeded job is missing its accepted result")
            mapping = store.load_mapping(job.job_id)
            return self._recover_accepted_output(store, mapping, accepted, case_dir)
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
        verified = verify_envelope(
            serialized,
            expected_direction="b_to_a",
            expected_payload_type="remote_result",
            keyring=self.b_verification_keys,
            now=now,
        )
        payload = verified.payload
        try:
            result = RemoteLLMResultV1.model_validate(payload)
        except ValidationError as exc:
            raise ProtocolError("unsupported or malformed remote result") from exc
        verify_result_integrity(result)
        store = AJobStore(case_dir)
        replay = SQLiteReplayStore(store.root / "received_nonces.sqlite3")
        current = now or datetime.now(timezone.utc)
        replay_disposition = replay.begin(
            direction=verified.direction,
            nonce=verified.nonce,
            envelope_sha256=verified.envelope_sha256,
            payload_sha256=verified.payload_sha256,
            key_id=verified.key_id,
            issued_at=verified.issued_at,
            expires_at=verified.expires_at,
            now=current,
        )
        mapping = store.load_mapping(result.job_id)
        accepted = store.accepted_result(result.job_id)
        if replay_disposition == ReplayDisposition.PENDING_EXACT and accepted is None:
            raise ReplayAmbiguous(
                "signed result nonce was seen without proven durable acceptance"
            )
        if accepted is not None:
            if accepted.result_checksum != result.result_checksum:
                raise CorrelationError("a different result arrived after acceptance")
            target = self._recover_accepted_output(store, mapping, accepted, case_dir)
            if store.status(result.job_id) not in {
                RemoteJobStatus.SUCCEEDED,
                RemoteJobStatus.FAILED,
                RemoteJobStatus.CANCELLED,
            }:
                recovered_status = (
                    RemoteJobStatus.SUCCEEDED
                    if accepted.status == RemoteJobStatus.SUCCEEDED
                    else RemoteJobStatus.CANCELLED
                    if accepted.attempt_status == ExecutionStatus.CANCELLED
                    else RemoteJobStatus.FAILED
                )
                store.append_event(
                    result.job_id,
                    recovered_status,
                    result_checksum=accepted.result_checksum,
                    now=current,
                )
            replay.mark_accepted(
                direction=verified.direction,
                nonce=verified.nonce,
                envelope_sha256=verified.envelope_sha256,
                now=current,
            )
            return target

        if result.correlation_id != mapping.correlation_id:
            raise CorrelationError("result correlation identity mismatch")
        if result.request_checksum != mapping.remote_request_checksum:
            raise CorrelationError("result belongs to a different remote request")
        if result.output_schema_id != mapping.expected_output_schema:
            raise CorrelationError("result declares an unexpected output schema")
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
            store.save_accepted_result(result)
            store.append_event(result.job_id, final_state, result_checksum=result.result_checksum)
            replay.mark_accepted(
                direction=verified.direction,
                nonce=verified.nonce,
                envelope_sha256=verified.envelope_sha256,
                now=current,
            )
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
        published = self._recover_accepted_output(store, mapping, result, case_dir)
        store.append_event(
            result.job_id,
            RemoteJobStatus.SUCCEEDED,
            result_checksum=result.result_checksum,
            now=current,
        )
        replay.mark_accepted(
            direction=verified.direction,
            nonce=verified.nonce,
            envelope_sha256=verified.envelope_sha256,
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
