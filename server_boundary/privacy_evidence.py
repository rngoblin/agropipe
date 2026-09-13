"""Durable A-only evidence for deterministic privacy redaction.

The records in this module are deliberately absent from every wire contract.
They bind a local source revision to the exact sanitized candidate that was
scanned before an outbound bundle could be created.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from llm_execution.storage import StorageConflict, write_json_exclusive
from state_atomicity import atomic_append_text, bounded_file_lock

from .errors import IntegrityError
from .security import canonical_json_bytes, sha256_bytes


REDACTION_EVIDENCE_SCHEMA = "agro.privacy-redaction-evidence/v1.0"
PRIVACY_TIMELINE_SCHEMA = "agro.privacy-timeline-event/v1.0"
REDACTION_RULES_VERSION = "deterministic-redaction-v1"
AUTO_CLEAR = "AUTO_CLEAR"
PRIVACY_REVIEW_REQUIRED = "PRIVACY_REVIEW_REQUIRED"

_ID_RE = re.compile(r"^redaction_[0-9a-f]{64}$")
_SHA_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


@dataclass(frozen=True)
class RedactedSpan:
    """A redaction location without the matched sensitive string."""

    start: int
    end: int
    category: str
    placeholder: str
    rule_id: str
    matched_sha256: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "start": self.start,
            "end": self.end,
            "category": self.category,
            "placeholder": self.placeholder,
            "rule_id": self.rule_id,
            "matched_sha256": self.matched_sha256,
        }


@dataclass(frozen=True)
class PrivacyRedactionEvidence:
    case_id: str
    source_revision: str
    stage: str
    role: str
    created_at: datetime
    raw_text_sha256: str
    sanitized_text: str
    sanitized_text_sha256: str
    findings_before: tuple[str, ...]
    findings_after: tuple[str, ...]
    redacted_spans: tuple[RedactedSpan, ...]
    disposition: str
    reason_codes: tuple[str, ...]
    rules_version: str = REDACTION_RULES_VERSION

    def identity_material(self) -> dict[str, Any]:
        return {
            "schema": REDACTION_EVIDENCE_SCHEMA,
            "case_id": self.case_id,
            "source_revision": self.source_revision,
            "stage": self.stage,
            "role": self.role,
            "created_at": self.created_at.astimezone(timezone.utc).isoformat(),
            "raw_text_sha256": self.raw_text_sha256,
            "sanitized_text_sha256": self.sanitized_text_sha256,
            "rules_version": self.rules_version,
            "disposition": self.disposition,
            "findings_before": list(self.findings_before),
            "findings_after": list(self.findings_after),
            "reason_codes": list(self.reason_codes),
            "redacted_spans": [row.as_dict() for row in self.redacted_spans],
        }

    @property
    def evidence_id(self) -> str:
        return "redaction_" + sha256_bytes(
            canonical_json_bytes(self.identity_material())
        ).removeprefix("sha256:")

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "schema": REDACTION_EVIDENCE_SCHEMA,
            "evidence_id": self.evidence_id,
            "case_id": self.case_id,
            "source_revision": self.source_revision,
            "stage": self.stage,
            "role": self.role,
            "created_at": self.created_at.astimezone(timezone.utc).isoformat(),
            "raw_text_sha256": self.raw_text_sha256,
            "sanitized_text": self.sanitized_text,
            "sanitized_text_sha256": self.sanitized_text_sha256,
            "rules_version": self.rules_version,
            "findings_before": list(self.findings_before),
            "findings_after": list(self.findings_after),
            "redacted_span_offset_basis": "normalized_redaction_input_unicode_codepoints",
            "redacted_spans": [row.as_dict() for row in self.redacted_spans],
            "disposition": self.disposition,
            "reason_codes": list(self.reason_codes),
            "scan_before": "FINDINGS" if self.findings_before else "PASS",
            "scan_after": "PASS" if not self.findings_after else "BLOCKED",
        }
        payload["evidence_sha256"] = sha256_bytes(canonical_json_bytes(payload))
        return payload


def verify_evidence_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate a stored record before it is shown in the A-side dashboard."""
    if payload.get("schema") != REDACTION_EVIDENCE_SCHEMA:
        raise IntegrityError("privacy redaction evidence schema is invalid")
    if not _ID_RE.fullmatch(str(payload.get("evidence_id", ""))):
        raise IntegrityError("privacy redaction evidence id is invalid")
    supplied = payload.get("evidence_sha256")
    if not _SHA_RE.fullmatch(str(supplied or "")):
        raise IntegrityError("privacy redaction evidence hash is invalid")
    unsigned = dict(payload)
    unsigned.pop("evidence_sha256", None)
    if sha256_bytes(canonical_json_bytes(unsigned)) != supplied:
        raise IntegrityError("privacy redaction evidence hash mismatch")
    sanitized = payload.get("sanitized_text")
    if not isinstance(sanitized, str):
        raise IntegrityError("privacy redaction evidence text is invalid")
    if sha256_bytes(sanitized.encode("utf-8")) != payload.get("sanitized_text_sha256"):
        raise IntegrityError("privacy redaction sanitized text hash mismatch")
    if payload.get("disposition") not in {AUTO_CLEAR, PRIVACY_REVIEW_REQUIRED}:
        raise IntegrityError("privacy redaction disposition is invalid")
    return payload


