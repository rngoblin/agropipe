"""Authenticated operator views and commands for exact outbound bundles."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from llm_execution import build_request
from server_boundary.bundle import (
    PRIVACY_POLICY_VERSION,
    OutboundBundleStore,
    verify_clearance,
)
from server_boundary.contracts import PrivacyClearanceRecordV1
from server_boundary.errors import IntegrityError, PrivacyError
from server_boundary.privacy import (
    IMAGE_SANITIZER_VERSION,
    JSON_SANITIZER_VERSION,
    TEXT_SANITIZER_VERSION,
    verify_sanitized_artifact,
    verify_sanitized_media,
)
from server_boundary.privacy_evidence import PrivacyEvidenceStore
from state_atomicity import canonical_json_bytes, recovery_snapshot_lock, sha256_bytes

from dashboard.audit import AuditIntegrityError, AuditLog, AuditWriteError
from dashboard.services import CommandError, load_operator_metadata


_CASE_ID_RE = re.compile(r"^[^/\\]+$")
_BUNDLE_ID_RE = re.compile(r"^[0-9a-f]{64}$")
_EVIDENCE_ID_RE = re.compile(r"^redaction_[0-9a-f]{64}$")


@dataclass(frozen=True)
class PrivacyRedactionView:
    case_id: str
    classification: str
    evidence_id: str
    evidence_sha256: str
    stage: str
    role: str
    created_at: datetime | None
    source_revision: str
    current_source_revision: str | None
    rules_version: str
    disposition: str
    scan_before: str
    scan_after: str
    findings_before: tuple[str, ...]
    findings_after: tuple[str, ...]
    reason_codes: tuple[str, ...]
    sanitized_text: str
    sanitized_text_sha256: str
    redacted_spans: tuple[dict[str, Any], ...]

    @property
    def stale(self) -> bool:
        return bool(
            self.current_source_revision
            and self.current_source_revision != self.source_revision
        )


@dataclass(frozen=True)
class PrivacyBundleView:
    case_id: str
    classification: str
    bundle_id: str
    bundle_sha256: str
    stage: str
    created_at: datetime | None
    source_revision_hash: str | None
    current_source_revision_hash: str | None
    policy_version: str | None
    media_count: int
    automated_gate: str
    automated_findings: tuple[dict[str, str], ...]
    clearance_state: str
    clearance_id: str | None
    clearance_review_type: str | None
    clearance_actor: str | None
    cleared_at: datetime | None
    state_token: str
    artifacts: tuple[dict[str, Any], ...]
    media: tuple[dict[str, Any], ...]

    @property
    def can_approve(self) -> bool:
        return self.clearance_state == "NEEDS_REVIEW"


@dataclass(frozen=True)
class PrivacyClearanceResult:
    action_id: str
    clearance_id: str
    review_type: str
    idempotent: bool
    audit_incomplete: bool = False


class PrivacyBundleService:
    """Read prepared bundles and create exact durable human clearances."""

    def __init__(self, cases_root: Path, audit: AuditLog):
        self.cases_root = Path(cases_root)
        self.audit = audit

    @staticmethod
    def full_hash(bundle_id: str) -> str:
        if not _BUNDLE_ID_RE.fullmatch(bundle_id):
            raise CommandError("not_found", "Privacy bundle не найден.", 404)
        return "sha256:" + bundle_id

    def case_dir(self, case_id: str) -> Path:
        if (
            not case_id
            or case_id in {".", ".."}
            or case_id.startswith(("_", "."))
            or not _CASE_ID_RE.fullmatch(case_id)
        ):
            raise CommandError("not_found", "Кейс не найден.", 404)
        root = self.cases_root.resolve()
        candidate = self.cases_root / case_id
        if candidate.is_symlink():
            raise CommandError("not_found", "Кейс не найден.", 404)
        try:
            resolved = candidate.resolve(strict=True)
            resolved.relative_to(root)
        except (OSError, ValueError) as exc:
            raise CommandError("not_found", "Кейс не найден.", 404) from exc
        if not resolved.is_dir():
            raise CommandError("not_found", "Кейс не найден.", 404)
        return resolved

    @staticmethod
    def _classification(case_dir: Path) -> str:
        try:
            metadata = load_operator_metadata(case_dir)
            return metadata["classification"] if metadata else "unclassified"
        except Exception:
            return "corrupt"

    @staticmethod
    def _invalid_view(case_id: str, classification: str, bundle_id: str) -> PrivacyBundleView:
        reference = bundle_id if _BUNDLE_ID_RE.fullmatch(bundle_id) else "invalid"
        state_token = sha256_bytes(canonical_json_bytes({
            "case_id": case_id,
            "bundle_id": reference,
            "state": "INVALID",
        }))
        return PrivacyBundleView(
            case_id=case_id,
            classification=classification,
            bundle_id=reference,
            bundle_sha256=("sha256:" + reference) if reference != "invalid" else "invalid",
            stage="unknown",
            created_at=None,
            source_revision_hash=None,
            current_source_revision_hash=None,
            policy_version=None,
            media_count=0,
            automated_gate="blocked",
            automated_findings=({
                "code": "invalid_bundle",
                "label": "Bundle не прошёл проверку целостности.",
            },),
            clearance_state="INVALID",
            clearance_id=None,
            clearance_review_type=None,
            clearance_actor=None,
            cleared_at=None,
            state_token=state_token,
            artifacts=(),
            media=(),
        )

    @staticmethod
    def _current_source_revision(case_dir: Path, stage: str) -> str | None:
        try:
            return build_request(stage, case_dir).case_revision
        except Exception:
            return None

    @staticmethod
    def _verify_sanitizer_versions(bundle) -> None:
        for artifact in bundle.input_artifacts:
            expected = (
                TEXT_SANITIZER_VERSION
                if artifact.role in {"intake", "transcript"}
                else JSON_SANITIZER_VERSION
            )
            if artifact.sanitizer_version != expected:
                raise PrivacyError("unsupported artifact sanitizer version")
        if any(
            item.sanitizer_version != IMAGE_SANITIZER_VERSION
            for item in bundle.ordered_media
        ):
            raise PrivacyError("unsupported media sanitizer version")

    def inspect(self, case_id: str, bundle_id: str) -> PrivacyBundleView:
        case_dir = self.case_dir(case_id)
        classification = self._classification(case_dir)
        bundle_hash = self.full_hash(bundle_id)
        store = OutboundBundleStore(case_dir)
        directory = store.bundle_dir(bundle_hash)
        if not directory.exists():
            raise CommandError("not_found", "Privacy bundle не найден.", 404)
        try:
            bundle = store.load(bundle_hash)
        except (IntegrityError, PrivacyError, OSError, ValueError):
            return self._invalid_view(case_id, classification, bundle_id)

        findings: list[dict[str, str]] = []
        artifact_rows: list[dict[str, Any]] = []
        media_rows: list[dict[str, Any]] = []
        gate = "clean"
        try:
            self._verify_sanitizer_versions(bundle)
            for artifact in bundle.input_artifacts:
                content = verify_sanitized_artifact(artifact)
                if artifact.media_type == "application/json":
                    content_text = json.dumps(
                        json.loads(content.decode("utf-8")),
                        ensure_ascii=False,
                        indent=2,
                        sort_keys=True,
                    )
                else:
                    content_text = content.decode("utf-8")
                artifact_rows.append({
                    "position": artifact.position,
                    "role": artifact.role,
                    "media_type": artifact.media_type,
                    "size_bytes": artifact.size_bytes,
                    "sha256": artifact.sha256,
                    "sanitizer_version": artifact.sanitizer_version,
                    "content": content_text,
                })
            for media in bundle.ordered_media:
                verify_sanitized_media(media)
                media_rows.append({
                    "position": media.position,
                    "slot": media.slot.value,
                    "media_type": media.media_type,
                    "size_bytes": media.size_bytes,
                    "sha256": media.sha256,
                    "width": media.width,
                    "height": media.height,
                    "sanitizer_version": media.sanitizer_version,
                })
            findings.append({
                "code": "automated_privacy_checks_passed",
                "label": "Автоматические privacy-проверки пройдены.",
            })
            if bundle.ordered_media:
                gate = "warning"
                findings.append({
                    "code": "human_media_review_required",
                    "label": "Для изображений требуется визуальная проверка оператором.",
                })
        except PrivacyError:
            gate = "blocked"
            findings = ({
                "code": "automated_privacy_block",
                "label": "Автоматическая privacy-проверка заблокировала bundle.",
            },)
            artifact_rows = []
            media_rows = []
        except (IntegrityError, UnicodeDecodeError, json.JSONDecodeError, OSError, ValueError):
            return self._invalid_view(case_id, classification, bundle_id)

        current_revision = self._current_source_revision(case_dir, bundle.manifest.stage.value)
        source_is_current = current_revision == bundle.manifest.source_revision_hash
        clearance: PrivacyClearanceRecordV1 | None = None
        clearance_invalid = False
        clearance_path = store.bundle_dir(bundle_hash) / "privacy_clearance.json"
        if clearance_path.exists():
            try:
                clearance = store.load_clearance(bundle_hash)
                verify_clearance(bundle, clearance)
            except (IntegrityError, PrivacyError, OSError, ValueError):
                clearance_invalid = True

        if gate == "blocked":
            clearance_state = "BLOCKED"
        elif clearance_invalid:
            clearance_state = "INVALID"
        elif not source_is_current:
            clearance_state = "STALE"
        elif clearance is not None:
            clearance_state = "CLEARED"
        else:
            clearance_state = "NEEDS_REVIEW"

        state_token = sha256_bytes(canonical_json_bytes({
            "bundle_sha256": bundle.manifest.bundle_sha256,
            "policy_version": bundle.manifest.privacy_policy_version,
            "source_revision_hash": bundle.manifest.source_revision_hash,
            "current_source_revision_hash": current_revision,
            "text_artifact_hashes": bundle.manifest.text_artifact_hashes,
            "media_hashes": bundle.manifest.media_hashes,
            "automated_gate": gate,
        }))
        return PrivacyBundleView(
            case_id=case_id,
            classification=classification,
            bundle_id=bundle_id,
            bundle_sha256=bundle.manifest.bundle_sha256,
            stage=bundle.manifest.stage.value,
            created_at=bundle.manifest.created_at,
            source_revision_hash=bundle.manifest.source_revision_hash,
            current_source_revision_hash=current_revision,
            policy_version=bundle.manifest.privacy_policy_version,
            media_count=len(bundle.ordered_media),
            automated_gate=gate,
            automated_findings=tuple(findings),
            clearance_state=clearance_state,
            clearance_id=clearance.clearance_id if clearance else None,
            clearance_review_type=clearance.review_type if clearance else None,
            clearance_actor=clearance.actor if clearance else None,
            cleared_at=clearance.cleared_at if clearance else None,
            state_token=state_token,
            artifacts=tuple(artifact_rows),
            media=tuple(media_rows),
        )

    def list_bundles(self) -> list[PrivacyBundleView]:
        rows: list[PrivacyBundleView] = []
        if not self.cases_root.is_dir():
            return rows
        for candidate in sorted(self.cases_root.iterdir(), key=lambda item: item.name):
            if (
                not candidate.is_dir()
                or candidate.is_symlink()
                or candidate.name.startswith(("_", "."))
                or not _CASE_ID_RE.fullmatch(candidate.name)
            ):
                continue
            root = candidate / "remote_bundles"
            if not root.is_dir() or root.is_symlink():
                continue
            for directory in sorted(root.iterdir(), key=lambda item: item.name):
                if directory.name.startswith(("_", ".")) or not directory.is_dir():
                    continue
                if not _BUNDLE_ID_RE.fullmatch(directory.name) or directory.is_symlink():
                    rows.append(self._invalid_view(
                        candidate.name,
                        self._classification(candidate),
                        directory.name,
                    ))
                    continue
                rows.append(self.inspect(candidate.name, directory.name))
        rows.sort(
            key=lambda row: row.created_at.timestamp() if row.created_at else float("-inf"),
            reverse=True,
        )
        return rows

    def list_case_bundles(self, case_id: str) -> list[PrivacyBundleView]:
        case_dir = self.case_dir(case_id)
        classification = self._classification(case_dir)
        root = case_dir / "remote_bundles"
        if not root.is_dir() or root.is_symlink():
            return []
        rows = []
        for directory in sorted(root.iterdir(), key=lambda item: item.name):
            if directory.name.startswith(("_", ".")) or not directory.is_dir():
                continue
            if not _BUNDLE_ID_RE.fullmatch(directory.name) or directory.is_symlink():
                rows.append(self._invalid_view(
                    case_id, classification, directory.name
                ))
            else:
                rows.append(self.inspect(case_id, directory.name))
        rows.sort(
            key=lambda row: row.created_at.timestamp() if row.created_at else float("-inf"),
            reverse=True,
        )
        return rows

    def inspect_redaction(
        self, case_id: str, evidence_id: str
    ) -> PrivacyRedactionView:
        if not _EVIDENCE_ID_RE.fullmatch(evidence_id):
            raise CommandError("not_found", "Privacy evidence не найден.", 404)
        case_dir = self.case_dir(case_id)
        try:
            payload = PrivacyEvidenceStore(case_dir).load(evidence_id)
            if payload["case_id"] != case_id:
                raise IntegrityError("privacy evidence case binding mismatch")
            created_at = datetime.fromisoformat(payload["created_at"])
        except (IntegrityError, OSError, ValueError, KeyError) as exc:
            raise CommandError(
                "privacy_evidence_invalid",
                "Privacy evidence не прошёл проверку целостности.",
                409,
            ) from exc
        current = self._current_source_revision(case_dir, payload["stage"])
        return PrivacyRedactionView(
            case_id=case_id,
            classification=self._classification(case_dir),
            evidence_id=evidence_id,
            evidence_sha256=payload["evidence_sha256"],
            stage=payload["stage"],
            role=payload["role"],
            created_at=created_at,
            source_revision=payload["source_revision"],
            current_source_revision=current,
            rules_version=payload["rules_version"],
            disposition=payload["disposition"],
            scan_before=payload["scan_before"],
            scan_after=payload["scan_after"],
            findings_before=tuple(payload["findings_before"]),
            findings_after=tuple(payload["findings_after"]),
            reason_codes=tuple(payload["reason_codes"]),
            sanitized_text=payload["sanitized_text"],
            sanitized_text_sha256=payload["sanitized_text_sha256"],
            redacted_spans=tuple(payload["redacted_spans"]),
        )

    def list_case_redactions(self, case_id: str) -> list[PrivacyRedactionView]:
        case_dir = self.case_dir(case_id)
        rows = []
        for payload in PrivacyEvidenceStore(case_dir).list():
            rows.append(self.inspect_redaction(case_id, payload["evidence_id"]))
        return rows

    def list_redactions(self) -> list[PrivacyRedactionView]:
        rows: list[PrivacyRedactionView] = []
        if not self.cases_root.is_dir():
            return rows
        for candidate in sorted(self.cases_root.iterdir(), key=lambda item: item.name):
            if (
                not candidate.is_dir()
                or candidate.is_symlink()
                or candidate.name.startswith(("_", "."))
                or not _CASE_ID_RE.fullmatch(candidate.name)
            ):
                continue
            rows.extend(self.list_case_redactions(candidate.name))
        rows.sort(
            key=lambda row: row.created_at.timestamp() if row.created_at else float("-inf"),
            reverse=True,
        )
        return rows

    def media_bytes(self, case_id: str, bundle_id: str, position: int) -> tuple[bytes, str]:
        view = self.inspect(case_id, bundle_id)
        if view.clearance_state in {"INVALID", "BLOCKED"}:
            raise CommandError(
                "privacy_bundle_unavailable",
                "Media preview заблокирован проверкой bundle.",
                409,
            )
        bundle = OutboundBundleStore(self.case_dir(case_id)).load(
            self.full_hash(bundle_id)
        )
        selected = next(
            (item for item in bundle.ordered_media if item.position == position),
            None,
        )
        if selected is None:
            raise CommandError("not_found", "Media preview не найден.", 404)
        return verify_sanitized_media(selected), selected.media_type

    def _audit_failure(
        self,
        *,
        action_id: str,
        operator: str,
        case_id: str,
        bundle_hash: str,
        old_state: str | None,
        code: str,
        details: dict[str, Any],
    ) -> None:
        try:
            self.audit.append(
                action_id=action_id,
                operator=operator,
                action="approve_privacy_clearance",
                result="failed_before_mutation",
                case_id=case_id,
                target_id=bundle_hash,
                old_state=old_state,
                new_state=old_state,
                artifact_hash=bundle_hash,
                message_code=code,
                details=details,
            )
        except Exception:
            pass

    def approve(
        self,
        *,
        operator: str,
        case_id: str,
        bundle_id: str,
        expected_bundle_sha256: str,
        expected_policy_version: str,
        expected_state_token: str,
    ) -> PrivacyClearanceResult:
        with recovery_snapshot_lock(self.cases_root.parent, exclusive=False):
            return self._approve_locked(
                operator=operator,
                case_id=case_id,
                bundle_id=bundle_id,
                expected_bundle_sha256=expected_bundle_sha256,
                expected_policy_version=expected_policy_version,
                expected_state_token=expected_state_token,
            )

    def _approve_locked(
        self,
        *,
        operator: str,
        case_id: str,
        bundle_id: str,
        expected_bundle_sha256: str,
        expected_policy_version: str,
        expected_state_token: str,
    ) -> PrivacyClearanceResult:
        bundle_hash = self.full_hash(bundle_id)
        case_dir = self.case_dir(case_id)
        details = {
            "bundle_sha256": bundle_hash,
            "policy_version": expected_policy_version,
            "review_type": "human-reviewed",
        }
        try:
            action_id = self.audit.start(
                operator=operator,
                action="approve_privacy_clearance",
                case_id=case_id,
                target_id=bundle_hash,
                artifact_hash=bundle_hash,
                details=details,
            )
        except (AuditIntegrityError, AuditWriteError, OSError) as exc:
            raise CommandError(
                "audit_unavailable",
                "Privacy clearance заблокирован: audit trail недоступен.",
                503,
            ) from exc

        old_state: str | None = None
        mutated = False
        try:
            if expected_bundle_sha256 != bundle_hash:
                raise CommandError(
                    "bundle_hash_conflict",
                    "Bundle changed. Review the new version before clearance.",
                    409,
                )
            view = self.inspect(case_id, bundle_id)
            old_state = view.clearance_state
            if view.bundle_sha256 != expected_bundle_sha256:
                raise CommandError(
                    "bundle_hash_conflict",
                    "Bundle changed. Review the new version before clearance.",
                    409,
                )
            if (
                expected_policy_version != PRIVACY_POLICY_VERSION
                or view.policy_version != expected_policy_version
            ):
                raise CommandError(
                    "privacy_policy_conflict",
                    "Privacy policy changed. Review the new version before clearance.",
                    409,
                )
            if view.state_token != expected_state_token or view.clearance_state == "STALE":
                raise CommandError(
                    "stale_bundle",
                    "Bundle changed. Review the new version before clearance.",
                    409,
                )
            if view.clearance_state == "BLOCKED":
                raise CommandError(
                    "privacy_gate_blocked",
                    "Automated privacy gate blocked this bundle.",
                    422,
                )
            if view.clearance_state == "INVALID":
                raise CommandError(
                    "invalid_bundle",
                    "Bundle integrity validation failed.",
                    409,
                )
            if view.clearance_state == "CLEARED" and view.clearance_review_type != "human-reviewed":
                raise CommandError(
                    "clearance_type_conflict",
                    "Bundle already has a different clearance type.",
                    409,
                )

            store = OutboundBundleStore(case_dir)
            bundle = store.load(bundle_hash)
            clearance_path = store.bundle_dir(bundle_hash) / "privacy_clearance.json"
            existed = clearance_path.is_file()
            clearance = store.approve(
                bundle,
                actor=operator,
                review_type="human-reviewed",
                note="Approved in authenticated Operator Dashboard.",
            )
            mutated = not existed
            verify_clearance(bundle, clearance)
            if clearance.review_type != "human-reviewed":
                raise CommandError(
                    "clearance_type_conflict",
                    "Human-reviewed clearance was not persisted.",
                    409,
                )
            current = self.inspect(case_id, bundle_id)
            if current.state_token != expected_state_token or current.clearance_state != "CLEARED":
                try:
                    self.audit.append(
                        action_id=action_id,
                        operator=operator,
                        action="approve_privacy_clearance",
                        result="completed",
                        case_id=case_id,
                        target_id=bundle_hash,
                        old_revision=view.source_revision_hash,
                        new_revision=current.current_source_revision_hash,
                        old_state=old_state,
                        new_state=current.clearance_state,
                        artifact_hash=bundle_hash,
                        message_code="privacy_clearance_stale_after_write",
                        details=details,
                    )
                except Exception:
                    return PrivacyClearanceResult(
                        action_id=action_id,
                        clearance_id=clearance.clearance_id,
                        review_type=clearance.review_type,
                        idempotent=existed,
                        audit_incomplete=True,
                    )
                raise CommandError(
                    "stale_bundle",
                    "Bundle changed. Review the new version before clearance.",
                    409,
                )
            try:
                self.audit.append(
                    action_id=action_id,
                    operator=operator,
                    action="approve_privacy_clearance",
                    result="completed",
                    case_id=case_id,
                    target_id=bundle_hash,
                    old_revision=view.source_revision_hash,
                    new_revision=current.source_revision_hash,
                    old_state=old_state,
                    new_state="CLEARED",
                    artifact_hash=bundle_hash,
                    message_code=(
                        "privacy_clearance_exists"
                        if existed
                        else "privacy_clearance_created"
                    ),
                    details=details,
                )
            except Exception:
                return PrivacyClearanceResult(
                    action_id=action_id,
                    clearance_id=clearance.clearance_id,
                    review_type=clearance.review_type,
                    idempotent=existed,
                    audit_incomplete=True,
                )
            return PrivacyClearanceResult(
                action_id=action_id,
                clearance_id=clearance.clearance_id,
                review_type=clearance.review_type,
                idempotent=existed,
            )
        except CommandError as exc:
            if not mutated:
                self._audit_failure(
                    action_id=action_id,
                    operator=operator,
                    case_id=case_id,
                    bundle_hash=bundle_hash,
                    old_state=old_state,
                    code=exc.code,
                    details=details,
                )
            raise
        except (IntegrityError, PrivacyError, OSError, ValueError) as exc:
            if not mutated:
                self._audit_failure(
                    action_id=action_id,
                    operator=operator,
                    case_id=case_id,
                    bundle_hash=bundle_hash,
                    old_state=old_state,
                    code="privacy_clearance_rejected",
                    details=details,
                )
            raise CommandError(
                "privacy_clearance_rejected",
                "Privacy clearance rejected by server-side validation.",
                409,
            ) from exc
