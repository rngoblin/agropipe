"""Fail-closed identity for an installed Server B release."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any


RELEASE_MANIFEST_SCHEMA = "agro.server-b.release/v1.0"
COMMIT_PATTERN = re.compile(r"^[0-9a-f]{40}$")
SHA256_PATTERN = re.compile(r"^sha256:[0-9a-f]{64}$")

PROTOCOL_VERSIONS = {
    "reasoning_storage": "agro.reasoning-ciphertext/v1",
    "remote_job_schema": "agro.remote_llm.job/v1.1",
    "remote_job_protocol": "1.1",
    "remote_result_schema": "agro.remote_llm.result/v1.0",
    "remote_result_protocol": "1.0",
    "signed_envelope_schema": "agro.remote_llm.signed_envelope/v1.0",
    "signed_envelope_protocol": "1.0",
    "privacy_policy": "agro.privacy/v1.0",
    "routed_job_schema": "agro.remote_llm.job/v1.2",
    "pilot_routed_job_schema": "agro.remote_llm.job/v1.3",
    "routed_result_schema": "agro.remote_llm.result/v1.1",
    "route_contract": "agro.execution-route/v1.0",
    "routed_telemetry": "agro.llm.telemetry/v1.1",
    "reasoning_review": "agro.protected-reasoning/v1",
}


@dataclass(frozen=True)
class ReleaseIdentity:
    release_id: str
    commit_sha: str
    built_at: str
    archive_sha256: str
    requirements_profile: str
    requirements_sha256: str
    python_version: str
    protocols: dict[str, str]

    def safe_status(self) -> dict[str, Any]:
        return {
            "release_id": self.release_id,
            "commit_sha": self.commit_sha,
            "built_at": self.built_at,
            "archive_sha256": self.archive_sha256,
            "requirements_profile": self.requirements_profile,
            "requirements_sha256": self.requirements_sha256,
            "python_version": self.python_version,
            "protocols": dict(self.protocols),
        }


def load_release_identity(path: Path | str, expected_commit: str) -> ReleaseIdentity:
    """Load a generated manifest and bind startup to the operator-approved commit."""
    if not COMMIT_PATTERN.fullmatch(expected_commit):
        raise RuntimeError("expected release commit must be a full lowercase Git SHA")
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("Server B release manifest is missing or invalid") from exc
    if not isinstance(raw, dict) or raw.get("schema") != RELEASE_MANIFEST_SCHEMA:
        raise RuntimeError("Server B release manifest schema is unsupported")
    required_strings = (
        "release_id",
        "commit_sha",
        "built_at",
        "archive_sha256",
        "requirements_profile",
        "requirements_sha256",
        "python_version",
    )
    if any(not isinstance(raw.get(name), str) or not raw[name] for name in required_strings):
        raise RuntimeError("Server B release manifest is incomplete")
    if raw["commit_sha"] != expected_commit:
        raise RuntimeError("installed Server B release does not match expected commit")
    if not COMMIT_PATTERN.fullmatch(raw["commit_sha"]):
        raise RuntimeError("Server B release manifest has an invalid commit")
    if not SHA256_PATTERN.fullmatch(raw["archive_sha256"]):
        raise RuntimeError("Server B release manifest has an invalid archive hash")
    if not SHA256_PATTERN.fullmatch(raw["requirements_sha256"]):
        raise RuntimeError("Server B release manifest has an invalid requirements hash")
    protocols = raw.get("protocols")
    if protocols != PROTOCOL_VERSIONS:
        raise RuntimeError("Server B release protocol versions are incompatible")
    return ReleaseIdentity(
        release_id=raw["release_id"],
        commit_sha=raw["commit_sha"],
        built_at=raw["built_at"],
        archive_sha256=raw["archive_sha256"],
        requirements_profile=raw["requirements_profile"],
        requirements_sha256=raw["requirements_sha256"],
        python_version=raw["python_version"],
        protocols=dict(protocols),
    )
