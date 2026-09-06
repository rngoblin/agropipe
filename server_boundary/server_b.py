"""Temporary Server B execution plane using the existing P0.4 executor."""
from __future__ import annotations

import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from pydantic import ValidationError

from llm_execution import LLMExecutor, MockLLMProvider
from llm_execution.contracts import ExecutionStatus, LLMResult, StageName
from llm_execution.prompts import load_prompt
from llm_execution.providers import LLMProvider
from llm_execution.stages import STAGES, build_request

from .contracts import (
    MediaSlot,
    RemoteJobStatus,
    RemoteLLMJobV1,
    RemoteLLMResultV1,
    RemoteResultProvenanceV1,
)
from .errors import BoundaryError, IntegrityError, PrivacyError, ProtocolError
from .privacy import SLOT_FILENAMES, assert_result_privacy, verify_remote_job_privacy
from .security import (
    calculate_result_checksum,
    canonical_json_bytes,
    sha256_bytes,
    sign_payload,
    verify_and_open_envelope,
    verify_job_integrity,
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
    ):
        self.a_verification_keys = dict(a_verification_keys)
        self.signing_key_id = signing_key_id
        self.signing_secret = signing_secret
        self.temporary_root = Path(temporary_root).resolve()
        self.temporary_root.mkdir(parents=True, exist_ok=True)
        self.provider = provider or MockLLMProvider()
        self.logs: list[dict[str, Any]] = []
        self._idempotency_cache: dict[str, tuple[str, bytes, RemoteJobStatus]] = {}

    def _log(
        self,
        job: RemoteLLMJobV1,
        status: RemoteJobStatus,
        *,
        latency_ms: float | None = None,
        failure_category: str | None = None,
    ) -> None:
        row = {
            "job_id": job.job_id,
            "stage": job.stage.value,
            "status": status.value,
            "expected_output_schema": job.expected_output_schema,
            "prompt_hash": job.prompt_hash,
            "request_checksum": job.request_checksum,
        }
        if latency_ms is not None:
            row["latency_ms"] = round(latency_ms, 3)
        if failure_category is not None:
            row["failure_category"] = failure_category
        self.logs.append(row)

    def handle(self, serialized: bytes, *, now: datetime | None = None) -> bytes:
        payload = verify_and_open_envelope(
            serialized,
            expected_direction="a_to_b",
            expected_payload_type="remote_job",
            keyring=self.a_verification_keys,
            now=now,
        )
        try:
            job = RemoteLLMJobV1.model_validate(payload)
        except ValidationError as exc:
            raise ProtocolError("unsupported or malformed remote job") from exc
        try:
            verify_job_integrity(job)
            self._verify_stage_and_prompt(job)
            artifact_bytes, media_bytes = verify_remote_job_privacy(
                job.input_artifacts,
                job.ordered_media,
            )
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
        current = now or datetime.now(timezone.utc)
        if current > job.expires_at:
            self._log(job, RemoteJobStatus.EXPIRED, failure_category="job_expired")
            raise ProtocolError("remote job expired before execution")
        cached = self._idempotency_cache.get(job.idempotency_key)
        if cached is not None:
            cached_checksum, cached_response, cached_status = cached
            if cached_checksum != job.request_checksum:
                self._log(job, RemoteJobStatus.REJECTED, failure_category="idempotency_conflict")
                raise IntegrityError("idempotency key was reused for different content")
            self._log(job, cached_status, failure_category="duplicate_delivery")
            return bytes(cached_response)

        self._log(job, RemoteJobStatus.ACCEPTED_BY_B)
        started_at = datetime.now(timezone.utc)
        timer = time.monotonic()
        self._log(job, RemoteJobStatus.RUNNING)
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
            )
            self._verify_materialized_request(job, request)
            result = LLMExecutor(self.provider).execute(request, case_dir)
            if result.validated_structured_output is not None:
                try:
                    assert_result_privacy(job.stage, result.validated_structured_output)
                except PrivacyError:
                    result = result.model_copy(update={
                        "status": ExecutionStatus.INVALID_OUTPUT,
                        "validated_structured_output": None,
                        "output_sha256": None,
                        "output_artifact_reference": None,
                        "accepted_artifact_reference": None,
                        "error_category": "result_privacy_rejected",
                        "error_message": None,
                    })
            response_payload = self._build_result(job, result, started_at)
        response = sign_payload(
            response_payload.model_dump(mode="json", by_alias=True),
            direction="b_to_a",
            payload_type="remote_result",
            key_id=self.signing_key_id,
            secret=self.signing_secret,
        )
        self._idempotency_cache[job.idempotency_key] = (
            job.request_checksum,
            response,
            response_payload.status,
        )
        status = response_payload.status
        self._log(job, status, latency_ms=(time.monotonic() - timer) * 1000)
        return bytes(response)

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
                filename = SLOT_FILENAMES.get(media.slot, f"media_{media.position:03d}.jpg")
                (photos / filename).write_bytes(content)

    @staticmethod
    def _verify_materialized_request(job: RemoteLLMJobV1, request) -> None:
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
    def _build_result(
        job: RemoteLLMJobV1,
        result: LLMResult,
        started_at: datetime,
    ) -> RemoteLLMResultV1:
        status = (
            RemoteJobStatus.SUCCEEDED
            if result.status == ExecutionStatus.SUCCESS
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
            "error_category": result.error_category,
            "provenance": RemoteResultProvenanceV1(
                provider=result.provenance.provider,
                model=result.provenance.model,
                prompt_id=result.provenance.prompt_id,
                prompt_version=result.provenance.prompt_version,
                prompt_hash=result.provenance.prompt_hash,
                b_input_manifest_hash=result.provenance.input_manifest_hash,
                attempt_number=result.provenance.attempt_number,
                completed_at=result.provenance.completed_at,
            ).model_dump(mode="json"),
            "started_at": started_at.isoformat(),
            "finished_at": finished_at.isoformat(),
        }
        payload["result_checksum"] = "sha256:" + "0" * 64
        normalized = RemoteLLMResultV1.model_validate(payload).model_dump(
            mode="json",
            by_alias=True,
        )
        normalized["result_checksum"] = calculate_result_checksum(normalized)
        return RemoteLLMResultV1.model_validate(normalized)
