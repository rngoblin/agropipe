"""Authoritative Server A client with privacy, correlation and publication."""
from __future__ import annotations

import copy
import json
import hmac
import hashlib
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Mapping, Protocol

from pydantic import ValidationError

import media_retention

from llm_execution.contracts import (
    ArtifactScope,
    ExecutionStatus,
    InputArtifact,
    LLMRequest,
    OrderedMedia,
    StageName,
)
from llm_execution.stages import (
    STAGES,
    StaleCaseRevision,
    assert_request_fresh,
    hydrate_request,
    validate_semantics,
    validate_structure,
)
from llm_execution.storage import canonical_json_bytes as execution_canonical_json_bytes

from .contracts import (
    parse_remote_job, parse_remote_result,
    AAuthoritativeOutputBindingV1,
    AJobMappingV1,
    ALocalMediaBindingV1,
    OutboundBundleV1,
    PrivacyClearanceRecordV1,
    RemoteJobStatus,
    RemoteLLMJobV1,
    RemoteLLMResultV1,
)
from .errors import CorrelationError, IntegrityError, PrivacyError, ProtocolError, ReplayAmbiguous
from .bundle import OutboundBundleStore, build_outbound_bundle, verify_clearance
from .intake_manifest import (
    REASON_CODE as INTAKE_MANIFEST_REASON,
    OutboundMediaRejected,
    assert_outbound_media_admissible,
)
from .replay import ReplayDisposition, SQLiteReplayStore
from .privacy import (
    DEFAULT_IMAGE_LIMITS,
    ImageSafetyLimits,
    assert_result_privacy,
    canonical_media_filename,
    sanitize_provider_inputs,
)
from .privacy_evidence import (
    PRIVACY_REVIEW_REQUIRED,
    PrivacyEvidenceStore,
    PrivacyRedactionEvidence,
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


_B_ARTIFACT_FILENAMES = {
    "intake": "intake.md",
    "treatment_history": "treatment_history.md",
    "transcript": "voice.txt",
    "extraction": "extraction.json",
    "score": "score.json",
    "cropcalc": "cropcalc.json",
}


def _media_binding_hash(bindings: tuple[ALocalMediaBindingV1, ...]) -> str | None:
    if not bindings:
        return None
    return sha256_bytes(canonical_json_bytes([
        item.model_dump(mode="json", by_alias=True) for item in bindings
    ]))


def _build_media_bindings(
    request: LLMRequest,
    bundle: OutboundBundleV1,
) -> tuple[ALocalMediaBindingV1, ...]:
    if len(request.ordered_media) != len(bundle.ordered_media):
        raise CorrelationError("local and sanitized media counts differ")
    rows = []
    for local, sanitized in zip(
        request.ordered_media, bundle.ordered_media, strict=True
    ):
        if local.position != sanitized.position:
            raise CorrelationError("local and sanitized media order differs")
        rows.append(ALocalMediaBindingV1(
            position=local.position,
            canonical_filename=canonical_media_filename(
                sanitized.slot, sanitized.position
            ),
            local_relative_path=local.relative_path,
            local_sha256=local.sha256,
            sanitized_sha256=sanitized.sha256,
        ))
    return tuple(rows)


def _expected_b_input_manifest_hash(
    request: LLMRequest,
    bundle: OutboundBundleV1,
) -> str:
    """Reproduce the provider-neutral manifest B builds from sanitized bytes."""
    if len(request.input_artifacts) != len(bundle.input_artifacts):
        raise CorrelationError("local and sanitized artifact counts differ")
    artifact_rows = []
    for local, sanitized in zip(
        request.input_artifacts, bundle.input_artifacts, strict=True
    ):
        if local.role != sanitized.role:
            raise CorrelationError("local and sanitized artifact roles differ")
        relative_path = _B_ARTIFACT_FILENAMES.get(sanitized.role)
        scope = ArtifactScope.CASE
        if relative_path is None:
            if local.scope != ArtifactScope.REPOSITORY:
                raise CorrelationError("unsupported sanitized artifact role")
            relative_path = local.relative_path
            scope = ArtifactScope.REPOSITORY
        artifact_rows.append(InputArtifact(
            role=sanitized.role,
            scope=scope,
            relative_path=relative_path,
            media_type=sanitized.media_type,
            size_bytes=sanitized.size_bytes,
            sha256=sanitized.sha256,
            revision=sanitized.sha256,
        ).model_dump(mode="json"))
    bindings = _build_media_bindings(request, bundle)
    media_rows = [OrderedMedia(
        position=binding.position,
        relative_path="photos/" + binding.canonical_filename,
        media_type="image/jpeg",
        size_bytes=sanitized.size_bytes,
        sha256=sanitized.sha256,
        revision=sanitized.sha256,
    ).model_dump(mode="json") for binding, sanitized in zip(
        bindings, bundle.ordered_media, strict=True
    )]
    manifest = {"artifacts": artifact_rows, "ordered_media": media_rows}
    with_prompt = dict(manifest)
    with_prompt["prompt_hash"] = request.prompt_hash
    return sha256_bytes(execution_canonical_json_bytes(with_prompt))


class ServerAClient:
    """The only component allowed to correlate a remote job to a local case."""

    def __init__(
        self,
        *,
        signing_key_id: str,
        signing_secret: bytes,
        b_verification_keys: Mapping[str, bytes],
        image_limits: ImageSafetyLimits = DEFAULT_IMAGE_LIMITS,
        route_store=None,
        authorized_route=None,
        authorized_routes=None,
    ):
        self.signing_key_id = signing_key_id
        self.signing_secret = signing_secret
        self.b_verification_keys = dict(b_verification_keys)
        self.image_limits = image_limits
        self.route_store = route_store
        self.authorized_route = authorized_route
        self.authorized_routes = authorized_routes

    def _bundle_for_request(
        self,
        request: LLMRequest,
        case_dir: Path | str,
    ) -> tuple[Path, OutboundBundleV1]:
        case_dir = Path(case_dir).resolve()
        if request.case_id != case_dir.name:
            raise CorrelationError("local request case identity does not match its directory")
        assert_request_fresh(request, case_dir)
        # AUDIT.md, К3, задача Б: кадры допускаются к пакету только по учёту
        # приёма, листок (слот paper) – ни в каком виде. Отказ – весь пакет.
        try:
            assert_outbound_media_admissible(case_dir)
        except OutboundMediaRejected:
            PrivacyEvidenceStore(case_dir).persist_many([PrivacyRedactionEvidence(
                case_id=request.case_id,
                source_revision=request.case_revision,
                stage=request.stage.value,
                role="outbound_media",
                created_at=request.created_at,
                raw_text_sha256=request.input_manifest_hash,
                sanitized_text="",
                sanitized_text_sha256=sha256_bytes(b""),
                findings_before=(INTAKE_MANIFEST_REASON,),
                findings_after=(INTAKE_MANIFEST_REASON,),
                redacted_spans=(),
                disposition=PRIVACY_REVIEW_REQUIRED,
                reason_codes=(INTAKE_MANIFEST_REASON,),
            )])
            raise
        inputs = hydrate_request(request, case_dir)
        redaction_records: list[PrivacyRedactionEvidence] = []
        try:
            artifacts, media = sanitize_provider_inputs(
                request,
                inputs,
                image_limits=self.image_limits,
                redaction_records=redaction_records,
            )
        except PrivacyError:
            if not any(
                row.disposition == PRIVACY_REVIEW_REQUIRED
                for row in redaction_records
            ):
                redaction_records.append(PrivacyRedactionEvidence(
                    case_id=request.case_id,
                    source_revision=request.case_revision,
                    stage=request.stage.value,
                    role="privacy_pipeline",
                    created_at=request.created_at,
                    raw_text_sha256=request.input_manifest_hash,
                    sanitized_text="",
                    sanitized_text_sha256=sha256_bytes(b""),
                    findings_before=("sanitizer_rejected",),
                    findings_after=("sanitizer_rejected",),
                    redacted_spans=(),
                    disposition=PRIVACY_REVIEW_REQUIRED,
                    reason_codes=("sanitizer_rejected",),
                ))
            PrivacyEvidenceStore(case_dir).persist_many(redaction_records)
            raise
        PrivacyEvidenceStore(case_dir).persist_many(redaction_records)
        bundle = build_outbound_bundle(
            stage=request.stage,
            source_revision_hash=request.case_revision,
            artifacts=artifacts,
            media=media,
            created_at=request.created_at,
        )
        return case_dir, bundle

    @staticmethod
    def _materialize_bundle(
        request: LLMRequest,
        case_dir: Path,
        bundle: OutboundBundleV1,
    ) -> OutboundBundleV1:
        persisted = OutboundBundleStore(case_dir).materialize(bundle)
        media_retention.record_outbound_derivatives(case_dir, request, persisted)
        return persisted

    def prepare_privacy_preview(
        self,
        request: LLMRequest,
        case_dir: Path | str,
    ) -> dict:
        """Materialize and return the minimal operator review payload."""
        resolved, bundle = self._bundle_for_request(request, case_dir)
        persisted = self._materialize_bundle(request, resolved, bundle)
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
        persisted = self._materialize_bundle(request, resolved, bundle)
        return store.approve(
            persisted,
            actor=actor,
            review_type="human-reviewed",
            note=note,
            now=now,
        )

    def approve_client_automated_clearance(self, request, case_dir):
        import autonomous
        if not autonomous.client(case_dir):
            raise PrivacyError('automatic client admission required')
        # _bundle_for_request enforces provenance, text AUTO_CLEAR and metadata removal.
        resolved, bundle = self._bundle_for_request(request, case_dir)
        from .privacy_evidence import PrivacyEvidenceStore, PRIVACY_REVIEW_REQUIRED
        if any(row.get('disposition') == PRIVACY_REVIEW_REQUIRED for row in PrivacyEvidenceStore(resolved).list()):
            raise PrivacyError('unresolved privacy evidence')
        import client_access
        if client_access.premium_enabled():
            from .pixel_privacy import require_bundle
            require_bundle(resolved,bundle)
        return OutboundBundleStore(resolved).approve(bundle, actor='client-auto-privacy-v1',
            review_type='client-policy-automated', note='existing redaction/media provenance policy; V6.5 admitted client')

    def approve_owner_test_automated_clearance(
        self,
        request: LLMRequest,
        case_dir: Path | str,
        *,
        actor: str,
        now: datetime | None = None,
    ) -> PrivacyClearanceRecordV1:
        """Scoped clearance after deterministic AUTO_CLEAR for an owner TEST."""
        import client_access
        if client_access.is_client_case(case_dir):
            raise PrivacyError('client media requires human-reviewed clearance')
        if not self.signing_key_id.startswith("a-owner-test-"):
            raise PrivacyError(
                "owner-test automated clearance requires isolated owner-test signing"
            )
        resolved, bundle = self._bundle_for_request(request, case_dir)
        store = OutboundBundleStore(resolved)
        persisted = self._materialize_bundle(request, resolved, bundle)
        return store.approve(
            persisted,
            actor=actor,
            review_type="owner-test-automated",
            note="deterministic AUTO_CLEAR; scoped owner-only TEST",
            now=now,
        )

    def create_job(
        self,
        request: LLMRequest,
        case_dir: Path | str,
        *,
        media_privacy_approved: bool = False,
        privacy_clearance_id: str | None = None,
        now: datetime | None = None,
        ttl_seconds: int = 600,
        budget_case_id: str | None = None,
        pilot_case_id: str | None = None,
        recovery_identity_sha256: str | None = None,
    ) -> RemoteLLMJobV1:
        from .first_case_budget import required_case
        import client_access
        client_case = client_access.is_client_case(case_dir)
        if client_case:
            if not client_access.enabled() or pilot_case_id != request.case_id:
                raise CorrelationError('client access requires enabled pilot admission')
            client_access.begin_execution(case_dir)
        if pilot_case_id is not None:
            if budget_case_id is not None or pilot_case_id != request.case_id:
                raise CorrelationError('pilot identity differs from local case')
            case_path = Path(case_dir)
            if case_path.name != pilot_case_id or case_path.is_symlink():
                raise CorrelationError('pilot case directory identity mismatch')
            from intake import read_max_user_id
            intake_path = case_path / 'intake.md'
            assembly_path = case_path / 'assembly.json'
            if (intake_path.is_symlink() or assembly_path.is_symlink()
                    or not intake_path.is_file() or not assembly_path.is_file()):
                raise CorrelationError('pilot MAX intake is incomplete')
            assembly = json.loads(assembly_path.read_text(encoding='utf-8'))
            sender = read_max_user_id(intake_path)
            configured_senders = os.environ.get('AGROPIPE_PILOT_SENDER_IDS', '')
            allowed = configured_senders.split(',')
            if (sender is None or (not client_case and (not allowed or any(not x.isdecimal() for x in allowed)
                    or str(sender) not in allowed)) or not isinstance(assembly, dict)
                    or assembly.get('status') != 'committed'
                    or assembly.get('case_id') != pilot_case_id
                    or str(assembly.get('user_id')) != str(sender)):
                raise CorrelationError('pilot sender or committed assembly mismatch')
            pilot_sender_commitment = 'sha256:' + hmac.new(
                self.signing_secret, ('agro.pilot.sender/v1:' + str(sender)).encode(),
                hashlib.sha256,
            ).hexdigest()
        budget_case_id = required_case(request.case_id, budget_case_id)
        if pilot_case_id is not None and budget_case_id is not None:
            raise CorrelationError('historical budget cannot be used for pilot case')
        if budget_case_id is not None:
            from first_case_binding import require_bound_case
            require_bound_case(Path(case_dir), budget_case_id)
        from .reasoning_supersession import require_unfenced
        require_unfenced(case_dir)
        case_dir, bundle = self._bundle_for_request(request, case_dir)
        artifacts = bundle.input_artifacts
        media = bundle.ordered_media
        if media_privacy_approved:
            raise PrivacyError(
                "legacy boolean privacy approval is not accepted; exact clearance required"
            )
        if media and privacy_clearance_id is None:
            raise PrivacyError("media requires a pre-existing exact privacy clearance")
        bundle_store = OutboundBundleStore(case_dir)
        bundle = self._materialize_bundle(request, case_dir, bundle)
        media_bindings = _build_media_bindings(request, bundle)
        media_binding_sha256 = _media_binding_hash(media_bindings)
        expected_b_input_manifest_hash = _expected_b_input_manifest_hash(
            request, bundle
        )
        if privacy_clearance_id is not None:
            clearance = bundle_store.load_clearance(bundle.manifest.bundle_sha256)
            if clearance.clearance_id != privacy_clearance_id:
                raise PrivacyError("privacy clearance does not identify the current bundle")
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
        logical_material = self._logical_material(
            request, bundle, case_operation_identity,
            recovery_identity_sha256=recovery_identity_sha256,
        )
        logical_digest = sha256_bytes(canonical_json_bytes(logical_material)).split(":", 1)[1]
        idempotency_key = "idem_" + logical_digest
        job_id = "job_" + logical_digest[:32]
        correlation_digest = sha256_bytes(
            canonical_json_bytes({"purpose": "correlation", "logical": idempotency_key})
        ).split(":", 1)[1]
        correlation_id = "corr_" + correlation_digest[:32]
        if budget_case_id is not None:
            from .first_case_budget import case_correlation, BudgetStop
            if request.case_id != case_dir.name:
                raise BudgetStop('local request differs from MAX intake case directory')
            correlation_id = case_correlation(budget_case_id)
        if pilot_case_id is not None:
            from .first_case_budget import case_correlation
            correlation_id = case_correlation(pilot_case_id)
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
        # Existing logical identity is independent of the default route. A switch
        # cannot manufacture another inference for the same case/revision.
        if store.job_dir(job_id).is_dir():
            existing = store.load_remote_job(job_id)
            if pilot_case_id is not None and (
                    getattr(existing, 'pilot_case_id', None) != pilot_case_id
                    or getattr(existing, 'pilot_sender_commitment', None) != pilot_sender_commitment):
                raise CorrelationError('existing job has no matching pilot identity')
            if getattr(existing, 'route', None) is None and self.route_store is not None:
                # Historical state stays explicitly legacy; no guessed binding.
                if budget_case_id is not None:
                    raise CorrelationError('legacy job cannot acquire a first-case budget binding')
                self._verify_durable_media_binding(store, store.load_mapping(job_id))
                if existing.idempotency_key != idempotency_key:
                    raise CorrelationError('legacy logical job identity conflict')
                return existing
        if self.route_store is not None:
            if pilot_case_id is not None:
                selected_route = self.route_store.route(
                    self.authorized_route.route_id if self.authorized_route else None
                )
                if selected_route.compatibility.job_protocol != '1.3':
                    raise CorrelationError('pilot route does not support signed case identity')
            binding = self.route_store.bind(job_id, request.stage, authorized_route=self.authorized_route, allowed_routes=self.authorized_routes)
            payload.update(schema='agro.remote_llm.job/v1.2', protocol_version='1.2',
                           route=binding.model_dump(mode='json'))
            if pilot_case_id is not None:
                if binding.compatibility.job_protocol != '1.3':
                    raise CorrelationError('pilot route does not support signed case identity')
                payload.update(schema='agro.remote_llm.job/v1.3', protocol_version='1.3',
                               pilot_case_id=pilot_case_id,
                               pilot_sender_commitment=pilot_sender_commitment)
        elif pilot_case_id is not None:
            raise CorrelationError('pilot requires a signed execution route')
        payload["payload_sha256"] = calculate_job_payload_hash(payload)
        payload["idempotency_key"] = idempotency_key
        payload["request_checksum"] = "sha256:" + "0" * 64
        normalized = parse_remote_job(payload).model_dump(mode="json", by_alias=True)
        normalized["request_checksum"] = calculate_job_checksum(normalized)
        job = parse_remote_job(normalized)
        mapping = AJobMappingV1(
            job_id=job.job_id,
            correlation_id=job.correlation_id,
            local_case_id=request.case_id,
            local_case_revision=request.case_revision,
            local_request_id=request.request_id,
            local_input_manifest_hash=request.input_manifest_hash,
            expected_b_input_manifest_hash=expected_b_input_manifest_hash,
            media_bindings=media_bindings,
            media_binding_sha256=media_binding_sha256,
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
        if budget_case_id is not None and persisted.correlation_id != correlation_id:
            raise CorrelationError('existing job is not bound to this case budget')
        return persisted

    @staticmethod
    def _logical_material(request, bundle, case_operation_identity,
                          *, recovery_identity_sha256=None):
        artifacts, media = bundle.input_artifacts, bundle.ordered_media
        material = {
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
        if recovery_identity_sha256 is not None:
            if (not isinstance(recovery_identity_sha256, str)
                    or not re.fullmatch(r"sha256:[0-9a-f]{64}", recovery_identity_sha256)):
                raise ProtocolError("invalid signed recovery identity")
            material["one_time_recovery_identity_sha256"] = recovery_identity_sha256
        return material
    def preview_job_id(self, request: LLMRequest, case_dir: Path | str,
                       bundle_sha256: str, *, recovery_identity_sha256=None) -> str:
        """Derive the SDK-bound job ID without creating a job or route binding."""
        case_dir = Path(case_dir).resolve()
        if request.case_id != case_dir.name:
            raise CorrelationError('request differs from case directory')
        _, candidate = self._bundle_for_request(request, case_dir)
        try:
            bundle, _ = OutboundBundleStore(case_dir).resolve_existing(candidate)
        except (IntegrityError, PrivacyError) as exc:
            raise CorrelationError('prepared privacy bundle differs from current request') from exc
        if bundle.manifest.bundle_sha256 != bundle_sha256:
            raise CorrelationError('prepared privacy bundle differs from current request')
        identity_store = AJobStore(case_dir)
        identity_path = identity_store.root / 'case_operation_identity.json'
        if identity_path.is_symlink() or not identity_path.is_file():
            raise CorrelationError('existing case operation identity is required for preview')
        case_identity = identity_store.case_operation_identity()
        digest = sha256_bytes(canonical_json_bytes(
            self._logical_material(request, bundle, case_identity,
                                   recovery_identity_sha256=recovery_identity_sha256))).split(':', 1)[1]
        return 'job_' + digest[:32]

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

    @staticmethod
    def _verify_durable_media_binding(
        store: AJobStore,
        mapping: AJobMappingV1,
    ) -> tuple[LLMRequest, RemoteLLMJobV1]:
        request = store.load_request(mapping.job_id)
        job = store.load_remote_job(mapping.job_id)
        if mapping.expected_b_input_manifest_hash is None:
            raise CorrelationError("A mapping lacks the B input manifest binding")
        bundle = OutboundBundleStore(store.case_dir).load(
            mapping.outbound_bundle_sha256
        )
        calculated_bindings = _build_media_bindings(request, bundle)
        if calculated_bindings != mapping.media_bindings:
            raise CorrelationError("A media binding differs from its immutable bundle")
        if _media_binding_hash(mapping.media_bindings) != mapping.media_binding_sha256:
            raise CorrelationError("A media binding hash is inconsistent")
        if (
            _expected_b_input_manifest_hash(request, bundle)
            != mapping.expected_b_input_manifest_hash
        ):
            raise CorrelationError("A mapping has an inconsistent B input manifest hash")
        if (
            mapping.job_id != job.job_id
            or mapping.correlation_id != job.correlation_id
            or mapping.remote_request_checksum != job.request_checksum
            or mapping.stage != job.stage
            or mapping.expected_output_schema != job.expected_output_schema
            or mapping.outbound_bundle_sha256 != job.outbound_bundle.bundle_sha256
            or mapping.privacy_clearance_id != job.privacy_clearance.clearance_id
            or mapping.idempotency_key != job.idempotency_key
        ):
            raise CorrelationError("A mapping differs from its durable remote job")
        if len(mapping.media_bindings) != len(request.ordered_media):
            raise CorrelationError("A media binding count is inconsistent")
        if len(mapping.media_bindings) != len(job.ordered_media):
            raise CorrelationError("A media binding does not match the remote job")
        for binding, local, remote in zip(
            mapping.media_bindings,
            request.ordered_media,
            job.ordered_media,
            strict=True,
        ):
            if (
                binding.position != local.position
                or binding.position != remote.position
                or binding.local_relative_path != local.relative_path
                or binding.local_sha256 != local.sha256
                or binding.sanitized_sha256 != remote.sha256
                or binding.canonical_filename
                != canonical_media_filename(remote.slot, remote.position)
            ):
                raise CorrelationError("A media binding differs from durable media evidence")
        return request, job

    @classmethod
    def _verify_result_request_binding(
        cls,
        store: AJobStore,
        mapping: AJobMappingV1,
        result: RemoteLLMResultV1,
    ) -> tuple[LLMRequest, RemoteLLMJobV1]:
        request, job = cls._verify_durable_media_binding(store, mapping)
        if getattr(result, 'route', None) != getattr(job, 'route', None):
            raise CorrelationError('signed result route differs from authorized job')
        provenance = result.provenance
        if result.output_schema_id != job.expected_output_schema:
            raise CorrelationError("result declares an unexpected output schema")
        if (
            result.job_id != job.job_id
            or result.correlation_id != job.correlation_id
            or result.request_checksum != job.request_checksum
            or provenance.prompt_id != job.prompt_id
            or provenance.prompt_version != job.prompt_version
            or provenance.prompt_hash != job.prompt_hash
            or provenance.b_input_manifest_hash
            != mapping.expected_b_input_manifest_hash
            or provenance.attempt_number != job.attempt_number
        ):
            raise CorrelationError(
                "signed result provenance does not match the durable A request"
            )
        return request, job

    @staticmethod
    def _authoritative_output(
        mapping: AJobMappingV1,
        canonical: dict,
    ) -> dict:
        translated = copy.deepcopy(canonical)
        if mapping.stage != StageName.EXTRACTION:
            if mapping.media_bindings:
                raise CorrelationError("reasoning mapping unexpectedly contains media")
            return translated
        names = {
            item.canonical_filename: Path(item.local_relative_path).name
            for item in mapping.media_bindings
        }
        frames = translated.get("frames")
        if not isinstance(frames, list):
            raise ProtocolError("extraction result has no frame list")
        for frame in frames:
            if not isinstance(frame, dict) or not isinstance(frame.get("file"), str):
                raise ProtocolError("extraction result contains a malformed frame")
            canonical_name = frame["file"]
            local_name = names.get(canonical_name)
            if local_name is None:
                raise CorrelationError(
                    "result references media outside the immutable A mapping"
                )
            frame["file"] = local_name
        return translated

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
        request, _ = self._verify_result_request_binding(store, mapping, accepted)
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
        authoritative_candidate = self._authoritative_output(
            mapping, validated_candidate
        )
        authoritative_candidate = validate_structure(
            mapping.stage,
            authoritative_candidate,
            f"authoritative result {accepted.job_id}",
        )
        authoritative_sha256 = sha256_bytes(
            canonical_json_bytes(authoritative_candidate)
        )
        output_binding = AAuthoritativeOutputBindingV1(
            job_id=accepted.job_id,
            result_checksum=accepted.result_checksum,
            canonical_output_sha256=accepted.output_sha256,
            authoritative_output_sha256=authoritative_sha256,
            media_binding_sha256=mapping.media_binding_sha256,
        )
        store.save_authoritative_output_binding(output_binding)
        exact_inputs = hydrate_request(request, case_dir)
        # Durable acceptance and hashes were verified above. Replaying an old
        # accepted artifact must not apply a newly tightened ingress policy.
        # First-time acceptance below always requires the complete manifest.
        if validate_semantics(
            mapping.stage, authoritative_candidate, exact_inputs,
            require_complete_media_manifest=False,
        ):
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
                if actual != authoritative_sha256:
                    raise ValueError("target canonical hash differs from authoritative output")
                if validate_semantics(
                    mapping.stage, validated_target, exact_inputs,
                    require_complete_media_manifest=False,
                ):
                    raise ValueError("target semantic validation failed")
            except Exception as exc:
                store.save_publication_conflict(
                    mapping.job_id,
                    target,
                    expected_output_sha256=authoritative_sha256,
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
                authoritative_candidate,
            )
        except ProtocolError:
            if not target.is_file():
                raise
        verify_existing()
        return target

    def run_remote(self, job, case_dir, transport, *, now=None, receipt_clock=None):
        root = Path(case_dir) / 'r08_reasoning_only'
        if root.exists() or root.is_symlink():
            if root.is_symlink():raise ProtocolError('symlink RONLY state')
            from state_atomicity import bounded_file_lock
            from .reasoning_supersession import require_unfenced
            with bounded_file_lock(root / '.lock', timeout_seconds=10):
                if job.stage != StageName.REASONING:
                    raise ProtocolError('RONLY cannot transport Extraction')
                from .reasoning_supersession import a_root
                if a_root(case_dir).exists() or a_root(case_dir).is_symlink():
                    from .reasoning_successor import admit_transport
                    admit_transport(self, case_dir, job, now=now or datetime.now(timezone.utc))
                else:
                    require_unfenced(case_dir)
                return self._run_remote_unlocked(job, case_dir, transport, now=now,
                                                 receipt_clock=receipt_clock)
        return self._run_remote_unlocked(job, case_dir, transport, now=now,
                                         receipt_clock=receipt_clock)

    def _run_remote_unlocked(
        self,
        job: RemoteLLMJobV1,
        case_dir: Path | str,
        transport: ByteTransport,
        *,
        now: datetime | None = None,
        receipt_clock: Callable[[], datetime] | None = None,
    ) -> Path | None:
        """Use ``now`` for dispatch; sample receipt time after transport returns.

        Tests may inject a receipt clock independently of the dispatch clock.
        A fixed dispatch timestamp must never validate a later result envelope.
        """
        store = AJobStore(case_dir)
        mapping = store.load_mapping(job.job_id)
        request, persisted_job = self._verify_durable_media_binding(store, mapping)
        if persisted_job != job:
            raise CorrelationError("remote job differs from its durable A snapshot")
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
        import client_access
        if client_access.is_client_case(case_dir) and not client_access.admitted(case_dir):
            raise PrivacyError('client access revoked before dispatch')
        serialized = self.serialize_job(job, now=now)
        store.append_event(job.job_id, RemoteJobStatus.SENT, now=now)
        try:
            response = transport.send(serialized)
        except Exception:
            store.append_event(job.job_id, RemoteJobStatus.UNKNOWN_AMBIGUOUS, now=now)
            raise
        received_at = receipt_clock() if receipt_clock is not None else datetime.now(timezone.utc)
        if received_at.tzinfo is None or received_at.utcoffset() is None:
            raise ValueError("timezone-aware receipt time required")
        store.append_event(job.job_id, RemoteJobStatus.ACCEPTED_BY_B, now=received_at)
        store.append_event(job.job_id, RemoteJobStatus.RUNNING, now=received_at)
        return self.accept_result(response, case_dir, now=received_at)

    def reconcile_remote(self, job, case_dir, transport, *, now=None):
        root = Path(case_dir) / 'r08_reasoning_only'
        if root.exists() or root.is_symlink():
            if root.is_symlink():raise ProtocolError('symlink RONLY state')
            from state_atomicity import bounded_file_lock
            from .reasoning_supersession import require_unfenced
            with bounded_file_lock(root / '.lock', timeout_seconds=10):
                require_unfenced(case_dir)
                return self._reconcile_remote_unlocked(job, case_dir, transport, now=now)
        return self._reconcile_remote_unlocked(job, case_dir, transport, now=now)

    def _reconcile_remote_unlocked(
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

    def cancel_remote(self, job, case_dir, transport, *, now=None):
        root = Path(case_dir) / 'r08_reasoning_only'
        if root.exists() or root.is_symlink():
            if root.is_symlink():raise ProtocolError('symlink RONLY state')
            from state_atomicity import bounded_file_lock
            from .reasoning_supersession import require_unfenced
            with bounded_file_lock(root / '.lock', timeout_seconds=10):
                require_unfenced(case_dir)
                return self._cancel_remote_unlocked(job, case_dir, transport, now=now)
        return self._cancel_remote_unlocked(job, case_dir, transport, now=now)

    def _cancel_remote_unlocked(
        self,
        job: RemoteLLMJobV1,
        case_dir: Path | str,
        transport: ReconciliationTransport,
        *,
        now: datetime | None = None,
    ) -> str:
        # B is authoritative about whether execution has already crossed the
        # cancellation boundary. Never commit CANCELLED on A first: a
        # recovered RUNNING/AMBIGUOUS/SUCCEEDED B job cannot be made cancelled
        # by an A-side marker.
        remote_state = transport.cancel(self.serialize_job(job, now=now))
        if remote_state != RemoteJobStatus.CANCELLED.value:
            raise ProtocolError(
                f"Server B did not confirm cancellation; durable state is {remote_state}"
            )
        self.cancel_job(case_dir, job.job_id, now=now)
        return remote_state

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
            result = parse_remote_result(payload)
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
        request, _ = self._verify_result_request_binding(store, mapping, result)
        accepted = store.accepted_result(result.job_id)
        if replay_disposition == ReplayDisposition.PENDING_EXACT and accepted is None:
            raise ReplayAmbiguous(
                "signed result nonce was seen without proven durable acceptance"
            )
        if accepted is not None:
            if accepted.result_checksum != result.result_checksum:
                raise CorrelationError("a different result arrived after acceptance")
            target = self._recover_accepted_output(store, mapping, accepted, case_dir)
            current_status = store.status(result.job_id)
            recovered_status = (
                RemoteJobStatus.SUCCEEDED
                if accepted.status == RemoteJobStatus.SUCCEEDED
                else RemoteJobStatus.UNKNOWN_AMBIGUOUS
                if accepted.status == RemoteJobStatus.UNKNOWN_AMBIGUOUS
                else RemoteJobStatus.CANCELLED
                if accepted.attempt_status == ExecutionStatus.CANCELLED
                else RemoteJobStatus.FAILED
            )
            if current_status == recovered_status or current_status not in {
                RemoteJobStatus.SUCCEEDED,
                RemoteJobStatus.FAILED,
                RemoteJobStatus.CANCELLED,
                RemoteJobStatus.UNKNOWN_AMBIGUOUS,
            }:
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
                RemoteJobStatus.UNKNOWN_AMBIGUOUS
                if result.status == RemoteJobStatus.UNKNOWN_AMBIGUOUS
                else RemoteJobStatus.CANCELLED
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
        authoritative = self._authoritative_output(mapping, validated)
        authoritative = validate_structure(
            mapping.stage, authoritative, f"authoritative result {result.job_id}"
        )
        exact_inputs = hydrate_request(request, case_dir)
        semantic_problems = validate_semantics(mapping.stage, authoritative, exact_inputs)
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
