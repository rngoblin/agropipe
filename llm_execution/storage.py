"""Minimal append-only filesystem storage for LLM execution metadata."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from .contracts import LLMResult, NormalizationProvenance, model_payload
from state_atomicity import AtomicWriteConflict, atomic_write_bytes, atomic_write_json


class StorageConflict(RuntimeError):
    pass


def canonical_json_bytes(payload: Any) -> bytes:
    return (
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        + "\n"
    ).encode("utf-8")


def relative_reference(path: Path, case_dir: Path) -> str:
    return path.relative_to(case_dir).as_posix()


def write_bytes_exclusive(path: Path, content: bytes) -> None:
    try:
        atomic_write_bytes(path, content, expected_sha256=None)
    except AtomicWriteConflict as exc:
        raise StorageConflict(f"refusing to overwrite existing file: {path}") from exc


def write_json_exclusive(path: Path, payload: Any) -> None:
    if isinstance(payload, BaseModel):
        payload = model_payload(payload)
    write_bytes_exclusive(path, canonical_json_bytes(payload))


class ExecutionStorage:
    def __init__(self, case_dir: Path):
        self.case_dir = case_dir.resolve()
        self.root = self.case_dir / "llm_attempts"

    def request_dir(self, request_id: str) -> Path:
        return self.root / request_id

    def save_request(self, request: BaseModel) -> Path:
        path = self.request_dir(request.request_id) / "request.json"
        write_json_exclusive(path, request)
        return path

    def latest_result(self, request_id: str) -> LLMResult | None:
        attempts = self.request_dir(request_id) / "attempts"
        if not attempts.is_dir():
            return None
        for directory in reversed(sorted(path for path in attempts.iterdir() if path.is_dir())):
            path = directory / "result.json"
            if path.is_file():
                return LLMResult.model_validate_json(path.read_text(encoding="utf-8"))
        return None

    def create_attempt_dir(self, request_id: str, attempt_number: int, attempt_id: str) -> Path:
        path = self.request_dir(request_id) / "attempts" / f"{attempt_number:04d}_{attempt_id}"
        try:
            path.mkdir(parents=True, exist_ok=False)
        except FileExistsError as exc:
            raise StorageConflict(f"attempt directory already exists: {path}") from exc
        return path

    def save_attempt_request(self, attempt_dir: Path, request: BaseModel) -> Path:
        path = attempt_dir / "request.json"
        write_json_exclusive(path, request)
        return path

    def save_attempt_started(self, attempt_dir: Path, attempt: BaseModel) -> Path:
        path = attempt_dir / "attempt_started.json"
        write_json_exclusive(path, attempt)
        return path

    def save_provider_response(self, attempt_dir: Path, response: BaseModel) -> Path:
        path = attempt_dir / "provider_response.json"
        write_json_exclusive(path, response)
        return path

    def save_raw_structured_output(
        self, attempt_dir: Path, payload: dict[str, Any]
    ) -> Path:
        path = attempt_dir / "raw_structured_output.json"
        write_json_exclusive(path, payload)
        return path

    def save_normalized_output(
        self, attempt_dir: Path, payload: dict[str, Any]
    ) -> Path:
        path = attempt_dir / "normalized_output.json"
        write_json_exclusive(path, payload)
        return path

    def save_normalization_provenance(
        self, attempt_dir: Path, provenance: NormalizationProvenance
    ) -> Path:
        path = attempt_dir / "normalization.json"
        write_json_exclusive(path, provenance)
        return path

    def save_attempt(self, attempt_dir: Path, attempt: BaseModel) -> Path:
        path = attempt_dir / "attempt.json"
        write_json_exclusive(path, attempt)
        return path

    def save_result(self, attempt_dir: Path, result: BaseModel) -> Path:
        path = attempt_dir / "result.json"
        write_json_exclusive(path, result)
        return path

    def save_validated_output(self, attempt_dir: Path, payload: dict[str, Any]) -> Path:
        path = attempt_dir / "validated_output.json"
        write_json_exclusive(path, payload)
        return path

    def publish_new_artifact(self, filename: str, payload: dict[str, Any]) -> Path:
        path = self.case_dir / filename
        write_json_exclusive(path, payload)
        return path

    def create_correction_dir(self, stage: str, correction_id: str) -> Path:
        path = self.root / "corrections" / stage / correction_id
        try:
            path.mkdir(parents=True, exist_ok=False)
        except FileExistsError as exc:
            raise StorageConflict(f"correction directory already exists: {path}") from exc
        return path

    def publish_corrected_artifact(
        self,
        filename: str,
        expected_current_hash: str,
        corrected_payload: dict[str, Any],
    ) -> Path:
        path = self.case_dir / filename
        expected_digest = expected_current_hash.removeprefix("sha256:")
        try:
            atomic_write_json(
                path,
                corrected_payload,
                expected_sha256=expected_digest,
                pretty=False,
            )
        except AtomicWriteConflict as exc:
            raise StorageConflict(
                "active artifact changed after the source result was accepted"
            ) from exc
        return path


class MemoryOutputStorage(ExecutionStorage):
    """B-only reasoning output scratch space: no plaintext output files, even briefly."""
    def __init__(self, case_dir):
        super().__init__(case_dir)
        self.results = {}

    def latest_result(self, request_id):
        return self.results.get(request_id)

    def save_result(self, attempt_dir, result):
        self.results[result.request_id] = result
        return attempt_dir / 'memory-result'

    def save_provider_response(self, attempt_dir, response):return attempt_dir / 'memory-response'
    def save_raw_structured_output(self, attempt_dir, payload):return attempt_dir / 'memory-raw'
    def save_normalized_output(self, attempt_dir, payload):return attempt_dir / 'memory-normalized'
    def save_normalization_provenance(self, attempt_dir, provenance):return attempt_dir / "memory-normalization"
    def save_validated_output(self, attempt_dir, payload):return attempt_dir / 'memory-validated'
    def save_attempt(self, attempt_dir, attempt):return attempt_dir / 'memory-attempt'
    def publish_new_artifact(self, filename, payload):return self.case_dir / filename
