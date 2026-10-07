"""A-only immutable correlation storage for remote jobs and state events."""
from __future__ import annotations

import json
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from llm_execution.contracts import LLMRequest
from llm_execution.storage import StorageConflict, write_json_exclusive
from state_atomicity import (
    atomic_write_bytes,
    atomic_write_json,
    bounded_file_lock,
    fsync_directory,
    sha256_file,
    state_lock,
)

from .contracts import (
    parse_remote_job, parse_remote_result,
    AAuthoritativeOutputBindingV1,
    AJobEventV1,
    AJobMappingV1,
    RemoteJobStatus,
    RemoteLLMJobV1,
    RemoteLLMResultV1,
)
from .errors import CorrelationError, ProtocolError


TERMINAL_A_STATES = {
    RemoteJobStatus.SUCCEEDED,
    RemoteJobStatus.FAILED,
    RemoteJobStatus.EXPIRED,
    RemoteJobStatus.REJECTED,
    RemoteJobStatus.CANCELLED,
}

LEGAL_A_TRANSITIONS = {
    RemoteJobStatus.CREATED: {
        RemoteJobStatus.SENT,
        RemoteJobStatus.ACCEPTED_BY_B,
        RemoteJobStatus.RUNNING,
        RemoteJobStatus.SUCCEEDED,
        RemoteJobStatus.FAILED,
        RemoteJobStatus.CANCELLED,
        RemoteJobStatus.EXPIRED,
        RemoteJobStatus.REJECTED,
    },
    RemoteJobStatus.SENT: {
        RemoteJobStatus.ACCEPTED_BY_B,
        RemoteJobStatus.RUNNING,
        RemoteJobStatus.SUCCEEDED,
        RemoteJobStatus.FAILED,
        RemoteJobStatus.UNKNOWN_AMBIGUOUS,
        RemoteJobStatus.CANCELLED,
        RemoteJobStatus.EXPIRED,
        RemoteJobStatus.REJECTED,
    },
    RemoteJobStatus.UNKNOWN_AMBIGUOUS: {
        RemoteJobStatus.UNKNOWN_AMBIGUOUS,
        RemoteJobStatus.ACCEPTED_BY_B,
        RemoteJobStatus.SUCCEEDED,
        RemoteJobStatus.FAILED,
        RemoteJobStatus.CANCELLED,
        RemoteJobStatus.EXPIRED,
        RemoteJobStatus.REJECTED,
    },
    RemoteJobStatus.ACCEPTED_BY_B: {
        RemoteJobStatus.RUNNING,
        RemoteJobStatus.SUCCEEDED,
        RemoteJobStatus.FAILED,
        RemoteJobStatus.CANCELLED,
        RemoteJobStatus.EXPIRED,
        RemoteJobStatus.REJECTED,
    },
    RemoteJobStatus.RUNNING: {
        RemoteJobStatus.SUCCEEDED,
        RemoteJobStatus.FAILED,
        RemoteJobStatus.CANCELLED,
        RemoteJobStatus.EXPIRED,
        RemoteJobStatus.REJECTED,
        RemoteJobStatus.UNKNOWN_AMBIGUOUS,
    },
}


