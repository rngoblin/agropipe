"""A-only immutable correlation storage for remote jobs and state events."""
from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from llm_execution.contracts import LLMRequest
from llm_execution.storage import StorageConflict, write_json_exclusive
from state_atomicity import atomic_write_bytes, atomic_write_json, sha256_file, state_lock

from .contracts import (
    AJobEventV1,
    AJobMappingV1,
    RemoteJobStatus,
    RemoteLLMJobV1,
    RemoteLLMResultV1,
)
from .errors import CorrelationError, ProtocolError


class AJobStore:
    def __init__(self, case_dir: Path | str):
        self.case_dir = Path(case_dir).resolve()
        self.root = self.case_dir / "remote_jobs"

    def job_dir(self, job_id: str) -> Path:
        return self.root / job_id

    def case_operation_identity(self) -> str:
        """Return an A-only opaque case identity unrelated to client data."""
        path = self.root / "case_operation_identity.json"
        if path.is_file():
            try:
                value = json.loads(path.read_text(encoding="utf-8"))["identity"]
            except (OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
                raise CorrelationError("A-side case operation identity is corrupt") from exc
            if not isinstance(value, str) or not re.fullmatch(r"caseop_[0-9a-f]{32}", value):
                raise CorrelationError("A-side case operation identity is invalid")
            return value
        candidate = "caseop_" + uuid.uuid4().hex
        try:
            write_json_exclusive(path, {"identity": candidate})
            return candidate
        except StorageConflict:
            return self.case_operation_identity()

    def create(
        self,
        mapping: AJobMappingV1,
        request: LLMRequest,
        remote_job: RemoteLLMJobV1 | None = None,
    ) -> None:
        directory = self.job_dir(mapping.job_id)
        directory.mkdir(parents=True, exist_ok=False)
        write_json_exclusive(directory / "mapping.json", mapping)
        write_json_exclusive(directory / "local_request.json", request)
        if remote_job is not None:
            write_json_exclusive(directory / "remote_job.json", remote_job)
        self.append_event(mapping.job_id, RemoteJobStatus.CREATED, now=mapping.created_at)

    def create_or_load(
        self,
        mapping: AJobMappingV1,
        request: LLMRequest,
        remote_job: RemoteLLMJobV1,
    ) -> tuple[RemoteLLMJobV1, bool]:
        """Create one logical job or return its exact durable snapshot."""
        lock_target = self.root / ".logical_job_creation"
        with state_lock(lock_target, cases_root=self.root):
            directory = self.job_dir(mapping.job_id)
            if directory.exists():
                existing_mapping = self.load_mapping(mapping.job_id)
                existing_job = self.load_remote_job(mapping.job_id)
                existing_request = self.load_request(mapping.job_id)
                if (
                    existing_mapping.idempotency_key != mapping.idempotency_key
                    or existing_job.idempotency_key != mapping.idempotency_key
                    or existing_request.idempotency_key != request.idempotency_key
                    or existing_request.case_revision != request.case_revision
                    or existing_request.prompt_hash != request.prompt_hash
                    or existing_request.input_manifest_hash != request.input_manifest_hash
                ):
                    raise CorrelationError(
                        "logical job identity conflicts with durable A-side content"
                    )
                return existing_job, False
            self.create(mapping, request, remote_job)
            return remote_job, True

    def load_mapping(self, job_id: str) -> AJobMappingV1:
        path = self.job_dir(job_id) / "mapping.json"
        if not path.is_file():
            raise CorrelationError("remote result refers to an unknown job")
        return AJobMappingV1.model_validate_json(path.read_text(encoding="utf-8"))

    def load_request(self, job_id: str) -> LLMRequest:
        path = self.job_dir(job_id) / "local_request.json"
        if not path.is_file():
            raise CorrelationError("local request snapshot is missing")
        return LLMRequest.model_validate_json(path.read_text(encoding="utf-8"))

    def load_remote_job(self, job_id: str) -> RemoteLLMJobV1:
        path = self.job_dir(job_id) / "remote_job.json"
        if not path.is_file():
            raise CorrelationError("persisted remote job snapshot is missing")
        return RemoteLLMJobV1.model_validate_json(path.read_text(encoding="utf-8"))

    def events(self, job_id: str) -> tuple[AJobEventV1, ...]:
        directory = self.job_dir(job_id) / "events"
        if not directory.is_dir():
            return ()
        return tuple(
            AJobEventV1.model_validate_json(path.read_text(encoding="utf-8"))
            for path in sorted(directory.glob("*.json"))
        )

    def status(self, job_id: str) -> RemoteJobStatus:
        rows = self.events(job_id)
        if not rows:
            raise CorrelationError("job has no state history")
        return rows[-1].status

    def append_event(
        self,
        job_id: str,
        status: RemoteJobStatus,
        *,
        result_checksum: str | None = None,
        now: datetime | None = None,
    ) -> AJobEventV1:
        directory = self.job_dir(job_id) / "events"
        directory.mkdir(parents=True, exist_ok=True)
        while True:
            sequence = len(tuple(directory.glob("*.json"))) + 1
            event = AJobEventV1(
                sequence=sequence,
                job_id=job_id,
                status=status,
                occurred_at=now or datetime.now(timezone.utc),
                result_checksum=result_checksum,
            )
            path = directory / f"{sequence:04d}_{status.value}.json"
            try:
                write_json_exclusive(path, event)
            except StorageConflict:
                continue
            return event

    def save_accepted_result(self, result: RemoteLLMResultV1) -> None:
        directory = self.job_dir(result.job_id)
        write_json_exclusive(directory / "accepted_remote_result.json", result)

    def accepted_result(self, job_id: str) -> RemoteLLMResultV1 | None:
        path = self.job_dir(job_id) / "accepted_remote_result.json"
        if not path.is_file():
            return None
        return RemoteLLMResultV1.model_validate_json(path.read_text(encoding="utf-8"))

    def publish_output(self, job_id: str, filename: str, value: dict) -> Path:
        target = self.case_dir / filename
        try:
            write_json_exclusive(target, value)
        except StorageConflict as exc:
            raise ProtocolError(f"authoritative artifact already exists: {filename}") from exc
        return target

    def save_publication_conflict(
        self,
        job_id: str,
        target: Path,
        *,
        expected_output_sha256: str | None,
        reason: str,
    ) -> Path:
        directory = self.job_dir(job_id) / "publication_conflict"
        directory.mkdir(parents=True, exist_ok=True)
        evidence = directory / "existing_target.bin"
        if target.is_file() and not evidence.exists():
            atomic_write_bytes(evidence, target.read_bytes(), expected_sha256=None)
        record = directory / "record.json"
        if not record.exists():
            atomic_write_json(
                record,
                {
                    "schema": "agro.remote-publication-conflict/v1.0",
                    "job_id": job_id,
                    "target": target.name,
                    "target_raw_sha256": sha256_file(target) if target.is_file() else None,
                    "expected_output_sha256": expected_output_sha256,
                    "reason": reason,
                    "recorded_at": datetime.now(timezone.utc).isoformat(),
                    "operator_action": "reconcile accepted result and local target without overwrite",
                },
                expected_sha256=None,
            )
        return record

    def raw_mapping_contains(self, job_id: str, needle: str) -> bool:
        path = self.job_dir(job_id) / "mapping.json"
        return needle in json.dumps(json.loads(path.read_text(encoding="utf-8")), ensure_ascii=False)
