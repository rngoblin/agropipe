"""Minimal append-only filesystem storage for LLM execution metadata."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from .contracts import model_payload
from .prompts import sha256_bytes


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
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    try:
        descriptor = os.open(path, flags, 0o600)
    except FileExistsError as exc:
        raise StorageConflict(f"refusing to overwrite existing file: {path}") from exc
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
    except Exception:
        try:
            path.unlink()
        except OSError:
            pass
        raise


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
        if not path.is_file():
            raise StorageConflict(f"active artifact is missing: {path}")
        current = path.read_bytes()
        if sha256_bytes(current) != expected_current_hash:
            raise StorageConflict("active artifact changed after the source result was accepted")

        temporary = path.with_name(f".{path.name}.correction.tmp")
        if temporary.exists():
            raise StorageConflict(f"temporary correction file already exists: {temporary}")
        try:
            write_bytes_exclusive(temporary, canonical_json_bytes(corrected_payload))
            os.replace(temporary, path)
        finally:
            if temporary.exists():
                temporary.unlink()
        return path