class PrivacyEvidenceStore:
    """Content-addressed redaction records and an append-only hold timeline."""

    def __init__(self, case_dir: Path | str):
        self.case_dir = Path(case_dir).resolve()
        self.root = self.case_dir / "privacy_redactions"
        self.timeline_path = self.case_dir / "privacy_timeline.jsonl"

    def evidence_path(self, evidence_id: str) -> Path:
        if not _ID_RE.fullmatch(evidence_id):
            raise IntegrityError("privacy redaction evidence id is invalid")
        return self.root / f"{evidence_id}.json"

    def persist(self, evidence: PrivacyRedactionEvidence) -> dict[str, Any]:
        if self.root.is_symlink():
            raise IntegrityError("privacy redaction root must not be a symlink")
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            self.root.resolve(strict=True).relative_to(self.case_dir)
        except (OSError, ValueError) as exc:
            raise IntegrityError("privacy redaction root escapes the case") from exc
        payload = evidence.as_dict()
        path = self.evidence_path(evidence.evidence_id)
        try:
            write_json_exclusive(path, payload)
        except StorageConflict:
            try:
                existing = json.loads(path.read_text(encoding="utf-8"))
            except Exception as exc:
                raise IntegrityError("privacy redaction evidence is corrupt") from exc
            if existing != payload:
                raise IntegrityError("privacy redaction evidence is not immutable")
        if evidence.disposition == PRIVACY_REVIEW_REQUIRED:
            self._append_hold_event(payload)
        return payload

    def persist_many(
        self, evidence_rows: Iterable[PrivacyRedactionEvidence]
    ) -> tuple[dict[str, Any], ...]:
        return tuple(self.persist(row) for row in evidence_rows)

    def load(self, evidence_id: str) -> dict[str, Any]:
        path = self.evidence_path(evidence_id)
        if path.is_symlink() or not path.is_file():
            raise IntegrityError("privacy redaction evidence is missing")
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise IntegrityError("privacy redaction evidence is corrupt") from exc
        if not isinstance(payload, dict):
            raise IntegrityError("privacy redaction evidence is corrupt")
        return verify_evidence_payload(payload)

    def list(self) -> tuple[dict[str, Any], ...]:
        if not self.root.is_dir() or self.root.is_symlink():
            return ()
        rows = []
        for path in sorted(self.root.glob("redaction_*.json")):
            if path.is_symlink():
                continue
            rows.append(self.load(path.stem))
        rows.sort(key=lambda row: row["created_at"], reverse=True)
        return tuple(rows)

    def _append_hold_event(self, evidence: dict[str, Any]) -> None:
        event_material = {
            "event_type": "privacy_redaction_hold",
            "case_id": evidence["case_id"],
            "case_revision": evidence["source_revision"],
            "stage": evidence["stage"],
            "evidence_id": evidence["evidence_id"],
            "evidence_sha256": evidence["evidence_sha256"],
            "rules_version": evidence["rules_version"],
            "categories": sorted(set(evidence["findings_before"])),
            "reason_codes": sorted(set(evidence["reason_codes"])),
            "disposition": PRIVACY_REVIEW_REQUIRED,
            "fail_closed": True,
            "outbound_bundle_created": False,
            "provider_dispatched": False,
        }
        event_id = "privacy_event_" + sha256_bytes(
            canonical_json_bytes(event_material)
        ).removeprefix("sha256:")
        event = {
            "schema": PRIVACY_TIMELINE_SCHEMA,
            "event_id": event_id,
            "timestamp": evidence["created_at"],
            **event_material,
        }
        self.timeline_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.timeline_path.is_symlink():
            raise IntegrityError("privacy timeline must not be a symlink")
        lock_path = self.case_dir / ".privacy_timeline.lock"
        with bounded_file_lock(lock_path):
            if self.timeline_path.is_file():
                for line in self.timeline_path.read_text(encoding="utf-8").splitlines():
                    try:
                        if json.loads(line).get("event_id") == event_id:
                            return
                    except (json.JSONDecodeError, AttributeError) as exc:
                        raise IntegrityError("privacy timeline is corrupt") from exc
            atomic_append_text(
                self.timeline_path,
                canonical_json_bytes(event).decode("utf-8") + "\n",
            )
