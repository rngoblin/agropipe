"""Validated operator commands over the existing filesystem contracts."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import case_state
import intake
import webhook_ingress
from artifact_contracts import ArtifactContractError
from dashboard.audit import AuditIntegrityError, AuditLog, AuditWriteError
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
)


class CommandError(RuntimeError):
    def __init__(self, code: str, message: str, status_code: int = 422):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True)
class CaseObservation:
    case_id: str
    state: str
    state_token: str
    revision: str | None
    artifact: str | None
    artifact_sha256: str | None
    classification: str


@dataclass(frozen=True)
class CommandResult:
    action_id: str
    code: str
    state: str
    revision: str | None
    idempotent: bool = False
    audit_incomplete: bool = False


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
    ):
        directory = case_dir / directory_name
        if not directory.is_dir():
            continue
        for path in sorted(candidate for candidate in directory.rglob("*") if candidate.is_file()):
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
    return CaseObservation(
        case_id=case_dir.name,
        state=_workflow_state(case_dir),
        state_token=_state_token(case_dir),
        revision=revision,
        artifact=artifact,
        artifact_sha256=artifact_sha256,
        classification=classification,
    )


class CaseCommandService:
    def __init__(self, cases_root: Path, audit: AuditLog):
        self.cases_root = Path(cases_root)
        self.audit = audit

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
        except (AuditIntegrityError, AtomicStateError, OSError) as exc:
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
                    "test_send_blocked",
                    "Отправка разрешена только явно классифицированному клиентскому кейсу.",
                )
            if (case_dir / "SENT").is_file():
                return "already_sent", True
            if (case_dir / "STUCK").is_file() or (case_dir / "SENDING").is_file():
                raise CommandError(
                    "delivery_ambiguous",
                    "Отправка уже начата или неоднозначна. Автоповтор запрещён.",
                )
            approval = case_state.load_workflow_marker(case_dir / "APPROVED", "approved")
            if approval.get("artifact_sha256") != expected_artifact_sha256:
                raise CommandError(
                    "conflict",
                    "Одобрен другой PDF. Обновите страницу.",
                    409,
                )
            if not intake.read_max_user_id(case_dir / "intake.md"):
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
