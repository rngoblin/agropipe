"""Temporary Server B execution plane using the existing P0.4 executor."""
from __future__ import annotations

import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from pydantic import ValidationError
from safe_errors import safe_error_category, sanitize_log_record

from llm_execution import LLMExecutor, MockLLMProvider
from llm_execution.contracts import (
    ExecutionDisposition,
    ExecutionStatus,
    LLMResult,
    RetryPolicy,
    StageName,
)
from llm_execution.prompts import load_prompt
from llm_execution.providers import LLMProvider
from llm_execution.stages import STAGES, build_request, hydrate_request

from .contracts import (
    parse_remote_job, parse_remote_result,
    MediaSlot,
    RemoteJobStatus,
    RemoteLLMJobV1,
    RemoteLLMResultV1,
    RemoteResultProvenanceV1,
    SignedEnvelopeV1,
)
from .durable_store import (
    BJobState,
    BJobStateStore,
    MemoryBJobStore,
    SQLiteBJobStore,
    TERMINAL_RESULT_STATES,
)
from .errors import (
    BoundaryError,
    IdempotencyConflict,
    IntegrityError,
    PrivacyError,
    ProtocolError,
    ReplayAmbiguous,
    RemoteJobPending,
    UnknownRemoteJob,
)
from .replay import (
    MemoryReplayStore,
    ReplayDisposition,
    ReplayStore,
    SQLiteReplayStore,
)
from .limits import BoundaryLimits
from .privacy import (
    ResultPrivacyError,
    assert_result_privacy,
    canonical_media_filename,
    privacy_error_code,
    verify_remote_job_privacy,
)
from .security import (
    VerifiedEnvelope,
    calculate_result_checksum,
    canonical_json_bytes,
    sha256_bytes,
    sign_payload,
    verify_envelope,
    verify_job_integrity,
    verify_result_integrity,
)


