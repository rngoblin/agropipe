"""Validated operator commands over the existing filesystem contracts."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import case_state
import outbound
import webhook_ingress
from artifact_contracts import ArtifactContractError
from dashboard.audit import AuditIntegrityError, AuditLog, AuditWriteError
from dashboard.lifecycle import derive_case_lifecycle, read_max_recipient
from state_atomicity import (
    AtomicStateError,
    AtomicWriteConflict,
    atomic_write_json,
    canonical_json_bytes,
    recovery_snapshot_lock,
    sha256_bytes,
    sha256_file,
)


OPERATOR_METADATA_SCHEMA = case_state.OPERATOR_METADATA_SCHEMA
OPERATOR_METADATA_FILENAME = case_state.OPERATOR_METADATA_FILENAME
CASE_ID_RE = re.compile(r"^[^/\\]+$")
OBSERVED_STATE_FILES = (
    "intake.md",
    "extraction.json",
    "geo.json",
    "weather.json",
    "score.json",
    "cropcalc.json",
    "reasoning.json",
    "case.json",
    "publication.json",
    "APPROVED",
    "SEND_REQUESTED",
    "SENDING",
    "SENT",
    "STUCK",
    "NEEDS_REVIEW",
    "PRIVACY_REVIEW_REQUIRED",
    ".CASE_MUTATION.json",
    OPERATOR_METADATA_FILENAME,
    case_state.OPERATOR_STATE_FILENAME,
    case_state.DELETION_INTENT_FILENAME,
    outbound.PRIVACY_REVIEWED_FILENAME,
    "AUTO_CLASSIFIED_TEST_OWNER.json",
    "owner_workflow.json",
    "QUALITY_GATE.json",
    "NOTIFIED_AWAITING_APPROVAL",
)


class CommandError(RuntimeError):
    def __init__(self, code: str, message: str, status_code: int = 422):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        if status_code == 404:
            self.outcome = "NOT_FOUND"
        elif code in {"stale_case_state", "conflict", "STATE_CONFLICT"}:
            self.outcome = "STALE" if "stale" in code else "STATE_CONFLICT"
        elif "policy" in code.lower() or code in {"test_send_blocked"}:
            self.outcome = "POLICY_BLOCKED"
        elif "audit" in code.lower():
            self.outcome = "AUDIT_REQUIRED"
        else:
            self.outcome = "INVALID"


@dataclass(frozen=True)
class CaseObservation:
    case_id: str
    state: str
    state_token: str
    revision: str | None
    artifact: str | None
    artifact_sha256: str | None
    classification: str
    operator_state: str
    technical_stage: str


@dataclass(frozen=True)
class CommandResult:
    action_id: str
    code: str
    state: str
    revision: str | None
    idempotent: bool = False
    audit_incomplete: bool = False
    outcome: str = "SUCCESS"


@dataclass(frozen=True)
class IngressCommandResult:
    action_id: str
    code: str
    state: str
    retry_count: int
    audit_incomplete: bool = False


def validate_operator_metadata(
    payload: dict[str, Any], source: str = "<memory>"
) -> dict[str, Any]:
    return case_state.validate_operator_metadata_payload(payload, source)


def load_operator_metadata(case_dir: Path) -> dict[str, Any] | None:
    path = case_dir / OPERATOR_METADATA_FILENAME
    if not path.is_file():
        return None
    return case_state.load_operator_metadata(path)


def _workflow_state(case_dir: Path) -> str:
    for marker, state in (
        ("SENT", "sent"),
        ("STUCK", "stuck"),
        ("SENDING", "sending"),
        ("SEND_REQUESTED", "send_requested"),
        ("APPROVED", "approved"),
    ):
        if (case_dir / marker).is_file():
            return state
    if (case_dir / "publication.json").is_file():
        return "report_ready"
    if (case_dir / "reasoning.json").is_file():
        return "reasoning_ready"
    if (case_dir / "extraction.json").is_file():
        return "extraction_ready"
    return "intake"


def _state_token(case_dir: Path) -> str:
    rows = []
    for name in OBSERVED_STATE_FILES:
        path = case_dir / name
        rows.append({"name": name, "sha256": sha256_file(path) if path.is_file() else None})
    for directory_name in (
        case_state.APPROVAL_HISTORY_DIRNAME,
        case_state.DELIVERY_HISTORY_DIRNAME,
        case_state.OPERATOR_NOTES_DIRNAME,
    ):
        directory = case_dir / directory_name
        if not directory.is_dir():
            continue
        for path in sorted(candidate for candidate in directory.rglob("*") if candidate.is_file()):
            rows.append({
                "name": path.relative_to(case_dir).as_posix(),
                "sha256": sha256_file(path),
            })
    remote_root = case_dir / "remote_bundles"
    if remote_root.is_dir():
        for path in sorted(remote_root.rglob("*.json")):
            if path.is_file() and not path.is_symlink():
                rows.append({
                    "name": path.relative_to(case_dir).as_posix(),
                    "sha256": sha256_file(path),
                })
    return sha256_bytes(canonical_json_bytes(rows))


def observe_case(case_dir: Path) -> CaseObservation:
    try:
        metadata = load_operator_metadata(case_dir)
        classification = metadata["classification"] if metadata else "unclassified"
    except Exception:
        classification = "corrupt"
    revision = artifact = artifact_sha256 = None
    try:
        binding = case_state.current_case_binding(case_dir)
    except Exception:
        binding = None
    if binding:
        revision = binding["case_revision"]
        artifact = binding["artifact"]
        artifact_sha256 = binding["artifact_sha256"]
    lifecycle = derive_case_lifecycle(case_dir)
    return CaseObservation(
        case_id=case_dir.name,
        state=_workflow_state(case_dir),
        state_token=_state_token(case_dir),
        revision=revision,
        artifact=artifact,
        artifact_sha256=artifact_sha256,
        classification=classification,
        operator_state=lifecycle.operator_state,
        technical_stage=lifecycle.technical_stage,
    )


class CaseCommandService:
    def __init__(
        self,
        cases_root: Path,
        audit: AuditLog,
        *,
        trusted_admin_operator: str | None = None,
        trusted_owner_max_user_id: int | None = None,
    ):
        self.cases_root = Path(cases_root)
        self.audit = audit
        self.trusted_admin_operator = trusted_admin_operator
        self.trusted_owner_max_user_id = trusted_owner_max_user_id
        self.deletion_fault_hook: Callable[[str, Path], None] | None = None

    def _test_owner_binding(self, case_dir: Path, operator: str) -> str:
        if (
            not self.trusted_admin_operator
            or operator != self.trusted_admin_operator
        ):
            raise CommandError(
                "POLICY_BLOCKED",
                "TEST delivery требует authenticated configured operator.",
            )
        recipient = read_max_recipient(case_dir / "intake.md")
        if (
            recipient is None
            or self.trusted_owner_max_user_id is None
            or recipient != self.trusted_owner_max_user_id
        ):
            raise CommandError(
                "POLICY_BLOCKED",
                "Originating TEST chat не совпадает с configured owner.",
            )
        return f"max_user_id:{recipient}"

    def case_dir(self, case_id: str) -> Path:
        if (
            not case_id
            or case_id in {".", ".."}
            or case_id.startswith(("_", "."))
            or not CASE_ID_RE.fullmatch(case_id)
        ):
            raise CommandError("not_found", "Кейс не найден.", 404)
        case_dir = self.cases_root / case_id
        if not case_dir.is_dir():
            raise CommandError("not_found", "Кейс не найден.", 404)
        return case_dir

    def _finish_failure(
        self,
        action_id: str,
        operator: str,
        action: str,
        observation: CaseObservation,
        code: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.audit.append(
            action_id=action_id,
            operator=operator,
            action=action,
            result="failed_before_mutation",
            case_id=observation.case_id,
            old_revision=observation.revision,
            old_state=observation.state,
            new_revision=observation.revision,
            new_state=observation.state,
            artifact_hash=observation.artifact_sha256,
            message_code=code,
            details=details,
        )

    def _run_case_action(
        self,
        *,
        operator: str,
        action: str,
        case_id: str,
        expected_state_token: str,
        operation: Callable[[Path, CaseObservation, str], tuple[str, bool]],
        audit_details: dict[str, Any] | None = None,
    ) -> CommandResult:
        with recovery_snapshot_lock(self.cases_root.parent, exclusive=False):
            return self._run_case_action_locked(
                operator=operator,
                action=action,
                case_id=case_id,
                expected_state_token=expected_state_token,
                operation=operation,
                audit_details=audit_details,
            )

    def _run_case_action_locked(
        self,
        *,
        operator: str,
        action: str,
        case_id: str,
        expected_state_token: str,
        operation: Callable[[Path, CaseObservation, str], tuple[str, bool]],
        audit_details: dict[str, Any] | None = None,
    ) -> CommandResult:
        case_dir = self.case_dir(case_id)
        before = observe_case(case_dir)
        try:
            action_id = self.audit.start(
                operator=operator,
                action=action,
                case_id=case_id,
                old_revision=before.revision,
                old_state=before.state,
                artifact_hash=before.artifact_sha256,
                details=audit_details,
            )
        except (AuditIntegrityError, AuditWriteError, AtomicStateError, OSError) as exc:
            raise CommandError(
                "audit_unavailable",
                "Действие заблокировано: audit trail недоступен.",
                503,
            ) from exc
        if before.state_token != expected_state_token:
            self._finish_failure(
                action_id,
                operator,
                action,
                before,
                "stale_case_state",
                audit_details,
            )
            raise CommandError(
                "conflict",
                "Кейс изменился. Обновите страницу перед продолжением.",
                409,
            )
        try:
            code, idempotent = operation(case_dir, before, action_id)
            after = observe_case(case_dir)
            try:
                self.audit.append(
                    action_id=action_id,
                    operator=operator,
                    action=action,
                    result="completed",
                    case_id=case_id,
                    old_revision=before.revision,
                    old_state=before.state,
                    new_revision=after.revision,
                    new_state=after.state,
                    artifact_hash=after.artifact_sha256,
                    message_code=code,
                    details=audit_details,
                )
            except Exception:
                return CommandResult(
                    action_id=action_id,
                    code="STATE_CHANGED_AUDIT_COMPLETION_FAILED",
                    state=after.state,
                    revision=after.revision,
                    idempotent=idempotent,
                    audit_incomplete=True,
                )
            return CommandResult(
                action_id=action_id,
                code=code,
                state=after.state,
                revision=after.revision,
                idempotent=idempotent,
            )
        except CommandError as exc:
            after = observe_case(case_dir)
            if after.state_token != before.state_token:
                try:
                    self.audit.append(
                        action_id=action_id,
                        operator=operator,
                        action=action,
                        result="state_changed_audit_incomplete",
                        case_id=case_id,
                        old_revision=before.revision,
                        old_state=before.state,
                        new_revision=after.revision,
                        new_state=after.state,
                        artifact_hash=after.artifact_sha256,
                        message_code=exc.code,
                        details=audit_details,
                    )
                except Exception:
                    pass
                return CommandResult(
                    action_id=action_id,
                    code="STATE_CHANGED_AUDIT_COMPLETION_FAILED",
                    state=after.state,
                    revision=after.revision,
                    audit_incomplete=True,
                )
            self._finish_failure(
                action_id, operator, action, before, exc.code, audit_details
            )
            raise
        except (ArtifactContractError, AtomicStateError, OSError, ValueError) as exc:
            code = "state_invariant_violation"
            if isinstance(exc, AtomicWriteConflict):
                code = "conflict"
            after = observe_case(case_dir)
            if after.state_token != before.state_token:
                try:
                    self.audit.append(
                        action_id=action_id,
                        operator=operator,
                        action=action,
                        result="state_changed_audit_incomplete",
                        case_id=case_id,
                        old_revision=before.revision,
                        old_state=before.state,
                        new_revision=after.revision,
                        new_state=after.state,
                        artifact_hash=after.artifact_sha256,
                        message_code=code,
                    )
                except Exception:
                    pass
                return CommandResult(
                    action_id=action_id,
                    code="STATE_CHANGED_AUDIT_COMPLETION_FAILED",
                    state=after.state,
                    revision=after.revision,
                    audit_incomplete=True,
                )
            self._finish_failure(action_id, operator, action, before, code, audit_details)
            status = 409 if code == "conflict" else 422
            message = (
                "Кейс изменился. Обновите страницу перед продолжением."
                if status == 409
                else "Действие отклонено проверкой состояния."
            )
            raise CommandError(code, message, status) from exc

    @staticmethod
    def _action_evidence(case_dir: Path, action_id: str) -> list[str]:
        evidence = []
        for path in sorted(case_dir.rglob("*.json")):
            if path.is_symlink() or path.stat().st_size > 10 * 1024 * 1024:
                continue
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                continue

            def contains(value: Any) -> bool:
                if isinstance(value, dict):
                    if value.get("operation_action_id") == action_id:
                        return True
                    return any(contains(item) for item in value.values())
                if isinstance(value, list):
                    return any(contains(item) for item in value)
                return False

            if contains(payload):
                evidence.append(path.relative_to(case_dir).as_posix())
        return evidence

    def reconcile_audit_action(
        self,
        *,
        operator: str,
        target_action_id: str,
        case_id: str,
        expected_state_token: str,
    ) -> CommandResult:
        """Close an audit gap from authoritative evidence without rerunning mutation."""
        with recovery_snapshot_lock(self.cases_root.parent, exclusive=False):
            rows, error = self.audit.recent(500)
            if error is not None:
                raise CommandError(
                    "audit_unavailable",
                    "Reconciliation заблокирован: audit trail повреждён.",
                    503,
                )
            existing = next(
                (
                    row
                    for row in rows
                    if row.get("action") == "reconcile_audit_action"
                    and row.get("result") == "completed"
                    and row.get("details", {}).get("reconciles_action_id")
                    == target_action_id
                ),
                None,
            )
            case_dir = self.case_dir(case_id)
            observation = observe_case(case_dir)
            if existing is not None:
                return CommandResult(
                    action_id=existing["action_id"],
                    code="audit_already_reconciled",
                    state=observation.state,
                    revision=observation.revision,
                    idempotent=True,
                )
            unresolved, unresolved_error = self.audit.unresolved_actions()
            if unresolved_error is not None:
                raise CommandError("audit_unavailable", "Audit trail недоступен.", 503)
            started = next(
                (row for row in unresolved if row.get("action_id") == target_action_id),
                None,
            )
            if started is None or started.get("case_id") != case_id:
                raise CommandError(
                    "AUDIT_RECONCILIATION_REQUIRED",
                    "Исходное незавершённое действие не найдено.",
                    409,
                )
            if observation.state_token != expected_state_token:
                raise CommandError(
                    "STATE_CONFLICT",
                    "Состояние кейса изменилось. Reconciliation отменён.",
                    409,
                )
            evidence = self._action_evidence(case_dir, target_action_id)
            if not evidence:
                raise CommandError(
                    "STATE_CONFLICT",
                    "Authoritative state не доказывает результат действия.",
                    409,
                )
            reconciliation_id = "reconcile_" + hashlib.sha256(
                f"{target_action_id}\0{case_id}".encode("utf-8")
            ).hexdigest()[:32]
            self.audit.append(
                action_id=reconciliation_id,
                operator=operator,
                action="reconcile_audit_action",
                result="completed",
                case_id=case_id,
                old_revision=started.get("old_revision"),
                old_state=started.get("old_state"),
                new_revision=observation.revision,
                new_state=observation.state,
                artifact_hash=observation.artifact_sha256,
                message_code="audit_action_reconciled",
                details={
                    "reconciles_action_id": target_action_id,
                    "original_action": started.get("action"),
                    "authoritative_evidence": evidence,
                    "verified_state_token": expected_state_token,
                },
            )
            return CommandResult(
                action_id=reconciliation_id,
                code="audit_action_reconciled",
                state=observation.state,
                revision=observation.revision,
            )

    def classify(
        self,
        *,
        operator: str,
        case_id: str,
        classification: str,
        expected_state_token: str,
    ) -> CommandResult:
        if classification not in {"test", "client"}:
            raise CommandError("validation_error", "Неизвестный тип кейса.")

        def operation(
            case_dir: Path, before: CaseObservation, action_id: str
        ) -> tuple[str, bool]:
            current = load_operator_metadata(case_dir)
            if current and current["classification"] == classification:
                return "classification_unchanged", True
            if current and (case_dir / "owner_workflow.json").is_file():
                raise CommandError(
                    "POLICY_BLOCKED",
                    "Автоматически назначенный owner TEST тип неизменяем.",
                )
            payload = {
                "schema": OPERATOR_METADATA_SCHEMA,
                "classification": classification,
                "classified_at": case_state.utc_now(),
                "classified_by": operator,
                "operation_action_id": action_id,
            }
            expected_hash = (
                sha256_file(case_dir / OPERATOR_METADATA_FILENAME)
                if (case_dir / OPERATOR_METADATA_FILENAME).is_file()
                else None
            )
            atomic_write_json(
                case_dir / OPERATOR_METADATA_FILENAME,
                payload,
                payload_validator=validate_operator_metadata,
                expected_sha256=expected_hash,
            )
            return "classification_updated", False

        return self._run_case_action(
            operator=operator,
            action="classify_case",
            case_id=case_id,
            expected_state_token=expected_state_token,
            operation=operation,
        )

    def transition_operator_state(
        self,
        *,
        operator: str,
        case_id: str,
        target_state: str,
        expected_operator_state: str,
        expected_state_token: str,
        reason: str,
    ) -> CommandResult:
        action_by_target = {
            "ON_HOLD": "put_case_on_hold",
            "ARCHIVED": "archive_case",
            "ACTIVE": (
                "restore_archived_case"
                if expected_operator_state == "ARCHIVED"
                else "resume_case"
            ),
        }
        action = action_by_target.get(target_state)
        if action is None or expected_operator_state not in case_state.OPERATOR_STATES:
            raise CommandError("INVALID", "Неизвестный переход operator state.")
        if not reason.strip() or len(reason.strip()) > 500:
            raise CommandError("INVALID", "Укажите причину длиной до 500 символов.")

        def operation(
            case_dir: Path, before: CaseObservation, action_id: str
        ) -> tuple[str, bool]:
            if before.operator_state != expected_operator_state:
                raise CommandError(
                    "STATE_CONFLICT",
                    "Operator state изменился. Обновите страницу.",
                    409,
                )
            if (case_dir / case_state.MUTATION_FILENAME).is_file():
                raise CommandError(
                    "STATE_CONFLICT", "Активная mutation блокирует переход.", 409
                )
            if target_state == "ARCHIVED" and any(
                (case_dir / name).is_file()
                for name in ("SEND_REQUESTED", "SENDING", "STUCK")
            ):
                raise CommandError(
                    "STATE_CONFLICT",
                    "Активная или неоднозначная доставка блокирует archive.",
                    409,
                )
            if target_state == "ON_HOLD" and (case_dir / "SENDING").is_file():
                raise CommandError(
                    "STATE_CONFLICT", "Начатую доставку нельзя поставить на hold.", 409
                )
            case_state.transition_operator_state(
                case_dir,
                target_state=target_state,
                expected_state=expected_operator_state,
                operator=operator,
                reason=reason,
                operation_action_id=action_id,
            )
            return f"operator_state_{target_state.lower()}", False

        return self._run_case_action(
            operator=operator,
            action=action,
            case_id=case_id,
            expected_state_token=expected_state_token,
            operation=operation,
            audit_details={
                "expected_operator_state": expected_operator_state,
                "target_operator_state": target_state,
            },
        )

    def add_note(
        self,
        *,
        operator: str,
        case_id: str,
        expected_state_token: str,
        note: str,
    ) -> CommandResult:
        if not note.strip() or len(note.strip()) > 2000:
            raise CommandError("INVALID", "Заметка должна содержать до 2000 символов.")

        def operation(
            case_dir: Path, before: CaseObservation, action_id: str
        ) -> tuple[str, bool]:
            case_state.append_operator_note(
                case_dir,
                operator=operator,
                note=note,
                operation_action_id=action_id,
            )
            return "operator_note_added", False

        return self._run_case_action(
            operator=operator,
            action="add_operator_note",
            case_id=case_id,
            expected_state_token=expected_state_token,
            operation=operation,
            audit_details={"note_length": len(note.strip())},
        )

    def clear_privacy_review(
        self,
        *,
        operator: str,
        case_id: str,
        expected_operator_state: str,
        expected_state_token: str,
    ) -> CommandResult:
        def operation(
            case_dir: Path, before: CaseObservation, action_id: str
        ) -> tuple[str, bool]:
            if before.operator_state != expected_operator_state:
                raise CommandError("STATE_CONFLICT", "Кейс изменился.", 409)
            if before.operator_state == "ARCHIVED":
                raise CommandError("POLICY_BLOCKED", "Archived case нельзя review.")
            marker = case_dir / outbound.PRIVACY_REVIEW_MARKER
            if not marker.is_file():
                raise CommandError(
                    "STATE_CONFLICT", "Privacy review marker уже отсутствует.", 409
                )
            outbound.clear_review(
                case_dir,
                operator=operator,
                operation_action_id=action_id,
            )
            return "privacy_review_cleared", False

        return self._run_case_action(
            operator=operator,
            action="clear_case_privacy_review",
            case_id=case_id,
            expected_state_token=expected_state_token,
            operation=operation,
            audit_details={"expected_operator_state": expected_operator_state},
        )

    def retry_quality(self, *, operator,case_id,expected_state_token):
        def operation(case_dir,before,action_id):
            if before.state in {'sent','sending','stuck'} or before.operator_state!='ACTIVE':
                raise CommandError('POLICY_BLOCKED','Delivery or operator state blocks retry.')
            import owner_workflow
            if not (case_dir/'publication.json').is_file():
                raise CommandError('POLICY_BLOCKED','No valid publication checkpoint; explicit processing recovery required. No inference retried.')
            value=owner_workflow.review_case_quality(case_dir)
            return value['status'],True
        return self._run_case_action(operator=operator,action='retry_quality_checkpoint',case_id=case_id,
            expected_state_token=expected_state_token,operation=operation)

    def approve(
        self,
        *,
        operator: str,
        case_id: str,
        expected_state_token: str,
        expected_revision: str,
        expected_artifact_sha256: str,
    ) -> CommandResult:
        def operation(
            case_dir: Path, before: CaseObservation, action_id: str
        ) -> tuple[str, bool]:
            if before.revision != expected_revision or before.artifact_sha256 != expected_artifact_sha256:
                raise CommandError(
                    "conflict",
                    "Кейс изменился. Обновите страницу перед продолжением.",
                    409,
                )
            if before.state in {"sent", "sending", "stuck"}:
                raise CommandError("illegal_state", "На этой стадии одобрение запрещено.")
            if before.operator_state == "ARCHIVED":
                raise CommandError(
                    "POLICY_BLOCKED", "Archived case нельзя одобрить."
                )
            if before.classification != "client":
                raise CommandError(
                    "policy_rejected",
                    "Одобрение доставки разрешено только для CLIENT-кейса.",
                )
            publication = case_state.load_publication(case_dir)
            if publication is None:
                raise CommandError(
                    "publication_missing", "Нет committed publication для одобрения."
                )
            issues = case_state.validate_case_state(case_dir)
            if any(issue.severity in {"CRITICAL", "HIGH"} for issue in issues):
                raise CommandError(
                    "integrity_block", "Сначала устраните ошибки целостности."
                )
            if (case_dir / "NEEDS_REVIEW").is_file() or (
                case_dir / "PRIVACY_REVIEW_REQUIRED"
            ).is_file():
                raise CommandError(
                    "review_block", "Сначала завершите обязательную ручную проверку."
                )
            existed = (case_dir / "APPROVED").is_file()
            case_state.write_approval(
                case_dir,
                expected_revision=expected_revision,
                expected_artifact_sha256=expected_artifact_sha256,
                approved_by=operator,
                delivery_mode="operator_hold",
                operation_action_id=action_id,
            )
            return "approval_exists" if existed else "approved_exact_publication", existed

        return self._run_case_action(
            operator=operator,
            action="approve_exact_publication",
            case_id=case_id,
            expected_state_token=expected_state_token,
            operation=operation,
            audit_details={
                "case_revision": expected_revision,
                "artifact_sha256": expected_artifact_sha256,
            },
        )

    def approve_test_owner(
        self,
        *,
        operator: str,
        case_id: str,
        expected_state_token: str,
        expected_revision: str,
        expected_artifact_sha256: str,
    ) -> CommandResult:
        def operation(
            case_dir: Path, before: CaseObservation, action_id: str
        ) -> tuple[str, bool]:
            if (
                before.revision != expected_revision
                or before.artifact_sha256 != expected_artifact_sha256
            ):
                raise CommandError(
                    "conflict",
                    "Кейс изменился. Обновите страницу перед продолжением.",
                    409,
                )
            if before.classification != "test":
                raise CommandError(
                    "POLICY_BLOCKED", "TEST_OWNER_ONLY требует TEST classification."
                )
            if before.state in {"sent", "sending", "stuck"}:
                raise CommandError("illegal_state", "На этой стадии одобрение запрещено.")
            if before.operator_state != "ACTIVE":
                raise CommandError("POLICY_BLOCKED", "Operator state блокирует approval.")
            destination = self._test_owner_binding(case_dir, operator)
            if case_state.load_publication(case_dir) is None:
                raise CommandError(
                    "publication_missing", "Нет committed publication для одобрения."
                )
            issues = case_state.validate_case_state(case_dir)
            if any(issue.severity in {"CRITICAL", "HIGH"} for issue in issues):
                raise CommandError(
                    "integrity_block", "Сначала устраните ошибки целостности."
                )
            if (case_dir / "NEEDS_REVIEW").is_file() or (
                case_dir / "PRIVACY_REVIEW_REQUIRED"
            ).is_file():
                raise CommandError(
                    "review_block", "Сначала завершите обязательную ручную проверку."
                )
            existed = (case_dir / "APPROVED").is_file()
            case_state.write_test_owner_approval(
                case_dir,
                expected_revision=expected_revision,
                expected_artifact_sha256=expected_artifact_sha256,
                approved_by=operator,
                authenticated_admin_operator=self.trusted_admin_operator or "",
                destination_reference=destination,
                trusted_owner_reference=destination,
                operation_action_id=action_id,
            )
            return (
                "test_approval_exists"
                if existed
                else "test_owner_approved_exact_publication",
                existed,
            )

        return self._run_case_action(
            operator=operator,
            action="approve_test_owner_exact_publication",
            case_id=case_id,
            expected_state_token=expected_state_token,
            operation=operation,
            audit_details={
                "delivery_policy": case_state.TEST_OWNER_ONLY_POLICY,
                "case_revision": expected_revision,
                "artifact_sha256": expected_artifact_sha256,
            },
        )

    def request_send(
        self,
        *,
        operator: str,
        case_id: str,
        expected_state_token: str,
        expected_revision: str,
        expected_artifact_sha256: str,
    ) -> CommandResult:
        def operation(
            case_dir: Path, before: CaseObservation, action_id: str
        ) -> tuple[str, bool]:
            if before.revision != expected_revision or before.artifact_sha256 != expected_artifact_sha256:
                raise CommandError(
                    "conflict",
                    "Кейс изменился. Обновите страницу перед продолжением.",
                    409,
                )
            if before.classification != "client":
                raise CommandError(
                    "POLICY_BLOCKED",
                    "CLIENT send endpoint разрешён только для CLIENT-кейса.",
                )
            lifecycle = derive_case_lifecycle(case_dir)
            if (
                not lifecycle.ready_to_send
                or lifecycle.technical_stage != "READY_TO_SEND"
            ):
                blockers = ", ".join(
                    item.code for item in lifecycle.blocking_predicates[:4]
                )
                raise CommandError(
                    "POLICY_BLOCKED",
                    "Кейс не READY_TO_SEND. Блокировки: " + (blockers or "unknown"),
                )
            approval = case_state.load_workflow_marker(case_dir / "APPROVED", "approved")
            if (
                approval.get("artifact_sha256") != expected_artifact_sha256
                or approval.get("classification") not in {None, "client"}
                or approval.get("delivery_policy")
                not in {None, case_state.CLIENT_DELIVERY_POLICY}
            ):
                raise CommandError(
                    "POLICY_BLOCKED",
                    "Approval не является CLIENT approval exact PDF.",
                )
            if not read_max_recipient(case_dir / "intake.md"):
                raise CommandError(
                    "recipient_missing", "В intake отсутствует допустимый MAX recipient."
                )
            existed = (case_dir / "SEND_REQUESTED").is_file()
            case_state.write_send_request(
                case_dir,
                approval,
                requested_by=operator,
                expected_revision=expected_revision,
                operation_action_id=action_id,
            )
            return "send_already_requested" if existed else "send_requested", existed

        return self._run_case_action(
            operator=operator,
            action="request_exact_delivery",
            case_id=case_id,
            expected_state_token=expected_state_token,
            operation=operation,
            audit_details={
                "case_revision": expected_revision,
                "artifact_sha256": expected_artifact_sha256,
            },
        )

    def request_test_owner_send(
        self,
        *,
        operator: str,
        case_id: str,
        expected_state_token: str,
        expected_revision: str,
        expected_artifact_sha256: str,
    ) -> CommandResult:
        def operation(
            case_dir: Path, before: CaseObservation, action_id: str
        ) -> tuple[str, bool]:
            if (
                before.revision != expected_revision
                or before.artifact_sha256 != expected_artifact_sha256
            ):
                raise CommandError(
                    "conflict",
                    "Кейс изменился. Обновите страницу перед продолжением.",
                    409,
                )
            if before.classification != "test":
                raise CommandError(
                    "POLICY_BLOCKED", "TEST_OWNER_ONLY требует TEST classification."
                )
            destination = self._test_owner_binding(case_dir, operator)
            lifecycle = derive_case_lifecycle(case_dir)
            if (
                not lifecycle.ready_to_send
                or lifecycle.technical_stage != "READY_TO_SEND_TEST"
            ):
                blockers = ", ".join(
                    item.code for item in lifecycle.blocking_predicates[:4]
                )
                raise CommandError(
                    "POLICY_BLOCKED",
                    "Кейс не READY_TO_SEND_TEST. Блокировки: "
                    + (blockers or "unknown"),
                )
            approval = case_state.load_workflow_marker(
                case_dir / "APPROVED", "approved"
            )
            if (
                approval.get("delivery_policy")
                != case_state.TEST_OWNER_ONLY_POLICY
                or approval.get("classification") != "test"
                or approval.get("destination_reference") != destination
                or approval.get("artifact_sha256") != expected_artifact_sha256
            ):
                raise CommandError(
                    "POLICY_BLOCKED", "TEST approval binding не соответствует запросу."
                )
            existed = (case_dir / "SEND_REQUESTED").is_file()
            case_state.write_send_request(
                case_dir,
                approval,
                requested_by=operator,
                expected_revision=expected_revision,
                operation_action_id=action_id,
            )
            return (
                "test_send_already_requested"
                if existed
                else "test_owner_send_requested",
                existed,
            )

        return self._run_case_action(
            operator=operator,
            action="request_exact_test_owner_delivery",
            case_id=case_id,
            expected_state_token=expected_state_token,
            operation=operation,
            audit_details={
                "delivery_policy": case_state.TEST_OWNER_ONLY_POLICY,
                "case_revision": expected_revision,
                "artifact_sha256": expected_artifact_sha256,
            },
        )

    def approve_and_request_test_owner_send(
        self,
        *,
        operator: str,
        case_id: str,
        expected_state_token: str,
        expected_revision: str,
        expected_artifact_sha256: str,
    ) -> CommandResult:
        """One explicit owner action bound to the current TEST publication."""

        def operation(
            case_dir: Path, before: CaseObservation, action_id: str
        ) -> tuple[str, bool]:
            if (
                before.revision != expected_revision
                or before.artifact_sha256 != expected_artifact_sha256
            ):
                raise CommandError(
                    "conflict",
                    "Кейс изменился. Обновите страницу перед продолжением.",
                    409,
                )
            if before.classification != "test":
                raise CommandError(
                    "POLICY_BLOCKED", "TEST_OWNER_ONLY требует TEST classification."
                )
            if before.state in {"sent", "sending", "stuck"}:
                raise CommandError(
                    "illegal_state", "На этой стадии отправка запрещена."
                )
            if before.operator_state != "ACTIVE":
                raise CommandError(
                    "POLICY_BLOCKED", "Operator state блокирует отправку."
                )
            destination = self._test_owner_binding(case_dir, operator)
            if case_state.load_publication(case_dir) is None:
                raise CommandError(
                    "publication_missing", "Нет committed publication для отправки."
                )
            issues = case_state.validate_case_state(case_dir)
            if any(issue.severity in {"CRITICAL", "HIGH"} for issue in issues):
                raise CommandError(
                    "integrity_block", "Сначала устраните ошибки целостности."
                )
            if (case_dir / "NEEDS_REVIEW").is_file() or (
                case_dir / "PRIVACY_REVIEW_REQUIRED"
            ).is_file():
                raise CommandError(
                    "review_block", "Сначала завершите обязательную ручную проверку."
                )
            approval_existed = (case_dir / "APPROVED").is_file()
            request_existed = (case_dir / "SEND_REQUESTED").is_file()
            case_state.write_test_owner_approval_and_send_request(
                case_dir,
                expected_revision=expected_revision,
                expected_artifact_sha256=expected_artifact_sha256,
                approved_by=operator,
                authenticated_admin_operator=self.trusted_admin_operator or "",
                destination_reference=destination,
                trusted_owner_reference=destination,
                operation_action_id=action_id,
            )
            idempotent = approval_existed and request_existed
            return (
                "test_owner_send_already_requested"
                if idempotent
                else "test_owner_approved_and_send_requested",
                idempotent,
            )

        return self._run_case_action(
            operator=operator,
            action="approve_and_request_exact_test_owner_delivery",
            case_id=case_id,
            expected_state_token=expected_state_token,
            operation=operation,
            audit_details={
                "delivery_policy": case_state.TEST_OWNER_ONLY_POLICY,
                "case_revision": expected_revision,
                "artifact_sha256": expected_artifact_sha256,
                "explicit_owner_confirmation": True,
            },
        )

    def permanently_delete_test_case(
        self,
        *,
        operator: str,
        case_id: str,
        expected_operator_state: str,
        expected_state_token: str,
        confirmation: str,
        reason: str,
    ) -> CommandResult:
        if confirmation != case_id:
            raise CommandError(
                "INVALID", "Для подтверждения введите точный Case ID."
            )
        if not reason.strip() or len(reason.strip()) > 500:
            raise CommandError("INVALID", "Укажите причину длиной до 500 символов.")
        try:
            lock = recovery_snapshot_lock(
                self.cases_root.parent,
                exclusive=False,
                timeout_seconds=0.0,
            )
            with lock:
                case_dir = self.case_dir(case_id)
                before = observe_case(case_dir)
                try:
                    action_id = self.audit.start(
                        operator=operator,
                        action="permanently_delete_test_case",
                        case_id=case_id,
                        old_revision=before.revision,
                        old_state=before.state,
                        artifact_hash=before.artifact_sha256,
                        details={"retention_state": "RECOVERABLE_TRASH"},
                    )
                except (AuditIntegrityError, AuditWriteError, OSError) as exc:
                    raise CommandError(
                        "AUDIT_REQUIRED",
                        "Удаление заблокировано: audit trail недоступен.",
                        503,
                    ) from exc
                if before.state_token != expected_state_token:
                    self._finish_failure(
                        action_id, operator, "permanently_delete_test_case", before,
                        "stale_case_state",
                    )
                    raise CommandError(
                        "STATE_CONFLICT", "Кейс изменился. Обновите страницу.", 409
                    )
                if before.operator_state != expected_operator_state:
                    self._finish_failure(
                        action_id, operator, "permanently_delete_test_case", before,
                        "operator_state_conflict",
                    )
                    raise CommandError(
                        "STATE_CONFLICT", "Operator state изменился.", 409
                    )
                if before.classification != "test":
                    self._finish_failure(
                        action_id, operator, "permanently_delete_test_case", before,
                        "client_retention_policy_required",
                    )
                    raise CommandError(
                        "POLICY_BLOCKED",
                        "Client case permanent deletion requires retention policy.",
                    )
                if before.operator_state != "ARCHIVED":
                    self._finish_failure(
                        action_id, operator, "permanently_delete_test_case", before,
                        "archive_required",
                    )
                    raise CommandError(
                        "STATE_CONFLICT",
                        "Сначала архивируйте TEST-кейс.",
                        409,
                    )
                if (case_dir / case_state.MUTATION_FILENAME).is_file() or any(
                    (case_dir / name).is_file()
                    for name in ("SEND_REQUESTED", "SENDING", "STUCK")
                ):
                    self._finish_failure(
                        action_id, operator, "permanently_delete_test_case", before,
                        "active_transition_blocks_deletion",
                    )
                    raise CommandError(
                        "STATE_CONFLICT",
                        "Активная mutation или доставка блокирует удаление.",
                        409,
                    )
                try:
                    trash_case, tombstone = case_state.delete_archived_test_case(
                        case_dir,
                        cases_root=self.cases_root,
                        operator=operator,
                        reason=reason,
                        operation_action_id=action_id,
                        previous_revision_hash=before.revision,
                        fault_hook=self.deletion_fault_hook,
                    )
                except Exception as exc:
                    moved = not case_dir.exists()
                    intent_recorded = (
                        case_dir / case_state.DELETION_INTENT_FILENAME
                    ).is_file()
                    if not moved and intent_recorded:
                        try:
                            self.audit.append(
                                action_id=action_id,
                                operator=operator,
                                action="permanently_delete_test_case",
                                result="state_changed_audit_incomplete",
                                case_id=case_id,
                                old_revision=before.revision,
                                old_state=before.state,
                                new_state="DELETION_INTENT_RECORDED",
                                artifact_hash=before.artifact_sha256,
                                message_code="delete_interrupted_before_move",
                            )
                        except Exception:
                            pass
                        return CommandResult(
                            action_id=action_id,
                            code="STATE_CHANGED_AUDIT_COMPLETION_FAILED",
                            state="DELETION_INTENT_RECORDED",
                            revision=before.revision,
                            audit_incomplete=True,
                            outcome="AUDIT_REQUIRED",
                        )
                    if not moved:
                        self._finish_failure(
                            action_id, operator, "permanently_delete_test_case", before,
                            "deletion_rejected",
                        )
                        raise CommandError(
                            "STATE_CONFLICT",
                            "Удаление отклонено проверкой состояния.",
                            409,
                        ) from exc
                    try:
                        self.audit.append(
                            action_id=action_id,
                            operator=operator,
                            action="permanently_delete_test_case",
                            result="state_changed_audit_incomplete",
                            case_id=case_id,
                            old_revision=before.revision,
                            old_state=before.state,
                            new_state="RECOVERABLE_TRASH",
                            artifact_hash=before.artifact_sha256,
                            message_code="delete_interrupted_after_move",
                        )
                    except Exception:
                        pass
                    return CommandResult(
                        action_id=action_id,
                        code="STATE_CHANGED_AUDIT_COMPLETION_FAILED",
                        state="RECOVERABLE_TRASH",
                        revision=before.revision,
                        audit_incomplete=True,
                        outcome="AUDIT_REQUIRED",
                    )
                try:
                    self.audit.append(
                        action_id=action_id,
                        operator=operator,
                        action="permanently_delete_test_case",
                        result="completed",
                        case_id=case_id,
                        old_revision=before.revision,
                        old_state=before.state,
                        new_state="RECOVERABLE_TRASH",
                        artifact_hash=before.artifact_sha256,
                        message_code="test_case_moved_to_recoverable_trash",
                        details={
                            "trash_action": trash_case.parent.name,
                            "tombstone": tombstone.name,
                            "retention_state": "RECOVERABLE_TRASH",
                        },
                    )
                except Exception:
                    return CommandResult(
                        action_id=action_id,
                        code="STATE_CHANGED_AUDIT_COMPLETION_FAILED",
                        state="RECOVERABLE_TRASH",
                        revision=before.revision,
                        audit_incomplete=True,
                        outcome="AUDIT_REQUIRED",
                    )
                return CommandResult(
                    action_id=action_id,
                    code="test_case_moved_to_recoverable_trash",
                    state="RECOVERABLE_TRASH",
                    revision=before.revision,
                )
        except AtomicWriteConflict as exc:
            raise CommandError(
                "STATE_CONFLICT",
                "Удаление заблокировано активным recovery snapshot.",
                409,
            ) from exc

    def mark_delivered(
        self,
        *,
        operator: str,
        case_id: str,
        expected_state_token: str,
        expected_revision: str,
        expected_artifact_sha256: str,
        expected_attempt_id: str,
        reason: str,
    ) -> CommandResult:
        if not reason.strip():
            raise CommandError(
                "validation_error",
                "Укажите результат внешней сверки доставки.",
            )

        def operation(
            case_dir: Path, before: CaseObservation, action_id: str
        ) -> tuple[str, bool]:
            if before.classification != "client":
                raise CommandError(
                    "policy_rejected",
                    "Reconciliation разрешён только для CLIENT-кейса.",
                )
            if before.revision != expected_revision or before.artifact_sha256 != expected_artifact_sha256:
                raise CommandError(
                    "conflict",
                    "Кейс изменился. Обновите страницу перед продолжением.",
                    409,
                )
            if not (case_dir / "STUCK").is_file() or not (case_dir / "SENDING").is_file():
                raise CommandError(
                    "illegal_state",
                    "Нет неоднозначной активной попытки для сверки.",
                )
            case_state.mark_delivery_confirmed(
                case_dir,
                attempt_id=expected_attempt_id,
                expected_revision=expected_revision,
                expected_artifact_sha256=expected_artifact_sha256,
                operator=operator,
                reason=reason,
                operation_action_id=action_id,
            )
            return "delivery_marked_confirmed", False

        return self._run_case_action(
            operator=operator,
            action="mark_delivery_confirmed",
            case_id=case_id,
            expected_state_token=expected_state_token,
            operation=operation,
            audit_details={
                "case_revision": expected_revision,
                "artifact_sha256": expected_artifact_sha256,
                "delivery_attempt": expected_attempt_id,
                "reason": reason.strip(),
            },
        )

    def run_scan(self, *, operator: str) -> tuple[str, dict[str, Any]]:
        try:
            action_id = self.audit.start(operator=operator, action="run_integrity_scan")
        except (AuditIntegrityError, AtomicStateError, OSError) as exc:
            raise CommandError(
                "audit_unavailable",
                "Сканирование заблокировано: audit trail недоступен.",
                503,
            ) from exc
        try:
            report = case_state.scan_cases(self.cases_root)
            self.audit.append(
                action_id=action_id,
                operator=operator,
                action="run_integrity_scan",
                result="completed",
                new_state="clean" if report["ok"] else "findings",
                message_code="scan_completed",
            )
            return action_id, report
        except Exception as exc:
            self.audit.append(
                action_id=action_id,
                operator=operator,
                action="run_integrity_scan",
                result="failed_before_mutation",
                message_code="scan_failed",
            )
            raise CommandError(
                "temporary_operational_error", "Сканирование временно недоступно.", 503
            ) from exc


class IngressCommandService:
    """Narrowly scoped operator recovery over the ingress SQLite ledger."""

    def __init__(self, database_path: Path, audit: AuditLog):
        self.database_path = Path(database_path)
        self.audit = audit

    def requeue(
        self,
        *,
        operator: str,
        event_key: str,
        opaque_id: str,
        expected_state_token: str,
    ) -> IngressCommandResult:
        store = webhook_ingress.IngressStore(self.database_path)
        state = store.event_state(event_key)
        old_state = state["state"] if state is not None else None
        old_failure = state["last_error_category"] if state is not None else None
        try:
            action_id = self.audit.start(
                operator=operator,
                action="requeue_failed_ingress",
                target_id=opaque_id,
                old_state=old_state,
                artifact_hash=state["payload_hash"] if state is not None else None,
            )
        except (AuditIntegrityError, AuditWriteError, AtomicStateError, OSError) as exc:
            raise CommandError(
                "audit_unavailable",
                "Повтор заблокирован: audit trail недоступен.",
                503,
            ) from exc
        try:
            result = store.requeue_failed_terminal(
                event_key,
                expected_state_token=expected_state_token,
                operator=operator,
                action_id=action_id,
            )
        except webhook_ingress.IngressRequeueError as exc:
            messages = {
                "not_found": "Входящее событие не найдено.",
                "stale_ingress_state": "Состояние события изменилось. Обновите страницу.",
                "illegal_ingress_state": "Повтор разрешён только из failed_terminal.",
                "ingress_payload_unavailable": "Исходный payload уже недоступен.",
                "ingress_payload_conflict": "Событие имеет конфликт payload и не может быть повторено.",
            }
            self.audit.append(
                action_id=action_id,
                operator=operator,
                action="requeue_failed_ingress",
                result="failed_before_mutation",
                target_id=opaque_id,
                old_state=old_state,
                new_state=old_state,
                artifact_hash=state["payload_hash"] if state is not None else None,
                message_code=exc.code,
            )
            raise CommandError(
                exc.code,
                messages.get(exc.code, "Повтор входящего события отклонён."),
                404 if exc.code == "not_found" else 409,
            ) from exc
        except webhook_ingress.IngressStorageError as exc:
            self.audit.append(
                action_id=action_id,
                operator=operator,
                action="requeue_failed_ingress",
                result="failed_before_mutation",
                target_id=opaque_id,
                old_state=old_state,
                new_state=old_state,
                message_code=exc.category,
            )
            raise CommandError(
                "ingress_storage_unavailable",
                "Ingress ledger временно недоступен.",
                503,
            ) from exc
        try:
            self.audit.append(
                action_id=action_id,
                operator=operator,
                action="requeue_failed_ingress",
                result="completed",
                target_id=opaque_id,
                old_state=result.previous_state,
                new_state=result.state,
                artifact_hash=state["payload_hash"] if state is not None else None,
                message_code=f"operator_requeued:{old_failure or 'unknown_failure'}",
            )
        except Exception:
            return IngressCommandResult(
                action_id=action_id,
                code="STATE_CHANGED_AUDIT_COMPLETION_FAILED",
                state=result.state,
                retry_count=result.retry_count,
                audit_incomplete=True,
            )
        return IngressCommandResult(
            action_id=action_id,
            code="ingress_requeued",
            state=result.state,
            retry_count=result.retry_count,
        )