class AJobStore:
    def __init__(self, case_dir: Path | str, *, fault_hook=None):
        self.case_dir = Path(case_dir).resolve()
        self.root = self.case_dir / "remote_jobs"
        self._fault_hook = fault_hook

    def _checkpoint(self, name: str, path: Path) -> None:
        if self._fault_hook is not None:
            self._fault_hook(name, path)

    def _job_lock_path(self, job_id: str) -> Path:
        return self.root / ".locks" / f"{job_id}.lock"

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
        self.root.mkdir(parents=True, exist_ok=True)
        temporary = self.root / f".jobbuild-{mapping.job_id}-{uuid.uuid4().hex}"
        temporary.mkdir(mode=0o700)
        self._checkpoint("after_temp_mkdir", temporary)
        write_json_exclusive(temporary / "mapping.json", mapping)
        self._checkpoint("after_mapping", temporary)
        write_json_exclusive(temporary / "local_request.json", request)
        self._checkpoint("after_request", temporary)
        if remote_job is not None:
            write_json_exclusive(temporary / "remote_job.json", remote_job)
        events_dir = temporary / "events"
        events_dir.mkdir(mode=0o700)
        event = AJobEventV1(
            sequence=1,
            job_id=mapping.job_id,
            status=RemoteJobStatus.CREATED,
            occurred_at=mapping.created_at,
        )
        write_json_exclusive(events_dir / "0001_created.json", event)
        fsync_directory(events_dir)
        fsync_directory(temporary)
        self._checkpoint("before_final_rename", temporary)
        try:
            os.rename(temporary, directory)
        except FileExistsError as exc:
            raise CorrelationError("remote job directory already exists") from exc
        fsync_directory(self.root)
        self._checkpoint("after_final_rename", directory)

    def _quarantine_incomplete(self, job_id: str) -> Path:
        source = self.job_dir(job_id)
        quarantine = self.root / "_quarantine"
        quarantine.mkdir(parents=True, exist_ok=True, mode=0o700)
        target = quarantine / f"{job_id}.incomplete.{uuid.uuid4().hex}"
        os.rename(source, target)
        fsync_directory(self.root)
        fsync_directory(quarantine)
        return target

    def recover_initialization_artifacts(self, job_id: str | None = None) -> int:
        if not self.root.is_dir():
            return 0
        prefix = f".jobbuild-{job_id}-" if job_id is not None else ".jobbuild-"
        candidates = sorted(
            path for path in self.root.iterdir()
            if path.is_dir() and path.name.startswith(prefix)
        )
        if not candidates:
            return 0
        quarantine = self.root / "_quarantine"
        quarantine.mkdir(parents=True, exist_ok=True, mode=0o700)
        for source in candidates:
            os.rename(source, quarantine / f"{source.name}.{uuid.uuid4().hex}")
        fsync_directory(self.root)
        fsync_directory(quarantine)
        return len(candidates)

    def publish_successor(self, plan, *, ack, a_keys, b_keys, now, hook=None):
        """Strict resumable publication; no quarantine, deletion or reset.

        The issuer holds the lineage lock and has already consumed its slot.
        This method also verifies that the disk consume record names this plan.
        """
        from . import reasoning_supersession as sup, reasoning_only as ro
        from .reasoning_successor import publish, verify_consume, opened
        consumed = sup._record(sup.a_root(self.case_dir) / 'successor-consume.json')
        c,a=verify_consume(consumed,a_keys=a_keys,b_keys=b_keys,now=now)
        if (opened(ack,'ack',b_keys)['consume']!=consumed or Path(a['scope']['case_root'])!=self.case_dir):
            raise CorrelationError('successor publication lacks exact B agreement')
        if consumed['material']['plan'] != plan:
            raise CorrelationError('successor publication outside consumed plan')
        job = parse_remote_job(plan['job'])
        if job.stage.value != 'reasoning' or job.attempt_number != 1 or job.ordered_media:
            raise CorrelationError('only media-free Reasoning successor')
        directory = self.job_dir(job.job_id)
        if directory.is_symlink():
            raise CorrelationError('successor directory symlink')
        if not directory.exists():
            directory.mkdir(mode=0o700)
            fsync_directory(self.root)
        if hook: hook('job_directory')
        if {p.name for p in directory.iterdir()} - {'mapping.json','local_request.json','remote_job.json','events'}:
            raise CorrelationError('unknown successor job state')
        rows = [('mapping.json',plan['mapping'],'job_mapping'),
                ('local_request.json',plan['request'],'job_request'),
                ('remote_job.json',plan['job'],'job_snapshot')]
        for name,value,point in rows:
            publish(directory/name, value, hook=hook, label=point)
            if hook: hook(point)
        events = directory/'events'
        if events.is_symlink(): raise CorrelationError('successor events symlink')
        if not events.exists(): events.mkdir(mode=0o700); fsync_directory(directory)
        if {p.name for p in events.iterdir()} - {'0001_created.json'}:
            raise CorrelationError('successor already left CREATED or unknown journal')
        event=AJobEventV1(sequence=1,job_id=job.job_id,status=RemoteJobStatus.CREATED,occurred_at=job.created_at)
        publish(events/'0001_created.json',event.model_dump(mode='json'),hook=hook,label='job_event')
        if hook: hook('job_event')
        fsync_directory(events); fsync_directory(directory); fsync_directory(self.root)
        if hook: hook('job_dir_fsync')

    def create_or_load(
        self,
        mapping: AJobMappingV1,
        request: LLMRequest,
        remote_job: RemoteLLMJobV1,
    ) -> tuple[RemoteLLMJobV1, bool]:
        """Create one logical job or return its exact durable snapshot."""
        from .reasoning_supersession import require_unfenced
        require_unfenced(self.case_dir)
        lock_target = self.root / ".logical_job_creation"
        with state_lock(lock_target, cases_root=self.root):
            self.recover_initialization_artifacts(mapping.job_id)
            directory = self.job_dir(mapping.job_id)
            if directory.exists():
                try:
                    existing_mapping = self.load_mapping(mapping.job_id)
                    existing_job = self.load_remote_job(mapping.job_id)
                    existing_request = self.load_request(mapping.job_id)
                    self.events(mapping.job_id)
                except Exception:
                    self._quarantine_incomplete(mapping.job_id)
                    self.create(mapping, request, remote_job)
                    return remote_job, True
                if (
                    getattr(existing_job, "route", None) != getattr(remote_job, "route", None)
                    or existing_mapping.idempotency_key != mapping.idempotency_key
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
        return parse_remote_job(path.read_text(encoding="utf-8"))

    def events(self, job_id: str) -> tuple[AJobEventV1, ...]:
        directory = self.job_dir(job_id) / "events"
        if not directory.is_dir():
            return ()
        rows = []
        for expected_sequence, path in enumerate(sorted(directory.glob("*.json")), start=1):
            try:
                event = AJobEventV1.model_validate_json(path.read_text(encoding="utf-8"))
            except Exception as exc:
                raise CorrelationError("A job journal is corrupt") from exc
            expected_prefix = f"{expected_sequence:04d}_"
            if (
                event.sequence != expected_sequence
                or event.job_id != job_id
                or not path.name.startswith(expected_prefix)
            ):
                raise CorrelationError("A job journal sequence is corrupt")
            if rows and event.status not in LEGAL_A_TRANSITIONS.get(rows[-1].status, set()):
                raise CorrelationError("A job journal contains an illegal transition")
            rows.append(event)
        return tuple(rows)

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
        with bounded_file_lock(self._job_lock_path(job_id), timeout_seconds=10.0):
            directory = self.job_dir(job_id) / "events"
            if not directory.is_dir():
                raise CorrelationError("A job journal is missing")
            rows = self.events(job_id)
            if not rows:
                raise CorrelationError("A job journal has no initial event")
            previous = rows[-1]
            if previous.status == status:
                if previous.result_checksum == result_checksum:
                    return previous
                # A may first learn only that transport outcome is unknown and
                # later reconcile a signed B ambiguity result. Preserve both
                # facts as append-only evidence; never overwrite or discard the
                # original no-checksum UNKNOWN event.
                if not (
                    status == RemoteJobStatus.UNKNOWN_AMBIGUOUS
                    and previous.result_checksum is None
                    and result_checksum is not None
                ):
                    raise ProtocolError("duplicate A job state has conflicting evidence")
            if status not in LEGAL_A_TRANSITIONS.get(previous.status, set()):
                raise ProtocolError(
                    f"illegal A job transition: {previous.status.value} -> {status.value}"
                )
            if (
                status in {
                    RemoteJobStatus.CANCELLED,
                    RemoteJobStatus.EXPIRED,
                    RemoteJobStatus.REJECTED,
                }
                and result_checksum is None
                and (self.job_dir(job_id) / "accepted_remote_result.json").is_file()
            ):
                raise ProtocolError(
                    "operator terminal transition lost the race to accepted result evidence"
                )
            sequence = previous.sequence + 1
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
            except StorageConflict as exc:
                raise CorrelationError("A job journal sequence conflict") from exc
            return event

    def save_accepted_result(self, result: RemoteLLMResultV1) -> None:
        path = self.job_dir(result.job_id) / "accepted_remote_result.json"
        with bounded_file_lock(self._job_lock_path(result.job_id), timeout_seconds=10.0):
            if path.is_file():
                existing = parse_remote_result(
                    path.read_text(encoding="utf-8")
                )
                if existing.result_checksum != result.result_checksum:
                    raise CorrelationError("accepted result conflicts with durable evidence")
                return
            current = self.status(result.job_id)
            if current in TERMINAL_A_STATES:
                raise ProtocolError(
                    f"remote result lost the race to terminal state {current.value}"
                )
            write_json_exclusive(path, result)

    def accepted_result(self, job_id: str) -> RemoteLLMResultV1 | None:
        path = self.job_dir(job_id) / "accepted_remote_result.json"
        if not path.is_file():
            return None
        return parse_remote_result(path.read_text(encoding="utf-8"))

    def save_authoritative_output_binding(
        self,
        binding: AAuthoritativeOutputBindingV1,
    ) -> None:
        path = self.job_dir(binding.job_id) / "authoritative_output_binding.json"
        with bounded_file_lock(self._job_lock_path(binding.job_id), timeout_seconds=10.0):
            if path.is_file():
                try:
                    existing = AAuthoritativeOutputBindingV1.model_validate_json(
                        path.read_text(encoding="utf-8")
                    )
                except Exception as exc:
                    raise CorrelationError(
                        "authoritative output binding is corrupt"
                    ) from exc
                if existing != binding:
                    raise CorrelationError(
                        "authoritative output binding conflicts with durable evidence"
                    )
                return
            write_json_exclusive(path, binding)

    def authoritative_output_binding(
        self,
        job_id: str,
    ) -> AAuthoritativeOutputBindingV1 | None:
        path = self.job_dir(job_id) / "authoritative_output_binding.json"
        if not path.is_file():
            return None
        try:
            return AAuthoritativeOutputBindingV1.model_validate_json(
                path.read_text(encoding="utf-8")
            )
        except Exception as exc:
            raise CorrelationError("authoritative output binding is corrupt") from exc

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