class ServerBService:
    """Authenticated serialized job handler with temporary content retention."""

    def __init__(
        self,
        *,
        a_verification_keys: Mapping[str, bytes],
        signing_key_id: str,
        signing_secret: bytes,
        temporary_root: Path | str,
        provider: LLMProvider | None = None,
        state_store: BJobStateStore | None = None,
        limits: BoundaryLimits | None = None,
        retry_policy: RetryPolicy | None = None,
        replay_store: ReplayStore | None = None,
        log_sink: Callable[[dict[str, Any]], None] | None = None,
        execution_profile_id: str | None = None,
        routes=None,
        release=None,
        case_budget=None,
        pilot_budget=None,
        terminal_retention_days: int = 30,
        tombstone_retention_days: int = 90,
    ):
        self.a_verification_keys = dict(a_verification_keys)
        self.signing_key_id = signing_key_id
        self.signing_secret = signing_secret
        self.temporary_root = Path(temporary_root).resolve()
        self.temporary_root.mkdir(parents=True, exist_ok=True)
        self.provider = provider or MockLLMProvider()
        self.execution_profile_id = execution_profile_id
        self.routes = dict(routes or {})
        self.release = release
        self.case_budget = case_budget
        self.pilot_budget = pilot_budget
        self.state_store = state_store or MemoryBJobStore()
        self.state_store.initialize()
        if replay_store is None:
            replay_store = (
                SQLiteReplayStore(self.state_store.path)
                if isinstance(self.state_store, SQLiteBJobStore)
                else MemoryReplayStore()
            )
        self.replay_store = replay_store
        self.replay_store.initialize()
        self.limits = limits or BoundaryLimits()
        self.retry_policy = retry_policy or RetryPolicy()
        self.log_sink = log_sink
        self.logs: list[dict[str, Any]] = []
        self.terminal_retention_days = max(1, int(terminal_retention_days))
        self.tombstone_retention_days = max(
            self.terminal_retention_days,
            int(tombstone_retention_days),
        )

    def maintenance(self, *, now: datetime | None = None) -> dict[str, int]:
        """Deterministic startup/request hook for expiry and bounded retention."""
        current = now or datetime.now(timezone.utc)
        expired = self.state_store.expire_due_jobs(current)
        cleanup = self.state_store.cleanup_terminal(
            current,
            terminal_retention_days=self.terminal_retention_days,
            tombstone_retention_days=self.tombstone_retention_days,
        )
        from .protected_reasoning import ProtectedReasoning
        protected_root = (self.state_store.path.parent / 'protected-reasoning'
                          if isinstance(self.state_store, SQLiteBJobStore) else self.temporary_root / 'protected-reasoning')
        ProtectedReasoning(protected_root).purge(current.timestamp())
        replay_removed = self.replay_store.cleanup(current, skew_seconds=60)
        return {
            "expired": expired,
            "jobs_removed": cleanup["jobs_removed"],
            "tombstones_removed": cleanup["tombstones_removed"],
            "replay_removed": replay_removed,
        }

    def _log(
        self,
        job: RemoteLLMJobV1,
        status: RemoteJobStatus,
        *,
        latency_ms: float | None = None,
        failure_category: str | None = None,
        payload_bytes: int | None = None,
        attempt_reference: str | None = None,
    ) -> None:
        row = {
            "job_id": job.job_id,
            "stage": job.stage.value,
            "status": status.value,
            "expected_output_schema": job.expected_output_schema,
            "prompt_hash": job.prompt_hash,
            "request_checksum": job.request_checksum,
            "attempt_number": job.attempt_number,
        }
        if latency_ms is not None:
            row["latency_ms"] = round(latency_ms, 3)
        if failure_category is not None:
            row["failure_category"] = safe_error_category(failure_category)
        if payload_bytes is not None:
            row["payload_bytes"] = payload_bytes
        if attempt_reference is not None:
            row["attempt_reference"] = attempt_reference
        row = sanitize_log_record(row)
        self.logs.append(row)
        if self.log_sink is not None:
            self.log_sink(dict(row))

    def handle(
        self,
        serialized: bytes,
        *,
        now: datetime | None = None,
        execution_owner: str | None = None,
    ) -> bytes:
        from .reasoning_successor import require_b_context
        require_b_context()
        current = now or datetime.now(timezone.utc)
        self.maintenance(now=current)
        self.limits.validate_request_bytes(serialized)
        job, artifact_bytes, media_bytes, envelope = self._open_job(
            serialized, now=now, content=True
        )
        require_b_context(job)
        from .first_case_budget import PROTECTED_CASE_ID, BudgetStop, case_correlation
        from .contracts import PilotRoutedJobV1
        historical = job.correlation_id == case_correlation(PROTECTED_CASE_ID)
        pilot = isinstance(job, PilotRoutedJobV1)
        if historical:
            if self.case_budget is None:
                raise BudgetStop('protected case requires a persistent budget ledger')
            if (pilot or job.correlation_id != self.case_budget.correlation
                    or job.attempt_number != 1):
                raise BudgetStop('historical case budget identity or attempt mismatch')
        elif pilot:
            if self.pilot_budget is None or job.attempt_number != 1:
                raise BudgetStop('pilot requires its independent budget ledger')
        elif self.case_budget is not None or (
                getattr(job, 'route', None) is not None
                and getattr(self.routes.get(job.route.route_id), 'provider', None) is not None
                and self.routes[job.route.route_id].provider.provider_name == 'anthropic') or (
                self.pilot_budget is not None and getattr(job,'route',None) is not None):
            raise BudgetStop('routed case has no authorized budget identity')
        from .test_authorization_budget import is_test
        if pilot:
            self.pilot_budget.bind_test_authorization(job,already_registered=self.state_store.get(job.job_id) is not None)
        replay_disposition = self._begin_replay(envelope, current)
        if replay_disposition != ReplayDisposition.NEW:
            existing = self.state_store.get(job.job_id)
            if existing is not None and (
                existing.idempotency_key != job.idempotency_key
                or existing.request_checksum != job.request_checksum
            ):
                raise ReplayAmbiguous(
                    "signed job nonce was seen without proven durable acceptance"
                )
            if existing is None and replay_disposition == ReplayDisposition.ACCEPTED_EXACT:
                raise ReplayAmbiguous(
                    "accepted nonce has no corresponding durable job"
                )
        try:
            record, created = self.state_store.register(job, current)
        except IdempotencyConflict:
            self._log(
                job,
                RemoteJobStatus.REJECTED,
                failure_category="idempotency_conflict",
                payload_bytes=len(serialized),
            )
            raise
        self._mark_replay_accepted(envelope, current)
        if record.state in TERMINAL_RESULT_STATES and record.signed_result is not None:
            self._log(
                job,
                self._remote_status(record.state),
                failure_category="duplicate_delivery",
                payload_bytes=len(serialized),
                attempt_reference=record.attempt_reference,
            )
            return self._cached_transport_result(record, current, refresh=False)
        if record.state in {BJobState.SUCCEEDED, BJobState.FAILED}:
            raise ProtocolError("completed durable job has no signed result")
        if current > job.expires_at:
            record = self.state_store.expire_pending(job.job_id, job.request_checksum, current)
            self._log(job, RemoteJobStatus.EXPIRED, failure_category="job_expired")
            raise RemoteJobPending(record.state.value)
        if record.state != BJobState.ACCEPTED:
            raise RemoteJobPending(record.state.value)
        if created:
            self._log(
                job,
                RemoteJobStatus.ACCEPTED_BY_B,
                payload_bytes=len(serialized),
            )
        route = getattr(job, 'route', None)
        selected = None
        if route is not None:
            selected = self.routes.get(route.route_id)
            if selected is None or selected.route.binding(job.stage) != route:
                raise IntegrityError('route profile not authorized on B')
            selected.verify(release=self.release, database_schema=SQLiteBJobStore.SCHEMA_VERSION)
        elif self.routes:
            raise ProtocolError('legacy job cannot dispatch on routed runtime')
        self._checkpoint("after_accepted", job)
        attempt_reference = "batt_" + uuid.uuid4().hex
        owner = execution_owner or "worker_" + uuid.uuid4().hex
        record, claimed = self.state_store.claim(
            job.job_id,
            job.request_checksum,
            attempt_reference,
            owner,
            current,
        )
        if not claimed:
            if record.state in TERMINAL_RESULT_STATES and record.signed_result is not None:
                return self._cached_transport_result(record, current, refresh=False)
            raise RemoteJobPending(record.state.value)
        self._log(
            job,
            RemoteJobStatus.RUNNING,
            attempt_reference=attempt_reference,
        )
        self._checkpoint("after_running", job)
        started_at = datetime.now(timezone.utc)
        timer = time.monotonic()
        with tempfile.TemporaryDirectory(
            prefix=f"remote_{job.job_id}_",
            dir=self.temporary_root,
        ) as temporary:
            case_dir = Path(temporary)
            self._materialize(job, artifact_bytes, media_bytes, case_dir)
            request = build_request(
                job.stage,
                case_dir,
                request_id="req_" + job.job_id.removeprefix("job_"),
                created_at=job.created_at,
                attempt_number=job.attempt_number,
                generation=job.generation,
            ).model_copy(update={"idempotency_key": job.idempotency_key})
            self._verify_materialized_request(job, request)
            plan = selected.prepare(job, request, hydrate_request(request, case_dir)) if selected else None
            pilot_binding = None
            if historical and self.case_budget is not None:
                if plan is None:
                    raise ProtocolError('first-case budget requires a routed execution')
                self.case_budget.bind(plan, job)
            elif pilot:
                if plan is None:
                    raise ProtocolError('pilot budget requires a routed execution')
                pilot_binding = self.pilot_budget.bind(plan, job, a_keys=self.a_verification_keys)
            from .protected_reasoning import ProtectedReasoning
            vault_root = (self.state_store.path.parent / 'protected-reasoning'
                          if isinstance(self.state_store, SQLiteBJobStore)
                          else self.temporary_root / 'protected-reasoning')
            vault = ProtectedReasoning(vault_root)
            if route and job.stage.value == "reasoning":vault.keys.check()
            privacy_rejection = []
            def protected_validate(raw, output, response, inputs):
                try:return vault.preserve(job, self.release, raw, output, None, response, inputs)
                except PrivacyError as exc:
                    privacy_rejection.append(exc)
                    return ['result_privacy_rejected']
            result = LLMExecutor(
                plan.provider if plan else self.provider, RetryPolicy() if plan else self.retry_policy,
                job_id=job.job_id, profile_id=route.execution_profile_id if route else self.execution_profile_id,
                prepared_plan=plan, route_id=route.route_id if route else None,
                memory_outputs=job.stage.value == "reasoning",
                reasoning_validator=protected_validate if route else None,
                telemetry_sink=(self.state_store.save_telemetry
                                if isinstance(self.state_store, SQLiteBJobStore) else None),
            ).execute(request, case_dir)
            self._verify_execution_result(request, result)
            privacy_failure = None
            if privacy_rejection:
                exc = privacy_rejection[0]
                privacy_failure = exc.evidence if isinstance(exc, ResultPrivacyError) else None
                result = result.model_copy(update={'error_category': 'result_privacy_rejected_' + privacy_error_code(exc), 'error_message': None})
            if result.validated_structured_output is not None:
                try:
                    assert_result_privacy(job.stage, result.validated_structured_output)
                except PrivacyError as exc:
                    if isinstance(exc, ResultPrivacyError):
                        privacy_failure = exc.evidence
                    result = result.model_copy(update={
                        "status": ExecutionStatus.INVALID_OUTPUT,
                        "execution_disposition": ExecutionDisposition.TERMINAL,
                        "validated_structured_output": None,
                        "output_sha256": None,
                        "output_artifact_reference": None,
                        "accepted_artifact_reference": None,
                        "error_category": (
                            "result_privacy_rejected_" + privacy_error_code(exc)
                        ),
                        "error_message": None,
                    })
            response_payload = self._build_result(
                job,
                result,
                started_at,
                privacy_failure=privacy_failure,
            )
        # Production execution can outlive the transport envelope lifetime.
        # Sign only after provider execution and validation have completed.
        # Explicit ``now`` remains an injectable deterministic clock for tests.
        completed_at = now or datetime.now(timezone.utc)
        response = self._sign_result(response_payload, now=completed_at)
        if len(response) > self.limits.max_response_bytes:
            result = result.model_copy(update={
                "status": ExecutionStatus.INVALID_OUTPUT,
                "execution_disposition": ExecutionDisposition.TERMINAL,
                "validated_structured_output": None,
                "output_sha256": None,
                "output_artifact_reference": None,
                "accepted_artifact_reference": None,
                "error_category": "response_size_limit",
                "error_message": None,
            })
            response_payload = self._build_result(job, result, started_at)
            completed_at = now or datetime.now(timezone.utc)
            response = self._sign_result(response_payload, now=completed_at)
            self.limits.validate_response_bytes(response)
        durable_state = (
            BJobState.SUCCEEDED
            if response_payload.status == RemoteJobStatus.SUCCEEDED
            else BJobState.AMBIGUOUS
            if response_payload.status == RemoteJobStatus.UNKNOWN_AMBIGUOUS
            else BJobState.FAILED
        )
        if pilot_binding is not None:
            pilot_binding.finish(durable_state == BJobState.SUCCEEDED)
        self.state_store.complete(
            job.job_id,
            job.request_checksum,
            owner,
            durable_state,
            response_payload.result_checksum,
            response,
            response_payload.error_category,
            completed_at,
        )
        if historical and self.case_budget is not None:
            self.case_budget.finish(job, durable_state == BJobState.SUCCEEDED)
        self._checkpoint("after_durable_result", job)
        self._log(
            job,
            response_payload.status,
            latency_ms=(time.monotonic() - timer) * 1000,
            attempt_reference=attempt_reference,
        )
        return bytes(response)

    def _open_job(
        self,
        serialized: bytes,
        *,
        now: datetime | None,
        content: bool,
    ):
        envelope = verify_envelope(
            serialized,
            expected_direction="a_to_b",
            expected_payload_type="remote_job",
            keyring=self.a_verification_keys,
            now=now,
        )
        payload = envelope.payload
        try:
            job = parse_remote_job(payload)
        except ValidationError as exc:
            raise ProtocolError("unsupported or malformed remote job") from exc
        try:
            verify_job_integrity(job)
            self.limits.validate_job(job)
            self._verify_stage_and_prompt(job)
            if (
                job.privacy_clearance.review_type == "owner-test-automated"
                and not envelope.key_id.startswith("a-owner-test-")
            ):
                raise PrivacyError(
                    "owner-test automated clearance requires isolated owner-test HMAC"
                )
            if content:
                artifact_bytes, media_bytes = verify_remote_job_privacy(job)
            else:
                artifact_bytes, media_bytes = (), ()
        except BoundaryError as exc:
            category = (
                "privacy_rejected"
                if isinstance(exc, PrivacyError)
                else "integrity_rejected"
                if isinstance(exc, IntegrityError)
                else "protocol_rejected"
            )
            self._log(job, RemoteJobStatus.REJECTED, failure_category=category)
            raise
        return job, artifact_bytes, media_bytes, envelope

    def _begin_replay(
        self,
        envelope: VerifiedEnvelope,
        now: datetime,
    ) -> ReplayDisposition:
        return self.replay_store.begin(
            direction=envelope.direction,
            nonce=envelope.nonce,
            envelope_sha256=envelope.envelope_sha256,
            payload_sha256=envelope.payload_sha256,
            key_id=envelope.key_id,
            issued_at=envelope.issued_at,
            expires_at=envelope.expires_at,
            now=now,
        )

    def _mark_replay_accepted(
        self,
        envelope: VerifiedEnvelope,
        now: datetime,
    ) -> None:
        self.replay_store.mark_accepted(
            direction=envelope.direction,
            nonce=envelope.nonce,
            envelope_sha256=envelope.envelope_sha256,
            now=now,
        )

    def _accept_existing_envelope(
        self,
        job: RemoteLLMJobV1,
        envelope: VerifiedEnvelope,
        now: datetime,
    ):
        self._begin_replay(envelope, now)
        record = self.state_store.get(job.job_id)
        if record is None:
            raise UnknownRemoteJob("Server B has no durable record for this job")
        if (
            record.idempotency_key != job.idempotency_key
            or record.request_checksum != job.request_checksum
        ):
            raise IntegrityError("request does not match durable job")
        self._mark_replay_accepted(envelope, now)
        return record

    def reconcile(self, serialized: bytes, *, now: datetime | None = None) -> bytes:
        from .reasoning_successor import require_b_context
        import os
        from .reasoning_supersession import require_b_unfenced
        if 'AGROPIPE_RONLY_FENCE_ROOT' in os.environ: require_b_unfenced()
        current = now or datetime.now(timezone.utc)
        self.maintenance(now=current)
        self.limits.validate_request_bytes(serialized)
        job, _, _, envelope = self._open_job(serialized, now=now, content=False)
        record = self._accept_existing_envelope(job, envelope, current)
        if record.state in TERMINAL_RESULT_STATES and record.signed_result is not None:
            return self._cached_transport_result(record, current, refresh=True)
        raise RemoteJobPending(record.state.value)

    def reasoning_review(self, serialized: bytes, *, now=None) -> bytes:
        """Authenticated read-only retrieval; never dispatches or changes a job."""
        current = now or datetime.now(timezone.utc)
        self.limits.validate_request_bytes(serialized)
        job, _, _, envelope = self._open_job(serialized, now=now, content=False)
        record = self._accept_existing_envelope(job, envelope, current)
        result, _ = self._durable_result(record)
        if result.status != RemoteJobStatus.FAILED or result.error_category != 'semantic_validation':
            raise ProtocolError('not a semantic failure')
        from .protected_reasoning import ProtectedReasoning
        root = (self.state_store.path.parent / 'protected-reasoning'
                if isinstance(self.state_store, SQLiteBJobStore) else self.temporary_root / 'protected-reasoning')
        value = ProtectedReasoning(root).load(job)
        if value['release'] != self.release or value['route_sha256'] != job.route.route_sha256:
            raise ProtocolError('review release mismatch')
        # No raw or rejected original crosses this endpoint. Only the signed
        # derivation certificate and fully revalidated candidate are returned.
        value.pop('raw_output')
        value.pop('original')
        value['validation_errors'] = ['semantic_validation']
        value['repair_validation_errors'] = ['local_validation_failed'] if value.get('repair_validation_errors') else []
        value['repair_version'] = 'refs-only-v1'
        value['failure_result_checksum'] = result.result_checksum
        response = sign_payload(value, direction='b_to_a', payload_type='reasoning_review',
                                key_id=self.signing_key_id, secret=self.signing_secret, now=current)
        self.limits.validate_response_bytes(response)
        return response

    def cancel_pending(self, serialized: bytes, *, now: datetime | None = None) -> str:
        from .reasoning_successor import require_b_context
        import os
        from .reasoning_supersession import require_b_unfenced
        if 'AGROPIPE_RONLY_FENCE_ROOT' in os.environ: require_b_unfenced()
        current = now or datetime.now(timezone.utc)
        self.maintenance(now=current)
        self.limits.validate_request_bytes(serialized)
        job, _, _, envelope = self._open_job(serialized, now=now, content=True)
        replay_disposition = self._begin_replay(envelope, current)
        record = self.state_store.get(job.job_id)
        if record is None:
            if replay_disposition != ReplayDisposition.NEW:
                raise ReplayAmbiguous(
                    "cancelled nonce was seen without a durable job"
                )
            self.state_store.register(job, current)
            self._mark_replay_accepted(envelope, current)
        else:
            if (
                record.idempotency_key != job.idempotency_key
                or record.request_checksum != job.request_checksum
            ):
                raise IntegrityError("cancellation does not match durable job")
            self._mark_replay_accepted(envelope, current)
        record = self.state_store.cancel_pending(
            job.job_id,
            job.request_checksum,
            current,
        )
        return record.state.value

    @staticmethod
    def _remote_status(state: BJobState) -> RemoteJobStatus:
        if state == BJobState.SUCCEEDED:
            return RemoteJobStatus.SUCCEEDED
        if state == BJobState.AMBIGUOUS:
            return RemoteJobStatus.UNKNOWN_AMBIGUOUS
        return RemoteJobStatus.FAILED

    def _durable_result(self, record) -> tuple[RemoteLLMResultV1, SignedEnvelopeV1]:
        if record.signed_result is None or record.result_checksum is None:
            raise ProtocolError("completed durable job has no result evidence")
        try:
            stored_envelope = SignedEnvelopeV1.model_validate_json(record.signed_result)
            verified = verify_envelope(
                record.signed_result,
                expected_direction="b_to_a",
                expected_payload_type="remote_result",
                keyring={self.signing_key_id: self.signing_secret},
                now=stored_envelope.issued_at,
            )
            result = parse_remote_result(verified.payload)
            verify_result_integrity(result)
        except BoundaryError:
            raise
        except Exception as exc:
            raise IntegrityError("durable remote result is corrupt") from exc
        if (
            result.job_id != record.job_id
            or result.request_checksum != record.request_checksum
            or result.result_checksum != record.result_checksum
            or self._remote_status(record.state) != result.status
        ):
            raise IntegrityError("durable remote result does not match its job record")
        return result, stored_envelope

    def _cached_transport_result(
        self,
        record,
        now: datetime,
        *,
        refresh: bool,
    ) -> bytes:
        result, stored_envelope = self._durable_result(record)
        if not refresh and now <= stored_envelope.expires_at:
            self.limits.validate_response_bytes(record.signed_result)
            return bytes(record.signed_result)
        response = self._sign_result(result, now=now)
        self.limits.validate_response_bytes(response)
        return response

    def _sign_result(
        self,
        response_payload: RemoteLLMResultV1,
        *,
        now: datetime | None = None,
    ) -> bytes:
        return sign_payload(
            response_payload.model_dump(mode="json", by_alias=True),
            direction="b_to_a",
            payload_type="remote_result",
            key_id=self.signing_key_id,
            secret=self.signing_secret,
            now=now,
        )

    def _checkpoint(self, name: str, job: RemoteLLMJobV1) -> None:
        """Overridable no-op used by deterministic crash tests."""
        return None

    @staticmethod
    def _verify_stage_and_prompt(job: RemoteLLMJobV1) -> None:
        definition = STAGES[job.stage]
        prompt = load_prompt(job.stage)
        if job.expected_output_schema != definition.expected_output_schema:
            raise ProtocolError("remote job requests an unsupported output schema")
        if (
            job.prompt_id != prompt.spec.prompt_id
            or job.prompt_version != prompt.spec.version
            or job.prompt_hash != prompt.sha256
        ):
            raise ProtocolError("Server B does not have the exact declared prompt revision")

    @staticmethod
    def _materialize(
        job: RemoteLLMJobV1,
        artifact_bytes: tuple[bytes, ...],
        media_bytes: tuple[bytes, ...],
        case_dir: Path,
    ) -> None:
        filenames = {
            "intake": "intake.md",
            "treatment_history": "treatment_history.md",
            "transcript": "voice.txt",
            "extraction": "extraction.json",
            "score": "score.json",
            "cropcalc": "cropcalc.json",
        }
        for artifact, content in zip(job.input_artifacts, artifact_bytes, strict=True):
            filename = filenames.get(artifact.role)
            if filename is not None:
                (case_dir / filename).write_bytes(content)
        if media_bytes:
            photos = case_dir / "photos"
            photos.mkdir()
            for media, content in zip(job.ordered_media, media_bytes, strict=True):
                filename = canonical_media_filename(media.slot, media.position)
                (photos / filename).write_bytes(content)

    @staticmethod
    def _verify_materialized_request(job: RemoteLLMJobV1, request) -> None:
        if request.idempotency_key != job.idempotency_key:
            raise IntegrityError("materialized request idempotency identity mismatch")
        if request.prompt_hash != job.prompt_hash:
            raise IntegrityError("materialized request prompt hash mismatch")
        if request.expected_output_schema != job.expected_output_schema:
            raise IntegrityError("materialized request output schema mismatch")
        local_artifacts = list(request.input_artifacts)
        if len(local_artifacts) != len(job.input_artifacts):
            raise IntegrityError("materialized artifact count mismatch")
        for local, remote in zip(local_artifacts, job.input_artifacts, strict=True):
            if local.role != remote.role or local.sha256 != remote.sha256:
                raise IntegrityError("materialized artifact manifest mismatch")
        local_media = list(request.ordered_media)
        if len(local_media) != len(job.ordered_media):
            raise IntegrityError("materialized media count mismatch")
        for local, remote in zip(local_media, job.ordered_media, strict=True):
            if local.position != remote.position or local.sha256 != remote.sha256:
                raise IntegrityError("materialized media manifest mismatch")

    @staticmethod
    def _verify_execution_result(request, result: LLMResult) -> None:
        provenance = result.provenance
        if (
            result.request_id != request.request_id
            or result.output_schema_id != request.expected_output_schema
            or provenance.prompt_id != request.prompt_id
            or provenance.prompt_version != request.prompt_version
            or provenance.prompt_hash != request.prompt_hash
            or provenance.input_manifest_hash != request.input_manifest_hash
            or provenance.case_revision != request.case_revision
            or provenance.attempt_number != request.attempt_number
        ):
            raise IntegrityError("execution result provenance differs from B request")

    @staticmethod
    def _build_result(
        job: RemoteLLMJobV1,
        result: LLMResult,
        started_at: datetime,
        *,
        privacy_failure=None,
    ) -> RemoteLLMResultV1:
        status = (
            RemoteJobStatus.SUCCEEDED
            if result.status == ExecutionStatus.SUCCESS
            else RemoteJobStatus.UNKNOWN_AMBIGUOUS
            if result.execution_disposition == ExecutionDisposition.AMBIGUOUS
            else RemoteJobStatus.CANCELLED
            if result.status == ExecutionStatus.CANCELLED
            else RemoteJobStatus.FAILED
        )
        finished_at = datetime.now(timezone.utc)
        payload = {
            "schema": "agro.remote_llm.result/v1.0",
            "protocol_version": "1.0",
            "job_id": job.job_id,
            "correlation_id": job.correlation_id,
            "request_checksum": job.request_checksum,
            "status": status.value,
            "attempt_status": result.status.value,
            "output_schema_id": result.output_schema_id,
            "validated_structured_output": result.validated_structured_output,
            "output_sha256": (
                sha256_bytes(canonical_json_bytes(result.validated_structured_output))
                if result.validated_structured_output is not None
                else None
            ),
            "validation": result.validation.model_dump(mode="json"),
            "error_category": (
                safe_error_category(result.error_category)
                if result.error_category is not None
                else None
            ),
            "privacy_failure": (
                privacy_failure.model_dump(mode="json", by_alias=True)
                if privacy_failure is not None
                else None
            ),
            "provenance": RemoteResultProvenanceV1(
                provider=result.provenance.provider,
                model=result.provenance.model,
                provider_request_id=result.provenance.provider_request_id,
                prompt_id=result.provenance.prompt_id,
                prompt_version=result.provenance.prompt_version,
                prompt_hash=result.provenance.prompt_hash,
                b_input_manifest_hash=result.provenance.input_manifest_hash,
                attempt_number=result.provenance.attempt_number,
                completed_at=result.provenance.completed_at,
                usage=result.provenance.usage,
            ).model_dump(mode="json"),
            "started_at": started_at.isoformat(),
            "finished_at": finished_at.isoformat(),
        }
        if job.stage.value == 'reasoning' and result.status != ExecutionStatus.SUCCESS:
            # Detailed validator messages stay inside the encrypted artifact.
            # Keep the signed failure contract, without rejected text fragments.
            payload['validation']['errors'] = ['reasoning_validation_failed'] if result.validation.errors else []
        if getattr(job, 'route', None) is not None:
            payload.update(schema='agro.remote_llm.result/v1.1', protocol_version='1.1',
                           route=job.route.model_dump(mode='json'))
        payload["result_checksum"] = "sha256:" + "0" * 64
        normalized = parse_remote_result(payload).model_dump(
            mode="json",
            by_alias=True,
        )
        normalized["result_checksum"] = calculate_result_checksum(normalized)
        return parse_remote_result(normalized)
