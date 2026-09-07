"""Validated operator commands over the existing filesystem contracts."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import case_state
import intake
from artifact_contracts import ArtifactContractError
from dashboard.audit import AuditIntegrityError, AuditLog
from state_atomicity import (
    AtomicStateError,
    AtomicWriteConflict,
    atomic_write_json,
    canonical_json_bytes,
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
    ) -> None:
        self.audit.append(
            action_id=action_id,
            operator=operator,
            action=action,
            result="failure",
            case_id=observation.case_id,
            old_revision=observation.revision,
            old_state=observation.state,
            new_revision=observation.revision,
            new_state=observation.state,
            artifact_hash=observation.artifact_sha256,
            message_code=code,
        )

    def _run_case_action(
        self,
        *,
        operator: str,
        action: str,
        case_id: str,
        expected_state_token: str,
        operation: Callable[[Path, CaseObservation], tuple[str, bool]],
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
            )
        except (AuditIntegrityError, AtomicStateError, OSError) as exc:
            raise CommandError(
                "audit_unavailable",
                "Действие заблокировано: audit trail недоступен.",
                503,
            ) from exc
        if before.state_token != expected_state_token:
            self._finish_failure(
                action_id, operator, action, before, "stale_case_state"
            )
            raise CommandError(
                "conflict",
                "Кейс изменился. Обновите страницу перед продолжением.",
                409,
            )
        try:
            code, idempotent = operation(case_dir, before)
            after = observe_case(case_dir)
            self.audit.append(
                action_id=action_id,
                operator=operator,
                action=action,
                result="success",
                case_id=case_id,
                old_revision=before.revision,
                old_state=before.state,
                new_revision=after.revision,
                new_state=after.state,
                artifact_hash=after.artifact_sha256,
                message_code=code,
            )
            return CommandResult(
                action_id=action_id,
                code=code,
                state=after.state,
                revision=after.revision,
                idempotent=idempotent,
            )
        except CommandError as exc:
            self._finish_failure(action_id, operator, action, before, exc.code)
            raise
        except (ArtifactContractError, AtomicStateError, OSError, ValueError) as exc:
            code = "state_invariant_violation"
            if isinstance(exc, AtomicWriteConflict):
                code = "conflict"
            self._finish_failure(action_id, operator, action, before, code)
            status = 409 if code == "conflict" else 422
            message = (
                "Кейс изменился. Обновите страницу перед продолжением."
                if status == 409
                else "Действие отклонено проверкой состояния."
            )
            raise CommandError(code, message, status) from exc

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

        def operation(case_dir: Path, before: CaseObservation) -> tuple[str, bool]:
            current = load_operator_metadata(case_dir)
            if current and current["classification"] == classification:
                return "classification_unchanged", True
            payload = {
                "schema": OPERATOR_METADATA_SCHEMA,
                "classification": classification,
                "classified_at": case_state.utc_now(),
                "classified_by": operator,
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
        def operation(case_dir: Path, before: CaseObservation) -> tuple[str, bool]:
            if before.revision != expected_revision or before.artifact_sha256 != expected_artifact_sha256:
                raise CommandError(
                    "conflict",
                    "Кейс изменился. Обновите страницу перед продолжением.",
                    409,
                )
            if before.state in {"sent", "sending", "stuck"}:
                raise CommandError("illegal_state", "На этой стадии одобрение запрещено.")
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
            )
            return "approval_exists" if existed else "approved_exact_publication", existed

        return self._run_case_action(
            operator=operator,
            action="approve_exact_publication",
            case_id=case_id,
            expected_state_token=expected_state_token,
            operation=operation,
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
        def operation(case_dir: Path, before: CaseObservation) -> tuple[str, bool]:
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
            )
            return "send_already_requested" if existed else "send_requested", existed

        return self._run_case_action(
            operator=operator,
            action="request_exact_delivery",
            case_id=case_id,
            expected_state_token=expected_state_token,
            operation=operation,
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
                result="success",
                new_state="clean" if report["ok"] else "findings",
                message_code="scan_completed",
            )
            return action_id, report
        except Exception as exc:
            self.audit.append(
                action_id=action_id,
                operator=operator,
                action="run_integrity_scan",
                result="failure",
                message_code="scan_failed",
            )
            raise CommandError(
                "temporary_operational_error", "Сканирование временно недоступно.", 503
            ) from exc
